"""query_table 这个工具：认哪些文件、错了怎么说、按只读对待。查得对不对在 test_table_query.py。"""
import os

import pytest

import src.tools as tools
from src import hooks, run_records, session, state, streaming, table_query
from src.tools_code import CODE_TOOL_NAMES, run_code
from src.tools_table import query_table
from test_tools_fs import _drive, _no_real_models, bound, workspace  # noqa: F401

openpyxl = pytest.importorskip("openpyxl")


@pytest.fixture(autouse=True)
def clean():
    yield
    table_query.forget()
    if table_query._timer is not None:
        table_query._timer.cancel()


@pytest.fixture
def sales(workspace):  # noqa: F811
    (workspace / "销售.csv").write_text("地区,金额\n华东,10\n华南,20\n华东,5\n", encoding="utf-8")
    return workspace


def ask(*paths, **args):
    return query_table.invoke({"paths": list(paths), **args})


def test_paths_are_from_the_project(sales):
    assert '"销售"' in ask("销售.csv") and "| 华东 | 15 |" in ask(str(sales / "销售.csv"), sql="select 地区, sum(金额) from 销售 group by 1")


def test_what_it_says_when_it_cannot(sales, tmp_path):
    (sales / "a.db").write_bytes(b"SQLite")
    (sales / "a.docx").write_bytes(b"x")
    (sales / "a.csv").write_bytes(b"\x00\x01\x02" * 100)
    (sales / "a.xlsx").write_bytes(b"nope")
    (sales / "a.xls").write_bytes(b"\xd0\xcf\x11\xe0 nope")
    for path, why in (("没有.csv", "文件不存在"), ("a.db", "不是 SQLite 数据库"), ("a.docx", "只认 Excel"), ("a.csv", "不是文本文件"), ("a.xlsx", "读 Excel 失败"), (str(sales), "文件不存在")):
        assert why in ask(path), path
    assert ask("a.xls").startswith("查询失败")
    assert "没给文件" in ask() and "没给文件" in ask(" ") and "一次最多一起查" in ask(*[f"{i}.csv" for i in range(9)])
    assert "no such column" in ask("销售.csv", sql="select 金颔 from 销售") and "只能查" in ask("销售.csv", sql="drop table 销售")
    assert "第 9 行是空的" in ask("销售.csv", header_row=9)


def test_no_confirmation_and_no_record(bound, sales):  # noqa: F811
    """只读：不弹卡（_CardUI 收到命令确认会当场报错）、计划模式能用、不写执行前记录、能并行。"""
    out, ui = _drive("query_table", {"paths": ["销售.csv"], "sql": "select count(*) from 销售"})
    assert "| 3 |" in out and ui.cards == []
    assert "query_table" in streaming.PLAN_MODE_READONLY_TOOLS and "query_table" in streaming.PARALLEL_SAFE_TOOLS and not run_records.needs_record("query_table")
    bound.agent_mode = "plan"
    assert "| 3 |" in _drive("query_table", {"paths": ["销售.csv"], "sql": "select count(*) from 销售"})[0]


def test_a_hook_that_guards_reading_guards_this_too():
    """拦「读文件」的钩子（写的是 Claude Code 的 Read）：不算上它，就能从这里把不让读的表读走。"""
    assert "query_table" in hooks.TOOL_ALIASES["read"]


def test_a_helper_only_reads_its_own(bound, sales, tmp_path):  # noqa: F811
    (tmp_path / "外面.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    child = session.Session()
    child.is_subagent, child.worktree, child.project = True, str(sales), str(sales)
    session.bind_thread(child)
    try:
        assert "只能访问自己的 worktree" in ask(str(tmp_path / "外面.csv")) and '"销售"' in ask("销售.csv")
        assert "只能访问自己的 worktree" in ask("销售.csv", str(tmp_path / "外面.csv")), "混在里面也不行"
    finally:
        session.bind_thread(bound)


def test_inside_run_code(bound, sales):  # noqa: F811
    assert "query_table" in CODE_TOOL_NAMES
    assert "| 35 |" in run_code.invoke({"code": 'print(tools.query_table(paths=["销售.csv"], sql="select sum(金额) from 销售"))'})


def test_stopping_the_run_stops_the_query(bound, sales, monkeypatch):  # noqa: F811
    monkeypatch.setattr(state, "stop_flag", True)
    assert "已停止" in ask("销售.csv", sql="with recursive a(n) as (select 1 union all select n + 1 from a) select count(*) from a")


def test_how_it_looks_in_the_chat():
    from src.control.tool_view import kind_of
    said = streaming.describe_tool_call("query_table", {"paths": ["a.xlsx", "b.csv"], "sql": "select\n  1"})
    assert "a.xlsx、b.csv · select 1" in str(said) and kind_of("查询表格") == "read" and tools.TOOL_DISPLAY_NAMES["query_table"].endswith("查询表格")


def test_a_real_workbook(workspace):  # noqa: F811
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "1 月(终稿)"
    for r in (["销售表"], ["客户 名称", "金额(元)"], ["甲", 1.5], ["乙", 2]):
        ws.append(r)
    wb.save(workspace / "表.xlsx")
    assert '"1 月(终稿)"' in ask("表.xlsx") and "| 3.5 |" in ask("表.xlsx", sql='select sum("金额(元)") from "1 月(终稿)"')
    os.remove(workspace / "表.xlsx")               # 没有一直占着文件


# ── 真模型用出来的（2026-12-26，本机 qwen3.5）──

def test_how_to_ask_for_a_month_is_said(workspace):  # noqa: F811
    """模型写了 date("下单时间") = '2026-03'，查出空的；以前只说「按天要写 date(…)」，它换着写法试了六次。"""
    (workspace / "单.csv").write_text("日子,时刻,数\n2026-03-05,2026-03-05 10:30,1\n2026-04-01,2026-04-01 09:00,2\n", encoding="utf-8")
    ask = tools.query_table.invoke
    out = ask({"paths": ["单.csv"], "sql": "SELECT 数 FROM 单 WHERE date(时刻) = '2026-03'"})
    assert "没有符合的行" in out and "strftime('%Y-%m', \"时刻\") = '2026-03'" in out and "2026-03-05 10:30:00 这样" in out
    out = ask({"paths": ["单.csv"], "sql": "SELECT 数 FROM 单 WHERE 日子 = '2026-03'"})
    assert "「日子」存的是" in out and "「时刻」" not in out
    out = ask({"paths": ["单.csv"], "sql": "SELECT 数 FROM 单 WHERE strftime('%Y-%m', \"时刻\") = '2026-03'"})
    assert "| 1 |" in out
    assert "存的是 2026-03-05 这样的文字" not in ask({"paths": ["单.csv"], "sql": "SELECT 数 FROM 单 WHERE 日子 > '2026-01-01'"}), "查得到就不多嘴"
