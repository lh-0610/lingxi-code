"""网页版文档预览在 Python 这边的一半。什么时候转、停在哪一页、写什么在 control/doc_view.py（和 Qt 版同一份），页面图由
pdf_tiles.py 按需画；这里发给网页、把点击转回去。藏着的时候不看文件变没变。
"""
import os

from PySide6.QtCore import QTimer

from ..control.doc_view import ZOOM_STEP, DocDesk
from . import doc_preview
from .helpers import open_with_default_app, reveal_in_folder
from .pdf_tiles import PdfTiles
from .web_bodies import WebBody


class WebDoc(WebBody):
    """一份文档的预览。接口取文件面板用到的那几个 DocPreview 方法。"""

    kind = "doc"

    def __init__(self, view, path, changes):
        super().__init__(view)
        self.path = path
        self._changes = changes
        self._desk = DocDesk(path, lambda kind: doc_preview.start(self._desk, kind, self._changes))
        self._pdf = None                 # PdfTiles；没有页面可看是 None
        self.n = 0
        self._place = 0.0                # 顶上露着的是哪儿，同 docGo
        doc_preview._relay().done.connect(self._on_done)
        self._poll = QTimer(self, interval=doc_preview._POLL_MS)
        self._poll.timeout.connect(self._look)
        self._draw()

    # ── 文件变没变 ──

    def showEvent(self, event):
        super().showEvent(event)
        # 一次开好几份时，每份都会露一下再被下一份盖住：等这一轮开完，还露着的那份才转
        QTimer.singleShot(0, self, self._on_shown)

    def _on_shown(self):
        if self.isVisible():
            self._poll.start()
            self._desk.shown()
            self._draw()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._poll.stop()

    def _look(self):
        self._desk.check()
        self._draw()

    def _on_done(self, ticket, kind, result):
        if not self.key:                 # 关掉了：正在转的让它转完进缓存。消息可能早就排在队里，断开信号挡不住
            return
        desk = self._desk
        if kind == "changes":
            if desk.compared(ticket, result):
                self._draw()
            return
        data = desk.converted(ticket, result)
        if data is not None:
            fresh = PdfTiles(data, self)
            page = desk.opened(fresh.total, locked=fresh.locked)
            self._use(fresh if fresh.total else None)
            if not fresh.total:
                fresh.close()
            if page is not None:
                self._go(page)
        self._draw()

    def _use(self, pdf):
        """换上新转出来的这份（None：没有页面可看了）。"""
        if self._pdf is not None:
            self._pdf.close()
        elif pdf is not None:
            self._place = 0.0
        self._pdf = pdf
        self.n += 1
        if pdf is not None:
            pdf.made.connect(lambda tile, src, n=self.n: self._view._send("docTile", self.key, n, tile, src) if n == self.n else None)
        self.tell("docSheets", None if pdf is None else {"n": self.n, "sizes": pdf.sizes()})

    # ── 发给网页 ──

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._draw()

    def _draw(self):
        desk = self._desk
        if desk.made is None and self._pdf is not None:
            self._use(None)
        self.show_rows(desk.rows, {})
        self.tell("docZoom", desk.zoom)
        self.tell("docBar", desk.describe(self.width()))

    def _go(self, page):
        self._desk.page, self._place = page, page - 1.0
        self._view._send("docGo", self.key, page, self._place)

    def restore(self):
        super().restore()
        self._view._send("docGo", self.key, self._desk.page, self._place)

    def close_body(self):
        super().close_body()
        self._poll.stop()
        if self._pdf is not None:
            self._pdf.close()
            self._pdf = None

    # ── 网页报上来的 ──

    def tab(self, changes):
        self._desk.changes_open = changes
        self._desk.compare()
        self._draw()

    def step(self, by):
        if self._desk.has_page(self._desk.page + by):
            self._go(self._desk.page + by)
            self._draw()

    def scale(self, by, scale):
        if self._desk.made is None:
            return
        if by:
            self._desk.zoom_by(ZOOM_STEP ** by, float(scale))
        else:
            self._desk.zoom = None
        self._draw()

    def at(self, page, place):
        if self._desk.has_page(page) and 0 <= place <= self._desk.total:
            self._desk.page, self._place = page, float(place)
            self._draw()

    def want(self, tiles):
        if self._pdf is not None:
            self._pdf.want(tiles)

    def file(self, what):
        if os.path.isfile(self.path):
            (open_with_default_app if what == "open" else reveal_in_folder)(self.path)
        else:
            self._desk.refresh()
            self._draw()
