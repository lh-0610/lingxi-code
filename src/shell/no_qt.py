"""外壳的后台、用 Electron 的命令行无界面运行（headless.choose_engine）里没有 Qt：谁 `import PySide6` 当场报错，走各处现成的「没装」那条路。"""
import importlib.abc
import sys

from .. import loop_plain


def install():
    """最先叫，在任何人导入 `src.loop` 之前。"""
    if "src.loop" in sys.modules and not sys.modules["src.loop"].PLAIN:
        raise RuntimeError("来晚了：已经有人用上 Qt 的界面线程了")
    loop_plain.chosen = True
    sys.meta_path.insert(0, _NoQt())


class _NoQt(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in ("PySide6", "shiboken6"):
            raise ImportError(f"这个进程里没有 Qt（{name}）")
