"""query_table：用 SQL 查 Excel / CSV。只读，不弹确认。读表在 table_load.py，查在 table_query.py。"""
import os

from langchain_core.tools import tool

from . import state
from .paths import logger
from .tools_common import _resolve_path, _subagent_path_rejection

_ELSEWHERE = {".xlsb": "请用户另存为 .xlsx", ".ods": "请用户另存为 .xlsx", ".et": "这是 WPS 表格，请用户另存为 .xlsx", ".numbers": "请用户导出成 .xlsx 或 .csv",
              ".json": "用 run_code 或 run_command 处理", ".parquet": "用 run_command 跑脚本处理"}


def table_file(path) -> tuple:
    """(完整路径, 编码或 None)。读不了的抛 TableError。"""
    from . import table_load
    from .tools_read import _text_encoding
    full = _resolve_path(path)
    if reject := _subagent_path_rejection(full, "文件"):
        raise table_load.TableError(reject)
    if not os.path.isfile(full):
        raise table_load.TableError(f"文件不存在 {full}")
    ext = os.path.splitext(full)[1].lower()
    if ext in table_load.TEXTS:
        encoding, _note = _text_encoding(full)
        if encoding is None:
            raise table_load.TableError(f"{path} 不是文本文件")
        return full, encoding
    if ext not in (*table_load.SPREADSHEETS, *table_load.DATABASES, ".xls"):
        raise table_load.TableError(f"查不了 {ext or '没有扩展名的'} 文件，只认 Excel（.xlsx / .xlsm / .xls）、.csv / .tsv / .txt 和 SQLite 数据库（.db / .sqlite）" + (f"。{_ELSEWHERE[ext]}" if ext in _ELSEWHERE else ""))
    return full, None


@tool(parse_docstring=True)
def query_table(paths: list[str], sql: str = "", header_row: int = 0, max_rows: int = 50) -> str:
    """用 SQL 查 Excel / CSV / SQLite 数据库文件：筛选、分组汇总、几张表对着查，几十万行也行，只交回结果。先不给 sql 调一次，看有哪些表、列名和类型，再写查询。结果后面的「注意」是读表时没算进去、换算过的地方（合计行、不是数字的格……），影响结论就告诉用户。

    Args:
        paths: 一个或几个 .xlsx / .xls / .csv / .db / .sqlite 文件。
        sql: 一句 SELECT（SQLite 语法），留空就介绍有哪些表。表名是工作表名，CSV 是文件名；日期是 2026-01-05 这样的文字；除法带小数。
        header_row: 表头在第几行，0 是自动找。
        max_rows: 最多交回几行，上限 200。
    """
    from . import table_load, table_query
    wanted = list(dict.fromkeys(p for p in paths if p.strip()))
    if not wanted:
        return "没给文件：paths 里写要查的 Excel / CSV"
    if len(wanted) > table_query.MAX_FILES:
        return f"一次最多一起查 {table_query.MAX_FILES} 个文件"
    try:
        files = [table_file(path) for path in wanted]
        return table_query.run(files, sql, max(0, int(header_row)), max_rows, lambda: bool(state.stop_flag))
    except table_load.TableError as e:
        return f"查询失败: {e}"
    except (OSError, MemoryError) as e:
        return f"查询失败: {e or '内存不够'}"
    except Exception as e:
        logger.warning("查表出错", exc_info=True)
        return f"查询失败: 这个文件没读成（{type(e).__name__}: {e}）"
