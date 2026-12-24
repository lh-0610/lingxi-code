"""把一份 PDF 按需画成图，给网页用（web_docs.py）：网页说要哪几块，就画哪几块。真正画的是 pdf_pages.py（PDFium），这里管排队。

对外只有普通数据（test_web_files.py 守着）；QObject 和信号只是为了把结果送回界面线程：

    tiles = PdfTiles(data: bytes, parent)          # 开一份
    tiles.total: int, tiles.locked: bool           # 几页，打不开是 0；是不是设了打开密码
    tiles.sizes() -> [(宽, 高), …]                 # 每页多大，1/72 英寸，float
    tiles.want([{page, wide, high, col, row}, …])  # 现在要这几块（web_protocol.DocTile，都是 int），急的在前；之前要的作废
    tiles.made(那一块, "data:image/png;base64,…")  # 信号：画好一块
    tiles.close()

- **只画要的**：一页切成边长 TILE 个屏幕像素的块，适合宽度时一页就一块，放得很大时只画看得见的那几块——整页画出来的话，
  放到五倍的一页要两百 MB。
- **界面线程不等**：画和压都在一个后台线程，一块接一块（PDFium 本来就不能几个线程同时用）。画的时候不攥着解释器锁。
- **只留最新要的**：又说了一遍要什么，之前要的、还没开始画的就不画了；快速翻过去的页不会一页页补画。
- 出来的只有像素：PDF 里的脚本和链接到不了网页。
"""
import threading
import weakref
from collections import deque

import shiboken6
from PySide6.QtCore import QCoreApplication, QObject, Signal

from .. import pdf_pages
from ..paths import logger

TILE = 1024                      # web/src/panels/pages.ts 按同样的数切
_WANT_MAX, _SIDE_MAX = 200, 200_000      # 网页报上来的数不可信：一次最多要几块、一页最多画多宽多高


class _Relay(QObject):
    """后台线程 → 界面线程。整个进程一个、不销毁：线程手里不攥着预览。"""
    made = Signal(int, str)          # 第几件、图；画不出来是空的


_relay = _thread = None
_jobs, _more = deque(), threading.Condition()       # (第几件, 哪份, 哪一块)；哪一块是 None：把这份关了；整个是 None：该停了
_open = weakref.WeakSet()        # 开着的 PdfTiles
_numbers = iter(range(1, 1 << 62))


def _get_relay() -> _Relay:
    global _relay, _thread
    if _relay is None:
        _relay = _Relay()
        QCoreApplication.instance().aboutToQuit.connect(_stop)
    if _thread is None:
        _thread = threading.Thread(target=_work, args=(_relay,), name="pdf-tiles", daemon=True)
        _thread.start()
    return _relay


def _put(*jobs):
    with _more:
        _jobs.extend(jobs)
        _more.notify()


def _stop():
    """退出前停干净：手上这块画完，开着的都关掉。解释器收尾时线程还在画的话会段错误。"""
    global _thread
    for tiles in list(_open):
        if shiboken6.isValid(tiles):
            tiles.close()
    if _thread is not None:
        _put(None)
        _thread.join(5)
        _thread = None


def _work(relay):
    while True:
        with _more:
            while not _jobs:
                _more.wait()
            job = _jobs.popleft()
        if job is None:
            return
        number, pdf, t = job
        if t is None:
            pdf.close()
            continue
        src = ""
        try:
            x, y = t["col"] * TILE, t["row"] * TILE
            src = pdf_pages.data_url(pdf.draw(t["page"], t["wide"], t["high"], (x, y, min(TILE, t["wide"] - x), min(TILE, t["high"] - y))))
        except Exception:
            logger.exception("页面图没画成")
        relay.made.emit(number, src)


class PdfTiles(QObject):
    """一份打开着的 PDF。画好一块发 made(那一块, 图)。"""

    made = Signal(object, str)

    def __init__(self, data: bytes, parent=None):
        super().__init__(parent)
        self._pdf, self.total, self.locked = None, 0, False
        try:
            self._pdf = pdf_pages.Pdf(data)
            self.total = self._pdf.total
        except pdf_pages.PdfError as e:
            self.locked = e.why == "locked"
        self._asked = {}                 # 第几件 → 哪一块：排着的和正画着的
        self._closed = False
        _get_relay().made.connect(self._made)
        _open.add(self)

    def sizes(self) -> list:
        return self._pdf.sizes() if self._pdf is not None else []

    def _drop(self):
        """排着、还没开始画的不要了。"""
        with _more:
            mine = [j for j in _jobs if j is not None and j[0] in self._asked]
            for j in mine:
                _jobs.remove(j)
        for number, _pdf, _tile in mine:
            del self._asked[number]

    def want(self, tiles: list):
        """现在要这几块，急的在前。正画着的画完，其余换成这一批。"""
        if self._closed:
            return
        self._drop()
        jobs = [(next(_numbers), self._pdf, t) for t in tiles[:_WANT_MAX] if self._sane(t) and t not in self._asked.values()]
        self._asked.update((number, t) for number, _pdf, t in jobs)
        _put(*jobs)

    def _sane(self, t) -> bool:
        return (1 <= t["page"] <= self.total and 0 < t["wide"] <= _SIDE_MAX and 0 < t["high"] <= _SIDE_MAX
                and 0 <= t["col"] * TILE < t["wide"] and 0 <= t["row"] * TILE < t["high"])

    def _made(self, number, src):
        t = self._asked.pop(number, None)        # 没有：别的文档的
        if t is not None and src:
            self.made.emit(t, src)

    def close(self):
        """用完了。PDF 由后台线程关：它可能正画着这一份。"""
        if self._closed:
            return
        self._closed = True
        _open.discard(self)
        self._drop()
        self._asked.clear()
        _get_relay().made.disconnect(self._made)
        if self._pdf is not None:
            _put((0, self._pdf, None))
            self._pdf = None
        self.deleteLater()
