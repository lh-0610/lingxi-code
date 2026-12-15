"""没有控制台时子进程不弹黑框（src/win_subprocess.py）。"""
import subprocess
import sys

import pytest

from src import win_subprocess

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只在 Windows 上有控制台窗口的问题")


@pytest.fixture
def no_console(monkeypatch):
    """模拟 pythonw / 打包版：进程没有控制台。"""
    monkeypatch.setattr(win_subprocess, "_has_console", lambda: False)
    yield
    win_subprocess.uninstall()


@pytest.fixture
def spawned_flags(monkeypatch):
    """记下真正交给 CreateProcess 的 creationflags（在 Popen 最底下拦，不依赖 Popen 内部怎么传）。"""
    seen = []
    real = subprocess._winapi.CreateProcess

    def spy(*args):
        seen.append(args[5])
        return real(*args)

    monkeypatch.setattr(subprocess._winapi, "CreateProcess", spy)
    return seen


def _run():
    subprocess.run(["cmd", "/c", "exit 0"], capture_output=True, check=True, stdin=subprocess.DEVNULL)


def test_without_console_children_get_no_window(no_console, spawned_flags):
    assert win_subprocess.install() is True
    _run()
    subprocess.run("exit 0", shell=True, capture_output=True, check=True, stdin=subprocess.DEVNULL)
    assert len(spawned_flags) == 2
    assert all(f & subprocess.CREATE_NO_WINDOW for f in spawned_flags)


def test_not_installed_when_process_has_a_console(monkeypatch, spawned_flags):
    """终端里运行（含 -p 命令行模式）：子进程共用这个控制台，不动。"""
    monkeypatch.setattr(win_subprocess, "_has_console", lambda: True)
    try:
        assert win_subprocess.install() is False
        _run()
    finally:
        win_subprocess.uninstall()
    assert not spawned_flags[0] & subprocess.CREATE_NO_WINDOW


def test_caller_flags_are_kept(no_console, spawned_flags):
    win_subprocess.install()
    subprocess.run(["cmd", "/c", "exit 0"], capture_output=True, check=True, stdin=subprocess.DEVNULL,
                   creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    assert spawned_flags[0] & subprocess.CREATE_NEW_PROCESS_GROUP
    assert spawned_flags[0] & subprocess.CREATE_NO_WINDOW


def test_explicit_new_console_is_respected():
    assert win_subprocess.hidden_flags(subprocess.CREATE_NEW_CONSOLE) == subprocess.CREATE_NEW_CONSOLE
    assert win_subprocess.hidden_flags(subprocess.DETACHED_PROCESS) == subprocess.DETACHED_PROCESS


def test_install_twice_wraps_once(no_console):
    assert win_subprocess.install() is True
    patched = subprocess.Popen.__init__
    assert win_subprocess.install() is False
    assert subprocess.Popen.__init__ is patched


def test_uninstall_restores_popen(no_console):
    original = subprocess.Popen.__init__
    win_subprocess.install()
    assert subprocess.Popen.__init__ is not original
    win_subprocess.uninstall()
    assert subprocess.Popen.__init__ is original
