"""界面线程：投递、定时器、信号、嵌套等待。名字和用法照 Qt 的来（界面原来是 Qt 做的，2026-12-25 去掉了）。

规矩：
- 只有一条界面线程。别的线程发的信号、`post` 的活都排队，在界面线程里按先后做；界面线程自己发的信号当场叫。
- `EventLoop().exec()` 能套着等，等的时候别的照做；里面的没停，外面的也回不来。**退出时从里到外全放开**，之后再等的当场返回。
- 主人没了（`deleteLater`），它的定时器、连到它方法上的信号、替它安排的活都不再叫。
- 某一件出了错只记下来，不影响后面的。
- 别的线程发的信号，**连的是什么都到界面线程里叫**。
- 没有「哪个线程销毁对象」的讲究：这里没有 C++ 对象，垃圾回收在哪个线程都行。
"""
import heapq
import itertools
import sys
import threading
import time
import weakref
from collections import deque

from .paths import logger

QUEUED = "queued"                # connect 的第二个参数：同一个线程发的也排队


# ── 等：有活来了马上醒，定时器准到一毫秒左右 ──

class _Bell:
    """Windows 上普通的限时等待一格约 16 毫秒，流式显示会一顿一顿的：用高精度的等待定时器。"""

    def __init__(self):
        self._cond, self._rung = threading.Condition(), False
        self._k = None
        if sys.platform == "win32":
            import ctypes
            k = ctypes.WinDLL("kernel32")
            for f in (k.CreateEventW, k.CreateWaitableTimerExW):
                f.restype = ctypes.c_void_p
            k.CreateWaitableTimerExW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
            k.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
            k.SetEvent.argtypes = [ctypes.c_void_p]
            k.SetWaitableTimer.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64), ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
            k.WaitForMultipleObjects.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.c_uint32]
            event, timer = k.CreateEventW(None, 0, 0, None), k.CreateWaitableTimerExW(None, None, 0x2, 0x1F0003)       # 0x2：高精度
            if event and timer:
                self._k, self._event, self._timer = k, event, timer
                self._both, self._due = (ctypes.c_void_p * 2)(event, timer), ctypes.c_int64()
                self._ref = ctypes.byref(self._due)

    def ring(self):
        if self._k is not None:
            self._k.SetEvent(self._event)
            return
        with self._cond:
            self._rung = True
            self._cond.notify()

    def wait(self, secs):
        """最多等 secs 秒；None 一直等。中间响过铃马上回来。"""
        if self._k is None:
            with self._cond:
                if not self._rung:
                    self._cond.wait(secs)
                self._rung = False
            return
        if secs is None:
            while self._k.WaitForMultipleObjects(1, self._both, 0, 500) == 0x102:        # 隔半秒醒一下：控制台里的 Ctrl+C 才进得来
                pass
        elif secs > 0:
            self._due.value = -max(1, int(secs * 10_000_000))
            self._k.SetWaitableTimer(self._timer, self._ref, 0, None, None, 0)
            self._k.WaitForMultipleObjects(2, self._both, 0, 0xFFFFFFFF)


# ── 界面线程 ──

class Loop:
    """整个进程一个（`loop`）。在哪个线程里 run，哪个就是界面线程；没 run 之前算导入它的那个线程。"""

    def __init__(self):
        self._thread = threading.current_thread()
        self._jobs, self._timers = deque(), []           # 投递的活；(什么时候, 排第几, 定时器的弱引用, 第几次开的)
        self._order = itertools.count()
        self._bell = _Bell()
        self._over = False
        self._code = 0
        self._depth = 0
        self.about_to_quit = []                          # 退出时叫的，先登记的先叫

    def here(self) -> bool:
        return threading.current_thread() is self._thread

    def post(self, job):
        """哪个线程都能叫：排到界面线程里做。"""
        self._jobs.append(job)
        self._bell.ring()

    def run(self) -> int:
        """跑到 quit。返回退出码。"""
        self._thread, self._over = threading.current_thread(), False
        self._spin(lambda: False)
        for job in self.about_to_quit:
            self._do(job)
        return self._code

    def quit(self, code=0):
        """哪个线程都能叫。套着等的从里到外全放开。"""
        self._code, self._over = code, True
        self._bell.ring()

    @property
    def quitting(self) -> bool:
        return self._over

    def _spin(self, done):
        """一直做，直到 done() 或者要退出了。"""
        assert self.here(), "只能在界面线程里等"
        self._depth += 1
        try:
            while not (self._over or done()):
                if not self._turn():
                    self._bell.wait(self._rest())
        finally:
            self._depth -= 1

    def spin_once(self):
        """把手头到了点的都做完就回来（测试、`processEvents` 用）。"""
        for _ in range(1000):
            if not self._turn():
                return

    def _rest(self):
        """离下一个定时器还有多久；没有定时器是 None。"""
        if self._jobs:
            return 0.0
        while self._timers and not self._live(self._timers[0]):
            heapq.heappop(self._timers)
        return max(0.0, self._timers[0][0] - time.monotonic()) if self._timers else None

    @staticmethod
    def _live(armed):
        """这次定时还算数的话返回那个定时器：停过、重新开过、没人要了的都不算。"""
        _at, _n, ref, run = armed
        timer = ref()
        return timer if timer is not None and timer._lives(run) else None

    def _turn(self) -> bool:
        """做一件：投递的和到点的定时器轮着来，谁也饿不死谁。没有可做的返回 False。"""
        now, did = time.monotonic(), False
        if self._timers and self._timers[0][0] <= now:
            armed = heapq.heappop(self._timers)
            timer = self._live(armed)
            if timer is not None:
                timer._fire(armed[3], now)
            did = True
        if self._jobs and not self._over:
            self._do(self._jobs.popleft())
            did = True
        return did

    def _do(self, job, *args):
        try:
            job(*args)
        except Exception:
            logger.exception("界面线程里有一件没做成")

    def _arm(self, at, timer, run):
        heapq.heappush(self._timers, (at, next(self._order), weakref.ref(timer), run))        # 不拉住它：没人拿着的定时器就停了（同 Qt）


loop = Loop()
on_quit, quit_app = loop.about_to_quit.append, loop.quit


class EventLoop:
    """套着等：exec 到有人叫 quit。先叫了 quit 再 exec 的话照样等（和 Qt 一样）；要退出了当场返回。"""

    def __init__(self, _parent=None):
        self._done = False

    def exec(self):
        self._done = False
        loop._spin(lambda: self._done)

    def quit(self):
        self._done = True
        loop._bell.ring()


# ── 对象、信号 ──

class Object:
    """有主人、能没了的东西。主人没了，它跟着没。"""

    def __init__(self, parent=None):
        self._kids, self._parent, self._gone = [], None, False
        self.setParent(parent)

    def parent(self):
        return self._parent

    def setParent(self, parent):
        if self._parent is not None and self in self._parent._kids:
            self._parent._kids.remove(self)
        self._parent = parent if isinstance(parent, Object) else None
        if self._parent is not None:
            self._parent._kids.append(self)

    def deleteLater(self):
        """这一轮做完再没：正在用它的那段代码先跑完。"""
        loop.post(self._end)

    def _end(self):
        if getattr(self, "_gone", True):
            return
        self._gone = True
        for kid in list(self._kids):
            kid._end()
        self.setParent(None)


def alive(thing) -> bool:
    return not getattr(thing, "_gone", False)


class _Slot:
    """连上的一个。连到 Object 的方法上不拉住它：它没人要了就跟着没（同 Qt）。"""

    def __init__(self, fn, queued):
        self.queued, self._fn = queued, fn
        owner = getattr(fn, "__self__", None)
        self._owner = weakref.ref(owner) if isinstance(owner, Object) else None
        if self._owner is not None:
            self._fn = fn.__func__

    def same(self, fn) -> bool:
        owner = self._owner() if self._owner is not None else None
        return (fn.__func__ is self._fn and fn.__self__ is owner) if owner is not None and hasattr(fn, "__func__") else self._owner is None and fn == self._fn

    def target(self):
        """要叫的；主人没了是 None。"""
        if self._owner is None:
            return self._fn
        owner = self._owner()
        return self._fn.__get__(owner) if owner is not None and alive(owner) else None


class _Bound:
    """某个对象身上的一个信号。"""

    def __init__(self, count):
        self._count, self._slots, self._lock = count, [], threading.Lock()

    def connect(self, slot, how=None):
        target = slot.emit if isinstance(slot, _Bound) else slot
        with self._lock:
            self._slots.append(_Slot(target, how == QUEUED))

    def disconnect(self, slot=None):
        """不给就全断开。没连过的不算错（同 PySide：只警告一句）。"""
        with self._lock:
            self._slots[:] = [s for s in self._slots if slot is not None and not s.same(slot)]

    def emit(self, *args):
        if len(args) != self._count:
            raise TypeError(f"这个信号带 {self._count} 样，给了 {len(args)} 样")
        with self._lock:
            slots = list(self._slots)
        here = loop.here()
        for s in slots:
            if s.target() is None:
                with self._lock:
                    if s in self._slots:
                        self._slots.remove(s)
            elif here and not s.queued:
                self._call(s, args)
            else:
                loop.post(lambda s=s: self._call(s, args))

    def _call(self, s, args):
        fn = s.target()                  # 排队的这会儿可能没了、断开了
        if fn is None or s not in self._slots:
            return
        try:
            fn(*(args if _takes(fn, len(args)) else ()))
        except Exception:
            logger.exception("信号的接收方出错了")


def _takes(fn, n) -> bool:
    """接收方收得下几样：Qt 允许少收，常见的是连到一样都不收的方法上。"""
    if n == 0:
        return True
    import inspect
    try:
        inspect.signature(fn).bind(*[None] * n)
        return True
    except TypeError:
        return False
    except ValueError:
        return True


class Signal:
    """写在类里：`made = Signal(int, str)`。每个对象各有一份。"""

    def __init__(self, *types):
        self._count = len(types)

    def __set_name__(self, _owner, name):
        self._name = "_signal_" + name

    def __get__(self, obj, _owner=None):
        if obj is None:
            return self
        got = obj.__dict__.get(self._name)
        if got is None:
            got = obj.__dict__.setdefault(self._name, _Bound(self._count))
        return got


class _TimerStatic:
    """`Timer.singleShot(毫秒, [主人,] 做什么)` 和 `Timer(singleShot=True)` 同名（Qt 里也是）：在类上取是前一个。"""

    def __get__(self, _obj, _owner=None):
        return _single_shot


_pending = set()


def _single_shot(ms, *rest):
    owner, job = rest if len(rest) == 2 else (None, rest[0])
    if owner is None and isinstance(getattr(job, "__self__", None), Object):
        owner = job.__self__
    timer = Timer(singleShot=True)
    _pending.add(timer)                  # 没人拿着它：到点之前放在这里

    def go():
        _pending.discard(timer)
        if owner is None or alive(owner):
            job()
    timer.timeout.connect(go)
    timer.start(ms)


class Timer(Object):
    timeout = Signal()
    singleShot = _TimerStatic()

    def __init__(self, parent=None, *, singleShot=False, interval=0):
        super().__init__(parent)
        self._ms, self._once, self._run, self._on = max(0, int(interval)), bool(singleShot), 0, False
        self._due = 0.0

    def start(self, ms=None):
        """开着的重新计时。只能在界面线程里开、停。"""
        assert loop.here(), "定时器只能在界面线程里动"
        if ms is not None:
            self._ms = max(0, int(ms))
        self._run += 1
        self._on = True
        self._due = time.monotonic() + self._ms / 1000
        loop._arm(self._due, self, self._run)

    def stop(self):
        assert loop.here(), "定时器只能在界面线程里动"
        self._run += 1
        self._on = False

    def isActive(self) -> bool:
        return self._on and alive(self)

    def interval(self) -> int:
        return self._ms

    def setInterval(self, ms):
        self._ms = max(0, int(ms))
        if self._on:
            self.start()

    def isSingleShot(self) -> bool:
        return self._once

    def setSingleShot(self, once):
        self._once = bool(once)

    def remainingTime(self) -> int:
        return max(0, round((self._due - time.monotonic()) * 1000)) if self.isActive() else -1

    def _lives(self, run) -> bool:
        return self._on and run == self._run and alive(self)

    def _fire(self, run, now):
        if self._once:
            self._on = False
        else:
            self._due = max(now, self._due + self._ms / 1000)            # 耽误了不补：不会一口气响好几下
            loop._arm(self._due, self, run)
        self.timeout.emit()
