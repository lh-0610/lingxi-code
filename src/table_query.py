"""用 SQL 查 Excel / CSV：读进内存的 sqlite 里查，只把结果交回来。怎么读、怎么认类型在 table_load.py。

- **只能查**：授权回调只放行查询（`_only_reading`），改数据、建表、附加别的数据库、写文件、装扩展都不行；跑不完的到时间就断；内存封顶。
- **不悄悄算错**，sqlite 自己的几个毛病在这里堵上：
  - 双引号里的列名写错了，它默认当成一段文字：`SUM("金頟")` 给 0，不报错。关掉（DQS），报错时列出有哪些列。
  - 整数除整数会去掉小数：`COUNT(…) / COUNT(*)` 给 0。`/` 一律按带小数的算（`_real_division`），和 Excel 一样。
  - 日期是按字比的：条件里写 '2026-1-5' 会比错。写得不对直接退回去让改。
- **SQLite 数据库文件**不读进来，只读地挂上去查（`mode=ro`，连接本身就写不了），可以和 Excel / CSV 对着查。查完就松手，不占着文件。
- 同一个文件没变就不重读（10 万行的 Excel 读一次要好几秒）；放一会儿没人用就丢掉。
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time

from . import table_load as tl
from .doc_formats import _cell_text, _table_line, _xlsx_value

MAX_FILES = 6
DEFAULT_ROWS, MAX_ROWS = 50, 200
MAX_CHARS = 12_000               # 一次最多交回这么多字
CELL_CHARS = 300
QUERY_S = 20                     # 一次查询最多跑多久
KEEP_S = 600                     # 读好的留多久没人用就丢
HEAP = 1_500_000_000             # sqlite 最多占多少内存。整个进程共用、只能调低不能调回，所以定一个平时碰不到的
COUNT_MAX = 1_000_000            # 数一共多少行，数到这里为止
PICK_MAX = 20_000                # 填模板一次最多拿几行

_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
_lock = threading.Lock()         # 一次只查一个：连接、内存上限都是共用的
_kept = None                     # 最近读好的那一组：_Book
_timer = None

TableError = tl.TableError


class _Book:
    """读好的一组文件，放在一个内存数据库里。"""

    def __init__(self, key, tables, note, live=()):
        """live：[(库名, 路径)]，SQLite 文件不读进来，只读地挂上去查。"""
        self.key, self.tables, self.note, self.live = key, tables, note, {}
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None, uri=True, timeout=5)
        self.db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        self.db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DDL, False)
        self.db.execute("PRAGMA temp_store = MEMORY")          # 排序放不下时不往硬盘上写
        self.db.execute(f"PRAGMA hard_heap_limit = {HEAP}")
        self.columns = {}                    # SQL 里的表名（小写）→ (Table, 是不是合计行那张)
        for t in tables:
            if not t.columns:
                continue
            self._put(t.name, t, t.rows)
            if t.totals:
                self._put(f"{t.name}_合计行", t, t.totals)
            t.rows = t.totals = ()           # 已经在库里了，不留两份
        self.db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 20_000_000)
        self.read = set()
        try:
            for name, path in live:
                self._attach(name, path)
        except TableError:
            self.close()
            raise
        self.db.set_authorizer(self._only_reading)

    def _attach(self, name, path):
        """mode=ro：连接本身就写不了，不只靠授权回调。表和列现在就记下来，之后 PRAGMA 也不放行。"""
        import pathlib
        file = os.path.basename(path)
        with open(path, "rb") as f:
            if f.read(16) != b"SQLite format 3\0":
                raise TableError(f"{file} 不是 SQLite 数据库（也可能加了密）")
        try:
            self.db.execute(f"ATTACH DATABASE ? AS {_quoted(name)}", (pathlib.Path(path).resolve().as_uri() + "?mode=ro",))
            found = self.db.execute(f"SELECT type, name FROM {_quoted(name)}.sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
            self.live[name] = file, [(kind, table, [(c[1], c[2]) for c in self.db.execute(f"PRAGMA {_quoted(name)}.table_info({_quoted(table)})")]) for kind, table in found]
        except sqlite3.Error as e:
            raise TableError(f"{file} 打不开：{e}") from None

    def _put(self, name, table, rows):
        cols = ", ".join(f"{_quoted(c.name)} {'REAL' if c.kind in (tl.NUMBER, tl.BOOL) else 'TEXT'}" for c in table.columns)
        self.db.execute(f"CREATE TABLE {_quoted(name)} ({tl.ROW} INTEGER, {cols})")
        self.db.execute("BEGIN")
        self.db.executemany(f"INSERT INTO {_quoted(name)} VALUES ({', '.join('?' * (len(table.columns) + 1))})", rows)
        self.db.execute("COMMIT")
        self.columns[name.casefold()] = (table, name)

    def _only_reading(self, action, table, column, _db, _trigger):
        if action == sqlite3.SQLITE_READ and table:
            self.read.add((table.casefold(), column))
        return sqlite3.SQLITE_OK if action in _ALLOWED else sqlite3.SQLITE_DENY

    def close(self):
        self.db.close()


def _quoted(name) -> str:
    return '"' + name.replace('"', '""') + '"'


# ── 读 ────────────────────────────────────────────────

def _open(paths, header_row, should_stop) -> _Book:
    """paths：[(完整路径, 编码或 None)]。和上次是同一组、都没变，就用上次读好的。"""
    global _kept
    key = (tuple((os.path.normcase(p), (st := os.stat(p)).st_size, st.st_mtime_ns) for p, _e in paths), header_row)
    if _kept is not None and _kept.key == key:
        return _kept
    _drop()
    budget, tables, notes, taken, live = tl._Budget(should_stop), [], [], {"main", "temp"}, []

    def named(want, file):
        """表名：工作表名 / 文件名；重了就带上文件名。"""
        name = want
        if name.casefold() in taken:
            name = f"{tl.base_name(file)}_{want}"
        base, n = name, 2
        while name.casefold() in taken or name.casefold().startswith("sqlite_"):
            name, n = f"{base}_{n}", n + 1
        taken.update((name.casefold(), f"{name}_合计行".casefold()))
        return name

    for path, encoding in paths:
        file, ext = os.path.basename(path), os.path.splitext(path)[1].lower()
        if ext in tl.TEXTS:
            tables.append(tl.read_csv(path, encoding, named(tl.base_name(path), file), file, header_row, budget))
            continue
        if ext in tl.DATABASES:
            live.append((named(tl.base_name(path), file), path))
            continue
        if ext == ".xls":
            from . import doc_upgrade
            from .doc_convert import ConvertError
            try:
                data, _new, note = doc_upgrade.upgrade(path, should_stop=should_stop)
            except (doc_upgrade.NotOldFormat, ConvertError) as e:
                raise TableError(f"{file} 是老格式的 Excel，没读成：{e}。可以请用户另存为 .xlsx 再查") from None
            notes.append(f"{file}：{note}")
        else:
            with open(path, "rb") as f:
                data = f.read()
        tables += tl.read_workbook(data, lambda title, file=file: (named(title, file), f"{file} · {title}"), header_row, budget)
    _kept = _Book(key, tables, notes, live)
    return _kept


def _drop():
    global _kept
    if _kept is not None:
        _kept.close()
        _kept = None


def forget():
    """放一会儿没人用：读好的丢掉，还内存。"""
    with _lock:
        _drop()


def _keep_a_while():
    global _timer
    if _kept is not None and _kept.live:                 # 挂着数据库文件的不留：占着它，别的程序删不掉、换不了
        _drop()
        return
    if _timer is not None:
        _timer.cancel()
    _timer = threading.Timer(KEEP_S, forget)
    _timer.daemon = True
    _timer.start()


# ── 说 ────────────────────────────────────────────────

def _shape(table) -> str:
    return f"{table.source}：{table.count} 行 × {len(table.columns)} 列，{table.header}"


def _describe_live(book) -> list:
    """数据库里有哪些表、每列什么类型、多少行。大表数起来慢，一共只数两秒。"""
    end = time.monotonic() + 2
    book.db.set_progress_handler(lambda: time.monotonic() > end, 20_000)
    out = []
    try:
        for name, (file, tables) in book.live.items():
            out.append(f"## 数据库 {file}（{len(tables)} 张表；两个库里表名一样时写成 {_quoted(name)}.表名）")
            for kind, table, columns in tables:
                try:
                    rows = f"{book.db.execute(f'SELECT count(*) FROM {_quoted(name)}.{_quoted(table)}').fetchone()[0]} 行"
                except sqlite3.Error:
                    rows = "行数没数完"
                out.append(f"### {_quoted(table)}（{'视图，' if kind == 'view' else ''}{rows}）\n" + "、".join(f"{c} {t}".strip() for c, t in columns[:150]) + (f"……共 {len(columns)} 列" if len(columns) > 150 else ""))
                if sum(map(len, out)) > MAX_CHARS:
                    return [*out, f"（太长了，没列完。表名：{'、'.join(t for _k, t, _c in tables)[:3000]}）"]
    finally:
        book.db.set_progress_handler(None, 0)
    return out


def _describe(book) -> str:
    out, size = [*book.note, *_describe_live(book)], 0
    for i, t in enumerate(book.tables):
        size = sum(map(len, out))
        if size > MAX_CHARS:
            out.append(f"（太长了，还有 {len(book.tables) - i} 张表没介绍：{'、'.join(_quoted(x.name) for x in book.tables[i:i + 40])}）")
            break
        if not t.columns:
            out.append(f"### {_quoted(t.name)}（{t.source}）\n空的")
            continue
        out.append(f"### {_quoted(t.name)}\n{_shape(t)}")
        out += [f"注意：{text}" for _c, text in t.notes]
        head = book.db.execute(f"SELECT * FROM {_quoted(t.name)} LIMIT 3").fetchall()
        lines = [_table_line(["列名", "类型", "前三行"])]
        for i, c in enumerate(t.columns[:150], 1):
            kind = f"{c.kind}，带时间" if c.has_time else c.kind
            lines.append(_table_line([_cell_text(c.name), kind, "、".join(_shown(r[i])[:40] or "（空）" for r in head)]))
        out.append("\n".join(lines))
        if len(t.columns) > 150:
            out.append("还有这些列：" + "、".join(_quoted(c.name) for c in t.columns[150:])[:3000])
    if not book.tables:
        return "\n".join(out)
    out.append(f"每张表还有一列 {tl.ROW}：在原文件里是第几行。列名有空格、括号时用双引号括起来。")
    return "\n".join(out)


def _shown(value) -> str:
    if isinstance(value, bytes):
        return f"（二进制，{len(value)} 字节）"
    return _cell_text(_xlsx_value(value))


def _have(book) -> str:
    text = "\n".join(f"- {_quoted(t.name)}：" + "、".join(_quoted(c.name) for c in t.columns) for t in book.tables if t.columns)
    text += "".join(f"\n- {_quoted(table)}：" + "、".join(_quoted(c) for c, _t in columns) for _file, tables in book.live.values() for _kind, table, columns in tables)
    return text if len(text) < 4000 else text[:4000] + "…"


def _used(book) -> list:
    """用到了哪几张表的哪几列：[(表, {列名})]。"""
    used = {}
    for name, column in book.read:
        table, _name = book.columns.get(name, (None, ""))
        if table is not None:
            used.setdefault(id(table), (table, set()))[1].add(column)
    return list(used.values())


def _about(book) -> list:
    """用到的那几张表、那几列要说明的。"""
    out = []
    for table, columns in _used(book):
        out.append(_shape(table))
        out += [f"注意：{text}" for c, text in table.notes if not c or c in columns]
    return out


# ── 查 ────────────────────────────────────────────────

# 一句查询切成一段一段：引号里的、方括号里的、注释各是一段。方括号要有 ] 收尾才算；后面再没有 ] 的那个 [ 连同剩下的整截进第 1 组，
# 交给不认方括号的 _LOOSE 接着切。那以后的 [ 都配不上，让每个都往后找一遍 ] 的话，一长串 [ 就按长度的平方变慢
_PIECES = r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`(?:[^`]|``)*`|--[^\n]*|/\*.*?(?:\*/|\Z)|/|[^'"`\[/-]+"""
_TOKEN = re.compile(_PIECES + r"|\[[^\]]*\]|(\[.*)|.", re.S)
_LOOSE = re.compile(_PIECES + r"|.", re.S)


def _tokens(sql) -> list:
    out = []
    for m in _TOKEN.finditer(sql):
        if m[1] is None:
            out.append(m[0])
        else:
            out += _LOOSE.findall(m[1])
    return out


# *+：开头的空白和注释吃了就不退。会退的话，每段注释都可以改成「到后面某一个 */ 才结束」，开头几十段注释、后面又不是 SELECT，
# 试法按 2 的几十次方涨（30 段 /**/ 要一分多钟）；也不会再把「/* */ 别的 */ select」这种认成 SELECT 开头
_STARTS = re.compile(r"(?:\s|--[^\n]*(?:\n|\Z)|/\*.*?\*/)*+(?:select|with|values)\b", re.I | re.S)
ONLY = "只能查（SELECT），不能改数据、建表，也碰不到别的文件。要改表格用 edit_excel"


def _real_division(sql) -> str:
    """每个除号前面乘上 1.0：整数除整数也带小数。乘和除一样紧、从左往右算，所以不改变先后。引号、注释里的不动。"""
    return "".join(" * 1.0 / " if t == "/" else t for t in _tokens(sql))


_BAD_DATE = re.compile(r"'(\d{4})([-/])(\d{1,2})(?:\2(\d{1,2}))?(?=[ '%])")


def _bad_date(sql):
    """条件里的日期没写成 2026-01-05（只到月的 2026-01）：按字比会比错。返回 (写的, 该写成)。"""
    for t in _tokens(sql):
        if m := _BAD_DATE.match(t):
            want = f"{m[1]}-{int(m[3]):02d}" + (f"-{int(m[4]):02d}" if m[4] else "")
            if not t.startswith(f"'{want}"):
                return m[0].strip("' "), want
    return None


def _named_in_single_quotes(sql, columns, read) -> list:
    """写成 '金额' 的列名：那是一段文字，不是列，SUM('金额') 给 0。查询又没真的用到这一列，多半是写错了。"""
    names = {c.name.casefold(): c.name for c in columns}
    said = [t[1:-1].replace("''", "'").casefold() for t in _tokens(sql) if t[:1] == "'" and len(t) > 2]
    return [names[s] for s in dict.fromkeys(said) if s in names and names[s] not in read]


def run(paths, sql="", header_row=0, max_rows=DEFAULT_ROWS, should_stop=None) -> str:
    """paths：[(完整路径, 编码或 None)]。不给 sql 就介绍有哪些表和列。读不了、查不了抛 TableError。"""
    should_stop = should_stop or (lambda: False)
    with _lock:
        try:
            book = _open(paths, header_row, should_stop)
            text = _select(book, sql.strip().rstrip(";").strip(), max(1, min(int(max_rows), MAX_ROWS)), should_stop) if sql.strip() else _describe(book)
        finally:
            _keep_a_while()
    return text


def _fetch(book, sql, max_rows, should_stop) -> tuple:
    """跑一句查询。返回 (列名, 前 max_rows 行, 一共几行)。"""
    if not _STARTS.match(sql):
        raise TableError(ONLY)
    db, end, stopped = book.db, time.monotonic() + QUERY_S, []

    def tick():
        if time.monotonic() > end or should_stop():
            stopped.append(should_stop())
            return 1
        return 0
    book.read = set()
    db.set_progress_handler(tick, 20_000)
    try:
        got = db.execute(_real_division(sql))
        heads = [d[0] for d in got.description or ()]
        rows = got.fetchmany(max_rows)
        total = len(rows)
        while total < COUNT_MAX and (more := len(got.fetchmany(5000))):
            total += more
    except MemoryError:
        raise TableError("这个查询要的内存太多了，停下了。是不是两张表连接时少了条件？") from None
    except sqlite3.Error as e:
        raise TableError(_why(book, e, stopped)) from None
    finally:
        db.set_progress_handler(None, 0)
    return heads, rows, total


def _select(book, sql, max_rows, should_stop) -> str:
    heads, rows, total = _fetch(book, sql, max_rows, should_stop)
    used = [(book.columns[name][0], column) for name, column in book.read if name in book.columns]
    if any(c.kind == tl.DATE and c.name == column for t, column in used for c in t.columns) and (bad := _bad_date(sql)):
        raise TableError(f"日期要写成 '{bad[1]}'（写的是 '{bad[0]}'）：表里的日期都是这个样子，按字比先后，写法不一样会比错")
    text = _answer(book, heads, rows, total)
    if wrong := _named_in_single_quotes(sql, [c for t in {id(t): t for t, _c in used}.values() for c in t.columns], {column for _t, column in used}):
        text = "⚠️ " + "、".join(f"'{n}'" for n in wrong) + f" 用的是单引号，是一段文字，不是列，结果不对。列名用双引号：{_quoted(wrong[0])}\n\n" + text
    return text


def pick(paths, sheet, where, header_row, should_stop) -> tuple:
    """填模板用：挑出几行，每格是 (值, 数字格式)，照表格里显示的样子写成字。返回 (列名, [{列名: (值, 格式)}], 说明)。

    挑行用查表的库，值却从文件里另读一遍：库里的数字列把「面议」这种认不成数的清空了，日期、金额的样子也没了。"""
    path, encoding = paths[0]
    if os.path.splitext(path)[1].lower() in tl.DATABASES:
        raise TableError("填模板的数据要是 Excel 或 CSV；数据库里的先用 query_table 查出来，用 write_excel 存成表")
    with _lock:
        try:
            book = _open(paths, header_row, should_stop)
            tables = [t for t in book.tables if t.columns]
            if not tables:
                raise TableError(f"{os.path.basename(path)} 是空的")
            wanted = [t for t in tables if t.source.rpartition(" · ")[2].casefold() == sheet.strip().casefold()] if sheet.strip() else tables
            if len(wanted) != 1:
                raise TableError(("没有叫" + f"「{sheet}」的工作表" if sheet.strip() else "有好几个工作表，用 sheet 说是哪一个") + f"。有：{'、'.join(t.source.rpartition(' · ')[2] for t in tables)}")
            table = wanted[0]
            sql = f"SELECT {tl.ROW}, * FROM {_quoted(table.name)}" + (f" WHERE {where.strip()}" if where.strip() else "")
            _heads, rows, total = _fetch(book, sql, PICK_MAX, should_stop)
        finally:
            _keep_a_while()
    if total > len(rows):
        raise TableError(f"符合条件的有 {total} 行，一次最多 {PICK_MAX} 行")
    heads = [c.name for c in table.columns[:table.width]]
    raw = tl.raw_cells(path, encoding, table.source.rpartition(" · ")[2], {row[0] for row in rows}, should_stop)
    out = []
    for line, _again, *stored in rows:
        cells = raw.get(line, [])
        record = {}
        for i, name in enumerate(heads):
            value, fmt = cells[i] if i < len(cells) else (None, "General")
            if value is None and stored[i] is not None:          # 竖着合并的格：文件里只有第一行有字，库里已经补齐了
                value = stored[i]
            if isinstance(value, str) and value.upper() in tl._ERRORS:
                raise TableError(f"第 {line} 行的「{name}」是错误值 {value}，先把表改好")
            record[name] = value, fmt
        out.append(record)
    notes = [text for _column, text in table.notes if "合计" in text or "没存算好的结果" in text or "藏起来" in text]
    return heads, out, notes


def _why(book, error, stopped) -> str:
    text = str(error)
    if stopped:
        return "已停止" if stopped[0] else f"这个查询跑了 {QUERY_S} 秒还没完，停下了。是不是两张表连接时少了条件？"
    if "not authorized" in text or "authorization" in text:
        return ONLY
    if "one statement at a time" in text:
        return "一次只能查一句"
    if "no such column" in text or "no such table" in text or "ambiguous column" in text:
        return f"{text.split(' - ')[0]}\n有这些表和列：\n{_have(book)}"
    return f"SQL 没跑成：{text}"


def _answer(book, heads, rows, total) -> str:
    lines, size, shown = [_table_line([_cell_text(h) for h in heads]), _table_line(["---"] * len(heads))], 0, 0
    for row in rows:
        cells = [_shown(v) for v in row]
        line = _table_line([c if len(c) <= CELL_CHARS else c[:CELL_CHARS] + "…" for c in cells])
        size += len(line)
        if size > MAX_CHARS and shown:
            break
        lines.append(line)
        shown += 1
    if not rows:
        # 常见的是日期写法对不上（date(…) = '2026-03'）：说清楚存成什么样，不然它换着法子一遍遍试
        days = [c.name for table, columns in _used(book) for c in table.columns if c.kind == tl.DATE and not c.has_time and c.name in columns]
        lines = ["没有符合的行。", *(f"「{name}」存的是 2026-03-05 这样的文字；按月写 strftime('%Y-%m', \"{name}\") = '2026-03'" for name in days[:3])]
    count = f"{total} 行以上" if total >= COUNT_MAX else f"{total} 行"
    tail = [f"（共 {count}，只列了前 {shown} 行；要汇总就写进 SQL 里，别拿这几行去推）"] if total > shown else []
    about = _about(book)
    return "\n".join([*lines, *tail, *(["", *about] if about else [])])
