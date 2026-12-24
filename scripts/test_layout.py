"""窗口里哪块在哪（src/control/layout.py）和 Qt 布局算出来的一个像素不差：真的 Qt 窗口（`--web-chat` 那版的摆法，网页用一块空控件占着）
逐个大小、逐种开合比。外壳里的窗口照着它摆，在 test_shell_window.py。"""
import itertools

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QWidget

from src.control import layout
from src.control import panels as rules
from src.control.panels import RightPanels
from src.ui.control_host import control_of
from src.ui.web_message_view import WebMessageView


class Page(WebMessageView):
    """不起 QtWebEngine：摆法只看控件，说给网页听的话记着就行。"""

    def _open_page(self, parent):
        view = QWidget(parent)
        view.blank_at = None
        return view

    def _load(self):
        self._ready = False

    def _drop_page(self):
        pass

    def _paint_behind(self, _color):
        pass


@pytest.fixture(scope="module")
def ui():
    app = QApplication.instance() or QApplication(["x", "-platform", "offscreen"])
    assert app.platformName() == "offscreen"
    mp = pytest.MonkeyPatch()
    from src import mcp_client, state
    from src.ui.chat_window import ChatUI
    mp.setattr(mcp_client, "init_mcp", lambda: None)
    mp.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    mp.setattr(ChatUI, "_make_message_view", lambda self, host=None: self._listen_to_page(Page(host=host)))
    w = ChatUI()
    w.resize(1100, 760)
    w.show()
    yield w
    if state.ui_ref is w:
        state.ui_ref = None
    w.chat_area.shutdown()
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    mp.undo()

# 夹着每条规矩的分界：对话区至少 592，侧栏 260，文件面板 320～680，任务面板 300～560
WIDTHS = (640, 700, 852, 900, 951, 952, 1100, 1171, 1172, 1211, 1212, 1311, 1312, 1412, 1500, 1532, 1700, 1920, 2560)


@pytest.fixture
def kept(ui, monkeypatch):
    """偏好存在这里，不碰文件。"""
    prefs = {}
    monkeypatch.setattr(rules, "_load_ui_prefs", lambda: dict(prefs))
    monkeypatch.setattr(rules, "_save_ui_prefs", lambda p: (prefs.clear(), prefs.update(p)))
    real = control_of(ui).panels
    was = dict(real.__dict__)
    yield real
    real.__dict__.update(was)
    ui.file_panel.close_all()
    if ui.sidebar.isHidden():
        ui._toggle_sidebar()
    ui.resize(1100, 760)


def compare(w, real, seen, *, side, tab, away, task, open_, overlay, wanted):
    """两边各算一遍。返回对不上的。"""
    if w.sidebar.isHidden() == side:
        w._toggle_sidebar()
    real.__dict__.update(task_open=open_, plan_open=False, file_wanted=wanted)
    w.plan_panel.setFixedWidth(task)
    if tab and not w.file_panel.paths():
        w._toggle_debug_inspector()
    elif not tab:
        w.file_panel.close_all()
    wrong = []
    for width in WIDTHS:
        w.resize(width, 700 if width % 2 else 860)
        w._main_layout.activate()                # Qt 版摆浮层时看的是布局上一次的宽度：先让它更新完，不然比的是旧的
        real.overlay_open = overlay
        w.plan_panel.setFixedWidth(task)
        w._refresh_responsive_layout()
        w.chat_area.tell_layout()
        edges, shown, side_w, _buttons, file, over = w.chat_area._placed
        mine = RightPanels()
        mine.__dict__.update(real.__dict__)
        got = layout.place(mine, layout.Window(w.width(), w.height(), side=side, task=task, file_kept=tab and not away))
        want = {"chat": edges, "shown": shown, "side": side_w, "file": {k: v for k, v in file.items() if k != "top"} if file else None, "task": over}
        seen.add(mine.docked)
        if got != want or mine.docked != real.docked:
            wrong.append((width, {k: (got[k], want[k]) for k in want if got[k] != want[k]}, (mine.docked, real.docked)))
    return wrong


@pytest.mark.parametrize("side,tab", itertools.product([True, False], repeat=2))
def test_it_is_where_qt_puts_it(ui, kept, side, tab):
    seen = set()
    for open_, overlay, task, wanted in itertools.product([True, False], [True, False], [300, 360, 560], [320, 460, 680]):
        if not tab and wanted != 460:
            continue
        wrong = compare(ui, kept, seen, side=side, tab=tab, away=False, task=task, open_=open_, overlay=overlay, wanted=wanted)
        assert not wrong, (open_, overlay, task, wanted, wrong[0])
    assert seen == {True, False}, "停靠和浮层都比过了"


def test_the_enlarged_browser(monkeypatch, kept):
    kept.expanded = True
    for width in (1300, 1920):
        got = layout.place(kept, layout.Window(width, 800, side=True, task=360, file_kept=True))
        assert got["file"]["width"] == 0 and got["shown"] is False and got["chat"]["left"] == 260
    assert layout.place(kept, layout.Window(1300, 800, side=True, task=360, file_kept=False))["shown"] is True, "没有标签就没有放大这回事"
    narrow = layout.place(kept, layout.Window(900, 800, side=True, task=360, file_kept=True))
    assert narrow["file"]["width"] == 0 and narrow["shown"] is False, "放大着的时候窗口再窄也铺满，不会两块都没了"
    kept.expanded = False


def test_the_chat_always_keeps_its_room():
    """停靠着的两块加起来也不会把对话区挤到放不下顶栏。"""
    for width, side, task, wanted, tab, open_ in itertools.product(range(860, 2600, 7), [True, False], [300, 420, 560], [320, 680], [True, False], [True, False]):
        p = RightPanels()
        p.task_open, p.file_wanted = open_, wanted
        got = layout.place(p, layout.Window(width, 700, side=side, task=task, file_kept=tab))
        left, right = got["chat"]["left"], got["chat"]["right"]
        assert width - left - right >= rules.MIN_CHAT, (width, side, task, wanted, tab, open_)
