"""网页铺满整个窗口（--web-chat）：网页垫在最底层，还是 Qt 的面板浮在上面，两边摆得对得上、鼠标和拖放到得了该去的地方。

鼠标事件发给整个窗口，由 Qt 自己找落在谁身上，和真鼠标走同一条路。
"""
import pytest
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from test_web_composer import CHAT, js, laid_out, spin, typing, ui, value, window  # noqa: F401 - 夹具

LEFT = Qt.MouseButton.LeftButton
NONE = Qt.KeyboardModifier.NoModifier


def region(w, selector="#chat"):
    """网页里这一块在窗口里的 (左, 上, 宽, 高)。"""
    return js(w, f"(r => [r.left, r.top, r.width, r.height].map(Math.round))(document.querySelector({selector!r}).getBoundingClientRect())")


def place(w, widget):
    at = widget.mapTo(w, QPoint(0, 0))
    return [at.x(), at.y(), widget.width(), widget.height()]


def lined_up(w, what=""):
    spin(lambda: region(w) == place(w, w.chat_area), 3000, what or "网页里的对话区和占位的对上")


def mouse(w, x, y, kinds=("Press", "Release"), button=LEFT):
    """真鼠标的路：交给窗口，Qt 自己找落在哪个控件上。"""
    at = QPointF(x, y)
    for kind in ("Move", *kinds):
        press = kind == "Press"
        QApplication.sendEvent(w.windowHandle(), QMouseEvent(
            getattr(QEvent.Type, f"MouseButton{kind}" if kind != "Move" else "MouseMove"), at, QPointF(w.mapToGlobal(at.toPoint())),
            button if kind != "Move" else Qt.MouseButton.NoButton, button if press else Qt.MouseButton.NoButton, NONE))
    js(w, "1")


def middle(w, selector):
    x, y, width, height = region(w, selector)
    return x + width // 2, y + height // 2


class TestPlacement:
    def test_the_page_is_under_everything_and_fills_the_window(self, ui):  # noqa: F811
        central, view = ui.centralWidget(), ui.chat_area.view
        assert view.parentWidget() is central and view.geometry() == central.rect()
        kids = [c for c in central.children() if isinstance(c, QWidget)]
        assert kids[0] is view, "垫在最底层"
        assert all(c.parentWidget() is central for c in (ui.chat_area, ui.file_panel, ui.plan_panel)), "中间不能有容器控件：会把鼠标接走"

    @pytest.mark.parametrize("width", [1400, 1000, 760, 600])
    def test_it_follows_the_window(self, ui, width):  # noqa: F811
        ui.resize(width, 700)
        try:
            lined_up(ui, f"窗口 {width}")
            assert ui.chat_area.view.size() == ui.centralWidget().size()
        finally:
            ui.resize(1100, 760)

    def test_the_page_is_never_told_a_wrong_place_on_the_way(self, ui, monkeypatch):  # noqa: F811
        """窗口变宽、侧栏收展：只说最后的位置，中间状态说出去的话会闪一下。"""
        ui.resize(1500, 760)                             # 够宽：收展侧栏时任务面板一直停靠着
        lined_up(ui)
        spin(lambda: ui._task_panel_docked, 2000)
        QTest.qWait(200)                                 # 收展面板之后还会补两次（30、120 毫秒）
        told, real = [], ui.chat_area._send
        monkeypatch.setattr(ui.chat_area, "_send", lambda *op: (told.append(op) if op[0] == "layout" else None, real(*op)))
        try:
            ui.resize(1560, 790)
            lined_up(ui)
            assert told == [], "窗口变大，各块离四边多远没变：一次都不用说"
            ui._toggle_sidebar()
            lined_up(ui)
            assert [(op[2]["left"], op[4]) for op in told] == [(0, 0)]
            ui._toggle_sidebar()
            lined_up(ui)
            assert [(op[2]["left"], op[4]) for op in told] == [(0, 0), (260, 260)]
        finally:
            ui.resize(1100, 760)

    def test_sidebar_and_panels_move_it(self, ui):  # noqa: F811
        ui.resize(1500, 800)
        try:
            lined_up(ui)
            wide = region(ui)
            ui._toggle_sidebar()
            lined_up(ui, "收起侧栏")
            assert region(ui)[0] == 0
            ui._toggle_sidebar()
            lined_up(ui, "展开侧栏")
            assert region(ui) == wide
            ui.file_panel.open_file("a.py", [(1, "ctx", "x = 1")])
            ui._settle_file_panel()
            lined_up(ui, "打开文件面板")
            assert region(ui)[2] < wide[2]
            ui.file_panel.close_all()
            lined_up(ui, "关掉文件面板")
            assert region(ui) == wide
            ui._toggle_task_panel()
            lined_up(ui, "收起任务面板")
            assert region(ui)[2] > wide[2]
            ui._toggle_task_panel()
            lined_up(ui, "展开任务面板")
        finally:
            ui.file_panel.close_all()
            ui.resize(1100, 760)

    def test_the_task_panel_floats_over_it_in_a_narrow_window(self, ui):  # noqa: F811
        ui.resize(860, 700)
        try:
            lined_up(ui)
            before = region(ui)
            ui._toggle_task_panel()
            panel = ui.plan_panel
            assert panel.isVisible() and not ui._task_panel_docked
            header = ui._header_bar.mapTo(ui, QPoint(0, ui._header_bar.height())).y()
            x, y, w, h = place(ui, panel)
            assert (x + w, y, y + h) == (ui.width(), header, ui.height()), "贴着右边，从顶栏下面到底"
            assert region(ui) == before, "浮层不挤对话区"
            ui._toggle_task_panel()
            assert not panel.isVisible()
        finally:
            ui.resize(1100, 760)

    def test_a_bigger_browser_hides_it_without_moving_it(self, ui, monkeypatch):  # noqa: F811
        ui.resize(1500, 800)
        try:
            lined_up(ui)
            monkeypatch.setattr(ui.file_panel, "has_browser", lambda: True)
            ui.file_panel.open_file("a.py", [(1, "ctx", "x = 1")])
            ui._settle_file_panel()
            lined_up(ui)
            before = region(ui)
            ui._set_browser_expanded(True)
            assert not ui.chat_area.isVisible() and not ui.footer_layout.parentWidget().isVisible()
            spin(lambda: place(ui, ui.file_panel)[0] == ui.sidebar.width(), 2000, "面板铺满对话区")
            assert region(ui) == before, "藏着的时候网页那边不动，照样画、照样报"
            ui._set_browser_expanded(False)
            lined_up(ui, "还原")
            assert region(ui) == before
        finally:
            ui._set_browser_expanded(False)
            ui.file_panel.close_all()
            ui.resize(1100, 760)

    def test_things_placed_by_the_chat_area_still_land_on_it(self, ui):  # noqa: F811
        ui._toggle_search()
        x, y, w, _h = place(ui, ui.chat_area)
        s = ui._search_widget
        assert (s.y(), s.x() + s.width()) == (y + 10, x + w - 20)
        ui._toggle_search()

    def test_a_page_that_starts_over_is_placed_again(self, ui):  # noqa: F811
        lined_up(ui)
        before = region(ui)
        ui.chat_area._crashes.clear()
        ui.chat_area._recover()
        spin(lambda: ui.chat_area._ready, 30000, "页面重新加载")
        assert region(ui) == before


class TestFreshEdge:
    """拖大窗口时新露出来的边：网页过一两帧才画到，这之前是黑的（实测），盖一层底色等着。"""

    def test_it_covers_only_what_is_new_until_the_page_catches_up(self, ui):  # noqa: F811
        from src.ui.theme import THEMES
        edge, pal = ui.chat_area._edge, THEMES[ui.theme]
        spin(edge.isHidden, 3000, "先安静下来")
        try:
            ui.resize(1160, 800)
            assert edge.isVisible() and edge.geometry() == ui.centralWidget().rect()
            img = edge.grab().toImage()
            r = img.devicePixelRatio()
            at = lambda x, y: img.pixelColor(int(x * r), int(y * r)).name()  # noqa: E731
            assert (at(1150, 20), at(1150, 400), at(100, 790)) == (pal["header_bg"], pal["mv_view_bg"], pal["sidebar_bg"])
            assert at(1150, 55) == pal["header_border"], "顶栏下面那条线接得上"
            kids = [c for c in ui.centralWidget().children() if isinstance(c, QWidget)]
            assert kids[0] is ui.chat_area.view and kids[1] is edge, "在网页上面、Qt 的面板下面"
            spin(edge.isHidden, 3000, "网页画到新大小就收起")
            ui.resize(1100, 760)
            assert edge.isHidden(), "变小没有新露出来的地方"
            ui.resize(1160, 800)
            assert edge.isVisible(), "变小过以后再拖大，照样要重画"
        finally:
            ui.resize(1100, 760)

    def test_a_late_report_of_a_smaller_size_does_not_uncover_too_much(self, ui):  # noqa: F811
        edge = ui.chat_area._edge
        spin(edge.isHidden, 3000)
        try:
            ui.resize(1300, 800)
            edge._settle(QSize(1200, 780))           # 拖到一半那次画好了
            assert edge.isVisible() and (edge._drawn.width(), edge._drawn.height()) == (1200, 780)
            edge._settle(QSize(1300, 800))
            assert edge.isHidden()
        finally:
            ui.resize(1100, 760)

    def test_it_never_stays_when_the_page_says_nothing(self, ui, monkeypatch):  # noqa: F811
        edge = ui.chat_area._edge
        spin(edge.isHidden, 3000)
        monkeypatch.setattr(edge, "painted", lambda w, h: None)
        edge._over.setInterval(80)
        try:
            ui.resize(1160, 800)
            assert edge.isVisible()
            spin(edge.isHidden, 3000, "网页一直不报（窗口被挡住）也要收起")
        finally:
            edge._over.setInterval(edge.GIVE_UP_MS)
            ui.resize(1100, 760)


class TestMouse:
    def test_a_click_reaches_the_page_through_the_placeholder(self, ui):  # noqa: F811
        lined_up(ui)
        js(ui, "(window.hits = [], addEventListener('mousedown', e => hits.push([e.target.id || e.target.className, e.clientX, e.clientY]), true), 1)")
        x, y = middle(ui, "#input")
        mouse(ui, x, y)
        assert js(ui, "hits") == [["input", x, y]]
        typing(ui, "hi")
        assert value(ui) == "hi", "点了就能打字"

    def test_what_is_still_qt_gets_its_own_clicks(self, ui, monkeypatch):  # noqa: F811
        hits, opened = [], []
        js(ui, "(window.hits = [], addEventListener('mousedown', e => hits.push(1), true), 1)")
        monkeypatch.setattr(ui, "_show_project_menu", lambda: opened.append(1))
        ui.project_btn.clicked.disconnect()
        ui.project_btn.clicked.connect(lambda: ui._show_project_menu())
        x, y, w, h = place(ui, ui.project_btn)
        mouse(ui, x + w // 2, y + h // 2)
        assert opened == [1] and js(ui, "hits") == hits
        if ui.plan_panel.isVisible():
            x, y, w, h = place(ui, ui.plan_panel)
            mouse(ui, x + w // 2, y + h - 20)
            assert js(ui, "hits") == [], "点面板的空白处不能落到底下的网页上"

    def test_the_wheel_and_the_right_button_go_to_the_page(self, ui):  # noqa: F811
        lined_up(ui)
        x, y, w, h = region(ui)
        assert ui.childAt(QPoint(x + w // 2, y + 40)) is ui.chat_area.view.focusProxy()
        assert ui.childAt(QPoint(x + w // 2, y + h // 2)) is ui.chat_area.view.focusProxy()


class TestDrop:
    def test_a_file_dragged_over_the_page_is_the_windows_business(self, ui, tmp_path):  # noqa: F811
        """真的放下去见 test_web_composer.TestDrop；这里看 Qt 找到的是谁、遮罩盖多大。"""
        x, y, w, h = place(ui, ui.chat_area)
        at = QPoint(x + w // 2, y + h // 2)
        target = ui.childAt(at)
        while not target.isWindow() and not target.acceptDrops():          # Qt 找拖放目标就是这么往上找的
            target = target.parentWidget()
        assert target is ui
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(tmp_path / "a.txt"))])
        QApplication.sendEvent(ui.windowHandle(), QDragEnterEvent(at, Qt.DropAction.CopyAction, mime, LEFT, NONE))
        assert ui._drag_overlay.geometry() == ui.rect(), "遮罩盖满窗口"
        ui._hide_drag_overlay()


class TestFocus:
    def test_the_keyboard_goes_where_you_clicked(self, ui):  # noqa: F811
        ui.activateWindow()
        ui._toggle_search()
        box = ui._search_widget._input
        assert ui.focusWidget() is box
        x, y = middle(ui, "#input")
        mouse(ui, x, y)
        assert ui.focusWidget() is ui.chat_area.view.focusProxy()
        px, py, w, h = place(ui, box)
        mouse(ui, px + w // 2, py + h // 2)
        assert ui.focusWidget() is box
        ui._toggle_search()
