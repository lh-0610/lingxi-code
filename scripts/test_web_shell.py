"""网页铺满整个窗口，对话区只占一块（src/ui/web_message_view.py 的 tell_layout、web/src/shell/layout.ts）：窗口摆在哪，网页里就画在哪。

真页面开在 Electron 里。「该摆在哪」是 test_layout.py、test_shell_window.py。
"""
import pytest

from live_page import middle, mouse, nap, region
from src.box import Point
from src.shell.app import WINDOW_BUTTONS
from test_web_composer import js, press, spin, text, typing, ui, window  # noqa: F401 - 夹具


def place(w, box):
    """窗口里这一块占着的地方：[左, 上, 宽, 高]。"""
    at = box.mapTo(w, Point(0, 0))
    return [at.x(), at.y(), box.width(), box.height()]


def lined_up(w, what=""):
    spin(lambda: region(w) == place(w, w.chat_area), 3000, what or "网页里的对话区和占位的对上")


@pytest.fixture()
def wide(ui):  # noqa: F811
    """够宽：任务面板、文件面板停靠得下。用完放回原样。"""
    ui.resize(1500, 800)
    lined_up(ui)
    yield ui
    ui._set_browser_expanded(False)
    ui.file_panel.close_all()
    ui.resize(1100, 760)


def test_the_window_buttons_are_square_and_line_up_with_the_header(ui):  # noqa: F811
    """系统画的三个按钮：宽 46 一个，高也是 46（和顶栏一样高时，指着「关闭」是一条竖着的红）。换主题会重设一次，不能变回去。
    顶栏和它一样高：两边的图标在一条线上，红块正好到底下那条线（2026-12-26 用户：矮了一截、图标不齐）。"""
    def room():
        wide, high = js(ui, "(r => [innerWidth - r.right, r.height])(navigator.windowControlsOverlay.getTitlebarAreaRect())")
        assert abs(high - WINDOW_BUTTONS / 3) <= 1 and WINDOW_BUTTONS - 2 <= wide <= WINDOW_BUTTONS      # 屏幕有缩放时差一点零头
        top, line, *icons = js(ui, """(m => [document.querySelector('#top').getBoundingClientRect().height, parseFloat(getComputedStyle(document.querySelector('#top')).borderBottomWidth),
            ...[...document.querySelectorAll('#top button, #side .brand img, #side .brand .nologo')].map(m)])(e => (r => r.top + r.height / 2)(e.getBoundingClientRect()))""")
        assert abs(top - line - high) <= 1 and len(icons) > 4 and all(abs(y - high / 2) <= 1 for y in icons), (top, line, high, icons)
    for _ in range(2):
        room()
        ui._toggle_theme()
        nap(150)
    room()


class TestPlacement:
    @pytest.mark.parametrize("width", [1400, 1000, 760, 600])
    def test_it_follows_the_window(self, ui, width):  # noqa: F811
        ui.resize(width, 700)
        try:
            lined_up(ui, f"窗口 {width}")
            assert js(ui, "[innerWidth, innerHeight]") == [width, 700] and ui.chat_area.view.geometry() == ui.rect()
        finally:
            ui.resize(1100, 760)

    def test_the_page_is_never_told_a_wrong_place_on_the_way(self, wide, monkeypatch):
        """窗口变宽、侧栏收展：只说最后的位置，中间状态说出去的话会闪一下。"""
        ui = wide  # noqa: F811
        spin(lambda: ui._task_panel_docked, 2000)
        nap(200)
        told, real = [], ui.chat_area._send
        monkeypatch.setattr(ui.chat_area, "_send", lambda *op: (told.append(op) if op[0] == "layout" else None, real(*op)))
        ui.resize(1560, 830)
        lined_up(ui)
        assert told == [], "窗口变大，各块离四边多远没变：一次都不用说"
        ui._toggle_sidebar()
        lined_up(ui)
        assert [(op[1]["left"], op[3]) for op in told] == [(0, 0)]
        ui._toggle_sidebar()
        lined_up(ui)
        assert [(op[1]["left"], op[3]) for op in told] == [(0, 0), (260, 260)]

    def test_sidebar_and_panels_move_it(self, wide):
        ui = wide  # noqa: F811
        before = region(ui)
        ui._toggle_sidebar()
        lined_up(ui, "收起侧栏")
        assert region(ui)[0] == 0
        ui._toggle_sidebar()
        lined_up(ui, "展开侧栏")
        assert region(ui) == before
        ui.file_panel.open_file("a.py", [(1, "ctx", "x = 1")])
        ui._settle_file_panel()
        lined_up(ui, "打开文件面板")
        assert region(ui)[2] < before[2] and region(ui, "#file") == place(ui, ui.file_panel)
        ui.file_panel.close_all()
        lined_up(ui, "关掉文件面板")
        assert region(ui) == before
        ui._toggle_task_panel()
        lined_up(ui, "收起任务面板")
        assert region(ui)[2] > before[2]
        ui._toggle_task_panel()
        lined_up(ui, "展开任务面板")
        assert region(ui) == before and region(ui, "#task") == place(ui, ui.plan_panel)

    def test_the_task_panel_floats_over_it_in_a_narrow_window(self, ui):  # noqa: F811
        ui.resize(860, 700)
        try:
            lined_up(ui)
            before = region(ui)
            ui._toggle_task_panel()
            lined_up(ui, "浮层不挤对话区")
            panel, top = ui.plan_panel, ui._header_bar.height()
            assert panel.isVisible() and not ui._task_panel_docked and region(ui) == before
            assert region(ui, "#task") == place(ui, panel) == [860 - panel.width(), top, panel.width(), 700 - top], "贴着右边，从顶栏下面到底"
            ui._toggle_task_panel()
            js(ui, "1")
            assert not panel.isVisible() and js(ui, "document.querySelector('#task')?.checkVisibility() ?? false") is False
        finally:
            ui.resize(1100, 760)

    def test_a_bigger_browser_hides_it_without_moving_it(self, wide, monkeypatch):
        ui = wide  # noqa: F811
        monkeypatch.setattr(ui.file_panel, "has_browser", lambda: True)
        ui.file_panel.open_file("a.py", [(1, "ctx", "x = 1")])
        ui._settle_file_panel()
        lined_up(ui)
        before = region(ui)
        ui._set_browser_expanded(True)
        assert not ui.chat_area.isVisible()
        spin(lambda: region(ui, "#file") == place(ui, ui.file_panel) and place(ui, ui.file_panel)[0] == ui.sidebar.width(), 2000, "面板铺满对话区")
        assert region(ui) == before, "藏着的时候网页那边不动，照样画、照样报"
        assert js(ui, "document.getElementById('chat').inert"), "盖住了就点不到、走不进去"
        ui._set_browser_expanded(False)
        lined_up(ui, "还原")
        assert region(ui) == before and not js(ui, "document.getElementById('chat').inert")

    def test_the_search_bar_lands_on_it(self, ui):  # noqa: F811
        ui._toggle_search()
        try:
            x, y, w, _h = region(ui)
            left, top, wide, _high = region(ui, "#finder")
            assert (top, left + wide) == (y + 10, x + w - 20)
        finally:
            ui._toggle_search()

    def test_a_page_that_starts_over_is_placed_again(self, ui):  # noqa: F811
        lined_up(ui)
        before = region(ui)
        ui.chat_area._crashes.clear()
        ui.chat_area._recover()
        spin(lambda: ui.chat_area._ready, 30000, "页面重新加载")
        assert region(ui) == before


class TestFocus:
    def test_the_keyboard_goes_where_you_clicked(self, ui):  # noqa: F811
        find = "document.querySelector('#finder input').value"
        ui._toggle_search()
        js(ui, "1")
        try:
            typing(ui, "a")
            mouse(ui, *middle(ui, "#input"))
            typing(ui, "b")
            mouse(ui, *middle(ui, "#finder input"))
            press(ui, "End")
            typing(ui, "c")
            assert js(ui, find) == "ac" and text(ui) == "b"
        finally:
            ui._toggle_search()
