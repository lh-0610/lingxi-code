"""界面画在外壳里时的选文件、选文件夹、另存为：`QFileDialog` 的四个静态函数改成让外壳开系统的对话框，调用处不用改。

路径只从外壳的主进程来（shell_view 收的 `picked`），不经过页面：页面说的话都包在 `post` 里，冒充不了。取消、断线、要退出都是没选。
"""
import re

from PySide6.QtWidgets import QFileDialog

_was = {}


def filters(text) -> list:
    """「图片文件 (*.png *.jpg);;所有文件 (*)」→ 外壳认的那种。"""
    out = []
    for part in (text or "").split(";;"):
        m = re.match(r"\s*(.*?)\s*\((.*)\)\s*$", part)
        if m:
            kinds = [e.removeprefix("*.").removeprefix("*") or "*" for e in m[2].split()]
            out.append({"name": m[1], "extensions": kinds or ["*"]})
    return out


def install(pick):
    """pick(what=, title=, at=, filters=) → 选了哪些路径（空：没选）。what：open / opens / folder / save。"""
    def paths(what, title, at, filter=""):
        return [p.replace("\\", "/") for p in pick(what=what, title=title, at=at, filters=filters(filter))]       # 斜杠和 Qt 给的一样

    def get_one(what):
        def get(_parent=None, caption="", dir="", filter="", *_more, **_kw):
            got = paths(what, caption, dir, filter)
            return (got[0] if got else ""), ""
        return get

    def get_many(_parent=None, caption="", dir="", filter="", *_more, **_kw):
        return paths("opens", caption, dir, filter), ""

    def get_folder(_parent=None, caption="", dir="", *_more, **_kw):
        got = paths("folder", caption, dir)
        return got[0] if got else ""

    for name, get in (("getOpenFileName", get_one("open")), ("getSaveFileName", get_one("save")), ("getOpenFileNames", get_many),
                      ("getExistingDirectory", get_folder)):
        _was.setdefault(name, QFileDialog.__dict__.get(name))
        setattr(QFileDialog, name, staticmethod(get))


def uninstall():
    """放回去（测试用）。"""
    for name, old in _was.items():
        if old is None:
            delattr(QFileDialog, name)
        else:
            setattr(QFileDialog, name, old)
    _was.clear()
