"""界面画在外壳里的主窗口（src/ui/shell_view.py、shell_guard.py）：真窗口、假的外壳那头，不起 Electron。

要紧的两件：**没有人能点的时候一律不算同意**（断线、页面崩了、画不出来、弹窗看不见），**对不上号的点击不收**。
真起一个后台进程的在 test_shell_run.py，真起 Electron 的在 test_shell_electron.py。
"""
import gc
import json
import os
import subprocess
import sys

import pytest
from PySide6.QtCore import QEvent, QEventLoop, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QWidget

from src import agent, pdf_web, permission_rules, session, state
from test_card_window_rules import KINDS, ask_in_worker, assert_let_go, show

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
    loop, over = QEventLoop(), QTimer(singleShot=True, interval=ms)
    over.start()
    while not until():
        assert over.isActive(), f"等不到：{what}"
        QTimer.singleShot(5, loop.quit)
        loop.exec()


@pytest.fixture(scope="module")
def window():
    app = QApplication.instance() or QApplication(["x", "-platform", "offscreen"])      # 用参数：用例自己起的子进程不受影响
    assert app.platformName() == "offscreen", "不然会真的开窗口、改用户的剪贴板"
    mp = pytest.MonkeyPatch()
    from src import mcp_client, models, tools
    from src.ui import dialogs, shell_files, shell_guard
    from src.ui.chat_window import ChatUI
    from src.ui.shell_view import ShellUI

    def _forbidden(*a, **k):
        raise AssertionError("测试不许调用真实模型")
    mp.setattr(models, "_create_llm", _forbidden)
    mp.setattr(mcp_client, "init_mcp", lambda: None)
    mp.setattr(tools, "get_mcp_tools", lambda: [])
    mp.setattr(agent, "_BOUND_LLM_CACHE", {})
    mp.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    mp.setattr(QDesktopServices, "openUrl", QDesktopServices.openUrl)
    wire = Wire()
    w = ShellUI(wire)
    w.wire = wire
    w.resize(1100, 760)
    w.show()
    yield w
    shell_guard.uninstall()
    shell_files.uninstall()
    dialogs.page = pdf_web.outside = None
    if state.ui_ref is w:
        state.ui_ref = None
    w.chat_area.shutdown()
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    gc.collect()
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
        QApplication.processEvents()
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
    monkeypatch.setattr(QApplication, "quit", lambda *a: quits.append(1))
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
    monkeypatch.setattr(QApplication, "quit", lambda *a: None)
    sess = session.get_active()
    first, got = ask_in_worker(ui, sess, str(isolated_memory), lambda: ui.confirm_command("del important.txt"))
    spin(lambda: ui._cards.open, what="弹卡")
    ui.heard('{"quit": true}')
    first.join(5)
    late, got_late = ask_in_worker(ui, sess, str(isolated_memory), lambda: ui.confirm_edit("a.py", "+x"))
    spin(lambda: got_late, what="之后来的也马上有结果")
    assert got == [(False, "")] and got_late == [(False, "")]


# ── 看不见的 Qt 弹窗 ──

def _menu(w):
    from PySide6.QtWidgets import QMenu
    menu, picked = QMenu(w), []
    menu.addAction("删除").triggered.connect(lambda: picked.append(1))
    got = menu.exec()
    menu.deleteLater()
    return picked or got


def _dialogs(w):
    """还没换成网页的 Qt 弹窗，和「没同意」时各自该是什么。加了新的弹窗要补进来。换掉了的在 test_shell_popups.everything。"""
    from src.ui import browser_dialogs, hook_dialog, slash_menu
    from src.ui.settings_dialog import SettingsDialog, _CustomModelEditor
    from src.ui.widgets import QuitConfirmDialog

    def run(make):
        def go():
            dlg = make()
            try:
                return dlg.exec()
            finally:
                dlg.deleteLater()
        return go
    no = QDialog.Rejected
    return {
        "设置": (run(lambda: SettingsDialog(w)), no),
        "自定义模型": (run(lambda: _CustomModelEditor(w, {})), no),
        "钩子": (run(lambda: hook_dialog.HookDialog(w)), no),
        "自定义命令": (run(lambda: slash_menu.CommandDialog(w)), no),
        "退出前确认": (run(lambda: QuitConfirmDialog("1 个对话还在运行", w)), no),
        "网页的弹框": (run(lambda: browser_dialogs.PageDialog(w, "alert", "https://a.b", "x")), no),
        "网页要登录": (run(lambda: browser_dialogs.AuthDialog(w, "a.b", "")), no),
        "没走公共入口的菜单": (lambda: _menu(w), None),
        "没走公共入口的选文件": (lambda: QFileDialog(w).exec(), no),
    }


@pytest.mark.parametrize("name", ["设置", "自定义模型", "钩子", "自定义命令", "退出前确认", "网页的弹框", "网页要登录", "没走公共入口的菜单", "没走公共入口的选文件"])
def test_a_dialog_nobody_can_see_is_a_no(ui, name):
    stuck = []

    def free():                              # 卡住了：替它关掉，不然整个测试进程停在这里
        for w in QApplication.topLevelWidgets():
            if w is not ui and w.isVisible():
                stuck.append(w.windowTitle() or type(w).__name__)
                w.close()
    late = QTimer(singleShot=True, interval=3000)
    late.timeout.connect(free)
    late.start()
    ask, no = _dialogs(ui)[name]
    got = ask()
    late.stop()
    assert not stuck, "弹窗停在那里等人点，可是没人看得见它"
    assert got == no
    assert ui.wire.told("blocked"), "要说一声，不然用户不知道为什么没反应"
    from src.ui import dialogs
    assert dialogs.active_dialog() is None


def test_every_dialog_class_goes_the_same_way(ui):
    """设置、角色、钩子、命令、下载这些表单：不管怎么开，当场关掉，结果是没接受。"""
    from src.ui.settings_dialog import SettingsDialog
    from src.ui.widgets import QuitConfirmDialog
    turned = []
    QTimer.singleShot(0, lambda: turned.append(1))
    for make in (lambda: SettingsDialog(ui), lambda: QuitConfirmDialog("1 个对话还在运行", ui)):
        dlg = make()
        assert dlg.exec() == QDialog.Rejected and not dlg.isVisible()
        dlg.deleteLater()
    assert not turned, "当场就回来了，没有进嵌套事件循环"


def test_a_window_that_slips_through_is_closed(ui):
    stray, dialog = QWidget(), QDialog()
    stray.show()
    dialog.show()
    spin(lambda: not stray.isVisible() and not dialog.isVisible(), what="关掉")
    assert dialog.result() == QDialog.Rejected
    label = QLabel("不是窗口的不管", ui)
    label.show()
    QApplication.processEvents()
    assert label.isVisible()
    label.deleteLater()


def test_the_qt_overlays_are_not_opened(ui):
    """盖在窗口里的搜索框、大图：开了也看不见，却会接走 Esc 和键盘。"""
    ui._toggle_search()
    from PySide6.QtGui import QPixmap
    ui._show_image_dialog(QPixmap(4, 4))
    assert ui._search_widget is None and getattr(ui, "_image_overlay", None) is None
    spin(lambda: ui.wire.ops("searchBar") and ui.wire.ops("popup"), what="都交给网页画")
    top = ui.web_popups.desk.top
    assert top.kind == "picture" and ui.wire.told("blocked") == []
    ui.web_popups.desk.dismiss(top.id)
    ui._open_browser_in_panel("http://127.0.0.1:1/")
    assert ui.wire.told("blocked") == ["侧栏浏览器"]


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
    from PySide6.QtCore import QUrl
    QDesktopServices.openUrl(QUrl("https://example.com/a?b=1"))
    QDesktopServices.openUrl(QUrl.fromLocalFile(ROOT))
    assert ui.wire.told("open") == ["https://example.com/a?b=1", ROOT.replace("\\", "/")]


def test_the_web_engine_stays_out():
    """外壳里再起一份 QtWebEngine 就白占上百 MB：导入整个界面都不能把它带进来，谁硬要用就当没装。"""
    code = ("import sys; sys.path.insert(0, '.')\n"
            "from src.shell_main import _NoWebEngine; sys.meta_path.insert(0, _NoWebEngine())\n"
            "from PySide6.QtWidgets import QApplication; app = QApplication(['x', '-platform', 'offscreen'])\n"
            "from src.ui.shell_view import ShellUI\n"
            "class W:\n    first_page = 'p'\n    def tell(self, **k): pass\n    def send(self, line): pass\n"
            "w = ShellUI(W()); w.show(); app.processEvents()\n"
            "from src.browser import page\n"
            "try: page.get_browser(); print('起来了')\n"
            "except ImportError as e: print('没有', e)\n"
            "print([m for m in sys.modules if 'WebEngine' in m]); sys.stdout.flush()\n"
            "from src import win_job; win_job.die(0)\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout.decode("utf-8", "replace")
    assert "没有" in out and "起来了" not in out and out.strip().endswith("[]"), out


def test_the_shell_and_qt_serve_the_same_page():
    """两边照同一份模板拼：CSP 一样，外壳那份只少 qwebchannel.js。"""
    from src.ui.web_message_view import _page_html
    with open(os.path.join(ROOT, "electron", "page.js"), encoding="utf-8") as f:
        shell = f.read()
    qt = _page_html()
    csp = qt.split('content="', 1)[1].split('"', 1)[0]
    nonce = csp.split("nonce-", 1)[1].split("'", 1)[0]
    assert csp.replace(nonce, "${nonce}") in shell
    assert "{{" not in qt.split("</head>")[0]
