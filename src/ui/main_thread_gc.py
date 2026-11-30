"""垃圾回收只在主线程做：关掉 Python 的自动回收，主线程定时器手动回收。

Python 的循环垃圾回收在哪个线程碰巧触发就在哪个线程跑。被回收的循环里攥着 Qt 界面对象时，
它会在后台线程里被销毁，而主线程正在用它画界面——访问违例，整个进程直接退出。2026-11-30
第五次簿记复测实测：崩溃日志里后台的流式线程正「Garbage-collecting」，主线程在
message_view._draw_node 里画时间线；11-26 锁屏后那次闪退崩在 pyside6.abi3.dll，异常同为
0xc0000005。这是 PySide / PyQt 的老问题，pyqtgraph 的 GarbageCollector 也是这么处理的。

自动回收一关，后台线程再分配多少都不会触发回收；循环垃圾只在这里（主线程）回收，两档：
- 每 INTERVAL_MS：新生代计数超过阈值就回收新生代（``collect(0)``，实测几乎不花时间）；
- 每 FULL_EVERY_S：完整回收一次（``collect(2)``，实测约 170ms）——活过一阵才变成垃圾的对象
  （界面控件多半是）在老年代里，新生代回收够不着。
不用 ``collect(1)``：3.14 里手动调它既不回收新生代、每次还要几十毫秒，和自动回收的增量步不是一回事（实测）。
"""
import gc
import time

from PySide6.QtCore import QObject, QTimer

INTERVAL_MS = 500
FULL_EVERY_S = 120.0

_installed = None


class MainThreadGC(QObject):
    def __init__(self, parent=None, interval_ms=INTERVAL_MS):
        super().__init__(parent)
        self._last_full = time.monotonic()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.timer.start(interval_ms)

    def check(self):
        now = time.monotonic()
        if now - self._last_full >= FULL_EVERY_S:
            self._last_full = now
            gc.collect(2)
            return
        threshold = gc.get_threshold()[0]
        if threshold and gc.get_count()[0] > threshold:
            gc.collect(0)


def install(app):
    """主线程（QApplication 所在线程）调一次：关自动回收、起定时器。重复调用无副作用。"""
    global _installed
    if _installed is None:
        gc.disable()
        _installed = MainThreadGC(app)
    return _installed
