"""界面画在外壳里时的剪贴板：Qt 用的是看不见的平台（offscreen），它的剪贴板只在自己进程里，这里和系统的对上。

读：用户按了粘贴才读一次系统剪贴板，填进 Qt 那份，后面的规矩（图片进待发送、文件贴内容…）照旧。
quiet：自动检查时不碰系统的那份，只用 Qt 自己的。
写：Qt 那份变了就把字交给外壳写进系统剪贴板。
"""
import ctypes
import io
import sys
from ctypes import wintypes

from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

_pulling = False
quiet = False


def has_something() -> bool:
    """系统剪贴板里有没有字、图、文件。只问有没有，不读出来。"""
    if quiet or sys.platform != "win32":
        mime = QApplication.clipboard().mimeData()
        return mime is not None and (mime.hasText() or mime.hasImage() or mime.hasUrls())
    return any(ctypes.WinDLL("user32").IsClipboardFormatAvailable(kind) for kind in (13, 8, 15))       # CF_UNICODETEXT、CF_DIB、CF_HDROP


def _system_text() -> str:
    u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    u.GetClipboardData.restype = k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = k.GlobalUnlock.argtypes = [ctypes.c_void_p]
    u.OpenClipboard.argtypes = [wintypes.HWND]
    if not u.OpenClipboard(None):
        return ""
    try:
        handle = u.GetClipboardData(13)              # CF_UNICODETEXT
        at = k.GlobalLock(handle) if handle else None
        if not at:
            return ""
        try:
            return ctypes.wstring_at(at)
        finally:
            k.GlobalUnlock(handle)
    finally:
        u.CloseClipboard()


def pull():
    """把系统剪贴板里的图、文件、字抄一份过来。"""
    global _pulling
    if quiet or sys.platform != "win32":
        return
    from PIL import ImageGrab
    mime = QMimeData()
    got = ImageGrab.grabclipboard()
    if isinstance(got, list):
        mime.setUrls([QUrl.fromLocalFile(p) for p in got])
    elif got is not None:
        data = io.BytesIO()
        got.save(data, "PNG")
        mime.setImageData(QImage.fromData(data.getvalue()))
    text = _system_text()
    if text:
        mime.setText(text)
    _pulling = True
    try:
        QApplication.clipboard().setMimeData(mime)
    finally:
        _pulling = False


def push_to(write):
    """Qt 那份变了就叫 write(字)。"""
    clip = QApplication.clipboard()
    clip.dataChanged.connect(lambda: None if _pulling or not clip.text() else write(clip.text()))
