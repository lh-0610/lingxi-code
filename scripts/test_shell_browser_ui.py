"""外壳里的侧栏浏览器：网页画在哪、什么时候让开、键盘归谁、窗口收着时照样干活、后台没了一起收。

前半在界面线程里测（假外壳，看说了什么），后半真起外壳（窗口在屏幕外、静音、不抢焦点）。引擎和规矩在 test_shell_browser.py。
"""
import http.server
import json
import sys
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication

from src.browser import page
from test_shell_browser import Handler, elsewhere
from test_shell_daily import Daily
from test_shell_electron import EXE, tap
from test_shell_view import spin, ui, window  # noqa: F401 - 夹具

FORM = "/form.html"
real = pytest.mark.skipif(sys.platform != "win32" or not EXE, reason="没有 electron.exe")


# ── 网页露在哪（假外壳） ──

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
    QApplication.processEvents()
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
    QApplication.processEvents()
    assert spot(w) is None, "灵犀换了标签，不打断正看着文件的人"
    w.file_panel.pick(next(t["key"] for t in map(w.file_panel._tab, range(w.file_panel.tabs.count())) if t["text"] == "第 1 页"))
    spin(lambda: (spot(w) or {}).get("tab") == 1, what="点回网页标签")
    w.file_panel.close_file("lingxi:browser#1")
    assert [m["shutTab"] for m in w.wire.told("site") if "shutTab" in m] == [1]
    spin(lambda: (spot(w) or {}).get("tab") == 2, what="关了这个，露出另一个")


@pytest.mark.parametrize("kind", ["menu", "dialog"])
def test_a_popup_is_never_underneath_the_page(browsing, kind):
    """弹窗、菜单画在网页底下的那一层：先让网页让开，再画；收了再回来。选文件的系统对话框不用让。"""
    from PySide6.QtCore import QTimer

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
    QTimer.singleShot(0, look)
    if kind == "menu":
        w._show_project_menu()
    else:
        dialogs.confirm_danger(w, "删除", "真的吗", "删除")
    assert seen == {"spot": None, "first": True}
    assert spot(w)["tab"] == 1, "收了就回来"

    w.wire.said.clear()
    QTimer.singleShot(0, lambda: spin(lambda: w.wire.told("pick")) or w.web_popups.desk.release_all())
    from PySide6.QtWidgets import QFileDialog
    QFileDialog.getOpenFileName(w, "选一个")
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


# ── 真外壳 ──

def serve() -> str:
    a, b = (http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2))
    for s in (a, b):
        s.daemon_threads = True
        threading.Thread(target=s.serve_forever, daemon=True).start()
    Handler.cross_base = f"http://localhost:{b.server_port}"
    return f"http://127.0.0.1:{a.server_port}"


class Browsing(Daily):
    DONE = "document.querySelector('#col').innerText.split('做完了').length"

    def site(self, code):
        """在主进程里跑一段，site 是侧栏浏览器。"""
        return self.ask("site", code=code)

    def on_page(self, code):
        return self.site(f"return site.tab.web.executeJavaScript({json.dumps(code)})")

    def tell(self, text, press="允许", secs=20):
        """跟灵犀说一句，来的卡都按 press，等它做完。返回来了几张。"""
        n, cards, end = self.js(self.DONE), 0, time.monotonic() + secs
        self.send(text)
        while self.js(self.DONE) == n or self.js("document.querySelector('#send').classList.contains('stop')"):
            assert time.monotonic() < end, f"没做完：{self.js('document.querySelector(`#col`).innerText')[-300:]}"
            card = self.js("document.querySelector('.gate')?.dataset.id ?? ''")
            if card:
                time.sleep(0.6)
                self.click(press)
                self.until(f"document.querySelector('.gate')?.dataset.id !== {json.dumps(card)}")       # 后面可能紧跟着又来一张
                cards += 1
            time.sleep(0.05)
        return cards


@pytest.fixture
def shell(tmp_path):
    s = Browsing(str(tmp_path))
    s.ready()
    yield s
    if s.p.poll() is None:
        s.p.kill()
    s.p.wait(10)


@real
def test_browsing_in_the_real_shell(shell):
    """真外壳、真界面、真后台、假模型：打开、填、点（每样都问过）、截图、读；网页画在留出来的那块；用户能用鼠标键盘；
    菜单开着时让开；收起面板、窗口收进托盘照样干活；关掉干净。"""
    s, base = shell, serve()
    assert s.tell("试网页 " + base + FORM) == 2, "填和点各问一次，打开、截图、读本机页面不问"
    assert s.on_page("[document.querySelector('input').value, document.querySelectorAll('#list li').length]") == ["灵犀", 2]
    assert "新行 1" in s.js(STILL)
    # 画在哪：正好是界面给内容留出来的那块
    place = s.site("return site.place")
    hole = s.js("(r => [r.right, r.bottom])(document.querySelector('#file').getBoundingClientRect())")
    x, y, w, h = place["box"]
    assert abs(x + w + 12 - hole[0]) <= 1 and abs(y + h + 8 - hole[1]) <= 1 and w > 250 and h > 500, (place, hole)
    assert s.on_page("[innerWidth, innerHeight, document.visibilityState]") == [w, h, "visible"]
    assert s.site("return [site.tab.web.getOSProcessId() !== win.webContents.getOSProcessId(), site.session !== win.webContents.session]") == [True, True]
    # 用户自己用：点、打字
    at = s.on_page("(r => [Math.round(r.left + 5), Math.round(r.top + 5)])(document.querySelectorAll('input')[1].getBoundingClientRect())")
    s.site(f"for (const type of ['mouseDown', 'mouseUp']) site.tab.web.sendInputEvent({{ type, x: {at[0]}, y: {at[1]}, button: 'left', clickCount: 1 }});"
           "for (const type of ['keyDown', 'char', 'keyUp']) site.tab.web.sendInputEvent({ type, keyCode: 'u' })")
    s.wait(lambda: s.on_page("document.querySelectorAll('input')[1].value") == "u", "用户打的字进了网页")
    # 菜单盖着的时候
    tap(s, "document.querySelector('#side .srow')", "right")
    s.until("!!document.querySelector('#popups .pmenu')")
    assert s.site("return [site.place, site.tab.box.getVisible()]") == [None, False]
    s.ask("key", code="Escape")
    s.wait(lambda: s.site("return site.place") == place, "回到原处")
    # 收起面板，再把窗口收进托盘：照样点得到、截得到
    tap(s, "[...document.querySelectorAll('#file .ftool')].at(-1)")
    s.wait(lambda: s.site("return site.place") is None, "面板收起了")
    s.tell("点 添加一行")
    assert s.on_page("document.querySelectorAll('#list li').length") == 3
    n = s.js(s.DONE)
    s.send("截图")
    s.away()
    s.wait(lambda: s.js(s.DONE) > n, "窗口藏着时截完", 20)
    assert "浏览器截图" in s.js(STILL).rsplit("截图", 1)[0] + s.js(STILL) and "没显示" not in s.js(STILL)
    pid = s.state["pid"]
    s.last("close")
    s.leaves([pid])


STILL = "document.querySelector('#col').innerText"


@real
def test_the_backend_dies_and_the_login_stays(shell):
    """后台没了：网页一起收掉，不留一个没人管的网页盖在说明上。重新启动以后登录还在；退出再开也在。"""
    s, base = shell, serve()
    s.tell("打开网页 " + base + "/setcookie")
    assert s.site("return site.tabs.size") == 1
    s.ask("kill", what="backend")
    s.until("document.body.innerText.includes('后台进程没了')")
    assert s.site("return [site.tabs.size, site.place, win.contentView.children.length]") == [0, None, s.site("return win.contentView.children.length")]
    assert s.site("return site.asking.size + site.jobs.size") == 0
    s.js("(document.querySelector('a[href$=restart]').click(), 1)")
    s.ready()
    s.tell("打开网页 " + base + "/whoami")
    assert s.on_page("document.body.innerText") == "lx_probe=1"
    pid = s.state["pid"]
    s.last("close")
    s.leaves([pid])
    again = Browsing(s.data)
    try:
        again.ready()
        again.tell("打开网页 " + base + "/whoami")
        assert again.on_page("document.body.innerText") == "lx_probe=1"
    finally:
        again.p.kill()
        again.p.wait(10)


@real
def test_the_keyboard_never_falls_on_a_card(tmp_path):
    """真焦点：在隐藏桌面里跑 shell_browser_focus.py。"""
    elsewhere("shell_browser_focus.py", tmp_path)

