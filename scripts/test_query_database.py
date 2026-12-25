"""query_table 查 SQLite 数据库文件：只读、不占着、能和表格对着查。"""
import os
import sqlite3

import pytest

from src import table_query
from src.table_load import TableError
from test_tools_fs import _no_real_models, workspace  # noqa: F401


@pytest.fixture
def shop(tmp_path):
    path = tmp_path / "店铺.db"
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE "订单" (id INTEGER PRIMARY KEY, 客户 TEXT, 金额 REAL, 图 BLOB); CREATE TABLE 客户 (名字 TEXT, 城市 TEXT); CREATE VIEW 大单 AS SELECT * FROM 订单 WHERE 金额 > 10;
        INSERT INTO 订单 VALUES (1, '甲', 5, x'0001ff'), (2, '乙', 20, NULL), (3, '甲', 30, NULL); INSERT INTO 客户 VALUES ('甲', '北京'), ('乙', '上海');""")
    db.commit()
    db.close()
    yield str(path)
    table_query.forget()


def ask(*paths, sql="", **more):
    return table_query.run([(p, None if not p.endswith(".csv") else "utf-8") for p in paths], sql, **more)


def test_what_is_in_it(shop):
    text = ask(shop)
    assert "数据库 店铺.db（3 张表" in text and '"订单"（3 行）\nid INTEGER、客户 TEXT、金额 REAL、图 BLOB' in text and '"大单"（视图，2 行）' in text and "原文件里是第几行" not in text


def test_queries(shop):
    assert "| 北京 | 35 |" in ask(shop, sql="select 城市, sum(金额) from 订单 join 客户 on 客户 = 名字 group by 1 order by 1") and "| 2 |" in ask(shop, sql="select count(*) from 大单")
    assert "（二进制，3 字节）" in ask(shop, sql="select 图 from 订单 where id = 1") and "| 0.5 |" in ask(shop, sql="select 1/2")
    with pytest.raises(TableError, match='"订单"：.*"金额"'):
        ask(shop, sql="select 金颔 from 订单")


def test_together_with_a_table(shop, tmp_path):
    (tmp_path / "目标.csv").write_text("名字,目标\n甲,100\n乙,10\n", encoding="utf-8")
    out = ask(shop, str(tmp_path / "目标.csv"), sql='select 目标.名字, sum(金额), 目标 from 订单 join 目标 on 客户 = 目标.名字 group by 1 order by 1')
    assert "| 甲 | 35 | 100 |" in out and "目标.csv" in out


@pytest.mark.parametrize("sql", ["delete from 订单", "update 订单 set 金额 = 0", "drop table 订单", "insert into 客户 values ('x', 'y')", "attach database 'x.db' as y", "pragma 店铺.user_version = 5", "select load_extension('x')", "vacuum", "with a as (select 1) delete from 订单"])
def test_nothing_can_be_changed(shop, sql):
    before = open(shop, "rb").read()
    with pytest.raises(TableError):
        ask(shop, sql=sql)
    assert open(shop, "rb").read() == before and not os.path.exists("x.db")


def test_the_connection_itself_is_read_only(shop):
    """授权回调万一漏了一条，文件也写不进去。"""
    book = table_query._Book("k", [], [], [("店铺", shop)])
    try:
        book.db.set_authorizer(None)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            book.db.execute("insert into 客户 values ('x', 'y')")
    finally:
        book.close()


def test_the_file_is_let_go_and_never_stale(shop):
    assert "| 3 |" in ask(shop, sql="select count(*) from 订单")
    db = sqlite3.connect(shop)
    db.execute("insert into 订单 values (4, '丙', 1, null)")
    db.commit()
    db.close()
    assert "| 4 |" in ask(shop, sql="select count(*) from 订单") and table_query._kept is None
    with pytest.raises(TableError):
        ask(shop, sql="select 没有 from 订单")
    os.remove(shop)                                      # Windows 上还占着的话删不掉


def test_a_database_someone_is_writing_to(shop):
    """程序正开着（WAL）：读得到已经提交的，不挡它写。"""
    db = sqlite3.connect(shop)
    db.execute("pragma journal_mode=wal")
    db.execute("insert into 订单 values (4, '丙', 1, null)")
    db.commit()
    db.execute("begin immediate")
    db.execute("insert into 订单 values (5, '丁', 1, null)")
    try:
        assert "| 4 |" in ask(shop, sql="select count(*) from 订单")
    finally:
        db.rollback()
        db.close()


def test_two_databases_with_the_same_table(shop, tmp_path):
    other = tmp_path / "sub"
    other.mkdir()
    db = sqlite3.connect(other / "店铺.db")
    db.execute("create table 订单 (id integer)")
    db.commit()
    db.close()
    text = ask(shop, str(other / "店铺.db"))
    assert '"店铺".表名' in text and '"店铺.db_店铺".表名' in text or text.count("## 数据库") == 2
    names = [line.split("写成 ")[1].split(".表名")[0] for line in text.splitlines() if line.startswith("## 数据库")]
    assert len(set(names)) == 2 and "| 3 | 0 |" in ask(shop, str(other / "店铺.db"), sql=f"select (select count(*) from {names[0]}.订单), (select count(*) from {names[1]}.订单)")


def test_not_a_database(tmp_path):
    (tmp_path / "a.db").write_bytes(b"SQLite")
    with pytest.raises(TableError, match="不是 SQLite 数据库"):
        ask(str(tmp_path / "a.db"))
    (tmp_path / "b.db").write_bytes(b"SQLite format 3\0" + b"\xff" * 100)
    with pytest.raises(TableError, match="打不开"):
        ask(str(tmp_path / "b.db"))
    os.remove(tmp_path / "b.db")


def test_templates_do_not_take_databases(shop):
    with pytest.raises(TableError, match="Excel 或 CSV"):
        table_query.pick([(shop, None)], "", "", 0, lambda: False)
