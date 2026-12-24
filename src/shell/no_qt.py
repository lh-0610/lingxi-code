"""外壳的后台里没有 Qt：谁 `import PySide6` 当场报错（`install`），走各处现成的「没装」那条路。

**还有四个文件直接写着 Qt 的名字**（BORROWED）：侧栏浏览器的界面正在另一条分支上改，这里先不动它们，载入时把它们要的名字换成
box.py / loop.py 里同样用法的那套。换只换在这四个文件里：它们自己的 `import` 看见的是替身，别处照样报错。画 Qt 控件的那些代码外壳走不到，
真走到了，用上替身的那一刻就报错，不会悄悄什么都不做。它们改成从 box / loop / desktop 拿以后，BORROWED 和下面的替身整个删掉。
"""
import builtins
import importlib.abc
import sys
import types

from .. import loop_plain

BORROWED = {"src.browser.shell_engine", "src.ui.file_panel", "src.ui.shell_browser", "src.ui.web_panels"}


def install():
    """最先叫，在任何人导入 `src.loop` 之前。"""
    if "src.loop" in sys.modules and not sys.modules["src.loop"].PLAIN:
        raise RuntimeError("来晚了：已经有人用上 Qt 的界面线程了")
    loop_plain.chosen = True
    sys.meta_path[:0] = [_NoQt(), _Borrower()]


class _NoQt(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in ("PySide6", "shiboken6"):
            raise ImportError(f"外壳的后台里没有 Qt（{name}）")


class _Borrower(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """那四个文件照常找，载入时给它们换一个 `__import__`。"""

    def __init__(self):
        self._real = {}

    def find_spec(self, name, path=None, target=None):
        if name not in BORROWED:
            return None
        spec = next((s for f in sys.meta_path if f is not self and (s := f.find_spec(name, path, target)) is not None), None)
        if spec is not None:
            self._real[name], spec.loader = spec.loader, self
        return spec

    def exec_module(self, module):
        module.__dict__["__builtins__"] = {**vars(builtins), "__import__": _import}
        exec(self._real[module.__name__].get_code(module.__name__), module.__dict__)


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    if level == 0 and name.partition(".")[0] in ("PySide6", "shiboken6"):
        return _stand_ins()[name]
    if level == 1 and name == "browser_dialogs":         # 网页弹的框、下载、登录：Qt 的那几张卡，外壳里怎么答由窗口定（app._no_dialogs）
        return _stand_ins()[name]
    return builtins.__import__(name, globals, locals, fromlist, level)


class _Missing(type):
    """外壳走不到的 Qt 类：名字在（写在类定义、类型说明里的不出错），一用就报错。"""

    def __call__(cls, *_args, **_kwargs):
        raise RuntimeError(f"外壳的后台里没有 {cls.__name__}")

    def __getattr__(cls, name):                      # QSizePolicy.Fixed 这类常数
        if name.startswith("__"):
            raise AttributeError(name)
        return _Names()


class _Names:
    """Qt.xxx 这类常数：给 box 的那些「只关画法」的方法当参数，值是什么都一样。"""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Names()


class _Module(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        made = self.__dict__[name] = _Missing(name, (), {})
        return made


_made = {}


def _stand_ins() -> dict:
    if not _made:
        from ..box import Point, Rect, Size, Stack, Widget
        from ..loop import QUEUED, Object, Signal, Timer, alive
        from ..ui.desktop import clipboard
        qt = _Names()
        qt.ConnectionType = types.SimpleNamespace(QueuedConnection=QUEUED)

        def module(name, **has):
            _made[name] = m = _Module(name)
            m.__dict__.update(has)
        module("shiboken6", isValid=alive)
        module("PySide6.QtCore", QObject=Object, QPoint=Point, QRect=Rect, QSize=Size, Qt=qt, QTimer=Timer, Signal=Signal)
        module("PySide6.QtGui", QRegion=lambda *_at: None)
        module("browser_dialogs", make_hooks=lambda _window: {})
        module("PySide6.QtWidgets", QFrame=Widget, QStackedWidget=Stack, QWidget=Widget,
               QApplication=types.SimpleNamespace(clipboard=lambda: clipboard))
    return _made
