"""把一份 PDF 按需画成图，给网页用（web_docs.py）：网页说要哪几块，就画哪几块。

**网页版预览只有这个文件认得 QtPdf**，以后整个换成别的 PDF 库时只换它。对外只有普通数据，QImage、QSize、QPdfDocument 不出这个文件
（test_web_files.py 守着）：

    tiles = PdfTiles(data: bytes, parent)          # 开一份
    tiles.total: int, tiles.locked: bool           # 几页，打不开是 0；是不是设了打开密码
    tiles.sizes() -> [(宽, 高), …]                 # 每页多大，1/72 英寸，float
    tiles.want([{page, wide, high, col, row}, …])  # 现在要这几块（web_protocol.DocTile，都是 int），急的在前；之前要的作废
    tiles.made(那一块, "data:image/png;base64,…")  # 信号：画好一块
    tiles.close()

- **只画要的**：一页切成边长 TILE 个屏幕像素的块，适合宽度时一页就一块，放得很大时只画看得见的那几块——整页画出来的话，
  放到五倍的一页要两百 MB。
- **界面线程不等**：画在 Qt 自己的渲染线程（QPdfPageRenderer，界面线程每次停不到 2 毫秒；在 Python 线程里直接调
  QPdfDocument.render 会攥着解释器锁，实测最长停 67 毫秒），压成 PNG 在另一个后台线程。
- **只留最新要的**：又说了一遍要什么，之前要的、还没开始画的就不画了；快速翻过去的页不会一页页补画。
- 出来的只有像素：PDF 里的脚本和链接到不了网页。
"""
import base64
import queue
import threading
import weakref

import shiboken6
from PySide6.QtCore import QBuffer, QByteArray, QCoreApplication, QIODevice, QObject, QRect, QSize, Signal
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPdf import QPdfDocument, QPdfDocumentRenderOptions, QPdfPageRenderer

from ..paths import logger

TILE = 1024                      # web/src/panels/pages.ts 按同样的数切
_AT_ONCE = 3                     # 同时画着、压着的最多几块
_PNG_MAX = 2 * 1024 * 1024       # 满页照片的那种压不小，改存 JPEG
_WANT_MAX, _SIDE_MAX = 200, 200_000      # 网页报上来的数不可信：一次最多要几块、一页最多画多宽多高


class _Press(QObject):
    """压图线程 → 界面线程。整个进程一个、不销毁：线程手里不攥着预览。"""
    done = Signal(int, str)


_press = _thread = None
_jobs = queue.SimpleQueue()
_open = weakref.WeakSet()        # 开着的 PdfTiles
_numbers = iter(range(1, 1 << 62))


def _get_press() -> _Press:
    global _press, _thread
    if _press is None:
        _press = _Press()
        QCoreApplication.instance().aboutToQuit.connect(_stop)
    if _thread is None:
        _thread = threading.Thread(target=_press_all, args=(_press,), name="pdf-tiles", daemon=True)
        _thread.start()
    return _press


def _stop():
    """退出前停干净：解释器收尾时渲染线程、压图线程还在跑的话会段错误（实测，正画着 PDF 时退出，还拖了八秒）。"""
    global _thread
    for tiles in list(_open):
        if shiboken6.isValid(tiles):
            tiles.close()
    if _thread is not None:
        _jobs.put(None)
        _thread.join(5)
        _thread = None


def _press_all(press):
    while (job := _jobs.get()) is not None:
        number, image = job
        del job
        try:
            src = _pack(image)
        except Exception:
            logger.exception("页面图没压成")
            src = ""
        del image
        press.done.emit(number, src)


def _pack(image) -> str:
    sheet = QImage(image.size(), QImage.Format.Format_RGB32)       # PDF 没画底色的地方是透明的，垫上白纸
    sheet.fill(0xFFFFFFFF)
    painter = QPainter(sheet)
    painter.drawImage(0, 0, image)
    painter.end()
    for mime, fmt, quality in (("png", "PNG", 80), ("jpeg", "JPEG", 90)):          # PNG 的 80 是压得快，不是画质
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        sheet.save(buf, fmt, quality)
        buf.close()
        if data.size() <= _PNG_MAX:
            break
    return f"data:image/{mime};base64,{base64.b64encode(data.data()).decode('ascii')}"


class PdfTiles(QObject):
    """一份打开着的 PDF。画好一块发 made(那一块, 图)。"""

    made = Signal(object, str)

    def __init__(self, data: bytes, parent=None):
        super().__init__(parent)
        self._doc, self._buffer = QPdfDocument(self), QBuffer(self)          # 文档读着这块内存，要一直留着
        self._buffer.setData(QByteArray(data))
        self._buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        self._doc.load(self._buffer)
        ready = self._doc.status() == QPdfDocument.Status.Ready
        self.total = self._doc.pageCount() if ready else 0
        self.locked = not ready and self._doc.error() == QPdfDocument.Error.IncorrectPassword
        self._renderer = None
        self._wanted = []                # 还没开始画的
        self._drawing, self._pressing = {}, {}          # 编号 → 那一块
        self._closed = False
        _get_press().done.connect(self._pressed)
        _open.add(self)

    def sizes(self) -> list:
        pages = [self._doc.pagePointSize(i) for i in range(self.total)]
        return [(float(s.width()), float(s.height())) for s in pages]

    def want(self, tiles: list):
        """现在要这几块，急的在前。正画着的画完，其余换成这一批。"""
        if self._closed:
            return
        going = [*self._drawing.values(), *self._pressing.values()]
        self._wanted = [t for t in tiles[:_WANT_MAX] if self._sane(t) and t not in going]
        self._next()

    def _sane(self, t) -> bool:
        return (1 <= t["page"] <= self.total and 0 < t["wide"] <= _SIDE_MAX and 0 < t["high"] <= _SIDE_MAX
                and 0 <= t["col"] * TILE < t["wide"] and 0 <= t["row"] * TILE < t["high"])

    def _next(self):
        while self._wanted and len(self._drawing) + len(self._pressing) < _AT_ONCE:
            t = self._wanted.pop(0)
            if self._renderer is None:
                self._renderer = QPdfPageRenderer(self)
                self._renderer.setRenderMode(QPdfPageRenderer.RenderMode.MultiThreaded)
                self._renderer.setDocument(self._doc)
                self._renderer.pageRendered.connect(self._drawn)
            x, y = t["col"] * TILE, t["row"] * TILE
            size = QSize(min(TILE, t["wide"] - x), min(TILE, t["high"] - y))
            options = QPdfDocumentRenderOptions()
            options.setScaledSize(QSize(t["wide"], t["high"]))
            options.setScaledClipRect(QRect(x, y, size.width(), size.height()))
            number = self._renderer.requestPage(t["page"] - 1, size, options)
            if number:
                self._drawing[number] = t

    def _drawn(self, _page, _size, image, _options, number):
        t = self._drawing.pop(number, None)
        if t is not None and not image.isNull():
            mine = next(_numbers)
            self._pressing[mine] = t
            _jobs.put((mine, image))
        self._next()

    def _pressed(self, number, src):
        t = self._pressing.pop(number, None)
        if t is None:                    # 别的文档的
            return
        if src:
            self.made.emit(t, src)
        self._next()

    def close(self):
        """用完了：先停渲染线程，再放掉 PDF。"""
        if self._closed:
            return
        self._closed = True
        _open.discard(self)
        self._wanted.clear()
        self._drawing.clear()
        self._pressing.clear()
        _get_press().done.disconnect(self._pressed)
        if self._renderer is not None:
            shiboken6.delete(self._renderer)
            self._renderer = None
        self._doc.close()
        self.deleteLater()
