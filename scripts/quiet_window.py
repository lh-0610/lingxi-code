"""test_window_screenshot.py 用的小窗口：在所有屏幕之外，不抢焦点，任务栏上也没有。用法：quiet_window.py 标题 [min|hang|aware]

不写 aware 是不认屏幕缩放的老程序：150% 的屏幕上由系统放大。

上半红、下半蓝，左上角一个绿点；画好以后打印 ready。"""
import ctypes
import sys
import time
from ctypes import wintypes as w

user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
user.DefWindowProcW.restype, user.DefWindowProcW.argtypes = ctypes.c_ssize_t, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user.CreateWindowExW.restype = w.HWND
user.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
user.BeginPaint.restype, user.BeginPaint.argtypes = w.HDC, [w.HWND, ctypes.c_void_p]
user.EndPaint.argtypes = [w.HWND, ctypes.c_void_p]
user.FillRect.argtypes = [w.HDC, ctypes.POINTER(w.RECT), w.HBRUSH]
user.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
gdi.CreateSolidBrush.restype = w.HBRUSH


class Class(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("proc", PROC), ("a", ctypes.c_int), ("b", ctypes.c_int), ("instance", w.HINSTANCE), ("icon", w.HANDLE), ("cursor", w.HANDLE), ("brush", w.HBRUSH), ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


def on(handle, message, a, b):
    if message == 0x000F:
        paint = (ctypes.c_byte * 80)()
        dc = user.BeginPaint(handle, paint)
        for box, color in (((0, 0, 400, 100), 0x0000FF), ((0, 100, 400, 200), 0xFF0000), ((0, 0, 20, 20), 0x00FF00)):
            user.FillRect(dc, ctypes.byref(w.RECT(*box)), gdi.CreateSolidBrush(color))
        user.EndPaint(handle, paint)
        return 0
    return user.DefWindowProcW(handle, message, a, b)


mode = sys.argv[2] if len(sys.argv) > 2 else ""
if mode == "aware":
    user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
keep = PROC(on)
user.RegisterClassW(ctypes.byref(Class(proc=keep, name="LingxiQuiet")))
handle = user.CreateWindowExW(0x08000000 | 0x80, "LingxiQuiet", sys.argv[1], 0x80000000, -9000, -9000, 400, 200, None, None, None, None)         # 不激活、不上任务栏、没边框
user.ShowWindow(handle, 7 if mode == "min" else 8)                       # 7：最小化不激活；8：显示不激活
message = w.MSG()
for _ in range(20):
    while user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
        user.DispatchMessageW(ctypes.byref(message))
    time.sleep(.01)
print("ready", flush=True)
if mode == "hang":
    time.sleep(60)
while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
    user.DispatchMessageW(ctypes.byref(message))
