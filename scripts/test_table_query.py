"""用 SQL 查表（src/table_query.py）：只能查、跑不完会停、不悄悄算错。怎么读表在 test_table_load.py。"""
import os
import re
import subprocess
import sys
import time

import pytest

from src import table_load as tl
from src import table_query as tq

openpyxl = pytest.importorskip("openpyxl")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def clean():
    tq.forget()
    yield
    tq.forget()
    if tq._timer is not None:
        tq._timer.cancel()


@pytest.fixture
def sales(tmp_path):
    path = tmp_path / "销售.csv"
    path.write_text("日期,地区,数量,金额\n2026-1-5,华东,1,10\n2026-1-20,华南,2,20.5\n2026-2-1,华东,2,30\n合计,,5,60.5\n", encoding="utf-8")
    return str(path)


def ask(*paths, sql="", **how):
    return tq.run([(p, "utf-8") for p in paths], sql, **how)


def cells(text):
    """结果表格的正文。"""
    lines = [ln for ln in text.split("\n\n")[0].splitlines() if ln.startswith("| ")]
    return [[c.strip() for c in ln.strip("| ").split(" | ")] for ln in lines[2:]]


def book(path, **sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    wb.save(path)
    return str(path)


# ── 问一问、查一查 ──

def test_without_sql_it_says_what_there_is(sales):
    text = ask(sales)
    assert '### "销售"' in text and "3 行 × 4 列" in text and "表头是第 1 行" in text and "| 日期 | 日期 | 2026-01-05、2026-01-20、2026-02-01 |" in text
    assert "| 金额 | 数字 | 10、20.5、30 |" in text and "第 5 行像是合计" in text and "_row" in text


def test_a_sum_by_group(sales):
    text = ask(sales, sql='select 地区, sum(金额), count(*) from 销售 group by 1 order by 2 desc')
    assert cells(text) == [["华东", "40", "2"], ["华南", "20.5", "1"]], "合计那行没有再加一遍"
    assert "销售.csv：3 行" in text and "像是合计" in text


def test_the_total_row_can_still_be_looked_at(sales):
    assert cells(ask(sales, sql='select 金额, _row from "销售_合计行"')) == [["60.5", "5"]]


def test_only_what_the_query_used_is_explained(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("名,占比,金额\na,1%,1\nb,2%,2\nc,3%,3\nd,4%,4\ne,5%,待定\n", encoding="utf-8")
    assert "12% 是 0.12" in ask(str(path), sql="select 占比 from a") and "12% 是 0.12" not in ask(str(path), sql="select 金额 from a")
    text = ask(str(path), sql="select sum(金额) from a")
    assert "1 格不是数字" in text and "第 6 行" in text
    assert "待定" in ask(str(path), sql="select * from a")


def test_several_files_together(tmp_path):
    a = book(tmp_path / "订单.xlsx", 订单=[["客户", "金额"], ["甲", 10], ["乙", 20], ["甲", 5]], 退货=[["客户", "金额"], ["甲", 3]])
    b = tmp_path / "客户.csv"
    b.write_text("客户,城市\n甲,上海\n乙,北京\n", encoding="utf-8")
    text = ask(a, str(b), sql="select c.城市, sum(o.金额) from 订单 o join 客户 c on o.客户 = c.客户 group by 1 order by 1")
    assert cells(text) == [["上海", "15"], ["北京", "20"]] and "退货" not in text


def test_the_same_sheet_name_in_two_files(tmp_path):
    a, b = (book(tmp_path / f"{m}.xlsx", Sheet1=[["额"], [n]]) for m, n in (("一月", 1), ("二月", 2)))
    a2 = book(tmp_path / "三月.xlsx", Sheet1=[["额", "名"], [3, "x"]])
    text = ask(a, b, a2)
    assert re.findall(r'### "(.*?)"', text) == ["Sheet1", "二月_Sheet1", "三月_Sheet1"]


def test_rows_beyond_the_limit_are_counted(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("名,数\n" + "".join(f"x,{i}\n" for i in range(500)), encoding="utf-8")
    text = ask(str(path), sql="select 数 from a", max_rows=5)
    assert len(cells(text)) == 5 and "共 500 行，只列了前 5 行" in text
    assert len(cells(ask(str(path), sql="select 数 from a", max_rows=9999))) == tq.MAX_ROWS
    assert ask(str(path), sql="select 数 from a where 数 > 900").startswith("没有符合的行。")


def test_long_cells_do_not_flood(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("名,文\n" + f"x,{'长' * 5000}\n" * 100, encoding="utf-8")
    text = ask(str(path), sql="select * from a", max_rows=200)
    assert len(text) < tq.MAX_CHARS + 2000 and "只列了前" in text and "长…" in text


def test_a_bar_or_a_line_break_in_a_cell_keeps_the_table(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text('名,数\n"甲|乙\n丙",1\n', encoding="utf-8")
    assert "甲\\|乙 ↵ 丙" in ask(str(path), sql="select * from a")


# ── 不悄悄算错 ──

def test_a_misspelled_column_is_an_error_not_a_zero(sales):
    for sql in ('select sum("金頟") from 销售', "select sum(金頟) from 销售", 'select 地区 from 销售 where "地區" = \'华东\''):
        with pytest.raises(tq.TableError, match="no such column") as e:
            ask(sales, sql=sql)
        assert '"金额"' in str(e.value), "顺便告诉它有哪些列"
    with pytest.raises(tq.TableError, match="no such table") as e:
        ask(sales, sql="select * from t")
    assert '"销售"' in str(e.value)


def test_a_column_in_single_quotes_is_pointed_out(sales):
    """'金额' 是一段文字：SUM 给 0，看着像真没有。"""
    assert ask(sales, sql="select sum('金额') from 销售").startswith("⚠️ '金额' 用的是单引号")
    assert ask(sales, sql="select '地区', sum(金额) from 销售 group by '地区'").startswith("⚠️ '地区'")
    assert not ask(sales, sql="select 地区, sum(金额) from 销售 where 地区 <> '地区' group by 1").startswith("⚠️"), "真用到了这一列，那就是在比内容"


@pytest.mark.parametrize("sql, want", [
    ("select count(case when 金额 > 15 then 1 end) / count(*) from 销售", 2 / 3), ("select sum(数量) / count(*) from 销售", 5 / 3), ("select 7 / 2 / 2 from 销售 limit 1", 1.75),
    ("select 100 * sum(数量) / 3 from 销售", 500 / 3), ("select 7 % 4 / 2 from 销售 limit 1", 1.5), ("select 1/2 /* 1/2 */ + 1 -- a/b\n from 销售 limit 1", 1.5),
    ("select - 1 / 2 from 销售 limit 1", -.5), ("select cast(7 / 2 as int) from 销售 limit 1", 3), ("select length('a/b') / 2 from 销售 limit 1", 1.5)])
def test_dividing_keeps_the_fraction(sales, sql, want):
    assert float(cells(ask(sales, sql=sql))[0][0]) == pytest.approx(want)


def test_a_slash_in_quotes_is_left_alone(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("元/件,类\n3,a/b\n4,c\n", encoding="utf-8")
    assert cells(ask(str(path), sql="select \"元/件\" / 2, `元/件`, [元/件] from a where 类 = 'a/b'")) == [["1.5", "3", "3"]]


@pytest.mark.parametrize("wrong, right", [("2026-1-20", "2026-01-20"), ("2026/01/20", "2026-01-20"), ("2026-1", "2026-01"), ("2026-1%", "2026-01")])
def test_a_date_written_another_way_is_sent_back(sales, wrong, right):
    with pytest.raises(tq.TableError, match=f"日期要写成 '{right}'"):
        ask(sales, sql=f"select count(*) from 销售 where 日期 >= '{wrong}'")
    assert ask(sales, sql=f"select count(*) from 销售 where 地区 <> '{wrong}'"), "没拿它和日期比就不管"


def test_dates_compare_and_group(sales):
    assert cells(ask(sales, sql="select substr(日期, 1, 7), sum(金额) from 销售 where 日期 >= '2026-01-10' group by 1 order by 1")) == [["2026-01", "20.5"], ["2026-02", "30"]]
    assert cells(ask(sales, sql="select count(*) from 销售 where 日期 like '2026-01%'")) == [["2"]]


def test_a_code_compares_with_a_number_too(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("工号,名\n1001,甲\n0020,乙\n", encoding="utf-8")
    assert cells(ask(str(path), sql="select 名 from a where 工号 = 1001")) == [["甲"]] and cells(ask(str(path), sql="select 名 from a where 工号 = '0020'")) == [["乙"]]


def test_sums_do_not_show_binary_dust(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("名,数\na,0.1\nb,0.2\n", encoding="utf-8")
    assert cells(ask(str(path), sql="select sum(数) from a")) == [["0.3"]]


# ── 只能查 ──

@pytest.mark.parametrize("sql", [
    "delete from 销售", "update 销售 set 金额 = 0", "insert into 销售 (金额) values (1)", "drop table 销售", "create table x (a)", "create temp table x as select 1", "create view v as select 1",
    "attach 'D:/x.db' as y", "attach ':memory:' as y", "vacuum into 'x.db'", "vacuum", "pragma table_info(销售)", "select * from pragma_table_info('销售')", "pragma hard_heap_limit = 0",
    "select load_extension('x')", "begin", "commit", "reindex", "analyze", "alter table 销售 rename to x", "replace into 销售 (金额) values (1)", "with a as (select 1) delete from 销售",
    "select 1; delete from 销售", "select writefile('x', 'y')", "select readfile('C:/Windows/win.ini')", "explain delete from 销售", "create virtual table v using fts5(a)", "savepoint a"])
def test_nothing_but_reading(sales, tmp_path, sql):
    before = sorted(os.listdir(tmp_path))
    try:
        ask(sales, sql=sql)
    except tq.TableError:
        pass
    assert cells(ask(sales, sql="select count(*), sum(金额) from 销售")) == [["3", "60.5"]] and sorted(os.listdir(tmp_path)) == before
    if not sql.startswith(("explain", "select")):
        with pytest.raises(tq.TableError):
            ask(sales, sql=sql)


def test_many_comments_in_front_do_not_freeze_the_check():
    """开头 27 段注释、后面又不是 SELECT：以前每段注释都可以改成「到后面某一个 */ 才结束」，试法按 2 的 27 次方涨，要十来秒；再多几段就是几小时。"""
    start = time.monotonic()
    assert not tq._STARTS.match("/**/" * 27 + "update t set a = 1") and tq._STARTS.match("/**/ " * 27 + "\n-- x\n select 1")
    assert not tq._STARTS.match("/* a */ update t set a = '*/ select '"), "注释到第一个 */ 就结束，后面是什么就是什么"
    assert time.monotonic() - start < 3


@pytest.mark.parametrize("sql, pieces", [
    ("select [单 价]/2, a/b from t -- 除/以\n", ["select ", "[单 价]", "/", "2, a", "/", "b from t ", "-- 除/以", "\n"]),
    ("select [a[b/c] / 2", ["select ", "[a[b/c]", " ", "/", " 2"]),                          # 方括号里的名字到第一个 ] 为止，里面的 / 不是除号
    ("select [a/b, 'c/d' /* e/f */ from [t", ["select ", "[", "a", "/", "b, ", "'c/d'", " ", "/* e/f */", " from ", "[", "t"]),      # 没有 ] 收尾的 [ 只是一个字
])
def test_a_query_is_cut_the_way_it_always_was(sql, pieces):
    assert tq._tokens(sql) == pieces and "".join(tq._tokens(sql)) == sql


def test_a_comment_in_front_is_fine(sales):
    assert cells(ask(sales, sql="-- 数一数\n/* 全部 */ SELECT count(*) from 销售;")) == [["3"]] and cells(ask(sales, sql="with a as (select 1 b) select b from a")) == [["1"]]


def test_the_file_is_never_touched(sales):
    before = (os.stat(sales).st_mtime_ns, open(sales, "rb").read())
    ask(sales)
    ask(sales, sql="select * from 销售")
    assert (os.stat(sales).st_mtime_ns, open(sales, "rb").read()) == before


def test_one_that_never_ends_is_stopped(sales, monkeypatch):
    monkeypatch.setattr(tq, "QUERY_S", .3)
    began = time.monotonic()
    with pytest.raises(tq.TableError, match="停下了"):
        ask(sales, sql="with recursive a(n) as (select 1 union all select n + 1 from a) select count(*) from a")
    assert time.monotonic() - began < 5 and cells(ask(sales, sql="select count(*) from 销售")) == [["3"]], "停下以后还能接着查"


def test_the_user_can_stop_it(sales):
    ask(sales)
    began = time.monotonic()
    with pytest.raises(tq.TableError, match="已停止"):
        ask(sales, sql="with recursive a(n) as (select 1 union all select n + 1 from a) select count(*) from a", should_stop=lambda: time.monotonic() - began > .2)
    assert time.monotonic() - began < 5, "点了停止就停，不用等到时限"


def test_one_that_wants_all_the_memory_is_stopped(tmp_path):
    """上限是整个进程共用的，调低了就调不回来：在自己的进程里试。"""
    path = tmp_path / "a.csv"
    path.write_text("数,名\n" + "".join(f"{i},x\n" for i in range(1500)), encoding="utf-8")             # 没有上限的话也就一百多兆
    done = subprocess.run([sys.executable, "-c", """
import sys
from src import table_query as tq
tq.HEAP = 60_000_000
paths = [(sys.argv[1], "utf-8")]
try:
    tq.run(paths, "select x.数 from a x, a y order by x.数 * y.数")
except tq.TableError as e:
    print("内存太多" in str(e))
print("| 1500 |" in tq.run(paths, "select count(*) from a"))
""", str(path)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=60, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert done.stdout.split() == ["True", "True"], done.stderr


def test_the_limit_is_far_above_what_anything_else_needs():
    assert tq.HEAP >= 1_000_000_000


# ── 不重读，但变了要重读 ──

def test_the_same_file_is_read_once(sales, monkeypatch):
    reads, real = [], tl.read_csv
    monkeypatch.setattr(tl, "read_csv", lambda *a: reads.append(1) or real(*a))
    ask(sales)
    ask(sales, sql="select sum(金额) from 销售")
    assert len(reads) == 1
    with open(sales, "a", encoding="utf-8") as f:
        f.write("2026-3-1,华北,1,100\n")
    assert cells(ask(sales, sql="select sum(金额) from 销售")) == [["160.5"]] and len(reads) == 2, "改过了就重读"
    ask(sales, header_row=2)
    assert len(reads) == 3, "表头换了一行也要重读"


def test_it_is_let_go_after_a_while(sales, monkeypatch):
    monkeypatch.setattr(tq, "KEEP_S", .05)
    ask(sales)
    assert tq._kept is not None
    end = time.monotonic() + 5
    while tq._kept is not None and time.monotonic() < end:
        time.sleep(.02)
    assert tq._kept is None and cells(ask(sales, sql="select count(*) from 销售")) == [["3"]]


def test_a_failed_read_leaves_nothing_behind(sales, tmp_path):
    ask(sales)
    bad = tmp_path / "坏的.xlsx"
    bad.write_bytes(b"PK\x03\x04 nope")
    with pytest.raises(tq.TableError, match="读 Excel 失败"):
        ask(str(bad), sql="select 1")
    assert tq._kept is None and cells(ask(sales, sql="select count(*) from 销售")) == [["3"]]


def test_a_very_wide_or_long_book_is_still_described(tmp_path):
    wide = book(tmp_path / "宽.xlsx", 表=[[f"列名{i}" for i in range(400)], list(range(400))])
    assert "还有这些列" in ask(wide) and len(ask(wide)) < 20_000
    many = book(tmp_path / "多.xlsx", **{f"第{i}张": [[f"列{k}" for k in range(20)], ["文字" * 8] * 20] for i in range(60)})
    text = ask(many)
    assert "张表没介绍" in text and len(text) < 20_000
    assert cells(ask(many, sql='select count(*) from "第59张"')) == [["1"]]


def test_an_empty_sheet_beside_a_full_one(tmp_path):
    path = book(tmp_path / "a.xlsx", 空=[], 有=[["名", "数"], ["a", 1]])
    assert "空的" in ask(path) and cells(ask(path, sql="select 数 from 有")) == [["1"]]
    with pytest.raises(tq.TableError, match="no such table"):
        ask(path, sql="select * from 空")
