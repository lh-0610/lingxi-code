"""把 Excel / CSV 读成能查的表（src/table_load.py）：找表头、认类型、合计行、合并的格。

要紧的不是「读得出来」，是**不悄悄算错**：每一种容易错的，看值对不对，也看说没说出来。
"""
import datetime as dt
import io
import re
import zipfile

import pytest

from src import table_load as tl

openpyxl = pytest.importorskip("openpyxl")


def sheet(fill, name="表", header_row=0, spoil=None):
    """用 openpyxl 做一个工作簿再读回来。spoil(部件名, 内容) 可以改原文。"""
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = name
    fill(ws)
    out = io.BytesIO()
    book.save(out)
    data = out.getvalue()
    if spoil:
        done = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(done, "w") as dst:
            for part in src.namelist():
                dst.writestr(part, spoil(part, src.read(part)))
        data = done.getvalue()
    (table, *_more) = tl.read_workbook(data, lambda title: (title, f"a.xlsx · {title}"), header_row)
    return table


def rows_of(*rows, **how):
    return sheet(lambda ws: [ws.append(r) for r in rows], **how)


def text_table(tmp_path, text, name="a.csv", encoding="utf-8", header_row=0):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return tl.read_csv(str(path), encoding, "a", name, header_row)


def column(table, name):
    at = [c.name for c in table.columns].index(name)
    return [row[at + 1] for row in table.rows]


def kinds(table):
    return {c.name: c.kind for c in table.columns}


def said(table, *words, column=None):
    found = [text for name, text in table.notes if all(w in text for w in words) and (column is None or name == column)]
    assert found, (words, table.notes)
    return found[0]


# ── 数字 ──

@pytest.mark.parametrize("text, want", [
    ("12", 12), ("-3.5", -3.5), (".5", .5), ("+7", 7), ("1,234", 1234), ("1,234,567.89", 1234567.89), ("￥1,200", 1200), ("$5", 5), ("-¥100", -100), ("¥-100", -100),
    ("(1,234.5)", -1234.5), ("（12）", -12), ("12%", .12), ("0.1%", .001), ("１２３", 123), ("−8", -8), ("300元", 300), ("1.5E+3", 1500), ("0", 0), ("0.50", .5),
    ("1,23", None), ("12,5", None), ("1.234,56", None), ("1.2万", None), ("约300", None), ("12E3", None), ("1-2", None), ("", None), ("%", None), ("()", None), ("(-5)", None),
    ("--5", None), ("5..", None), ("1 234", None), ("0x10", None), ("inf", None), ("nan", None), ("一百", None)])
def test_what_is_a_number(text, want):
    assert tl.to_number(text) == want


def test_numbers_in_a_csv_are_numbers(tmp_path):
    """比大小：'99' > '500' 是文字的比法。"""
    t = text_table(tmp_path, "地区,数量,占比\n华东,99,12%\n华南,500,3.5%\n华北,\" 1,200 \",(1%)\n")
    assert kinds(t) == {"地区": tl.TEXT, "数量": tl.NUMBER, "占比": tl.NUMBER} and column(t, "数量") == [99, 500, 1200]
    assert column(t, "占比") == [.12, .035, -.01] and said(t, "12% 是 0.12", column="占比")


@pytest.mark.parametrize("head, cells", [
    ("编码", ["007", "012"]), ("数", ["0123", "45"]), ("身份证", ["11010119900101123X", "110101199001011234"]), ("流水", ["1234567890123456", "1"]),
    ("手机号", ["13800138000", "13900139000"]), ("联系", ["13800138000", "13900139000"]), ("邮编", ["100000", "200000"]), ("user_id", ["1", "2"]), ("订单 ID", ["1", "2"]), ("zip", ["10001", "94105"])])
def test_codes_are_not_numbers(tmp_path, head, cells):
    t = text_table(tmp_path, f"名,{head}\n" + "".join(f"x{i},{c}\n" for i, c in enumerate(cells)))
    assert kinds(t)[head] == tl.TEXT and column(t, head) == cells


def test_one_code_makes_the_whole_column_words(tmp_path):
    """九个像数字、一个 007：当数字的话 007 就没了。"""
    t = text_table(tmp_path, "名,数\n" + "".join(f"x,{i}\n" for i in range(10, 19)) + "y,007\n")
    assert kinds(t) == {"名": tl.TEXT, "数": tl.TEXT} and column(t, "数")[-1] == "007" and said(t, "0 开头", "第 11 行", column="数")


@pytest.mark.parametrize("head", ["节点数", "period", "avoid", "贵重", "采购量", "面积"])
def test_heads_that_only_look_like_codes(tmp_path, head):
    assert kinds(text_table(tmp_path, f"名,{head}\na,1\nb,2\n"))[head] == tl.NUMBER


def test_codes_already_stored_as_numbers_stay(tmp_path):
    t = rows_of(["工号", "名"], [1001, "甲"], [1002, "乙"])
    assert column(t, "工号") == [1001, 1002]
    t = rows_of(["工号", "名"], [1001, "甲"], ["A02", "乙"])
    assert column(t, "工号") == ["1001", "A02"], "混着的一律文字，1001 不写成 1001.0"


def test_a_few_cells_that_are_not_numbers(tmp_path):
    rows = [["名", "金额"], *[[f"x{i}", i * 10] for i in range(1, 10)], ["y", "待定"]]
    t = rows_of(*rows)
    assert kinds(t) == {"名": tl.TEXT, "金额": tl.NUMBER, "金额_原文": tl.TEXT} and column(t, "金额")[-1] is None and column(t, "金额_原文")[-1] == "待定"
    assert said(t, "1 格不是数字", "待定", "第 11 行", "金额_原文", column="金额")


def test_half_numbers_half_words(tmp_path):
    t = rows_of(["名", "值"], ["a", 1], ["b", "x"], ["c", 2], ["d", "y"])
    assert kinds(t)["值"] == tl.TEXT and column(t, "值") == ["1", "x", "2", "y"] and said(t, "混着", "不可靠", column="值")


def test_blanks_and_errors_are_empty(tmp_path):
    t = rows_of(["名", "金额"], ["a", 5], ["b", "—"], ["c", "N/A"], ["d", "#DIV/0!"], ["e", "  "], ["f", 0], ["g", 7])
    assert column(t, "金额") == [5, None, None, None, None, 0, 7] and kinds(t)["金额"] == tl.NUMBER
    assert said(t, "1 格是错误值", "#DIV/0!", "第 5 行", column="金额")


def test_no_is_an_answer_in_a_column_of_words():
    """「无」在数字列里是没填，在文字列里是正经的值：当空着的话，按它分组就少了一整组。"""
    t = rows_of(["名", "有车", "年收入"], ["a", "有", 1], ["b", "无", 2], ["c", "无", "无"], ["d", "-", 3])
    assert column(t, "有车") == ["有", "无", "无", "-"] and column(t, "年收入") == [1, 2, None, 3]


# ── 日期 ──

@pytest.mark.parametrize("cells, want", [
    (["2026-1-5", "2026/01/20"], ["2026-01-05", "2026-01-20"]), (["2026年1月5日", "2026.1.20"], ["2026-01-05", "2026-01-20"]),
    (["2026-1-5 9:05", "2026-01-20"], ["2026-01-05 09:05:00", "2026-01-20"]), (["2026-01-05T09:05:06Z", "2026-01-20T00:00:00"], ["2026-01-05 09:05:06", "2026-01-20"]),
    (["20260105", "20260120"], ["2026-01-05", "2026-01-20"]), (["25/1/2026", "3/2/2026"], ["2026-01-25", "2026-02-03"]), (["1/25/2026", "3/2/2026"], ["2026-01-25", "2026-03-02"])])
def test_dates_are_written_one_way(tmp_path, cells, want):
    t = text_table(tmp_path, "日期,名\n" + "".join(f"{c},x\n" for c in cells))
    assert kinds(t)["日期"] == tl.DATE and column(t, "日期") == want


def test_a_date_nobody_can_tell_stays_as_it_is(tmp_path):
    t = text_table(tmp_path, "日期,名\n01/02/2026,x\n03/04/2026,y\n")
    assert kinds(t)["日期"] == tl.TEXT and column(t, "日期") == ["01/02/2026", "03/04/2026"] and said(t, "分不清哪个是日")
    assert kinds(text_table(tmp_path, "日期,名\n25/02/2026,x\n03/25/2026,y\n"))["日期"] == tl.TEXT, "两种写法混着"


def test_eight_digits_are_only_a_date_when_the_head_says_so(tmp_path):
    assert kinds(text_table(tmp_path, "数量,名\n20260105,x\n20260120,y\n"))["数量"] == tl.NUMBER


def test_dates_in_excel(tmp_path):
    t = rows_of(["下单日期", "时刻", "名"], [dt.datetime(2026, 1, 5), dt.datetime(2026, 1, 5, 9, 30), "a"], ["2026/2/1", dt.datetime(2026, 2, 1), "b"], *[[dt.date(2026, 3, d), None, "c"] for d in range(1, 9)], ["待定", None, "d"])
    assert column(t, "下单日期")[:3] == ["2026-01-05", "2026-02-01", "2026-03-01"] and column(t, "下单日期")[-1] is None
    assert column(t, "时刻")[:2] == ["2026-01-05 09:30:00", "2026-02-01"] and said(t, "不是日期", "待定")


def test_months_sort_in_order(tmp_path):
    t = text_table(tmp_path, "月份,额\n2026年1月,1\n2026年10月,2\n2026-2,3\n")
    assert sorted(column(t, "月份")) == ["2026-01", "2026-02", "2026-10"]


def test_a_date_without_its_format_is_pointed_out(tmp_path):
    t = rows_of(["日期", "额"], [46000, 1], [46001, 2])
    assert column(t, "日期") == [46000, 46001] and said(t, "没设成日期格式", column="日期")


# ── 合计行 ──

@pytest.mark.parametrize("word", ["合计", "总 计", "小计：", "Total", "Grand Total", "合計"])
def test_totals_are_not_counted_twice(word):
    t = rows_of(["地区", "金额"], ["华东", 10], ["华南", 20], [word, 30])
    assert sum(column(t, "金额")) == 30 and [r[2] for r in t.totals] == [30.0] and said(t, "第 4 行", "像是合计", "表_合计行")


def test_totals_that_are_a_kind_of_row(tmp_path):
    t = rows_of(["类型", "金额"], *[["合计" if i % 2 else "明细", i] for i in range(12)])
    assert len(t.rows) == 12 and not t.totals and said(t, "6 行写着「合计」", "也算在内")


def test_a_name_that_contains_the_word():
    assert len(rows_of(["店", "额"], ["合计划办公室", 1], ["总计量局", 2]).rows) == 2


# ── 表头 ──

def test_a_title_above_the_heads():
    def fill(ws):
        for r in (["2026 年销售报表"], ["制表：甲", None, "单位：元"], [], ["地区", "数量", "金额"], ["华东", 1, 10], ["华南", 2, 20]):
            ws.append(r)
        ws.merge_cells("A1:C1")
        ws.merge_cells("A2:B2")
    t = sheet(fill, header_row=4)
    assert [c.name for c in t.columns] == ["地区", "数量", "金额"] and t.rows[0] == (5, "华东", 1.0, 10.0) and said(t, "第 1、2 行没算数据")


def test_a_title_is_skipped_without_being_told():
    t = rows_of(["2026 年销售报表"], [], ["地区", "数量"], ["华东", 1])
    assert t.header == "表头是第 3 行" and t.rows == [(4, "华东", 1.0)]


def test_a_merged_title_with_a_unit_beside_it():
    def fill(ws):
        for r in (["2026 年销售报表", None, None, "单位：元"], ["地区", "店", "数量", "金额"], ["华东", "a", 1, 10]):
            ws.append(r)
        ws.merge_cells("A1:C1")
    t = sheet(fill)
    assert t.header == "表头是第 2 行" and [c.name for c in t.columns] == ["地区", "店", "数量", "金额"] and t.rows == [(3, "华东", "a", 1.0, 10.0)]


def test_two_level_heads():
    def fill(ws):
        for r in (["地区", "一季度", None, "二季度", None], [None, "数量", "金额", "数量", "金额"], ["华东", 1, 10, 2, 20], ["华南", 3, 30, 4, 40]):
            ws.append(r)
        for ref in ("A1:A2", "B1:C1", "D1:E1"):
            ws.merge_cells(ref)
    t = sheet(fill)
    assert [c.name for c in t.columns] == ["地区", "一季度_数量", "一季度_金额", "二季度_数量", "二季度_金额"] and t.rows[0] == (3, "华东", 1.0, 10.0, 2.0, 20.0)
    assert t.header == "表头是第 1–2 行，两层的名字用 _ 连起来"


@pytest.mark.parametrize("heads", [["地区", 2024, 2025], ["地区", "2024", "2025"], ["地区", dt.datetime(2026, 1, 1), dt.datetime(2026, 2, 1)]])
def test_years_and_months_as_heads(heads):
    t = rows_of(heads, ["华东", 10, 20], ["华南", 30, 40])
    assert t.head_line == 1 and len(t.rows) == 2 and column(t, t.columns[1].name) == [10, 30], t.header
    assert t.columns[1].name in ("2024", "2026-01-01")


def test_no_heads_at_all():
    t = rows_of(["华东", 10], ["华南", 20])
    assert [c.name for c in t.columns] == ["A", "B"] and len(t.rows) == 2 and "没找到表头" in t.header, "第一行是数据，不能当表头丢了"
    assert len(rows_of(["甲", 2024], ["乙", 2025]).rows) == 2


def test_same_and_missing_heads():
    t = rows_of(["金额", "金额", None, "id", "ID", "_row"], [1, 2, 3, 4, 5, 6])
    assert [c.name for c in t.columns] == ["金额", "金额_2", "列C", "id", "ID_2", "_row_2"] and said(t, "两列都叫「金额」", "B 列") and said(t, "C 列没有表头")
    t = rows_of(["金额\n(元)", " 名 "], [1, "a"])
    assert [c.name for c in t.columns] == ["金额 (元)", "名"]


def test_a_head_row_that_is_empty_is_refused():
    with pytest.raises(tl.TableError, match="第 9 行是空的"):
        rows_of(["a", "b"], [1, 2], header_row=9)


# ── 合并、藏着、公式、空行 ──

def test_merged_words_reach_every_row_merged_numbers_do_not():
    def fill(ws):
        for r in (["地区", "店", "金额", "小计数"], ["华东", "a", 1, 6], [None, "b", 2, None], [None, "c", 3, None], ["华南", "d", 4, 4]):
            ws.append(r)
        ws.merge_cells("A2:A4")
        ws.merge_cells("D2:D4")
    t = sheet(fill)
    assert column(t, "地区") == ["华东"] * 3 + ["华南"] and column(t, "小计数") == [6, None, None, 4]
    assert said(t, "每一行都填上", column="地区") and said(t, "没有重复算", "第 2 行", column="小计数")


def test_hidden_rows_count_and_are_mentioned():
    def fill(ws):
        for r in (["a", "b"], ["x", 1], ["y", 2], ["z", 3]):
            ws.append(r)
        ws.row_dimensions[3].hidden = True
    t = sheet(fill)
    assert len(t.rows) == 3 and said(t, "1 行是藏起来或筛掉的", "第 3 行")


def test_formulas_without_a_stored_result():
    t = rows_of(["名", "数", "双倍"], ["a", 1, "=B2*2"], ["b", 2, "=B3*2"], ["c", 3, 6])
    assert column(t, "双倍") == [None, None, 6] and said(t, "2 格是公式", "没存算好的结果", "第 2、3 行", column="双倍")


@pytest.mark.parametrize("cell, missing", [
    (b'<c r="B2"><f>1+1</f><v>2</v></c>', False), (b'<c r="B2"><f>1+1</f><v/></c>', True), (b'<c r="B2"><f>1+1</f><v></v></c>', True), (b'<c r="B2"><f>1+1</f></c>', True),
    (b'<c r="B2" t="str"><f>""</f><v></v></c>', False), (b'<c r="B2"><f t="shared" si="0"/><v>2</v></c>', False), (b'<c r="B2"><f t="shared" si="0"/></c>', True),
    (b'<c r="B2" s="3"><f>A1&lt;2</f><v>1</v></c>', False)])
def test_each_way_a_formula_is_stored(cell, missing):
    def spoil(part, data):
        return re.sub(rb'<c r="B2".*?</c>', cell, data, flags=re.S) if part.endswith("sheet1.xml") else data
    t = rows_of(["名", "数"], ["a", 1], ["b", 5], spoil=spoil)
    assert any("公式" in text for _c, text in t.notes) is missing


def test_a_wrong_size_in_the_file_does_not_lose_rows():
    def spoil(part, data):
        return re.sub(rb'<dimension ref="[^"]*"', b'<dimension ref="A1"', data) if part.endswith("sheet1.xml") else data
    assert len(rows_of(["a", "b"], *[["x", i] for i in range(50)], spoil=spoil).rows) == 50


def test_rows_keep_the_number_they_have_in_the_file():
    t = rows_of(["a", "b"], ["x", 1], [], [], ["y", 2])
    assert [r[0] for r in t.rows] == [2, 5]


def test_another_table_further_down_is_pointed_out():
    t = rows_of(["地区", "金额"], *[["x", i] for i in range(12)], [], ["姓名", "备注"], ["甲", "好"])
    assert said(t, "第 15 行往下像是另一张表", "姓名", "_row < 15")


def test_spaces_do_not_split_a_group():
    t = rows_of(["地区", "额"], ["华东 ", 1], ["　华东", 2], ["华东", 3])
    assert set(column(t, "地区")) == {"华东"} and said(t, "2 格前后多了空格")


def test_yes_and_no():
    t = rows_of(["名", "完成"], ["a", True], ["b", False], ["c", None])
    assert column(t, "完成") == [1, 0, None] and kinds(t)["完成"] == tl.BOOL


def test_an_empty_sheet():
    t = rows_of()
    assert t.rows == [] and t.columns == [] and said(t, "空的")


# ── CSV ──

@pytest.mark.parametrize("mark", [",", ";", "\t", "|"])
def test_what_separates_the_cells(tmp_path, mark):
    t = text_table(tmp_path, f'名{mark}备注{mark}数\n甲{mark}"有,;|符号"{mark}1\n乙{mark}x{mark}2\n')
    assert [c.name for c in t.columns] == ["名", "备注", "数"] and column(t, "备注")[0] == "有,;|符号" and column(t, "数") == [1, 2]


def test_marks_inside_quotes_do_not_separate(tmp_path):
    t = text_table(tmp_path, '"姓,名,全";数\n"甲,乙,丙";1\n"丁,戊,己";2\n')
    assert [c.name for c in t.columns] == ["姓,名,全", "数"] and column(t, "数") == [1, 2]


def test_a_mark_in_front_of_a_quoted_head(tmp_path):
    t = text_table(tmp_path, '\ufeff"名, 全称",数\n甲,1\n')
    assert [c.name for c in t.columns] == ["名, 全称", "数"]


def test_a_csv_that_says_its_separator(tmp_path):
    t = text_table(tmp_path, "sep=;\n名;数\n甲,乙;1\n")
    assert [c.name for c in t.columns] == ["名", "数"] and t.rows == [(3, "甲,乙", 1.0)]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "gb18030", "utf-16"])
def test_encodings(tmp_path, encoding):
    assert column(text_table(tmp_path, "地区,数\n华东,1\n", encoding=encoding), "地区") == ["华东"]


def test_a_cell_with_a_line_break(tmp_path):
    t = text_table(tmp_path, '名,数\n"甲\n乙",1\n丙,2\n')
    assert column(t, "名") == ["甲\n乙", "丙"] and [r[0] for r in t.rows] == [2, 3], "和 Excel 打开看到的行号一样"


def test_a_stray_comma_is_pointed_out(tmp_path):
    t = text_table(tmp_path, "名,数\n甲,1\n乙,1,200\n")
    assert said(t, "第 3 行比表头多出几格", "错位")


def test_too_big_is_refused_not_cut(tmp_path, monkeypatch):
    monkeypatch.setattr(tl, "MAX_CELLS", 10)
    with pytest.raises(tl.TableError, match="没有查"):
        text_table(tmp_path, "a,b\n" + "1,2\n" * 20)
    with pytest.raises(tl.TableError, match="没有查"):
        rows_of(["a", "b"], *[[1, 2]] * 20)


# ── 审查出来的（2026-12-26）──

def test_subtotals_the_way_excel_writes_them():
    """Excel 的「分类汇总」写的是「北京 汇总」（问真 Excel 抄的），不认的话金额翻倍，还说合计行已经排除了。"""
    rows = [["城市", "数"], ["北京", 1], ["北京", 2], ["北京 汇总", 3], ["上海", 3], ["上海小计", 3], ["总计", 6]]
    t = tl.build("t", "t", list(enumerate(rows, 1)))
    assert column(t, "数") == [1, 2, 3] and [r[0] for r in t.totals] == [4, 6, 7]


def test_a_row_about_a_summary_is_still_a_row():
    rows = [["报表", "负责人", "页数"], ["月度汇总", "张三", 3], ["年度总计", "李四", 5], ["季度小计", None, "没写"]]
    t = tl.build("t", "t", list(enumerate(rows, 1)))
    assert column(t, "报表") == ["月度汇总", "年度总计", "季度小计"] and not t.totals


def test_a_day_is_a_day_even_when_some_have_a_time():
    """一列里有一格带时间，以前全写上 00:00:00：= '2026-01-31' 一行都查不到，<= 漏掉 31 日。"""
    t = tl.build("t", "t", list(enumerate([["日期"], ["2026-01-31"], ["2026-01-05 9:05"]], 1)))
    assert column(t, "日期") == ["2026-01-31", "2026-01-05 09:05:00"] and said(t, "date(", "按哪天比")


def test_subtotals_in_a_csv_too():
    """CSV 里的数读出来是字：以前不认，同一份表 xlsx 算 350、CSV 算 700。"""
    rows = [["城市", "数"], ["北京", "1"], ["北京 汇总", "1"], ["East", "2"], ["East Total", "2"], ["总计", "3"]]
    t = tl.build("t", "t", list(enumerate(rows, 1)))
    assert column(t, "数") == [1, 2] and [r[0] for r in t.totals] == [3, 5, 6]


def test_names_of_metrics_are_not_totals():
    rows = [["指标", "值"], ["http_requests_total", 5], ["errors_total", 1], ["latency", 2]]
    assert column(tl.build("t", "t", list(enumerate(rows, 1))), "值") == [5, 1, 2]
