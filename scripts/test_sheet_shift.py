"""插删行列时引用怎么跟着挪（src/sheet_shift.py）。预期都是 2026-12-26 让真 Excel 做同样的事抄下来的；真 Excel 逐项比在 test_office_real.py。"""
import io

import pytest

from src import doc_writers as W
from src import sheet_shift as S
from test_sheet_ops import saved

openpyxl = pytest.importorskip("openpyxl")
INS1, INS2 = S.Op("row", 5, 1), S.Op("row", 5, 2)
DEL1, DEL2 = S.Op("row", 5, 1, True), S.Op("row", 5, 2, True)
COL, NOCOL = S.Op("col", 3, 1), S.Op("col", 1, 1, True)


@pytest.mark.parametrize("formula, ins1, ins2, del1, del2, col, nocol", [
    ("A5", "A6", "A7", "#REF!", "#REF!", "A5", "#REF!"),
    ("$A$5", "$A$6", "$A$7", "#REF!", "#REF!", "$A$5", "#REF!"),
    ("A4", "A4", "A4", "A4", "A4", "A4", "#REF!"),
    ("SUM(A2:A8)", "SUM(A2:A9)", "SUM(A2:A10)", "SUM(A2:A7)", "SUM(A2:A6)", "SUM(A2:A8)", "SUM(#REF!)"),
    ("SUM(A5:A8)", "SUM(A6:A9)", "SUM(A7:A10)", "SUM(A5:A7)", "SUM(A5:A6)", "SUM(A5:A8)", "SUM(#REF!)"),
    ("SUM(A5:A6)", "SUM(A6:A7)", "SUM(A7:A8)", "SUM(A5:A5)", "SUM(#REF!)", "SUM(A5:A6)", "SUM(#REF!)"),
    ("SUM(A6:A5)", "SUM(A6:A7)", "SUM(A7:A8)", "SUM(A5:A5)", "SUM(#REF!)", "SUM(A5:A6)", "SUM(#REF!)"),
    ("SUM(A:A)", "SUM(A:A)", "SUM(A:A)", "SUM(A:A)", "SUM(A:A)", "SUM(A:A)", "SUM(#REF!)"),
    ("SUM(5:6)", "SUM(6:7)", "SUM(7:8)", "SUM(5:5)", "SUM(#REF!)", "SUM(5:6)", "SUM(5:6)"),
    ("INDEX(A2:C8,3,1)", "INDEX(A2:C9,3,1)", "INDEX(A2:C10,3,1)", "INDEX(A2:C7,3,1)", "INDEX(A2:C6,3,1)", "INDEX(A2:D8,3,1)", "INDEX(A2:B8,3,1)"),
    ('"A5"&A5', '"A5"&A6', '"A5"&A7', '"A5"&#REF!', '"A5"&#REF!', '"A5"&A5', '"A5"&#REF!'),
    ("SUM(A2:A8 A5:C5)", "SUM(A2:A9 A6:C6)", "SUM(A2:A10 A7:C7)", "SUM(A2:A7 #REF!)", "SUM(A2:A6 #REF!)", "SUM(A2:A8 A5:D5)", "SUM(#REF! A5:B5)"),
    ("SUM(A5:A1048576)", "SUM(A6:A1048576)", "SUM(A7:A1048576)", "SUM(A5:A1048576)", "SUM(A5:A1048576)", "SUM(A5:A1048576)", "SUM(#REF!)"),
    ("SUM(数据!$A$2:$A$8)", "SUM(数据!$A$2:$A$9)", "SUM(数据!$A$2:$A$10)", "SUM(数据!$A$2:$A$7)", "SUM(数据!$A$2:$A$6)", "SUM(数据!$A$2:$A$8)", "SUM(数据!#REF!)")])
def test_like_excel(formula, ins1, ins2, del1, del2, col, nocol):
    assert [S.shift_formula(formula, op, "数据", True) for op in (INS1, INS2, DEL1, DEL2, COL, NOCOL)] == [ins1, ins2, del1, del2, col, nocol]


@pytest.mark.parametrize("formula", [
    '"第A9行"', "LOG10(3)", "别的!A9", "'[账.xlsx]数据'!A9", "[1]数据!A9", "表1[A9]", "表1[[#This Row],[A9]]", "XYZ2024", "名字9", "A9_x", "_A9", "#REF!", "#N/A", "TRUE", "1E9", "数据2!A9", "一月:三月!A9", "A9.x", "ATAN2(1,2)"])
def test_things_that_only_look_like_a_cell_stay(formula):
    assert S.shift_formula(formula, INS1, "数据", True) == formula


def test_sheet_names():
    assert S.shift_formula("'月度 数据'!A9+'it''s'!A9+A9", INS1, "月度 数据", False) == "'月度 数据'!A10+'it''s'!A9+A9"
    assert S.shift_formula("'it''s'!A9", INS1, "it's", False) == "'it''s'!A10"
    assert S.shift_formula("sales!A9", INS1, "Sales", False) == "sales!A10"


def test_several_sheets_at_once_are_reported():
    seen = []
    S.shift_formula("SUM(一月:三月!A9)+SUM('1 月:3 月'!A9)", INS1, "数据", True, seen.append)
    assert seen == ["一月:三月!A9", "'1 月:3 月'!A9"]


@pytest.mark.parametrize("op, expected", [
    (INS1, [("A2:A5", ["$A6>1"]), ("A6:A9", ["$A9>1"])]),
    (INS2, [("A2:A6", ["$A7>1"]), ("A7:A10", ["$A10>1"])]),
    (DEL1, [("A2", ["#REF!>1"]), ("A3:A4", ["$A5>1"]), ("A5:A7", ["$A8>1"])]),
    (DEL2, [("A2:A3", ["#REF!>1"]), ("A4", ["$A5>1"]), ("A5:A6", ["$A8>1"])])])
def test_a_rule_read_per_cell_is_cut_where_it_must_be(op, expected):
    """A2:A8 上的 =$A5>1：每一格看下面第三行。"""
    assert S.shift_pieces("A2:A8", ["$A5>1"], op, "数据") == expected


def test_a_rule_that_does_not_care_stays_whole():
    assert S.shift_pieces("D2:D8", ["$A$2:$A$8", ""], INS1, "数据") == [("D2:D9", ["$A$2:$A$9", ""])]
    assert S.shift_pieces("D2:D8 F1", [], INS1, "数据") == [("D2:D9", []), ("F1", [])]
    assert S.shift_pieces("A5:A6", ["A5>1"], DEL2, "数据") == []


@pytest.mark.parametrize("at, side, where, formula", [(9, "above", "A2:A9", "A2>1"), (9, "below", "A2:A8", "A2>1"), (2, "below", "A2:A9", "A2>1"), (2, "above", "A3:A9", "A3>1")])
def test_new_rows_at_the_edge_follow_their_side(at, side, where, formula):
    assert S.shift_pieces("A2:A8", ["A2>1"], S.Op("row", at, 1), "数据", side) == [(where, [formula])]


# ── 整张表 ──

def book(rows=8, **spec):
    return W.build_xlsx([{"name": "数据", "rows": [["月", "量", "价"]] + [[f"{i}月", i, i * 2] for i in range(1, rows)], **spec}])[0]


def edit(data, *changes):
    new, said = W.edit_xlsx(data, list(changes))
    return openpyxl.load_workbook(io.BytesIO(new)), said


def column(ws, letter="A"):
    return [c.value for c in ws[letter]]


def test_rows_go_in_and_out():
    wb, said = edit(book(), {"op": "insert_rows", "row": 3, "rows": [["新", 0, "=B3*2"]]}, {"op": "delete_rows", "row": 5, "count": 2})
    assert column(wb["数据"]) == ["月", "1月", "新", "2月", "5月", "6月", "7月"] and wb["数据"]["C3"].value == "=B3*2" and len(said) == 2


def test_columns_go_in_and_out_with_their_widths():
    wb, _ = edit(book(widths={"B": 33}), {"op": "insert_cols", "col": "b", "rows": [["备注"], ["x"]]}, {"op": "delete_cols", "col": "A"})
    ws = wb["数据"]
    assert [c.value for c in ws[1]] == ["备注", "量", "价"] and ws.column_dimensions["B"].width == 33


def test_total_that_misses_the_new_row_is_said():
    """插在合计行上面，=SUM 不会自己变大：Excel 也这样，不说谁也看不出来。"""
    data, _ = W.edit_xlsx(book(), [{"op": "append_rows", "rows": [["合计", "=SUM(B2:B8)", "=SUM(C2:C8)"]]}])
    wb, said = edit(data, {"op": "insert_rows", "row": 9, "rows": [["8月", 8, 8]]})
    assert wb["数据"]["B10"].value == "=SUM(B2:B8)" and "没算进" in said[1] and "数据!B10" in said[1] and "数据!C10" in said[1]
    wb, said = edit(data, {"op": "insert_rows", "row": 5})
    assert wb["数据"]["B10"].value == "=SUM(B2:B9)" and len(said) == 1, "插在中间的算进去了，不用说"
    assert "没算进" in edit(data, {"op": "insert_rows", "row": 2})[1][1], "插在第一行数据前面也一样"


def test_only_ranges_that_stop_at_the_edge_are_said_and_once():
    data, _ = W.edit_xlsx(book(), [{"op": "append_rows", "rows": [["合计", "=SUM(B2:B8)+SUM(C2:C8)", "=B8"]]}])
    said = edit(data, {"op": "insert_rows", "row": 9})[1][1]
    assert said.count("数据!B10") == 1 and "C10" not in said, "=B8 指的是那一格，不是没算进去"


def test_the_only_data_row_is_followed_and_the_top_follows_nobody():
    from openpyxl.formatting.rule import CellIsRule
    ws = edit(book(rows=2), {"op": "insert_rows", "row": 2})[0]["数据"]
    assert not ws["A2"].font.b, "只有一行数据也认得出哪行是表头"
    wb = openpyxl.load_workbook(io.BytesIO(book(header=False)))
    wb["数据"].conditional_formatting.add("B1:B8", CellIsRule(operator="greaterThan", formula=["3"]))
    buf = io.BytesIO()
    wb.save(buf)
    (block,) = edit(buf.getvalue(), {"op": "insert_rows", "row": 1})[0]["数据"].conditional_formatting
    assert str(block.sqref) == "B2:B9"


def test_several_sheets_at_once_only_when_it_matters():
    data = W.build_xlsx([{"name": n, "rows": [["x"], [1], [2], ["=SUM(一:二!A3)"]] if n == "总" else [["x"], [1], [2]]} for n in ("总", "一", "二", "三")])[0]
    assert any("一:二!A3" in line for line in edit(data, {"op": "insert_rows", "sheet": "二", "row": 2})[1])
    for change in ({"op": "insert_rows", "sheet": "三", "row": 2}, {"op": "insert_rows", "sheet": "一", "row": 4}):
        assert not any("一:二" in line for line in edit(data, change)[1])


def test_new_row_looks_like_data_not_like_the_header():
    data, _ = W.edit_xlsx(book(formats={"B": "0.0"}), [{"op": "format", "range": "2:2", "height": 30}])
    ws = edit(data, {"op": "insert_rows", "row": 2})[0]["数据"]
    assert not ws["A2"].font.b and ws["B2"].number_format == "0.0" and ws["A1"].font.b and ws.row_dimensions[2].height == 30
    ws = edit(data, {"op": "insert_rows", "row": 1})[0]["数据"]
    assert not ws["A1"].font.b and ws["A2"].font.b, "插在最前面的什么都不带"


def test_deleted_targets_are_listed():
    data, _ = W.edit_xlsx(book(), [{"op": "add_sheet", "name": "汇总", "rows": [["=数据!B3"], ["=数据!B4"]]}])
    wb, said = edit(data, {"op": "delete_rows", "sheet": "数据", "row": 3})
    assert column(wb["汇总"]) == ["=数据!#REF!", "=数据!B3"] and "1 处" in said[1] and "汇总!A1" in said[1]


def test_names_print_area_filter_freeze_breaks():
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.pagebreak import Break
    wb = openpyxl.load_workbook(io.BytesIO(book()))
    ws = wb["数据"]
    wb.defined_names["量"] = DefinedName("量", attr_text="数据!$B$2:$B$8")
    ws.print_area, ws.print_title_rows, ws.freeze_panes = "A1:C8", "1:1", "B2"
    ws.row_breaks.append(Break(id=4))
    ws.row_dimensions[6].hidden = True
    buf = io.BytesIO()
    wb.save(buf)
    wb, _ = edit(buf.getvalue(), {"op": "insert_rows", "row": 1, "count": 2}, {"op": "delete_rows", "row": 5})
    ws = wb["数据"]
    assert wb.defined_names["量"].attr_text == "数据!$B$4:$B$9" and ws.print_area == "'数据'!$A$3:$C$9" and ws.print_title_rows == "$3:$3"
    assert ws.auto_filter.ref == "A3:C9" and ws.freeze_panes == "B4" and [b.id for b in ws.row_breaks.brk] == [5] and ws.row_dimensions[7].hidden
    ws = edit(buf.getvalue(), {"op": "delete_rows", "row": 1})[0]["数据"]
    assert ws.auto_filter.ref is None and ws.freeze_panes == "B2", "冻住的那行删了，Excel 也还冻一行"


def test_chart_follows_its_data_and_its_place():
    data = book(charts=[{"type": "column", "data": "B1:B8", "categories": "A2:A8", "anchor": "E6"}])
    wb, said = edit(data, {"op": "insert_rows", "row": 4, "count": 2})
    chart = wb["数据"]._charts[0]
    assert chart.series[0].val.numRef.f == "'数据'!$B$2:$B$10" and chart.anchor._from.row == 7 and len(said) == 1
    assert "图表" in edit(data, {"op": "insert_rows", "row": 9})[1][1], "图表也没算进新行"


def test_merged_cells_and_links():
    from openpyxl.comments import Comment
    wb = openpyxl.load_workbook(io.BytesIO(book()))
    ws = wb["数据"]
    ws["A6"].comment, ws["A7"].hyperlink = Comment("看这", "我"), "https://example.com/"
    ws["B5"].value = ws["C5"].value = ws["C6"].value = ws["B6"].value = None
    ws.merge_cells("B5:C6")
    buf = io.BytesIO()
    wb.save(buf)
    ws = edit(buf.getvalue(), {"op": "insert_rows", "row": 6})[0]["数据"]
    assert [str(m) for m in ws.merged_cells.ranges] == ["B5:C7"] and ws["A7"].comment.text == "看这" and ws["A8"].hyperlink.ref == "A8"
    ws = edit(buf.getvalue(), {"op": "delete_rows", "row": 5, "count": 3})[0]["数据"]
    assert not ws.merged_cells.ranges and not [c for row in ws.iter_rows() for c in row if c.hyperlink or c.comment]


def table_book(totals=0):
    from openpyxl.worksheet.filters import AutoFilter
    from openpyxl.worksheet.table import Table
    wb = openpyxl.load_workbook(io.BytesIO(book()))
    ws = wb["数据"]
    ws.auto_filter.ref = None
    ws.add_table(Table(displayName="表1", ref="A1:C6", totalsRowCount=totals or None, autoFilter=AutoFilter(ref="A1:C6")))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize("change", [
    {"op": "insert_cols", "col": "B"}, {"op": "delete_cols", "col": "B"}, {"op": "delete_rows", "row": 1}, {"op": "delete_rows", "row": 2, "count": 5}, {"op": "delete_cols", "col": "A", "count": 9}])
def test_tables_are_not_broken(change):
    with pytest.raises(W.DocError, match="表格格式"):
        W.edit_xlsx(table_book(), [change])


def test_tables_grow_and_shrink_by_rows():
    ws = edit(table_book(), {"op": "insert_rows", "row": 3}, {"op": "insert_cols", "col": "A"})[0]["数据"]
    assert ws.tables["表1"].ref == ws.tables["表1"].autoFilter.ref == "B1:D7"
    assert edit(table_book(), {"op": "delete_rows", "row": 3, "count": 2}, {"op": "insert_cols", "col": "D"})[0]["数据"].tables["表1"].ref == "A1:C4"
    with pytest.raises(W.DocError, match="汇总行"):
        W.edit_xlsx(table_book(totals=1), [{"op": "delete_rows", "row": 6}])


def test_array_formulas_cannot_be_cut():
    from openpyxl.worksheet.formula import ArrayFormula
    wb = openpyxl.load_workbook(io.BytesIO(book()))
    wb["数据"]["E3"] = ArrayFormula("E3:E5", "=B3:B5*2")
    buf = io.BytesIO()
    wb.save(buf)
    for change in ({"op": "insert_rows", "row": 4}, {"op": "delete_rows", "row": 5, "count": 2}):
        with pytest.raises(W.DocError, match="数组公式"):
            W.edit_xlsx(buf.getvalue(), [change])
    value = edit(buf.getvalue(), {"op": "insert_rows", "row": 3})[0]["数据"]["E4"].value
    assert value.ref == "E4:E6" and value.text == "=B4:B6*2"


def test_rules_keep_their_looks():
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = openpyxl.load_workbook(io.BytesIO(book()))
    ws = wb["数据"]
    ws.conditional_formatting.add("B2:B8", FormulaRule(formula=["B2>$B$8"], fill=PatternFill("solid", bgColor="FF0000"), stopIfTrue=True))
    other = wb.create_sheet("别的")
    other.conditional_formatting.add("A1:A3", FormulaRule(formula=["数据!$B$8>1"], fill=PatternFill("solid", bgColor="00FF00")))
    dv = DataValidation(type="list", formula1="数据!$A$2:$A$8", errorTitle="不行")
    dv.add("A1:A3")
    other.add_data_validation(dv)
    buf = io.BytesIO()
    wb.save(buf)
    wb, _ = edit(buf.getvalue(), {"op": "insert_rows", "sheet": "数据", "row": 4})
    (block,) = wb["数据"].conditional_formatting
    (rule,) = block.rules
    assert str(block.sqref) == "B2:B9" and rule.formula == ["B2>$B$9"] and rule.dxf.fill.bgColor.rgb == "00FF0000" and rule.stopIfTrue
    (block,) = wb["别的"].conditional_formatting
    (dv,) = wb["别的"].data_validations.dataValidation
    assert block.rules[0].formula == ["数据!$B$9>1"] and dv.formula1 == "数据!$A$2:$A$9" and dv.errorTitle == "不行"


def test_the_edge_of_the_sheet():
    wb = openpyxl.Workbook()
    wb.active["A1048576"] = "底"
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(W.DocError, match="挤出"):
        W.edit_xlsx(buf.getvalue(), [{"op": "insert_rows", "row": 1}])


@pytest.mark.parametrize("change, words", [
    ({"op": "insert_rows"}, "row 要写成"), ({"op": "insert_rows", "row": 0}, "row 要写成"), ({"op": "insert_rows", "row": 2, "count": 0}, "count"), ({"op": "delete_cols", "col": "3"}, "列字母"),
    ({"op": "delete_cols", "col": "XFE"}, "列字母"), ({"op": "insert_rows", "row": 2, "rows": ["a"]}, "二维"), ({"op": "delete_rows", "row": True}, "row 要写成")])
def test_wrong_arguments_say_so(change, words):
    with pytest.raises(W.DocError, match=words) as e:
        W.edit_xlsx(book(), [change])
    assert "第 1 个改动" in str(e.value)


# ── 审查出来的（2026-12-26）──

def test_how_much_is_frozen_is_not_where_it_was_scrolled_to():
    """冻一行、滚到第 50 行存的表：以前插一行，就变成冻住 50 行，屏幕上只剩冻住的，滚不动了。"""
    from openpyxl.worksheet.views import Pane

    def frozen(*changes, top=None, **pane):
        wb = openpyxl.Workbook()
        ws = wb.active
        for r in range(1, 80):
            ws.append([r])
        ws.sheet_view.pane = Pane(state="frozen", activePane="bottomLeft", **pane)
        if top:
            ws.sheet_view.topLeftCell = top
        got = openpyxl.load_workbook(io.BytesIO(W.edit_xlsx(saved(wb), list(changes))[0])).active.sheet_view
        return got.pane.ySplit, got.pane.topLeftCell, got.topLeftCell
    add, drop = {"op": "insert_rows", "row": 5}, {"op": "delete_rows", "row": 1}
    assert frozen(add, ySplit=1, topLeftCell="A50") == (1, "A51", None)
    assert frozen({"op": "insert_rows", "row": 1}, ySplit=2, topLeftCell="A3") == (3, "A4", None)
    assert frozen(drop, ySplit=1, topLeftCell="A2") == (1, "A2", None), "冻住的那行删了，Excel 也还冻一行"
    assert frozen(add, ySplit=2, topLeftCell="A40", top="A10") == (2, "A41", "A11"), "冻的时候上面有几行没露出来"


def test_print_areas_of_a_sheet_with_a_comma_in_its_name():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "一,二"
    ws.append([1])
    ws.print_area = "A1:B2,D1:E5"
    got = openpyxl.load_workbook(io.BytesIO(W.edit_xlsx(saved(wb), [{"op": "insert_rows", "row": 2}])[0])).active.print_area
    assert str(got).replace("'一,二'!", "").replace("$", "") == "A1:B3,D1:E6"


def test_what_new_rows_of_a_table_will_be_filled_with():
    """表格的计算列公式存在表格自己那里：不跟着挪、不跟着改名，格子里看着对，以后新加的行就算错。"""
    from openpyxl.worksheet.table import Table, TableFormula
    wb = openpyxl.Workbook()
    ws, far = wb.active, wb.create_sheet("参数")
    ws.title = "表"
    for row in (["a", "b"], [1, "=参数!$B$5*A2"], [2, "=参数!$B$5*A3"]):
        ws.append(row)
    far["B5"] = 3
    t = Table(displayName="T1", ref="A1:B3")
    t._initialise_columns()
    for column, name in zip(t.tableColumns, ("a", "b")):
        column.name = name
    t.tableColumns[1].calculatedColumnFormula = TableFormula(attr_text="参数!$B$5*T1[[#This Row],[a]]")
    ws.add_table(t)
    new = openpyxl.load_workbook(io.BytesIO(W.edit_xlsx(saved(wb), [{"op": "insert_rows", "sheet": "参数", "row": 2}, {"op": "rename_sheet", "sheet": "参数", "new_name": "配置"}])[0]))
    assert new["表"].tables["T1"].tableColumns[1].calculatedColumnFormula.attr_text == "配置!$B$6*T1[[#This Row],[a]]" and new["表"]["B2"].value == "=配置!$B$6*A2"


def test_pivot_tables_on_other_sheets_keep_their_source():
    """在数据表里插一行，别的表上的透视表还指着老范围：刷新一次就漏掉最后一行。"""
    from types import SimpleNamespace as N
    wb = openpyxl.Workbook()
    data = wb.active
    data.title = "数据"
    data.append([1])
    source = N(ref="A1:B4", sheet="数据", name=None)
    other = N(ref="A1:B4", sheet="别的", name=None)
    pivots = [N(cache=N(cacheSource=N(worksheetSource=s))) for s in (source, source, other, N(ref=None, sheet=None, name="T1"))]
    wb.create_sheet("透视")._pivots = pivots
    S._others(wb, data, S.Op("row", 3, 1, False))
    assert source.ref == "A1:B5" and other.ref == "A1:B4", "几个共用一份来源的只挪一次"
