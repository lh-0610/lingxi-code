"""Windows：桌面上有哪些窗口、把一个窗口的画面拍下来（tools_window 用）。

用 PrintWindow 让窗口自己画一遍，不是截屏幕：被别的窗口挡住也拍得到，不用把它弄到前面来、不抢焦点。
最小化的窗口没有画面，不替用户还原。设了不许截取的窗口（有的银行、会议软件）拍出来是黑的，就让它是黑的。
"""
from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes as w
from dataclasses import dataclass

GRAB_S = 6


class WindowError(Exception):
    """拍不了，说明直接给模型看。"""


@dataclass(frozen=True)
class Window:
    handle: int
    title: str
    pid: int
    minimized: bool


def _api():
    user, dwm = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("dwmapi")
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    user.GetWindowDC.restype = user.GetDC.restype = w.HDC
    user.GetWindowDC.argtypes = user.GetDC.argtypes = [w.HWND]
    user.ReleaseDC.argtypes = [w.HWND, w.HDC]
    user.PrintWindow.argtypes = [w.HWND, w.HDC, w.UINT]
    user.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    for name in ("IsWindowVisible", "IsIconic", "IsHungAppWindow", "GetWindowTextLengthW"):
        getattr(user, name).argtypes = [w.HWND]
    user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    gdi.CreateCompatibleDC.restype, gdi.CreateCompatibleDC.argtypes = w.HDC, [w.HDC]
    gdi.CreateCompatibleBitmap.restype, gdi.CreateCompatibleBitmap.argtypes = w.HBITMAP, [w.HDC, ctypes.c_int, ctypes.c_int]
    gdi.SelectObject.restype, gdi.SelectObject.argtypes = w.HGDIOBJ, [w.HDC, w.HGDIOBJ]
    gdi.DeleteObject.argtypes, gdi.DeleteDC.argtypes = [w.HGDIOBJ], [w.HDC]
    gdi.GetDIBits.argtypes = [w.HDC, w.HBITMAP, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT]
    dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]
    return user, gdi, dwm


def list_windows() -> list:
    """看得见的、有标题的顶层窗口。藏在别的虚拟桌面、被系统收起来的不算。"""
    user, _gdi, dwm = _api()
    out = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(handle, _):
        size = user.GetWindowTextLengthW(handle)
        if not size or not user.IsWindowVisible(handle):
            return True
        cloaked = w.DWORD(0)
        dwm.DwmGetWindowAttribute(handle, 14, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return True
        text, pid = ctypes.create_unicode_buffer(size + 1), w.DWORD(0)
        user.GetWindowTextW(handle, text, size + 1)
        user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        out.append(Window(handle, text.value, pid.value, bool(user.IsIconic(handle))))
        return True
    user.EnumWindows(each, 0)
    return out


def program_of(pid) -> str:
    """这个进程是哪个程序，查不到是空串。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        size = w.DWORD(1024)
        text = ctypes.create_unicode_buffer(size.value)
        return os.path.basename(text.value) if kernel.QueryFullProcessImageNameW(handle, 0, text, ctypes.byref(size)) else ""
    finally:
        kernel.CloseHandle(handle)


def family(roots) -> set:
    """这些进程，连同它们起的子进程、孙进程。

    编号会被系统重用：早就退了的 1234 起过别的程序，新的 1234 不是它的父亲。比「父亲」还早出生的不算——
    认错了，就会不问用户、把别的程序的窗口拍下来。"""
    from .win_tree import _born, _kernel, _table
    kernel, children, born = _kernel(), {}, {}

    def birth(pid):
        if pid not in born:
            handle = kernel.OpenProcess(0x1000, False, pid)
            born[pid] = _born(kernel, handle) if handle else 0
            if handle:
                kernel.CloseHandle(handle)
        return born[pid]
    for pid, parent in _table(kernel):
        children.setdefault(parent, []).append(pid)
    out, todo = set(), [pid for pid in roots if birth(pid)]
    while todo:
        pid = todo.pop()
        if pid not in out:
            out.add(pid)
            todo += [child for child in children.get(pid, []) if birth(child) >= birth(pid)]
    return out


def grab(window: Window):
    """窗口现在的样子（PIL 图）。另起线程拍：对方卡住时 PrintWindow 会一直不回来。"""
    user, _gdi, _dwm = _api()
    if user.IsIconic(window.handle):
        raise WindowError("窗口最小化了，没有画面。请用户把它还原")
    if user.IsHungAppWindow(window.handle):
        raise WindowError("这个程序没有响应，拍不了")
    got = []

    def work():
        try:
            got.append(_draw(window.handle))
        except Exception as e:
            got.append(e)
    worker = threading.Thread(target=work, daemon=True, name="window-shot")
    worker.start()
    worker.join(GRAB_S)
    if not got:
        raise WindowError(f"{GRAB_S} 秒没有画出来，这个程序可能卡住了")
    if isinstance(got[0], Exception):
        raise got[0]
    return got[0]


def _draw(handle):
    user, gdi, dwm = _api()
    try:                                                 # 照那个窗口自己认不认缩放来拍：认的拍到真实像素；不认的老程序按放大后的大小拍是一片黑
        user.GetWindowDpiAwarenessContext.restype, user.GetWindowDpiAwarenessContext.argtypes = ctypes.c_void_p, [w.HWND]
        user.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user.SetThreadDpiAwarenessContext(user.GetWindowDpiAwarenessContext(handle))
    except AttributeError:
        pass
    outer, seen = w.RECT(), w.RECT()
    if not user.GetWindowRect(handle, ctypes.byref(outer)):
        raise WindowError("窗口已经关了")
    wide, high = outer.right - outer.left, outer.bottom - outer.top
    if wide <= 0 or high <= 0 or wide * high > 60_000_000:
        raise WindowError(f"窗口大小不对（{wide}×{high}）")
    image = _print(user, gdi, handle, wide, high, 2)     # 2：连显卡画的内容一起（浏览器、Electron 都是）
    if not any(image.getbbox() or ()):
        image = _print(user, gdi, handle, wide, high, 0)
    # 窗口四周有一圈看不见的边，去掉
    if dwm.DwmGetWindowAttribute(handle, 9, ctypes.byref(seen), 16) == 0 and outer.left <= seen.left < seen.right <= outer.right and outer.top <= seen.top < seen.bottom <= outer.bottom:
        image = image.crop((seen.left - outer.left, seen.top - outer.top, seen.right - outer.left, seen.bottom - outer.top))
    return image


def _print(user, gdi, handle, wide, high, how):
    from PIL import Image
    screen = user.GetDC(None)
    memory = gdi.CreateCompatibleDC(screen)
    bitmap = gdi.CreateCompatibleBitmap(screen, wide, high)
    old = gdi.SelectObject(memory, bitmap)
    try:
        if not user.PrintWindow(handle, memory, how):
            raise WindowError("窗口不肯画出来")
        gdi.SelectObject(memory, old)
        header = (ctypes.c_byte * 40)()
        ctypes.memmove(header, bytes(w.DWORD(40)) + bytes(w.LONG(wide)) + bytes(w.LONG(-high)) + bytes(w.WORD(1)) + bytes(w.WORD(32)), 16)
        raw = ctypes.create_string_buffer(wide * high * 4)
        if gdi.GetDIBits(memory, bitmap, 0, high, raw, header, 0) != high:
            raise WindowError("画面没读出来")
    finally:
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(None, screen)
    return Image.frombuffer("RGB", (wide, high), raw, "raw", "BGRX", 0, 1).copy()
