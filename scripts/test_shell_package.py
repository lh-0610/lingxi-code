"""打好的外壳（installer/build_shell.py）：拼得对、该关的关了；真的包在没有 Python 的环境里跑得起来。

真的包要先打一份检查用的，再告诉这里在哪（平时跳过）：
    python installer/build_shell.py --check --out %TEMP%\\lingxi-check
    set LINGXI_PACKAGE=%TEMP%\\lingxi-check
"""
import http.server
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time

import pytest

import run_shell
from test_shell_electron import Shell
from test_shell_pipe import gone
from test_shell_run import family

ROOT = run_shell.ROOT
_spec = importlib.util.spec_from_file_location("installer_build_shell", os.path.join(ROOT, "installer", "build_shell.py"))
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)


def blob(flags=b"101100011", version=1, count=None):
    return b"MZ" + b"\0" * 100 + B.SENTINEL + bytes([version, len(flags) if count is None else count]) + flags + b"\0" * 50


# ── 开关 ──

def test_the_doors_are_closed(tmp_path):
    exe = tmp_path / "a.exe"
    exe.write_bytes(blob())
    B.set_fuses(str(exe))
    now = B.fuses(exe.read_bytes())
    assert not any(now[n] for n in ("RunAsNode", "EnableNodeOptionsEnvironmentVariable", "EnableNodeCliInspectArguments")) and now["EnableCookieEncryption"]
    assert now["GrantFileProtocolExtraPrivileges"] and now["WasmTrapHandlers"], "没点名的不动"
    assert len(exe.read_bytes()) == len(blob())


@pytest.mark.parametrize("bad", [b"MZ", blob() + blob(), blob(version=2), blob(b"10"), blob(b"10110001x")])
def test_an_exe_it_does_not_know_stops_the_build(tmp_path, bad):
    exe = tmp_path / "a.exe"
    exe.write_bytes(bad)
    with pytest.raises(SystemExit):
        B.set_fuses(str(exe))
    assert exe.read_bytes() == bad


# ── 拼 ──

@pytest.fixture
def parts(tmp_path, monkeypatch):
    """假的 Electron、假的后台。改 exe 的两步另测。"""
    e, b = tmp_path / "electron", tmp_path / "backend"
    for name in ("electron.exe", "ffmpeg.dll", "LICENSE", "version", "locales/zh-CN.pak", "locales/en-US.pak", "locales/fr.pak", "resources/default_app.asar"):
        (e / name).parent.mkdir(parents=True, exist_ok=True)
        (e / name).write_text(name)
    (b / "_internal").mkdir(parents=True)
    (b / "灵犀Code.exe").write_text("后台", encoding="utf-8")
    (b / "_internal" / "x.dll").write_text("x")
    monkeypatch.setattr(B, "dress", lambda *a: None)
    monkeypatch.setattr(B, "set_fuses", lambda *a: None)
    return lambda out, check=False: B.assemble(str(out), str(e / "electron.exe"), str(b), "1.2.3", check)


def files(out):
    return {os.path.relpath(os.path.join(d, n), out).replace("\\", "/") for d, _dirs, names in os.walk(out) for n in names}


def test_what_is_in_the_package(parts, tmp_path):
    out = tmp_path / "成品 1"
    parts(out)
    have = files(out)
    assert {"灵犀Code.exe", "backend/灵犀后台.exe", "backend/_internal/x.dll", "ffmpeg.dll", "LICENSE", "locales/zh-CN.pak", "resources/app/electron/dist/main.js",
            "resources/app/electron/dist/print.js", "resources/app/electron/dist/preload.js", "resources/app/src/ui/web/page.html", "resources/app/electron/dist/tree.js"} <= have
    assert not have & {"electron.exe", "locales/fr.pak", "resources/default_app.asar", "backend/灵犀Code.exe"}
    assert "resources/app/electron/dist/drive.js" not in have and "resources/app/check.json" not in have, "给人用的包里没有遥控"
    app = json.loads((out / "resources" / "app" / "package.json").read_text(encoding="utf-8"))
    assert app["version"] == "1.2.3" and os.path.isfile(out / "resources" / "app" / app["main"])


def test_everything_the_scripts_load_is_there(parts, tmp_path):
    """主进程按文件名去拿的都在包里：漏一个，打好的包才会发现打不开。"""
    import re
    parts(tmp_path / "out")
    app = tmp_path / "out" / "resources" / "app"
    scripts = list((app / "electron" / "dist").glob("*.js"))
    assert len(scripts) > 15
    for script in scripts:
        text = script.read_text(encoding="utf-8")
        for name in re.findall(r"""require\(['"](\./[^'"]+)['"]\)""", text):
            assert name == "./drive" or (app / "electron" / "dist" / f"{name[2:]}.js").is_file(), (script.name, name)
        for words in re.findall(r"join\)?\((?:root|__dirname), ((?:'[^']+'(?:, )?)+)\)", text):
            path = [w.strip("' ") for w in words.split(",")]
            assert (app / ("electron/dist" if "__dirname, " + words in text else "") / os.path.join(*path)).exists() or path in (["..", ".."], ["check.json"]), (script.name, path)


def test_it_only_clears_what_it_made(parts, tmp_path):
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    parts(mine)
    (mine / "旧的.dll").write_text("x")
    parts(mine)
    assert not (mine / "旧的.dll").exists()
    theirs.mkdir()
    (theirs / "照片.jpg").write_text("x")
    with pytest.raises(SystemExit):
        parts(theirs)
    assert (theirs / "照片.jpg").exists()


def test_the_check_build_is_the_only_one_that_listens(parts, tmp_path):
    parts(tmp_path / "check", check=True)
    app = tmp_path / "check" / "resources" / "app"
    assert (app / "electron" / "dist" / "drive.js").is_file() and json.loads((app / "check.json").read_text())["quiet"] is True


# ── 真的包 ──

HOME = os.environ.get("LINGXI_PACKAGE", "")
real = pytest.mark.skipif(not HOME, reason="没有打好的检查用的包（LINGXI_PACKAGE）")


class Packed(Shell):
    """环境里没有 Python、PATH 里只有系统目录；想用环境变量指挥它也不行。"""

    def __init__(self, data):
        self.work = os.path.join(data, "work")
        self.given = given = run_shell.prepare(data)
        keep = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "COMSPEC",
                                                                      "PROGRAMDATA", "USERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PATHEXT")}
        windows = keep.get("SYSTEMROOT") or keep.get("SystemRoot") or r"C:\Windows"
        env = {**keep, "PATH": rf"{windows}\System32;{windows}", **given, "LX_SHELL": json.dumps({"python": "没有这个", "root": "C:/没有", "quiet": False}), "NODE_OPTIONS": "--inspect"}
        self.p = subprocess.Popen([os.path.join(HOME, "灵犀Code.exe")], cwd=data, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._n, self._got, self._new = 0, {}, threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()


@pytest.fixture
def packed(tmp_path):
    s = Packed(str(tmp_path / "数据 1"))
    yield s
    if s.p.poll() is None:
        s.p.kill()
    s.p.wait(10)


@real
def test_the_package_works_without_python(packed):
    s = packed
    s.ready()
    print("启动（毫秒）", s.ask("state")["marks"])
    assert s.ask("state")["bounds"]["x"] < 0, "检查用的包窗口在屏幕外"
    s.say("写文件")
    time.sleep(0.7)
    s.click("接受并写入")
    s.until("document.querySelector('#col').innerText.includes('做完了')", 20)
    assert os.path.exists(os.path.join(s.work, "hello.txt"))
    s.say("做 PDF")
    time.sleep(0.7)
    s.js("([...document.querySelectorAll('.gate button')].find(b => /接受|允许/.test(b.innerText)).click(), 1)")
    end = time.monotonic() + 40
    while not os.path.exists(os.path.join(s.work, "out.pdf")):
        assert time.monotonic() < end, "PDF 没做出来"
        time.sleep(0.1)
    s.until("!document.querySelector('#send').classList.contains('stop')", 20)
    import pypdf
    assert "中文正文" in pypdf.PdfReader(os.path.join(s.work, "out.pdf")).pages[0].extract_text()
    # 命令不带管理员权限（测试自己带着时才看得出来）
    s.say("跑命令 whoami /groups> level.txt")
    time.sleep(0.7)
    s.click("允许")
    end, level = time.monotonic() + 20, os.path.join(s.work, "level.txt")
    while not (os.path.exists(level) and os.path.getsize(level)):
        assert time.monotonic() < end, "命令没跑"
        time.sleep(0.1)
    s.until("!document.querySelector('#send').classList.contains('stop')", 20)
    with open(level, "rb") as f:
        assert b"S-1-16-8192" in f.read()
    pids = s.leave_a_question()
    assert family(pids[0])
    s.ask("close")
    s.p.stdin.close()
    s.nothing_left(pids)
    assert s.p.wait(15) == 0


@real
def test_a_site_and_the_settings_in_the_package(packed):
    """侧栏浏览器（tree.ts、preload 都从包里拿）、设置窗口。"""
    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = "<!doctype html><meta charset=utf-8><title>包里的网页</title><button onclick=\"document.title='点到了'\">确定</button><p>正文在这里</p>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    s = packed
    s.ready()

    def tell(words):
        done = s.js("document.querySelector('#col').innerText.split('做完了').length")
        s.js(f"(i => {{ i.focus(); document.execCommand('insertText', false, {json.dumps(words)}); return 1; }})(document.querySelector('#input'))")
        s.until("document.querySelector('#send').classList.contains('enabled')")
        s.js("(document.querySelector('#send').click(), 1)")
        end = time.monotonic() + 40
        while s.js("document.querySelector('#col').innerText.split('做完了').length") == done:
            assert time.monotonic() < end, s.js("document.querySelector('#col').innerText")[-300:]
            s.js("([...document.querySelectorAll('.gate button')].find(b => /允许/.test(b.innerText))?.click(), 1)")
            time.sleep(0.3)
        s.until("!document.querySelector('#send').classList.contains('stop')", 20)
        return s.js("document.querySelector('#col').innerText")
    try:
        tell(f"打开网页 http://127.0.0.1:{server.server_port}/")
        assert "正文在这里" in tell("读网页")
        tell("点 确定")
        assert s.ask("site", code="return site.tab.web.getTitle()") == "点到了"
        # 装着的插件：打 / 列得出来
        from src import plugins
        kit = os.path.join(s.given["LINGXI_DATA_DIR"], "chat_memory", "plugins", "kit")
        os.makedirs(os.path.join(kit, "commands"))
        with open(os.path.join(kit, "commands", "hi.md"), "w", encoding="utf-8") as f:
            f.write("你好")
        made = plugins.read(kit)
        plugins._mark(kit, enabled=True, runs=made.digest(), written=made.written)
        s.js("(i => { i.focus(); document.execCommand('insertText', false, '/kit'); return 1; })(document.querySelector('#input'))")
        s.until("document.body.innerText.includes('/kit:hi')")
        s.js("(document.execCommand('selectAll'), document.execCommand('delete'), 1)")
        s.js("(document.querySelector('#side [title*=\"设置\"], #side [aria-label*=\"设置\"]').click(), 1)")
        s.until("document.querySelectorAll('#popups nav button').length >= 7")
    finally:
        server.shutdown()
        server.server_close()


@real
def test_the_package_cannot_be_opened_up(tmp_path):
    """调试口、当 Node 用、接脚本：都不行。"""
    exe, data = os.path.join(HOME, "灵犀Code.exe"), str(tmp_path / "d")
    os.makedirs(data)
    env = {**os.environ, "LINGXI_DATA_DIR": data, "LINGXI_LOG_DIR": data, "LINGXI_CONFIG_PATH": os.path.join(data, "none.json")}
    p = subprocess.run([exe, "--remote-debugging-port=0"], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    assert p.returncode == 64 and b"DevTools" not in p.stderr
    marker = os.path.join(data, "ran")
    p = subprocess.Popen([exe, "-e", f"require('fs').writeFileSync({marker!r}, '1')"], env={**env, "ELECTRON_RUN_AS_NODE": "1"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        time.sleep(4)
        assert not os.path.exists(marker)
    finally:
        kids = family(p.pid)
        p.kill()
        p.wait(10)
        assert all(gone(k, 15) for k in kids)
    with open(exe, "rb") as f:
        now = B.fuses(f.read())
    assert all(now[n] is on for n, on in B.WANT.items())


@real
def test_who_it_says_it_is():
    from PyInstaller.utils.win32 import versioninfo
    info = str(versioninfo.read_version_info_from_executable(os.path.join(HOME, "灵犀Code.exe")))
    assert "灵犀Code" in info and "Electron" not in info and "GitHub" not in info
    assert sys.platform == "win32"
