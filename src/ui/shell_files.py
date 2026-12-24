"""界面画在外壳里时，选文件、选文件夹、另存为用外壳开的系统对话框；用系统的程序打开网址和文件也由外壳做。

`FileDialog` 的四个静态函数写法和返回值都照 QFileDialog 的，调用处两边一样（desktop.py）。路径只从外壳的主进程来
（shell/app.py 收的 `picked`），不经过页面：页面说的话都包在 `post` 里，冒充不了。取消、断线、要退出都是没选。
"""
import re

pick = None          # pick(what=, title=, at=, filters=) → 选了哪些路径（空：没选）。what：open / opens / folder / save
opener = None        # opener(网址或路径)


def filters(text) -> list:
    """「图片文件 (*.png *.jpg);;所有文件 (*)」→ 外壳认的那种。"""
    out = []
    for part in (text or "").split(";;"):
        m = re.match(r"\s*(.*?)\s*\((.*)\)\s*$", part)
        if m:
            kinds = [e.removeprefix("*.").removeprefix("*") or "*" for e in m[2].split()]
            out.append({"name": m[1], "extensions": kinds or ["*"]})
    return out


def _ask(what, title, at, filter="") -> list:
    if pick is None:
        return []
    return [p.replace("\\", "/") for p in pick(what=what, title=title, at=at, filters=filters(filter))]       # 斜杠和 Qt 给的一样


class FileDialog:
    @staticmethod
    def getOpenFileName(_parent=None, caption="", dir="", filter="", *_more, **_kw):
        got = _ask("open", caption, dir, filter)
        return (got[0] if got else ""), ""

    @staticmethod
    def getSaveFileName(_parent=None, caption="", dir="", filter="", *_more, **_kw):
        got = _ask("save", caption, dir, filter)
        return (got[0] if got else ""), ""

    @staticmethod
    def getOpenFileNames(_parent=None, caption="", dir="", filter="", *_more, **_kw):
        return _ask("opens", caption, dir, filter), ""

    @staticmethod
    def getExistingDirectory(_parent=None, caption="", dir="", *_more, **_kw):
        got = _ask("folder", caption, dir)
        return got[0] if got else ""


def install(ask, open_it=None):
    global pick, opener
    pick, opener = ask, open_it


def uninstall():
    """放回去（测试用）。"""
    install(None)


def open_url(url):
    if opener is not None:
        opener(url)


def open_path(path):
    if opener is not None:
        opener(path.replace("\\", "/"))
