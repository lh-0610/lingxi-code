"""界面线程用哪一套：Qt 的，还是自己的（loop_plain.py）。网页那半（ui/web_*.py、shell_*.py）只从这里拿定时器、信号、嵌套等待，
两边都能跑；Qt 版界面删掉以后，这个文件和 Qt 那一支一起删。

默认是 Qt 的（就是 PySide6 那几个类本身，行为一点没变）。要用自己的，在任何人导入本模块之前 `loop_plain.chosen = True`。
"""
from . import loop_plain

PLAIN = getattr(loop_plain, "chosen", False)

if PLAIN:
    from .loop_plain import QUEUED, EventLoop, Object, Signal, Timer, alive
else:
    import shiboken6
    from PySide6.QtCore import QEventLoop as EventLoop
    from PySide6.QtCore import QObject as Object
    from PySide6.QtCore import Qt as _Qt
    from PySide6.QtCore import QTimer as Timer
    from PySide6.QtCore import Signal

    QUEUED = _Qt.ConnectionType.QueuedConnection
    alive = shiboken6.isValid

__all__ = ["PLAIN", "QUEUED", "EventLoop", "Object", "Signal", "Timer", "alive"]
