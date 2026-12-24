"""界面线程的两套实现（src/loop.py：Qt 的；src/loop_plain.py：自己的）行为一样：同一套用例两边都跑。

「不带 Qt」的意思是换了循环、规矩一条不变：先后次序、停了就不再叫、主人没了就不再叫、套着等一定回得来。
"""
import gc
import os
import subprocess
import sys
import threading
import time
import types

import pytest

from src import loop as qt_side
from src import loop_plain as plain_side

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(params=["qt", "plain"])
def L(request):
    """一套实现，外加 pump(到什么为止, 最多几毫秒)。"""
    if request.param == "qt":
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication(["x", "-platform", "offscreen"])
        side = qt_side
        assert not side.PLAIN
    else:
        app, side = None, plain_side
        side.loop._over = False

    def pump(until, ms=3000):
        inner, tick, late = side.EventLoop(), side.Timer(), side.Timer()
        late.setSingleShot(True)
        late.start(ms)
        tick.timeout.connect(lambda: inner.quit() if until() or not late.isActive() else None)
        tick.start(1)
        inner.exec()
        tick.stop()
        assert until(), "等不到"
    yield types.SimpleNamespace(name=request.param, pump=pump, app=app, Object=side.Object, Signal=side.Signal, Timer=side.Timer, EventLoop=side.EventLoop, QUEUED=side.QUEUED,
                                alive=side.alive)


def sender(L):
    class Sender(L.Object):
        made = L.Signal(int, str)
        done = L.Signal()
    return Sender()


# ── 信号 ──

def test_a_signal_from_the_same_thread_arrives_at_once(L):
    s, got = sender(L), []
    s.made.connect(lambda *a: got.append(a))
    s.made.connect(lambda *a: got.append("第二个"))
    s.made.emit(1, "甲")
    assert got == [(1, "甲"), "第二个"]


def test_a_queued_one_waits_its_turn(L):
    s, got = sender(L), []
    s.done.connect(lambda: got.append("排队"), L.QUEUED)
    s.done.emit()
    got.append("先")
    L.pump(lambda: len(got) == 2)
    assert got == ["先", "排队"]


def test_one_from_another_thread_arrives_in_the_interface_thread_in_order(L):
    class Here(L.Object):
        def take(self, n, _text):
            got.append((n, threading.current_thread() is threading.main_thread()))
    s, got, here = sender(L), [], Here()
    s.made.connect(here.take)
    t = threading.Thread(target=lambda: [s.made.emit(i, "") for i in range(50)])
    t.start()
    t.join()
    assert got == [], "界面线程还没转"
    L.pump(lambda: len(got) == 50)
    assert got == [(i, True) for i in range(50)]


def test_disconnecting(L):
    s, got = sender(L), []
    def one(*_a): got.append(1)
    def two(*_a): got.append(2)
    s.made.connect(one)
    s.made.connect(two)
    s.made.disconnect(one)
    s.made.emit(0, "")
    s.made.disconnect()
    s.made.emit(0, "")
    assert got == [2]
    s.made.connect(two)
    s.made.disconnect(one)                       # 没连过的：不算错，也不碰别的
    s.made.emit(0, "")
    assert got == [2, 2]


def test_a_receiver_that_is_gone_is_not_called(L):
    class Here(L.Object):
        def take(self):
            got.append(1)
    s, got, here = sender(L), [], Here()
    s.done.connect(here.take)
    s.done.emit()
    assert got == [1]
    here.deleteLater()
    if L.app is not None:
        from PySide6.QtCore import QEvent
        L.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    else:
        L.pump(lambda: not L.alive(here))
    assert not L.alive(here)
    s.done.emit()
    other = Here()
    s.done.connect(other.take)
    del other
    gc.collect()
    s.done.emit()
    assert got == [1], "没人要了的接收方也不拉住它"


def test_a_receiver_may_take_less_than_is_sent(L):
    class Here(L.Object):
        def none(self):
            got.append("没要")
    s, got, here = sender(L), [], Here()
    s.made.connect(here.none)
    s.made.emit(1, "x")
    assert got == ["没要"]


def test_one_that_breaks_does_not_stop_the_others(L, capfd):
    def bad():
        raise ValueError("坏了")
    s, got = sender(L), []
    s.done.connect(bad)
    s.done.connect(lambda: got.append(1))
    s.done.emit()
    assert got == [1]


def test_a_signal_connected_to_a_signal(L):
    a, b, got = sender(L), sender(L), []
    a.done.connect(b.done)
    b.done.connect(lambda: got.append(1))
    a.done.emit()
    assert got == [1]


def test_every_object_has_its_own(L):
    a, got = sender(L), []
    b = type(a)()
    a.done.connect(lambda: got.append("a"))
    b.done.connect(lambda: got.append("b"))
    b.done.emit()
    assert got == ["b"]


# ── 定时器 ──

def test_timers_in_the_order_they_are_due(L):
    got = []
    for ms in (30, 5, 0, 15):
        L.Timer.singleShot(ms, lambda ms=ms: got.append(ms))
    assert got == []
    L.pump(lambda: len(got) == 4)
    assert got == [0, 5, 15, 30]


def test_a_repeating_one_until_it_is_stopped(L):
    t, got = L.Timer(interval=5), []
    t.timeout.connect(lambda: got.append(1))
    assert not t.isActive()
    t.start()
    L.pump(lambda: len(got) >= 4)
    t.stop()
    n = len(got)
    later = []
    L.Timer.singleShot(40, lambda: later.append(1))
    L.pump(lambda: later)
    assert len(got) == n and not t.isActive()


def test_starting_again_starts_over(L):
    t, got, t0 = L.Timer(singleShot=True, interval=60), [], time.monotonic()
    t.timeout.connect(lambda: got.append(time.monotonic() - t0))
    t.start()
    L.Timer.singleShot(40, t.start)
    L.pump(lambda: got)
    assert 0.09 <= got[0] < 0.4 and len(got) == 1 and not t.isActive()
    t.start(5)
    assert t.interval() == 5 and t.isActive()
    L.pump(lambda: len(got) == 2)


def test_stopped_while_already_due(L):
    """到点了还没轮到它，这时停掉：不能再叫。"""
    t, got = L.Timer(singleShot=True), []
    t.timeout.connect(lambda: got.append(1))
    t.start(5)
    time.sleep(0.03)
    t.stop()
    done = []
    L.Timer.singleShot(20, lambda: done.append(1))
    L.pump(lambda: done)
    assert got == []


def test_a_single_shot_whose_owner_is_gone(L):
    owner, got, done = L.Object(), [], []
    L.Timer.singleShot(20, owner, lambda: got.append(1))
    owner.deleteLater()
    L.Timer.singleShot(60, lambda: done.append(1))
    L.pump(lambda: done)
    assert got == []


def test_a_timer_nobody_holds_stops(L):
    got, done = [], []
    t = L.Timer(interval=5)
    t.timeout.connect(lambda: got.append(1))
    t.start()
    del t
    gc.collect()
    L.Timer.singleShot(40, lambda: done.append(1))
    L.pump(lambda: done)
    assert got == []


def test_a_timer_goes_with_its_parent(L):
    owner, got, done = L.Object(), [], []
    t = L.Timer(owner, interval=5)
    t.timeout.connect(lambda: got.append(1))
    t.start()
    L.pump(lambda: got)
    owner.deleteLater()
    L.Timer.singleShot(30, lambda: (got.clear(), done.append(1)))
    L.pump(lambda: done)
    done.clear()
    L.Timer.singleShot(30, lambda: done.append(1))
    L.pump(lambda: done)
    assert got == [] and not L.alive(t)


def test_a_long_job_does_not_make_it_ring_many_times(L):
    t, got = L.Timer(interval=5), []
    t.timeout.connect(lambda: got.append(1))
    t.start()
    L.Timer.singleShot(1, lambda: time.sleep(0.12))
    done = []
    L.Timer.singleShot(60, lambda: done.append(len(got)))
    L.pump(lambda: done)
    t.stop()
    assert done[0] <= 4, "耽误的二十几下不补"


# ── 套着等 ──

def test_waiting_inside_waiting(L):
    """外面的先叫了停，也要等里面的回来。"""
    said = []

    def outer():
        a = L.EventLoop()

        def inner():
            b = L.EventLoop()
            L.Timer.singleShot(10, a.quit)
            L.Timer.singleShot(40, b.quit)
            b.exec()
            said.append("里面")
        L.Timer.singleShot(0, inner)
        a.exec()
        said.append("外面")
    outer()
    assert said == ["里面", "外面"]


def test_the_rest_goes_on_while_waiting(L):
    s, got, inner = sender(L), [], L.EventLoop()
    s.made.connect(lambda n, _t: got.append(n), L.QUEUED)
    threading.Thread(target=lambda: (s.made.emit(1, ""), time.sleep(0.02), s.made.emit(2, ""))).start()
    L.Timer.singleShot(120, inner.quit)
    inner.exec()
    assert got == [1, 2]


# ── 只有自己那套要测的 ──

def test_it_wakes_quickly():
    """流式显示、动画靠它：别一格十六毫秒。取中位数，机器忙时个别慢不算。"""
    P, gaps = plain_side, []
    P.loop._over = False
    t, inner = P.Timer(interval=5), P.EventLoop()
    last = [time.perf_counter()]

    def tick():
        now = time.perf_counter()
        gaps.append(now - last[0])
        last[0] = now
        if len(gaps) >= 60:
            inner.quit()
    t.timeout.connect(tick)
    t.start()
    inner.exec()
    t.stop()
    assert sorted(gaps)[30] < 0.009, sorted(gaps)[30]


RUN = """
import sys, threading, time
from src import loop_plain
loop_plain.chosen = True
from src import loop
from src.loop_plain import loop as L
assert loop.PLAIN and not any(m.startswith(('PySide6', 'shiboken6')) for m in sys.modules), 'Qt 被带进来了'
said = []
def deep(n):
    inner = loop.EventLoop()
    if n: loop.Timer.singleShot(0, lambda: deep(n - 1))
    else: threading.Timer(0.05, L.quit, (7,)).start()
    inner.exec()
    said.append(n)
L.about_to_quit.append(lambda: said.append('收尾'))
loop.Timer.singleShot(0, lambda: deep(3))
t0 = time.monotonic()
code = L.run()
late = loop.EventLoop(); late.exec(); said.append('退出以后当场回来')
print(code, said, time.monotonic() - t0 < 3)
"""


def test_quitting_lets_go_of_everything_without_qt():
    """起一个干净的进程：不导入 PySide6；套了四层时退出，从里到外全放开。"""
    done = subprocess.run([sys.executable, "-c", RUN], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=60, env=os.environ | {"PYTHONIOENCODING": "utf-8"})
    assert done.stdout.decode("utf-8").strip() == "7 [0, 1, 2, 3, '收尾', '退出以后当场回来'] True", done.stderr[-900:]


def test_many_threads_posting():
    P, got = plain_side, []
    P.loop._over = False
    ts = [threading.Thread(target=lambda k=k: [P.loop.post(lambda i=i: got.append((k, i))) for i in range(500)]) for k in range(8)]
    for t in ts:
        t.start()
    inner, end = P.EventLoop(), P.Timer(interval=2)
    end.timeout.connect(lambda: inner.quit() if len(got) == 4000 else None)
    end.start()
    inner.exec()
    end.stop()
    for k in range(8):
        assert [i for kk, i in got if kk == k] == list(range(500)), "一个线程投的，先后不能乱"
