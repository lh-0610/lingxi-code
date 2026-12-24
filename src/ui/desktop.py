"""向系统要的几样：剪贴板、选文件的对话框、用系统的程序打开。Qt 版用 Qt 的；界面画在外壳里时没有 Qt，剪贴板直接用 Windows 的
（shell_clipboard.py），选文件和打开由外壳做（shell_files.py）。调用处两边一个写法。
"""
import os

from ..loop import PLAIN

if PLAIN:
    from .shell_clipboard import board as clipboard
    from .shell_files import FileDialog, open_path, open_url
else:
    from PySide6.QtCore import QBuffer, QIODevice, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWidgets import QFileDialog as FileDialog

    class _Clipboard:
        """系统剪贴板。接口同 shell_clipboard.Board。"""

        def text(self) -> str:
            return QApplication.clipboard().text()

        def setText(self, text):
            QApplication.clipboard().setText(text)

        def filled(self) -> bool:
            """有没有能贴的：字、图、文件。"""
            mime = QApplication.clipboard().mimeData()
            return mime is not None and (mime.hasText() or mime.hasImage() or mime.hasUrls())

        def picture(self) -> bytes | None:
            """里面的图，PNG。没有是 None。"""
            mime = QApplication.clipboard().mimeData()
            return png_of(QApplication.clipboard().image()) if mime is not None and mime.hasImage() else None

        def files(self) -> list:
            return local_paths_of(QApplication.clipboard().mimeData())

    clipboard = _Clipboard()

    def png_of(image) -> bytes | None:
        """Qt 的图 → PNG。空的是 None。"""
        if image.isNull():
            return None
        out = QBuffer()
        out.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(out, "PNG")
        return bytes(out.data())

    def local_paths_of(mime) -> list:
        """剪贴板 / 拖放数据里的本地文件路径（Windows 写法）。不是本地文件（网址等）的不算。"""
        if mime is None or not mime.hasUrls():
            return []
        return [os.path.normpath(path) for url in mime.urls() if (path := url.toLocalFile())]

    def open_url(url):
        QDesktopServices.openUrl(QUrl(url))

    def open_path(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

__all__ = ["FileDialog", "clipboard", "open_path", "open_url"]
