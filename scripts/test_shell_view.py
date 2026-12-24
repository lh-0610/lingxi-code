"""界面画在外壳里的主窗口（src/shell/app.py、src/ui/shell_view.py）：真窗口、假的外壳那头，不起 Electron。
在没有 Qt 的进程里跑（conftest.NO_QT_FILES），和外壳的后台一样。

要紧的两件：**没有人能点的时候一律不算同意**（断线、页面崩了、画不出来、没有界面可问），**对不上号的点击不收**。
真起一个后台进程的在 test_shell_run.py，真起 Electron 的在 test_shell_electron.py。
"""
import json
import os

import pytest

from card_helpers import KINDS, ask_in_worker, assert_let_go, show
from src import agent, loop, pdf_web, permission_rules, session, state
from src.loop_plain import loop as thread

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class Wire:
    """外壳那头：记下后台说了什么。"""

    def __init__(self):
        self.first_page, self.said = "page-one", []

    def send(self, line):
        assert "\n" not in line, "一条就是一行"
        self.said.append(json.loads(line))

    def tell(self, **words):
        self.send(json.dumps(words, ensure_ascii=False))

    def ops(self, name):
        return [op for m in self.said for op in m.get("ops", ()) if op[0] == name]

    def told(self, key):
        return [m[key] for m in self.said if key in m]


def spin(until, ms=5000, what=""):
    wait, over = loop.EventLoop(), loop.Timer(singleShot=True, interval=ms)
    over.start()
    while not until():
        assert over.isActive(), f"等不到：{what}"
        loop.Timer.singleShot(5, wait.quit)
        wait.exec()


@pytest.fixture(scope="module")
def window():
    mp = pytest.MonkeyPatch()
    from src import mcp_client, models, tools
    from src.browser import shell_engine
    from src.shell.app import ShellApp
    from src.ui import dialogs, shell_clipboard, shell_files
    mp.setattr(shell_clipboard, "quiet", True)           # 不碰用户的剪贴板

    def _forbidden(*a, **k):
        raise AssertionError("测试不许调用真实模型")
    mp.setattr(models, "_create_llm", _forbidden)
    mp.setattr(mcp_client, "init_mcp", lambda: None)
    mp.setattr(tools, "get_mcp_tools", lambda: [])
    mp.setattr(agent, "_BOUND_LLM_CACHE", {})
    mp.setattr(ShellApp, "_show_current_model_config_warning", lambda self: None)
    wire = Wire()
    w = ShellApp(wire)
    w.wire = wire
    w.resize(1100, 760)
    w.show()
    yield w
    shell_files.uninstall()
    shell_engine.uninstall()
    dialogs.page = pdf_web.outside = None
    if state.ui_ref is w:
        state.ui_ref = None
    w.chat_area.shutdown()
    w.hide()
    w.deleteLater()
    thread.spin_once()
    mp.undo()


@pytest.fixture()
def ui(window, isolated_memory, monkeypatch):
    """页面开着、没有卡、会话干净。"""
    from src import config
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    w = window
    state.ui_ref = w
    view, cards = w.chat_area, w.web_composer.cards
    view._crashes.clear()
    view._load()
    post(w, t="ready")
    cards.gone = ""
    w.wire.said.clear()
    yield w
    w._cards.closed = w.web_popups.desk.closed = w.printer._closed = False
    w._quitting = False
    w._cards.release_all()
    for sess in session.live_sessions():
        w._cards.release_docked(sess)
        sess.stop_flag = False
        for allowed in (sess.command_prefix_allowlist, sess.edit_path_allowlist):
            allowed.clear()


def post(w, page=None, **event):
    """网页发回来的一条。"""
    w.heard(json.dumps({"n": w.chat_area._page_id if page is None else page, "post": json.dumps(event, ensure_ascii=False)}))


def shown(w):
    """网页上现在有哪几张卡。"""
    spin(lambda: w.chat_area._queue == [], what="送出去")
    got = w.wire.ops("waitCards")
    return got[-1][1] if got else []


def card_id(w, kind):
    return w._cards.open[kind].id


# ── 点击 ──

def test_the_press_on_the_page_is_what_decides(ui):
    holder, done = show(ui, "command", session.get_active())
    card = shown(ui)[0]
    assert card["kind"] == "command" and not done.is_set()
    post(ui, t="cardPress", id=card["id"], action="allow")
    assert done.is_set() and holder["allow"] is True


def test_a_press_from_a_page_that_is_gone_does_not_count(ui):
    """页面重新加载过、后台重新起过：旧页面路上的那一下，不能落到现在这张卡上。"""
    old = ui.chat_area._page_id
    holder, done = show(ui, "command", session.get_active())
    ui.chat_area._load()
    assert ui.wire.told("load") == [ui.chat_area._page_id] != [old]
    post(ui, page=old, t="cardPress", id=card_id(ui, "command"), action="allow")
    post(ui, page="", t="cardPress", id=card_id(ui, "command"), action="allow")
    assert not done.is_set()


@pytest.mark.parametrize("wrong", [{"id": "0" * 16, "action": "allow"}, {"action": "yes"}, {"action": "remember"}])
def test_a_press_that_does_not_match_does_not_count(ui, wrong):
    holder, done = show(ui, "command", session.get_active(), destructive=True)
    post(ui, t="cardPress", **{"id": card_id(ui, "command"), **wrong})
    assert not done.is_set() and permission_rules.list_rules() == []


def test_what_the_page_says_is_never_taken_as_the_shell_talking(ui):
    holder, done = show(ui, "command", session.get_active())
    for raw in ('{"quit":true}', '{"t":"ready"}\n{"quit":true}', '[]', 'null', '{"t":"__class__"}'):
        ui.heard(json.dumps({"n": ui.chat_area._page_id, "post": raw}))
    assert not getattr(ui, "_quitting", False) and not done.is_set()


# ── 没有人能点了 ──

@pytest.mark.parametrize("kind", KINDS)
def test_the_page_crashing_lets_the_card_go(ui, kind):
    holder, done = show(ui, kind, session.get_active())
    ui.heard(json.dumps({"gone": "crashed", "n": ui.chat_area._page_id}))
    assert_let_go(kind, holder, done)
    again, again_done = show(ui, kind, session.get_active())
    assert_let_go(kind, again, again_done)               # 页面还没回来：来一张放一张
    spin(lambda: ui.wire.told("load"), what="重新加载")
    post(ui, t="ready")
    fresh, fresh_done = show(ui, kind, session.get_active())
    assert not fresh_done.is_set() and [c["kind"] for c in shown(ui)] == [kind], "页面回来了，照常问"


def test_a_crash_of_an_older_page_is_not_this_one(ui):
    holder, done = show(ui, "command", session.get_active())
    ui.heard(json.dumps({"gone": "crashed", "n": "older"}))
    assert not done.is_set()


@pytest.mark.parametrize("kind", KINDS)
def test_a_card_the_page_never_draws_is_let_go(ui, kind):
    holder, done = show(ui, kind, session.get_active())
    ui.web_composer.cards._wait.timeout.emit()
    assert_let_go(kind, holder, done)


def test_a_page_that_keeps_crashing_says_so(ui):
    for _ in range(4):
        ui.heard(json.dumps({"gone": "crashed", "n": ui.chat_area._page_id}))
        thread.spin_once()
    assert ui.wire.told("lost") == ["页面反复崩溃"]
    holder, done = show(ui, "command", session.get_active())
    assert_let_go("command", holder, done)
    ui.heard('{"reload": true}')
    post(ui, t="ready")
    _holder, done = show(ui, "command", session.get_active())
    assert not done.is_set() and shown(ui)


@pytest.mark.parametrize("kind", KINDS)
def test_losing_the_shell_lets_everything_go(ui, monkeypatch, kind):
    """显示着的、停靠在后台会话上的、之后才到的：都不算同意，也都不再等。"""
    quits = []
    monkeypatch.setattr(loop, "quit_app", lambda *a: quits.append(1))
    here, other = session.get_active(), session.Session()
    key = session.register(other)
    try:
        front, back = show(ui, kind, here), show(ui, kind, other)
        assert other.pending_confirm is not None
        ui.close_down("外壳那头断开了")
        for holder, done in (front, back, show(ui, kind, here), show(ui, kind, other)):
            assert_let_go(kind, holder, done)
        assert here.stop_flag and other.stop_flag and quits
    finally:
        session.drop(key)


def test_a_worker_waiting_for_the_answer_gets_no(ui, isolated_memory, monkeypatch):
    monkeypatch.setattr(loop, "quit_app", lambda *a: None)
    sess = session.get_active()
    first, got = ask_in_worker(ui, sess, str(isolated_memory), lambda: ui.confirm_command("del important.txt"))
    spin(lambda: ui._cards.open, what="弹卡")
    ui.heard('{"quit": true}')
    first.join(5)
    late, got_late = ask_in_worker(ui, sess, str(isolated_memory), lambda: ui.confirm_edit("a.py", "+x"))
    spin(lambda: got_late, what="之后来的也马上有结果")
    assert got == [(False, "")] and got_late == [(False, "")]


# ── 没有界面可问的 ──
#
# 以前后台里是真的 Qt（offscreen），没换成网页的 Qt 弹窗开了也没人看得见，由 shell_guard 逐个取消；这一节测的是「当场回来、
# 算没同意」。现在这个进程里没有 Qt，那样的弹窗开不出来，谁想开在 import 那里就报错，走不到「被当成同意」。网页弹的框、登录、下载
# 有了自己的界面（test_shell_site.py），剩下要守的是：那个网页的标签不在了，照样当场算没同意。退出前的那一问画在网页里
# （test_shell_tray.py），设置、角色、钩子、命令这些表单也是（test_shell_settings.py）。

def test_a_question_nobody_can_see_is_a_no(ui):
    """网页弹的框、要的登录、要下载，可是没有那个网页的标签可以画：当场算没同意，不等。"""
    turned = []
    loop.Timer.singleShot(0, lambda: turned.append(1))
    engine = ui.wire.site
    kinds = ("alert", "confirm", "prompt", "auth", "download")
    for n, kind in enumerate(kinds):
        engine._open_asks[n] = words = {"ask": n, "tab": 5, "kind": kind, "url": "https://a.b/", "text": "x"}
        engine._ask_user(words)
    assert [m for m in ui.wire.told("site") if "answer" in m] == [{"answer": n, "value": None} for n in range(len(kinds))]
    assert not turned, "当场就回来了，没有进嵌套事件循环"
    assert engine._open_asks == {}


@pytest.mark.parametrize("name", ["PySide6", "PySide6.QtWidgets", "PySide6.QtGui", "PySide6.QtCore", "PySide6.QtWebEngineCore", "shiboken6"])
def test_there_is_no_qt_here(ui, name):
    """谁硬要用就当没装：Qt 的弹窗、菜单、选文件开不出来，不会停在那里等一个看不见的回答，更不会被当成同意。"""
    import importlib
    import sys
    with pytest.raises(ImportError, match="没有 Qt"):
        importlib.import_module(name)
    ui._toggle_debug_inspector()
    ui._toggle_debug_inspector()
    ui._open_background_panel()
    ui.file_panel.close_all()
    assert not [m for m in sys.modules if m.partition(".")[0] in ("PySide6", "shiboken6")]


def test_the_qt_dialogs_cannot_be_opened(ui):
    """以前是 test_every_dialog_class_goes_the_same_way：设置、退出确认这些 Qt 表单当场按取消关掉。"""
    for module in ("settings_dialog", "dialog_cards", "browser_dialogs", "hook_dialog", "widgets"):
        with pytest.raises(ImportError, match="没有 Qt"):
            __import__(f"src.ui.{module}", fromlist=["x"])


def test_the_qt_overlays_are_not_opened(ui):
    """搜索框、大图：都交给网页画，窗口上什么都不留（以前留着的话会接走 Esc 和键盘）。"""
    import io

    from PIL import Image
    ui._toggle_search()
    png = io.BytesIO()
    Image.new("RGB", (4, 4)).save(png, "PNG")
    ui._show_image_dialog(png.getvalue())
    assert getattr(ui, "_search_widget", None) is None and getattr(ui, "_image_overlay", None) is None
    spin(lambda: ui.wire.ops("searchBar") and ui.wire.ops("popup"), what="都交给网页画")
    top = ui.web_popups.desk.top
    assert top.kind == "picture" and ui.wire.told("blocked") == []
    ui.web_popups.desk.dismiss(top.id)
    ui._toggle_debug_inspector()
    ui._toggle_debug_inspector()
    assert ui.wire.told("blocked") == []


# ── 别的 ──

def test_the_layout_follows_the_shells_window(ui):
    ui.heard('{"size": [900, 640]}')
    assert (ui.width(), ui.height()) == (900, 640)
    ui._toggle_sidebar()
    spin(lambda: ui.wire.ops("layout"), what="说一次摆法")
    assert ui.wire.ops("layout")[-1][4] == 0, "侧栏收起了"
    ui._toggle_sidebar()
    assert ui.chat_area.buttons_width == 138


def test_copy_goes_to_the_shell_and_paste_reads_the_system(ui, monkeypatch):
    from src.ui import shell_clipboard
    post(ui, t="copy", text="复制的字")
    assert ui.wire.told("clip") == ["复制的字"]
    pulled = []
    monkeypatch.setattr(shell_clipboard, "pull", lambda: pulled.append(1))
    monkeypatch.setattr(ui, "_paste_attachments", lambda: True)
    post(ui, t="typed", n=0, text="x")
    assert not pulled, "别的时候不读剪贴板"
    post(ui, t="paste")
    assert pulled == [1]


def test_opening_a_link_is_left_to_the_shell(ui):
    from src.ui import desktop
    desktop.open_url("https://example.com/a?b=1")
    desktop.open_path(ROOT)
    assert ui.wire.told("open") == ["https://example.com/a?b=1", ROOT.replace("\\", "/")]
