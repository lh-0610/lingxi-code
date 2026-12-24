"""外壳里的侧栏浏览器：网页画在哪、什么时候让开、键盘归谁、窗口收着时照样干活、后台没了一起收。

真起外壳（窗口在屏幕外、静音、不抢焦点）。不起 Electron、看后台说了什么的那半在 test_shell_site_spot.py；引擎和规矩在 test_shell_browser.py。
"""
import http.server
import json
import sys
import threading
import time

import pytest

from test_shell_browser import Handler, elsewhere
from test_shell_daily import Daily
from test_shell_electron import EXE, tap
from test_shell_view import spin, ui, window  # noqa: F401 - 夹具

FORM = "/form.html"
real = pytest.mark.skipif(sys.platform != "win32" or not EXE, reason="没有 electron.exe")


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

