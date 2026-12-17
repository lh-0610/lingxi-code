"""数字放不下的列加宽（sheet_widths）。估得准不准在真 Excel 上核对，见 test_office_real.py。"""
import io
import time
import zipfile

import openpyxl
import pytest
from openpyxl.styles import Alignment, Font

from src import doc_writers as W
from src import sheet_values, sheet_widths, tools
from test_office_tools import bound_session, workspace  # noqa: F401


def book(cells, widths=None, setup=None, title="表"):
    """cells: {地址: 值 或 (值, 数字格式)}"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    for ref, value in cells.items():
        value, fmt = value if isinstance(value, tuple) else (value, None)
        ws[ref] = value
        if fmt:
            ws[ref].number_format = fmt
    for letter, width in (widths or {}).items():
        ws.column_dimensions[letter].width = width
    if setup:
        setup(ws)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def widths_of(data, sheet=None):
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb[sheet] if sheet else wb.active
    return {k: d.width for k, d in ws.column_dimensions.items()}


@pytest.mark.parametrize("value, fmt, shown", [
    (1234567.891, "#,##0.00", "1,234,567.89"),
    (-1234567.891, "#,##0.00", "-1,234,567.89"),
    (999.999, "#,##0.00", "1,000.00"),
    (-5, "#,##0.00;(#,##0.00)", "(5.00)"),
    (0, '0.00;-0.00;"-"', "-"),
    (12345678, '#,##0.0,"K"', "12,345.7K"),
    (1234, '"¥"#,##0.00', "¥1,234.00"),
    (1234, "[$¥-804]#,##0.00", "¥1,234.00"),
    (7, "000000", "000007"),
    (46373, "yyyy-mm-dd", "2026-12-17"),
    (46373.5, "yyyy-mm-dd hh:mm:ss", "2026-12-17 12:00:00"),
    (1.5, "[h]:mm", "36:00"),
    (12345.6, "0.00E+00", "1.23E+04"),
    (1234567, "General", "1234567"),
    (None, None, None),
])
def test_width_is_that_of_the_shown_text(value, fmt, shown):
    if value is None:       # 汉字按两格算
        assert sheet_widths.number_width(1234, '#,##0"元"') == len("1,234") + 2
    else:
        assert sheet_widths.number_width(value, fmt) == len(shown)


def test_conditional_formats_take_the_widest_form():
    fmt = '[>=10000]0.0,"K";0.00'
    assert sheet_widths.number_width(5, fmt) >= len("5.00")
    assert sheet_widths.number_width(123456, fmt) >= len("123.5K")


@pytest.mark.parametrize("value", [-1, 12345678901])
def test_dates_that_never_show_do_not_widen(value):
    assert sheet_widths.fit_numbers(book({"A1": (value, "yyyy-mm-dd")}, {"A": 3}))[1] == []


def test_only_the_narrow_column_changes_and_the_rest_is_untouched():
    data = book({"A1": 12, "B1": (123456789.5, "#,##0.00"), "C1": "放不下的文字不会变成井号" * 3}, {"A": 9, "B": 6, "C": 5})
    out, changes = sheet_widths.fit_numbers(data)
    assert [(i, name, letter, old) for i, name, letter, old, _new in changes] == [(0, "表", "B", 6)]
    got = widths_of(out)
    assert got["A"] == 9 and got["C"] == 5 and got["B"] == changes[0][4] >= len("123,456,789.50")
    with zipfile.ZipFile(io.BytesIO(data)) as a, zipfile.ZipFile(io.BytesIO(out)) as b:
        assert a.namelist() == b.namelist()
        assert [n for n in a.namelist() if a.read(n) != b.read(n)] == ["xl/worksheets/sheet1.xml"]


def test_wide_enough_returns_the_same_bytes():
    data = book({"A1": 12, "B1": 3.5}, {"A": 9, "B": 9})
    out, changes = sheet_widths.fit_numbers(data)
    assert out is data and changes == []


def test_column_without_a_width_uses_the_default():
    assert sheet_widths.fit_numbers(book({"A1": (1234, "#,##0")}))[1] == []
    out, changes = sheet_widths.fit_numbers(book({"B1": (1234567890, "#,##0.00")}))
    assert changes[0][2] == "B" and widths_of(out)["B"] >= len("1,234,567,890.00")


def test_a_shared_width_span_is_split_and_keeps_its_attributes():
    def setup(ws):
        ws.column_dimensions["A"].min, ws.column_dimensions["A"].max = 1, 5
        ws.column_dimensions["A"].width, ws.column_dimensions["A"].outlineLevel = 4, 1
    out, changes = sheet_widths.fit_numbers(book({"C1": (1234567, "#,##0")}, setup=setup))
    xml = zipfile.ZipFile(io.BytesIO(out)).read("xl/worksheets/sheet1.xml").decode()
    cols = [dict(sheet_widths.re.findall(r'(\w+)="([^"]*)"', c)) for c in sheet_widths.re.findall(r"<col ([^>]*)/>", xml)]
    assert [(c["min"], c["max"], float(c["width"])) for c in cols] == [("1", "2", 4), ("3", "3", changes[0][4]), ("4", "5", 4)]
    assert {c["outlineLevel"] for c in cols} == {"1"}


@pytest.mark.parametrize("setup", [
    lambda ws: ws.merge_cells("A1:C1"),
    lambda ws: setattr(ws.column_dimensions["A"], "hidden", True),
    lambda ws: setattr(ws["A1"], "alignment", Alignment(shrink_to_fit=True)),
], ids=["横向合并", "隐藏的列", "缩小字体填充"])
def test_cells_that_never_show_hashes_are_skipped(setup):
    assert sheet_widths.fit_numbers(book({"A1": (123456789, "#,##0.00")}, {"A": 5}, setup))[1] == []


def test_bigger_and_wider_fonts_need_more_room():
    def need(**font):
        return sheet_widths.fit_numbers(book({"A1": (1234567890, "#,##0.00")}, {"A": 2},
                                             lambda ws: setattr(ws["A1"], "font", Font(**font))))[1][0][4]
    plain = need(name="Calibri", size=11)
    assert need(name="Calibri", size=22) > plain * 1.7
    assert need(name="微软雅黑", size=11) > plain and need(name="Verdana", size=11, bold=True) > plain * 1.3


def test_a_zero_between_the_extremes_counts():
    data = book({f"A{i}": (v, '0;-0;"还没有填数据"') for i, v in enumerate((-1, 0, 1), 1)}, {"A": 5})
    assert sheet_widths.fit_numbers(data)[1][0][4] >= 12


# ── 改已有的表格：原来就那样的列不碰 ──

TIGHT = {"A1": (1234567, "#,##0.00"), "B1": (12, "#,##0.00")}


def test_columns_as_they_were_are_left_alone():
    before = book(TIGHT, {"A": 6, "B": 6})
    after = book({**TIGHT, "B1": (7654321, "#,##0.00")}, {"A": 6, "B": 6})
    assert [c[2] for c in sheet_widths.fit_numbers(after, before)[1]] == ["B"], "A 列改之前就那样"
    assert [c[2] for c in sheet_widths.fit_numbers(after)[1]] == ["A", "B"]


def test_a_column_made_narrower_is_fitted():
    assert [c[2] for c in sheet_widths.fit_numbers(book(TIGHT, {"A": 5, "B": 9}), book(TIGHT, {"A": 6, "B": 9}))[1]] == ["A"]


def test_renamed_sheet_is_still_recognised():
    before, after = book(TIGHT, {"A": 6}), book(TIGHT, {"A": 6}, title="新名字")
    assert sheet_widths.fit_numbers(after, before)[1] == []


@pytest.mark.parametrize("rewrite", [
    lambda xml: sheet_widths.re.sub(r'<c r="(\w+)" s="(\d+)"', r'<c s="\2" r="\1"', xml),
    lambda xml: sheet_widths.re.sub(r"<(/?)(?=[a-zA-Z])", r"<\1x:", xml).replace("xmlns=", "xmlns:x="),
], ids=["属性顺序不同", "标签带前缀"])
def test_files_from_other_programs_are_compared_too(rewrite):
    """别的软件导出的写法不一样：认不出来的话，用户原来的列会被当成新的去加宽。"""
    made = book(TIGHT, {"A": 6})
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(made)) as a, zipfile.ZipFile(buf, "w") as b:
        for name in a.namelist():
            raw = a.read(name)
            if name == "xl/worksheets/sheet1.xml":
                changed = rewrite(raw.decode()).encode()
                assert changed != raw
                raw = changed
            b.writestr(name, raw)
    wb = openpyxl.load_workbook(io.BytesIO(buf.getvalue()))
    assert wb.active["A1"].value == 1234567, "改写过的仍是 openpyxl 读得了的表格"
    out = io.BytesIO()
    wb.save(out)
    assert sheet_widths.fit_numbers(out.getvalue())[1], "单看这份是要加宽的"
    assert sheet_widths.fit_numbers(out.getvalue(), buf.getvalue())[1] == []


# ── 经过工具 ──

@pytest.fixture
def total(monkeypatch):
    """合计算出来是 12345678.5。"""
    monkeypatch.setattr(sheet_values, "_compute", lambda data, formulas, dynamic, stop: (
        "Excel", {key: ("n", "12345678.5") for key in formulas}, {}))


ROWS = [["项目", "额"], ["甲", 6000000], ["乙", 6345678.5], ["合计", "=SUM(B2:B3)"]]


def write(path, **extra):
    return tools.write_excel.invoke({"path": str(path), "sheets": [{"name": "账", "rows": ROWS, "formats": {"B": "#,##0.00"}, **extra}]})


def test_total_fits_in_a_new_workbook(bound_session, workspace, total):  # noqa: F811
    out = write(workspace / "a.xlsx")
    assert "已生成" in out and "加宽" not in out, "自动定的列宽不用说"
    assert widths_of((workspace / "a.xlsx").read_bytes())["B"] >= len("12,345,678.50")


def test_width_the_model_chose_is_widened_and_said(bound_session, workspace, total):  # noqa: F811
    out = write(workspace / "a.xlsx", widths={"B": 6})
    assert "已经加宽：「账」B 列 6 → " in out
    assert widths_of((workspace / "a.xlsx").read_bytes())["B"] >= len("12,345,678.50")


def test_edit_widens_only_what_it_made_too_narrow(bound_session, workspace, total):  # noqa: F811
    path = workspace / "a.xlsx"
    path.write_bytes(book({**TIGHT, "C1": 5}, {"A": 6, "B": 6, "C": 6}, title="账"))
    out = tools.edit_excel.invoke({"path": str(path), "changes": [{"op": "set", "cell": "C2", "value": 123456789012}]})
    assert "「账」C 列 6 → " in out and "A 列" not in out
    got = widths_of(path.read_bytes())
    assert got["A"] == 6 and got["B"] == 6 and got["C"] > 11


def test_failure_never_blocks_writing(bound_session, workspace, total, monkeypatch):  # noqa: F811
    def broken(*a):
        raise ValueError("坏了")
    monkeypatch.setattr(sheet_widths, "fit_numbers", broken)
    assert "已生成" in write(workspace / "a.xlsx") and (workspace / "a.xlsx").exists()


def test_two_hundred_thousand_cells_are_quick():
    data, _ = W.build_xlsx([{"name": "大", "rows": [[i * 7.5 + c for c in range(10)] for i in range(20000)]}])
    started = time.perf_counter()
    sheet_widths.fit_numbers(data, data)
    assert time.perf_counter() - started < 10
