"""win_apart：起一个碰不到用户剪贴板的程序。全程不碰用户的剪贴板：只看窗口站，不拿真剪贴板当对照。"""
import json
import os
import subprocess
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src import win_apart

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 的窗口站")

# 在里面跑的：说自己在哪个窗口站，把**那里的**剪贴板清空、放一样东西进去
INSIDE = r"""
import ctypes, json, os, sys
u, k = ctypes.windll.user32, ctypes.windll.kernel32
for f in (u.GetProcessWindowStation, u.SetClipboardData, k.GlobalAlloc): f.restype = ctypes.c_void_p
k.GlobalAlloc.argtypes, u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_size_t], [ctypes.c_uint, ctypes.c_void_p]
name = ctypes.create_unicode_buffer(200)
u.GetUserObjectInformationW(ctypes.c_void_p(u.GetProcessWindowStation()), 2, name, 400, None)
put = name.value.startswith("lingxi-") and bool(u.OpenClipboard(None) and u.EmptyClipboard() and u.SetClipboardData(13, k.GlobalAlloc(0x42, 8)) and u.CloseClipboard())
json.dump([name.value, put, os.environ.get("LX_字"), sys.argv[2]], open(sys.argv[1], "w"))
sys.exit(7)
"""


def _station():
    import ctypes
    u, name = ctypes.windll.user32, ctypes.create_unicode_buffer(200)
    u.GetProcessWindowStation.restype = ctypes.c_void_p
    u.GetUserObjectInformationW(ctypes.c_void_p(u.GetProcessWindowStation()), 2, name, 400, None)
    return name.value


def test_it_runs_away_from_the_users_clipboard(tmp_path):
    home, to = _station(), tmp_path / "有 空格" / "说.json"
    to.parent.mkdir()
    p = win_apart.popen([sys.executable, "-c", INSIDE, str(to), "带 空格\"和引号"], {**os.environ, "LX_字": "中文"})
    assert isinstance(p, win_apart._Started) and p.wait(30) == 7 == p.poll()
    where, put, env, arg = json.loads(to.read_text())
    assert where == f"lingxi-{os.getpid()}" != home and put, "有自己的一份剪贴板"
    assert (env, arg) == ("中文", "带 空格\"和引号")
    assert _station() == home, "本进程自己没被留在那边"


def test_it_can_be_stopped_with_its_children(tmp_path):
    from src.background import _kill_proc_tree
    child = "import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=-3); open(sys.argv[1], 'w').write(str(p.pid)); time.sleep(60)"
    p = win_apart.popen([sys.executable, "-c", child, str(tmp_path / "pid")], dict(os.environ))
    end = time.monotonic() + 20
    while not (tmp_path / "pid").exists() or not (tmp_path / "pid").read_text():
        assert time.monotonic() < end
        time.sleep(0.05)
    assert p.poll() is None
    with pytest.raises(subprocess.TimeoutExpired):
        p.wait(0.05)
    assert _kill_proc_tree(p)["request_sent"] and p.wait(5) != 0
    said = subprocess.run(["tasklist", "/FI", f"PID eq {(tmp_path / 'pid').read_text()}", "/NH"], capture_output=True, stdin=subprocess.DEVNULL, check=False).stdout
    assert b"python" not in said


@pytest.mark.parametrize("broken", ["_where", "_Started"])
def test_when_it_cannot_the_program_still_runs(tmp_path, monkeypatch, broken):
    def no(*_a):
        raise OSError("不行")
    monkeypatch.setattr(win_apart, broken, no)
    p = win_apart.popen([sys.executable, "-c", "import sys; sys.exit(3)"], dict(os.environ))
    assert isinstance(p, subprocess.Popen) and p.wait(30) == 3


def test_a_missing_program_is_still_an_error(tmp_path):
    with pytest.raises(OSError):
        win_apart.popen([str(tmp_path / "没有.exe")], dict(os.environ))
