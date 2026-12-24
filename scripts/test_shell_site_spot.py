"""外壳里的侧栏浏览器在后台这一半：网页露在哪、什么时候让开、键盘归谁、没有界面可答的说一声。真窗口、假的外壳那头，不起 Electron。

在没有 Qt 的进程里跑（conftest.NO_QT_FILES）。真起外壳的在 test_shell_browser_ui.py（这几条原来是它的前半）。
"""
import pytest

from src.browser import page
from src.loop import Timer
from src.loop_plain import loop as thread
from src.ui.desktop import FileDialog
from test_shell_view import spin, ui, window  # noqa: F401 - 夹具


def report(w, *tabs, current):
    rows = [{"id": t, "url": f"http://127.0.0.1/{t}", "title": f"第 {t} 页", "loading": False, "opener": None, "nav": 1, "failed": ""} for t in tabs]
    w.wire.site.hear({"now": {"tabs": rows, "current": current, "seen": True}, "n": w.wire.site._n})


def spot(w):
    """最后一次说的：网页露在哪。"""
    said = [m["site"]["place"] for m in w.wire.said if "place" in m.get("site", {})]
    return said[-1] if said else "没说过"


@pytest.fixture
def browsing(ui):  # noqa: F811
    """灵犀开了一个网页，面板跟着打开了。"""
    ui.resize(1300, 800)
    report(ui, 1, current=1)
    spin(lambda: ui.file_panel.isVisible() and spot(ui) not in (None, "没说过"), what="面板打开、网页露出来")
    first = next(m["site"]["place"] for m in ui.wire.said if "place" in m.get("site", {}))
    assert first["page"][2] > 300, "一露出来就是该有的大小，不先按默认的小格子排一遍"
    yield ui
    ui.web_popups.desk.release_all()
    page.close_browser()
    thread.spin_once()
    ui.file_panel.close_all()


def hole(w):
    r = w.file_panel.content_rect()
    return [r.x(), r.y(), r.width(), r.height()]


def test_the_page_fills_the_hole_the_panel_left(browsing):
    w = browsing
    assert spot(w) == {"tab": 1, "box": hole(w), "page": [0, 0, *hole(w)[2:]]}
    before = w.file_panel.width()
    w.web_panels._got_grabEdge("file", 500)
    w.web_panels._got_dragEdge("file", 540)
    w.web_panels._got_dropEdge("file")
    spin(lambda: spot(w)["box"] == hole(w) and spot(w)["box"][2] == before - 40 - 25, what="跟着拖宽")
    w._set_browser_expanded(True)
    spin(lambda: spot(w)["box"] == hole(w) and spot(w)["box"][2] > before + 200, what="跟着放大")
    w._set_browser_expanded(False)
    w.file_panel.collapse()
    spin(lambda: spot(w) is None, what="收起面板，网页也收")
    assert page.is_browser_open(), "只是收起来，没关"
    w.file_panel.open_last_browser()
    w._settle_file_panel()
    spin(lambda: (spot(w) or {}).get("box") == hole(w), what="再打开")


def test_only_the_tab_in_front_shows(browsing):
    w = browsing
    report(w, 1, 2, current=2)
    spin(lambda: spot(w)["tab"] == 2, what="灵犀开了新标签，切过去")
    w.file_panel.open_file("a.py", [(1, "ctx", "x")])
    spin(lambda: spot(w) is None, what="看着文件：网页不露")
    report(w, 1, 2, current=1)
    thread.spin_once()
    assert spot(w) is None, "灵犀换了标签，不打断正看着文件的人"
    w.file_panel.pick(next(t["key"] for t in map(w.file_panel._tab, range(w.file_panel.tabs.count())) if t["text"] == "第 1 页"))
    spin(lambda: (spot(w) or {}).get("tab") == 1, what="点回网页标签")
    w.file_panel.close_file("lingxi:browser#1")
    assert [m["shutTab"] for m in w.wire.told("site") if "shutTab" in m] == [1]
    spin(lambda: (spot(w) or {}).get("tab") == 2, what="关了这个，露出另一个")


@pytest.mark.parametrize("kind", ["menu", "dialog"])
def test_a_popup_is_never_underneath_the_page(browsing, kind):
    """弹窗、菜单画在网页底下的那一层：先让网页让开，再画；收了再回来。选文件的系统对话框不用让。"""
    from src.ui import dialogs
    w = browsing
    seen = {}

    def look():
        spin(lambda: w.wire.ops("popup"), what="弹窗发给网页")
        orders = [i for i, m in enumerate(w.wire.said) if m.get("site", {}).get("place", 0) is None], [
            i for i, m in enumerate(w.wire.said) if any(op[0] == "popup" for op in m.get("ops", ()))]
        seen.update(spot=spot(w), first=orders[0][-1] < orders[1][0])
        w.web_popups.desk.release_all()
    w.wire.said.clear()
    Timer.singleShot(0, look)
    if kind == "menu":
        w._show_project_menu()
    else:
        dialogs.confirm_danger(w, "删除", "真的吗", "删除")
    assert seen == {"spot": None, "first": True}
    assert spot(w)["tab"] == 1, "收了就回来"

    w.wire.said.clear()
    Timer.singleShot(0, lambda: spin(lambda: w.wire.told("pick")) or w.web_popups.desk.release_all())
    FileDialog.getOpenFileName(w, "选一个")
    assert spot(w) == "没说过"


def test_the_task_panel_lies_over_the_page_without_squeezing_it(browsing):
    """任务面板当浮层压着网页：只露没压住的那截，网页自己多宽不变（不重排）。"""
    w = browsing
    wide = spot(w)["page"][2]
    w.file_panel.land(w.file_panel.content_rect(), cover=hole(w)[0] + 100)
    assert spot(w)["box"][2] == 100 and spot(w)["page"][2] == wide


def test_a_card_does_not_take_the_keyboard_from_the_page(browsing):
    w = browsing
    w.wire.site.hear({"focus": True})
    assert w.web_composer.cards._take_keyboard() is False
    w.wire.site.hear({"focus": False})
    assert w.web_composer.cards._take_keyboard() is True


def test_opening_from_the_panel_and_the_globe(ui):  # noqa: F811
    """后台面板、回复里的本机链接：开在面板里；不是网址的不开。地球：没有网页时说一声，不开一个没地址栏的空白页。"""
    ui._open_browser_in_panel("http://127.0.0.1:1/x")
    ui.file_panel.open_browser("file:///C:/Windows/win.ini")
    asked = [m["site"]["args"]["url"] for m in ui.wire.said if m.get("site", {}).get("op") == "open"]
    assert asked == ["http://127.0.0.1:1/x"]
    ui.wire.said.clear()
    ui._open_browser_from_header()
    assert "还没有打开的网页" in ui.wire.told("toast")[-1] and not ui.wire.told("site")


def test_what_is_blocked_is_said(ui):  # noqa: F811
    """用户自己点出来、这一步还没有界面可答的：拦下，说清楚。"""
    ui.wire.site.hear({"event": ["cert", "https://127.0.0.1:8443/", "ERR"]})
    spin(lambda: ui.wire.told("toast"), what="说一声")
    assert "证书" in ui.wire.told("toast")[0]
    ui.wire.said.clear()
    ui.wire.site.hear({"ask": 5, "kind": "confirm", "url": "http://127.0.0.1/", "text": "删除吗"})
    spin(lambda: {"answer": 5, "value": [False, ""]} in ui.wire.told("site"), what="按取消回话")
    assert ui.wire.told("blocked"), "说一声还没有这个界面"
