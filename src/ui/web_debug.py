"""网页版「调试」标签在 Python 这边的一半：每次模型调用发了什么、回了什么。写什么在 control/debug_view.py。

记录由 debug_log 留着（最近 50 次，关程序就没了）；看不见时只记不发。完整记录可能有几 MB，点开才发。
"""
from PySide6.QtWidgets import QApplication, QWidget

from .. import debug_log
from ..control import debug_view


class WebDebug(QWidget):
    """文件面板的一个标签：自己什么都不画，跟着标签露出来、藏起来（同 WebBackground）。"""

    def __init__(self, part):
        super().__init__()
        self._part, self._view = part, part.view
        part.debug = self
        self._records = debug_log.recorder.all()[::-1]       # 新的在前
        self._current = self._records[0]["id"] if self._records else ""
        self._follow, self._split, self._whole = True, 240, False
        debug_log.recorder.record_added.connect(self._added)  # 从工作线程发来的，排到界面线程

    def apply_theme(self):
        """颜色跟着页面的 CSS 变量走。"""

    def _added(self, record):
        self._records = [record, *self._records][:debug_log.MAX_RECORDS]
        if self._follow or self._picked() is None:
            self._pick(record["id"])
        if self.isVisible():
            self._draw()

    def _picked(self) -> dict | None:
        return next((r for r in self._records if r["id"] == self._current), None)

    def _pick(self, key):
        if key != self._current:
            self._current, self._whole = key, False
            self._part.scrolled.pop("dbgDetail", None)

    def _draw(self):
        record = self._picked()
        self._part.show("dbgPage", {"rows": [debug_view.row(r) for r in self._records], "current": self._current, "follow": self._follow, "split": self._split})
        self._part.show("dbgDetail", debug_view.detail(record) if record is not None else None)
        self._part.show("dbgWhole", self._current, debug_log.record_to_json(record) if record is not None and self._whole else "")

    def showEvent(self, event):
        super().showEvent(event)
        self._draw()

    # ── 网页报上来的。编号对不上的（清空了、被挤掉了）都不管 ──

    def _got_dbgPick(self, key):
        if any(r["id"] == key for r in self._records):
            self._pick(key)
            self._draw()

    def _got_dbgFollow(self, on):
        self._follow = on is True
        self._draw()

    def _got_dbgClear(self):
        debug_log.recorder.clear()
        self._records, self._current, self._whole = [], "", False
        self._draw()

    def _got_dbgCopy(self, key):
        record = self._picked()
        if record is not None and key == self._current:
            QApplication.clipboard().setText(debug_log.record_to_json(record))

    def _got_dbgWhole(self, key, on):
        if key == self._current:
            self._whole = on is True
            self._draw()

    def _got_dbgSplit(self, height):
        self._split = height
        self._draw()
