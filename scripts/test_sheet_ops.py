"""edit_excel 的排序、筛选、格式、合并、冻结、加图表（src/sheet_ops.py）。插删行列在 test_sheet_shift.py。"""
import datetime as dt
import io
import sys

import pytest

from src import doc_writers as W
from src import sheet_ops as O

openpyxl = pytest.importorskip("openpyxl")
ROWS = [["城市", "数量", "单价", "金额"], ["上海", 5, 3, "=B2*C2"], ["北京", 9, 2, "=B3*C3"], ["广州", None, 8, "=B4*C4"], ["北京", 7, 1, "=B5*C5"]]


def book(rows=None, **spec):
    return W.build_xlsx([{"name": "数据", "rows": rows or ROWS, **spec}])[0]


def edit(data, *changes):
    new, said = W.edit_xlsx(data, list(changes))
    return openpyxl.load_workbook(io.BytesIO(new)), said


def table(ws):
    return [[c.value for c in row] for row in ws.iter_rows()]


def saved(wb):
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── 排序 ──

def test_rows_move_whole_and_formulas_follow_their_row():
    wb, said = edit(book(), {"op": "sort", "by": [{"col": "A"}, {"col": "B", "desc": True}]})
    assert table(wb["数据"]) == [ROWS[0], ["北京", 9, 2, "=B2*C2"], ["北京", 7, 1, "=B3*C3"], ["广州", None, 8, "=B4*C4"], ["上海", 5, 3, "=B5*C5"]]
    assert "A 列从小到大、B 列从大到小" in said[0]


def test_empty_goes_last_both_ways():
    for desc, first in ((False, 5), (True, 9)):
        ws = edit(book(), {"op": "sort", "by": [{"col": "B", "desc": desc}]})[0]["数据"]
        assert ws["B2"].value == first and ws["B5"].value is None


def test_kinds_come_in_excels_order():
    mixed = ["#N/A", True, "b", 3, None, dt.datetime(2026, 1, 1), "A", False, -1]
    wb = openpyxl.Workbook()
    for v in mixed:
        wb.active.append([v])
    ws = edit(saved(wb), {"op": "sort", "range": "A1:A9", "header": False, "by": "A"})[0].active
    assert [r[0] for r in table(ws)] == [-1, 3, dt.datetime(2026, 1, 1), "A", "b", False, True, "#N/A"]


@pytest.mark.skipif(sys.platform != "win32", reason="拼音顺序用 Windows 自己的")
def test_chinese_sorts_by_pinyin():
    names = ["张三", "李四", "阿里", "北京", "abc", "ABD", "10月", "2月", "重庆"]
    assert sorted(names, key=O._sort_key) == ["10月", "2月", "abc", "ABD", "阿里", "北京", "李四", "张三", "重庆"], "重庆排在 zhong：Excel 也是"
    assert O._sort_key("ABC") == O._sort_key("abc") == O._sort_key("ＡＢＣ") and O._sort_key("か") != O._sort_key("カ")


def test_same_values_keep_their_order():
    rows = [["k", "n"]] + [[i % 2, i] for i in range(8)]
    for desc, expected in ((False, [0, 2, 4, 6, 1, 3, 5, 7]), (True, [1, 3, 5, 7, 0, 2, 4, 6])):
        ws = edit(book(rows), {"op": "sort", "by": [{"col": "A", "desc": desc}]})[0]["数据"]
        assert [r[1] for r in table(ws)[1:]] == expected


def test_only_the_range_moves_with_its_looks_and_notes():
    from openpyxl.comments import Comment
    from openpyxl.styles import Font
    wb = openpyxl.load_workbook(io.BytesIO(book()))
    ws = wb["数据"]
    ws["F2"], ws["A2"].font, ws["A2"].comment, ws["A3"].hyperlink = "不动", Font(italic=True), Comment("沪", "我"), "https://example.com/"
    ws = edit(saved(wb), {"op": "sort", "range": "A1:D5", "by": [{"col": "A"}]})[0]["数据"]
    at = next(c for c in ws["A"] if c.value == "上海")
    assert at.row == 5 and at.font.i and at.comment.text == "沪" and ws["F2"].value == "不动" and ws["A2"].hyperlink.ref == "A2"


@pytest.mark.parametrize("formula, ok", [
    ("=B3*$C3", True), ("=B3*$F$1", True), ("=B3/SUM($B$2:$B$5)", True), ("=RANK(B3,B$2:B$5)", True), ("=B$1&B3", True), ("=汇总!A9*B3", True), ("=SUM(B:B)", True),
    ("=B2+B3", False), ("=SUM(B$2:B3)", False), ("=$B$2*B3", False), ("=数据!B4", False)])
def test_formulas_that_would_change_meaning_stop_the_sort(formula, ok):
    rows = [ROWS[0], ["乙", 5, 3, 1], ["甲", 9, 2, formula], ["丙", 1, 1, 1], ["丁", 2, 1, 1]]
    data, _ = W.edit_xlsx(book(rows), [{"op": "add_sheet", "name": "汇总", "rows": [[1]]}])
    change = {"op": "sort", "sheet": "数据", "range": "A1:D5", "by": [{"col": "B", "desc": True}]}
    if ok:
        ws = edit(data, change)[0]["数据"]
        assert ws["D2"].value == formula.replace("B3", "B2").replace("$C3", "$C2"), "只有指着自己这一行的跟着走"
    else:
        with pytest.raises(W.DocError, match="排完意思就变了"):
            W.edit_xlsx(data, [change])


def test_totals_row_in_the_range_is_caught():
    with pytest.raises(W.DocError, match="指着别的行"):
        W.edit_xlsx(book([*ROWS, ["合计", "=SUM(B2:B5)", None, None]]), [{"op": "sort", "by": [{"col": "A"}]}])


def test_formulas_pointing_at_one_row_are_reported():
    data, _ = W.edit_xlsx(book(), [{"op": "add_sheet", "name": "汇总", "rows": [["=数据!B2"], ["=SUM(数据!B2:B5)"], ["=数据!B1"]]}])
    _wb, said = edit(data, {"op": "sort", "sheet": "数据", "by": [{"col": "A"}]})
    assert "1 处" in said[1] and "汇总!A1" in said[1]


def test_what_cannot_be_sorted():
    wb = openpyxl.load_workbook(io.BytesIO(book()))
    wb["数据"].row_dimensions[3].hidden = True
    with pytest.raises(W.DocError, match="隐藏的行"):
        W.edit_xlsx(saved(wb), [{"op": "sort", "by": [{"col": "A"}]}])
    merged = [["a", "b"], ["x", None], ["y", 1]]
    for change, words in (({"op": "sort", "by": [{"col": "A"}]}, "合并单元格"), ({"op": "sort", "range": "A1:A3", "by": [{"col": "B"}]}, "不在"), ({"op": "sort", "range": "A1:B2", "by": ["A"]}, "没有几行"), ({"op": "sort"}, "列字母")):
        with pytest.raises(W.DocError, match=words):
            W.edit_xlsx(book(merged, merge=["A2:B2"]), [change])


def test_sorting_by_a_formula_uses_its_result(monkeypatch):
    """文件里只有公式没有数：先算出来再排。"""
    from src import sheet_values

    def fake(data, should_stop=None, ext=".xlsx"):
        wb = openpyxl.load_workbook(io.BytesIO(data))
        for r, v in zip(range(2, 6), (15, 18, 0, 7)):
            wb["数据"].cell(r, 4).value = v
        return saved(wb), []
    monkeypatch.setattr(sheet_values, "with_results", fake)
    ws = edit(book(), {"op": "sort", "by": [{"col": "D"}]})[0]["数据"]
    assert [r[2] for r in table(ws)[1:]] == [8, 1, 3, 2] and ws["D2"].value == "=B2*C2", "写回去的还是公式"
    monkeypatch.setattr(sheet_values, "with_results", lambda data, should_stop=None, ext=".xlsx": (data, ["没装 Excel"]))
    with pytest.raises(W.DocError, match="没装 Excel"):
        W.edit_xlsx(book(), [{"op": "sort", "by": [{"col": "D"}]}])


def test_sorting_twice_saved_books_keep_links_and_pictures(monkeypatch):
    """按公式排要中途存一次来算结果。openpyxl 存第二次会不会把链接写两遍、把图片弄没。"""
    from openpyxl.drawing.image import Image as Picture
    from PIL import Image

    from src import sheet_values
    wb = openpyxl.load_workbook(io.BytesIO(book([ROWS[0], ["a", 1, 1, 9], ["b", 1, 1, 5]])))
    ws = wb["数据"]
    ws["D2"], ws["D3"], ws["A2"].hyperlink = "=9", "=5", "https://example.com/"
    png = io.BytesIO()
    Image.new("RGB", (9, 9), "red").save(png, "PNG")
    ws.add_image(Picture(png), "F2")

    def fake(data, should_stop=None, ext=".xlsx"):
        done = openpyxl.load_workbook(io.BytesIO(data))
        for cell in done["数据"]["D"][1:]:
            cell.value = int(cell.value.lstrip("="))
        return saved(done), []
    monkeypatch.setattr(sheet_values, "with_results", fake)
    new, _ = W.edit_xlsx(saved(wb), [{"op": "sort", "by": [{"col": "D"}]}, {"op": "sort", "by": [{"col": "D"}, {"col": "A"}]}])
    import re
    import zipfile
    with zipfile.ZipFile(io.BytesIO(new)) as z:
        xml = z.read("xl/worksheets/sheet1.xml").decode()
        assert re.findall(r'<hyperlink [^>]*ref="(\w+)"', xml) == ["A3"] and len([n for n in z.namelist() if "/media/" in n]) == 1


def test_a_range_over_the_header_of_a_table_is_refused():
    from openpyxl.worksheet.table import Table
    wb = openpyxl.load_workbook(io.BytesIO(book([["标题", None], ["a", "b"], ["y", 1], ["x", 2]], header=False)))
    wb["数据"].add_table(Table(displayName="表1", ref="A2:B4"))
    with pytest.raises(W.DocError, match="表头或汇总行"):
        W.edit_xlsx(saved(wb), [{"op": "sort", "range": "A1:B4", "by": ["A"]}])
    ws = edit(saved(wb), {"op": "sort", "range": "A2:B4", "by": ["A"]})[0]["数据"]
    assert [r[0] for r in table(ws)] == ["标题", "a", "x", "y"]


# ── 筛选 ──

def hidden(ws):
    return [r for r, d in ws.row_dimensions.items() if d.hidden]


def test_filter_hides_the_rest_and_can_be_taken_off():
    data = W.edit_xlsx(book(), [{"op": "filter", "where": {"A": ["北京", "广州"], "B": [9, None]}}])[0]
    ws = openpyxl.load_workbook(io.BytesIO(data))["数据"]
    assert hidden(ws) == [2, 5] and ws.auto_filter.ref == "A1:D5"
    a, b = ws.auto_filter.filterColumn
    assert (a.colId, a.filters.filter) == (0, ["北京", "广州"]) and (b.colId, b.filters.filter, b.filters.blank) == (1, ["9"], True)
    ws = edit(data, {"op": "filter", "where": {"A": "上海"}})[0]["数据"]
    assert hidden(ws) == [3, 4, 5], "换一个条件，先前隐藏的放出来"
    ws = edit(data, {"op": "filter", "range": None})[0]["数据"]
    assert hidden(ws) == [] and ws.auto_filter.ref is None


def test_filter_refuses_what_it_cannot_match():
    rows = [["日", "价"], ["2026-01-02", 3], ["2026-01-03", 4]]
    with pytest.raises(W.DocError, match="query_table"):
        W.edit_xlsx(book(rows), [{"op": "filter", "where": {"A": ["2026-01-02"]}}])
    with pytest.raises(W.DocError, match="不在"):
        W.edit_xlsx(book(rows), [{"op": "filter", "where": {"Z": [1]}}])


# ── 格式 ──

def test_format_changes_only_what_is_asked():
    data = W.edit_xlsx(book(), [{"op": "format", "range": "A2:B3", "bold": True, "color": "#ff0000", "size": 14, "font": "黑体", "align": "center", "wrap": True, "number_format": "0.00", "border": True}])[0]
    ws = edit(data, {"op": "format", "range": "A2", "fill": "FFFF00", "bold": False})[0]["数据"]
    a = ws["A2"]
    assert not a.font.b and a.font.color.rgb == "FFFF0000" and a.font.sz == 14 and a.font.name == "黑体" and a.font.scheme is None, "没提到的不变"
    assert a.fill.fgColor.rgb == "FFFFFF00" and a.alignment.horizontal == "center" and a.alignment.wrap_text and a.number_format == "0.00" and a.border.left.style == "thin"
    assert ws["B3"].font.b and ws["B3"].fill.fill_type is None and not ws["C2"].font.b and ws["A1"].font.b
    ws = edit(data, {"op": "format", "range": "A2:B3", "border": False, "color": None, "number_format": None})[0]["数据"]
    assert not ws["A2"].border.left and ws["A2"].font.color is None and ws["A2"].number_format == "General" and ws["A2"].font.b


def test_widths_heights_hidden():
    wb = openpyxl.load_workbook(io.BytesIO(book()))
    dims = wb["数据"].column_dimensions
    for letter in "ABCD":
        del dims[letter]
    dims["B"].width, dims["B"].min, dims["B"].max = 12, 2, 6              # Excel 常把几列合成一条
    data = saved(wb)
    ws = edit(data, {"op": "format", "range": "C:C", "width": 30}, {"op": "format", "range": "2:3", "height": 28}, {"op": "format", "range": "E:E", "hidden": True}, {"op": "format", "range": "5:5", "hidden": True})[0]["数据"]
    widths = {}
    for letter, d in ws.column_dimensions.items():
        widths.update({i: (d.width, d.hidden) for i in range(d.min, d.max + 1)})
    assert widths == {2: (12, False), 3: (30, False), 4: (12, False), 5: (12, True), 6: (12, False)}
    assert ws.row_dimensions[2].height == 28 and ws.row_dimensions[4].height is None and hidden(ws) == [5]


@pytest.mark.parametrize("change, words", [
    ({"range": "A1"}, "没说要改什么"), ({"range": "A1", "colour": "FF0000"}, "colour"), ({"range": "A1", "color": "红"}, "6 位"), ({"range": "A1", "align": "middle"}, "align"), ({"range": "?", "bold": True}, "range"),
    ({"range": "A1", "size": 0}, "size"), ({"range": "2:3", "width": 9}, "width"), ({"range": "B:B", "height": 9}, "height"), ({"range": "A1:B2", "hidden": True}, "hidden"), ({"range": "A1:XFD1048576", "bold": True}, "太大"),
    ({"range": "A1", "number_format": '0.0"元'}, "引号"), ({"range": "A1", "number_format": "[红色0"}, "方括号"), ({"range": "A1", "number_format": "0.0kg"}, "加引号"), ({"range": "A1", "number_format": "0;0;0;@;0"}, "四段")])
def test_bad_formats_say_so(change, words):
    with pytest.raises(W.DocError, match=words):
        W.edit_xlsx(book(), [{"op": "format", **change}])


@pytest.mark.parametrize("text", ["General", "0.00%", "#,##0.00", "yyyy-mm-dd hh:mm:ss", 'yyyy"年"m"月"', "yyyy年m月d日", '0.0"kg"', "[Red]-0.0;[蓝色]0", "[$-804]aaaa", "0.00E+00", "@", "[h]:mm", "h:mm AM/PM", '_(* #,##0_);_(* (#,##0);_(* "-"_);_(@_)', "¥#,##0", "0.0,,\"M\"", "# ?/?", "0.00元", "\\k0"])
def test_ordinary_number_formats_pass(text):
    assert O._bad_number_format(text) == ""


# ── 合并、冻结、图表 ──

def test_merge_never_drops_content():
    with pytest.raises(W.DocError, match="B1、C1"):
        W.edit_xlsx(book(), [{"op": "merge", "range": "A1:C1"}])
    data = W.edit_xlsx(book(), [{"op": "merge", "range": "F1:G2"}])[0]
    with pytest.raises(W.DocError, match="重叠"):
        W.edit_xlsx(data, [{"op": "merge", "range": "G2:H3"}])
    ws = edit(data, {"op": "unmerge", "range": "F1"}, {"op": "set", "cell": "G2", "value": 1})[0]["数据"]
    assert not ws.merged_cells.ranges and ws["G2"].value == 1
    for change, words in (({"op": "unmerge", "range": "A1:B2"}, "没有合并"), ({"op": "merge", "range": "A9"}, "一块"), ({"op": "set", "cell": "F1", "rows": [["a", "b"]]}, "合并单元格里面")):
        with pytest.raises(W.DocError, match=words):
            W.edit_xlsx(data, [change])


def test_freeze():
    ws, said = edit(book(), {"op": "freeze", "cell": "C2"})
    assert ws["数据"].freeze_panes == "C2" and "前 1 行和前 2 列" in said[0]
    assert edit(book(), {"op": "freeze", "cell": None})[0]["数据"].freeze_panes is None


def test_new_charts_do_not_cover_old_ones():
    spec = {"op": "add_chart", "chart": {"type": "column", "data": "B1:B5", "categories": "A2:A5"}}
    ws = edit(book(charts=[{"type": "line", "data": "B1:B5"}]), spec, spec, {"op": "add_chart", "chart": {"type": "pie", "data": "B1:B5", "anchor": "A30"}})[0]["数据"]
    at = [(c.anchor._from.col, c.anchor._from.row) for c in ws._charts]
    assert at[0] == (5, 1) and at[1][1] >= 18 and at[2][1] >= at[1][1] + 17 and at[3] == (0, 29)


# ── 整个工具 ──

def test_changes_a_text_diff_cannot_show_are_on_the_card(tmp_path, monkeypatch):
    """只改格式时文字对比是空的，用户不知道自己在同意什么。"""
    from src import tools_edit, tools_office
    path = tmp_path / "a.xlsx"
    path.write_bytes(book())
    seen = []
    monkeypatch.setattr(tools_edit, "_confirm_file_write", lambda full, old, new, *a, **k: (seen.append((old, new)), (False, "不行"))[1])
    monkeypatch.setattr(tools_office, "_with_results", lambda data, ext, before=None: (data, []))
    tools_office.edit_excel.invoke({"path": str(path), "changes": [{"op": "set", "cell": "B2", "value": 6}, {"op": "format", "range": "A1:B1", "fill": "FF0000"}, {"op": "freeze", "cell": "B2"}]})
    ((old, new),) = seen
    extra = [line for line in new.splitlines() if line not in old.splitlines()]
    assert len(extra) == 3 and "fill=FF0000" in extra[1] and "冻结" in extra[2]


def test_deleting_a_sheet_that_is_still_used_is_said():
    data, _ = W.edit_xlsx(book(), [{"op": "add_sheet", "name": "汇总", "rows": [["=数据!B2"]]}])
    assert any("#REF!" in line for line in edit(data, {"op": "delete_sheet", "sheet": "数据"})[1])
    assert len(edit(data, {"op": "delete_sheet", "sheet": "汇总"})[1]) == 1


def test_unknown_op_lists_all_of_them():
    with pytest.raises(W.DocError) as e:
        W.edit_xlsx(book(), [{"op": "explode"}])
    assert all(op in str(e.value) for op in O.OPS)


def test_the_tool_text_names_every_op():
    """工具说明里漏了的，模型就不知道有。"""
    from src.tools_office import edit_excel
    text = str(edit_excel.args)
    assert not [op for op in O.OPS if f'"{op}"' not in text] and not [k for k in O._LOOKS | O._SIZES if k not in text]


def test_whole_columns_can_be_cleared():
    ws = edit(book(), {"op": "clear", "range": "D:D"})[0]["数据"]
    assert [c.value for c in ws["D"]] == [None] * 5 and ws["C5"].value == 1


# ── 审查出来的（2026-12-26）──

def test_big_numbers_are_told_apart():
    """以前只留 6 位数字比：筛 1234567，1234568 也留下了，存进文件的条件是 1.23457e+06。"""
    wb = openpyxl.Workbook()
    for v in ("编号", 1234567, 1234568, 0.1 + 0.2, 1e-7):
        wb.active.append([v])
    data = saved(wb)
    ws = edit(data, {"op": "filter", "where": {"A": 1234567}})[0].active
    assert [ws.row_dimensions[r].hidden for r in range(2, 6)] == [False, True, True, True]
    assert [f for c in ws.auto_filter.filterColumn for f in c.filters.filter] == ["1234567"]
    assert not edit(data, {"op": "filter", "where": {"A": 0.3}})[0].active.row_dimensions[4].hidden


def test_formatting_cells_nobody_wrote_in():
    wb = openpyxl.Workbook()
    wb.active["A1"], wb.active["C3"] = "a", "b"
    ws = edit(saved(wb), {"op": "format", "range": "A1:C3", "border": True}, {"op": "format", "range": "5:5", "bold": True})[0].active
    assert ws["B2"].border.left.style == "thin" and ws["A1"].border.left.style == "thin"


def test_a_number_in_a_date_cell_stays():
    """格式设成日期、里面敲的是 20260105：读进来就成了 #VALUE!，改别的格子一存，原来的数就没了。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"], ws["A2"], ws["A3"], ws["B1"] = 20260105, 1.5e9, dt.datetime(2026, 1, 5), "x"
    for c in ("A1", "A2"):
        ws[c].number_format = "yyyy/m/d"
    import zipfile
    new = W.edit_xlsx(saved(wb), [{"op": "set", "cell": "B1", "value": "y"}])[0]
    text = zipfile.ZipFile(io.BytesIO(new)).read("xl/worksheets/sheet1.xml").decode()
    assert "<v>20260105</v>" in text and "1500000000" in text and "#VALUE!" not in text


def test_many_such_cells_do_not_take_minutes():
    """一格一格从头搜：5000 行要半分钟。"""
    import time
    from openpyxl.styles import NamedStyle
    wb = openpyxl.Workbook()
    wb.add_named_style(NamedStyle("d", number_format="yyyy/m/d"))
    for i in range(6000):
        wb.active.append([20260101 + i, i])
        wb.active.cell(i + 1, 1).number_format = "yyyy/m/d"
    data = saved(wb)
    begin = time.monotonic()
    ws = W._load_xlsx(data, ".xlsx").active
    assert time.monotonic() - begin < 8 and [ws.cell(r, 1).value for r in (1, 6000)] == [20260101, 20266100] and ws["B2"].value == 1
