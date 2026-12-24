"""界面画在外壳里时，还没换成网页的 Qt 弹窗谁也看不见：**一律当取消**，不等、不卡住，更不能当成同意。

走 `dialogs` 的便捷函数、`context_menus.make_menu`、`QFileDialog` 静态函数的已经换掉（web_popups、shell_files），到不了这里；
这是最后一道，兜着没换的和以后新加的。

两层：
- 会停下来等人的 `QDialog.exec` 直接换掉，当场按「取消」返回，不进嵌套事件循环。
- 其余的顶层窗口一露出来，`_Closer` 就关掉。选文件和菜单走这一层：`QMenu.exec` 换不掉（PySide 里它又是静态方法又是普通方法，
  从对象上取到的总是原来那个，实测），事件循环一转起来就轮到关它，等于什么都没选。

每拦一次都记日志、告诉外壳说一声，用户才知道为什么点了没反应。拦下的是哪些、各自会怎样，清单在 web-ui.md「外壳」。
"""
from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMenu, QWidget

from ..paths import logger

_was = {}


def _named(dlg) -> str:
    title = getattr(dlg, "title_label", None)
    return dlg.windowTitle() or (title.text() if title is not None and hasattr(title, "text") else "") or type(dlg).__name__


class _Closer(QObject):
    def __init__(self, window, say):
        super().__init__(window)
        self._window, self._say = window, say

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj is not self._window and obj.isWindow():
            self._say("菜单" if isinstance(obj, QMenu) else "选文件" if isinstance(obj, QFileDialog) else _named(obj))
            QTimer.singleShot(0, obj, obj.reject if isinstance(obj, QDialog) else obj.close)
        return False


def install(window, on_blocked):
    """window 是主窗口；拦下一个就叫 on_blocked(它叫什么)。"""
    def say(name):
        logger.warning(f"外壳里还没有这个界面，按取消处理：{name}")
        on_blocked(name)

    def cancel(dlg, *_args):
        say(_named(dlg))
        dlg.reject()                             # 各个弹窗自己的取消：结果写成取消那一项
        return QDialog.DialogCode.Rejected.value

    for name in ("exec", "exec_", "open"):
        _was.setdefault(name, QDialog.__dict__.get(name))
        setattr(QDialog, name, cancel)
    closer = _Closer(window, say)
    QApplication.instance().installEventFilter(closer)
    return closer


def uninstall():
    """放回去（测试用）。"""
    for name, old in _was.items():
        if old is None:
            delattr(QDialog, name)
        else:
            setattr(QDialog, name, old)
    _was.clear()
