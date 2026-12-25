"""右键菜单：往里加什么由各处定，画和选都在网页里（web_popups.WebMenu）。

「引用到输入框」「在侧栏浏览器打开」要找窗口：窗口建好时 `host_is(self)` 记下，它提供 ``context_menu_quote(text)`` 和
``context_menu_open_link(href)``。
"""
from __future__ import annotations

import os
import weakref

from .desktop import clipboard

_host_ref = None


def _host():
    return _host_ref() if _host_ref is not None else None


def host_is(window):
    global _host_ref
    _host_ref = weakref.ref(window)


def make_menu():
    """一个空菜单：往里加（add_item、addSeparator）、exec、deleteLater。"""
    from . import dialogs
    return dialogs.page.menu()


def add_item(menu, text: str, slot=None, **how):
    """加一项。how：shortcut 只作显示，不注册成真的快捷键；icon 是 icons/ 里的文件名；checked 给了就是能打勾的；还有 enabled、danger、tip。"""
    return menu.add(text, slot, **how)


def quote_item(menu, text: str):
    host = _host()
    if host is not None and text.strip():
        add_item(menu, "引用到输入框", lambda: host.context_menu_quote(text))


def editor_item(menu, path: str, line: int = 0):
    """「在 VS Code 中打开（第 12 行）」。没找到编辑器、文件不在了就没有这一项。"""
    from .. import external_editor
    host = _host()
    if host is None or not path or not os.path.isfile(path) or (editor := external_editor.find()) is None:
        return
    at = f"（第 {line} 行）" if line > 0 and editor.at_line else ""
    add_item(menu, f"在 {editor.name} 中打开{at}", lambda: host.open_in_editor(path, line))


def link_items(menu, href: str, text: str = ""):
    """链接的几项：网页给两种打开方式，左键按设置走、右键都能选；再是复制地址 / 复制链接文字。"""
    host = _host()
    if href.startswith(("http://", "https://")):
        if host is not None:
            add_item(menu, "在侧栏浏览器打开", lambda: host.open_link_in_panel(href))
            add_item(menu, "用系统浏览器打开", lambda: host.open_link_in_system(href))
            menu.addSeparator()
    elif href and host is not None:
        add_item(menu, "打开", lambda: host.context_menu_open_link(href))
        editor_item(menu, *host.place_of_link(href))
    add_item(menu, "复制链接地址", lambda: clipboard.setText(href))
    if text:
        add_item(menu, "复制链接文字", lambda: clipboard.setText(text))
