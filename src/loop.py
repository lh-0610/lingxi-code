"""界面线程用哪一套：Qt 的，还是自己的（loop_plain.py）。网页那半（ui/web_*.py、shell_*.py）只从这里拿定时器、信号、嵌套等待，
两边都能跑；Qt 版界面删掉以后，这个文件和 Qt 那一支一起删。

默认是 Qt 的（就是 PySide6 那几个类本身，行为一点没变）。要用自己的，在任何人导入本模块之前 `loop_plain.chosen = True`。
"""
from . import loop_plain

PLAIN = getattr(loop_plain, "chosen", False)

if PLAIN:
    from .loop_plain import QUEUED, EventLoop, Object, Signal, Timer, alive, loop

    on_quit, quit_app = loop.about_to_quit.append, loop.quit
else:
    import shiboken6
    from PySide6.QtCore import QCoreApplication as _App
    from PySide6.QtCore import QEventLoop as EventLoop
    from PySide6.QtCore import QObject as Object
    from PySide6.QtCore import Qt as _Qt
    from PySide6.QtCore import QTimer as Timer
    from PySide6.QtCore import Signal

    QUEUED = _Qt.ConnectionType.QueuedConnection
    alive = shiboken6.isValid

    def on_quit(job):
        """退出时叫一声，先登记的先叫。"""
        if _App.instance() is not None:
            _App.instance().aboutToQuit.connect(job)

    def quit_app():
        _App.quit()

__all__ = ["PLAIN", "QUEUED", "EventLoop", "Object", "Signal", "Timer", "alive", "on_quit", "quit_app"]
