"""文件差异和文档预览的规则（src/control/diff_view.py、doc_view.py），和发给网页的正文怎么拼（web_bodies.diff_of）。不开窗口、不起线程。"""
import pytest

from src import doc_convert as C
from src.control import diff_view, doc_view
from src.control.doc_view import DocDesk
from src.ui.web_bodies import diff_of


class Desk(DocDesk):
    """后台的活不真做：started 记下叫了哪些，由用例交回结果。"""

    def __init__(self, path):
        self.started = []
        super().__init__(str(path), lambda kind: self.started.append(kind) or len(self.started))

    def give(self, total=5, *, ticket=None, locked=False, **made):
        """这一次转好了、打开了一共 total 页。"""
        data = self.converted(self.pages_ticket if ticket is None else ticket, (C.Converted(engine="Word", **made), b"pdf"))
        return data and (self.opened(total, locked=locked),)


@pytest.fixture()
def file(tmp_path):
    path = tmp_path / "a.docx"
    path.write_bytes(b"1")
    return path


@pytest.fixture()
def desk(file):
    d = Desk(file)
    d.shown()
    return d


class TestWhenToConvert:
    def test_a_burst_of_edits_is_converted_once(self, desk, file):
        desk.give()
        for i in range(5):
            file.write_bytes(b"x" * (i + 2))
            desk.check()
        assert desk.started == ["pages"], "还在接着改，先不转"
        desk.check()
        assert desk.started == ["pages"] * 2
        desk.check()
        assert desk.started == ["pages"] * 2, "一次只转一个"
        desk.give()
        desk.check()
        assert desk.started == ["pages"] * 2, "没再变就不再转"

    def test_a_change_while_converting_is_picked_up_afterwards(self, desk, file):
        file.write_bytes(b"22")
        desk.check()
        desk.check()
        desk.shown()
        assert desk.started == ["pages"]
        desk.give()
        desk.check()
        assert desk.started == ["pages"] * 2

    def test_showing_it_again_converts_only_what_changed(self, desk, file):
        desk.give()
        desk.shown()
        assert desk.started == ["pages"]
        file.write_bytes(b"22")
        desk.shown()
        assert desk.started == ["pages"] * 2, "藏着的时候改的，露出来马上转，不再等一秒"

    def test_a_failure_is_tried_again_only_when_asked(self, desk):
        desk.converted(desk.pages_ticket, C.ConvertError("没装"))
        desk.check()
        desk.check()
        assert desk.started == ["pages"] and desk.message == "没装" and desk.can_open
        desk.shown()
        assert desk.started == ["pages"] * 2

    def test_an_answer_for_another_time_is_not_used(self, desk):
        """晚到的、别的文档的结果：不收，也不算转完了。"""
        assert desk.give(ticket=99) is None
        assert desk.pages_ticket and desk.made is None
        assert not desk.compared(99, []) and desk.rows == []

    def test_gone_and_back(self, desk, file):
        desk.give()
        file.unlink()
        desk.check()
        assert desk.made is not None, "一眼没看见先不算：存盘时会先删后建"
        desk.check()
        assert desk.made is None and "不在了" in desk.message and not desk.can_open and not desk.busy
        file.write_bytes(b"3")
        desk.check()
        desk.check()
        assert desk.busy and desk.pages_ticket


class TestChanges:
    def test_only_when_looked_at(self, desk, file):
        desk.compare()
        assert desk.started == ["pages"]
        desk.changes_open = True
        desk.compare()
        desk.compare()
        assert desk.started == ["pages", "changes"] and desk.rows == [(None, "note", "正在对比…")]

    def test_a_change_meanwhile_is_compared_again(self, desk, file):
        desk.changes_open = True
        desk.compare()
        file.write_bytes(b"22")
        assert desk.compared(desk.changes_ticket, [(1, "add", "一")])
        assert desk.started == ["pages", "changes", "changes"] and desk.rows == [(1, "add", "一")], "重算的时候还看得见上一份"

    def test_a_gone_file_is_compared_once(self, desk, file):
        """文件没了的时间和大小是 None，和「还没算过」不是一回事。"""
        file.unlink()
        desk.changes_open = True
        desk.compare()
        desk.compared(desk.changes_ticket, [])
        desk.compare()
        assert desk.started.count("changes") == 1


class TestPlace:
    def test_first_time_starts_at_the_top(self, desk):
        assert desk.give(5) == (None,) and (desk.page, desk.total) == (1, 5)

    @pytest.mark.parametrize("total,want,page", [(5, None, 4), (9, 4, 4), (2, 2, 2), (1, 1, 1)])
    def test_after_an_update(self, desk, total, want, page):
        """页数没变就留在原处；变了回到同一页，没有那么多页就最后一页。"""
        desk.give(5)
        desk.page = 4
        desk.refresh()
        assert desk.give(total) == (want,) and desk.page == page

    def test_after_a_failure_it_starts_over(self, desk):
        desk.give(5)
        desk.page = 4
        desk.refresh()
        desk.converted(desk.pages_ticket, RuntimeError("炸了"))
        assert desk.message == "预览失败：炸了" and not desk.has_page(1)
        desk.refresh()
        assert desk.give(5) == (None,) and desk.page == 1

    @pytest.mark.parametrize("page,there", [(0, False), (1, True), (5, True), (6, False)])
    def test_which_pages_there_are(self, desk, page, there):
        desk.give(5)
        assert desk.has_page(page) == there

    def test_zoom_goes_on_from_where_it_is(self, desk):
        desk.zoom_by(1.25, 0.8)
        assert desk.zoom == 1.0
        desk.zoom_by(1.25, 0.8)
        assert desk.zoom == 1.25, "连点两下：第二下接着第一下，不是又从适合宽度算起"
        for ratio, stop in ((1.25, 5.0), (1 / 1.25, 0.25)):
            for _ in range(20):
                desk.zoom_by(ratio, 1)
            assert desk.zoom == stop


class TestWords:
    @pytest.mark.parametrize("locked,words", [(True, "这份 PDF 设了打开密码，看不了"), (False, "PDF 打不开，可能已损坏")])
    def test_a_pdf_that_does_not_open(self, desk, locked, words):
        desk.give(0, locked=locked)
        assert desk.message == words and desk.made is None and desk.can_open and desk.note() == ""

    def test_the_note_follows_the_page(self, desk):
        desk.give(3, page_sheets=["甲", "乙"], removed=1, notes=["一句", "C3 显示成 #### 的格"])
        assert desk.note() == "工作表「甲」 · 由 Word 排版 · 去掉了 1 处外部引用（远程模板、链接的图片或数据），和原样可能有出入 · 一句"
        desk.page = 2
        assert desk.note().startswith("工作表「乙」")
        desk.page = 3
        assert desk.note().startswith("由 Word 排版"), "说不清是哪张表的页不乱说"

    def test_the_bar(self, desk):
        assert not desk.describe(460)["tools"] and desk.describe(460)["busy"]
        desk.give(3)
        v = desk.describe(460)
        assert (v["page"], v["prev"], v["next"], v["arrows"], v["percent"], v["zoom"], v["message"]) == ("1 / 3 页", False, True, True, True, "适合宽度", "")
        desk.page, desk.zoom = 3, 0.8
        assert (desk.describe(460)["next"], desk.describe(460)["zoom"]) == (False, "80%")
        assert [(desk.describe(w)["arrows"], desk.describe(w)["percent"]) for w in (400, 399, 340, 339)] == [(True, True), (False, True), (False, True), (False, False)]
        desk.changes_open = True
        v = desk.describe(460)
        assert not (v["tools"] or v["arrows"] or v["percent"] or v["note"])


# ── 差异 ──

def rebuilt(view):
    """按网页的切法把标出来的字取回来：[(文字, 类别)]。"""
    out = []
    for run in view["runs"]:
        raw, at = run["text"].encode("utf-16-le"), 0
        for skip, size, category in run["marks"]:
            at += skip
            out.append((raw[at * 2:(at + size) * 2].decode("utf-16-le"), category))
            at += size
    return out


class TestDiff:
    def test_rows_of_one_kind_go_together(self):
        view = diff_of([(None, "hunk", "@@"), (7, "ctx", " a"), (8, "ctx", " b"), (None, "del", "-c"), (9, "add", "+d")], {})
        assert [(r["rows"], r["text"], r["numbers"], r["color"], r["ground"], r["percent"]) for r in view["runs"]] == [
            (1, "@@\n", "    │ \n", "mv_indigo", "mv_indigo_soft", 100), (2, " a\n b\n", "  7 │ \n  8 │ \n", "mv_text", "", 0),
            (1, "-c\n", "    │ \n", "mv_bad", "mv_bad", 14), (1, "+d\n", "  9 │ \n", "mv_ok", "mv_ok", 14)]
        assert view["gutter"] == 6 and view["row"] == -1

    def test_marks_count_the_way_the_page_does(self):
        rows = [(1, "ctx", "x = '😀中'  # 甲"), (2, "ctx", ""), (3, "ctx", "def f(): '🧪'"), (4, "add", "+'😀' 1")]
        spans = {0: [(4, 8, "string"), (10, 13, "comment")], 2: [(0, 3, "keyword"), (4, 5, "function"), (9, 12, "string")], 3: [(1, 4, "string"), (5, 6, "number")]}
        assert rebuilt(diff_of(rows, spans)) == [(rows[i][2][a:b], c) for i, marks in spans.items() for a, b, c in marks]

    def test_real_highlighting_survives_the_trip(self):
        from src.ui import syntax_highlight
        with open(syntax_highlight.__file__, encoding="utf-8") as f:
            rows = [(i, "ctx", line) for i, line in enumerate(f.read().splitlines(), 1)]
        spans = syntax_highlight.highlight_rows(rows, "a.py")
        if not spans:
            pytest.skip("没装语法库")
        view = diff_of(rows, spans)
        assert rebuilt(view) == [(rows[i][2][a:b], c) for i in sorted(spans) for a, b, c in spans[i]]
        assert "".join(r["text"] for r in view["runs"]) == "".join(f"{t}\n" for _n, _k, t in rows)

    def test_a_row_with_line_breaks_keeps_the_numbers_in_step(self):
        view = diff_of([(None, "note", "失败：一\r\n二\r三"), (1, "ctx", "x"), (2, "ctx", "y")], {}, line=2)
        assert [(r["rows"], r["text"].count("\n"), r["numbers"].count("\n")) for r in view["runs"]] == [(3, 3, 3), (2, 2, 2)]
        assert view["row"] == 4, "要滚到的是看上去的第几行"

    @pytest.mark.parametrize("line,row", [(0, None), (3, 1), (99, None), (4, 3)])
    def test_which_row_a_line_number_means(self, line, row):
        assert diff_view.row_of([(None, "del", "-3"), (3, "add", "+"), (3, "ctx", ""), (4, "ctx", "")], line) == row

    def test_nothing(self):
        assert diff_of([], {}) == {"runs": [], "gutter": 0, "row": -1}
        assert diff_of([(None, "note", "二进制")], {})["gutter"] == 0, "没有行号就没有那一栏"

    def test_forty_thousand_lines_do_not_hold_up_the_window(self):
        """几万行：界面线程上算这一份要几十毫秒，不是几秒（Qt 版填进控件要七秒）。放宽到半秒，机器忙时也不误报。"""
        import time
        rows = [(i, "ctx", f"x_{i} = 1") for i in range(1, 40001)]
        begin = time.perf_counter()
        view = diff_of(rows, {})
        assert time.perf_counter() - begin < 0.5 and len(view["runs"]) == 1 and view["runs"][0]["rows"] == 40000


def test_the_file_is_read_whole_and_let_go(tmp_path, monkeypatch):
    """PDF 读进内存：不占着缓存里的文件，不然下一次转不出来。"""
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF")
    monkeypatch.setattr(C, "convert", lambda path: C.Converted(pdf=str(pdf)))
    made, data = doc_view.convert("a.docx")
    pdf.unlink()
    assert data == b"%PDF" and made.pdf == str(pdf)
    monkeypatch.setattr(C, "convert", lambda path: C.Converted(notes=["没有页面"]))
    assert doc_view.convert("a.docx")[1] == b""
