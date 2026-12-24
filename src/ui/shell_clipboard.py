"""界面画在外壳里时的剪贴板：自己留一份，和系统的对上。

读：用户按了粘贴才读一次系统剪贴板（`pull`），抄进自己这份，后面的规矩（图片进待发送、文件贴内容……）照旧看这份。
quiet：自动检查时不碰系统的那份，只用自己的。
写：自己这份的字换了，就交给外壳写进系统剪贴板。
"""
import ctypes
import io
import os
import sys
from ctypes import wintypes

quiet = False


class Board:
    """接口同 desktop._Clipboard；多出来的 picture / files 给粘贴用。"""

    def __init__(self):
        self._text, self._picture, self._files = "", None, []
        self._write = None

    def put(self, text="", picture=None, files=()):
        """换成这些，不告诉外壳：系统里已经是它。picture 是整个图片文件的字节。"""
        self._text, self._picture, self._files = text or "", picture, list(files)

    def text(self) -> str:
        return self._text

    def setText(self, text):
        self.put(text)
        if self._text and self._write is not None:
            self._write(self._text)

    def picture(self):
        return self._picture

    def files(self) -> list:
        return list(self._files)

    def filled(self) -> bool:
        return has_something()


board = Board()


def has_something() -> bool:
    """系统剪贴板里有没有字、图、文件。只问有没有，不读出来。"""
    if quiet or sys.platform != "win32":
        return bool(board.text() or board.picture() or board.files())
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
    if quiet or sys.platform != "win32":
        return
    from PIL import ImageGrab
    got, picture = ImageGrab.grabclipboard(), None
    if got is not None and not isinstance(got, list):
        data = io.BytesIO()
        got.save(data, "PNG")
        picture = data.getvalue()
    board.put(_system_text(), picture, [os.path.normpath(p) for p in got] if isinstance(got, list) else ())


def push_to(write):
    """自己这份的字换了就叫 write(字)。"""
    board._write = write
