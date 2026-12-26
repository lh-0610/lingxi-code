"""外壳里的侧栏浏览器：引擎（electron/browser*.ts）和它的规矩，跑在只有浏览器的小外壳里（shell_browser_host.py）。

工具各自的行为在 test_browser_bridge.py、test_browser_gate_real.py，这里是引擎自己的：网站碰不到我们、只认自己问的、
协议和权限、新窗口、停下和迟到的回话、登录数据、藏着时照样干活。真外壳里画在哪、键盘归谁在 test_shell_browser_ui.py。页面都是本机的，不连外网。没有 electron.exe 就跳过（不起外壳的几条照跑）。
"""
import http.server
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time

import pytest

import shell_browser_host
import test_browser_bridge as tools_pages
from src import session, state
from src.browser import bridge, page, security, shell_engine, shell_keys
from src.loop import loop as thread

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
FORM = "/form.html"
real = pytest.mark.skipif(not shell_browser_host.EXE, reason="没有 electron.exe")


class Handler(tools_pages._Handler):
    """test_browser_bridge.py 那套测试页，加几样这里要的。"""
    agent = ""                                   # 最近一次来要网页的说自己是谁

    def do_GET(self):
        path = self.path.split("?")[0]
        if path != "/favicon.ico":
            Handler.agent = self.headers["User-Agent"]
        if path == "/page":                       # /page?<网页内容>：现写一页
            from urllib.parse import unquote
            return self._give(unquote(self.path.split("?", 1)[1]))
        if path == "/whoami":
            return self._give(f"<h1>{self.headers.get('Cookie') or '没有登录'}</h1>")
        if path == "/tofile":
            self.send_response(302)
            self.send_header("Location", "file:///C:/Windows/win.ini")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        return super().do_GET()

    def _give(self, html):
        body = f"<!doctype html><meta charset=utf-8><title>页</title>{html}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


@pytest.fixture(scope="module")
def base():
    a, b = serve(), serve()
    Handler.cross_base = f"http://localhost:{b.server_port}"       # 名字不同才算两个网站，各在各的进程里；只差端口的不算
    yield f"http://127.0.0.1:{a.server_port}"
    a.shutdown()
    b.shutdown()


@pytest.fixture(scope="module")
def host(tmp_path_factory):
    yield from shell_browser_host.start(tmp_path_factory.mktemp("host"))


@pytest.fixture
def web(host, monkeypatch):
    """干净的浏览器：之前的标签都关了，没有人在操作。"""
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    bridge.use(host.engine)                      # 中间别的用例可能换过
    page.use_engine(host.engine)
    state.stop_flag = False
    page.drain_model_events()
    yield host
    state.stop_flag = False
    host.engine.call("close", timeout=10)
    host.engine.place(None)


def go(web, url, **kw):
    r = web.engine.call("open", url=url, timeout=kw.pop("timeout", 15))
    assert r["ok"], r
    return r


def write(web, base, html):
    """开一页现写的，返回打开的结果。"""
    from urllib.parse import quote
    return go(web, f"{base}/page?{quote(html)}")


def until(look, secs=5, what=""):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        thread.spin_once()
        if got := look():
            return got
        time.sleep(0.02)
    raise AssertionError(f"等不到：{what}")


def show(web, w=900, h=700):
    """当作面板开着。"""
    web.show(w, h)


def by_user(web, x, y):
    """用户在网页上点一下（不经过桥，灵犀没在操作）。"""
    web.run(f"for (const type of ['mouseMove', 'mouseDown', 'mouseUp']) browser.tab.web.sendInputEvent({{ type, x: {x}, y: {y}, button: 'left', clickCount: 1 }})")


def events(web):
    return web.page_js("window.L ?? []")


# ── 网站碰不到我们，冒充不了 ──

@real
def test_the_site_sees_nothing_of_ours(web, base):
    """顶层、同站子框架、跨站子框架都一样：没有 Node、没有 tree.ts、没有通道；多出来的只有 prompt（Electron 不带它）。"""
    look = "[typeof require, typeof process, typeof module, typeof __lx, typeof ipcRenderer, typeof lxShell, typeof lxElsewhere, typeof prompt].join()"
    inner = f"<script>top.postMessage({look}, '*')</script>"
    from urllib.parse import quote
    frames = "".join(f"<iframe src=\"{b}/page?{quote(inner)}\"></iframe>" for b in (base, Handler.cross_base))
    write(web, base, f"<script>window.seen = [{look}]; onmessage = e => seen.push(e.data)</script>{frames}")
    until(lambda: web.page_js("seen.length === 3"), what="三处都看过")
    nothing = ",".join(["undefined"] * 7 + ["function"])
    assert web.page_js("seen") == [nothing] * 3
    assert web.engine.call("lx", method="state")["ok"], "我们自己那层在"
    assert web.engine.call("lx", method="state", frame="f.0")["ok"] and web.engine.call("lx", method="state", frame="f.1")["ok"]
    prefs = web.run("return browser.tab.web.getLastWebPreferences()")
    assert [prefs[k] for k in ("sandbox", "contextIsolation", "nodeIntegration", "webviewTag")] == [True, True, False, False] and prefs.get("webSecurity", True)
    assert "Electron" not in web.page_js("navigator.userAgent") and web.page_js("navigator.webdriver") is False
    pids = web.run("const t = browser.tab.web.mainFrame; return [t.osProcessId, ...t.frames.map(f => f.osProcessId)]")
    assert pids[0] == pids[1] != pids[2], "跨站的在自己的进程里：这条测的真是两个网站"


@real
def test_only_the_frame_that_was_asked_can_answer(web, base):
    """问顶层的话，子框架（可能是别的网站）拿着编号来答也不算；编号对不上的不算；答过的不再算第二遍。"""
    write(web, base, f"<h1>真的</h1><iframe src='{Handler.cross_base}{FORM}'></iframe>")
    got = web.run("""
        const t = browser.tab;
        const main = t.web.mainFrame, inner = main.frames[0];
        const asked = t.lx('readText', {});
        for (let n = 0; n < 50 && !t.asks.size; n++) await null;         // 一问出去就拿编号，赶在真的回答前面
        const [id] = [...t.asks.keys()];
        if (!id) throw new Error('没拿到编号，下面的等于没测');
        const forged = JSON.stringify({ ok: true, text: '假的' });
        t.web.ipc.emit('lx-answer', { senderFrame: inner }, id, forged);
        t.web.ipc.emit('lx-answer', { senderFrame: main }, 'x' + id, forged);
        const text = (await asked).text;
        t.web.ipc.emit('lx-answer', { senderFrame: main }, id, forged);
        return [text, t.asks.size];
    """)
    assert "真的" in got[0] and "假的" not in got[0] and got[1] == 0, got


@real
def test_electron_adds_nothing_to_the_sites_console(web, base):
    """Electron 自己的安全提示混进控制台，模型会以为是网站的问题。"""
    write(web, base, "<script>console.log('网站自己的')</script>")
    said = web.engine.call("console")["entries"]
    assert [e["text"].split(" @ ")[0] for e in said] == ["网站自己的"], said


# ── 协议、权限 ──

@real
def test_only_http_and_blank_at_the_top(web, base):
    """顶层只放 http(s) 和 about:blank：网站自己跳、服务器转、开新窗口、我们叫它开，都一样。网站自己造的 blob: 页也不行，
    它带着这个网站的身份，内核本来是放的。"""
    home = write(web, base, "<h1>家</h1>")["url"]
    urls = ["file:///C:/Windows/win.ini", "chrome://version", "mailto:a@b.c", "ms-settings:", "data:text/html,<h1>x", "lx://app/", "view-source:" + home,
            web.page_js("window.made = URL.createObjectURL(new Blob(['<h1>造的</h1>'], { type: 'text/html' }))")]
    stay = lambda: web.run("return [browser.tab.url(), browser.tabs.size]") == [home, 1]       # noqa: E731
    for url in urls:
        web.page_js(f"(() => {{ try {{ location.href = {json.dumps(url)} }} catch {{ }} }})()")
        time.sleep(0.15)
        assert stay(), url
        assert "只能打开" in web.engine.call("open", url=url, timeout=5)["error"] and stay(), url
        # 当作是用户点出来的：不然自己弹的本来就拦，测不到协议
        web.run(f"browser.modelAt = Date.now(); await browser.tab.web.executeJavaScript({json.dumps(f'(() => {{ try {{ window.open({json.dumps(url)}) }} catch {{ }} }})()')}, true)")
        assert stay(), url


@real
def test_other_ways_out_of_http(web, base):
    r = web.engine.call("open", url=base + "/tofile", timeout=5)
    assert not r["ok"] and not web.engine.call("qturl")["url"].startswith("file"), r
    write(web, base, "<h1>家</h1>")
    web.page_js("location.href = 'about:blank'; 1")
    until(lambda: web.engine.call("qturl")["url"] == "about:blank", what="空白页照放")
    write(web, base, "<iframe src='file:///C:/Windows/win.ini'></iframe><iframe src='data:text/html,<h1>sandbox</h1>'></iframe>")
    until(lambda: "sandbox" in str(web.engine.call("lx", method="readText", frame="f.1").get("text")), what="子框架里的 data: 照常显示")
    r = web.engine.call("lx", method="readText", frame="f.0")
    assert not r["ok"] and r["wallMs"] < 1500, f"本机文件读不到，而且马上说，不干等：{r}"


@real
def test_permissions_are_all_refused(web, base):
    write(web, base, "<h1>x</h1>")
    show(web)                                    # 有几样网页藏着时根本不去问
    asks = {
        "定位": "new Promise(d => navigator.geolocation.getCurrentPosition(() => d('给了'), e => d('不给 ' + e.code)))",
        "通知": "Notification.requestPermission().then(p => p === 'granted' ? '给了' : '不给')",
        "摄像头": "navigator.mediaDevices.getUserMedia({ video: true }).then(() => '给了', () => '不给')",
        "麦克风": "navigator.mediaDevices.getUserMedia({ audio: true }).then(() => '给了', () => '不给')",
        "录屏": "navigator.mediaDevices.getDisplayMedia().then(() => '给了', () => '不给')",
        "读剪贴板": "navigator.clipboard.readText().then(() => '给了', () => '不给')",
        "写剪贴板": "navigator.clipboard.writeText('网站写的').then(() => '给了', () => '不给')",
        "全屏": "document.body.requestFullscreen().catch(() => {}), new Promise(d => setTimeout(() => d(document.fullscreenElement ? '给了' : '不给'), 500))",
        "MIDI": "navigator.requestMIDIAccess({ sysex: true }).then(() => '给了', () => '不给')",
    }
    for name, code in asks.items():
        # 带着「用户刚点过」去要：不带的话有几样浏览器自己就不给，测了等于没测
        got = web.run(f"return Promise.race([browser.tab.web.executeJavaScript({json.dumps(code)}, true), new Promise(d => setTimeout(() => d('没回答'), 3000))])")
        assert got.startswith("不给"), (name, got)


def elsewhere(script, *args, clipboard=False):
    """在用户看不见的地方跑一段检查，最后一行要是 OK（hidden_desktop.py）。"""
    pytest.importorskip("win32service")
    here = os.path.join(ROOT, "scripts")
    out = subprocess.run([sys.executable, os.path.join(here, "hidden_desktop.py"), *(["--clipboard"] if clipboard else []), os.path.join(here, script), *map(str, args)],
                         capture_output=True, stdin=subprocess.DEVNULL, timeout=100, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    said = out.stdout.decode("utf-8", "replace") + out.stderr.decode("utf-8", "replace")
    assert said.strip().splitlines()[-1:] == ["OK"], said[-3000:]


@real
def test_scripts_cannot_replace_the_users_clipboard(tmp_path):
    """网站的「复制」按钮、自己塞东西、冒充按键、navigator.clipboard：都改不了用户的剪贴板；用户按 Ctrl+C 照常。
    在另一个窗口站里真的写、真的读，碰不到用户的。"""
    elsewhere("shell_browser_clipboard.py", tmp_path, clipboard=True)


# ── 新窗口 ──

@real
def test_new_windows(web, base):
    """用户点出来的开成新标签，而且能把结果传回来（第三方登录靠它）；自己弹的拦下；关得掉；最多十个。"""
    blocked = []
    page._notifier.popup_blocked.connect(blocked.append)
    write(web, base, f"""<button id=b style='position:absolute;left:0;top:0;width:100px;height:40px' onclick="window.w = window.open('{base}{FORM}')">登录</button>
        <script>onmessage = e => document.title = '传回来了 ' + e.data</script>""")
    show(web)
    web.page_js("window.open('/form.html?ad'); 1")
    until(lambda: blocked, what="网页自己弹的拦下并说一声")
    assert blocked == [base + "/form.html?ad"] and len(page._browser.tabs) == 1
    by_user(web, 20, 20)
    until(lambda: len(page._browser.tabs) == 2 and page._browser.current.title == "表单页", what="用户点的开成新标签")
    first, second = page._browser.tabs
    assert page._browser.current_id == second and page._browser.tabs[second].opener == first
    web.page_js("opener.postMessage('口令', '*'); 1")
    web.engine.select(first)
    until(lambda: page._browser.current.title == "传回来了 口令", what="和原来那页说得上话")
    web.page_js("w.close(); 1")
    until(lambda: list(page._browser.tabs) == [first], what="网站自己关掉的标签没了")
    web.page_js("window.open('/form.html'); 1")
    time.sleep(0.2)
    assert len(page._browser.tabs) == 1, "点一下只能开一个：刚才那下已经用掉了"
    for n in range(2, page.MAX_TABS + 1):
        assert web.engine.call("tab_new")["ok"], n
    assert "开满" in web.engine.call("tab_new")["error"]
    page._notifier.popup_blocked.disconnect(blocked.append)


@real
def test_a_blank_tab_after_a_popup_is_its_own_page(web, base):
    """网页弹过新窗口再点 +：弹出来的那页还在，加号开的是另一个网页；关掉浏览器再开也好使（以前两个标签是同一个网页，之后再也打不开）。"""
    write(web, base, "<a id=a href='/whoami' target=_blank>新窗口</a>")
    show(web)
    web.run("browser.tab.activeAt = Date.now(); return browser.tab.web.executeJavaScript(\"(document.getElementById('a').click(), 1)\", true)")
    until(lambda: len(page._browser.tabs) == 2 and page._browser.current.url.endswith("/whoami") and not page._browser.current.loading, what="弹出来")
    web.engine.new_tab()
    until(lambda: len(page._browser.tabs) == 3, what="加号")
    time.sleep(0.3)
    ids, urls = web.run("const all = [...browser.tabs.values()]; return [all.map(t => t.web.id), all.map(t => t.url())]")
    assert len(set(ids)) == 3 and urls[1].endswith("/whoami") and urls[2] == "about:blank", (ids, urls)
    web.engine.call("close", timeout=10)
    go(web, base + "/whoami")


@real
def test_a_new_page_cannot_ride_on_the_last_click(web, base):
    """灵犀（或者用户）刚点过一下，马上打开了别的网页：那一页一上来就弹的窗口不算是点出来的。"""
    write(web, base, "<h1>x</h1>")
    show(web)
    web.engine.call("mouse", x=300, y=300)
    by_user(web, 300, 300)
    go(web, base + "/newtab.html?popup")         # 0.3 秒后自己弹
    until(lambda: any("已拦截页面自己弹出的新窗口" in e["text"] for e in web.engine.call("console")["entries"]), what="拦下")
    assert len(page._browser.tabs) == 1


# ── 停下、迟到的、没人答的 ──

@real
def test_stopping_lets_go_of_what_was_held(web, base):
    """按住键、拖到一半叫停：马上回来，键和鼠标都松开；下一个动作不受影响。"""
    write(web, base, "<input id=i autofocus><script>window.L=[];for(const k of ['keydown','keyup','mousedown','mouseup'])addEventListener(k,e=>L.push(k),true)</script>")
    show(web)
    for op, args, down, up in (("key", {"key": "ArrowDown", "hold_ms": 8000}, "keydown", "keyup"),
                               ("drag", {"x1": 300, "y1": 300, "x2": 600, "y2": 600, "steps": 60}, "mousedown", "mouseup")):
        web.page_js("L.length = 0; 1")
        got = {}
        t = threading.Thread(target=lambda op=op, args=args: got.update(web.engine.call(op, **args)))
        t.start()
        until(lambda down=down: down in events(web), what=op)
        t0 = time.monotonic()
        state.stop_flag = True
        t.join(3)
        state.stop_flag = False
        assert time.monotonic() - t0 < 1 and "已停止" in got["error"], (op, got)
        r = web.engine.call("mouse", x=400, y=400, move_only=True)
        assert r["ok"] and events(web)[-1] == up, (op, events(web))


@real
def test_a_late_answer_is_not_the_next_ones(web, base):
    """开慢页面时叫停，马上开别的：拿到的是后一个的结果，迟到的那句没人认。"""
    got = {}
    t = threading.Thread(target=lambda: got.update(web.engine.call("open", url=base + "/slow3", timeout=20)))
    t.start()
    until(lambda: page._browser and page._browser.current.loading, what="开始加载")
    state.stop_flag = True
    t.join(3)
    state.stop_flag = False
    assert "已停止" in got["error"]
    r = go(web, base + FORM)
    assert r["url"].endswith(FORM) and r["title"] == "表单页"
    time.sleep(3)                                # 慢页面那边这时才回
    assert web.engine.call("qturl")["url"].endswith(FORM) and web.engine._waiting == {}


@real
def test_nobody_answering_means_no(web, base, monkeypatch):
    """用户自己点出来的弹框：没有界面可答就是取消；等着回答的时候浏览器关了，也是取消，不会一直卡着。"""
    monkeypatch.setattr(page, "_ui_hooks", {})
    write(web, base, "<h1>x</h1>")
    got = []                                     # 界面线程要空着才答得了，所以在旁边的线程里问
    threading.Thread(target=lambda: got.append(web.page_js("JSON.stringify([confirm('删除吗'), prompt('名字', '默认'), alert('看') ?? '看过'])"))).start()
    until(lambda: got, what="答了")
    assert got == ['[false,null,"看过"]']
    # 后台一直不答：关浏览器时按取消放开
    web.engine.shutdown()                        # 后台没了
    try:
        assert web.engine.call("qturl")["error"] == "browser closed"
        web.run("browser.tab.web.executeJavaScript(\"location.href = '/attachment.txt'; setTimeout(() => confirm('等着'), 300)\"); for (let n = 0; browser.asking.size < 2 && n < 100; n++) await new Promise(r => setTimeout(r, 50)); return 1")
        half = lambda: web.run("return require('node:fs').readdirSync(app.getPath('temp')).filter(n => /^lingxi-[0-9a-f]{12}[.]part$/.test(n))")       # noqa: E731
        before = half()
        assert web.run("const n = browser.asking.size; await browser.shut(); return [n, browser.asking.size, browser.tabs.size]") == [2, 0, 0]
        until(lambda: len(half()) < max(1, len(before)), what="下了一半的不留在临时目录里")
    finally:
        web.engine._closed = False


@real
def test_a_site_that_keeps_popping_boxes_is_cut_off(web, base, monkeypatch):
    """循环弹框的网站：问几个就够了，后面的直接按取消，不一直拿去烦人、拖住界面。"""
    asked = []
    monkeypatch.setattr(page, "_ui_hooks", {"js_dialog": lambda *a: asked.append(a) or (True, "", False)})
    write(web, base, "<h1>x</h1>")
    got = []
    threading.Thread(target=lambda: got.append(web.page_js("Array.from({ length: 30 }, () => confirm('再来')).filter(Boolean).length"))).start()
    until(lambda: got, what="弹完了")
    assert got == [8] and len(asked) == 8


@real
def test_an_old_failure_is_not_blamed_on_the_next_try(web, base):
    """同一个网址刚失败又马上重开：上一次迟到的「失败」不能算到这一次头上，也不能把没加载完的说成打开了。"""
    url = base + FORM
    go(web, url)
    got = web.run(f"""
        const t = browser.tab, real = t.cdp.bind(t);
        t.cdp = (method, ...rest) => {{              // 导航一发出去，上一次的两个事件才到
            const going = real(method, ...rest);
            if (method === 'Page.navigate') setImmediate(() => {{ for (const n of ['did-fail-provisional-load', 'did-fail-load']) t.web.emit(n, {{}}, -202, 'ERR_CERT_AUTHORITY_INVALID', {json.dumps(url)}, true); t.web.emit('did-stop-loading'); }});
            return going;
        }};
        const job = {{ over: false, secs: 10, onStop() {{}}, end() {{}} }};
        try {{ return await t.open({json.dumps(url)}, job); }} finally {{ t.cdp = real; }}
    """)
    assert got["ok"] and got["title"] == "表单页" and web.engine.call("qturl")["loading"] is False, got
    assert page._browser.current.failed == ""


class Outside:
    """假外壳：只记下说了什么。"""

    def __init__(self):
        self.said = []
        self.engine = shell_engine.install(self.said.append)

    def report(self, *tabs, current=None, seen=True, n=0):
        rows = [{"id": t, "url": f"http://127.0.0.1/{t}", "title": str(t), "loading": False, "opener": None, "nav": 1, "failed": ""} for t in tabs]
        self.engine.hear({"now": {"tabs": rows, "current": current, "seen": seen}, "n": n})


@pytest.fixture
def outside():
    o = Outside()
    yield o
    shell_engine.uninstall()


def test_an_answer_to_a_question_nobody_waits_for_is_dropped(outside):
    """编号只用一次：超时以后才到的回话，不能成了下一个动作的结果。"""
    e = outside.engine
    assert "等待超时" in e.call("qturl", timeout=0.1)["error"]
    late = outside.said[0]["id"]
    assert outside.said[-1] == {"cancel": late}
    t = threading.Thread(target=lambda: box.update(e.call("qturl")))
    box = {}
    t.start()
    until(lambda: len(outside.said) == 3, what="第二次问")
    e.hear({"id": late, "got": {"ok": True, "url": "迟到的"}})
    time.sleep(0.05)
    assert t.is_alive() and outside.said[-1]["id"] != late
    e.hear({"id": outside.said[-1]["id"], "got": {"ok": True, "url": "这次的"}})
    t.join(2)
    assert box["url"] == "这次的"


def test_no_shell_means_failure_not_success(outside):
    """外壳没了：正等着的马上回来，之后的也不等。"""
    e, box = outside.engine, {}
    t = threading.Thread(target=lambda: box.update(e.call("mouse", x=1, y=1)))
    t.start()
    until(lambda: outside.said, what="发出去")
    e.shutdown()
    t.join(1)
    assert box["ok"] is False and e.call("open", url="http://127.0.0.1/")["ok"] is False


def test_what_the_user_did_wins_over_an_older_report(outside):
    """用户在面板上换了标签、关了标签，外壳那边之前发的状态还在路上：不能把它改回去。"""
    outside.report(1, 2, 3, current=3)
    b = page._browser
    page.set_current_tab(1)
    assert b.current_id == 1 and outside.said[-1] == {"select": 1, "n": 1}
    outside.report(1, 2, 3, current=3, n=0)
    assert b.current_id == 1, "这是换之前的"
    outside.report(1, 2, 3, current=1, n=1)
    page.close_tab(1)
    assert list(b.tabs) == [2, 3] and b.current_id == 3
    outside.report(1, 2, 3, current=1, n=1)
    assert list(b.tabs) == [2, 3]
    page.close_browser()
    assert page._browser is None and outside.said[-1] == {"shut": True, "n": 3}
    outside.report(2, 3, current=3, n=2)
    assert page._browser is None, "关掉的不能又活过来"
    outside.report(n=3)
    outside.report(4, current=4, n=3)
    assert page._browser.current_id == 4


def test_a_background_conversation_does_not_turn_the_panel(outside, monkeypatch):
    """后台对话开的标签、换的标签：面板不跟过去。"""
    turned, added = [], []
    page._notifier.current_changed.connect(turned.append)
    page._notifier.tab_added.connect(added.append)
    outside.report(1, current=1)
    monkeypatch.setattr(page, "_follow_display", False)
    outside.report(1, 2, current=2)
    assert added == [1, 2] and turned == [] and page.opened_quietly(2) and not page.opened_quietly(1)
    monkeypatch.setattr(page, "_follow_display", True)
    outside.report(1, 2, current=1)
    assert turned == [1]
    page._notifier.current_changed.disconnect(turned.append)
    page._notifier.tab_added.disconnect(added.append)


@pytest.mark.parametrize("kind", ["alert", "confirm", "prompt", "files", "download"])
def test_what_the_model_brought_up_is_never_answered_yes(outside, monkeypatch, kind):
    """灵犀正动手时网页弹的框、要的文件、要下载的：不问用户、不答应，记给它。"""
    asked = []
    hooks = {"js_dialog": lambda *a: asked.append(a) or (True, "字", False), "download": lambda *a: asked.append(a) or ("C:/", "x"),
             "files": lambda many: asked.append(many) or ["C:/x"]}
    monkeypatch.setattr(page, "_ui_hooks", hooks)
    monkeypatch.setattr(page, "model_acting", lambda: True)
    page.drain_model_events()
    outside.engine.hear({"ask": 7, "kind": kind, "url": "http://127.0.0.1/", "text": "网页写的"})
    thread.spin_once()
    assert outside.said == [{"answer": 7, "value": None}] and asked == []
    assert [e[0] for e in page.drain_model_events()] == ["file_chooser" if kind == "files" else kind]


def test_a_broken_dialog_still_answers(outside, monkeypatch):
    """问用户的那一步出了错：也要回一声不行，不然网页一直卡着。"""
    def boom(*_a):
        raise RuntimeError("坏了")
    monkeypatch.setattr(page, "_ui_hooks", {"js_dialog": boom})
    outside.engine.hear({"ask": 1, "kind": "confirm", "url": "http://127.0.0.1/", "text": "x"})
    until(lambda: outside.said, what="回话")
    assert outside.said == [{"answer": 1, "value": None}]


def test_the_shell_never_decides_whether_to_ask():
    """问不问用户只在 Python 的 security.decide_action：主进程里没有一处判断动作要不要紧，也没有「放行」这回事。"""
    source = "".join(open(os.path.join(ROOT, "electron", f), encoding="utf-8").read() for f in os.listdir(os.path.join(ROOT, "electron")) if f.startswith("browser") and f.endswith(".ts"))
    assert not re.search(r"consequential|decide|allowlist|删除|提交|支付", re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.S))


# ── 动作一个不缺 ──

def test_every_action_is_there():
    """工具会叫的动作外壳都有；标签上限两边写的是同一个数。"""
    ours = set()
    for name in ("tools_browser.py", os.path.join("browser", "shell_engine.py")):
        with open(os.path.join(ROOT, "src", name), encoding="utf-8") as f:
            source = f.read()
        ours |= set(re.findall(r'(?:_bridge_call|\.call)\(\s*"(\w+)"', source)) | set(re.findall(r'"op": "(\w+)"', source))
    with open(os.path.join(ROOT, "electron", "browser.ts"), encoding="utf-8") as f:
        source = f.read()
    theirs = set(re.findall(r"^  (?:async )?(\w+)\([^)]*\) \{", source.split("const OPS = {", 1)[1], re.M))
    assert ours <= theirs and len(ours) == 25, (ours - theirs, len(ours))
    assert f"const MAX_TABS = {page.MAX_TABS};" in source


# 写法 → 网页看到的 (key, 修饰键, 打出来的字)；None 是认不出
KEYS = {
    "Escape": ("Escape", "", ""), "esc": ("Escape", "", ""), "Enter": ("Enter", "", "\r"), "return": ("Enter", "", "\r"), "Tab": ("Tab", "", ""),
    "Space": (" ", "", " "), "spacebar": (" ", "", " "), "Backspace": ("Backspace", "", ""), "Delete": ("Delete", "", ""), "del": ("Delete", "", ""),
    "Insert": ("Insert", "", ""), "Home": ("Home", "", ""), "End": ("End", "", ""), "PageUp": ("PageUp", "", ""), "PageDown": ("PageDown", "", ""),
    "ArrowUp": ("ArrowUp", "", ""), "up": ("ArrowUp", "", ""), "down": ("ArrowDown", "", ""), "left": ("ArrowLeft", "", ""), "right": ("ArrowRight", "", ""),
    "F1": ("F1", "", ""), "F12": ("F12", "", ""), "F13": None, "F0": None,
    "a": ("a", "", "a"), "A": ("A", "", "A"), "5": ("5", "", "5"), "é": ("é", "", "é"), "中": ("中", "", "中"), "+": ("+", "", "+"), "-": ("-", "", "-"),
    "Control+a": ("a", "Control", ""), "Control + a": ("a", "Control", ""), "ctrl+Shift+T": ("T", "Control Shift", ""), "Shift+a": ("A", "Shift", "A"),
    "Alt+F4": ("F4", "Alt", ""), "Meta+x": ("x", "Meta", ""), "cmd+c": ("c", "Meta", ""), "Control+Enter": ("Enter", "Control", ""),
    "Control++": None, "Shift++": None, "Control+": None, "hello": None, "x+y": None, "空+a": None, "": None, " ": None,
}


@pytest.mark.parametrize("name", KEYS)
def test_key_names(name):
    got = shell_keys.parse(name)
    assert (got and (got["key"], " ".join(got["mods"]), got["text"])) == KEYS[name]


@real
def test_keys_look_like_a_real_keyboard(web, base):
    write(web, base, "<textarea id=i autofocus></textarea><script>window.L=[];addEventListener('keydown',e=>L.push([e.key,e.code,e.keyCode,e.ctrlKey,e.isTrusted,e.repeat]),true)</script>")
    show(web)
    web.page_js("i.focus(); 1")
    for key in ("a", "Shift+b", "Enter", "ArrowLeft", "Escape", "Control+a", ";", "Backspace"):
        assert web.engine.call("key", key=key)["ok"], key
    assert events(web) == [["a", "KeyA", 65, False, True, False], ["B", "KeyB", 66, False, True, False], ["Enter", "Enter", 13, False, True, False],
                           ["ArrowLeft", "ArrowLeft", 37, False, True, False], ["Escape", "Escape", 27, False, True, False],
                           ["a", "KeyA", 65, True, True, False], [";", "Semicolon", 186, False, True, False]
                           ] + [["Backspace", "Backspace", 8, False, True, False]]
    assert web.page_js("i.value") == "", "Ctrl+A 全选了，分号换掉它们，再退格"


@real
def test_dragging_things_the_browser_itself_drags(web, base):
    """网页自己的拖放（draggable）：发过去的鼠标事件它不理。替它走完，而且不交给系统去拖（那是跟着用户真鼠标走的）。"""
    write(web, base, """<div id=a draggable=true style='position:absolute;left:10px;top:10px;width:80px;height:40px;background:#acf'>拖我</div>
        <div id=b style='position:absolute;left:300px;top:200px;width:200px;height:150px;background:#eee'>放这</div>
        <script>a.ondragstart = e => e.dataTransfer.setData('text', '货'); b.ondragover = e => e.preventDefault(); b.ondrop = e => { e.preventDefault(); b.textContent = '收到 ' + e.dataTransfer.getData('text') }</script>""")
    show(web)
    assert web.engine.call("drag", x1=30, y1=30, x2=400, y2=280)["ok"]
    assert web.page_js("b.textContent") == "收到 货"
    assert web.engine.call("mouse", x=30, y=30)["ok"], "拖完还能照常点"


@real
def test_cross_site_frames(web, base):
    """子框架是另一个网站（另一个进程）：结构、真点击、打字、大小、上传都到得了。test_browser_bridge.py 的「跨源」只差端口，其实在同一个进程里。"""
    write(web, base, f"<iframe src='{Handler.cross_base}/page?{'%3Cbutton id=b onclick=%22document.title=%27%E7%82%B9%E4%BA%86%27+event.isTrusted%22%3E%E7%82%B9%3C/button%3E%3Cinput id=f type=file%3E'}'"
                     " style='position:absolute;left:50px;top:60px;width:420px;height:200px;border:0'></iframe>")
    show(web)
    f = until(lambda: next((x for x in web.engine.call("frames")["frames"] if x["w"] == 420), None), what="框架大小")
    assert f["path"] == "f.0" and f["h"] == 200 and f["url"].startswith("http://localhost:")
    snap = web.engine.call("lx", method="snapshot", args={"mode": "interactive"}, frame="f.0")
    assert '"点"' in snap["tree"] and snap["qtUrl"].startswith("http://localhost:")
    at = web.engine.call("lx", method="rectOf", args={"ref": re.search(r"\[ref=(e\d+)\]", snap["tree"])[1]}, frame="f.0")
    web.engine.call("mouse", x=50 + at["x"] + 5, y=60 + at["y"] + 5)
    assert web.engine.call("lx", method="state", frame="f.0")["title"] == "点了true"
    path = os.path.join(web.data, "传的.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("x")
    web.engine.call("upload_prepare", files=[path])
    web.engine.call("mouse", x=50 + at["x"] + at["w"] + 40, y=60 + at["y"] + 8)
    until(lambda: web.engine.call("upload_done", peek=True)["taken"], what="网页来要文件")
    until(lambda: web.run("return browser.tab.web.mainFrame.frames[0].executeJavaScript('f.files[0]?.name')") == "传的.txt", what="文件到了")


@real
def test_many_empty_frames_do_not_slow_things_down(web, base):
    """广告位那种空框架里没有我们那一层：列框架时一起问，马上说没有，不一个个干等。"""
    write(web, base, "".join("<iframe></iframe>" for _ in range(30)) + f"<iframe src='{base}{FORM}' width=333 height=222></iframe>")
    r = web.engine.call("frames")
    assert len(r["frames"]) == 31 and r["wallMs"] < 1500, r["wallMs"]
    assert (r["frames"][30]["w"], r["frames"][30]["h"]) == (333, 222) and r["frames"][30]["url"].endswith(FORM)
    ms = web.run("const t = performance.now(); return [await browser.tab.forget(), performance.now() - t]")
    assert ms[0] is True and ms[1] < 280, f"离开这一页时也不等它们：{ms}"


@real
def test_zoom_is_only_this_tab(web, base):
    """截图临时缩小时，同一个网站的别的标签不能跟着变。"""
    go(web, base + FORM)
    web.engine.call("tab_new")
    go(web, base + FORM)
    assert web.engine.call("zoom", factor=0.5) ["zoom"] == 1
    assert web.run("return [...browser.tabs.values()].map(t => t.web.getZoomFactor())") == [1, 0.5]


# ── 不报假的变化 ──

@pytest.fixture
def trusted(base, monkeypatch):
    """真的工具函数，本机来源信任过、确认一律答应。"""
    from src import permission_modes as pm
    from src import tools_browser as tb
    sess = session.current_session()
    mode, allowed = pm.current(sess), set(sess.browser_origin_allowlist)
    pm.apply(sess, "manual")
    sess.browser_origin_allowlist |= {security.parse_origin(base), security.parse_origin(Handler.cross_base)}
    monkeypatch.setattr(state, "ui_ref", type("UI", (), {"confirm_command": lambda *a, **k: (True, "")})())
    yield tb
    pm.apply(sess, mode)
    sess.browser_origin_allowlist.clear()
    sess.browser_origin_allowlist.update(allowed)


@pytest.fixture
def tools(web, trusted):
    return trusted


@real
@pytest.mark.parametrize("name", ["底部按钮", "埋点按钮", "焦点按钮", "过渡焦点按钮"])
def test_what_we_did_ourselves_is_not_reported_as_a_change(web, base, tools, name):
    """按钮点了什么都不变：滚到它、聚焦它带出来的动画和焦点框不能算成点击的效果。test_browser_bridge.py 先等过、网页先有了焦点，碰不到这两样：
    这里打开以后马上点，键盘在别处（真用的时候就是这样）。"""
    for n in range(3):
        tools.browser_open.func(f"{base}/visual.html?{n}")
        show(web, 800, 600)
        ref = re.search(rf'"{name}"[^\n]*?\[ref=(e\d+)\]', tools.browser_snapshot.func(mode="all"))[1]
        out = tools.browser_click.func(ref)
        assert "实际样式变了" not in out and "样式都没有变化" in out, out


@real
def test_the_same_inside_a_cross_site_frame(web, base, tools):
    write(web, base, f"<iframe src='{Handler.cross_base}/page?%3Cbutton%3Eq%3C/button%3E' width=400 height=200></iframe>")
    show(web, 800, 600)
    until(lambda: web.engine.call("frames")["frames"][0]["w"] == 400, what="框架排好")
    ref = re.search(r"\[ref=(e\d+)\]", tools.browser_snapshot.func(frame="f.0"))[1]
    out = tools.browser_click.func(ref, frame="f.0")
    assert "样式都没有变化" in out, out


# ── 藏着时照样干活、键盘归谁 ──

@real
def test_hidden_pages_wake_up_only_while_working(web, base):
    """面板收着：平时让页面睡（不白费电），干活那会儿醒着，照样量得出大小、收得到点击、截得到图；屏幕上什么都不出现。"""
    write(web, base, "<button id=b style='width:200px;height:80px' onclick='this.textContent=innerWidth'>点</button>")
    size = web.page_js("[innerWidth, innerHeight]")
    assert size[0] > 300 and size[1] > 300, "从没露出来过的也排好了版"
    until(lambda: web.page_js("document.visibilityState") == "hidden", what="睡着")
    assert web.engine.call("mouse", x=30, y=30)["ok"] is False, "睡着的时候收不到，如实说"
    assert web.engine.call("grab")["ok"] is False
    assert web.engine.call("show")["borrowed"] and page._browser.view.isVisible()
    assert web.page_js("document.visibilityState") == "visible"
    assert web.engine.call("mouse", x=30, y=30)["ok"] and web.page_js("b.textContent") == str(size[0])
    shot = web.engine.call("grab")
    assert shot["ok"] and shot["width"] == size[0]
    where = web.run("const { x, y, width, height } = browser.tab.in.getBounds(); return [browser.tab.in !== win, browser.tab.in.isFocusable(), y + height < Math.min(...require('electron').screen.getAllDisplays().map(d => d.bounds.y))]")
    assert where == [True, False, True], "在屏幕外面的小窗口里，不要焦点"
    # 做到一半网页跳走了：新页面接着醒着，后面几步照样点得到，不白等
    write(web, base, "<a href='/form.html' style='position:absolute;left:0;top:0'>走</a>")
    assert web.engine.call("mouse", x=8, y=8)["ok"]
    until(lambda: web.engine.call("qturl")["url"].endswith(FORM) and not web.engine.call("qturl")["loading"], what="跳过去")
    web.page_js("window.n = 0; onclick = () => n++; 1")
    r = web.engine.call("mouse", x=30, y=30)
    assert r["ok"] and r["wallMs"] < 1500 and web.page_js("[n, document.visibilityState]") == [1, "visible"], r
    web.engine.call("unshow")
    until(lambda: web.page_js("document.visibilityState") == "hidden", what="又睡了")
    assert web.run("return [browser.tab.in === win, browser.tab.box.getVisible(), browser.spare.isVisible()]") == [True, False, False], "挪回来了，小窗口收了"
    web.run("win.hide()")                        # 窗口收进托盘：一样
    try:
        assert web.engine.call("show")["ok"] and web.engine.call("mouse", x=30, y=30)["ok"] and web.engine.call("grab")["ok"]
    finally:
        web.engine.call("unshow")
        web.run("win.showInactive()")


@real
@pytest.mark.parametrize("tucked", ["", "win.hide()", "win.minimize()"])
def test_pages_that_draw_every_frame_keep_going_while_hidden(web, base, tucked):
    """动画、画布小游戏靠一帧一帧画：面板收着、窗口在托盘里、最小化了，灵犀去操作它，它不能卡在第一帧。"""
    write(web, base, "<h1 id=t>0</h1><script>window.R=0;(function f(){R++;t.textContent=R;requestAnimationFrame(f)})()</script>")
    web.run(tucked)
    try:
        web.engine.call("show")
        web.page_js("R = 0; 1")
        until(lambda: web.page_js("R") > 30, 2, "接着画")
        for _ in range(3):                       # 每动一下都要等得到帧
            r = web.engine.call("lx", method="watchPrepare", args={"ref": "没有"})
            assert r["wallMs"] < 400, r
        web.engine.call("unshow")
        until(lambda: web.page_js("document.visibilityState") == "hidden", what="睡了")
    finally:
        web.run("win.restore(); win.showInactive()")


@real
def test_the_panel_opens_while_the_page_is_awake(web, base):
    """干活干到一半用户把面板打开了：网页马上露出来，动作做完也不收走。"""
    go(web, base + FORM)
    web.engine.call("show")
    show(web, 640, 500)
    assert web.engine.call("unshow")["ok"]
    time.sleep(0.4)
    assert web.page_js("[document.visibilityState, innerWidth].join()") == "visible,640"
    assert web.run("return [browser.tab.in === win, browser.tab.box.getVisible()]") == [True, True]
    assert web.engine.call("show")["borrowed"] is False


@real
def test_the_window_comes_back_while_the_page_is_at_work(web, base):
    """窗口在托盘里、灵犀正操作着面板里那一页，用户把窗口叫出来了：网页马上回到面板里原来的地方，不留个空洞。"""
    go(web, base + FORM)
    web.engine.place({"tab": page.current_tab_id(), "box": [30, 40, 500, 400], "page": [0, 0, 500, 400]})
    web.run("win.hide()")
    try:
        assert web.engine.call("show")["borrowed"] and web.run("return browser.tab.in === win") is False
    finally:
        web.run("win.showInactive()")
    until(lambda: web.run("return [browser.tab.in === win, browser.tab.box.getVisible(), browser.tab.box.getBounds().x]") == [True, True, 30], what="挪回面板里")
    web.engine.call("unshow")
    time.sleep(0.3)
    assert web.page_js("[document.visibilityState, innerWidth].join()") == "visible,500"


@real
def test_the_users_keyboard_stays_where_it_is(web, base):
    """灵犀点网页、往网页里按键，键盘一直没进过网页；网页自己照样以为有焦点。打开网页也不拿。"""
    web.run("focus.length = 0")
    write(web, base, "<input id=i>")
    show(web)
    web.engine.call("mouse", x=20, y=20)
    web.engine.call("key", key="a")
    assert web.page_js("[i.value, document.hasFocus()]") == ["a", True]
    assert web.run("return [browser.hasFocus(), browser.prefs.focusOnNavigation]") == [False, False]


@real
def test_a_page_cut_off_by_the_task_panel_is_not_laid_out_again(web, base):
    go(web, base + FORM)
    show(web, 800, 600)
    web.engine.place({"tab": page.current_tab_id(), "box": [100, 50, 300, 600], "page": [0, 0, 800, 600]})
    time.sleep(0.15)
    assert web.page_js("[innerWidth, innerHeight]") == [800, 600]
    assert web.run("return [browser.tab.box.getBounds(), browser.tab.view.getBounds()]") == [
        {"x": 100, "y": 50, "width": 300, "height": 600}, {"x": 0, "y": 0, "width": 800, "height": 600}]


@real
def test_h264_plays(web, base):
    """网页小游戏实测：mp4 广告一直「暂时没接通」，模型对着它反复点播放。内核自己就能放，不转码。"""
    go(web, base + "/video.html")
    show(web)                                    # 藏着的网页，内核不自动开始放
    got = until(lambda: (lambda v: v if v and v["t"] > 0.3 else None)(web.page_js(
        "(v => v && { t: v.currentTime, w: v.videoWidth, src: v.currentSrc, h264: v.canPlayType('video/mp4; codecs=\"avc1.42E01E, mp4a.40.2\"') })(document.querySelector('video'))")), 10, "放起来")
    assert got["w"] > 0 and got["src"].startswith(base) and got["src"].endswith(".mp4") and got["h264"] == "probably", got


@real
def test_the_panel_opens_local_pages_with_new_code(web, base, tmp_path):
    """用户从面板打开（后台面板的「打开」、回复里的本机链接）：改过的脚本跑新的。"""
    made = tmp_path / "site"
    made.mkdir()

    class Site(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a):
            super().__init__(*a, directory=str(made))

        def log_message(self, *a):
            pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    (made / "index.html").write_text("<script src=app.js></script>", encoding="utf-8")
    (made / "app.js").write_text("document.title = 'old'", encoding="utf-8")
    os.utime(made / "app.js", (1, 1))            # 很久没改过：浏览器会以为它还新鲜
    url = f"http://127.0.0.1:{s.server_port}/index.html"
    web.engine.visit(url)
    until(lambda: page._browser and page._browser.current.title == "old", what="打开")
    (made / "app.js").write_text("document.title = 'new'", encoding="utf-8")
    web.engine.visit(url)
    until(lambda: page._browser.current.title == "new", what="重开跑新的")
    s.shutdown()


@real
def test_the_bar_works_the_page(web, base):
    """面板上的后退、前进、刷新、停止、地址栏：不等结果、不算灵犀动的手；能不能退能不能进一直报着。"""
    now = lambda: page._browser.current       # noqa: E731
    go(web, base + FORM)
    assert (now().back, now().forward, now().crashed, now().cert) == (False, False, False, None)
    web.engine.drive("go", now().id, url=base + "/whoami")
    until(lambda: now().url.endswith("/whoami") and not now().loading and now().back, what="地址栏")
    web.engine.drive("back", now().id)
    until(lambda: now().url.endswith(FORM) and now().forward and not now().back, what="后退")
    web.engine.drive("forward", now().id)
    until(lambda: now().url.endswith("/whoami"), what="前进")
    nav = now().nav
    web.engine.drive("reload", now().id)
    until(lambda: now().nav > nav and not now().loading, what="刷新")
    web.engine.drive("go", now().id, url=base + "/slow3")
    until(lambda: now().loading, what="开始加载")
    web.engine.drive("stop", now().id)
    until(lambda: not now().loading, what="停下")
    assert now().failed == "" and web.run("return browser.modelAt") == 0
    was = web.run("return [browser.tab.url(), browser.tab.nav]")
    web.run("browser.sent_ = []; const t = browser.tab, real = t.cdp.bind(t); t.cdp = (m, p, s) => { browser.sent_.push(m); return real(m, p, s); }")
    for bad in ("file:///C:/Windows/win.ini", "javascript:1"):
        web.engine.drive("go", now().id, url=bad)
    time.sleep(0.3)
    assert web.run("return [browser.tab.url(), browser.tab.nav]") == was and web.run("return browser.sent_") == [], "外壳自己也不放，根本没去"
    web.run("delete browser.tab.cdp")
    # 没打开的那一页点「重新加载」：再去一次
    web.engine.drive("go", now().id, url="http://127.0.0.1:1/")
    until(lambda: now().failed and not now().loading, what="连不上")
    nav, failed = now().nav, now().going
    web.engine.drive("reload", now().id)
    until(lambda: now().nav > nav and now().failed and not now().loading, what="再试一次")
    assert now().going == failed == "http://127.0.0.1:1/"
    web.engine.new_tab()
    until(lambda: len(page._browser.tabs) == 2 and page._browser.current.url in ("", "about:blank"), what="空白标签")


@real
def test_leaving_a_page_that_is_waiting_for_an_answer(web, base):
    """网页弹着框、用户没答，就在地址栏打开了别的（或者灵犀来打开）：按没答应收掉，正常离开，不用结束它。"""
    asked, gone = [], []
    web.engine.asker = lambda words, answer: asked.append(words)
    web.engine.unasked.connect(gone.append)
    try:
        write(web, base, "<h1>x</h1>")
        reload = lambda: web.engine.drive("reload", page.current_tab_id())       # noqa: E731
        for leave in (lambda: web.engine.visit(base + FORM), reload, lambda: go(web, base + "/whoami")):
            crashed = web.run("return browser.tab.failed?.crashed ?? null")
            web.run("browser.tab.web.executeJavaScript(\"confirm('等着')\").catch(() => {}); return 1")
            until(lambda: len(asked) > len(gone), what="弹框")
            t0 = time.monotonic()
            leave()
            until(lambda: len(gone) == len(asked) and not page._browser.current.loading, what="离开了，框也收了")
            assert time.monotonic() - t0 < 2.5 and crashed is None, "没有等到「转死了」再结束它"
        assert web.engine._open_asks == {} and web.run("return browser.asking.size") == 0
        assert page._browser.current.url.endswith("/whoami")
    finally:
        web.engine.asker = None
        web.engine.unasked.disconnect(gone.append)


@real
def test_the_sites_icon(web, base, tmp_path):
    """拿来的原样交给后台解开；太大的、SVG 不要；不带登录去拿；换了页面就不是它的了。"""
    import http.server

    class Icons(http.server.BaseHTTPRequestHandler):
        got = []

        def do_GET(self):
            self.got.append((self.path, self.headers.get("Cookie")))
            body = {"/ok.ico": b"icon!", "/big.png": b"x" * 400_000}.get(self.path, b"<!doctype html><h1>x")
            self.send_response(404 if self.path == "/favicon.ico" else 200)
            self.send_header("Set-Cookie", "who=me")
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Icons)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{srv.server_port}"
    icon = lambda: page._browser.current.icon       # noqa: E731
    link = lambda href: web.page_js(f"(l => {{ l.rel = 'icon'; l.href = {json.dumps(href)}; document.head.append(l); return 1; }})(document.createElement('link'))")       # noqa: E731
    try:
        go(web, at + "/")
        link("/ok.ico")
        until(lambda: icon() == b"icon!", what="拿到图标")
        assert [c for p, c in Icons.got if p == "/ok.ico"] == [None], "不带 cookie"
        go(web, at + "/other")
        until(lambda: icon() == b"", what="换了页面")
        link("/big.png")
        link("/a.svg")
        link("data:image/svg+xml,<svg/>")
        time.sleep(0.5)
        assert icon() == b"" and not [p for p, _c in Icons.got if "svg" in p]
        link("data:image/png;base64,aWNvbg==")
        until(lambda: icon() == b"icon", what="写在网址里的")
    finally:
        web.run(f"await browser.session.cookies.remove({json.dumps(at)}, 'who')")       # cookie 不分端口，别留给别的用例
        srv.shutdown()


@real
def test_right_clicks(web, base):
    """用户点的右键报给面板；灵犀点的不报，网页自己照样收得到。"""
    got = []
    web.engine.menu_wanted.connect(got.append)
    try:
        write(web, base, "<body style='margin:0'><a href='/whoami' style='position:absolute;left:0;top:0;width:200px;height:40px'>链接</a>"
                         "<input style='position:absolute;left:0;top:100px' value=字><script>window.L=[];addEventListener('contextmenu',e=>L.push(e.isTrusted))</script>")
        show(web)
        assert web.engine.call("mouse", x=50, y=20, button="right")["ok"]
        until(lambda: events(web) == [True], what="网页收到了")
        time.sleep(0.2)
        assert got == [], "灵犀的右键不弹我们的菜单"
        press = lambda x, y: web.run(f"for (const type of ['mouseDown', 'mouseUp']) browser.tab.web.sendInputEvent({{ type, x: {x}, y: {y}, button: 'right', clickCount: 1 }})")       # noqa: E731
        press(50, 20)
        until(lambda: got, what="用户紧接着自己点")
        assert got[0]["link"] == base + "/whoami" and got[0]["edit"] is False and (got[0]["x"], got[0]["y"]) == (50, 20)
        press(20, 110)
        until(lambda: len(got) == 2, what="输入框")
        assert got[1]["edit"] is True and "canPaste" in got[1]["can"]
    finally:
        web.engine.menu_wanted.disconnect(got.append)


@real
def test_covered_pages_leave_a_picture_behind(web, base):
    """弹窗盖着：先把网页收起来，再补一张它刚才的样子；网页弹着框、自己停着的时候也截得到；回来就撤。"""
    write(web, base, "<body style='margin:0;background:#1ea87c'><h1>x</h1>")
    show(web, 600, 400)
    spot = {"tab": page.current_tab_id(), "box": [0, 0, 600, 400], "page": [0, 0, 600, 400]}
    web.run("browser.seen_ = []; browser.still = (...a) => browser.seen_.push([a[0].slice(0, 23), a[0].length, a[1], a[2], browser.tab.box.getVisible()])")
    stills = lambda: web.run("return browser.seen_")       # noqa: E731
    web.engine.asker = lambda words, answer: None
    web.run("browser.tab.web.executeJavaScript(\"confirm('等着')\").catch(() => {}); return 1")
    try:
        web.engine.place({**spot, "under": True})
        assert web.run("return browser.tab.box.getVisible()") is False, "说完马上就收，不等截图"
        until(stills, what="补一张")
        kind, size, tools, wide, visible = stills()[0]
        assert kind == "data:image/jpeg;base64," and size > 1000 and tools == "" and wide == 600 and visible is False
        web.engine.place(spot)
        until(lambda: len(stills()) == 2, what="撤掉")
        assert stills()[1][:2] == ["", 0] and stills()[1][4] is True
        web.engine.place({**spot, "under": True})
        web.engine.place(None)
        time.sleep(0.4)
        assert stills()[-1][1] == 0, "已经走了的不再补上来"
    finally:
        web.engine.asker = None
        web.run("browser.still = () => {}")


HALO = "const own = browser.halo.own; "


@real
def test_the_halo_never_gets_in_the_way(web, base):
    """柔光和「灵犀的鼠标」：鼠标穿过去、不要焦点、不进任务栏；只跟着正操作的那个网页；被盖着、收起来就没有；截图里没有它。"""
    import ctypes
    write(web, base, "<body style='margin:0;background:#fff'><h1>x</h1>")
    show(web, 600, 400)
    tab = page.current_tab_id()
    spot = {"tab": tab, "box": [10, 20, 600, 300], "page": [0, 0, 600, 400], "glow": [10, 20, 600, 400]}
    web.engine.place(spot)
    shown = lambda: web.run(HALO + "browser.push(); return !!own && own.isVisible()")       # noqa: E731
    assert not shown()
    hues = {"accent": "#ff0000", "bad": "#00ff00", "bg": "#ffffff"}
    web.engine.halo(True, hues, tab_id=tab, cursor={"x": 100, "y": 50, "kind": "click", "label": "</script><b>灵犀"})
    until(shown, what="露出来")
    x, y, w, h, wx, wy, handle = web.run(HALO + "await browser.halo.drawn; const a = own.getBounds(), b = win.getContentBounds(); return [a.x, a.y, a.width, a.height, b.x, b.y, own.getNativeWindowHandle().readUInt32LE()]")
    assert [x - wx, y - wy, w, h] == spot["glow"]
    style = ctypes.windll.user32.GetWindowLongW(handle, -20)
    assert style & 0x20 and style & 0x8000000, "鼠标穿过去（WS_EX_TRANSPARENT）、点了也不拿焦点（WS_EX_NOACTIVATE）"
    assert web.run(HALO + "return [own.isFocusable(), own.webContents.getLastWebPreferences().preload ?? null]") == [False, None]
    look = lambda code: web.run(HALO + f"return own.webContents.executeJavaScript({json.dumps(code)})")       # noqa: E731
    until(lambda: look("document.getElementById('at').className") == "on", what="鼠标画出来")
    assert look("[document.querySelector('#at span').textContent, document.querySelectorAll('b').length]") == ["</script><b>灵犀", 0], "字只是字"
    until(lambda: "translate(100px, 50px)" in look("document.getElementById('at').style.transform"), what="滑到了")
    png = web.engine.call("grab")
    from PIL import Image
    import base64
    import io
    corner = Image.open(io.BytesIO(base64.b64decode(png["png"]))).convert("RGB").getpixel((3, 3))
    assert corner == (255, 255, 255), "给模型的截图里没有"
    assert web.page_js("document.documentElement.outerHTML").count("灵犀") == 0, "网站看不见"
    web.engine.place({**spot, "under": True})
    until(lambda: not shown(), what="弹窗盖上来就收")
    web.engine.place(spot)
    until(shown, what="又回来")
    web.run("win.minimize(); browser.push(); return 1")
    until(lambda: not shown(), what="窗口最小化")
    web.run("win.restore(); browser.push(); return 1")
    until(shown, what="窗口回来")
    web.engine.new_tab()
    until(lambda: len(page._browser.tabs) == 2, what="另一个标签")
    web.engine.place({**spot, "tab": page.current_tab_id()})
    until(lambda: not shown(), what="看着别的网页：不画在它上面")
    web.engine.place(spot)
    until(shown, what="换回来")
    web.engine.halo(False)
    until(lambda: not shown(), what="停手一会儿淡出")


@real
def test_the_dev_tools_go_under_the_page(web, base):
    """停靠：单独一层、单独一个会话；跟着网页藏起来；网页关了它也没了。弹出单独窗口在自动检查时只记一笔。"""
    go(web, base + FORM)
    tab = page.current_tab_id()
    spot = {"tab": tab, "box": [0, 0, 600, 300], "page": [0, 0, 600, 300], "tools": [0, 334, 600, 200]}
    web.engine.place(spot)
    views = web.run("return win.contentView.children.length")
    web.engine.drive("tools", tab)
    until(lambda: web.run("return browser.tab.tools?.webContents.getURL().startsWith('devtools://') && browser.tab.tools.getVisible()"), what="开了")
    assert web.run("const t = browser.tab.tools; return [t.getBounds(), t.webContents.session !== browser.session]") == [{"x": 0, "y": 334, "width": 600, "height": 200}, True]
    assert web.run("return browser.tab.tools.webContents.executeJavaScript(\"window.open('about:blank') === null\", true)"), "它自己开不了新窗口"
    assert web.engine.call("lx", method="snapshot", args={})["ok"], "灵犀照样操作得了"
    web.engine.place({**spot, "under": True})
    assert web.run("return browser.tab.tools.getVisible()") is False
    web.engine.place(spot)
    web.engine.drive("inspect", tab, x=20, y=20)
    tools = "require('electron').webContents.getAllWebContents().filter(w => w.getURL().startsWith('devtools://')).length"
    assert web.run(f"return {tools}") == 1
    web.engine.drive("untools", tab)
    until(lambda: web.run(f"return browser.tab.tools === null && {tools} === 0"), what="收了")
    assert web.run("return win.contentView.children.length") == views
    web.engine.drive("tools", tab)
    until(lambda: web.run(f"return !!browser.tab.tools && {tools} === 1"), what="再开")
    web.engine.close_tab(tab)
    until(lambda: web.run("return win.contentView.children.length") == views - 1, what="跟着网页一起没了")


@real
def test_downloads_wait_for_the_answer(web, base, tmp_path):
    """等用户答的时候小文件早就下完了：照样存得好。写上「网上下来的」，Windows 打开可执行文件时会提醒。没答应的什么也不留。"""
    parts = lambda: web.run("return require('node:fs').readdirSync(app.getPath('temp')).filter(n => /^lingxi-[0-9a-f]{12}[.]part$/.test(n))")       # noqa: E731
    had = set(parts())                           # 整台机器共用的临时文件夹：别的外壳被强行关掉留下的不算
    half = lambda: [n for n in parts() if n not in had]       # noqa: E731
    asked = []
    web.engine.asker = lambda words, answer: asked.append((words, answer))
    done = []
    page._notifier.download_done.connect(lambda *a: done.append(a))
    try:
        go(web, base + FORM)
        start = lambda: web.run("browser.tab.web.executeJavaScript(\"location.href = '/attachment.txt'\").catch(() => {}); return 1")       # noqa: E731
        start()
        until(lambda: asked, what="问存哪")
        words, answer = asked[0]
        assert words["kind"] == "download" and words["tab"] == page.current_tab_id() and os.path.isdir(words["folder"])
        time.sleep(1)                            # 用户想了一会儿
        answer((str(tmp_path), "存好.txt"))
        until(lambda: done, what="存好了")
        to = tmp_path / "存好.txt"
        assert done == [(str(to), True)] and to.stat().st_size > 0
        with open(f"{to}:Zone.Identifier", encoding="utf-8") as f:
            assert "ZoneId=3" in f.read()
        start()
        until(lambda: len(asked) == 2, what="又问")
        time.sleep(1)                            # 这时已经整个下完了，取消它内核不会替我们删
        asked[1][1](None)
        time.sleep(2.2)
        assert half() == [], "取消以后内核可能又写出来一份，也删掉"
        assert len(done) == 1 and len(list(tmp_path.iterdir())) == 1
        # 还没答，网页自己把标签关了：没处答了，算没答应
        web.engine.new_tab()
        until(lambda: len(page._browser.tabs) == 2 and page._browser.current.url in ("", "about:blank"), what="另一个标签")
        web.engine.drive("go", None, url=base + "/attachment.txt")
        until(lambda: len(asked) == 3, what="再问")
        web.run("browser.tab.web.close()")
        until(lambda: web.engine._open_asks == {}, what="不等了")
        time.sleep(2.2)
        assert half() == [], "不留半截的"
    finally:
        web.engine.asker = None
        page._notifier.download_done.disconnect()


@real
def test_automatic_checks_leave_the_users_clipboard_alone(web, base):
    go(web, base + FORM)
    web.run("browser.quiet = true; browser.did.length = 0")
    try:
        for what in ("copy", "cut", "paste", "poptools"):
            web.engine.drive(what, page.current_tab_id())
        until(lambda: len(web.run("return browser.did")) == 4, what="只记一笔")
        assert web.run("return require('electron').BrowserWindow.getAllWindows().length") <= 1, "没有弹出单独的窗口"
    finally:
        web.run("browser.quiet = false")


@real
def test_certificates(web, tmp_path):
    """自己签的证书：灵犀打不开、如实说；用户放行过这个本机地址才开得了，关掉浏览器就忘。公网的不给放行。"""
    cert, key = _self_signed(tmp_path)
    s = serve()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    s.socket = ctx.wrap_socket(s.socket, server_side=True)
    url = f"https://127.0.0.1:{s.server_port}{FORM}"
    said = []
    web.engine.stopped.connect(lambda *a: said.append(a))
    r = web.engine.call("open", url=url, timeout=10)
    assert not r["ok"] and "CERT" in r["error"], r
    until(lambda: said, what="说一声")
    assert said[0][0] == "cert" and said[0][1] == url
    before = list(web.said)
    page.allow_certificate("https://bank.example.com/")
    assert web.said == before, "公网网站不给这个口子"
    page.allow_certificate(url)
    assert go(web, url)["title"] == "表单页"
    page.close_browser()
    assert not web.engine.call("open", url=url, timeout=10)["ok"], "关掉就忘"
    s.shutdown()

    class V6(http.server.ThreadingHTTPServer):
        address_family = socket.AF_INET6
    six = V6(("::1", 0), Handler)
    six.socket = ctx.wrap_socket(six.socket, server_side=True)
    threading.Thread(target=six.serve_forever, daemon=True).start()
    url = f"https://[::1]:{six.server_port}{FORM}"
    assert not web.engine.call("open", url=url, timeout=10)["ok"]
    page.allow_certificate(url)
    assert go(web, url)["title"] == "表单页", "两边一个带方括号、一个不带，也对得上"
    six.shutdown()


def _self_signed(folder):
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
    (folder / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    return str(folder / "c.pem"), str(folder / "k.pem")


@real
def test_a_page_that_crashed_or_hangs_can_be_left(web, base):
    write(web, base, "<h1>x</h1>")
    web.run("browser.tab.web.forcefullyCrashRenderer()")
    until(lambda: page._browser.current.failed, what="说崩溃了")
    assert "崩溃" in page._browser.current.failed and page._browser.current.crashed
    assert go(web, base + FORM)["title"] == "表单页"
    write(web, base, "<h1>转不停</h1>")
    web.run("browser.tab.web.executeJavaScript('for (;;);').catch(() => {}); return 1")
    assert "等待超时" in web.engine.call("lx", method="snapshot", args={}, timeout=1)["error"]
    assert web.engine.call("qturl")["wallMs"] < 1000, "没回话的那句不拖着后面的"
    assert go(web, base + FORM, timeout=20)["title"] == "表单页"


@real
def test_high_dpi_shots_are_in_page_pixels(base, tmp_path):
    """屏幕缩放 150%：坐标换得回来，整页截图按页面像素交出去、每段不超过说好的大小。"""
    host = shell_browser_host.Host(tmp_path, scale=1.5)
    try:
        go(host, base + FORM)
        host.page_js("document.body.innerHTML = '<div id=d style=\"position:absolute;left:100px;top:200px;width:60px;height:40px;background:#c22\"></div><div style=\"height:3100px\"></div>'; 1")
        host.engine.place({"tab": page.current_tab_id(), "box": [0, 0, 800, 600], "page": [0, 0, 800, 600]})
        assert host.page_js("[devicePixelRatio, innerWidth]") == [1.5, 800]
        shot = host.engine.call("grab")
        assert shot["width"] == 1200 and abs(shot["cssPerPx"] - 800 / 1200) < 1e-6
        part = host.engine.call("grab", crop={"x": 90, "y": 190, "w": 80, "h": 60})
        assert (part["cssX"], part["cssY"]) == (90, 190) and part["width"] == 360 and abs(part["cssPerPx"] - 80 / 360) < 1e-6
        full = host.engine.call("grab_full")
        assert full["ok"] and full["width"] <= 800 and full["fullHeight"] >= 3100 and [s["height"] for s in full["segments"]][:2] == [1500, 1500], full.get("error")
        assert host.page_js("[innerWidth, innerHeight, scrollY]") == [800, 600, 0], "截完原样"
    finally:
        host.end()


@real
def test_clicks_inside_a_frame_land_on_a_scaled_display(base, tmp_path, trusted):
    """屏幕缩放 150%（用户实测过全部失效）：子框架的位置算得出，里面的真实点击点得中，不退回脚本点击。"""
    host = shell_browser_host.Host(tmp_path, scale=1.5)
    try:
        trusted.browser_open.func(base + "/game.html")
        host.show(800, 600)
        assert host.page_js("devicePixelRatio") == 1.5 and trusted._frame_offset("f.0") is not None
        snap = trusted.browser_snapshot.func(frame="f.0", mode="all")
        out = trusted.browser_click.func(re.search(r'"关闭广告"[^\n]*\[ref=(e\d+)\]', snap)[1], frame="f.0")
        assert "脚本点击" not in out and "没确认" not in out, out
        assert "pointer" in trusted.browser_read_text.func(frame="f.0")
    finally:
        host.end()


# ── 登录数据 ──

@real
def test_logins_survive_closing_and_restarting(base, tmp_path):
    """登录过：刷新、关掉浏览器再开、整个退出再起都还在；界面页那边看不见；清掉以后才没有。"""
    host = shell_browser_host.Host(tmp_path)
    who = lambda h: (go(h, base + "/whoami"), h.page_js("document.body.innerText"))[1]       # noqa: E731
    try:
        go(host, base + "/setcookie")
        host.page_js("localStorage.setItem('token', '本机存的'); 1")
        go(host, base + "/setcookie")            # 刷新
        assert who(host) == "lx_probe=1"
        host.engine.call("close")
        assert who(host) == "lx_probe=1" and host.page_js("localStorage.token") == "本机存的"
        assert host.run("return (await session.defaultSession.cookies.get({})).length + (await session.fromPartition('lx-ui').cookies.get({})).length") == 0
    finally:
        host.end()
    assert host.p.returncode == 0
    again = shell_browser_host.Host(tmp_path)
    try:
        assert who(again) == "lx_probe=1" and again.page_js("localStorage.token") == "本机存的"
        done = []
        again.engine.cleared.connect(done.append)
        again.engine.clear_data()
        until(lambda: done, what="清完")
        assert done == [True] and who(again) == "没有登录" and again.page_js("localStorage.token ?? null") is None
    finally:
        again.end()


@real
def test_closing_does_not_claim_the_login_is_gone(web, base):
    """关浏览器时跟模型说的要是真的：登录留着，不能还说清掉了。"""
    from src import tools_browser as tb
    for shut in (tb.browser_close.func, lambda: tb.browser_tabs.func("close", page.current_tab_id())):
        go(web, base + "/setcookie")
        out = shut()
        assert "登录状态还留着" in out and "清理" not in out, out
    go(web, base + "/whoami")
    assert web.page_js("document.body.innerText") == "lx_probe=1"
    web.engine.clear_data()


@real
def test_it_goes_away_with_the_backend(base, tmp_path):
    """后台没了：网页收掉、登录数据写完、进程退干净。刚登录就退也不丢。"""
    host = shell_browser_host.Host(tmp_path)
    go(host, base + "/setcookie")
    t0 = time.monotonic()
    host.end()
    assert host.p.returncode == 0 and time.monotonic() - t0 < 5
    again = shell_browser_host.Host(tmp_path)
    try:
        go(again, base + "/whoami")
        assert again.page_js("document.body.innerText") == "lx_probe=1"
    finally:
        again.end()


# ── 手机版 ──

AS_PHONE = "[innerWidth, screen.width, 'ontouchstart' in window, matchMedia('(pointer: coarse)').matches, !!navigator.userAgentData?.mobile, /Android.*Mobile/.test(navigator.userAgent)]"
TOUCHY = ("<meta name=viewport content='width=device-width,initial-scale=1'><body style='margin:0;height:3000px'><script>window.L = []; for (const t of ['touchstart', 'touchmove', 'touchend', 'pointerdown', 'click', 'contextmenu'])"
          " document.addEventListener(t, e => L.push(t + (e.pointerType ? ':' + e.pointerType : '')), true)</script>"
          "<button style='position:absolute;left:100px;top:200px;width:120px;height:60px' onclick=\"this.textContent = '点到了'\">点我</button>")
TAP = ["pointerdown:touch", "touchstart", "touchend", "click:touch"]


def phone(web, on=True):
    """当作用户点了「手机版」：外壳换好了报来，面板跟着摆成那么大。"""
    nav = page._browser.current.nav
    web.engine.drive("phone", page.current_tab_id(), size={"width": 390, "height": 844} if on else None)
    until(lambda: page._browser.current.phone is on and page._browser.current.nav > nav and not page._browser.current.loading, what="换好、重新加载完")
    show(web, 390 if on else 900, 700)


def finger(web, *path):
    """用户的真鼠标：给窗口发鼠标消息，不动系统的鼠标。"""
    import ctypes
    user = ctypes.windll.user32
    user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    was = user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))         # 不说的话系统替我们把坐标放大
    hwnd = ctypes.c_void_p(web.run("return win.getNativeWindowHandle().readInt32LE(0)"))
    say = lambda msg, held, x, y: (user.PostMessageW(hwnd, msg, held, (int(y) << 16) | int(x)), time.sleep(0.03))       # noqa: E731
    say(0x200, 0, *path[0])
    say(0x201, 1, *path[0])
    for x, y in path[1:]:
        say(0x200, 1, x, y)
    say(0x202, 0, *path[-1])
    user.SetThreadDpiAwarenessContext(ctypes.c_void_p(was))


@real
def test_the_phone_version(web, base):
    """标识、屏幕、触摸都按手机报，网站的服务器也这么看；去别的网站还是；换回来干干净净。"""
    write(web, base, TOUCHY)
    show(web)
    before = web.page_js(AS_PHONE)
    assert before[2:] == [False] * 4
    phone(web)
    assert web.page_js(AS_PHONE) == [390, 390, True, True, True, True]
    asked = Handler.agent
    assert "Android" in asked and "Mobile" in asked and "Electron" not in asked
    from urllib.parse import quote
    go(web, f"{Handler.cross_base}/page?{quote(TOUCHY)}")
    assert web.page_js(AS_PHONE) == [390, 390, True, True, True, True], "换了网站（另一个进程）还是手机"
    for wide in (330, 390):                      # 面板拖窄、拖宽
        show(web, wide, 600)
        until(lambda: web.page_js("[innerWidth, innerHeight, screen.width]") == [wide, 600, 390], what="网页跟着面板变")
    phone(web, on=False)
    assert web.page_js(AS_PHONE)[1:] == before[1:] and "Android" not in Handler.agent


@real
def test_lingxi_uses_a_finger_there(web, base):
    """灵犀的点、拖在手机版里是触摸；之后用户的鼠标照样当手指用。"""
    write(web, base, TOUCHY)
    show(web)
    phone(web)
    for _ in range(2):
        assert web.engine.call("mouse", x=160, y=230)["ok"]
        until(lambda: events(web) == TAP, what="点到了")
        web.page_js("(L.length = 0, 1)")
    assert web.engine.call("drag", x1=50, y1=400, x2=250, y2=400, steps=5)["ok"]
    got = until(lambda: "touchend" in events(web) and events(web), what="拖完")
    assert got[:2] == ["pointerdown:touch", "touchstart"] and "touchmove" in got and "click:touch" not in got
    web.page_js("(L.length = 0, 1)")
    assert web.engine.call("mouse", x=160, y=230, button="right")["ok"]
    until(lambda: "contextmenu:mouse" in events(web), what="右键没有卡住")
    web.page_js("(L.length = 0, 1)")
    finger(web, (160, 230))
    until(lambda: events(web) == TAP, what="用户点的也是手指")
    finger(web, *[(350, 600 - 40 * i) for i in range(10)])
    until(lambda: web.page_js("scrollY") > 150, what="按住往上拖就是往下翻")


@real
def test_a_page_not_made_for_phones_shrinks(web, base):
    """没写 viewport 的网页和手机上一样整页缩小：点得准，截图上的位置换得回来，滚多少还是多少，整页截完还是手机。"""
    write(web, base, TOUCHY.replace("<meta name=viewport content='width=device-width,initial-scale=1'>", ""))
    show(web)
    phone(web)
    assert web.page_js("[innerWidth, screen.width, visualViewport.scale < .5]") == [980, 390, True]
    assert web.engine.call("mouse", x=160, y=230)["ok"]
    assert web.page_js("[document.querySelector('button').textContent, L.at(-1)]") == ["点到了", "click:touch"], "回话的时候已经点完了"
    got = web.engine.call("grab")
    assert got["ok"] and abs(got["cssPerPx"] * got["width"] - 980) < 2
    assert web.engine.call("wheel", x=900, y=600, dy=300)["ok"], "右边那半也算看得见"
    until(lambda: abs(web.page_js("scrollY") - 300) < 5, what="滚 300")
    full = web.engine.call("grab_full", timeout=30)
    assert full["ok"] and full["fullHeight"] >= 3000, {k: v for k, v in full.items() if k != "segments"}
    assert web.page_js("[innerWidth, screen.width, visualViewport.scale < .5]") == [980, 390, True] and abs(web.page_js("scrollY") - 300) < 5


@real
def test_switching_does_not_throw_away_what_was_typed(web, base):
    """网页拦着不让走（有没保存的）：不重新加载，说一声；用户自己点刷新才走。"""
    go(web, base + "/leave.html")
    show(web)
    web.run("browser.tab.web.executeJavaScript('1', true)")              # 当作用户在这页动过
    said = []
    web.engine.stopped.connect(lambda *a: said.append(a))
    by_user(web, 30, 30)
    web.engine.drive("phone", page.current_tab_id(), size={"width": 390, "height": 844})
    until(lambda: said and page._browser.current.phone, what="拦下、说一声")
    time.sleep(0.3)
    assert said[0][0] == "confirm" and page._browser.current.url.endswith("/leave.html")
    assert "Android" in web.page_js("navigator.userAgent"), "标识已经换了，刷新就是手机版"
    nav = page._browser.current.nav
    web.engine.drive("reload", page.current_tab_id())
    until(lambda: page._browser.current.nav > nav and not page._browser.current.loading, what="刷新")


@real
def test_windows_the_phone_page_opens_are_phones_too(web, base):
    write(web, base, "<meta name=viewport content='width=device-width'><a id=a href='/whoami' target=_blank style='position:absolute;left:50px;top:50px'>新窗口的链接</a>")
    show(web)
    phone(web)
    finger(web, (70, 60))
    until(lambda: len(page._browser.tabs) == 2 and page._browser.current.url.endswith("/whoami") and not page._browser.current.loading, what="用户点开的新标签")
    assert page._browser.current.phone and web.page_js("/Android/.test(navigator.userAgent)") and "Android" in Handler.agent
    web.engine.new_tab()
    until(lambda: len(page._browser.tabs) == 3, what="自己开的空白标签")
    assert page._browser.current.phone is False, "加号开的还是电脑版"


PICKY = ("<meta name=viewport content='width=device-width,initial-scale=1'><h1 id=h></h1><script>const m = /Android/.test(navigator.userAgent);"
         "h.textContent = m ? '前往测试 ' + [innerWidth, 'ontouchstart' in window] : '请在手机端访问该链接 ' + innerWidth</script>")


@real
@pytest.mark.parametrize("open_", [True, False], ids=["面板开着", "面板没开"])
def test_the_model_opens_it_as_a_phone(web, base, monkeypatch, open_):
    """网站只给手机看：灵犀带上 device 重开。网页一加载就是手机那么宽，不等面板重新摆；不填就照标签现在的样子，用户点成手机版的不会换回去。"""
    from urllib.parse import quote
    from src import tools_browser as tb
    monkeypatch.setattr(state, "headless_auto_approve", True)
    monkeypatch.setattr(tb, "_gate", lambda *_a, **_k: "")
    url = f"{base}/page?{quote(PICKY)}"
    said = tb.browser_open.invoke({"url": url})
    assert "请在手机端访问该链接" in said and "手机版" not in said.splitlines()[0]
    if open_:
        show(web, 700, 700)
    wide = web.page_js("innerWidth")
    said = tb.browser_open.invoke({"url": url, "device": "phone"})
    assert "（手机版，" in said.splitlines()[0] and "前往测试 390,true" in said, said
    assert "（手机版，" in tb.browser_open.invoke({"url": url}) and "（手机版，" in tb.browser_navigate.invoke({"action": "reload"})
    said = tb.browser_open.invoke({"url": url, "device": "desktop"})
    assert f"请在手机端访问该链接 {wide}" in said and "手机版" not in said.splitlines()[0], (wide, said)
    assert "device 只能是" in tb.browser_open.invoke({"url": url, "device": "ipad"}) and page._browser.current.phone is False
    tb.browser_open.invoke({"url": url, "new_tab": True, "device": "phone"})
    assert [t.phone for t in page._browser.tabs.values()] == [False, True], "只有新开的那个是"
