"""工具看过的图（截图、读图）在网页里的缩略图，和点开看的大图：后台线程里读、缩小，画好一张补一张。

读一张截图要十几毫秒，带二十几张图的对话以前打开时全在界面线程里等着（实测 0.3 秒）。读图时不攥着解释器锁，界面不受影响。
缩略图画过的留着：再打开不重画。图改过（时间、大小变了）、屏幕缩放换了另算。大图不留，一张好几 MB。
"""
import os
import threading
from collections import OrderedDict, deque
from itertools import count

from PySide6.QtCore import QCoreApplication

from .. import pictures
from ..loop import Object, Signal
from ..paths import logger

_KEEP = 400                      # 最多留多少张，一张几 KB
SIZE = 36, 26                    # 网页里的缩略图多大（.thumb），圆角和边框由样式画


class _Relay(Object):
    """后台线程 → 界面线程。整个进程一个、不销毁：线程手里不攥着界面对象。"""
    made = Signal(int, str)          # 第几件、图；画不出来是空的


_relay = _thread = None
_jobs, _more = deque(), threading.Condition()       # (第几件, 怎么画, 画好了留在哪个名下)；名下是 None：不留；整个是 None：该停了
_made = OrderedDict()
_numbers = count(1)


def relay() -> _Relay:
    global _relay
    if _relay is None:
        _relay = _Relay()
        QCoreApplication.instance().aboutToQuit.connect(stop)
    return _relay


def want(path, dpr) -> tuple:
    """要一张。画过就当场给：(0, 图)，试过画不出来的图是空的；没有就排上：(第几件, "")，画好了从 relay().made 来。"""
    try:
        st = os.stat(path)
    except OSError:
        return 0, ""
    key = (path, st.st_mtime_ns, st.st_size, dpr)
    with _more:
        if key in _made:
            _made.move_to_end(key)
            return 0, _made[key]
    return _put(lambda: pictures.url(pictures.cover(path, *(round(n * dpr) for n in SIZE))), key), ""


def enlarge(source, width, height) -> int:
    """要一张大图，缩成 width × height 个屏幕像素（比例由叫的人算好），不放大。source 见 pictures.py。返回第几件，画好了从 relay().made 来，打不开是空的。"""
    return _put(lambda: _big(source, width, height), None)


def _put(make, key) -> int:
    global _thread
    with _more:
        number = next(_numbers)
        _jobs.append((number, make, key))
        _more.notify()
    relay()
    if _thread is None:
        _thread = threading.Thread(target=_work, name="web-thumbs", daemon=True)
        _thread.start()
    return number


def forget(numbers):
    """这几件不要了（换了会话）。正画着的那张画完照样留着。"""
    gone = set(numbers)
    with _more:
        kept = [j for j in _jobs if j is None or j[0] not in gone]
        _jobs.clear()
        _jobs.extend(kept)


def stop():
    """退出前停干净：解释器收尾时线程还在画的话会段错误（同 pdf_tiles）。"""
    global _thread
    with _more:
        _jobs.clear()
        _jobs.append(None)
        _more.notify()
    if _thread is not None:
        _thread.join(5)
        _thread = None
    _jobs.clear()


def _big(source, width, height) -> str:
    return pictures.as_it_is(source, width, height) or pictures.url(pictures.shrink(source, width, height))


def _work():
    while True:
        with _more:
            while not _jobs:
                _more.wait()
            job = _jobs.pop()            # 后来的先画：打开时停在最后面，先看见的是最后几张
        if job is None:
            return
        number, make, key = job
        del job
        src = ""
        try:
            src = make()
        except Exception:
            logger.exception("图没画成")
        del make
        if key is not None:
            with _more:
                _made[key] = src
                while len(_made) > _KEEP:
                    _made.popitem(last=False)
        _relay.made.emit(number, src)
