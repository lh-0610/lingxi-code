"""网页版右侧面板（src/ui/web_panels.py + web/src/panels）：真主窗口、真网页，鼠标事件发给整个窗口、由 Qt 自己找落在谁身上。

怎么摆、停命令的规则在 test_panel_rules.py；这里看网页画得对不对、点击落在谁身上、浮在外壳上的 Qt 内容摆没摆准。
"""
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from src import session, tools, verification
from src.ui.prefs import _load_ui_prefs
from test_file_panel import fp_server  # noqa: F401 - 夹具
from test_web_composer import js, press, spin, texts, typing, ui, value, window  # noqa: F401 - 夹具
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
    part = w.web_panels
    spin(lambda: not w.chat_area._placing and not part._aims, 3000, "内容区到位")


def open_files(w, *names):
    for name in names:
        w.file_panel.open_file(name, [(1, "ctx", f"{name} 的正文")])
    w._settle_file_panel()
    settled(w)


def click(w, expr, button=LEFT):
    x, y, width, height = js(w, f"(e => (e.scrollIntoView({{block: 'nearest'}}), r => [r.left, r.top, r.width, r.height])(e.getBoundingClientRect()))({expr})")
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


class _QtTab(QWidget):
    def apply_theme(self):
        pass


def qt_tab(w):
    """内容还是 Qt 控件的那种标签（现在只剩侧栏浏览器，那个要起网页内核，这里放一个空的）。"""
    w.file_panel.open_widget_tab("lingxi:qt", "Qt", _QtTab(), header="Qt", hint="浮在网页上面", tooltip="")
    w._settle_file_panel()


class TestPlacement:
    def test_the_shell_sits_where_the_layout_says(self, wide):
        open_files(wide, "src/a.py")
        assert region(wide, "#file") == place(wide, wide.file_panel)
        assert region(wide)[0] + region(wide)[2] == region(wide, "#file")[0], "和对话区挨着，不留缝"

    @pytest.mark.parametrize("meanwhile", ["什么都没动", "打开了文件", "窗口变了大小", "关掉又打开"])
    def test_back_from_the_tray_the_content_is_still_there(self, wide, meanwhile):
        """收进托盘时外壳没关，内容区也不能丢；在托盘里灵犀还会自己打开东西。走查时没发现，正文一片空。"""
        fp, size = wide.file_panel, wide.size()
        if meanwhile != "打开了文件":
            open_files(wide, "a.py")
        wide.hide()
        try:
            QTest.qWait(200)
            if meanwhile == "打开了文件":
                open_files_quietly(wide, "a.py")
            elif meanwhile == "窗口变了大小":
                wide.resize(size.width() - 60, size.height() - 40)
            elif meanwhile == "关掉又打开":
                fp.close_all()
                QTest.qWait(200)
                open_files_quietly(wide, "b.py")
            QTest.qWait(200)
        finally:
            wide.show()
        settled(wide)
        QTest.qWait(200)
        try:
            assert fp.content.isVisible() and fp.content.width() > 300 and fp.content.geometry() == fp.content_rect()
            assert fp.stack.size() == fp.content.size()
        finally:
            wide.resize(size)
            settled(wide)

    def test_closed_and_opened_in_one_go(self, wide):
        """同一轮里关了又开：摆法前后一样，内容区也要重新露出来。"""
        open_files(wide, "a.py")
        wide.file_panel.hide()
        wide.file_panel.show()
        settled(wide)
        QTest.qWait(200)
        assert wide.file_panel.content.geometry() == wide.file_panel.content_rect()

    def test_the_qt_content_fits_the_hole_in_every_state(self, wide, monkeypatch):
        """外壳顶上几行多高两边各写了一份（web_panels.py、panels.css）：对不上的话内容会盖住标签条或露一条缝。"""
        fp = wide.file_panel
        bottom = "(() => Math.max(...[...document.querySelectorAll('#file > :not(.edge, .fbody)')].map(e => e.getBoundingClientRect().bottom + parseFloat(getComputedStyle(e).marginBottom))))()"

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
        qt_tab(wide)
        fits("没有路径")
        wide._set_browser_expanded(False)
        fits("还原")

    def test_it_waits_for_the_page_before_taking_new_room(self, wide, monkeypatch):
        """Qt 控件一挪就上屏，网页要晚一两帧：先让出不该占的，多出来的等网页说画好了再占。"""
        open_files(wide, "a.py")
        fp, part = wide.file_panel, wide.web_panels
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
        fp, part, size = wide.file_panel, wide.web_panels, wide.centralWidget().size()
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
        monkeypatch.setattr(wide.web_panels, "land", lambda *a: None)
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

    def test_the_current_tab_is_always_in_sight(self, wide):
        """放不下时两头出箭头：箭头占了地方、面板拖窄了，正看着的那个也不能被挤出去（走查时看见过）。"""
        names = [f"一个长一点的文件名 {i}.py" for i in range(6)]
        seen = "(b => (c => c.left >= b.left - 1 && c.right <= b.right + 1)(document.querySelector('#file .cur').getBoundingClientRect()))(document.querySelector('#file .ftabs').getBoundingClientRect())"
        for n in range(1, 7):
            open_files(wide, *names[:n])
            assert js(wide, seen), n
        wide._file_panel_wanted_width = 330
        wide._apply_file_panel_collapse()
        settled(wide)
        spin(lambda: js(wide, seen), 2000, "拖窄以后")
        click(wide, tab(names[4]) if js(wide, f"!!{tab(names[4])}") else tab(names[5]))
        assert js(wide, seen)

    def test_a_click_that_comes_late(self, wide):
        """标签关掉以后才到的点击不算；重新开的同一个文件还是同一个编号，别的文件不会顶上它。"""
        open_files(wide, "a.py", "b.py", "c.py")
        part, fp = wide.web_panels, wide.file_panel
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

    def test_only_the_edge_and_only_the_left_button(self, wide, monkeypatch):
        monkeypatch.setattr(wide.web_panels, "_got_textMenu", lambda **_k: None)        # 右键松在正文上会弹菜单，没人关就卡住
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
        wide.web_panels._got_grabEdge("file", 100.0)       # 放大前按下、放大后才到
        assert not wide.file_panel.is_dragging()

    def test_hiding_or_enlarging_the_panel_lets_go_of_the_edge(self, wide, monkeypatch):
        """按着边缘的时候面板收起来、放大了（机器忙时那一下还会晚到）：网页上那条边没了，松手不会再来，得当作已经松了。"""
        open_files(wide, "a.py")
        fp, part = wide.file_panel, wide.web_panels
        part._got_grabEdge("file", 100.0)
        assert fp.is_dragging()
        fp.collapse()
        assert not fp.is_dragging()
        part._got_grabEdge("file", 100.0)
        assert not fp.is_dragging(), "藏着的时候才到的也不算"
        open_files(wide, "a.py")
        part._got_grabEdge("file", 100.0)
        monkeypatch.setattr(fp, "has_browser", lambda: True)
        wide._set_browser_expanded(True)
        assert not fp.is_dragging()
        wide._set_browser_expanded(False)
        settled(wide)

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
        part = big.web_panels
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

    @pytest.mark.parametrize("how", ["收起面板", "浮层整个盖住"])
    def test_lingxi_can_still_use_it_out_of_sight(self, web, fp_server, monkeypatch, how):  # noqa: F811
        """面板收着、或者任务面板的浮层把它整个盖住（内容区剪成 0 宽）：照样能截图、能发真鼠标点击。"""
        import re

        from src import tool_images
        from src import tools_browser as tb
        from src.browser import security as sec
        from test_file_panel import _fp_run
        app, page = QApplication.instance(), web.browser
        session.current_session().browser_origin_allowlist.add(sec.parse_origin(fp_server))
        web.file_panel._browser_view.navigate(fp_server + "/pointer.html")
        spin(lambda: "pointer.html" in page.get_browser().page.url().toString() and not page.get_browser().page.isLoading(), 15000)
        if how == "收起面板":
            click(web, tool("收起面板"))
        else:
            web.resize(1200, 800)
            settled(web)
            web.plan_panel.setFixedWidth(560)
            web._toggle_task_panel()
        settled(web)
        assert web.file_panel.content.width() == 0
        monkeypatch.setattr(tool_images, "model_sees_images", lambda: True)
        try:
            shot = _fp_run(app, tb.browser_screenshot.func, "")
            assert isinstance(shot, tool_images.WithImages) and "截不到" not in shot, shot
            ref = re.search(r'"更多操作" \[ref=(e\d+)\]', _fp_run(app, tb.browser_snapshot.func)).group(1)
            out = _fp_run(app, tb.browser_click.func, ref)
            assert "改用脚本点击" not in out and "重命名" in out, out
        finally:
            web._task_panel_overlay_open = False
            web.plan_panel.setFixedWidth(360)

    def test_lingxi_opening_a_page_brings_a_collapsed_panel_back(self, web, fp_server):  # noqa: F811
        """收着的时候灵犀要开网页：弹回来让人看得见，页面也不处在隐藏状态。"""
        from src import tools_browser as tb
        from src.browser import security as sec
        from test_file_panel import _fp_run
        session.current_session().browser_origin_allowlist.add(sec.parse_origin(fp_server))
        click(web, tool("收起面板"))
        settled(web)
        _fp_run(QApplication.instance(), tb.browser_open.func, fp_server + "/form.html?again")
        settled(web)
        assert web.file_panel.isVisible() and web.file_panel.content.width() > 300 and web.file_panel._browser_view.isVisible()
        assert js(web, "document.getElementById('file').hidden") is False and len(tabs(web)) == 1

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


def with_plan(w, plan="[x] 读懂 <i>登录</i>\n[~] 修复\n[ ] 补测试", **kw):
    tools.update_plan.func(plan, **kw)
    w._render_plan_panel()
    js(w, "1")
    return session.get_active()


def button(text, where="#task"):
    return f"[...document.querySelectorAll('{where} button')].find(b => b.textContent.trim().startsWith({text!r}))"


@pytest.fixture()
def task(ui, monkeypatch):  # noqa: F811
    """宽窗口，任务面板停靠着。"""
    ui.resize(1500, 800)
    ui._task_panel_open = True
    sess = session.get_active()
    sess.current_plan, sess.current_task, sess.last_task_switch = [], None, None
    sess.verification = verification.new_verification()
    ui._render_plan_panel()
    settled(ui)
    yield ui
    ui.file_panel.close_all()
    ui.plan_panel.setFixedWidth(360)
    sess.current_plan, sess.current_task, sess.last_task_switch = [], None, None
    ui._task_panel_overlay_open = False
    ui.resize(1100, 760)
    ui._render_plan_panel()
    settled(ui)


class TestTaskPanel:
    def test_an_empty_one_offers_limits(self, task, monkeypatch):
        opened = []
        monkeypatch.setattr("src.ui.web_task.edit_constraints", opened.append)
        assert region(task, "#task") == place(task, task.plan_panel) and texts(task, "#task .tempty b") == ["还没有任务"]
        click(task, button("添加固定限制"))
        assert opened == [task.plan_panel]

    def test_what_it_says(self, task):
        sess = with_plan(task)
        sess.current_task["pinned_constraints"] = ["- 兼容 <b>Windows</b>"]
        verification.record_evidence(sess.verification, kind="check", checker="ruff", path="a.py", status="failed", exit_code=1, argv=["ruff"], cwd="C:/p")
        sess.is_generating = True
        try:
            task._render_plan_panel()
            assert texts(task, "#task .ttop span") == ["1/3 完成"]
            assert texts(task, "#task .tstep") == ["读懂 <i>登录</i>", "修复", "补测试"], "步骤按纯文本画"
            assert "• - 兼容 <b>Windows</b>" in texts(task, "#task .ttext")[1]
            assert texts(task, "#task .tproof") == ["ruff a.py失败"]
            assert js(task, "document.querySelectorAll('#task .run').length") == 1, "在跑：进行中那一步的圆环转"
        finally:
            sess.is_generating = False
        task.plan_panel._refresh()
        assert js(task, "document.querySelectorAll('#task .run').length") == 0
        assert js(task, "document.querySelectorAll('#task b i, #task .tstep i i').length") == 0

    def test_steps_files_and_undo_do_what_they_did(self, task, monkeypatch):
        with_plan(task)
        with_plan(task, "[ ] 另一件事", explanation="换一件事", new_task=True)
        seen = []
        monkeypatch.setattr(task.chat_area, "scroll_to_step", lambda n, title: seen.append((n, title)) or True)
        monkeypatch.setattr(task, "_open_file_in_panel", lambda path, **k: seen.append(path))
        task.plan_panel.on_undo_request = lambda: seen.append("撤销")
        real, task.plan_panel.files_provider = task.plan_panel.files_provider, lambda _s: [("src/a.py", 3, 1, False), ("n.py", 9, 0, True)]
        try:
            task.plan_panel._refresh()
            assert texts(task, "#task .tfile") == ["src/a.py+3−1", "n.py新文件+9"]
            click(task, "document.querySelector('#task .tstep')")
            click(task, "document.querySelectorAll('#task .tfile')[1]")
            click(task, button("撤销任务切换"))
        finally:
            task.plan_panel.files_provider = real
            task.plan_panel.on_undo_request = task._on_undo_task_switch
        assert seen == [(1, "另一件事"), "n.py", "撤销"]
        assert "已开始新任务（原因：换一件事）" in texts(task, "#task .tswitch")[0]

    def test_a_click_that_comes_after_the_chat_changed_does_nothing(self, task, monkeypatch):
        """撤销任务切换、点步骤、点文件：换过会话才到的，不能落到刚换过来的那个会话上。"""
        sess = with_plan(task, "[ ] 甲")
        with_plan(task, "[ ] 乙", explanation="换", new_task=True)
        panel, seen = task.plan_panel, []
        panel.files_provider = lambda _s: [("a.py", 1, 0, False)]
        panel._refresh()
        (step,), (file,), undo, scene = panel._steps, panel._files, panel._undo, panel._scene
        panel.on_undo_request = lambda: seen.append("撤销")
        monkeypatch.setattr(task, "_on_task_panel_step_clicked", lambda *a: seen.append(a))
        monkeypatch.setattr("src.ui.web_task.edit_constraints", lambda p: seen.append("限制"))
        panel.step_clicked.connect(lambda *a: seen.append(a))
        panel.file_clicked.connect(seen.append)

        def late():
            panel._got_taskStep(step)
            panel._got_taskFile(file)
            panel._got_taskUndo(undo)
            panel._got_taskLimits(scene)
        other = session.Session()
        try:
            session.set_active(other)
            late()                                       # 前台换了，面板还没来得及重画
            task._render_plan_panel()
            late()
            session.set_active(sess)
            task._render_plan_panel()
            late()                                       # 换回来了：说的也不是现在画的这一份
            assert seen == []
            panel._got_taskUndo(panel._undo)
            assert seen == ["撤销"]
        finally:
            session.set_active(sess)
            panel.files_provider, panel.on_undo_request = task._task_panel_files, task._on_undo_task_switch
            panel.step_clicked.disconnect()
            panel.file_clicked.disconnect()
            panel.step_clicked.connect(task._on_task_panel_step_clicked)
            panel.file_clicked.connect(task._on_task_panel_file_clicked)

    def test_the_same_chat_object_reused_for_a_new_chat(self, task):
        """「新对话」会把会话对象回收再用：对象没换，上面的点击也不算。"""
        sess = with_plan(task, "[ ] 甲")
        (step,), seen = task.plan_panel._steps, []
        task.plan_panel.step_clicked.connect(lambda *a: seen.append(a))
        was, sess.background_owner_id = sess.background_owner_id, "renewed"
        try:
            task.plan_panel._got_taskStep(step)
            assert seen == []
        finally:
            sess.background_owner_id = was

    def test_undo_belongs_to_the_switch_on_the_banner(self, task):
        """横幅刷新之前模型又切了一次任务：点的是上一次的「撤销」，不能把这一次撤掉。"""
        sess = with_plan(task, "[ ] 甲")
        with_plan(task, "[ ] 乙", explanation="一", new_task=True)
        panel, seen = task.plan_panel, []
        panel.on_undo_request = lambda: seen.append(1)
        key = panel._undo
        sess.last_task_switch = {**sess.last_task_switch, "new_task_id": "task-3", "switch_version": 99}
        try:
            panel._got_taskUndo(key)
            assert seen == []
        finally:
            panel.on_undo_request = task._on_undo_task_switch

    def test_a_replaced_plan_ignores_clicks_on_the_old_one(self, task):
        with_plan(task, "[ ] 甲\n[ ] 乙")
        old, seen = list(task.plan_panel._steps), []
        task.plan_panel.step_clicked.connect(lambda *a: seen.append(a))
        with_plan(task, "[ ] 丙\n[ ] 乙", explanation="换第一步")
        for key in old:
            task.plan_panel._got_taskStep(key)
        assert seen == [(2, "乙")], "还在原位的那一步照算，换掉的不算"

    def test_a_long_list_opens_in_place_and_stays_open(self, task):
        panel = task.plan_panel
        sess = with_plan(task)
        for i in range(9):
            verification.record_evidence(sess.verification, kind="check", checker="ruff", path=f"f{i}.py", status="passed", exit_code=0, argv=["ruff", f"f{i}.py"], cwd="C:/p")
        panel.files_provider = lambda _s: [(f"src/f{i}.py", 1, 0, False) for i in range(11)]
        rows = lambda: (len(texts(task, "#task .tfile")), len(texts(task, "#task .tproof")))  # noqa: E731
        try:
            panel._refresh()
            assert rows() == (8, 6) and texts(task, "#task section header span") == ["11 个"]
            click(task, button("展开全部（还有 3 个）"))
            click(task, button("展开全部（还有 3 项）"))
            panel._refresh()
            assert rows() == (11, 9), "每 2 秒的刷新不把它收回去"
            click(task, button("收起"))
            assert rows() == (8, 9)
        finally:
            panel.files_provider = task._task_panel_files
            panel._expanded.update(files=False, evidence=False)

    def test_a_new_plan_opens_a_closed_panel_once(self, task):
        task._toggle_task_panel()
        settled(task)
        tools.update_plan.func("[~] 甲\n[ ] 乙")
        spin(lambda: task.plan_panel.isVisible(), 2000, "来了新计划：自己打开")
        settled(task)
        assert texts(task, "#task .tstep") == ["甲", "乙"] and js(task, "document.getElementById('h-task_panel').ariaPressed") == "true"
        assert _load_ui_prefs()["task_panel_collapsed"] is True, "记住的开关没动"
        task._toggle_task_panel()
        tools.set_step_status.func(1, "完成")
        settled(task)
        assert not task.plan_panel.isVisible(), "我关掉了：往下推进不再弹"

    def test_nothing_changed_nothing_sent(self, task, monkeypatch):
        with_plan(task)
        told, real = [], task.chat_area._send
        monkeypatch.setattr(task.chat_area, "_send", lambda *op: (told.append(op[0]), real(*op)))
        task._render_plan_panel()
        task.plan_panel._refresh()
        assert told == []

    def test_hidden_it_stops_looking(self, task):
        panel = task.plan_panel
        assert panel._timer.isActive()
        task._toggle_task_panel()
        settled(task)
        assert not panel._timer.isActive() and js(task, "document.getElementById('task').hidden") is True
        task._toggle_task_panel()
        assert panel._timer.isActive()

    def test_dragging_its_edge(self, task):
        open_files(task, "a.py")
        task.resize(1800, 800)
        settled(task)
        x, y, w, _h = region(task, "#task")
        mouse(task, x + 2, y + 300, kinds=("Press",))
        held(task, x - 58, y + 300)
        settled(task)
        assert task.plan_panel.width() == w + 60 and region(task, "#task") == place(task, task.plan_panel)
        assert region(task, "#file") == place(task, task.file_panel) and task.file_panel.content.geometry() == task.file_panel.content_rect(), "文件面板跟着挪"
        held(task, 700, y + 300)
        assert task.plan_panel.width() == task.plan_panel.MAX_WIDTH
        mouse(task, 700, y + 300, kinds=("Release",))
        assert _load_ui_prefs()["task_panel_width"] == 560

    def test_a_session_switch_puts_the_other_chats_task_up(self, task):
        sess = with_plan(task, "[ ] 甲")
        other = session.Session()
        other.current_plan = [{"text": "别处的", "status": "pending"}]
        try:
            session.set_active(other)
            task._reset_render_state()
            assert texts(task, "#task .tstep") == ["别处的"]
        finally:
            session.set_active(sess)
            task._reset_render_state()


class TestOverlay:
    """窗口放不下时任务面板盖在上面。网页在最底层，盖不住 Qt 控件：被压住的那一截由 Qt 这边剪掉。"""

    @pytest.fixture()
    def over(self, task):
        task.resize(1250, 760)
        open_files(task, "a.py")
        assert not task._task_panel_docked and not task.plan_panel.isVisible()
        task._toggle_task_panel()
        settled(task)
        return task

    def test_qt_content_under_it_is_cut_not_squeezed(self, over):
        fp, left = over.file_panel, over.width() - 360
        full = fp.content_rect()
        assert region(over, "#task") == [left, 56, 360, 704] and region(over, "#file") == place(over, fp), "不占别人的地方"
        assert fp.content.geometry().getRect() == (full.x(), full.y(), left - full.x(), full.height())
        assert fp.stack.width() == full.width(), "里面不重排，只是露得少了"
        x, y = left + 100, 400
        assert over.childAt(QPoint(x, y)) is over.chat_area.view.focusProxy(), "浮层上的点击归网页"
        over._toggle_task_panel()
        settled(over)
        assert fp.content.geometry() == full

    def test_the_line_under_the_chat_gives_way_too(self, over):
        over.file_panel.close_all()
        over.resize(1000, 760)
        settled(over)
        if not over.plan_panel.isVisible():
            over._toggle_task_panel()
            settled(over)
        footer = over.footer_layout.parentWidget()
        assert footer.mask().boundingRect().width() == over.width() - 360 - footer.x()
        assert over.childAt(QPoint(over.width() - 100, over.height() - 10)) is over.chat_area.view.focusProxy()
        over._toggle_task_panel()
        settled(over)
        assert footer.mask().isEmpty()

    def test_nothing_of_the_chat_shows_through(self, over):
        """输入框、消息旁的按钮在对话区里都有自己的层次，不能压到浮层上面来（走查时看见过输入框盖在它上面）。"""
        over.file_panel.close_all()
        over.resize(640, 500)
        settled(over)
        if not over.plan_panel.isVisible():
            over._toggle_task_panel()
            settled(over)
        assert over.web_panels.covers_chat()
        mine = js(over, "(r => { let n = 0, bad = []; for (let x = r.left + 4; x < r.right; x += 12) for (let y = r.top + 4; y < r.bottom; y += 12) "
                        "{ n++; const e = document.elementFromPoint(x, y); if (!e.closest('#task')) bad.push(e.className || e.id); } return [n, bad.slice(0, 5)]; })"
                        "(document.getElementById('task').getBoundingClientRect())")
        assert mine[0] > 500 and mine[1] == []

    def test_covered_altogether_it_comes_back_as_it_was(self, over):
        over.plan_panel.setFixedWidth(560)
        over._position_task_panel_overlay()
        over.chat_area.tell_layout()
        settled(over)
        fp = over.file_panel
        assert fp.content.width() == 0 and fp.content.isVisible() and fp.stack.currentWidget().isVisible(), "藏起来会让浏览器里的网页以为自己不可见"
        over._close_task_overlay()
        settled(over)
        assert fp.content.geometry() == fp.content_rect()

    @pytest.mark.parametrize("chars", ["\x1b", ""])
    def test_esc_puts_it_away(self, over, chars):
        """真键盘的 Esc 带着一个控制字符，QtWebEngine 不把这种往外传（实测），网页自己报上来。"""
        over.chat_area.view.setFocus()
        press(over, Qt.Key.Key_Escape, chars)
        js(over, "1")
        spin(lambda: not over.plan_panel.isVisible(), 2000, "Esc 从网页传到窗口")

    def test_dragging_its_edge_keeps_it_on_the_right(self, over):
        x, y, w, _h = region(over, "#task")
        mouse(over, x + 2, y + 300, kinds=("Press",))
        held(over, x - 98, y + 300)
        settled(over)
        assert region(over, "#task") == [x - 100, y, w + 100, 704]
        assert over.file_panel.content.width() == 0, "整个盖住了"
        mouse(over, x - 98, y + 300, kinds=("Release",))

    def test_a_card_under_it_never_gets_the_keyboard(self, over):
        """看不见（或只露一截）的确认卡，盲按 1、回车都不能放行；Esc 是收起浮层，不是替它做决定。"""
        import threading
        import time
        over.file_panel.close_all()
        over.resize(1000, 760)
        settled(over)
        if not over.plan_panel.isVisible():
            over._toggle_task_panel()
            settled(over)
        assert over.web_panels.covers_chat()
        holder, done = {"_session": session.get_active(), "kind": "command", "remember_key": "git"}, threading.Event()
        over._on_confirm_request("git status", holder, done)
        try:
            time.sleep(0.6)
            js(over, "1")
            assert js(over, "document.activeElement.closest('.gate')") is None
            over.chat_area.view.setFocus()
            js(over, "(document.querySelector('.gate').focus(), 1)")          # 点了露出来的那一截
            assert js(over, "document.hasFocus() && document.activeElement === document.querySelector('.gate')"), "键盘真在卡上，下面才算数"
            for key, ch in ((Qt.Key.Key_1, "1"), (Qt.Key.Key_Return, "\r"), (Qt.Key.Key_3, "3")):
                press(over, key, ch)
            js(over, "1")
            assert not done.is_set() and "allow" not in holder
            press(over, Qt.Key.Key_Escape)
            js(over, "1")
            spin(lambda: not over.plan_panel.isVisible(), 2000, "先收起浮层")
            assert not done.is_set(), "卡还在等"
        finally:
            over._cards.release_all()

    def test_python_does_not_hand_it_the_keyboard_either(self, over):
        import threading
        over.file_panel.close_all()
        over.resize(1150, 760)
        settled(over)
        if not over.plan_panel.isVisible():
            over._toggle_task_panel()
            settled(over)
        over._toggle_search()
        box = over._search_widget._input
        assert place(over, over._search_widget)[0] + over._search_widget.width() <= over.width() - 360, "搜索框让到浮层左边"
        box.clearFocus()
        over.project_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        over.project_btn.setFocus()
        over._on_confirm_request("git status", {"_session": session.get_active(), "kind": "command"}, threading.Event())
        try:
            assert over.focusWidget() is over.project_btn
        finally:
            over._cards.release_all()
            over._toggle_search()
            over.project_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def test_it_survives_the_page_starting_over(self, over):
        before = region(over, "#task"), over.file_panel.content.geometry()
        over.chat_area._crashes.clear()
        over.chat_area._recover()
        spin(lambda: over.chat_area._ready, 30000)
        settled(over)
        assert (region(over, "#task"), over.file_panel.content.geometry()) == before
        assert js(over, "document.getElementById('task').classList.contains('over')") is True

    def test_when_the_page_is_gone_nothing_is_cut(self, over):
        over.file_panel.close_all()
        over.resize(1000, 760)
        settled(over)
        if not over.plan_panel.isVisible():
            over._toggle_task_panel()
            settled(over)
        view = over.chat_area
        assert not over.footer_layout.parentWidget().mask().isEmpty()
        view.lost = True
        view.page_lost.emit("页面反复崩溃")
        try:
            settled_quietly(over)
            assert over.footer_layout.parentWidget().mask().isEmpty(), "浮层没画出来，底下那行不能还缺一截"
        finally:
            view.reload()
            spin(lambda: view._ready, 30000)
        settled(over)


def settled_quietly(w):
    QTest.qWait(300)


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

    def test_it_scrolls_back(self, task):
        with_plan(task, "\n".join(f"[ ] 第 {i} 步，说明长一点" for i in range(40)))
        js(task, "(document.querySelector('#task .tscroll').scrollTop = 300, 1)")
        spin(lambda: task.web_panels.scrolled.get("task") == 300, 3000)
        task.chat_area._crashes.clear()
        task.chat_area._recover()
        spin(lambda: task.chat_area._ready, 30000)
        assert abs(js(task, "document.querySelector('#task .tscroll').scrollTop") - 300) < 4 and len(texts(task, "#task .tstep")) == 40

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
    qt_tab(wide)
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
    qt_tab(wide)
    settled(wide)
    js(wide, "(window.hits = 0, addEventListener('mousedown', () => hits++, true), 1)")
    x, y, w, h = place(wide, wide.file_panel.content)
    mouse(wide, x + w // 2, y + h // 2)
    assert js(wide, "hits") == 0 and wide.file_panel.content.isAncestorOf(wide.childAt(QPoint(x + 20, y + 20)))
