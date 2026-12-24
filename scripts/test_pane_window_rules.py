"""文件差异正文和文档预览现在的行为，在真控件上看（2026-12-24，搬进 src/control/ 之前先写下来）。

已经有测试守着的不重复：标签开关、改动行的颜色见 test_file_panel.py，语法高亮见 test_syntax_highlight.py，带行号的链接见
test_reply_file_links.py，预览的翻页、自动刷新、打不开的情况见 test_doc_preview.py。
"""
import os
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src import doc_convert as C
from src.ui import doc_preview as P
from src.ui.theme import THEMES
from test_doc_preview import _docx, _pump, _until, converter, preview, qapp  # noqa: F401 - 夹具
from test_file_panel import _colors, _panel, keep  # noqa: F401 - 夹具

LIGHT = THEMES["light"]


@pytest.fixture()
def pane(qapp, keep):  # noqa: F811
    """画一份逐行内容，返回正文框。"""
    panel = _panel(qapp, keep)
    panel.resize(460, 500)
    panel.show()

    def show(rows, line=0, path="a.txt"):
        panel.open_file(path, rows, line=line)
        _pump(qapp)
        return panel._panes[path]
    return show


def lines(view):
    out, block = [], view.document().begin()
    while block.isValid():
        out.append(block)
        block = block.next()
    return out


class TestDiff:
    @pytest.mark.parametrize("kind,color,tint", [
        ("add", "mv_ok", True), ("del", "mv_bad", True), ("hunk", "mv_indigo", True), ("meta", "mv_muted", False),
        ("ctx", "mv_text", False), ("note", "mv_text_sec", False), ("没见过的", "mv_text", False)])
    def test_each_kind_of_row(self, pane, kind, color, tint):
        block = lines(pane([(None, kind, "字")]))[0]
        assert set(_colors(block)) == {QColor(LIGHT[color]).name()}
        ground = block.blockFormat().background()
        assert (ground.style() != Qt.BrushStyle.NoBrush) == tint
        if kind == "hunk":
            assert ground.color().name() == QColor(LIGHT["mv_indigo_soft"]).name(), "段落头用现成的浅色，不再兑"
        elif tint:
            strong, page = QColor(LIGHT[color]), QColor(LIGHT["mv_view_bg"])
            assert ground.color().getRgb()[:3] == tuple(round(a * .14 + b * .86) for a, b in zip(strong.getRgb()[:3], page.getRgb()[:3]))

    @pytest.mark.parametrize("numbers,want", [
        ([1, None, 2], ["  1 │ x", "    │ x", "  2 │ x"]), ([999, 1000], [" 999 │ x", "1000 │ x"]), ([None, None], ["x", "x"])])
    def test_the_number_column(self, pane, numbers, want):
        """最少三位，按最大的行号加宽；一个行号都没有就不留这一栏。"""
        assert pane([(n, "ctx", "x") for n in numbers]).toPlainText().splitlines() == want

    def test_a_line_number_goes_to_the_first_row_that_has_it(self, pane):
        """新文件一侧的行号：删掉的行没有号，不会认错；没有这一行就停在开头。"""
        rows = [(None, "hunk", "@@ -1 +60 @@"), (None, "del", "-60")] + [(i, "ctx", f" {i}") for i in range(60, 260)] + [(60, "ctx", "又一个")]
        view = pane(rows, line=60)
        assert view.textCursor().blockNumber() == 2
        view = pane(rows, line=200)
        at, bar = view.textCursor().blockNumber(), view.verticalScrollBar()
        assert at == 142 and abs(bar.value() + bar.pageStep() / 2 - at) <= 2, "停在正中间，上下文都看得见"
        for line in (5, 0):
            view = pane(rows, line=line)
            assert view.textCursor().blockNumber() == 0 and view.verticalScrollBar().value() == 0

    def test_a_note_with_line_breaks_takes_several_rows(self, pane):
        assert pane([(None, "note", "对比失败：一\n二")]).toPlainText().splitlines() == ["对比失败：一", "二"]

    def test_it_never_wraps_and_never_takes_the_keyboard(self, pane):
        view = pane([(1, "ctx", "长" * 400)])
        assert view.horizontalScrollBar().maximum() > 0 and view.isReadOnly() and view.focusPolicy() == Qt.FocusPolicy.NoFocus

    def test_nothing_to_show(self, pane):
        assert pane([]).toPlainText() == "" and pane(None).toPlainText() == ""


class TestDocument:
    @pytest.fixture()
    def doc(self, qapp, converter, preview, tmp_path):  # noqa: F811
        view = preview(_docx(tmp_path / "a.docx"))
        _until(qapp, view.has_pages)
        view._poll.stop()
        return view

    def test_zoom_has_limits_and_keeps_the_page(self, doc, qapp):  # noqa: F811
        doc.go_to(3)
        for _ in range(20):
            doc.zoom_by(1.25)
        _pump(qapp)
        assert doc.pages.zoomFactor() == 5.0 and doc.zoom_label.text() == "500%" and doc.current_page() == 3
        for _ in range(30):
            doc.zoom_by(1 / 1.25)
        assert doc.pages.zoomFactor() == 0.25 and doc.zoom_label.text() == "25%"
        doc.fit_width()
        assert doc.zoom_label.text() == "适合宽度"

    def test_ctrl_and_the_wheel(self, doc, qapp):  # noqa: F811
        def wheel(by, keys):
            at = QPointF(100, 100)
            QApplication.sendEvent(doc.pages.viewport(), QWheelEvent(at, doc.pages.viewport().mapToGlobal(at), QPoint(), QPoint(0, by), Qt.MouseButton.NoButton,
                                                                     keys, Qt.ScrollPhase.NoScrollPhase, False))
        wheel(-120, Qt.KeyboardModifier.NoModifier)
        assert doc.zoom_label.text() == "适合宽度"
        was = doc._scale()
        wheel(120, Qt.KeyboardModifier.ControlModifier)
        assert doc.zoom_label.text() == f"{round(was * 125)}%"
        wheel(-120, Qt.KeyboardModifier.ControlModifier)
        assert doc.zoom_label.text() == f"{round(was * 100)}%"

    def test_there_is_no_page_zero(self, doc):
        for page in (0, -1, 6, 99):
            doc.go_to(page)
            assert doc.current_page() == 1
        doc.go_to(5)
        assert not doc.next_btn.isEnabled() and doc.prev_btn.isEnabled()

    @pytest.mark.parametrize("width,arrows,percent", [(400, True, True), (399, False, True), (340, False, True), (339, False, False)])
    def test_what_gives_way_when_it_gets_narrow(self, doc, qapp, width, arrows, percent):  # noqa: F811
        doc.resize(width, 600)
        _pump(qapp)
        assert [w.isVisibleTo(doc) for w in (doc.prev_btn, doc.next_btn, doc.zoom_label)] == [arrows, arrows, percent]
        assert all(w.isVisibleTo(doc) for w in (doc.page_label, doc.zoom_in_btn, doc.zoom_out_btn, doc.open_btn, doc.folder_btn))

    def test_a_single_page_has_no_arrows(self, qapp, converter, preview, tmp_path):  # noqa: F811
        converter.pages = 1
        view = preview(_docx(tmp_path / "a.docx"))
        _until(qapp, view.has_pages)
        assert not view.next_btn.isVisibleTo(view) and view.page_label.text() == "1 / 1 页"

    def test_the_changes_tab_puts_the_page_tools_away(self, doc):
        doc.show_tab(1)
        assert not any(w.isVisibleTo(doc) for w in (doc.page_label, doc.zoom_in_btn, doc.zoom_label, doc.next_btn, doc.note))
        assert doc.open_btn.isVisibleTo(doc)
        doc.show_tab(0)
        assert doc.page_label.isVisibleTo(doc) and doc.note.isVisibleTo(doc)

    def test_while_it_updates_the_old_pages_stay(self, doc, qapp, converter):  # noqa: F811
        converter.hold()
        _docx(Path(doc.path), "改了")
        doc.refresh()
        assert doc.note_text() == "由 Word 排版 · 文件变了，正在更新…"
        assert doc.body.currentWidget() is doc.pages and doc.spinner is None and doc.has_pages()
        converter.release()
        _until(qapp, lambda: not doc._pages_ticket)
        assert doc.note_text() == "由 Word 排版"

    def test_the_same_number_of_pages_keeps_the_exact_place(self, doc, qapp):  # noqa: F811
        bar = doc.pages.verticalScrollBar()
        bar.setValue(round(bar.maximum() * .47))
        _pump(qapp)
        was = bar.value()
        doc.refresh()
        _until(qapp, lambda: not doc._pages_ticket)
        assert abs(bar.value() - was) <= 2 and was > 200

    @pytest.mark.parametrize("problem,words,can_open", [
        ("密码", "这份 PDF 设了打开密码，看不了", True), ("坏的", "PDF 打不开，可能已损坏", True), ("没有页面", "一句说明\n又一句", True), ("没说原因", "没有页面可看", True)])
    def test_what_it_says_when_there_are_no_pages(self, qapp, converter, preview, tmp_path, monkeypatch, problem, words, can_open):  # noqa: F811
        bad = tmp_path / "bad.pdf"
        bad.write_bytes(b"%PDF-1.4\nnothing here")
        converter.samples[5] = str(bad)
        if problem == "密码":
            from PySide6.QtPdf import QPdfDocument
            monkeypatch.setattr(QPdfDocument, "error", lambda self: QPdfDocument.Error.IncorrectPassword)
            if QPdfDocument().error() != QPdfDocument.Error.IncorrectPassword:
                pytest.skip("换不掉 PySide 类上的方法")
        elif problem != "坏的":
            converter.samples[5] = ""
            converter.extra = {"engine": "", "notes": ["一句说明", "又一句"] if problem == "没有页面" else []}
        view = preview(_docx(tmp_path / "a.docx"))
        _until(qapp, lambda: view.message_text.text() == words)
        assert view.message_btn.isVisibleTo(view) == can_open and view.spinner is None and not view.has_pages()
        assert view.note_text() == ""

    def test_a_conversion_error_reads_as_written(self, qapp, converter, preview, tmp_path):  # noqa: F811
        """我们自己写的原因照抄，没想到的才加「预览失败」。"""
        converter.error = C.ConvertError("装上任意一个就行")
        view = preview(_docx(tmp_path / "a.docx"))
        _until(qapp, lambda: view.message_text.text() == "装上任意一个就行")
        converter.error = RuntimeError("炸了")
        view.refresh()
        _until(qapp, lambda: view.message_text.text() == "预览失败：炸了")

    def test_changes_say_when_they_cannot_be_compared(self, doc, qapp):  # noqa: F811
        doc._changes = lambda: 1 / 0
        doc.show_tab(1)
        assert doc.changes_view.toPlainText().strip() == "正在对比…"
        _until(qapp, lambda: "对比失败：division by zero" in doc.changes_view.toPlainText())

    def test_changes_are_not_compared_twice_for_nothing(self, doc, qapp, tmp_path):  # noqa: F811
        calls = []
        doc._changes = lambda: calls.append(1) or [(1, "add", f"第 {len(calls)} 次")]
        doc.show_tab(1)
        _until(qapp, lambda: "第 1 次" in doc.changes_view.toPlainText())
        doc.show_tab(0)
        doc.show_tab(1)
        doc.check_file()
        _pump(qapp)
        assert len(calls) == 1
        os.utime(doc.path, (5, 5))
        doc.check_file()
        assert "第 1 次" in doc.changes_view.toPlainText(), "重算的时候还看得见上一份"
        _until(qapp, lambda: "第 2 次" in doc.changes_view.toPlainText())

    def test_opening_it_when_it_is_gone_says_so_instead(self, doc, monkeypatch):
        used = []
        monkeypatch.setattr(P, "reveal_in_folder", used.append)
        os.unlink(doc.path)
        QTest.mouseClick(doc.folder_btn, Qt.MouseButton.LeftButton)
        assert used == [] and doc.message_text.text() == "文件不在了（被删掉、移走或改了名）" and not doc.message_btn.isVisibleTo(doc)
