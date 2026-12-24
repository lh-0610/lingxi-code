"""右侧面板里的文档预览：Word / PPT / Excel / PDF 成品的样子，翻页、缩放，另有「改动」看文字对比。

- 页面来自 doc_convert，和模型用 read_image 看的是同一份转换结果：它说「第 2 页」，这里翻到第 2 页就是那一页。
  谁排的版一直写在上面（LibreOffice 排的和用 Office 打开会有出入）。
- 转换在后台线程，界面不等。什么时候转、停在哪一页、放大的上下限、上面写什么在 control/doc_view.py（网页版 web_docs.py
  用同一份），这里画。
- 只能看，不能改。关标签不打断正在转的：转完进缓存，再打开就是现成的。

预览看的是磁盘上的那一份：在 Word 里改了还没保存的内容不会出现。
"""
from __future__ import annotations

import os
import threading
from typing import Callable

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from ..control import doc_view
from ..control.doc_view import ZOOM_STEP, DocDesk
from ..doc_formats import OLD_FORMATS
from .helpers import open_with_default_app, reveal_in_folder

# 这些走预览；老格式由 doc_convert 先转成新格式
PREVIEW_EXTS = frozenset({".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", *OLD_FORMATS})
_POLL_MS = doc_view.POLL_MS

_GLYPHS = {
    "prev": '<path d="M10 3.5L5.5 8l4.5 4.5"/>',
    "next": '<path d="M6 3.5L10.5 8 6 12.5"/>',
    "minus": '<path d="M3.5 8h9"/>',
    "plus": '<path d="M8 3.5v9M3.5 8h9"/>',
    "open": '<path d="M9.5 2.5h4v4M13.5 2.5L7.5 8.5M11.5 9.5v3a1 1 0 01-1 1h-7a1 1 0 01-1-1v-7a1 1 0 011-1h3"/>',
    "folder": '<path d="M2 4.5a1 1 0 011-1h3l1.5 1.5H13a1 1 0 011 1v6a1 1 0 01-1 1H3a1 1 0 01-1-1z"/>',
}


def is_previewable(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in PREVIEW_EXTS


class _Relay(QObject):
    """后台线程 → 主线程。整个进程一个、不销毁：线程手里不攥着预览控件，关了标签也不会在后台线程里拆界面对象。"""
    done = Signal(int, str, object)         # 第几次请求、哪种活（pages / changes）、结果


_relay_obj = None


def _relay() -> _Relay:
    global _relay_obj
    if _relay_obj is None:
        _relay_obj = _Relay()
    return _relay_obj


_tickets = iter(range(1, 1 << 62))


def _in_background(kind: str, work) -> int:
    """在后台线程跑 work()，结果（或异常）从 _Relay.done 回来。返回这次的编号。"""
    ticket, relay = next(_tickets), _relay()

    def run():
        try:
            result = work()
        except Exception as e:
            result = e
        relay.done.emit(ticket, kind, result)
    threading.Thread(target=run, name=f"doc-preview-{kind}", daemon=True).start()
    return ticket


def start(desk, kind, changes) -> int:
    """后台做一件活（DocDesk 要的）：转页面，或者算「改动」。"""
    path = desk.path
    return _in_background(kind, changes if kind == "changes" else lambda: doc_view.convert(path))


def open_pdf(doc: QPdfDocument, data: bytes, parent) -> tuple:
    """把读进内存的 PDF 打开。返回 (它读着的那块内存，要一直留着, 几页，打不开是 0, 是不是设了密码)。"""
    buffer = QBuffer(parent)
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    doc.load(buffer)
    ready = doc.status() == QPdfDocument.Status.Ready
    return buffer, doc.pageCount() if ready else 0, not ready and doc.error() == QPdfDocument.Error.IncorrectPassword


class DocPreview(QWidget):
    """一份文档的预览（见模块说明）。changes() 在后台线程里跑，返回「改动」的逐行内容；
    fill(view, rows) 把它画进正文框，由文件面板给（和看代码差异用的是同一套）。"""

    def __init__(self, path: str, changes: Callable[[], list], fill: Callable, theme: Callable[[str], str], parent=None):
        super().__init__(parent)
        self.setObjectName("docPreview")
        self.path = path
        self._changes, self._fill, self._t = changes, fill, theme
        self._desk = DocDesk(path, lambda kind: start(self._desk, kind, self._changes))
        self._buffer = None             # QPdfDocument 读着它，要一直留着
        self._filled = self._desk.rows      # 「改动」里画着的是哪一份
        self._build_ui()
        self._doc = QPdfDocument(self)
        self.pages.setDocument(self._doc)
        self.pages.pageNavigator().currentPageChanged.connect(lambda _p: self._sync_bar())
        _relay().done.connect(self._on_done)
        self._poll = QTimer(self)
        self._poll.setInterval(_POLL_MS)
        self._poll.timeout.connect(self.check_file)
        self.apply_theme()

    # ── 搭建 ──
    def _build_ui(self):
        from .file_panel import PaneView
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(4)
        self.bar = QWidget(self)
        self.bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)      # 别把面板撑宽，放不下的由 _sync_bar 藏
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.tabs = QButtonGroup(self)
        self.page_tab, self.change_tab = (self._seg(t) for t in ("页面", "改动"))
        for i, btn in enumerate((self.page_tab, self.change_tab)):
            self.tabs.addButton(btn, i)
            row.addWidget(btn)
        self.page_tab.setChecked(True)
        self.tabs.idClicked.connect(self.show_tab)
        row.addSpacing(6)
        self.prev_btn = self._tool("prev", "上一页", lambda: self.go_to(self.current_page() - 1))
        self.page_label = QLabel(self.bar)
        self.page_label.setObjectName("docPage")
        self.next_btn = self._tool("next", "下一页", lambda: self.go_to(self.current_page() + 1))
        self.zoom_out_btn = self._tool("minus", "缩小", lambda: self.zoom_by(1 / ZOOM_STEP))
        self.zoom_label = QPushButton("适合宽度", self.bar)
        self.zoom_label.setObjectName("docZoom")
        self.zoom_label.setCursor(Qt.PointingHandCursor)
        self.zoom_label.setFocusPolicy(Qt.NoFocus)
        self.zoom_label.setToolTip("点一下回到适合宽度（按住 Ctrl 滚动也能缩放）")
        self.zoom_label.clicked.connect(self.fit_width)
        self.zoom_in_btn = self._tool("plus", "放大", lambda: self.zoom_by(ZOOM_STEP))
        for w in (self.prev_btn, self.page_label, self.next_btn):
            row.addWidget(w)
        row.addSpacing(6)
        for w in (self.zoom_out_btn, self.zoom_label, self.zoom_in_btn):
            row.addWidget(w)
        row.addStretch(1)
        self.open_btn = self._tool("open", "用默认程序打开", self._open)
        self.folder_btn = self._tool("folder", "在文件夹中显示", self._reveal)
        row.addWidget(self.open_btn)
        row.addWidget(self.folder_btn)
        lay.addWidget(self.bar)

        self.note = QLabel(self)
        self.note.setObjectName("docNote")
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        self.note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.note)

        self.body = QStackedWidget(self)
        self.pages = QPdfView(self.body)
        self.pages.setObjectName("docPages")
        self.pages.setPageMode(QPdfView.PageMode.MultiPage)
        self.pages.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.pages.setFocusPolicy(Qt.NoFocus)           # 点了也能接着在对话里打字
        self.pages.viewport().installEventFilter(self)
        self.changes_view = PaneView(self.body)
        self.message = QWidget(self.body)
        col = QVBoxLayout(self.message)
        col.setContentsMargins(24, 0, 24, 0)
        col.setSpacing(12)
        self.spinner = None                             # 用到才建：它自己带着定时器
        self.message_text = QLabel(self.message)
        self.message_text.setObjectName("docMessage")
        self.message_text.setTextFormat(Qt.PlainText)
        self.message_text.setWordWrap(True)
        self.message_text.setAlignment(Qt.AlignCenter)
        self.message_btn = QPushButton("用默认程序打开", self.message)
        self.message_btn.setObjectName("docMessageOpen")
        self.message_btn.setCursor(Qt.PointingHandCursor)
        self.message_btn.setFocusPolicy(Qt.NoFocus)
        self.message_btn.clicked.connect(self._open)
        col.addStretch(2)
        col.addWidget(self.message_text)
        col.addWidget(self.message_btn, 0, Qt.AlignHCenter)
        col.addStretch(3)
        for w in (self.pages, self.changes_view, self.message):
            self.body.addWidget(w)
        lay.addWidget(self.body, 1)

    def _seg(self, text):
        btn = QPushButton(text, self.bar)
        btn.setObjectName("docSeg")
        btn.setCheckable(True)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFocusPolicy(Qt.NoFocus)
        return btn

    def _tool(self, glyph, tip, slot):
        btn = QPushButton(self.bar)
        btn.setObjectName("docTool")
        btn.setProperty("glyph", glyph)
        btn.setFixedSize(26, 26)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFocusPolicy(Qt.NoFocus)
        btn.setToolTip(tip)
        btn.setAccessibleName(tip)
        btn.clicked.connect(slot)
        return btn

    def apply_theme(self):
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QIcon

        from .dialogs import _svg_pixmap
        t = self._t
        self.setStyleSheet(
            "QWidget#docPreview { background: transparent; }"
            f"QPushButton#docSeg {{ border: none; border-radius: 6px; background: transparent; padding: 4px 9px;"
            f" font-size: 12px; color: {t('mv_text_sec')}; }}"
            f"QPushButton#docSeg:hover {{ background: {t('dlg_hover_bg')}; }}"
            f"QPushButton#docSeg:checked {{ background: {t('mv_indigo_soft')}; color: {t('mv_indigo')}; font-weight: 600; }}"
            "QPushButton#docTool { border: none; border-radius: 6px; background: transparent; padding: 0px; }"
            f"QPushButton#docTool:hover {{ background: {t('dlg_hover_bg')}; }}"
            f"QPushButton#docZoom {{ border: none; border-radius: 6px; background: transparent; padding: 4px 4px;"
            f" font-size: 12px; color: {t('mv_text_sec')}; }}"
            f"QPushButton#docZoom:hover {{ background: {t('dlg_hover_bg')}; }}"
            f"QLabel#docPage {{ font-size: 12px; color: {t('mv_text_sec')}; background: transparent; }}"
            f"QLabel#docNote {{ font-size: 12px; color: {t('mv_muted')}; background: transparent; }}"
            f"QLabel#docMessage {{ font-size: 13px; color: {t('mv_text_sec')}; background: transparent; }}"
            f"QPushButton#docMessageOpen {{ border: 1px solid {t('mv_chip_border')}; border-radius: 7px;"
            f" background: transparent; color: {t('mv_indigo')}; font-size: 12px; padding: 5px 14px; }}"
            f"QPushButton#docMessageOpen:hover {{ background: {t('mv_indigo_soft')}; }}"
            f"QPdfView#docPages {{ border: 1px solid {t('mv_card_border')}; border-radius: 0px; }}"
            f"QPdfView#docPages QScrollBar {{ background: transparent; border: none; }}"
            "QPdfView#docPages::corner { background: transparent; border: none; }"
            f"QPdfView#docPages QScrollBar:vertical {{ width: 8px; }}"
            f"QPdfView#docPages QScrollBar:horizontal {{ height: 8px; }}"
            f"QPdfView#docPages QScrollBar::handle {{ background: {t('mv_chip_hover')}; border-radius: 4px;"
            " min-height: 28px; min-width: 28px; }"
            "QPdfView#docPages QScrollBar::add-line, QPdfView#docPages QScrollBar::sub-line { width: 0; height: 0; }"
            "QPdfView#docPages QScrollBar::add-page, QPdfView#docPages QScrollBar::sub-page { background: transparent; }")
        dpr = max(self.devicePixelRatioF(), 1.0) if self.isVisible() else 2.0
        for btn in self.bar.findChildren(QPushButton, "docTool"):
            btn.setIcon(QIcon(_svg_pixmap(_GLYPHS[btn.property("glyph")], t("mv_text_sec"), 15, view=16, stroke=1.5, dpr=dpr)))
            btn.setIconSize(QSize(15, 15))
        palette = self.pages.palette()
        palette.setColor(QPalette.ColorRole.Dark, QColor(t("mv_header_bg")))     # QPdfView 拿它铺页面四周
        self.pages.setPalette(palette)
        self.changes_view.apply_theme(t("mv_view_bg"), t("mv_text"))
        self._fill(self.changes_view, self._desk.rows)
        if self.spinner is not None:
            self.spinner._color = QColor(t("mv_indigo"))

    # ── 文件变没变 ──
    @property
    def _pages_ticket(self):
        return self._desk.pages_ticket

    def showEvent(self, event):
        super().showEvent(event)
        # 一次开好几份时，每份都会露一下再被下一份盖住：等这一轮开完，还露着的那份才转
        QTimer.singleShot(0, self, self._on_shown)

    def _on_shown(self):
        if not self.isVisible():
            return
        self._poll.start()
        self._desk.shown()
        self._draw()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._poll.stop()

    def check_file(self):
        self._desk.check()
        self._draw()

    def refresh(self):
        self._desk.refresh()
        self._draw()

    def _on_done(self, ticket, kind, result):
        if kind == "changes":
            if self._desk.compared(ticket, result):
                self._draw()
            return
        place = self._place() if self.has_pages() else None
        data = self._desk.converted(ticket, result)
        if data is not None:
            self._doc.close()
            if self._buffer is not None:
                self._buffer.deleteLater()
            self._buffer, total, locked = open_pdf(self._doc, data, self)
            page = self._desk.opened(total, locked=locked)
            if place is not None and total:
                # 等新页面排好再滚过去
                QTimer.singleShot(0, self, lambda: self._restore(place) if page is None else self.go_to(page))
        self._draw()

    def show_tab(self, index: int):
        self.tabs.button(index).setChecked(True)
        self._desk.changes_open = index == 1
        self._desk.compare()
        self._draw()

    # ── 显示 ──
    def _draw(self):
        desk = self._desk
        if self._filled is not desk.rows:
            self._filled = desk.rows
            self._fill(self.changes_view, desk.rows)
        self.message_text.setText(desk.message)
        self.message_btn.setVisible(desk.can_open)
        if desk.busy and self.spinner is None:
            from .widgets import LoadingSpinner
            self.spinner = LoadingSpinner(size=22, color=self._t("mv_indigo"), parent=self.message)
            self.message.layout().insertWidget(1, self.spinner, 0, Qt.AlignHCenter)
        if not desk.busy and self.spinner is not None:
            self.spinner.setParent(None)
            self.spinner.deleteLater()
            self.spinner = None
        self.body.setCurrentWidget(self.changes_view if desk.changes_open else self.message if desk.message else self.pages)
        self._sync_bar()

    def has_pages(self) -> bool:
        return self._desk.made is not None

    def note_text(self) -> str:
        return self._desk.note()

    def _sync_bar(self):
        self._desk.page = self.current_page()
        v = self._desk.describe(self.width())
        for w in (self.prev_btn, self.next_btn):
            w.setVisible(v["arrows"])
        self.prev_btn.setEnabled(v["prev"])
        self.next_btn.setEnabled(v["next"])
        for w in (self.page_label, self.zoom_out_btn, self.zoom_in_btn):
            w.setVisible(v["tools"])
        self.page_label.setText(v["page"])
        self.zoom_label.setVisible(v["percent"])
        self.zoom_label.setText(v["zoom"])
        self.note.setText(v["note"])
        self.note.setVisible(bool(v["note"]))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_bar()

    # ── 翻页、缩放 ──
    def current_page(self) -> int:
        return self.pages.pageNavigator().currentPage() + 1

    def go_to(self, page: int):
        if self._desk.has_page(page):
            self.pages.pageNavigator().jump(page - 1, QPointF(0, 0), 0)
            self._sync_bar()

    def _place(self) -> float:
        bar = self.pages.verticalScrollBar()
        return bar.value() / max(1, bar.maximum())

    def _restore(self, place):
        bar = self.pages.verticalScrollBar()
        bar.setValue(round(place * bar.maximum()))
        self._sync_bar()

    def _scale(self) -> float:
        """现在实际放大了多少（适合宽度时按页面宽度算）。"""
        if self.pages.zoomMode() != QPdfView.ZoomMode.FitToWidth:
            return self.pages.zoomFactor()
        points = self._doc.pagePointSize(max(0, self.current_page() - 1)).width() or 1
        return (self.pages.viewport().width() - 12) / (points * self.logicalDpiX() / 72)

    def zoom_by(self, ratio: float):
        if self.has_pages():
            self._desk.zoom_by(ratio, self._scale())
            self._zoomed()

    def fit_width(self):
        self._desk.zoom = None
        self._zoomed()

    def _zoomed(self):
        place, zoom = self._place(), self._desk.zoom
        self.pages.setZoomMode(QPdfView.ZoomMode.FitToWidth if zoom is None else QPdfView.ZoomMode.Custom)
        if zoom is not None:
            self.pages.setZoomFactor(zoom)
        self._restore(place)

    def eventFilter(self, obj, event):
        if (obj is self.pages.viewport() and event.type() == event.Type.Wheel
                and event.modifiers() & Qt.ControlModifier and event.angleDelta().y()):
            self.zoom_by(ZOOM_STEP if event.angleDelta().y() > 0 else 1 / ZOOM_STEP)
            return True
        return super().eventFilter(obj, event)

    # ── 打开 ──
    def _open(self):
        self._act(open_with_default_app)

    def _reveal(self):
        self._act(reveal_in_folder)

    def _act(self, action):
        if os.path.isfile(self.path):
            action(self.path)
        else:
            self.refresh()
