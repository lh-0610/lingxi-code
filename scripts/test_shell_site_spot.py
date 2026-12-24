"""外壳里的侧栏浏览器在后台这一半：网页露在哪、什么时候让开、键盘归谁。真窗口、假的外壳那头，不起 Electron。

在没有 Qt 的进程里跑（conftest.NO_QT_FILES）。真起外壳的在 test_shell_browser_ui.py，标签自己的界面（工具条、提示页、网站弹的框……）
在 test_shell_site.py。
"""
import pytest

from src.box import Point
from src.browser import page
from src.loop import Timer
from src.loop_plain import loop as thread
from src.ui.desktop import FileDialog
from src.ui.shell_site import BAR, STATUS
from test_shell_view import spin, ui, window  # noqa: F401 - 夹具


def report(w, *tabs, current, **over):
    """外壳报来：开着这几个标签。over：改几样，每个标签都一样。"""
    rows = [{"id": t, "url": f"http://127.0.0.1/{t}", "title": f"第 {t} 页", "loading": False, "opener": None, "nav": 1, "failed": "", "crashed": False,
             "going": "", "cert": None, "back": False, "forward": False, **over} for t in tabs]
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
    """网页该占的那一块：面板给内容留的，去掉上面的工具条。"""
    r = w.file_panel.content_rect()
    return [r.x(), r.y() + BAR, r.width(), r.height() - BAR]


def out(w):
    """网页没露着：说了不露，或者说了它正被盖着。"""
    at = spot(w)
    return not isinstance(at, dict) or at["under"]


def test_the_page_fills_the_hole_the_panel_left(browsing):
    w = browsing
    assert spot(w) == {"tab": 1, "box": hole(w), "page": [0, 0, *hole(w)[2:]], "tools": None, "glow": hole(w), "under": False}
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
        orders = [i for i, m in enumerate(w.wire.said) if (m.get("site", {}).get("place") or {}).get("under")], [
            i for i, m in enumerate(w.wire.said) if any(op[0] == "popup" for op in m.get("ops", ()))]
        seen.update(under=spot(w)["under"], first=orders[0][-1] < orders[1][0])
        w.web_popups.desk.release_all()
    w.wire.said.clear()
    Timer.singleShot(0, look)
    if kind == "menu":
        w.web_panels.site._got_siteMore("w1", hole(w)[0] + hole(w)[2], hole(w)[1])
    else:
        dialogs.confirm_danger(w, "删除", "真的吗", "删除")
    assert seen == {"under": True, "first": True}
    assert spot(w)["tab"] == 1 and not out(w), "收了就回来"

    w.wire.said.clear()
    Timer.singleShot(0, lambda: spin(lambda: w.wire.told("pick")) or w.web_popups.desk.release_all())
    FileDialog.getOpenFileName(w, "选一个")
    assert spot(w) == "没说过"


def test_a_menu_far_away_leaves_the_page_alone(browsing):
    """底下那行的项目菜单在窗口左下角，怎么弹也够不到右边的网页：不用让。"""
    from src.ui import context_menus as cm
    w = browsing
    w.resize(1900, 900)
    spin(lambda: (spot(w) or {}).get("box") == hole(w), what="跟着窗口变")

    def at(x, y):
        """在窗口的 (x, y) 弹一个三项的菜单，说开着的时候网页让开了没有。"""
        menu, seen = cm.make_menu(w), []
        for name in ("甲", "乙", "丙"):
            cm.add_item(menu, name)
        Timer.singleShot(0, lambda: (seen.append(out(w)), w.web_popups.desk.release_all()))
        menu.exec(w.mapToGlobal(Point(x, y)))
        return seen[0]
    left, top, _wide, high = hole(w)
    assert at(300, 700) is False
    assert at(left - 200, top + 100) is True, "往右一翻就压到网页"
    assert at(left + 50, top + high - 5) is True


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
    """后台面板、回复里的本机链接：开在面板里；不是网址的不开。地球：没有网页就开一个空白标签，光标落在地址栏。"""
    ui.resize(1300, 800)
    ui._open_browser_in_panel("http://127.0.0.1:1/x")
    ui.file_panel.open_browser("file:///C:/Windows/win.ini")
    asked = [m["url"] for m in ui.wire.told("site") if m.get("drive") == "go"]
    assert asked == ["http://127.0.0.1:1/x"]
    ui.wire.said.clear()
    ui._open_browser_from_header()
    assert [m["op"] for m in ui.wire.told("site") if "op" in m] == ["tab_new"]
    report(ui, 7, current=7, url="about:blank")
    spin(lambda: ui.wire.ops("siteAddress"), what="光标放进地址栏")
    assert ui.wire.ops("siteAddress") == [["siteAddress", "w7"]] and ui.file_panel.isVisible()
    assert ui.wire.ops("site")[-1][1]["body"] == "empty" and out(ui), "空白页是我们自己画的，不露网页"
    report(ui, 7, 8, current=8, url="about:blank")
    spin(lambda: ui.file_panel.current_path() == "lingxi:browser#8", what="网站、灵犀开的")
    thread.spin_once()
    spin(lambda: ui.chat_area._queue == [], what="送出去")
    assert len(ui.wire.ops("siteAddress")) == 1, "不是用户要的空白标签，不拿键盘"
    page.close_browser()
    thread.spin_once()


def test_the_agents_status_covers_the_bottom_without_squeezing_the_page(browsing):
    """「灵犀正在……」那张卡垫在网页底下一截：网页露出来的矮了，自己多高没变，不重排。柔光照旧围着整块。"""
    w = browsing
    was = spot(w)
    w.wire.site._driver = None
    w.wire.site.activity.emit("点击")
    assert spot(w)["box"] == [*was["box"][:3], was["box"][3] - STATUS] and spot(w)["page"] == was["page"] and spot(w)["glow"] == was["box"]
    w.wire.site.activity.emit("")
    spin(lambda: spot(w) == was, what="停手一会儿就收")
