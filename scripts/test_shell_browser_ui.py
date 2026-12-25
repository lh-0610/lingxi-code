"""外壳里的侧栏浏览器：网页画在哪、什么时候让开、键盘归谁、窗口收着时照样干活、后台没了一起收。

真起外壳（窗口在屏幕外、静音、不抢焦点）。不起 Electron、看后台说了什么的那半在 test_shell_site_spot.py；引擎和规矩在 test_shell_browser.py。
"""
import http.server
import json
import os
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
    s.until("!document.querySelector('#file .sstatus')")         # 停手一会儿，状态卡就收了
    s.wait(lambda: same_place(s), "网页占满整块")
    # 画在哪：正好是界面给内容留出来的那块
    place = s.site("return site.place")
    hole = s.js("(r => [r.right, r.bottom])(document.querySelector('#file').getBoundingClientRect())")
    x, y, w, h = place["box"]
    assert abs(x + w + 12 - hole[0]) <= 1 and abs(y + h + 8 - hole[1]) <= 1 and w > 250 and h > 500, (place, hole)
    drawn = s.js("(r => [r.left, r.top, r.width, r.height])(document.querySelector('#file .shole').getBoundingClientRect())")
    assert all(abs(a - b) <= 1 for a, b in zip(drawn, place["box"])), ("界面页给网页留的，和外壳摆网页的是同一块", drawn, place["box"])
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
    assert s.site("return [site.place.under, site.tab.box.getVisible()]") == [False, True], "离得远的菜单不用让"
    s.ask("key", code="Escape")
    s.until("!document.querySelector('#popups .pmenu')")
    tap(s, "document.querySelector('#file .sbar > span button')")
    s.until("!!document.querySelector('#popups .pmenu')")
    assert s.site("return [site.place.under, site.tab.box.getVisible()]") == [True, False]
    s.until("document.querySelector('#file .sstill')?.naturalWidth > 100")       # 垫着它刚才的样子
    s.ask("key", code="Escape")
    s.wait(lambda: s.site("return site.place") == place, "回到原处")
    # 收起面板，再把窗口收进托盘：照样点得到、截得到
    tap(s, "[...document.querySelectorAll('#file .ftool')].at(-1)")
    s.wait(lambda: s.site("return site.place") is None, "面板收起了")
    assert s.site("return !site.halo.own?.isVisible()"), "柔光也跟着收"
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


def same_place(s):
    """界面页留的空，和外壳摆网页、开发者工具的地方，对得上。"""
    holes = s.js("[...document.querySelectorAll('#file .shole')].map(h => (r => [r.left, r.top, r.width, r.height])(h.getBoundingClientRect()))")
    status = s.js("document.querySelector('#file .sstatus')?.getBoundingClientRect().height ?? 0")
    place = s.site("return site.place")
    holes[0][3] -= status                        # 状态卡垫在网页底下那一截
    want = [place["box"], *([place["tools"]] if place["tools"] else [])]
    return len(holes) == len(want) and all(abs(a - b) <= 1 for h, w in zip(holes, want) for a, b in zip(h, w))


@real
def test_using_the_browser_by_hand(shell):
    """不靠模型：地球 → 地址栏打开 → 逛 → 网站弹框（确认卡来了照样能点）→ 登录 → 下载 → 开发者工具 → 清掉数据。每一步网页都摆在留出来的那一块。"""
    s, base = shell, serve()

    def go(url):
        s.js(f"(i => {{ i.focus(); i.select(); document.execCommand('insertText', false, {json.dumps(url)}); return 1; }})(document.querySelector('#file .saddr'))")
        s.ask("key", code="Return")

    def by_hand(code):
        """网页上用户点出来的。"""
        s.site(f"site.tab.web.executeJavaScript({json.dumps(code)}, true).catch(() => {{}}); return 1")
    at = lambda what: s.js(f"!!document.querySelector('#file {what}')")       # noqa: E731
    tap(s, "document.querySelector('#top [title*=\"浏览器\"]')")
    s.until("document.activeElement?.matches('#file .saddr')")
    s.until("!!document.querySelector('#file .sempty')")
    assert s.site("return site.place") is None
    go(base.split("//")[1] + "/setcookie")
    s.wait(lambda: s.site("return site.tab.url()").endswith("/setcookie") and s.site("return !!site.place"), "只写了主机名也打得开")
    go(base + FORM)
    s.wait(lambda: s.on_page("document.title") == "表单页", "打开表单页")
    assert same_place(s)
    tap(s, "document.querySelector('#file .stool')")
    s.wait(lambda: s.site("return site.tab.url()").endswith("/setcookie"), "后退")
    tap(s, "document.querySelectorAll('#file .stool')[1]")
    s.wait(lambda: s.site("return site.tab.url()").endswith(FORM), "前进")

    # 手机版：网页摆成手机那么宽、在中间，界面页画的那一框对得上；菜单盖着时垫的截图也在那儿；换回来占满
    phone = "[...document.querySelectorAll('#file .stool')].find(b => /手机版|电脑版/.test(b.title))"
    s.site("win.setContentSize(1500, 860)")
    s.wait(lambda: same_place(s), "窗口拉宽")
    tap(s, phone)
    s.wait(lambda: s.site("return site.tab.phone && !site.tab.loading && site.place.page[2] < site.place.room[0] ? site.place.page[2] : 0") == 390, "换成手机版")
    frame = s.js("(r => [r.left, r.top, r.width, r.height])(document.querySelector('#file .sphone').getBoundingClientRect())")
    place = s.site("return site.place")
    assert all(abs(a - b) <= 1 for a, b in zip(frame, place["box"])), (frame, place)
    s.wait(lambda: s.on_page("[screen.width, /Android/.test(navigator.userAgent)]") == [390, True], "网页也这么看")
    tap(s, phone)
    s.wait(lambda: not s.site("return !!site.tab.phone || site.tab.loading") and same_place(s) and not s.js("!!document.querySelector('#file .sphone')"), "换回电脑版")
    s.site("await site.tab.painted(); return 1")        # 第一帧还没画出来就弹框的话，截不到垫着的那张（刷新后也一样），框照样好用

    # 网站弹框的时候来了确认卡：两边各点各的
    by_hand("document.title = String(confirm('网站说的话'))")
    s.until("document.querySelector('#file .ssaid')?.textContent === '网站说的话'")
    s.until("document.querySelector('#file .sstill')?.naturalWidth > 100")
    assert s.site("return site.tab.box.getVisible()") is False
    s.say("写文件")
    time.sleep(0.7)
    assert at(".sask")
    s.click("接受并写入")
    s.wait(lambda: s.file(), "确认卡照样点得到")
    assert at(".sask"), "点确认卡没有顺带答了网站"
    tap(s, "document.querySelector('#file .sask .main')")
    s.wait(lambda: s.on_page("document.title") == "true", "网站拿到了答复")
    s.wait(lambda: s.site("return site.tab.box.getVisible()"), "网页回来了")

    # 要登录的
    go(base + "/basic")
    s.until("!!document.querySelector('#file [name=password]')")
    time.sleep(0.6)
    for name, text in (("user", "admin"), ("password", "s3cret")):
        s.js(f"(i => {{ i.focus(); document.execCommand('insertText', false, '{text}'); return 1; }})(document.querySelector('#file [name={name}]'))")
    tap(s, "document.querySelector('#file .sask .main')")
    s.wait(lambda: not at(".sask") and s.site("return [site.tab.url(), site.tab.loading]") == [base + "/basic", False], "登录了")
    assert "s3cret" not in s.log() and "s3cret" not in s.js("document.documentElement.outerHTML")

    # 下载
    go(base + FORM)
    s.wait(lambda: s.on_page("document.title") == "表单页", "回到表单页")
    by_hand("location.href = '/attachment.txt'")
    s.until("!!document.querySelector('#file .sdown')")
    time.sleep(0.6)
    tap(s, "document.querySelector('#file .sask .main')")
    s.until("!!document.querySelector('#file .ssaved')")
    saved = s.js("document.querySelector('#file .ssaved span').textContent").removeprefix("已下载 ")
    assert os.path.exists(os.path.join(s.data, "shell", saved)) and same_place(s), saved
    tap(s, "document.querySelector('#file .ssaved button')")
    s.wait(lambda: s.state["marks"].get("open", "").replace("\\", "/").endswith(f"shell/{saved}"), "点了才打开")

    # 开发者工具，拖分隔条
    tap(s, "document.querySelector('#file .stool[title^=开发者]')")
    s.wait(lambda: s.site("return !!site.tab.tools?.getVisible()"), "停靠的开发者工具")
    s.wait(lambda: same_place(s), "上下都对得上")
    was = s.site("return site.place.tools[3]")
    x, y = s.js("(r => [Math.round(r.left + 60), Math.round(r.top + 3)])(document.querySelector('#file .sgrip').getBoundingClientRect())")
    s.ask("mouse", events=[{"type": "mouseDown", "x": x, "y": y, "button": "left", "clickCount": 1}, *({"type": "mouseMove", "x": x, "y": y - d, "button": "left", "modifiers": ["leftButtonDown"]} for d in (20, 60)),
                           {"type": "mouseUp", "x": x, "y": y - 60, "button": "left", "clickCount": 1}])
    s.wait(lambda: abs(s.site("return site.place.tools[3]") - was - 60) <= 4 and same_place(s), "跟着分隔条")
    tap(s, "document.querySelector('#file .stool[title^=开发者]')")

    # 清掉浏览器数据：先问，确认了才清
    cookies = lambda: s.site("return (await site.session.cookies.get({})).length")       # noqa: E731
    assert cookies() == 1
    for sure in (False, True):
        tap(s, "document.querySelector('#file .sbar > span button')")
        s.until("!!document.querySelector('#popups .pmenu')")
        s.js("([...document.querySelectorAll('#popups .pmenu > div')].find(d => d.textContent.startsWith('清掉')).click(), 1)")
        s.until("!!document.querySelector('#popups .pcard')")
        assert "退出所有网站的登录" in s.js("document.querySelector('#popups .pcard').innerText")
        time.sleep(0.7)
        tap(s, f"[...document.querySelectorAll('#popups .pcard footer button')].find(b => b.textContent === '{'清掉' if sure else '取消'}')")
        s.until("!document.querySelector('#popups .pcard')")
        s.wait(lambda: cookies() == (0 if sure else 1), "清了" if sure else "没清")
    assert s.site("return site.tabs.size") == 0
    assert not [line for line in s.log().splitlines() if "ERROR" in line or "Traceback" in line]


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

