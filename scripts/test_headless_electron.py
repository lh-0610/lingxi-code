"""命令行 -p 用 Electron 干活（src/electron_app.py、electron/headless.ts）：真的起 main.py -p 那条路，模型是假的，网页是本机的。

每条自己的临时目录、自己的数据；窗口在屏幕外、不出声、不碰剪贴板。收尾看的是三样：退出码、没有剩下的 Electron 进程、
没有剩下的临时文件夹。没有 Electron 时怎样在 test_cli_headless.py。
"""
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import types
from urllib.parse import quote, unquote

import pytest

import shell_fake_model
from shell_fake_model import _call
from src import electron_app

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEEDS = pytest.mark.skipif(not electron_app.usable(), reason="没有核对过的 Electron")

# 和 main.py 一样直接进 cli.main；多做的：跑完记下导入过哪些、起没起过 Electron
DRIVER = r"""
import atexit, ctypes, json, os, sys
sys.path.insert(0, os.environ["LX_ROOT"])
ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
from src import cli
def note():
    app = sys.modules.get("src.electron_app")
    with open(os.environ["LX_NOTE"], "w") as f:
        json.dump({"qt": sorted(m for m in sys.modules if m.split(".")[0] in ("PySide6", "shiboken6")), "windows": sorted(m for m in sys.modules if m.startswith("src.ui.")),
                   "started": bool(app and app.started)}, f)
atexit.register(note)
sys.exit(cli.main(sys.argv[1:]))
"""
CTRL_C = "import ctypes, sys; k = ctypes.windll.kernel32; k.FreeConsole(); assert k.AttachConsole(int(sys.argv[1])); k.SetConsoleCtrlHandler(None, True); assert k.GenerateConsoleCtrlEvent(0, 0)"
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Site(http.server.BaseHTTPRequestHandler):
    hits = []

    def log_message(self, *_a):
        pass

    def do_GET(self):
        path, _, query = self.path.partition("?")
        self.hits.append(path)
        if path == "/slow":
            time.sleep(60)
        kind, extra = "text/html; charset=utf-8", {}
        if path == "/file.bin":
            kind, extra = "application/octet-stream", {"Content-Disposition": "attachment; filename=file.bin"}
        if path == "/login" and not self.headers.get("Authorization"):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.end_headers()
            return
        body = unquote(query).encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def base():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}"
    s.shutdown()


class Run:
    """一次 -p。rounds：假模型一轮一轮做什么，最后总是说「做完了。」"""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.patch = tmp_path, monkeypatch
        self.temp, self.project, self.note = tmp_path / "t", tmp_path / "proj", tmp_path / "note.json"
        for d in (self.temp, self.project):
            d.mkdir()
        self.results = []

    def start(self, rounds, *extra, output="json", electron=None):
        rounds = list(rounds)

        def answer(messages):
            done = [m for m in messages if m["role"] == "tool"]
            self.results = [shell_fake_model._plain(m.get("content")) for m in done]
            return [rounds[len(done)]] if len(done) < len(rounds) else ["做完了。"]
        self.patch.setattr(shell_fake_model, "answer", answer)
        config = self.tmp / "config.json"
        config.write_text(json.dumps(shell_fake_model.config(shell_fake_model.serve())), encoding="utf-8")
        env = {**os.environ, "LX_ROOT": ROOT, "LX_NOTE": str(self.note), "TEMP": str(self.temp), "TMP": str(self.temp), "LINGXI_DATA_DIR": str(self.tmp / "data"),
               "LINGXI_LOG_DIR": str(self.tmp / "logs"), "LINGXI_CONFIG_PATH": str(config), "PYTHONIOENCODING": "utf-8"}
        if electron is not None:
            env["LINGXI_ELECTRON"] = electron
        self.out, self.err = open(self.tmp / "out", "wb"), open(self.tmp / "err", "wb")
        self.p = subprocess.Popen([sys.executable, "-c", DRIVER, "-p", "干活", "--project", str(self.project), "--output", output, *extra], env=env, cwd=self.project,
                                  stdin=subprocess.DEVNULL, stdout=self.out, stderr=self.err, creationflags=QUIET)
        return self

    def end(self, secs=150):
        """等它自己退；到点没退就结束它（Electron 自己会跟着走）。"""
        try:
            self.code = self.p.wait(secs)
        except subprocess.TimeoutExpired:
            self.p.kill()
            pytest.fail("没有退出：" + self.said("err")[-1500:])
        return self

    def said(self, which):
        return (self.tmp / which).read_text(encoding="utf-8", errors="replace")

    def go(self, rounds, *extra, **more):
        self.start(rounds, *extra, **more).end()
        self.noted = json.loads(self.note.read_text())
        self.clean()
        return self

    def electrons(self):
        """这次起的 Electron，连它的子进程和帮手：命令行里都带着自己那个临时目录或者 headless.js 的路径。"""
        said = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"name='electron.exe'\" | % { \"$($_.ProcessId) $($_.ParentProcessId) $($_.CommandLine)\" }"],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, creationflags=QUIET, check=True).stdout
        rows = [line.split(" ", 2) for line in said.splitlines() if line.strip()]
        mine = {r[0] for r in rows if str(self.temp).lower() in r[2].lower() or int(r[1]) == self.p.pid}
        while more := {r[0] for r in rows if r[1] in mine} - mine:
            mine |= more
        return mine

    def on_screen(self):
        """这些进程有没有哪个窗口落在屏幕上；顺带看有没有把焦点抢走。"""
        import ctypes
        from ctypes import wintypes
        u, mine, seen = ctypes.windll.user32, self.electrons(), []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def look(h, _):
            pid, r = wintypes.DWORD(), wintypes.RECT()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if str(pid.value) in mine and u.IsWindowVisible(h):
                u.GetWindowRect(h, ctypes.byref(r))
                if h == u.GetForegroundWindow() or (r.right > r.left and r.bottom > r.top and u.MonitorFromRect(ctypes.byref(r), 0)):
                    seen.append((pid.value, r.left, r.top, r.right, r.bottom))
            return True
        assert mine, "没找到这次起的 Electron"
        u.EnumWindows(look, 0)
        return seen

    def folders(self):
        return [n for n in os.listdir(self.temp) if n.startswith("lingxi")]

    def clean(self, secs=0):
        """什么都没剩：没有进程、没有临时文件夹。secs：父进程被杀的给它一点时间。"""
        end = time.monotonic() + secs
        while (left := (self.electrons(), self.folders())) != (set(), []) and time.monotonic() < end:
            time.sleep(0.3)
        assert left == (set(), [])

    def until(self, what, secs=90):
        end = time.monotonic() + secs
        while not what():
            assert self.p.poll() is None, "提前退了：" + self.said("err")[-1500:]
            assert time.monotonic() < end, "没等到：" + self.said("err")[-1500:]
            time.sleep(0.1)

    def ctrl_c(self):
        subprocess.run([sys.executable, "-c", CTRL_C, str(self.p.pid)], check=True, stdin=subprocess.DEVNULL, creationflags=QUIET)


@pytest.fixture
def run(tmp_path, monkeypatch):
    r = Run(tmp_path, monkeypatch)
    yield r
    if getattr(r, "p", None) and r.p.poll() is None:
        r.p.kill()
        r.p.wait(10)
    for f in (getattr(r, "out", None), getattr(r, "err", None)):
        if f:
            f.close()


FORM = "<title>表</title><input id=n aria-label=名字><button onclick=\"document.title=document.getElementById('n').value;out.textContent='点了'+event.isTrusted\">提交</button><p id=out></p>"


@NEEDS
def test_a_page_is_opened_filled_and_read(run, base):
    """打开、填、点、截图、读，都是真按键真点击；这个进程里没有 Qt，也没有界面代码；标准输出只有那一份结果。"""
    run.go([_call("browser_open", url=f"{base}/page?{quote(FORM)}"),
            _call("browser_steps", steps=[{"action": "type", "name": "名字", "text": "灵犀"}, {"action": "click", "name": "提交"}]),
            _call("browser_screenshot", question="有什么"), _call("browser_read_text")], "--mode", "bypass")
    got = json.loads(run.said("out"))
    assert (run.code, got["status"], got["denied"]) == (0, "completed", []), run.results
    assert "附 1 张图" in run.results[2] and "点了true" in run.results[-1], run.results
    assert run.noted["started"] and run.noted["qt"] == [] and run.noted["windows"] == []


@NEEDS
def test_a_page_only_for_phones(run, base):
    """没有面板的地方也能按手机打开：网页一加载就是手机那么宽。"""
    html = ("<meta name=viewport content='width=device-width,initial-scale=1'><h1 id=h></h1><script>h.textContent = /Android/.test(navigator.userAgent)"
            " ? '前往测试 ' + innerWidth : '请在手机端访问该链接 ' + innerWidth</script>")
    url = f"{base}/page?{quote(html)}"
    run.go([_call("browser_open", url=url), _call("browser_open", url=url, device="phone"), _call("browser_open", url=url, device="desktop")], "--mode", "bypass")
    assert run.code == 0, run.results
    assert "请在手机端访问该链接 1280" in run.results[0] and "前往测试 390" in run.results[1] and "请在手机端访问该链接 1280" in run.results[2], run.results


@NEEDS
def test_nothing_starts_when_no_page_is_needed(run):
    run.go([_call("list_directory", path=".")])
    assert run.code == 0 and not run.noted["started"] and run.noted["qt"] == []


@NEEDS
def test_a_pdf_goes_through_the_same_one(run):
    # 退出码 3：改了文件没看过 git_diff
    run.go([_call("write_document", path="out.pdf", content="# 报告\n\n中文正文\n\n---\n\n第二页")], "--mode", "bypass", output="stream-json")
    import pypdf
    pages = pypdf.PdfReader(run.project / "out.pdf").pages
    assert run.code == 3 and len(pages) == 2 and "中文正文" in pages[0].extract_text()
    assert run.noted["started"] and run.noted["qt"] == []
    assert all(isinstance(json.loads(line), dict) for line in run.said("out").splitlines())


@NEEDS
def test_nobody_answers_means_no(run, base):
    """要问人的操作拒绝；网页弹框、登录、下载、选文件都算没答应，也不卡着等。"""
    page = ("<button onclick=\"out.textContent='答'+confirm('删吗')+prompt('名字')\">弹框</button><a href=/file.bin?hello>下载</a><input type=file aria-label=选文件 onchange=\"out.textContent='选了'\">"
            "<p id=out></p>")
    run.go([_call("browser_open", url=f"{base}/page?{quote(page)}"), _call("browser_steps", steps=[{"action": "click", "name": "弹框"}]), _call("browser_read_text"),
            _call("browser_steps", steps=[{"action": "click", "name": "下载"}]), _call("browser_steps", steps=[{"action": "click", "name": "选文件"}]), _call("browser_read_text"),
            _call("browser_open", url=f"{base}/login?secret")], "--mode", "bypass")
    assert run.code == 0
    assert "答falsenull" in run.results[2] and "选了" not in run.results[5], run.results
    assert "HTTP 401" in run.results[6] and "用户取消了" in run.results[6], run.results[6]
    assert not [n for n in os.listdir(os.path.join(os.path.expanduser("~"), "Downloads")) if n.startswith("file") and n.endswith(".bin")
                and time.time() - os.path.getmtime(os.path.join(os.path.expanduser("~"), "Downloads", n)) < 300]


@NEEDS
def test_copy_and_paste_stay_inside(run, base):
    """网页里复制、剪切、粘贴照常，用的是自己的一份：用户剪贴板里的东西一次都没被换过、也没被贴进来。"""
    import ctypes
    page = ("<input id=a aria-label=甲 value=原来的><input id=b aria-label=乙><p id=out></p><script>addEventListener('input', () => { out.textContent = `甲[${a.value}]乙[${b.value}]`; });"
            "function go() { navigator.clipboard.writeText('网站写的').catch(() => {}); a.select(); document.execCommand('copy'); }</script><button onclick=go()>复制</button>")
    press = [{"action": "click", "name": "复制"}, {"action": "click", "name": "甲"}, {"action": "press_key", "key": "Control+a"}, {"action": "press_key", "key": "Control+x"},
             {"action": "click", "name": "乙"}, {"action": "press_key", "key": "Control+v"}, {"action": "press_key", "key": "Control+v"}]
    for _ in range(3):                           # 剪贴板是整台机器共用的，用户自己可能正好在复制：真是我们动的，每遍都会动
        before = ctypes.windll.user32.GetClipboardSequenceNumber()
        run.go([_call("browser_open", url=f"{base}/page?{quote(page)}"), _call("browser_steps", steps=press), _call("browser_read_text")], "--mode", "bypass")
        assert run.code == 0 and "甲[]乙[原来的原来的]" in run.results[-1], run.results
        if ctypes.windll.user32.GetClipboardSequenceNumber() == before:
            return
    pytest.fail("用户的剪贴板每次都被动了")


@NEEDS
def test_manual_mode_still_says_no_to_a_click(run, base):
    run.go([_call("browser_open", url=f"{base}/page?{quote(FORM)}"), _call("browser_steps", steps=[{"action": "click", "name": "提交"}]), _call("browser_read_text")], "--mode", "manual")
    got = json.loads(run.said("out"))
    assert run.code == 0 and got["denied"] and "点了" not in run.results[-1]


@NEEDS
def test_nothing_is_kept_between_runs(run, base):
    """网站存的东西下一次就没了，窗口版的数据目录碰都没碰。"""
    page = quote("<p id=o></p><script>o.textContent='上回'+localStorage.x+document.cookie;localStorage.x='留下';document.cookie='c=留下;max-age=9999'</script>")
    for _ in range(2):
        run.go([_call("browser_open", url=f"{base}/page?{page}"), _call("browser_read_text")], "--mode", "bypass")
        assert "上回undefined" in run.results[-1] and "留下" not in run.results[-1]
    assert not (run.tmp / "data" / "shell").exists()


@NEEDS
@pytest.mark.parametrize("times", [1, 2])
def test_ctrl_c(run, base, times):
    """真的 Ctrl+C，网页正开到一半：一次等它收尾，两次马上走（或者正好按在收尾里）；都是 130，什么都不剩。"""
    run.start([_call("browser_open", url=f"{base}/slow")], "--mode", "bypass")
    before = len(Site.hits)
    run.until(lambda: "/slow" in Site.hits[before:])
    assert run.on_screen() == [], "窗口露出来了，或者抢了焦点"
    for _ in range(times):
        run.ctrl_c()
        time.sleep(0.05)
    run.end(60)
    run.clean()
    assert run.code == 130 and json.loads(run.said("out"))["status"] == "cancelled"


@NEEDS
@pytest.mark.parametrize("tree", [False, True], ids=["只杀父进程", "连子进程一起杀"])
def test_the_parent_is_killed(run, base, tree):
    run.start([_call("browser_open", url=f"{base}/slow")], "--mode", "bypass")
    before = len(Site.hits)
    run.until(lambda: "/slow" in Site.hits[before:])
    if not tree:
        run.p.kill()
        run.p.wait(10)
        return run.clean(20)
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(run.p.pid)], capture_output=True, stdin=subprocess.DEVNULL, creationflags=QUIET, check=True)
    run.p.wait(10)
    end = time.monotonic() + 20
    while run.electrons() and time.monotonic() < end:
        time.sleep(0.3)
    assert run.electrons() == set()
    run.go([_call("browser_open", url=f"{base}/page?ok")], "--mode", "bypass")          # 来不及删的，下次起的时候扫掉
    assert run.code == 0


@NEEDS
def test_it_dies_halfway_and_the_next_page_gets_a_new_one(run, base):
    """Electron 自己没了：这一步说清楚，下一步再起一个，任务照样做完。"""
    run.start([_call("browser_open", url=f"{base}/slow"), _call("browser_open", url=f"{base}/page?{quote('<p>又好了</p>')}"), _call("browser_read_text")], "--mode", "bypass")
    before = len(Site.hits)
    run.until(lambda: "/slow" in Site.hits[before:])
    main = next(n for n in run.folders() if n.startswith("lingxi_browser_"))
    subprocess.run(["taskkill", "/T", "/F", *sum((["/PID", p] for p in run.electrons()), [])], capture_output=True, stdin=subprocess.DEVNULL, creationflags=QUIET, check=False)
    run.end()
    run.clean()
    assert run.code == 0 and "又好了" in run.results[-1], run.results
    assert not (run.temp / main).exists()


# ── 用不用得上（不起 Electron）──

def pick(tmp_path, code, **env):
    r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {ROOT!r})\n{code}"], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, creationflags=QUIET,
                       env={**os.environ, "LINGXI_DATA_DIR": str(tmp_path), "LINGXI_LOG_DIR": str(tmp_path), "LINGXI_CONFIG_PATH": str(tmp_path / "none.json"), "PYTHONIOENCODING": "utf-8", **env})
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.strip().splitlines()[-1]


CHOOSE = "from src import electron_app\nprint(bool(electron_app.usable()))"


def fake(tmp_path, version):
    folder = tmp_path / version
    folder.mkdir()
    (folder / "electron.exe").write_bytes(b"")
    (folder / "version").write_text(version)
    return str(folder / "electron.exe")


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 用 Electron")
def test_only_the_checked_version_counts(tmp_path):
    assert pick(tmp_path, CHOOSE, LINGXI_ELECTRON=fake(tmp_path, electron_app.VERSION)) == "True"
    assert pick(tmp_path, CHOOSE, LINGXI_ELECTRON=fake(tmp_path, "v" + electron_app.VERSION)) == "True"
    assert pick(tmp_path, CHOOSE, LINGXI_ELECTRON=fake(tmp_path, "44.0.0")) == "False"
    assert pick(tmp_path, CHOOSE, LINGXI_ELECTRON=str(tmp_path / "没有.exe")) == "False"


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 用 Electron")
def test_nothing_new_starts_once_we_are_leaving(tmp_path):
    """要退了，没停下来的工作线程还来要：不再起。"""
    said = pick(tmp_path, "from src import electron_app as e\nclass No:\n    def __init__(self, exe): raise SystemExit('又起了一个')\ne._App = No\ne.stop()\n"
                "try: e._running()\nexcept RuntimeError as x: print(x)", LINGXI_ELECTRON=fake(tmp_path, electron_app.VERSION))
    assert said == "正在退出"


def test_the_package_uses_the_same_version(monkeypatch):
    monkeypatch.syspath_prepend(os.path.join(ROOT, "installer"))
    import build_shell
    assert build_shell.ELECTRON == electron_app.VERSION


def test_leftovers_of_dead_runs_are_swept(tmp_path, monkeypatch):
    monkeypatch.setattr(electron_app.tempfile, "gettempdir", lambda: str(tmp_path))
    gone = subprocess.Popen([sys.executable, "-c", ""], stdin=subprocess.DEVNULL, creationflags=QUIET)
    gone.wait()
    for name in (f"lingxi_browser_{gone.pid}_a", f"lingxi_browser_{os.getpid()}_b", "lingxi_browser_x_c", "别人的"):
        (tmp_path / name).mkdir()
    electron_app._sweep()
    assert sorted(os.listdir(tmp_path)) == sorted([f"lingxi_browser_{os.getpid()}_b", "lingxi_browser_x_c", "别人的"])


def test_closing_sweeps_again_what_could_not_be_removed_at_the_start(tmp_path, monkeypatch):
    """上一个刚连帮手一起被杀，它的临时文件夹里还有文件被占着（句柄晚一点才放、杀毒软件正在扫）：起的时候那一遍删不掉，
    删不掉也不出声。收尾的时候再扫一遍，不留到下下次——全量测试里机器忙的时候就这样剩过一个（2026-12-29）。"""
    import io
    import threading
    monkeypatch.setattr(electron_app.tempfile, "gettempdir", lambda: str(tmp_path))
    gone = subprocess.Popen([sys.executable, "-c", ""], stdin=subprocess.DEVNULL, creationflags=QUIET)
    gone.wait()
    left, mine = tmp_path / f"lingxi_browser_{gone.pid}_a", tmp_path / f"lingxi_browser_{os.getpid()}_b"
    left.mkdir(), mine.mkdir()
    with open(left / "busy", "w"):                       # 占着：这时候删不掉
        electron_app._sweep()
        assert left.exists() == (os.name == "nt")
    app = object.__new__(electron_app._App)
    app.folder, app.engine, app.printer, app._lock, app._leaving, app._gone = str(mine), None, None, threading.Lock(), False, False
    app.p = types.SimpleNamespace(stdin=io.BytesIO(), wait=lambda secs=None: 0)
    app.close()
    assert not mine.exists() and not left.exists()


def test_a_sweep_that_cannot_look_does_not_undo_the_closing(tmp_path, monkeypatch):
    """收尾时再扫一遍是顺手的事：临时目录一时看不了（OSError），关还是关好了的——记下「已经关了」、退出时不再来一遍
    （评审 2027-01-02：扫排在记之前，扫不成 close 就带着错出去，退出时整套再走一遍）。"""
    import atexit
    import io
    import threading
    mine = tmp_path / f"lingxi_browser_{os.getpid()}_b"
    mine.mkdir()

    def cannot_look():
        raise PermissionError(13, "看不了")
    monkeypatch.setattr(electron_app, "_sweep", cannot_look)
    app = object.__new__(electron_app._App)
    app.folder, app.engine, app.printer, app._lock, app._leaving, app._gone = str(mine), None, None, threading.Lock(), False, False
    told = []
    app.p = types.SimpleNamespace(stdin=io.BytesIO(), wait=lambda secs=None: told.append("waited") or 0)
    atexit.register(app.close)
    try:
        app.close()
        assert app._gone and not mine.exists() and told == ["waited"]
        app.close()
        assert told == ["waited"], "已经关了：第二回什么都不做"
    finally:
        atexit.unregister(app.close)


def test_closing_still_works_after_the_registration_was_dropped(monkeypatch):
    """同一个进程里别的用例收尾时把引擎的登记放掉了，Electron 却还开着接着用：关浏览器得真的说给它听，不能悄悄什么也不做。"""
    from src.browser import page, shell_engine
    said = []
    app = types.SimpleNamespace(engine=None, tell=lambda **words: said.append(words))
    monkeypatch.setattr(electron_app, "_running", lambda: app)
    try:
        first = electron_app.engine()
        shell_engine.uninstall()
        assert electron_app.engine() is first
        page.close_browser()
        assert said and said[-1]["site"].get("shut") is True
    finally:
        shell_engine.uninstall()
