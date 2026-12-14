"""垃圾回收只在主线程做（src/ui/main_thread_gc.py）。

复现那次闪退的成因：主线程丢掉一个卷在循环引用里的 Qt 对象，后台线程接着大量分配对象——
自动回收在后台线程里触发，那个 Qt 对象就在后台线程被销毁（主线程这时可能正拿它画界面，
2026-11-30 第五次复测实测崩在这里）。装上之后，后台线程分配多少都不回收，循环垃圾等主线程的
定时器来回收，在主线程销毁。
"""
import gc
import threading

import pytest
from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QApplication

from src.ui import main_thread_gc


class _Holder:
    """普通 Python 对象的循环（实际里是闭包、lambda、互相持有的对象）攥着一个 Qt 对象。
    循环一被回收，Qt 对象跟着销毁——在回收发生的那个线程。"""

    def __init__(self, record):
        self.me = self
        self.q = QObject()
        self.q.destroyed.connect(lambda *_: record.append(threading.current_thread().name),
                                 Qt.ConnectionType.DirectConnection)


@pytest.fixture()
def gc_state():
    """测试里改了全局的垃圾回收开关和阈值，跑完原样还回去（别的测试还要用）。"""
    qapp = QApplication.instance() or QApplication([])
    was_enabled, threshold = gc.isenabled(), gc.get_threshold()
    gc.set_threshold(100, *threshold[1:])
    yield qapp
    if main_thread_gc._installed is not None:
        main_thread_gc._installed.timer.stop()
        main_thread_gc._installed = None
    gc.set_threshold(*threshold)
    (gc.enable if was_enabled else gc.disable)()
    gc.collect()


def _drop_one(record, pause=True):
    """造一个卷在循环里的 Qt 对象再放手。造的时候先停自动回收：不然它可能正好赶上一次回收，
    被挪进老年代，新生代回收就够不着了（3.14 的增量回收），复现就不稳。"""
    if pause:
        gc.disable()
    obj = _Holder(record)
    del obj                                  # 主线程放手：靠引用计数放不掉，只能等循环回收
    assert record == []


def _churn_in_a_worker():
    def churn():
        junk = []
        for i in range(20000):              # 远超阈值：开着自动回收的话一定会在这里触发
            junk.append([i])
        del junk

    t = threading.Thread(target=churn, name="worker")
    t.start()
    t.join()


def test_a_collection_in_a_worker_destroys_the_qt_object_there(gc_state):
    """对照：回收在哪个线程跑，循环里攥着的 Qt 对象就在哪个线程被销毁——后台线程回收时主线程
    正拿它画界面，就是那次闪退。（自动回收什么时候在后台线程触发受 3.14 增量回收的时机影响，
    这里直接在后台线程回收一次，结果是确定的）"""
    record = []
    _drop_one(record)
    t = threading.Thread(target=lambda: gc.collect(0), name="worker")
    t.start()
    t.join()
    assert record == ["worker"], record


def test_with_it_only_the_main_thread_destroys_it(gc_state):
    qapp = gc_state
    gc.enable()
    guard = main_thread_gc.install(qapp)
    assert main_thread_gc.install(qapp) is guard, "装一次"
    assert not gc.isenabled(), "自动回收关掉"
    record = []
    _drop_one(record, pause=False)           # 自动回收是装的时候关的，这里不再替它关
    assert guard.timer.isActive() and guard.timer.thread() is qapp.thread()

    _churn_in_a_worker()
    assert record == [], "后台线程分配多少都不回收"
    keep = [[i] for i in range(gc.get_threshold()[0] + 50)]   # 主线程这边新生代涨过阈值
    guard.check()                            # 主线程定时器到点
    assert record == ["MainThread"], record
    del keep


def test_old_garbage_is_collected_by_the_periodic_full_collection(gc_state, monkeypatch):
    """活过一阵才变成垃圾的（界面控件多半是）在老年代里，新生代回收够不着：
    每 FULL_EVERY_S 在主线程完整回收一次。"""
    guard = main_thread_gc.install(gc_state)
    record = []
    gc.disable()
    obj = _Holder(record)
    gc.collect(0)                            # 活过一次新生代回收 → 进了老年代
    del obj
    keep = [[i] for i in range(gc.get_threshold()[0] + 50)]
    guard.check()                            # 只做新生代回收：够不着它
    assert record == []
    monkeypatch.setattr(main_thread_gc.time, "monotonic",
                        lambda: guard._last_full + main_thread_gc.FULL_EVERY_S + 1)
    guard.check()
    assert record == ["MainThread"], record
    del keep


def test_check_collects_young_only_over_threshold_and_fully_on_schedule(gc_state, monkeypatch):
    guard = main_thread_gc.install(gc_state)
    calls = []
    monkeypatch.setattr(main_thread_gc.gc, "collect", lambda gen=2: calls.append(gen) or 0)
    monkeypatch.setattr(main_thread_gc.gc, "get_count", lambda: (50, 0, 0))
    guard.check()
    assert calls == []
    monkeypatch.setattr(main_thread_gc.gc, "get_count", lambda: (101, 0, 0))
    guard.check()
    assert calls == [0], "新生代：collect(0)，不用 collect(1)（3.14 里它不回收新生代）"
    start = guard._last_full
    # 多走一点：(start + 120) - start 在浮点里不一定等于 120（start 大时会是 119.99999999999999），
    # 正好卡在 120 上的话 CI 机器开机久、monotonic 读数大就判成"还没到"（CI 上实测挂过）
    later = start + main_thread_gc.FULL_EVERY_S + 0.5
    monkeypatch.setattr(main_thread_gc.time, "monotonic", lambda: later)
    guard.check()
    assert calls == [0, 2] and guard._last_full == later
    guard.check()
    assert calls == [0, 2, 0], "完整回收之后重新计时"


def test_the_app_installs_it_right_after_creating_qapplication():
    """装在 QApplication 一建好的时候：之后建的界面对象，循环垃圾都只在主线程回收。"""
    import pathlib
    src = (pathlib.Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
    at = src.index("app = QApplication(sys.argv)")
    assert "main_thread_gc.install(app)" in src[at:at + 400]
