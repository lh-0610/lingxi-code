"""网页版输入区（src/ui/web_composer.py + web/src/composer）：真主窗口、真 WebEngine 页面。

键盘、输入法事件发给网页那层控件，和真按键走同一条路（中文选词的候选框在哪只能人看）。剪贴板用假的：
测试不能动用户的系统剪贴板。发送 / 排队 / 准入的规则在 test_chat_control.py，这里只看网页和窗口接得对不对。
"""
import gc
import json
import os
import threading
import time

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from PySide6.QtCore import QEvent, QEventLoop, QMimeData, QPoint, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage, QInputMethodEvent, QKeyEvent
from PySide6.QtWidgets import QApplication

from src import agent, input_queue, memory, permission_modes, run_records, session, state
from src.agent_result import AgentResult


def spin(until, ms=8000, what=""):
    """转事件循环，直到 until() 为真。"""
    end = time.monotonic() + ms / 1000
    while not until():
        assert time.monotonic() < end, f"等不到：{what or until}"
        loop = QEventLoop()
        QTimer.singleShot(5, loop.quit)
        loop.exec()


@pytest.fixture(scope="module")
def window():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    mp = pytest.MonkeyPatch()
    from src import mcp_client, models, tools
    from src.ui.chat_window import ChatUI

    def _forbidden(*a, **k):
        raise AssertionError("测试不许调用真实模型")
    mp.setenv("LINGXI_WEB_CHAT", "1")
    mp.setattr(models, "_create_llm", _forbidden)
    mp.setattr(mcp_client, "init_mcp", lambda: None)
    mp.setattr(tools, "get_mcp_tools", lambda: [])
    mp.setattr(agent, "_BOUND_LLM_CACHE", {})
    mp.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    w = ChatUI()
    w.resize(1100, 760)
    w.show()
    w.activateWindow()
    spin(lambda: w.chat_area._ready, 30000, "页面加载")
    w.toasts = []
    w._show_toast = lambda text, duration=1500: w.toasts.append(str(text))
    yield w
    if state.ui_ref is w:
        state.ui_ref = None
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    gc.collect()
    mp.undo()


@pytest.fixture()
def ui(window, monkeypatch, isolated_memory):
    """每条用例一个空的输入区、一个新会话；worker 是卡在闸上的假循环，放行（gate）才结束。"""
    w = window
    w.gate, w.runs = threading.Event(), []

    def _loop(ui_, *, resume=None):
        sess, gate = session.current_session(), w.gate
        record = run_records.begin_run(sess)
        w.runs.append(sess)
        gate.wait(10)
        outcome = "cancelled" if sess.stop_flag else "completed"
        run_records.finalize_run(sess, record, AgentResult(outcome))
        return AgentResult(outcome)
    monkeypatch.setattr(agent, "agent_loop", _loop)
    state.ui_ref = w
    session.get_active().chat_history = [SystemMessage(content="s")]
    js(w, "1")                       # 上一条用例打的字可能还在路上
    w.chat_area.clear()
    w.entry.clear()
    w._pending_images.clear()
    w._refresh_image_preview()
    w._clear_quotes()
    w._check_input_state()
    w._update_btn_state("disabled")
    w._sync_header_from_session()
    w._refresh_queue_panel()
    w.toasts.clear()
    w.entry.setFocus()
    js(w, "1")
    yield w
    w._cancel_queue_edit()
    session.get_active().input_queue = input_queue.new_queue()
    w.gate.set()
    for sess in {id(s): s for s in w.runs}.values():
        if sess.last_worker is not None:
            sess.last_worker.join(5)
    spin(lambda: not session.get_active().is_generating, what="收尾")


def js(w, code):
    """等发过去的操作画完、网页报的事件都处理完，再在页面里算一个值。"""
    view, painted, out = w.chat_area, [], []

    def ask():
        view.find_text_async("\u0001", False, lambda *_: painted.append(1))
        return view._find_cb
    mine = ask()
    while not painted:
        if view._find_cb is not mine:                # 中途清过消息区（发出第一条消息就会）：回执没了，再问一次
            mine = ask()
        spin(lambda: painted or view._find_cb is not mine, what=f"画完，再算 {code}")
    view._page.runJavaScript(f"JSON.stringify({code})", lambda r: out.append(r))
    spin(lambda: out, what=code)
    return json.loads(out[0]) if out[0] else None


def finish_run(w):
    """放行正在跑的这一轮（下一轮用新的闸）。"""
    gate, w.gate = w.gate, threading.Event()
    gate.set()


def texts(w, selector):
    return js(w, f"[...document.querySelectorAll({selector!r})].map(e => e.textContent)")


def value(w):
    return js(w, "document.getElementById('input').value")


def text(w):
    """Python 手里的草稿；顺便核对和网页里的一致。"""
    shown = value(w)
    assert w.entry.toPlainText() == shown
    return shown


def press(w, key, chars="", mods=Qt.KeyboardModifier.NoModifier):
    target = w.chat_area.view.focusProxy()
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(target, QKeyEvent(kind, key, mods, chars))


def typing(w, chars, wait=True):
    """打字。按键和操作不走同一条路，打完等两个来回：第一个等字报上来（可能还问了列表），第二个等回答画好。"""
    for ch in chars:
        press(w, Qt.Key.Key_Return if ch == "\n" else Qt.Key(ord(ch.upper())), ch,
              Qt.KeyboardModifier.ShiftModifier if ch == "\n" else Qt.KeyboardModifier.NoModifier)
    if wait:
        js(w, "1")
        js(w, "1")


def ime(w, preedit="", commit=""):
    e = QInputMethodEvent(preedit, [])
    if commit:
        e.setCommitString(commit)
    QApplication.sendEvent(w.chat_area.view.focusProxy(), e)


def click(w, selector):
    """像真点击一样：先按下（会不会抢焦点看这一步）再松开、点击。"""
    js(w, f"""(e => {{ const o = {{bubbles: true, cancelable: true, button: 0}};
        if (e.dispatchEvent(new MouseEvent('mousedown', o))) e.focus();
        e.dispatchEvent(new MouseEvent('mouseup', o)); e.click(); return 1; }})(document.querySelector({selector!r}))""")
    js(w, "1")


def button(w):
    return js(w, "(b => [b.className, b.disabled])(document.getElementById('send'))")


class FakeClipboard:
    def __init__(self, mime):
        self._mime = mime

    def mimeData(self):
        return self._mime

    def image(self):
        return QImage(self._mime.imageData()) if self._mime.hasImage() else QImage()

    def text(self):
        return self._mime.text()


def paste(w, monkeypatch, mime):
    with monkeypatch.context() as m:
        m.setattr(QApplication, "clipboard", staticmethod(lambda: FakeClipboard(mime)))
        press(w, Qt.Key.Key_V, "\x16", Qt.KeyboardModifier.ControlModifier)
        js(w, "1")
        js(w, "1")


def urls(*paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    mime.setText("\n".join(QUrl.fromLocalFile(str(p)).toString() for p in paths))
    return mime


@pytest.fixture()
def files(tmp_path):
    (tmp_path / "报告.pdf").write_bytes(b"%PDF-1.4 fake")
    (tmp_path / "notes.py").write_text("print('hi')\n", encoding="utf-8")
    img = QImage(40, 30, QImage.Format.Format_RGB32)
    img.fill(Qt.GlobalColor.red)
    img.save(str(tmp_path / "截图.png"))
    return tmp_path


def sent(sess=None):
    return [m.content for m in (sess or session.get_active()).chat_history if isinstance(m, HumanMessage)]


# ── 打字、发送 ──

class TestTyping:
    def test_enter_sends_and_empties_the_box(self, ui):
        typing(ui, "hello")
        assert text(ui) == "hello" and button(ui) == ["enabled", False]
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert sent() == ["hello"] and text(ui) == ""
        assert button(ui) == ["stop", False]

    def test_shift_enter_starts_a_new_line(self, ui):
        typing(ui, "a\nb")
        assert text(ui) == "a\nb" and sent() == []

    def test_enter_does_nothing_when_empty(self, ui):
        press(ui, Qt.Key.Key_Return, "\r")
        assert text(ui) == "" and sent() == []
        assert button(ui) == ["disabled", True]

    def test_button_follows_the_text_and_queues_while_running(self, ui):
        typing(ui, "one")
        click(ui, "#send")
        assert sent() == ["one"] and button(ui) == ["stop", False]
        typing(ui, "two")
        assert text(ui) == "two" and button(ui) == ["queue", False]
        click(ui, "#send")
        assert text(ui) == "" and button(ui) == ["stop", False], ui.toasts
        assert [it["text"] for it in session.get_active().input_queue["items"]] == ["two"]
        assert session.get_active().is_generating, "排队不停当前这一轮"

    def test_stop_button_stops_and_does_not_keep_the_keyboard(self, ui):
        """点过以后焦点留在按钮上的话，生成中按一下空格就把正在跑的任务停了。"""
        typing(ui, "one")
        click(ui, "#send")
        assert js(ui, "document.activeElement.id") == "input"
        press(ui, Qt.Key.Key_Space, " ")
        js(ui, "1")
        assert session.get_active().is_generating and value(ui) == " "
        press(ui, Qt.Key.Key_Backspace)
        assert button(ui) == ["stop", False]
        click(ui, "#send")
        assert not session.get_active().is_generating

    def test_box_grows_with_the_text_up_to_a_limit(self, ui):
        height = "document.getElementById('input').offsetHeight"
        assert js(ui, height) == 48
        ui.entry.setPlainText("一\n二\n三\n四")
        assert 80 <= js(ui, height) <= 95
        ui.entry.setPlainText("\n".join("很多行" for _ in range(30)))
        assert js(ui, height) == 160
        assert js(ui, "(e => e.scrollHeight > e.clientHeight)(document.getElementById('input'))")
        ui.entry.clear()
        assert js(ui, height) == 48

    def test_growing_keeps_the_messages_at_the_bottom(self, ui):
        ui.chat_area.handle("你\n", "user_label")
        ui.chat_area.append_user_text("\n".join(f"第 {i} 行" for i in range(80)))
        ui.chat_area.scroll_to_end()
        ui.entry.setPlainText("\n" * 10)
        js(ui, "new Promise(r => 1) && 1")
        spin(lambda: js(ui, "(s => Math.abs(s.scrollHeight - s.clientHeight - s.scrollTop) < 2)(document.getElementById('scroll'))"),
             2000, "输入区长高后还贴着底")

    def test_tab_types_a_tab(self, ui):
        typing(ui, "a")
        press(ui, Qt.Key.Key_Tab, "\t")
        typing(ui, "b")
        assert text(ui) == "a\tb" and js(ui, "document.activeElement.id") == "input"

    def test_escape_stops_the_run(self, ui):
        typing(ui, "one")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert session.get_active().is_generating
        press(ui, Qt.Key.Key_Escape)
        spin(lambda: not session.get_active().is_generating, 2000, "Esc 停止")

    def test_typing_is_noted_so_the_browser_gives_the_focus_back(self, ui, monkeypatch):
        from src.browser import page
        monkeypatch.setattr(page, "_user_typed_at", 0.0)
        time.sleep(0.35)
        typing(ui, "a")
        js(ui, "1")
        assert page.user_typing_recently()

    def test_a_very_long_draft_is_complete_when_sent(self, ui):
        """长文字不一字一报：点发送之前要先补报。"""
        ui.entry.setPlainText("x" * 30000)
        js(ui, "1")
        typing(ui, "yz")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert len(sent()) == 1 and sent()[0] == "x" * 30000 + "yz"


class TestInputMethod:
    def test_enter_while_choosing_a_word_does_not_send(self, ui):
        ime(ui, "ni")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert sent() == [] and ui.entry.toPlainText() == "", "还没选定的拼音不算打了字"
        ime(ui, "", "你")
        js(ui, "1")
        assert text(ui) == "你" and sent() == []
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert sent() == ["你"]

    def test_words_are_committed_one_after_another(self, ui):
        for pre, word in (("ni'hao", "你好"), ("shi'jie", "世界")):
            ime(ui, pre)
            ime(ui, "", word)
        ime(ui, "", "！")
        assert text(ui) == "你好世界！"

    def test_clearing_the_box_while_choosing_does_not_lose_what_comes_next(self, ui):
        """选字中途输入框被清空（等着发的那条发出去了）：之后打的字照样收得到。"""
        typing(ui, "a")
        ime(ui, "ni")
        js(ui, "1")
        ui.entry.clear()
        js(ui, "1")
        ime(ui, "", "你")
        typing(ui, "b")
        assert text(ui).endswith("b") and "a" not in text(ui)


# ── 粘贴、拖放 ──

class TestPaste:
    def test_image_becomes_a_thumbnail_and_can_be_removed(self, ui, monkeypatch):
        mime = QMimeData()
        img = QImage(600, 400, QImage.Format.Format_RGB32)
        img.fill(Qt.GlobalColor.blue)
        mime.setImageData(img)
        paste(ui, monkeypatch, mime)
        assert len(ui._pending_images) == 1 and text(ui) == ""
        assert js(ui, "document.querySelectorAll('.attach').length") == 1
        assert button(ui) == ["enabled", False], "只有图片也能发"
        click(ui, ".attach .x")
        assert ui._pending_images == [] and js(ui, "document.querySelectorAll('.attach').length") == 0
        assert button(ui) == ["disabled", True]

    def test_sending_only_a_picture_shows_the_stop_button(self, ui, files, monkeypatch):
        """清图片不会触发输入框的变化：发送键要自己重画，不然停在「排队发送」的箭头上。"""
        monkeypatch.setattr(agent, "current_model_supports_vision", lambda *a: True)
        ui._add_pending_image(str(files / "截图.png"))
        press(ui, Qt.Key.Key_Return, "\r")
        spin(lambda: ui._pending_images == [], 3000, "图片发出去")
        assert button(ui) == ["stop", False] and texts(ui, ".attach") == []

    def test_files_go_in_like_dropped_ones(self, ui, files, monkeypatch):
        typing(ui, "look")
        paste(ui, monkeypatch, urls(files / "报告.pdf", files / "notes.py", files / "截图.png"))
        lines = text(ui).splitlines()
        assert lines[:2] == ["look", os.path.normpath(str(files / "报告.pdf"))]
        assert lines[2:4] == ["[File: notes.py]", "print('hi')"]
        assert [os.path.basename(p) for p, _ in ui._pending_images] == ["截图.png"]

    def test_rich_text_is_pasted_plain_and_can_be_undone(self, ui, monkeypatch):
        mime = QMimeData()
        mime.setHtml("<b style='color:red'>红字</b>")
        mime.setText("红字\n<b>第二行</b>")
        typing(ui, "ab")
        press(ui, Qt.Key.Key_Left)
        paste(ui, monkeypatch, mime)
        assert text(ui) == "a红字\n<b>第二行</b>b", "贴在光标处"
        press(ui, Qt.Key.Key_Z, "\x1a", Qt.KeyboardModifier.ControlModifier)
        assert text(ui) == "ab"


class TestContextMenu:
    def _choose(self, ui, monkeypatch, wanted, selector="#input"):
        """在框上点右键，选 wanted 那一项；返回整份菜单 [(文字, 能不能点)]。"""
        from src.ui import context_menus
        seen, real = [], context_menus.make_menu

        def make(parent):
            menu = real(parent)

            def pick(*_a):                       # 真的 exec 会停在那儿等人点
                for a in menu.actions():
                    if a.text():
                        seen.append((a.text().split("\t")[0], a.isEnabled()))
                        if seen[-1] == (wanted, True):
                            a.trigger()
            menu.exec = pick
            return menu
        monkeypatch.setattr(context_menus, "make_menu", make)
        js(ui, f"(document.querySelector({selector!r}).dispatchEvent(new MouseEvent('contextmenu', {{bubbles: true, cancelable: true, clientX: 50, clientY: 50}})), 1)")
        for _ in range(3):
            js(ui, "1")
        return dict(seen)

    def test_same_items_as_the_qt_box_and_they_work(self, ui, monkeypatch, files):
        typing(ui, "ab")
        items = self._choose(ui, monkeypatch, "全选")
        assert list(items) == ["撤销", "重做", "剪切", "复制", "粘贴", "全选"] and not items["复制"] and not items["剪切"]
        assert js(ui, "(e => e.selectionEnd - e.selectionStart)(document.getElementById('input'))") == 2
        monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: FakeClipboard(urls(files / "截图.png"))))
        self._choose(ui, monkeypatch, "粘贴")
        assert len(ui._pending_images) == 1 and text(ui) == "ab", "右键粘贴和 Ctrl+V 走同一条路"


class TestDrop:
    def _drop(self, ui, mime):
        """从窗口最外层进来，和系统拖放同一条路：落在网页上的也要由主窗口接。"""
        top = ui.windowHandle()
        at = QPointF(ui.chat_area.mapTo(ui, QPoint(300, ui.chat_area.height() - 60)))
        args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(top, QDragEnterEvent(at.toPoint(), *args))
        QApplication.sendEvent(top, QDropEvent(at, *args))

    def test_dropping_on_the_page_reaches_the_window(self, ui, files):
        typing(ui, "ab")
        press(ui, Qt.Key.Key_Left)
        js(ui, "1")
        self._drop(ui, urls(files / "报告.pdf", files / "截图.png"))
        js(ui, "1")
        assert text(ui).splitlines() == ["ab", os.path.normpath(str(files / "报告.pdf"))], "拖进来的接在最后"
        assert len(ui._pending_images) == 1
        assert js(ui, "document.activeElement.id") == "input"


# ── 焦点、和 Python 改草稿 ──

class TestDraft:
    def test_words_typed_while_a_message_is_being_sent_are_kept(self, ui):
        """按下 Enter 到 Python 清空之间还有几十毫秒：这时打的字不能跟着清掉。"""
        typing(ui, "one")
        assert text(ui) == "one"
        real = ui._send_message

        def slow():
            typing(ui, " two", wait=False)      # 已经在网页里了，Python 还没清空
            real()
        ui._send_message = slow
        try:
            press(ui, Qt.Key.Key_Return, "\r")
            js(ui, "1")
        finally:
            del ui._send_message
        assert sent() == ["one"] and text(ui) == " two"

    def test_a_late_report_of_the_old_text_is_ignored(self, ui):
        """刚清空，路上还有一份清空之前报的：收了的话发送键又亮，还能把同一句再发一遍。"""
        typing(ui, "hello")
        old = ui.entry._version
        ui.entry.clear()
        ui.web_composer._got_typed(old, "hello!")
        assert ui.entry.toPlainText() == "" and not ui._has_input
        assert text(ui) == "" and button(ui) == ["disabled", True]

    def test_focus_comes_back_to_the_box(self, ui):
        js(ui, "document.activeElement.blur() || 1")
        ui.settings_btn.setFocus()
        ui.entry.setFocus()
        js(ui, "1")
        typing(ui, "x")
        assert text(ui) == "x"

    def test_selected_words_in_the_box_do_not_bring_up_the_quote_bar(self, ui):
        typing(ui, "hello")
        js(ui, "(e => { e.select(); e.dispatchEvent(new MouseEvent('mouseup', {bubbles: true, button: 0})); return 1; })(document.getElementById('input'))")
        time.sleep(0.05)
        assert js(ui, "!!document.getElementById('bar')") is False


# ── 弹上来的列表和菜单 ──

@pytest.fixture()
def project(tmp_path, monkeypatch):
    """一个有几层目录的项目。"""
    for f in ("README.md", "src/app.py", "src/utils.py", "src/ui/theme.py", "node_modules/x.js"):
        (tmp_path / "proj" / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "proj" / f).write_text("x", encoding="utf-8")
    (tmp_path / "外面的.txt").write_text("x", encoding="utf-8")
    session.get_active().project = str(tmp_path / "proj")
    return tmp_path / "proj"


class TestCommands:
    def _write(self, isolated_memory, name, body):
        (isolated_memory / "commands").mkdir(exist_ok=True)
        (isolated_memory / "commands" / f"{name}.md").write_text(body, encoding="utf-8")

    def test_slash_lists_the_commands_and_escape_closes_it(self, ui, isolated_memory):
        self._write(isolated_memory, "review", "---\ndescription: 看改动 <b>\n---\n检查 $ARGUMENTS")
        typing(ui, "/")
        assert texts(ui, ".cname")[:3] == ["/compact", "/clear", "/plan"] and "/review" in texts(ui, ".cname")
        assert "看改动 <b>" in texts(ui, ".cdesc") and texts(ui, ".cgroup") == ["内置", "我的命令"]
        press(ui, Qt.Key.Key_Escape)
        assert texts(ui, ".cname") == [] and text(ui) == "/"

    def test_escape_on_the_list_does_not_stop_the_run(self, ui):
        typing(ui, "one")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        typing(ui, "/")
        assert texts(ui, ".cname")
        press(ui, Qt.Key.Key_Escape)
        js(ui, "1")
        assert session.get_active().is_generating
        press(ui, Qt.Key.Key_Escape)
        spin(lambda: not session.get_active().is_generating, 2000, "列表收起以后 Esc 才是停止")

    def test_typing_fast_still_runs_the_command(self, ui):
        """列表要问 Python，打得快时 Enter 比回答先到：不能把 /pl 当成消息发出去。"""
        typing(ui, "/pl", wait=False)
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        js(ui, "1")
        assert session.get_active().agent_mode == "plan" and sent() == [] and text(ui) == ""
        assert texts(ui, "#mode") == ["计划"]

    def test_picking_one_that_takes_arguments_waits_for_them(self, ui, isolated_memory):
        self._write(isolated_memory, "review", "检查 $ARGUMENTS")
        typing(ui, "/rev")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert text(ui) == "/review " and sent() == []
        typing(ui, "a.py")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert sent() == ["检查 a.py"] and texts(ui, ".cmd b") == ["/review"]

    def test_unknown_command_goes_out_as_typed(self, ui):
        typing(ui, "/zzz")
        assert texts(ui, ".cnone") == ["没有叫 /zzz 的命令，Enter 照原样发出去"]
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert sent() == ["/zzz"]

    def test_help_and_clear_run_locally(self, ui):
        first = session.get_active()
        typing(ui, "/help")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert "/compact" in texts(ui, ".notice")[-1] and text(ui) == "" and sent() == []
        typing(ui, "/clear")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert session.get_active() is not first and text(ui) == "" and texts(ui, ".notice") == []

    def test_compact_waits_for_the_run_and_keeps_what_was_typed(self, ui):
        typing(ui, "one")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        typing(ui, "/compact")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert text(ui) == "/compact" and "这一轮做完再 /compact" in ui.toasts[-1]
        assert session.get_active().input_queue["items"] == [], "内置命令不进排队"

    def test_last_row_opens_the_new_command_dialog(self, ui, monkeypatch):
        asked = []
        monkeypatch.setattr(ui, "_open_command_dialog", lambda **k: asked.append(k))
        typing(ui, "/fix")
        click(ui, ".commands .row:last-child")
        assert asked == [{"name": "fix"}] and texts(ui, ".commands") == []

    def test_dialogs_do_not_block_the_page(self, ui, monkeypatch):
        """对话框开着时（嵌套事件循环）网页照样报事情：直接在通道的调用里做的话全堵住（实测）。"""
        seen = []

        def dialog(**_k):
            typing(ui, "x", wait=False)
            spin(lambda: ui.entry.toPlainText() == "/fixx", 3000, "对话框开着时打的字")
            seen.append(1)
        monkeypatch.setattr(ui, "_open_command_dialog", dialog)
        typing(ui, "/fix")
        click(ui, ".commands .row:last-child")
        assert seen == [1]


class TestFiles:
    def test_going_into_folders_and_picking_a_file(self, ui, project):
        typing(ui, "look @")
        assert texts(ui, ".fname") == ["src", "README.md"], "文件夹在前，node_modules 不列"
        typing(ui, "s")
        assert texts(ui, ".fname") == ["src"]
        press(ui, Qt.Key.Key_Return, "\r")
        assert texts(ui, ".fname") == ["..", "ui", "app.py", "utils.py"]
        typing(ui, "ut")
        assert texts(ui, ".fname") == ["..", "utils.py"], "进了文件夹重新筛选"
        press(ui, Qt.Key.Key_Tab, "\t")
        js(ui, "1")
        assert text(ui) == "look @src/utils.py " and sent() == []
        assert texts(ui, ".behind mark") == ["@src/utils.py"]
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert sent()[0].startswith("look @src/utils.py") and "read_file" in sent()[0]

    def test_back_up_one_level(self, ui, project):
        typing(ui, "@")
        press(ui, Qt.Key.Key_Return, "\r")
        assert texts(ui, ".fname")[0] == ".."
        press(ui, Qt.Key.Key_Return, "\r")
        assert texts(ui, ".fname") == ["src", "README.md"]

    def test_list_follows_the_at_sign(self, ui, project):
        typing(ui, "x " * 12 + "@")
        gap = js(ui, "(() => { const l = document.querySelector('.list').getBoundingClientRect(), f = document.querySelector('.frame').getBoundingClientRect();"
                     " return [l.left - f.left, f.top - l.bottom]; })()")
        assert 100 < gap[0] < 400 and abs(gap[1] - 6) <= 1, gap

    @pytest.mark.parametrize("name", ["..", "../外面的.txt", "src/app.py", "C:/Windows/win.ini", "没有"])
    def test_the_page_cannot_name_other_places(self, ui, project, name):
        """只认刚列出来的那一层里的名字：页面就算被动了手脚也拼不出别处的路径。"""
        c = ui.web_composer
        c._got_askFiles("", True)
        ui.chat_area._queue.clear()
        c._got_pickFile(name)
        assert [op for op in ui.chat_area._queue if op[0] in ("files", "pickedFile")] == [] and c._files.dir == ""


class TestMenus:
    def test_model_menu_picks_with_a_number_key(self, ui, monkeypatch):
        from src import models
        menu = [("A 模型", "claude-code", "a", False), ("B 模型", "claude-code", "b", False)]
        monkeypatch.setattr(models, "MODEL_LIST", menu)
        monkeypatch.setattr(agent, "MODEL_LIST", menu)
        session.get_active().current_model_index = 0
        ui._refresh_model_btn()
        typing(ui, "hi")
        click(ui, "#model")
        assert texts(ui, ".mrow .mtext > span") == ["A 模型", "B 模型"] and texts(ui, ".mcheck") == ["✓"]
        press(ui, Qt.Key.Key_2, "2")
        js(ui, "1")
        assert session.get_active().current_model_index == 1 and texts(ui, "#model") == ["B 模型"]
        assert text(ui) == "hi", "数字键选菜单，不打进输入框"
        typing(ui, "x")
        assert text(ui) == "hix", "选完接着打字"

    def test_effort_and_unconfigured_models_are_one_level_down(self, ui, monkeypatch):
        from src import models
        menu = [("能想的", "ollama", "m", True), ("没填密钥的", "deepseek", "d", False)]
        monkeypatch.setattr(models, "MODEL_LIST", menu)
        monkeypatch.setattr(agent, "MODEL_LIST", menu)
        sess = session.get_active()
        sess.current_model_index, sess.reasoning_effort = 0, "high"
        ui._refresh_model_btn()
        assert texts(ui, "#model") == ["能想的 · 开"]
        click(ui, "#model")
        assert texts(ui, ".mrow .mtext > span") == ["能想的", "思考强度", "更多模型"] and texts(ui, ".mnum") == ["1", "›", "›"]
        click(ui, ".mrow:nth-of-type(3)")
        js(ui, "1")
        assert texts(ui, ".mtitle") == ["思考强度"] and texts(ui, ".mrow .mtext > span") == ["关", "开"]
        press(ui, Qt.Key.Key_1, "1")
        js(ui, "1")
        assert sess.reasoning_effort == "off" and texts(ui, "#model") == ["能想的 · 关"]
        click(ui, "#model")
        click(ui, ".mrow:last-child")
        js(ui, "1")
        click(ui, ".mrow")
        assert sess.current_model_index == 0 and "设置" in ui.toasts[-1], "没配好的不切过去，只说缺什么"

    def test_mode_menu_and_the_dangerous_one_asks_first(self, ui, monkeypatch):
        asked = []
        monkeypatch.setattr(ui, "_confirm_bypass_mode", lambda: asked.append(1) or len(asked) > 1)
        click(ui, "#mode")
        assert texts(ui, ".mrow .mtext > span") == ["自动", "手动", "接受编辑", "计划", "跳过权限确认"]
        press(ui, Qt.Key.Key_5, "5")
        js(ui, "1")
        assert asked == [1] and permission_modes.current(session.get_active()) != "bypass", "取消就不切"
        click(ui, "#mode")
        click(ui, ".mrow:last-child")
        assert permission_modes.current(session.get_active()) == "bypass"
        assert js(ui, "!!document.querySelector('#mode .warn')")

    def test_escape_on_a_menu_does_not_stop_the_run(self, ui):
        typing(ui, "one")
        press(ui, Qt.Key.Key_Return, "\r")
        click(ui, "#mode")
        press(ui, Qt.Key.Key_Escape)
        assert texts(ui, ".menu") == [] and session.get_active().is_generating

    def test_plus_menu(self, ui, monkeypatch):
        picked = []
        monkeypatch.setattr(ui, "_pick_image", lambda: picked.append("图片"))
        monkeypatch.setattr(ui, "_add_project", lambda: picked.append("项目"))
        click(ui, "#plus")
        assert texts(ui, ".mrow .mtext > span") == ["上传图片", "导入项目"]
        click(ui, ".mrow")
        click(ui, "#plus")
        click(ui, ".mrow:last-child")
        assert picked == ["图片", "项目"]

    def test_knowledge_base_has_no_mode_and_no_attachments(self, ui):
        session.get_active().session_kind = "rag"
        ui._sync_header_from_session()
        assert texts(ui, "#mode") == [] and js(ui, "document.getElementById('plus').disabled")
        session.get_active().session_kind = "code"
        ui._sync_header_from_session()
        assert texts(ui, "#mode") == ["手动"] and not js(ui, "document.getElementById('plus').disabled")


# ── 引用、空白页、会话 ──

class TestQuotes:
    def test_quote_cards_are_sent_with_the_text(self, ui):
        for i in range(6):
            ui.context_menu_quote(f"第 {i} 段")
        assert texts(ui, ".qtext") == [f"第 {i} 段" for i in range(5)] and "最多引用 5 段" in ui.toasts[-1]
        for _ in range(3):
            click(ui, ".qcard .x")
        assert texts(ui, ".qtext") == ["第 3 段", "第 4 段"] and button(ui) == ["enabled", False]
        typing(ui, "why")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert sent() == ["> 第 3 段\n\n> 第 4 段\n\nwhy"] and texts(ui, ".qtext") == []

    def test_quote_button_on_the_selection_adds_a_card(self, ui):
        ui.chat_area.finalize_markdown("<p>要引用的话</p>")
        js(ui, "(getSelection().selectAllChildren(document.querySelector('.md p')),"
               " document.querySelector('.md p').dispatchEvent(new MouseEvent('mouseup', {bubbles: true, button: 0})), 1)")
        spin(lambda: js(ui, "!!document.getElementById('bar')"), 2000, "浮条")
        click(ui, "#bar button")
        assert texts(ui, ".qtext") == ["要引用的话"]
        typing(ui, "x")
        assert text(ui) == "x", "引用完接着打字"


class TestWelcome:
    def test_suggestion_fills_the_box_and_sending_replaces_the_page(self, ui, monkeypatch):
        monkeypatch.setattr(agent, "has_usable_model", lambda: True)
        ui._show_empty_state()
        tips = texts(ui, ".tip .long")
        assert len(tips) == 4
        click(ui, ".tip")
        assert text(ui) == tips[0] and button(ui) == ["enabled", False]
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert texts(ui, ".welcome") == [] and texts(ui, ".bubble") == [tips[0]]

    def test_without_a_model_it_points_to_the_settings(self, ui, monkeypatch):
        opened = []
        monkeypatch.setattr(agent, "has_usable_model", lambda: False)
        monkeypatch.setattr(ui, "_open_settings_menu", lambda: opened.append(1))
        ui.chat_area.settings_requested.disconnect()
        ui.chat_area.settings_requested.connect(ui._open_settings_menu)
        ui._show_empty_state()
        assert texts(ui, ".tip .long") == [] and "还没有可用模型" in texts(ui, ".welcome")[0]
        click(ui, ".tip")
        assert opened == [1]

    def test_lists_open_over_the_welcome_page(self, ui):
        """空白页原来是盖在网页上面的 Qt 控件，会挡住从输入框弹上来的列表。"""
        ui._show_empty_state()
        typing(ui, "/")
        assert js(ui, "(r => !!document.elementFromPoint(r.left + 20, r.top + 20).closest('.commands'))(document.querySelector('.commands').getBoundingClientRect())")
        assert not hasattr(ui, "empty_state")


class TestSessions:
    def _saved(self, title):
        s = session.Session()
        s.chat_history = [SystemMessage(content="s"), HumanMessage(content=title)]
        memory.save_session(session=s)
        return s.current_session_id

    def test_the_draft_stays_when_switching_sessions(self, ui, files):
        """草稿、引用、图片是输入框的，不跟着会话走（和 Qt 版一样）。"""
        other = self._saved("另一个")
        typing(ui, "draft")
        ui.context_menu_quote("引用")
        ui._add_pending_image(str(files / "截图.png"))
        ui._load_session(other)
        assert text(ui) == "draft" and texts(ui, ".qtext") == ["引用"] and texts(ui, ".attach .name") == ["截图.png"]
        assert button(ui) == ["enabled", False] and texts(ui, ".bubble") == ["另一个"]

    def test_remote_message_leaves_the_draft_alone(self, ui):
        typing(ui, "mine")
        ui.submit_from_remote("手机上发的")
        spin(lambda: sent() == ["手机上发的"], 3000, "手机消息")
        assert text(ui) == "mine" and button(ui) == ["queue", False]

    def test_everything_is_redrawn_after_the_page_reloads(self, ui, files):
        typing(ui, "draft")
        ui.context_menu_quote("引用")
        ui._add_pending_image(str(files / "截图.png"))
        ui.chat_area._ready = False
        ui.chat_area._queue.clear()
        ui.chat_area._recover()
        spin(lambda: ui.chat_area._ready, 15000, "重新加载")
        assert text(ui) == "draft" and texts(ui, ".qtext") == ["引用"] and texts(ui, ".attach .name") == ["截图.png"]
        assert button(ui) == ["enabled", False] and texts(ui, "#mode") == ["手动"]
        ui.entry.setFocus()
        js(ui, "1")
        typing(ui, "!")
        assert text(ui) == "draft!"

    def test_clearing_the_messages_does_not_drop_what_the_box_was_told(self, ui):
        """切会话会清消息区：排着没发出去的操作里，输入区的那几条不能跟着丢。"""
        ui.entry.setPlainText("x")
        ui.chat_area.clear()
        assert value(ui) == "x"


# ── 排队面板 ──

class TestQueuePanel:
    def _queue(self, ui, *more):
        typing(ui, "one")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        for t in more:
            ui.entry.setPlainText(t)
            press(ui, Qt.Key.Key_Return, "\r")
            js(ui, "1")
        return session.get_active().input_queue["items"]

    def _action(self, ui, row, name):
        click_nth = f"[...document.querySelectorAll('.qrow')][{row}]"
        js(ui, f"([...{click_nth}.querySelectorAll('.qact')].find(b => b.textContent === {name!r}).click(), 1)")
        js(ui, "1")

    def test_rows_show_quotes_apart_and_can_be_deleted(self, ui):
        items = self._queue(ui, "> 引用\n\n> 再一段\n\n问题", "third")
        assert texts(ui, ".qhead b") == ["排队 2 条"]
        assert texts(ui, ".qquote") == ["引用"] and texts(ui, ".qmore") == ["等 2 段"] and texts(ui, ".qbody") == ["问题", "third"]
        self._action(ui, 0, "删除")
        assert [it["text"] for it in items] == ["third"] and texts(ui, ".qbody") == ["third"]

    def test_editing_in_place_sends_the_new_text(self, ui):
        self._queue(ui, "two")
        self._action(ui, 0, "编辑")
        assert js(ui, "document.activeElement.value") == "two"
        finish_run(ui)
        spin(lambda: not session.get_active().is_generating, 3000, "第一轮结束")
        js(ui, "1")
        assert sent() == ["one"], "正在改的这条不能按原文发出去"
        typing(ui, "!")
        press(ui, Qt.Key.Key_Return, "\r")
        spin(lambda: sent() == ["one", "two!"], 5000, "改过的发出去")
        assert js(ui, "document.activeElement.id") == "input"

    def test_switching_sessions_while_editing_gives_it_back(self, ui):
        items = self._queue(ui, "two")
        first = session.get_active()
        self._action(ui, 0, "编辑")
        ui._new_chat()
        assert items[0]["state"] == input_queue.QUEUED and items[0]["text"] == "two" and session.get_active() is not first
        assert texts(ui, ".queue") == [] and "排队消息的修改没有保存" in ui.toasts

    def test_the_edit_box_has_the_text_menu_too(self, ui, monkeypatch):
        self._queue(ui, "two")
        self._action(ui, 0, "编辑")
        items = TestContextMenu()._choose(ui, monkeypatch, "全选", ".qedit textarea")
        assert "粘贴" in items and js(ui, "(e => e.selectionEnd - e.selectionStart)(document.querySelector('.qedit textarea'))") == 3

    def test_send_this_one_now(self, ui):
        self._queue(ui, "two", "three")
        self._action(ui, 1, "立即发送")
        finish_run(ui)
        spin(lambda: sent() == ["one", "three"], 5000, "先发第二条")
        assert texts(ui, ".qhead b") == ["已暂停"] and texts(ui, ".qlabel") == ["运行中"]

    def test_paused_queue_goes_on_after_resume(self, ui):
        self._queue(ui, "two")
        press(ui, Qt.Key.Key_Escape)
        spin(lambda: not session.get_active().is_generating, 2000, "Esc 停止")
        finish_run(ui)
        spin(lambda: texts(ui, ".qhead b") == ["已暂停"], 5000, "停止后暂停")
        assert sent() == ["one"]
        click(ui, ".qresume")
        spin(lambda: sent() == ["one", "two"], 5000, "继续发送")

    def test_a_broken_attachment_can_be_retried(self, ui, files):
        typing(ui, "one")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        ui._add_pending_image(str(files / "截图.png"))
        typing(ui, "pic")
        press(ui, Qt.Key.Key_Return, "\r")
        js(ui, "1")
        assert texts(ui, ".qbody") == ["pic　图片 ×1"] and texts(ui, ".attach") == []
        (files / "截图.png").unlink()
        finish_run(ui)
        spin(lambda: texts(ui, ".qlabel") == ["已暂停"], 5000, "图片没了就扣下")
        assert sent() == ["one"] and texts(ui, ".qnote")[0]
        self._action(ui, 0, "重试")
        assert "仍不能派发" in ui.toasts[-1]


# ── 和外面几块的关系 ──

class TestAround:
    @pytest.mark.parametrize("width", [1100, 1600, 760])
    def test_box_lines_up_with_the_messages(self, ui, width):
        ui.resize(width, 700)
        ui.chat_area.handle("m\n", "ai_label")
        ui.chat_area.finalize_markdown("<p>" + "很长的一段。" * 60 + "</p>")
        try:
            js(ui, "1")
            spin(lambda: js(ui, "innerWidth") == ui.chat_area.width(), 3000, "网页跟着窗口变宽")
            edges = js(ui, "['.md', '.frame'].map(s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.right]; })")
            assert max(abs(a - b) for a, b in zip(*edges)) <= 1, edges
        finally:
            ui.resize(1100, 760)

    def test_back_to_the_bottom(self, ui):
        ui.chat_area.append_user_text("\n".join(f"第 {i} 行" for i in range(120)))
        ui.chat_area.scroll_to_end()
        assert js(ui, "!!document.getElementById('toEnd')") is False
        js(ui, "(s => { s.scrollTop = 0; s.dispatchEvent(new Event('scroll')); return 1; })(document.getElementById('scroll'))")
        spin(lambda: js(ui, "!!document.getElementById('toEnd')"), 2000, "往上翻了露出来")
        assert not ui.scroll_bottom_btn.isVisible(), "Qt 那个不再出来，免得盖住列表"
        click(ui, "#toEnd")
        spin(lambda: not js(ui, "!!document.getElementById('toEnd')"), 2000, "回到底部")

    def test_confirm_card_sits_below_the_page_and_answers_to_keys(self, ui):
        """确认类卡片还是 Qt 的（下一步换），先放在网页下面：能确认、能拒绝，收起后不留空。"""
        typing(ui, "hi")
        height = ui.chat_area.height()
        for key, allow in ((Qt.Key.Key_1, True), (Qt.Key.Key_Escape, False)):
            result, done = {"_session": session.get_active(), "kind": "command", "destructive": False}, threading.Event()
            ui._on_confirm_request("git status", result, done)
            QApplication.processEvents()
            card = ui.command_confirm_bar
            assert card.isVisible() and card.mapTo(ui, QPoint(0, 0)).y() >= ui.chat_area.mapTo(ui, QPoint(0, ui.chat_area.height())).y()
            assert QApplication.focusWidget() is card
            QApplication.sendEvent(card, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
            assert done.is_set() and bool(result.get("allow")) is allow
            spin(lambda: ui.chat_area.height() == height, 2000, "卡收起后网页恢复原来的高度")
        assert text(ui) == "hi"

    @pytest.mark.parametrize("height", [760, 761])
    def test_bottom_border_is_off_the_page_edge(self, ui, height):
        """缩放 150% 时网页高度可能差半个物理像素：边框贴着网页底边画就整条被裁掉（最大化时用户实测）。"""
        ui.resize(1100, height)
        try:
            spin(lambda: js(ui, "innerHeight") == ui.chat_area.height(), 2000, "网页跟着窗口变高")
            assert js(ui, "innerHeight - document.querySelector('.frame').getBoundingClientRect().bottom") >= 2
        finally:
            ui.resize(1100, 760)

    def test_the_box_stays_whole_when_the_page_is_squeezed(self, ui):
        """窗口不高、排队面板开着，下面又出来一张高的确认卡：先压排队面板，输入框和发送键总是完整的。"""
        q = session.get_active().input_queue
        q["items"] += [input_queue.new_queue_item(f"第 {i} 条", []) for i in range(4)]
        ui._refresh_queue_panel()
        full = js(ui, "document.querySelector('.queue').offsetHeight")
        ui.chat_area.setMaximumHeight(200)
        try:
            spin(lambda: js(ui, "innerHeight") == 200, 2000, "网页被挤矮")
            frame = js(ui, "(r => [r.top, r.bottom])(document.querySelector('.frame').getBoundingClientRect())")
            assert frame[0] >= 0 and frame[1] <= 200 and js(ui, "document.querySelector('.queue').offsetHeight") < full
        finally:
            ui.chat_area.setMaximumHeight(16777215)

    def test_theme_reaches_the_box(self, ui):
        from src.ui.theme import THEMES
        try:
            for _ in range(2):
                ui._toggle_theme()
                want = THEMES[ui.theme]["input_bg"]
                assert js(ui, "getComputedStyle(document.documentElement).getPropertyValue('--input-bg')") == want
        finally:
            js(ui, "1")
