"""起一个碰不到用户剪贴板的程序（Windows）：LibreOffice 用。

LibreOffice 每转完一份文档，退出时都把剪贴板清空（2026-12-25 实测，不看转的是什么），用户刚复制的东西就没了。剪贴板是跟着「窗口站」走的，
所以让它在另建的一个窗口站里跑：看不见用户的剪贴板，也没有地方露出窗口。转出来的一模一样，也不慢。试过用作业限制它写剪贴板，拦不住。

subprocess.Popen 说不了放在哪个窗口站，只好自己叫 CreateProcess。哪一步做不成都退回普通的起法：文档照样看得成。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading

from .paths import logger

_lock = threading.Lock()
_place = ""                      # 建好的「窗口站\桌面」，整个进程用一个，留到退出


def popen(cmd: list, env: dict):
    """不接输入输出、没有窗口。返回的东西有 pid、poll()、wait()、kill()，同 Popen。"""
    if sys.platform == "win32":
        try:
            return _Started(cmd, env, _where())
        except OSError as e:
            logger.warning(f"没能放进单独的窗口站，照普通的起（剪贴板可能会被它清掉）：{e}")
    return subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _where() -> str:
    global _place
    with _lock:
        if not _place:
            _place = _make()
        return _place


def _make() -> str:
    """桌面只能建在本进程此刻所在的窗口站里，所以要换过去一下再换回来，整个进程只有这一次。用 PyDLL：这几下不放开 GIL，别的 Python 线程插不进来。"""
    u, P = ctypes.PyDLL("user32", use_last_error=True), ctypes.c_void_p
    for f in (u.CreateWindowStationW, u.CreateDesktopW, u.GetProcessWindowStation):
        f.restype = P
    u.CreateWindowStationW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, P]
    u.CreateDesktopW.argtypes = [ctypes.c_wchar_p, P, P, ctypes.c_uint32, ctypes.c_uint32, P]
    u.SetProcessWindowStation.argtypes = [P]
    name, home = f"lingxi-{os.getpid()}", u.GetProcessWindowStation()
    station = u.CreateWindowStationW(name, 0, 0x37F, None)                    # WINSTA_ALL_ACCESS
    if not home or not station or not u.SetProcessWindowStation(station):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        desktop, why = u.CreateDesktopW("d", None, None, 0, 0x1FF, None), ctypes.get_last_error()     # DESKTOP_ALL_ACCESS
    finally:
        u.SetProcessWindowStation(home)
    if not desktop:
        raise ctypes.WinError(why)
    return f"{name}\\d"


class _Startup(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32), ("_1", ctypes.c_wchar_p), ("desktop", ctypes.c_wchar_p), ("_2", ctypes.c_wchar_p), ("_3", ctypes.c_uint32 * 8),
                ("_4", ctypes.c_uint16 * 2), ("_5", ctypes.c_void_p * 4)]


class _Process(ctypes.Structure):
    _fields_ = [("process", ctypes.c_void_p), ("thread", ctypes.c_void_p), ("pid", ctypes.c_uint32), ("tid", ctypes.c_uint32)]


class _Started:
    def __init__(self, cmd, env, desktop):
        import _winapi
        self._api, self._handle, self.returncode = _winapi, None, None
        startup, got = _Startup(cb=ctypes.sizeof(_Startup), desktop=desktop), _Process()
        block = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        flags = subprocess.CREATE_NO_WINDOW | 0x400                             # CREATE_UNICODE_ENVIRONMENT
        if not k.CreateProcessW(None, ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd)), None, None, False, flags, ctypes.create_unicode_buffer(block), None,
                                ctypes.byref(startup), ctypes.byref(got)):
            raise ctypes.WinError(ctypes.get_last_error())
        _winapi.CloseHandle(got.thread)
        self._handle, self.pid = got.process, got.pid

    def poll(self):
        return self._ended(0)

    def wait(self, timeout=None):
        if self._ended(0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))) is None:
            raise subprocess.TimeoutExpired("", timeout)
        return self.returncode

    def _ended(self, ms):
        if self.returncode is None and self._api.WaitForSingleObject(self._handle, ms) == self._api.WAIT_OBJECT_0:
            self.returncode = self._api.GetExitCodeProcess(self._handle)
        return self.returncode

    def kill(self):
        if self.poll() is None:
            try:
                self._api.TerminateProcess(self._handle, 1)
            except PermissionError:
                pass                             # 正好自己退了

    def __del__(self):
        if self._handle:
            self._api.CloseHandle(self._handle)
            self._handle = None
