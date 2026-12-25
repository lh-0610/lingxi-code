"""起界面（src/open_shell.py，`python main.py` 走的那条）和下载 Electron（scripts/get_electron.py，这里不联网）。"""
import functools
import hashlib
import json
import os
import subprocess
import sys
import time
import zipfile

import pytest

import get_electron
from src import electron_app, open_shell, paths

ROOT = electron_app.ROOT


class Started:
    def __init__(self, code=0):
        self.code, self.waited = code, False

    def wait(self):
        self.waited = True
        if isinstance(self.code, BaseException):
            raise self.code
        return self.code


@pytest.fixture
def launched(monkeypatch):
    """不真起：记下用什么起的。"""
    runs = []

    def launch(*args, **options):
        runs.append((args, options, Started()))
        return runs[-1][2]
    monkeypatch.setattr(electron_app, "usable", lambda: "C:/x/electron.exe")
    monkeypatch.setattr(open_shell, "launch", launch)
    return runs


def test_without_electron_it_says_what_to_do(monkeypatch, capsys):
    monkeypatch.setattr(electron_app, "usable", lambda: "")
    monkeypatch.setattr(open_shell, "launch", lambda *_a, **_k: pytest.fail("没有还去起"))
    assert open_shell.main() == 1
    assert "python scripts/get_electron.py" in capsys.readouterr().err


def test_its_own_data_goes_beside_the_sessions(launched):
    assert open_shell.main() == 0
    (exe, data, logs), options, run = launched[0]
    assert exe == "C:/x/electron.exe" and data == os.path.join(paths.MEMORY_DIR, "shell") and logs == paths.LOG_DIR
    assert options == {} and run.waited, "有控制台的陪着；没有 quiet、drive 这些自动检查才用的"


def test_from_a_console_ctrl_c_is_not_an_error_page(launched, monkeypatch):
    monkeypatch.setattr(open_shell, "launch", lambda *_a, **_k: Started(KeyboardInterrupt()))
    assert open_shell.main() == 130


def test_from_an_icon_it_does_not_stay_around(launched, monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    assert open_shell.main() == 0 and not launched[0][2].waited


def test_what_the_shell_is_told(monkeypatch, tmp_path):
    """用 pythonw 起的，后台要用旁边那个 python.exe：没有标准输入输出就没有管道。"""
    for name in ("python.exe", "pythonw.exe"):
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "pythonw.exe"))
    seen = {}
    monkeypatch.setattr(subprocess, "Popen", lambda args, **how: seen.update(args=args, **how))
    open_shell.launch("e.exe", "数据", "日志", {"多的": "1"}, ["--开关"])
    given = json.loads(seen["env"]["LX_SHELL"])
    assert given == {"root": ROOT, "python": str(tmp_path / "python.exe"), "userData": "数据", "logs": "日志"} and seen["env"]["多的"] == "1"
    assert seen["args"] == ["e.exe", "--开关", os.path.join(ROOT, "electron")] and seen["stdin"] == subprocess.DEVNULL


@pytest.mark.skipif(not electron_app.usable(), reason="没有 Electron")
def test_it_really_opens(tmp_path):
    """真的走一遍 main()，只多一个 quiet（窗口在屏幕外、不出声）：后台起来、界面页就绪、数据都在给它的地方。"""
    code = ("import functools, sys; from src import open_shell as o; o.launch = functools.partial(o.launch, quiet=True); sys.exit(o.main())")
    env = {**os.environ, "LINGXI_DATA_DIR": str(tmp_path), "LINGXI_LOG_DIR": str(tmp_path / "logs"), "LINGXI_CONFIG_PATH": str(tmp_path / "config.json")}
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log = tmp_path / "logs" / "shell-backend.log"
    try:
        end = time.monotonic() + 60
        while time.monotonic() < end and not (log.exists() and "界面页就绪" in log.read_text(encoding="utf-8", errors="replace")):
            assert p.poll() is None, "自己退了"
            time.sleep(0.3)
        assert "界面页就绪" in log.read_text(encoding="utf-8", errors="replace")
        assert (tmp_path / "chat_memory" / "shell").is_dir()
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, stdin=subprocess.DEVNULL)


# ── 下载 ──

@pytest.fixture
def package(tmp_path):
    made = tmp_path / "e.zip"
    with zipfile.ZipFile(made, "w") as z:
        z.writestr("electron.exe", "x")
        z.writestr("version", electron_app.VERSION)
    return made


def test_a_wrong_package_is_never_unpacked(package, tmp_path):
    home = tmp_path / "home"
    with pytest.raises(ValueError, match="校验值对不上"):
        get_electron.install(str(package), str(home))
    assert not home.exists()


def test_the_right_one_is_put_in_place(package, tmp_path, monkeypatch):
    monkeypatch.setattr(get_electron, "SHA256", hashlib.sha256(package.read_bytes()).hexdigest())
    home = tmp_path / "home"
    get_electron.install(str(package), str(home))
    assert os.listdir(home) == [electron_app.VERSION] and (home / electron_app.VERSION / "electron.exe").is_file()


def test_half_done_leaves_nothing(package, tmp_path, monkeypatch):
    monkeypatch.setattr(get_electron, "SHA256", hashlib.sha256(package.read_bytes()).hexdigest())

    def cut(self, *_a, **_k):
        raise KeyboardInterrupt
    monkeypatch.setattr(zipfile.ZipFile, "extractall", cut)
    home = tmp_path / "home"
    with pytest.raises(KeyboardInterrupt):
        get_electron.install(str(package), str(home))
    assert os.listdir(home) == []


def test_it_does_not_download_twice(monkeypatch, capsys):
    monkeypatch.setattr(get_electron, "usable", lambda: "C:/有了/electron.exe")
    monkeypatch.setattr(get_electron, "fetch", lambda _to: pytest.fail("又去下载了"))
    assert get_electron.main([]) == 0 and "已经有了" in capsys.readouterr().out


def test_the_whole_download_on_an_english_system(package, tmp_path):
    """真的下一遍（本机地址）：控制台编不出中文也不碍事，进度照报，放好了能用。"""
    import http.server
    import threading
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path)))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    code = (f"import sys; sys.path.insert(0, 'scripts'); import get_electron as g; g.URL = 'http://127.0.0.1:{s.server_port}/e.zip'; "
            f"g.SHA256 = '{hashlib.sha256(package.read_bytes()).hexdigest()}'; sys.exit(g.main([]))")
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0", "USERPROFILE": str(tmp_path / "me"), "LINGXI_ELECTRON": "没有", "NO_PROXY": "127.0.0.1"}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    s.shutdown()
    said = r.stdout.decode("utf-8") + r.stderr.decode("utf-8", "replace")
    assert r.returncode == 0 and "下载" in said and "好了" in said, said
    assert (tmp_path / "me" / ".lingxi" / "electron" / electron_app.VERSION / "electron.exe").is_file()
