"""向系统要的几样：剪贴板（直接用 Windows 的，shell_clipboard.py）、选文件的对话框、用系统的程序打开（由外壳做，shell_files.py）。"""
from .shell_clipboard import board as clipboard
from .shell_files import FileDialog, open_path, open_url

__all__ = ["FileDialog", "clipboard", "open_path", "open_url"]
