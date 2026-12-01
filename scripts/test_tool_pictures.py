"""工具看过的图界面上也看得到：截图 / 读图的图存成文件、文件名记在 ToolMessage 上随会话落盘；
那一行最右端露一张缩略图，点了看原图（用户给的参照：Claude 桌面版工具行右端的小图）。
"""
# 夹具从 test_message_view 导入，用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811
import base64
import json
import os

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from src import memory, state, streaming, tool_images
from src.tool_images import WithImages, has_images, view_names, view_path
from test_message_view import _pump, _round_with_reply, _view, qt_app  # noqa: F401

# 1×1 的真 PNG
PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


class _UI:
    def __init__(self):
        self.calls = []

    def show_message(self, text, tag):
        self.calls.append((tag, text))

    def __getattr__(self, name):          # 其余界面回调都不关心
        return lambda *a, **k: None


def _run(monkeypatch, result, name="read_image", tid="t1"):
    """走真的 _execute_tool：工具返回 result，看历史里存了什么、界面收到了什么。"""
    class _Tool:
        def invoke(self, args):
            return result
    monkeypatch.setattr(streaming, "get_tool_map", lambda: {name: _Tool()})
    state.chat_history = [SystemMessage(content="sys"), HumanMessage(content="看图"),
                          AIMessage(content="", tool_calls=[{"name": name, "args": {}, "id": tid}])]
    ui = _UI()
    streaming._execute_tool({"name": name, "args": {"path": "a.png"}, "id": tid}, ui)
    msg = state.chat_history[-1]
    assert isinstance(msg, ToolMessage) and msg.tool_call_id == tid
    return msg, ui


class TestKeptForTheView:
    def test_a_picture_the_recognizer_looked_at_is_shown_but_not_sent_to_the_model(self, monkeypatch):
        """识别模型那条路（模型自己看不了图）：图不进主模型上下文，但存下来给界面画。"""
        msg, ui = _run(monkeypatch, WithImages("[图片识别结果 · v · a.png]\n一张图", [("image/png", PNG)],
                                               to_model=False))
        assert isinstance(msg.content, str) and not has_images(msg.content), "不进模型上下文"
        (name,) = view_names(msg)
        with open(view_path(name), "rb") as f:
            assert f.read() == base64.b64decode(PNG)
        tags = [t for t, _ in ui.calls]
        assert ("tool_image", view_path(name)) in ui.calls
        assert tags.index("tool_result") < tags.index("tool_image"), "进的是这一行（结果之后、行结束之前）"

    def test_a_picture_given_to_the_model_is_also_kept_for_the_view(self, monkeypatch):
        msg, ui = _run(monkeypatch, WithImages("[浏览器截图 · 1×1]\n直接看图", [("image/png", PNG)]),
                       name="browser_screenshot")
        assert has_images(msg.content), "能看图的主模型照样拿到图"
        (name,) = view_names(msg)
        assert name.endswith(".png") and os.path.isfile(view_path(name))
        assert ("tool_image", view_path(name)) in ui.calls

    def test_a_plain_result_records_nothing(self, monkeypatch):
        msg, ui = _run(monkeypatch, "读图失败: 空文件")
        assert view_names(msg) == [] and "lingxi_images" not in msg.additional_kwargs
        assert all(t != "tool_image" for t, _ in ui.calls)

    def test_the_browser_wrapper_keeps_the_recognizer_flag(self, monkeypatch):
        """浏览器工具外壳拼字后把图挂回去时，不能把「已交给识别模型」的图变成「给主模型」的。"""
        from src import tools_browser
        from src.browser import page
        monkeypatch.setattr(page, "_browser", object())
        monkeypatch.setattr(page, "drain_model_events", lambda: [])
        monkeypatch.setitem(tools_browser._last_user, "id", -12345)
        out = tools_browser._exclusive(lambda: WithImages("截图", [("image/png", PNG)], to_model=False))()
        assert out.endswith("截图") and out.images == [("image/png", PNG)] and out.to_model is False

    def test_a_subagent_transcript_never_gets_the_picture_path(self):
        from src.subagent import HeadlessUI
        ui = HeadlessUI()
        ui.show_message("C:/x/tool_images/abc.png", "tool_image")
        ui.show_message("结果", "tool_result")
        assert ui.text() == "结果"


class TestSavedWithTheSession:
    def test_names_survive_a_save_and_load_and_odd_names_are_dropped(self):
        m = ToolMessage(content="x", tool_call_id="t1",
                        additional_kwargs={"lingxi_images": ["a" * 32 + ".png"]})
        d = memory._msg_to_dict(m)
        assert d["lingxi_images"] == ["a" * 32 + ".png"]
        back = memory._dict_to_msg(json.loads(json.dumps(d, ensure_ascii=False)))
        assert view_names(back) == ["a" * 32 + ".png"]
        # 会话文件能手改：指到别处的名字不认（删会话时按名字删文件）
        d["lingxi_images"] = ["../../secret.png", "b" * 32 + ".exe", "c" * 32 + ".jpg"]
        assert view_names(memory._dict_to_msg(d)) == ["c" * 32 + ".jpg"]
        assert "lingxi_images" not in memory._msg_to_dict(ToolMessage(content="x", tool_call_id="t2"))

    def test_the_names_do_not_change_the_prompt_cache_fingerprint(self):
        from src.cache_fingerprints import fingerprint_history
        plain = ToolMessage(content="x", tool_call_id="t1")
        named = ToolMessage(content="x", tool_call_id="t1",
                            additional_kwargs={"lingxi_images": ["a" * 32 + ".png"]})
        assert fingerprint_history([plain], []) == fingerprint_history([named], [])

    def test_deleting_a_session_deletes_its_pictures_only(self):
        mine, other = tool_images.save_for_view([("image/png", PNG), ("image/png", PNG)])
        sid = "20990101_000000_000001"
        body = {"id": sid, "messages": [
            {"type": "ToolMessage", "content": "x", "tool_call_id": "t1", "lingxi_images": [mine]}]}
        os.makedirs(memory.memory_dir(), exist_ok=True)
        with open(os.path.join(memory.memory_dir(), f"{sid}.json"), "w", encoding="utf-8") as f:
            json.dump(body, f)
        memory.delete_session(sid)
        assert not os.path.exists(view_path(mine)), "会话里的图跟着删"
        assert os.path.exists(view_path(other)), "别的会话的图不动"


def _png(tmp_path, w, h, name="shot.png"):
    from PySide6.QtGui import QColor, QImage
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor("#3366cc"))
    p = str(tmp_path / name)
    assert img.save(p)
    return p


def _shot(mv, path, *more):
    mv.handle("\n🌐 浏览器截图", "tool_tag")
    mv.handle('  {"question": "q"}\n', "tool_detail")
    mv.handle("[浏览器截图 · 983×1287]\n直接看图\n", "tool_result")
    for p in (path,) + more:
        mv.handle(p, "tool_image")
    mv.handle("", "reset_ai_reply")


def _click(w):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    pos = QPointF(w.width() / 2, w.height() / 2)
    for kind in (QMouseEvent.MouseButtonPress, QMouseEvent.MouseButtonRelease):
        QApplication.sendEvent(w, QMouseEvent(kind, pos, w.mapToGlobal(pos), Qt.LeftButton,
                                              Qt.LeftButton, Qt.NoModifier))


class TestInTheMessageFlow:
    def test_the_row_shows_a_thumbnail_at_its_right_end_that_opens_the_original(self, qt_app, tmp_path):
        from src.ui.message_view import ToolCallCard, _Thumb
        tall = _png(tmp_path, 983, 1287)
        mv = _view()
        _round_with_reply(mv)
        _shot(mv, tall)
        mv.show()
        _pump(qt_app)
        (row,) = mv.findChildren(ToolCallCard)
        assert row.images() == [tall]
        (thumb,) = row.findChildren(_Thumb)
        assert thumb.isVisibleTo(mv) and (thumb.width(), thumb.height()) == (36, 26)
        img = thumb.pixmap().toImage()
        side = img.pixelColor(int(img.width() * 0.12), img.height() // 2)
        assert side.alpha() == 255 and side.blue() > 150 > side.red(), "长图也铺满（左右不留空）"
        lay = row.header.layout()
        assert lay.itemAt(lay.count() - 1).widget() is thumb, "在这一行最右端"
        assert thumb.geometry().right() > row.header.width() - 20
        got = []
        mv.image_clicked.connect(lambda pm: got.append((pm.width(), pm.height())))
        _click(thumb)
        assert got == [(983, 1287)], "点了看原图（原尺寸）"
        assert not row.is_open(), "点缩略图不顺带展开 / 收起这一行"
        row.toggle()
        _pump(qt_app)
        assert thumb.isVisibleTo(mv), "展开了也还在"
        mv.close()

    def test_a_group_header_has_no_pictures(self, qt_app, tmp_path):
        from src.ui.message_view import _Thumb, _ToolGroup
        p = _png(tmp_path, 100, 100)
        mv = _view()
        _round_with_reply(mv)
        for _ in range(3):
            _shot(mv, p)
        mv.finalize_markdown("好了", "好了")
        mv.show()
        _pump(qt_app)
        (g,) = mv.findChildren(_ToolGroup)
        assert g.framed() and not g.is_open() and not g.head.findChildren(_Thumb)
        assert not [t for t in mv.findChildren(_Thumb) if t.isVisibleTo(mv)], "组收着就看不到，展开组才看"
        g.toggle()
        _pump(qt_app)
        assert len([t for t in mv.findChildren(_Thumb) if t.isVisibleTo(mv)]) == 3
        mv.close()

    def test_a_missing_picture_draws_nothing(self, qt_app, tmp_path):
        from src.ui.message_view import ToolCallCard, _Thumb
        mv = _view()
        _round_with_reply(mv)
        mv.handle("\n🌐 浏览器截图", "tool_tag")
        mv.handle("  q\n", "tool_detail")
        mv.handle(str(tmp_path / "gone.png"), "tool_image")
        mv.handle("", "reset_ai_reply")
        mv.show()
        _pump(qt_app)
        (row,) = mv.findChildren(ToolCallCard)
        assert row.images() == [] and not row.findChildren(_Thumb)
        mv.close()

    def test_a_picture_deleted_after_it_was_drawn_opens_nothing(self, qt_app, tmp_path):
        from src.ui.message_view import _Thumb
        p = _png(tmp_path, 50, 50)
        mv = _view()
        _round_with_reply(mv)
        _shot(mv, p)
        mv.show()
        _pump(qt_app)
        os.remove(p)                       # 比如会话在别处被删了
        got = []
        mv.image_clicked.connect(lambda pm: got.append(pm))
        _click(mv.findChildren(_Thumb)[0])
        assert got == [], "不弹空遮罩"
        mv.close()


def test_redrawing_history_puts_the_picture_back_into_its_row(monkeypatch):
    """重开会话：ToolMessage 上记的图和实时一样，在结果之后、这一行结束之前进那一行。"""
    from src.ui.chat_window import ChatUI
    name = "d" * 32 + ".png"
    hist = [AIMessage(content="", tool_calls=[{"name": "browser_screenshot", "args": {"question": "q"},
                                                "id": "s1"}]),
            ToolMessage(content="[浏览器截图 · 1×1]", tool_call_id="s1",
                        additional_kwargs={"lingxi_images": [name]})]
    calls = []

    class _Fake:
        chat_area = None
        _msg_buffers = {}

        def _append_html(self, text, tag):
            calls.append((tag, text))

    fake = _Fake()
    fake._is_hidden_bridge_message = lambda m: ChatUI._is_hidden_bridge_message(fake, m)
    fake._recovery_note_text = ChatUI._recovery_note_text
    monkeypatch.setattr("src.agent.get_current_role_name", lambda: "", raising=False)
    ChatUI._replay_history(fake, hist)
    tags = [t for t, _ in calls]
    assert ("tool_image", view_path(name)) in calls
    assert tags.index("tool_result") < tags.index("tool_image") < tags.index("reset_ai_reply")


@pytest.fixture(autouse=True)
def _keep_history():
    saved = list(state.chat_history)
    yield
    state.chat_history = saved
