"""UI 杂项工具：图标生成、HTML 转义。

这些都是 UI 模块内部的无状态 helper，与窗口解耦，可以被任何 ui/ 子模块复用。
"""
from ..control.message_text import strip_emoji, strip_leading_emoji  # noqa: F401 - 别处从这里拿


def open_with_default_app(path):
    """用系统里关联的程序打开一个文件。"""
    from .. import office_host
    from . import desktop
    if not office_host.open_apart(path):
        desktop.open_path(path)


def reveal_in_folder(path):
    """打开文件所在的文件夹；Windows 上顺便选中它。"""
    import os
    import subprocess
    import sys
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)], stdin=subprocess.DEVNULL)
    else:
        open_with_default_app(os.path.dirname(path))


def _escape(text):
    """HTML 转义"""
    return (text
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br>")
            .replace(" ", "&nbsp;"))
