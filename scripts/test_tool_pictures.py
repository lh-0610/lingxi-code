"""工具看过的图界面上也看得到：截图 / 读图的图存成文件、文件名记在 ToolMessage 上随会话落盘，重画历史时回到那一行。

那一行最右端的缩略图怎么画、点了看原图，在 test_web_thumbs.py / test_shell_search_picture.py。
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
from test_message_view import mv, sent  # noqa: F401 - 夹具
from test_shell_view import ui, window  # noqa: F401 - 夹具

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


def test_redrawing_history_puts_the_picture_back_into_its_row(ui, mv):
    """重开会话：ToolMessage 上记的图和实时一样，进那一行；文件已经不在了的不占地方。"""
    (kept,) = tool_images.save_for_view([("image/png", PNG)])
    calls = [{"name": "browser_screenshot", "args": {"question": q}, "id": q} for q in ("s1", "s2")]
    ui._replay_history([AIMessage(content="", tool_calls=calls)] + [
        ToolMessage(content="[浏览器截图 · 1×1]", tool_call_id=call["id"], additional_kwargs={"lingxi_images": [name]})
        for call, name in zip(calls, (kept, "d" * 32 + ".png"))])
    first, _second = [op[1] for op in sent(mv, "tool")]
    (picture,) = sent(mv, "toolImage")
    assert picture[1] == first and "1×1" in picture[4]
    assert mv._images[picture[2]] == view_path(kept), "点了看的是原图"


@pytest.fixture(autouse=True)
def _keep_history():
    saved = list(state.chat_history)
    yield
    state.chat_history = saved
