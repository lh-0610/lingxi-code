"""网页版右侧面板（src/ui/web_panels.py + web/src/panels）：真主窗口、真网页，鼠标事件发给整个窗口、由 Qt 自己找落在谁身上。

怎么摆、停命令的规则在 test_panel_rules.py；这里看网页画得对不对、点击落在谁身上、浮在外壳上的 Qt 内容摆没摆准。
"""
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.ui.prefs import _load_ui_prefs
from test_file_panel import fp_server  # noqa: F401 - 夹具
from test_web_composer import js, spin, texts, typing, ui, value, window  # noqa: F401 - 夹具
from test_web_shell import mouse, place, region

LEFT, NONE = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier


@pytest.fixture()
def wide(ui, monkeypatch):  # noqa: F811
    """宽窗口、任务面板收着、文件面板没有标签。"""
    ui._task_panel_open = False
    ui._file_panel_wanted_width = 460
    ui.resize(1500, 800)
    ui._refresh_responsive_layout()
    settled(ui)
    yield ui
    ui._set_browser_expanded(False)
    ui.file_panel.close_all()
    ui._task_panel_open = True
    ui.resize(1100, 760)
    settled(ui)


def settled(w):
    """该说的摆法说完了，内容区也挪到位了。"""
    js(w, "1")
    part = w.chat_area.panels
    spin(lambda: not w.chat_area._placing and not part._aims, 3000, "内容区到位")


def open_files(w, *names):
    for name in names:
        w.file_panel.open_file(name, [(1, "ctx", f"{name} 的正文")])
    w._settle_file_panel()
    settled(w)


def click(w, expr, button=LEFT):
    x, y, width, height = js(w, f"(r => [r.left, r.top, r.width, r.height])(({expr}).getBoundingClientRect())")
    assert width and height, f"{expr} 没露出来"
    mouse(w, x + width / 2, y + height / 2, button=button)


def tab(name):
    return f"[...document.querySelectorAll('#file .ftab')].find(e => e.textContent.trim() === {name!r})"


def tool(tip):
    return f"[...document.querySelectorAll('#file button')].find(b => b.title.startsWith({tip!r}))"


def tabs(w):
    return texts(w, "#file .ftab")


def held(w, x, y):
    """按着左键挪。"""
    at = QPointF(x, y)
    QApplication.sendEvent(w.windowHandle(), QMouseEvent(QEvent.Type.MouseMove, at, QPointF(w.mapToGlobal(at.toPoint())),
                                                         Qt.MouseButton.NoButton, LEFT, NONE))
    js(w, "1")


class TestPlacement:
    def test_the_shell_sits_where_the_layout_says(self, wide):
        open_files(wide, "src/a.py")
        assert region(wide, "#file") == place(wide, wide.file_panel)
        assert region(wide)[0] + region(wide)[2] == region(wide, "#file")[0], "和对话区挨着，不留缝"

    def test_the_qt_content_fits_the_hole_in_every_state(self, wide, monkeypatch):
        """外壳顶上几行多高两边各写了一份（web_panels.py、panels.css）：对不上的话内容会盖住标签条或露一条缝。"""
        fp = wide.file_panel
        bottom = "(() => Math.max(...[...document.querySelectorAll('#file > :not(.edge)')].map(e => e.getBoundingClientRect().bottom + parseFloat(getComputedStyle(e).marginBottom))))()"

        def fits(what):
            settled(wide)
            x, y, w, h = region(wide, "#file")
            assert fp.content.geometry().getRect() == (x + 13, round(js(wide, bottom)), w - 25, y + h - 8 - round(js(wide, bottom))), what
            assert fp.stack.size() == fp.content.size() and fp.stack.currentWidget().isVisible()
        open_files(wide, "a.py")
        fits("路径加说明")
        fp._docs["a.py"] = fp._panes.pop("a.py")
        fp._sync_header()
        fits("文档只有路径")
        fp._panes["a.py"] = fp._docs.pop("a.py")
        monkeypatch.setattr(fp, "has_browser", lambda: True)
        wide._set_browser_expanded(True)
        fp.show_banner("confirm", "等你")
        fits("放大、带提示条")
        fp.hide_banner()
        fits("放大")
        wide._toggle_debug_inspector()
        fits("没有路径")
        wide._set_browser_expanded(False)
        fits("还原")

    def test_it_waits_for_the_page_before_taking_new_room(self, wide, monkeypatch):
        """Qt 控件一挪就上屏，网页要晚一两帧：先让出不该占的，多出来的等网页说画好了再占。"""
        open_files(wide, "a.py")
        fp, part = wide.file_panel, wide.chat_area.panels
        real, reports = part.land, []
        monkeypatch.setattr(part, "land", lambda *a: reports.append(a))
        part._late.setInterval(60000)
        was = fp.content.geometry()
        wide._file_panel_wanted_width = 560
        wide._apply_file_panel_collapse()
        wide.chat_area.tell_layout()
        assert fp.content.geometry() == was and part._aims
        spin(lambda: reports, 3000)
        real(*reports[-1])
        assert fp.content.geometry() == fp.content_rect() == was.adjusted(-100, 0, 0, 0)
        wide._file_panel_wanted_width = 400
        wide._apply_file_panel_collapse()
        wide.chat_area.tell_layout()
        assert fp.content.geometry() == fp.content_rect(), "变窄：马上让开，不等"
        part._late.setInterval(part.LATE_MS)

    def test_a_report_for_an_older_place_lands_there(self, wide, monkeypatch):
        """一路拖着：网页画到第几步，内容就挪到第几步，不抢到它前面去。"""
        open_files(wide, "a.py")
        fp, part, size = wide.file_panel, wide.chat_area.panels, wide.centralWidget().size()
        monkeypatch.setattr(wide.chat_area, "_got_painted", lambda **_k: None)
        part._late.setInterval(60000)
        steps = []
        for width in (480, 500, 520):
            fp.setFixedWidth(width)
            wide.chat_area.tell_layout()
            steps.append((wide.chat_area.seq, fp.content_rect()))
        part.land(steps[1][0], size.width(), size.height())
        assert fp.content.geometry() == steps[1][1] and len(part._aims) == 1
        part.land(steps[0][0], size.width(), size.height())
        assert fp.content.geometry() == steps[1][1], "更早的迟到了：不算"
        part.land(steps[2][0], size.width() - 5, size.height())
        assert fp.content.geometry() == steps[1][1], "按别的窗口大小画的：不算"
        part.land(steps[2][0], size.width(), size.height())
        assert fp.content.geometry() == steps[2][1] and not part._aims
        part._late.setInterval(part.LATE_MS)

    def test_a_page_that_says_nothing_does_not_hold_it_up(self, wide, monkeypatch):
        open_files(wide, "a.py")
        monkeypatch.setattr(wide.chat_area.panels, "land", lambda *a: None)
        wide.file_panel.setFixedWidth(560)
        wide.chat_area.tell_layout()
        spin(lambda: wide.file_panel.content.geometry() == wide.file_panel.content_rect(), 1000, "窗口被挡住时网页不画")

    @pytest.mark.parametrize("width", [1500, 1300, 1172])
    def test_it_follows_the_window(self, wide, width):
        open_files(wide, "a.py")
        wide.resize(width, 700)
        spin(lambda: region(wide, "#file") == place(wide, wide.file_panel), 3000)
        settled(wide)
        assert wide.file_panel.content.geometry() == wide.file_panel.content_rect()

    def test_moving_the_window_edge_says_nothing_to_the_page(self, wide, monkeypatch):
        open_files(wide, "a.py")
        told, real = [], wide.chat_area._send
        monkeypatch.setattr(wide.chat_area, "_send", lambda *op: (told.append(op[0]), real(*op)))
        wide.resize(1560, 820)
        settled(wide)
        assert "layout" not in told and "fileShell" not in told, told

    def test_too_narrow_hides_it_and_wide_again_brings_it_back(self, wide):
        open_files(wide, "a.py")
        wide.resize(900, 700)
        settled(wide)
        assert js(wide, "document.getElementById('file').hidden") is True and not wide.file_panel.content.isVisible()
        wide.resize(1500, 800)
        settled(wide)
        assert js(wide, "document.getElementById('file').hidden") is False and wide.file_panel.content.isVisible()
        assert tabs(wide) == ["a.py"]


class TestTabs:
    def test_opening_switching_and_closing(self, wide):
        open_files(wide, "src/a.py", "b.py")
        assert tabs(wide) == ["a.py", "b.py"] and texts(wide, "#file .cur") == ["b.py"]
        assert texts(wide, "#file .fpath") == ["b.py"] and texts(wide, "#file .fhint") == [wide.file_panel.DEFAULT_HINT]
        click(wide, tab("a.py"))
        assert wide.file_panel.current_path() == "src/a.py" and texts(wide, "#file .fpath") == ["src/a.py"]
        assert wide.file_panel.stack.currentWidget() is wide.file_panel._panes["src/a.py"]
        click(wide, tab("a.py") + ".querySelector('.fclose')")
        assert wide.file_panel.paths() == ["b.py"] and tabs(wide) == ["b.py"]
        chat = region(wide)
        click(wide, tab("b.py") + ".querySelector('.fclose')")
        settled(wide)
        assert not wide.file_panel.isVisible() and region(wide)[2] > chat[2], "最后一个关掉：面板收起，对话区宽回来"

    def test_a_click_that_comes_late(self, wide):
        """标签关掉以后才到的点击不算；重新开的同一个文件还是同一个编号，别的文件不会顶上它。"""
        open_files(wide, "a.py", "b.py", "c.py")
        part, fp = wide.chat_area.panels, wide.file_panel
        key = fp._keys["b.py"]
        fp.close_file("b.py")
        part._got_pickTab(key)
        part._got_closeTab(key)
        part._got_closeTab("p999")
        assert fp.paths() == ["a.py", "c.py"] and fp.current_path() == "c.py"
        open_files(wide, "d.py", "b.py")
        assert fp._keys["b.py"] == key and len(set(fp._keys.values())) == len(fp._keys)

    def test_collapsing_keeps_the_tabs(self, wide):
        open_files(wide, "a.py", "b.py")
        click(wide, tool("收起面板"))
        settled(wide)
        assert not wide.file_panel.isVisible() and wide.file_panel.is_user_collapsed() and not wide.file_panel.content.isVisible()
        wide._refresh_responsive_layout()
        assert not wide.file_panel.isVisible(), "不自己弹回来"
        open_files(wide, "a.py")
        assert tabs(wide) == ["a.py", "b.py"]

    def test_the_tab_order_matches_qtabbar(self):
        """标签怎么换位、关了一个停在哪，和 QTabBar 一样：两版用的是同一套规矩（FilePanel），底下的次序不能不同。"""
        from PySide6.QtWidgets import QTabBar

        from src.ui.web_panels import _Tabs
        ours, qt = _Tabs(None), QTabBar()
        ours_said, qt_said = [], []
        ours.currentChanged.connect(ours_said.append)
        qt.currentChanged.connect(qt_said.append)
        steps = [("add", 0), ("add", 1), ("pick", 0), ("add", 0), ("add", 3), ("pick", 2), ("drop", 0), ("drop", 1), ("pick", 9), ("add", 0),
                 ("drop", 2), ("drop", 0), ("drop", 0), ("add", 0), ("drop", 0)]
        for n, (what, i) in enumerate(steps):
            if what == "add":
                assert qt.insertTab(i, "") == i
                qt.setTabData(i, n)
                ours.insertTab(i)
                ours.setTabData(i, n)
            elif what == "pick":
                qt.setCurrentIndex(i)
                ours.setCurrentIndex(i)
            else:
                qt.removeTab(i)
                ours.removeTab(i)
            assert (ours.currentIndex(), [ours.tabData(k) for k in range(ours.count())], ours_said) == (
                qt.currentIndex(), [qt.tabData(k) for k in range(qt.count())], qt_said), (n, what, i)
        qt.deleteLater()

    def test_reading_a_file_leaves_the_keyboard_in_the_box(self, wide):
        typing(wide, "a")
        open_files(wide, "a.py", "b.py")
        click(wide, tab("a.py"))
        typing(wide, "b")
        assert value(wide) == "ab"

    def test_hostile_names_are_plain_text(self, wide):
        bad = "<img src=x onerror=alert(1)>.py"
        open_files(wide, bad)
        assert tabs(wide) == [bad] and texts(wide, "#file .fpath") == [bad]
        assert js(wide, "document.querySelectorAll('#file img').length") == 0


class TestDragging:
    def test_the_edge_follows_the_mouse_even_over_the_qt_content(self, wide):
        open_files(wide, "a.py")
        x, y, w, h = region(wide, "#file")
        mouse(wide, x + 2, y + 300, kinds=("Press",))
        held(wide, x + 100, y + 300)
        assert wide.file_panel.width() == w - 98 and wide.file_panel.is_dragging(), "鼠标已经在正文上面了"
        assert _load_ui_prefs().get("file_panel_width") is None, "松手才记"
        held(wide, x - 48, y + 300)
        assert wide.file_panel.width() == w + 50
        wide._refresh_responsive_layout()
        assert wide.file_panel.width() == w + 50, "别处重算摆放，不和手抢"
        settled(wide)
        assert region(wide, "#file")[0] == x - 50 and wide.file_panel.content.geometry() == wide.file_panel.content_rect()
        mouse(wide, x - 48, y + 300, kinds=("Release",))
        assert not wide.file_panel.is_dragging() and _load_ui_prefs()["file_panel_width"] == w + 50

    def test_python_says_where_it_stops(self, wide):
        open_files(wide, "a.py")
        x, y, _w, _h = region(wide, "#file")
        mouse(wide, x + 2, y + 300, kinds=("Press",))
        held(wide, 10, y + 300)
        assert wide.file_panel.width() == wide._file_panel_max_width() == 648 and wide.chat_area.width() == 592
        held(wide, 1490, y + 300)
        assert wide.file_panel.width() == wide.file_panel.MIN_WIDTH
        mouse(wide, 1490, y + 300, kinds=("Release",))

    def test_only_the_edge_and_only_the_left_button(self, wide):
        open_files(wide, "a.py")
        x, y, w, _h = region(wide, "#file")
        for at, button in ((9, LEFT), (2, Qt.MouseButton.RightButton)):
            mouse(wide, x + at, y + 300, kinds=("Press",), button=button)
            held(wide, x + at - 4, y + 300)
            held(wide, x + 30, y + 300)
            mouse(wide, x + 30, y + 300, kinds=("Release",), button=button)
            assert wide.file_panel.width() == w

    def test_there_is_nothing_to_drag_while_the_browser_is_expanded(self, wide, monkeypatch):
        open_files(wide, "a.py")
        monkeypatch.setattr(wide.file_panel, "has_browser", lambda: True)
        wide._set_browser_expanded(True)
        settled(wide)
        assert js(wide, "document.querySelector('#file .edge')") is None
        wide.chat_area.panels._got_grabEdge(100.0)       # 放大前按下、放大后才到
        assert not wide.file_panel.is_dragging()

    def test_a_drag_cut_short_does_not_stick(self, wide):
        """拖到一半页面没了：收不到松手，不能一直以为还在拖（那样面板再也不跟着窗口变窄）。"""
        open_files(wide, "a.py")
        x, y, w, _h = region(wide, "#file")
        mouse(wide, x + 2, y + 300, kinds=("Press",))
        held(wide, x - 28, y + 300)
        wide.chat_area._crashes.clear()
        wide.chat_area._recover()
        assert not wide.file_panel.is_dragging() and wide.file_panel.width() == w + 30
        spin(lambda: wide.chat_area._ready, 30000)
        mouse(wide, x - 28, y + 300, kinds=("Release",))


class TestExpanded:
    @pytest.fixture()
    def big(self, wide, monkeypatch):
        """不起真浏览器：有没有开着网页是假的，布局是真的。"""
        monkeypatch.setattr(wide.file_panel, "has_browser", lambda: True)
        open_files(wide, "a.py")
        wide.file_panel._sync_header()
        js(wide, "1")
        yield wide

    def test_there_and_back(self, big):
        chat, panel = region(big), region(big, "#file")
        click(big, tool("放大浏览器"))
        settled(big)
        assert big._browser_expanded and region(big, "#file") == [260, 56, 1240, 744] == place(big, big.file_panel)
        assert js(big, "document.getElementById('chat').inert") is True
        big._toggle_sidebar()
        settled(big)
        assert region(big, "#file")[0] == 0, "侧栏收起，它跟着铺过去"
        big._toggle_sidebar()
        click(big, tool("还原"))
        settled(big)
        assert (region(big), region(big, "#file")) == (chat, panel) and js(big, "document.getElementById('chat').inert") is False

    def test_a_second_click_does_not_undo_the_first(self, big):
        part = big.chat_area.panels
        part._got_expandBrowser(True)
        part._got_expandBrowser(True)
        assert big._browser_expanded
        part._got_expandBrowser(False)
        assert not big._browser_expanded

    def test_the_banner(self, big):
        click(big, tool("放大浏览器"))
        big.file_panel.show_banner("done", "灵犀回复完了")
        assert texts(big, "#file .fbanner span") == ["灵犀回复完了"]
        big.file_panel.show_banner("confirm", "灵犀在等你确认，回到对话里处理")
        big.file_panel.show_banner("done", "灵犀回复完了")
        assert texts(big, "#file .fbanner span") == ["灵犀在等你确认，回到对话里处理"], "等确认的优先"
        click(big, "document.querySelector('#file .fbanner button')")
        settled(big)
        assert not big._browser_expanded and texts(big, "#file .fbanner") == []

    def test_collapsing_goes_back_to_docked_first(self, big):
        click(big, tool("放大浏览器"))
        click(big, tool("收起面板"))
        settled(big)
        assert not big._browser_expanded and not big.file_panel.isVisible() and big.chat_area.isVisible()


class TestBrowser:
    """标签里是真的浏览器：它自己那块 Qt 网页控件，标题和图标的像素才到我们的外壳上。"""

    @pytest.fixture()
    def web(self, wide, fp_server):  # noqa: F811
        from src.browser import page
        wide.file_panel.open_browser(fp_server + "/form.html")
        wide._settle_file_panel()
        spin(lambda: "form.html" in page.get_browser().page.url().toString() and not page.get_browser().page.isLoading(), 15000, "网页打开")
        settled(wide)
        wide.browser = page
        yield wide

    def test_title_icon_and_address_are_what_the_page_says(self, web):
        view = web.file_panel._browser_view
        assert tabs(web) == [view.tab_title()] and web.file_panel.content.isVisible() and view.isVisible()
        assert js(web, f"{tab(view.tab_title())}.title") == f"{view.tab_title()}\n{view.page_url()}"
        web.browser.get_browser().page.runJavaScript("document.title = '<b>改了</b>'")
        spin(lambda: tabs(web) == ["<b>改了</b>"], 5000, "标题跟着变，按纯文本画")
        assert js(web, "document.querySelectorAll('#file b, #file iframe, #file webview').length") == 0
        src = js(web, "document.querySelector('#file .ftab img')?.src ?? ''")
        assert src == "" or src.startswith("data:image/png;base64,")

    def test_new_pages_switching_and_closing_one(self, web):
        page = web.browser
        first = page.current_tab_id()
        click(web, tool("新建网页标签"))
        settled(web)
        second = page.current_tab_id()
        assert second != first and tabs(web)[1] == "新标签页" and texts(web, "#file .cur") == ["新标签页"]
        assert web.focusWidget() is web.file_panel._bviews[second][0].address, "光标落在地址栏"
        click(web, "document.querySelector('#file .ftab')")
        assert page.current_tab_id() == first, "点回原来的网页：灵犀之后的操作作用于它"
        click(web, tab("新标签页") + ".querySelector('.fclose')")
        settled(web)
        assert list(page.get_browser().tabs) == [first] and len(tabs(web)) == 1

    def test_the_busy_dot(self, web):
        view = web.file_panel._browser_view
        view.model_active = True
        view.tab_state_changed.emit()
        assert js(web, "document.querySelectorAll('#file .ftab i').length") == 1
        view.model_active = False
        view.tab_state_changed.emit()
        assert js(web, "document.querySelectorAll('#file .ftab i').length") == 0

    def test_expanded_fills_the_row_and_closing_the_page_brings_the_chat_back(self, web):
        open_files(web, "a.py")
        click(web, "document.querySelector('#file .ftab')")
        click(web, tool("放大浏览器"))
        settled(web)
        assert web.file_panel.content.geometry().getRect() == (273, 100, 1215, 692) and web.file_panel._browser_view.width() == 1215
        web.browser.close_tab(web.browser.current_tab_id())
        spin(lambda: not web._browser_expanded, 3000, "网页都关了：没有可放大的")
        settled(web)
        assert tabs(web) == ["a.py"] and web.chat_area.isVisible() and js(web, "document.querySelector('#file .fnew')") is None


class TestPageGone:
    def test_starting_over_puts_everything_back(self, wide):
        open_files(wide, "src/a.py", "b.py")
        before = region(wide, "#file"), tabs(wide), wide.file_panel.content.geometry()
        wide.chat_area._crashes.clear()
        wide.chat_area._recover()
        spin(lambda: wide.chat_area._ready, 30000, "页面重新加载")
        settled(wide)
        assert (region(wide, "#file"), tabs(wide), wide.file_panel.content.geometry()) == before
        assert texts(wide, "#file .cur") == ["b.py"] and wide.file_panel.content.isVisible()

    def test_without_a_shell_the_content_is_not_left_hanging(self, wide):
        """页面反复崩、不再重来：标签条和 × 都没了，浮着的内容也收起来，不然盖在那儿关不掉。"""
        open_files(wide, "a.py")
        view = wide.chat_area
        view.lost = True
        view.page_lost.emit("页面反复崩溃")
        try:
            assert not wide.file_panel.content.isVisible() and wide.file_panel.paths() == ["a.py"]
            open_files_quietly(wide, "b.py")
            assert not wide.file_panel.content.isVisible(), "这期间打开的也不冒出来"
        finally:
            view.reload()
            spin(lambda: view._ready, 30000)
        settled(wide)
        assert wide.file_panel.content.isVisible() and tabs(wide) == ["a.py", "b.py"]


def open_files_quietly(w, name):
    w.file_panel.open_file(name, [(1, "ctx", "x")])
    w._settle_file_panel()
    QTest.qWait(150)


def test_a_new_theme_reaches_the_shell_and_the_content(wide):
    from src.ui.theme import THEMES
    open_files(wide, "a.py")
    was = wide.theme
    wide._toggle_theme()
    try:
        settled(wide)
        bg = THEMES[wide.theme]["sidebar_bg"]
        rgb = f"rgb({int(bg[1:3], 16)}, {int(bg[3:5], 16)}, {int(bg[5:7], 16)})"
        assert js(wide, "getComputedStyle(document.getElementById('file')).backgroundColor") == rgb
        assert bg in wide.file_panel.content.styleSheet()
    finally:
        wide._toggle_theme()
    assert wide.theme == was


def test_clicks_on_the_qt_content_stay_there(wide):
    open_files(wide, "a.py")
    js(wide, "(window.hits = 0, addEventListener('mousedown', () => hits++, true), 1)")
    x, y, w, h = place(wide, wide.file_panel.content)
    mouse(wide, x + w // 2, y + h // 2)
    assert js(wide, "hits") == 0 and wide.childAt(QPoint(x + 20, y + 20)) is wide.file_panel._panes["a.py"].viewport()
