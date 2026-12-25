"""把 Excel / CSV 读成能查的表：找表头、认每一列是数字、日期还是文字。查询在 table_query.py。

算错比报错糟得多：求和少了几格、合计行加了两遍，出来的数看着都很正常。所以拿不准的地方只有两种做法——不改动它，或者改了就在
`notes` 里说清是哪几行。每条说明都带着它讲的是哪一列，查询只把用到的那几列的说明带给模型。

认类型的规矩：
- CSV 里什么都是文字，Excel 里也常有「存成文本的数字」。一列里非空的都像数字才当数字；像编号的（0 开头、超过 15 位、列名叫编号 / 电话 /
  身份证……）留成文字，不然开头的 0 会丢、长号码会失真。
- 八成以上像数字、剩下几个不是的（「待定」）：当数字，那几格当空着，原文另放一列，一个都不丢。日期同样。
- 不拆的：「1.2万」「约 300」这类，留成文字。
"""
from __future__ import annotations

import csv
import datetime as _dt
import io
import os
import re
import unicodedata
import warnings
import zipfile
from dataclasses import dataclass, field

from .doc_formats import _xlsx_value

DATABASES = (".db", ".sqlite", ".sqlite3", ".db3")
SPREADSHEETS = (".xlsx", ".xlsm")
TEXTS = (".csv", ".tsv", ".txt")
MAX_PART = 600_000_000          # 一个工作表解压以后最多这么大（字节）
MAX_CELLS = 5_000_000            # 一次最多读这么多格（读进内存查，再多就太占了）
MOSTLY = 0.8                     # 一列里至少这么多像数字 / 日期，剩下的才当「填得不对的几格」
ROW = "_row"                     # 每张表多一列：在原文件里是第几行
_LISTED = 6                      # 一条说明里最多点名几行

NUMBER, DATE, TEXT, BOOL = "数字", "日期", "文字", "是否（1 / 0）"

_BLANKS = {"-", "--", "—", "——", "－", "/", "\\", "n/a", "na", "null", "none", "nan", "无", "暂无", "空", "未填"}
_ERRORS = {"#N/A", "#DIV/0!", "#REF!", "#VALUE!", "#NAME?", "#NUM!", "#NULL!", "#SPILL!", "#CALC!", "#FIELD!", "#GETTING_DATA"}
_TOTALS = {"合计", "总计", "小计", "总和", "汇总", "累计", "共计", "total", "totals", "subtotal", "grandtotal", "sum", "合計", "総計", "小計"}
_ENDS_AS_TOTAL = re.compile(r"(?:汇总|合计|总计|小计|合計|総計|小計|(?:^|\s)(?:sub)?total)\s*[:：]?\s*$", re.I)          # 英文的前面要空格：http_requests_total 是指标名
_CODE_HEADS = re.compile(r"编号|編號|代码|编码|号码|番号|電話|电话|手机|身份证|邮编|工号|学号|单号|账号|帐号|卡号|条码|证号|(^|[\W_])(id|code|no|phone|tel|zip|sku|isbn)$", re.I)
_DATE_HEADS = re.compile(r"日期|时间|日時|日付|年月|月份|(^|[\W_])(date|time|day|month|datetime|at)$", re.I)
_NUM = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+|\d{1,3}(?:,\d{3})+(?:\.\d+)?)(?:[eE][+-]\d+)?")
_MONEY = "¥$€£₩"                  # 全角的 ￥ 先换成了半角


class TableError(Exception):
    """读不了，说明直接给模型看。"""


@dataclass
class Column:
    name: str                              # SQL 里的列名：就是表头上的字，重名的加 _2
    kind: str = TEXT
    has_time: bool = False                 # 日期列：带几点几分


@dataclass
class Table:
    name: str
    source: str                            # 「文件名」或「文件名 · 工作表」
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)          # [(第几行, 值…)]，值只有 None / float / str
    totals: list = field(default_factory=list)        # 像合计的行，样子同 rows，没算进去
    notes: list = field(default_factory=list)         # [(列名或空串, 说明)]；空串：整张表的
    header: str = ""                       # 表头在哪（给人看的）
    head_line: int = 0                     # 表头最底下那行是第几行，没有是 0
    width: int = 0                         # 前这么多列就是文件里的列，后面的是另加的「列名_原文」
    count: int = 0                         # 多少行。rows 放进库里以后就清掉了，留着这个数

    def note(self, text, column=""):
        self.notes.append((column, text))


# ── 一格 ──────────────────────────────────────────────

def _clean(value):
    """去掉前后空白（包括全角空格）；空的、只有空白的是 None。返回 (值, 有没有去掉过空白)。"""
    if not isinstance(value, str):
        return value, False
    text = value.strip().strip("\u200b\ufeff").strip()
    return (text or None), bool(text) and text != value


def to_number(text: str):
    """文字写的数字 → float；不像数字是 None。认千分位、货币符号、百分号、括号表示的负数、全角。"""
    s = unicodedata.normalize("NFKC", text).replace("−", "-").strip()
    negative = False
    if len(s) > 2 and s[0] == "(" and s[-1] == ")":
        negative, s = True, s[1:-1].strip()
    sign = ""
    if re.match(rf"[+-]\s*[{_MONEY}]", s):                          # -¥100
        sign, s = s[0], s[1:].lstrip()
    if s and s[0] in _MONEY:
        s = s[1:].lstrip()
    if s.endswith("元"):
        s = s[:-1].rstrip()
    percent = s.endswith("%")
    if percent:
        s = s[:-1].rstrip()
    if not _NUM.fullmatch(s) or (sign or negative) and s[0] in "+-":
        return None
    n = float(sign + s.replace(",", ""))
    if percent:
        n = float(f"{n / 100:.15g}")
    return -n if negative else n


def looks_like_code(text: str) -> bool:
    """像编号不像数量：0 开头（0、0.5 不算）、数字多到存成数会失真。"""
    s = unicodedata.normalize("NFKC", text).strip()
    return bool(re.fullmatch(r"0\d+", s)) or s.isdigit() and len(s) > 15


_YMD = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?(?:[T\s]+(\d{1,2})[:时](\d{1,2})(?:[:分](\d{1,2})(?:\.\d+)?)?\s*[秒分]?(?:Z|[+-]\d\d:?\d\d)?)?")
_YM = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*月?")
_COMPACT = re.compile(r"(19|20)(\d\d)(\d\d)(\d\d)")
_XXY = re.compile(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?:\s+(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?")


def _made(y, m, d, *clock):
    try:
        return _dt.datetime(int(y), int(m), int(d), *(int(c or 0) for c in clock))
    except ValueError:
        return None


def to_date(text: str, compact=False, day_first=None):
    """文字写的日期 → datetime。compact：20260105 这样的也认；day_first：01/02/2026 哪个是日，不知道（None）就不认。"""
    s = unicodedata.normalize("NFKC", text).strip()
    if m := _YMD.fullmatch(s):
        return _made(*m.groups())
    if compact and (m := _COMPACT.fullmatch(s)):
        return _made(m[1] + m[2], m[3], m[4])
    if day_first is not None and (m := _XXY.fullmatch(s)):
        a, b, y, *clock = m.groups()
        return _made(y, b, a, *clock) if day_first else _made(y, a, b, *clock)
    return None


def _day_first(texts):
    """这一列 01/02/2026 这样的写法哪个是日：有超过 12 的才看得出来。看不出来、互相矛盾是 None。"""
    pairs = [(int(m[1]), int(m[2])) for t in texts if (m := _XXY.fullmatch(unicodedata.normalize("NFKC", t).strip()))]
    first, second = any(a > 12 for a, _b in pairs), any(b > 12 for _a, b in pairs)
    return None if first == second else first


def _where(rows) -> str:
    return "第 " + "、".join(str(r) for r in rows[:_LISTED]) + " 行" + (f"等 {len(rows)} 处" if len(rows) > _LISTED else "")


# ── 一列 ──────────────────────────────────────────────

def _shape_column(table, name, cells, kept):
    """cells：[(第几行, 原来的值)]。返回 (Column, 值…)。认不准的那几格原文放进 kept[列名_原文]。"""
    col, values, lines = Column(name), [v for _r, v in cells], [r for r, _v in cells]
    errors = [r for r, v in cells if isinstance(v, str) and v.upper() in _ERRORS]
    if errors:
        words = sorted({v for v in values if isinstance(v, str) and v.upper() in _ERRORS})
        table.note(f"「{name}」有 {len(errors)} 格是错误值（{'、'.join(words)}，{_where(errors)}），当空着算", name)
    values = [None if isinstance(v, str) and v.upper() in _ERRORS else v for v in values]
    # 「—」「无」在数字列、日期列里是没填；在文字列里是正经的值（是否有车：有 / 无），留着
    filled = [(i, v) for i, v in enumerate(values) if v is not None and not (isinstance(v, str) and v.lower() in _BLANKS)]
    if not filled:
        return col, [None if v is None else _text(v) for v in values]
    if all(isinstance(v, bool) for _i, v in filled):
        col.kind = BOOL
        return col, _only({i: float(v) for i, v in filled}, values)
    if all(isinstance(v, _dt.timedelta) for _i, v in filled):
        table.note(f"「{name}」是时长，换算成了小时", name)
        col.kind = NUMBER
        return col, _only({i: v.total_seconds() / 3600 for i, v in filled}, values)

    dates = _as_dates(name, filled)
    if len(dates) >= MOSTLY * len(filled) and dates:
        col.kind, col.has_time = DATE, any(d.time() != _dt.time(0) for d in dates.values())
        # 零点的只写日期：一列里只要有一格带时间就全写上 00:00:00 的话，= '2026-01-31'、<= '2026-01-31'、和别的表按日期连接都对不上
        out = [None if i not in dates else dates[i].isoformat(sep=" ", timespec="seconds") if dates[i].time() != _dt.time(0) else dates[i].date().isoformat() for i in range(len(values))]
        if col.has_time:
            one = next(d for d in dates.values() if d.time() != _dt.time(0))
            table.note(f"「{name}」带时间，存的是 {one:%Y-%m-%d %H:%M:%S} 这样：按哪天比、按天分组写 date(\"{name}\") = '{one:%Y-%m-%d}'，按月写 strftime('%Y-%m', \"{name}\") = '{one:%Y-%m}'", name)
        _keep_odd(table, name, "日期", filled, dates, lines, kept, len(values))
        return col, out

    numbers, codes, percents = {}, [], 0
    for i, v in filled:
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            if abs(v) < 1e300:
                numbers[i] = float(v)
        elif isinstance(v, str):
            if looks_like_code(v):
                codes.append(lines[i])
            elif (n := to_number(v)) is not None:
                numbers[i] = n
                percents += unicodedata.normalize("NFKC", v).endswith("%")
    typed_as_text = [i for i in numbers if isinstance(values[i], str)]
    ids = _CODE_HEADS.search(name) or _same_long(values[i] for i in typed_as_text)
    if len(numbers) >= MOSTLY * len(filled) and numbers and not codes and not (typed_as_text and ids):
        col.kind = NUMBER
        if percents:
            table.note(f"「{name}」的百分号换成了小数：12% 是 0.12", name)
        if _DATE_HEADS.search(name) and all(20000 < n < 80000 and n.is_integer() for n in numbers.values()):
            table.note(f"「{name}」看着像没设成日期格式的 Excel 日期（{int(next(iter(numbers.values())))} 这样的数），照数字存的", name)
        _keep_odd(table, name, "数字", filled, numbers, lines, kept, len(values))
        return col, _only(numbers, values)

    if codes and len(numbers) + len(codes) >= MOSTLY * len(filled):
        table.note(f"「{name}」里有 0 开头或很长的号码（{_where(codes)}），按文字存；要比大小先 CAST(\"{name}\" AS REAL)", name)
    elif numbers and not ids and len(numbers) > 0.2 * len(filled):
        table.note(f"「{name}」文字和数字混着（{len(filled)} 格里 {len(numbers)} 格是数字），按文字存，直接求和、比大小不可靠", name)
    unclear = [lines[i] for i, v in filled if isinstance(v, str) and _XXY.fullmatch(unicodedata.normalize("NFKC", v).strip())]
    if len(unclear) >= MOSTLY * len(filled):
        table.note(f"「{name}」像日期，但 01/02/2026 这种写法分不清哪个是日、哪个是月，按文字存，不能比先后", name)
    return col, [None if v is None else _text(v) for v in values]


def _only(good, values) -> list:
    return [good.get(i) for i in range(len(values))]


def _text(value) -> str:
    if isinstance(value, str):
        m = _YM.fullmatch(unicodedata.normalize("NFKC", value))
        return f"{m[1]}-{int(m[2]):02d}" if m and 1 <= int(m[2]) <= 12 else value        # 2026年1月 → 2026-01，才排得对先后
    return _xlsx_value(value)


def _same_long(texts) -> bool:
    """都是一样长、11 位以上的纯数字：手机号、单号。"""
    seen = [unicodedata.normalize("NFKC", t).strip() for t in texts]
    return len(seen) > 1 and len({len(t) for t in seen}) == 1 and len(seen[0]) >= 11 and all(t.isdigit() for t in seen)


def _as_dates(name, filled) -> dict:
    texts = [v for _i, v in filled if isinstance(v, str)]
    day_first = _day_first(texts) if texts else None
    compact = bool(_DATE_HEADS.search(name))
    out = {}
    for i, v in filled:
        if isinstance(v, _dt.datetime):
            out[i] = v.replace(microsecond=0)
        elif isinstance(v, _dt.date):
            out[i] = _dt.datetime(v.year, v.month, v.day)
        elif isinstance(v, str) and (d := to_date(v, compact, day_first)) is not None:
            out[i] = d
        elif compact and isinstance(v, int) and not isinstance(v, bool) and (d := to_date(str(v), True)) is not None:
            out[i] = d
    return out


def _keep_odd(table, name, what, filled, good, lines, kept, count):
    """像数字（日期）的那一列里剩下的几格：当空着，说一声，原文另放一列。"""
    odd = [(i, v) for i, v in filled if i not in good]
    if not odd:
        return
    sample = "、".join(f"「{_text(v)[:20]}」" for v in list(dict.fromkeys(v for _i, v in odd))[:3])
    table.note(f"「{name}」有 {len(odd)} 格不是{what}（{sample}，{_where([lines[i] for i, _v in odd])}），当空着算，原文在「{name}_原文」", name)
    raw = [None] * count
    for i, v in odd:
        raw[i] = _text(v)
    kept.append((f"{name}_原文", raw))


# ── 一张表：表头、合计、合并 ────────────────────────────

def _is_text(v) -> bool:
    return isinstance(v, str) and to_number(v) is None and to_date(v) is None


def _find_header(grid, width, merges):
    """表头在第几个（grid 的下标）、占几行；没有表头返回 (None, 0)。

    grid：[(第几行, [值…])]，空行不在里面。前面只有一格字的行（「2026 年销售报表」）是标题，不是表头。"""
    for at, (line, cells) in enumerate(grid[:30]):
        filled = [v for v in cells if v is not None]
        if len(filled) < min(2, width):
            continue
        if any(r1 == line and c2 - c1 + 1 >= max(2, width - 1) for r1, c1, _r2, c2 in merges):
            continue                                     # 横着合并了一整行的大标题
        if not _like_heads(cells, grid[at + 1][1] if at + 1 < len(grid) else []):
            return None, 0                               # 上来就是数据
        deep = max((r2 for r1, _c1, r2, _c2 in merges if r1 == line), default=line)      # 竖着合并的「地区」：表头占到它的底
        wide = any(r1 == line and c2 > c1 for r1, c1, _r2, c2 in merges)                 # 横着合并的「一季度」：下面那行才是各列
        rows = 1
        while at + rows < len(grid) and rows < 4 and (grid[at + rows][0] <= deep or wide and rows == 1) and all(
                _is_text(v) for v in grid[at + rows][1] if v is not None):
            rows += 1
        return at, rows
    return None, 0


def _like_heads(cells, below) -> bool:
    """这一行像表头：都是字；或者开头是字、后面是一排年份 / 日期（各年、各月一列），而下一行同样的位置不是。"""
    filled = [(c, v) for c, v in enumerate(cells) if v is not None]
    marks = [(c, v) for c, v in filled if not _is_text(v)]
    if not marks:
        return True
    under = [below[c] if c < len(below) else None for c, _v in marks]
    return len(marks) < len(filled) and len({str(v) for _c, v in marks}) == len(marks) and all(_is_period(v) for _c, v in marks) and not any(
        _is_period(v) for v in under)


def _is_period(v) -> bool:
    if isinstance(v, (_dt.datetime, _dt.date)):
        return True
    if isinstance(v, str):
        if to_date(v) is not None:
            return True
        v = to_number(v)
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 1900 <= v <= 2100 and v == int(v)


def _names(heads, width, letters) -> tuple:
    """每列叫什么，和要说一声的。heads：表头的几行。"""
    names, notes, taken = [], [], {ROW}
    for c in range(width):
        parts = []
        for head in heads:
            text = re.sub(r"\s+", " ", _text(head[c])).strip() if c < len(head) and head[c] is not None else ""
            if text and text not in parts:
                parts.append(text)
        base = "_".join(parts) or f"列{letters(c + 1)}"
        if not parts and heads:
            notes.append(f"{letters(c + 1)} 列没有表头，叫它「{base}」")
        name, n = base, 2
        while name.casefold() in taken:                  # SQL 的列名不分大小写
            name, n = f"{base}_{n}", n + 1
        if name != base:
            notes.append(f"有两列都叫「{base}」，{letters(c + 1)} 列改叫「{name}」")
        taken.add(name.casefold())
        names.append(name)
    return names, notes


def _is_total(cells) -> bool:
    words = [re.sub(r"[\s:：]", "", v).lower() for v in cells if _is_text(v)]
    if any(w in _TOTALS for w in words[:3]):
        return True
    # 「北京 汇总」（Excel 分类汇总写的）、「华东小计」：以这些词结尾、整行别的都是数，才算。还有别的字的是正经一行（「月度汇总」表、负责人…）
    # CSV 里的数还是字，转得成数的也算
    if len(words) != 1 or not any(not isinstance(v, bool) and (isinstance(v, (int, float)) or isinstance(v, str) and to_number(v) is not None) for v in cells):
        return False
    return bool(_ENDS_AS_TOTAL.search(next(v for v in cells if _is_text(v))))


def build(name, source, rows, *, header_row=0, merges=(), hidden=(), no_result=()) -> Table:
    """rows：[(第几行, [值…])]，值是读出来的样子。header_row：表头在第几行（0 = 自己找）。
    merges：[(上, 左, 下, 右)]；hidden：藏着的行；no_result：有公式、没存结果的格 [(行, 列)]。行列都从 1 数。"""
    from openpyxl.utils import get_column_letter as letters
    table, trimmed, grid = Table(name, source), 0, []
    for line, cells in rows:
        out = []
        for v in cells:
            v, cut = _clean(v)
            trimmed += cut
            out.append(v)
        while out and out[-1] is None:
            out.pop()
        if out:
            grid.append((line, out))
    if not grid:
        table.note("空的")
        return table
    width = max(len(cells) for _line, cells in grid)
    if header_row:
        at = next((i for i, (line, _c) in enumerate(grid) if line == header_row), None)
        if at is None:
            raise TableError(f"{source} 的第 {header_row} 行是空的，不能当表头")
        depth = 1
    else:
        at, depth = _find_header(grid, width, merges)
    by_line = dict(grid)
    heads = []
    if at is not None:
        heads = [cells + [None] * (width - len(cells)) for _line, cells in grid[at:at + depth]]
        for r1, c1, r2, c2 in merges:                    # 合并的表头：每一格都是那几个字
            for i, (line, _c) in enumerate(grid[at:at + depth]):
                if r1 <= line <= r2 and r1 in by_line and c1 <= len(by_line[r1]):
                    for c in range(c1, min(c2, width) + 1):
                        heads[i][c - 1] = by_line[r1][c1 - 1]
        first, last = grid[at][0], grid[at + depth - 1][0]
        table.head_line = last
        table.header = f"表头是第 {first} 行" if depth == 1 else f"表头是第 {first}–{last} 行，两层的名字用 _ 连起来"
        if at:
            table.note(f"表头上面的第 {'、'.join(str(line) for line, _c in grid[:at])} 行没算数据")
        body = grid[at + depth:]
    else:
        table.header, body = "没找到表头，列用字母叫", grid
    names, notes = _names(heads, width, letters) if heads else ([letters(c + 1) for c in range(width)], [])
    for text in notes:
        table.note(text)
    if trimmed:
        table.note(f"有 {trimmed} 格前后多了空格，去掉了")

    data = [(line, cells + [None] * (width - len(cells))) for line, cells in body]
    _spread_merges(table, names, data, merges, letters)
    totals = {i for i, (_line, cells) in enumerate(data) if _is_total(cells)}
    if len(totals) > max(3, .45 * len(data)):            # 近一半都「像合计」：多半是一种类型，不是合计行。拿不准，不动它，说一声
        table.note(f"有 {len(totals)} 行写着「合计」一类的字（{_where([data[i][0] for i in sorted(totals)])}），太多了，没当成合计行，也算在内；要去掉自己加条件")
        totals = set()
    keep = [row for i, row in enumerate(data) if i not in totals]
    if totals:
        lines = [data[i][0] for i in sorted(totals)]
        table.note(f"{_where(lines)}像是合计，没算进来（不然会重复加）；要看它们查 \"{name}_合计行\"")

    extra, columns, table.width = [], [], len(names)
    for c, column in enumerate(names):
        col, values = _shape_column(table, column, [(line, cells[c]) for line, cells in keep], extra)
        table.columns.append(col)
        columns.append(values)
    for column, values in extra:
        name_, n = column, 2
        while name_.casefold() in {x.name.casefold() for x in table.columns}:
            name_, n = f"{column}_{n}", n + 1
        table.columns.append(Column(name_))
        columns.append(values)
    table.rows = [(line, *(values[i] for values in columns)) for i, (line, _cells) in enumerate(keep)]
    table.count = len(table.rows)
    table.totals = [(data[i][0], *(_plain(v, col) for v, col in zip(data[i][1], table.columns)), *([None] * len(extra))) for i in sorted(totals)]

    _say_missing(table, names, no_result, {line for line, _cells in keep})
    kept_hidden = [line for line, _cells in keep if line in hidden]
    if kept_hidden:
        table.note(f"有 {len(kept_hidden)} 行是藏起来或筛掉的（{_where(kept_hidden)}），也算在内")
    _say_second_table(table, keep, body)
    return table


def _plain(value, col):
    """合计行里的一格：数字列里的转成数，别的写成文字。"""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and col.kind == NUMBER and (n := to_number(value)) is not None:
        return n
    return None if value is None else _text(value)


def _spread_merges(table, names, data, merges, letters):
    """数据里竖着合并的格：文字填到每一行（「华东」合并了 5 行，只有第一行有字，不填的话分组会少算 4 行）；
    数字不填（合并的「小计」填了会重复加）。"""
    at = {line: i for i, (line, _cells) in enumerate(data)}
    spread, left = {}, {}
    for r1, c1, r2, c2 in merges:
        if r1 not in at or c1 > len(names) or r2 == r1 and c2 == c1:
            continue
        value = data[at[r1]][1][c1 - 1]
        if value is None:
            continue
        if isinstance(value, (int, float)) or isinstance(value, str) and to_number(value) is not None:
            if r2 > r1:
                left.setdefault(c1, []).append(r1)
            continue
        if r2 > r1:
            spread.setdefault(c1, []).append(r1)
            for line in range(r1 + 1, r2 + 1):
                if line in at:
                    data[at[line]][1][c1 - 1] = value
    for c, lines in spread.items():
        table.note(f"「{names[c - 1]}」有 {len(lines)} 处合并的格，每一行都填上了同样的字", names[c - 1])
    for c, lines in left.items():
        table.note(f"「{names[c - 1]}」有 {len(lines)} 处合并的数字（{_where(lines)}），只算在第一行，没有重复算", names[c - 1])


def _say_missing(table, names, cells, kept):
    """有公式、文件里却没存结果的格：读出来是空的，不说就会当成没有数。"""
    by_column = {}
    for r, c in cells:
        if r in kept and c <= len(names):
            by_column.setdefault(c, []).append(r)
    for c, rows in by_column.items():
        table.note(f"「{names[c - 1]}」有 {len(rows)} 格是公式，但文件里没存算好的结果（{_where(rows)}），读出来是空的："
                   "请用户在 Excel 里打开保存一次，或者用 edit_excel 改一格，会重新算", names[c - 1])


def _say_second_table(table, keep, body):
    """空了一行、下面又是一排字：多半是同一页上的另一张表。"""
    for (above, _a), (line, cells) in zip(body, body[1:]):
        filled = [(c, v) for c, v in enumerate(cells) if v is not None]
        if line > above + 1 and len(filled) >= 2 and all(_is_text(v) for _c, v in filled) and any(
                c < len(table.columns) and table.columns[c].kind != TEXT for c, _v in filled):
            table.note(f"第 {line} 行往下像是另一张表（{'、'.join(str(v)[:10] for _c, v in filled[:4])}），一起算进来了；不要的话加条件 {ROW} < {line}")
            return


# ── 从文件里读 ─────────────────────────────────────────

class _Budget:
    def __init__(self, should_stop=None):
        self.left, self.should_stop = MAX_CELLS, should_stop or (lambda: False)

    def take(self, cells, source):
        self.left -= cells
        if self.left < 0:
            raise TableError(f"{source} 太大了：一次最多查 {MAX_CELLS // 10000} 万格。没有查，免得只算了一部分")
        if self.should_stop():
            raise TableError("已停止")


def _csv_rows(path, encoding, source, budget) -> tuple:
    """([(第几条, 各格)], 全文, 用什么隔开的)。"""
    with open(path, encoding=encoding, errors="replace", newline="") as f:
        text = f.read()
    text = text.removeprefix("\ufeff")
    first = text.split("\n", 1)[0].strip()
    skip = 0
    if m := re.fullmatch(r'"?sep=(.)"?', first, re.I):               # Excel 认的写法：第一行说用什么隔开
        mark, skip = m[1], 1
    else:
        mark = "\t" if path.lower().endswith(".tsv") else _separator(text)
    csv.field_size_limit(10_000_000)
    rows = []
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=mark)
    line = 0
    for cells in reader:
        line += 1                                        # 第几条记录：一格里有换行时和文件的行号不一样，和 Excel 打开看到的一样
        if line <= skip:
            continue
        budget.take(len(cells), source)
        rows.append((line, cells))
    return rows, text, mark


def read_csv(path, encoding, name, source, header_row=0, budget=None) -> Table:
    rows, text, mark = _csv_rows(path, encoding, source, budget or _Budget())
    table = build(name, source, rows, header_row=header_row)
    if "\ufffd" in text:
        table.note(f"有 {text.count(chr(0xFFFD))} 个字读不出来（编码不对），显示成 �")
    heads = next((_filled(c) for ln, c in rows if ln == table.head_line), 0)
    if heads and (uneven := [ln for ln, c in rows if ln > table.head_line and _filled(c) > heads]):
        table.note(f"{_where(uneven)}比表头多出几格，可能是内容里有没加引号的「{mark}」，那几行的列可能错位了")
    return table


def _filled(cells) -> int:
    """最后一个有字的格是第几个。"""
    return next((i for i in range(len(cells), 0, -1) if cells[i - 1].strip()), 0)


def _separator(text) -> str:
    """用什么隔开的：看前 20 行，哪个符号在每行里个数一样、又最多。引号里的不数。"""
    lines = [re.sub(r'"[^"]*"', "", ln) for ln in text[:200_000].splitlines()[:20] if ln.strip()]
    best = (0, 0, ",")
    for mark in ",\t;|":
        counts = [ln.count(mark) for ln in lines]
        common = max(set(counts), key=counts.count) if counts else 0
        if common:
            best = max(best, (counts.count(common), common, mark))
    return best[2]


_ROW_TAG = re.compile(rb"<(?:\w+:)?row\b([^>]*)>")
_MERGE = re.compile(rb'<(?:\w+:)?mergeCell\b[^>]*\bref="([A-Z]+\d+):([A-Z]+\d+)"')
_FORMULA = re.compile(rb"<(?:\w+:)?c\b([^>]*)>\s*<(?:\w+:)?f\b(?:[^>]*/>|[^>]*>[^<]*</(?:\w+:)?f>)\s*(<(?:\w+:)?v\b[^>]*?(/)?>\s*(<)?)?", re.S)


def _sheet_facts(zf, part) -> tuple:
    """openpyxl 的只读方式不给的三样：合并的格、藏着的行、有公式没结果的格。大表也只过一遍原文，不建对象。"""
    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
    if zf.getinfo(part).file_size > MAX_PART:
        raise TableError("工作表解开以后太大，没有查")
    raw = zf.read(part)

    def place(ref):
        letter, row = coordinate_from_string(ref.decode())
        return row, column_index_from_string(letter)
    merges = [(*place(a), *place(b)) for a, b in _MERGE.findall(raw)]
    hidden, n = set(), 0
    if b"hidden=" in raw:
        for m in _ROW_TAG.finditer(raw):
            r = re.search(rb'\br="(\d+)"', m[1])
            n = int(r[1]) if r else n + 1
            if re.search(rb'\bhidden="(?:1|true)"', m[1]):
                hidden.add(n)
    missing = []
    if b"<f" in raw or b":f" in raw:
        for m in _FORMULA.finditer(raw):
            has_value = m[2] is not None and not m[3] and not m[4]            # 有 <v>，不是 <v/>，也不是 <v></v>
            empty_text = m[2] is not None and re.search(rb'\bt="str"', m[1])   # 结果就是空字符串
            if not has_value and not empty_text and (ref := re.search(rb'\br="([A-Z]+\d+)"', m[1])):
                missing.append(place(ref[1]))
    return merges, hidden, missing


def read_workbook(data: bytes, namer, header_row=0, budget=None) -> list:
    """每个工作表一张。namer(工作表名) → (表名, 来源)。"""
    from .sheet_formulas import _sheet_parts
    try:
        import openpyxl
    except ImportError:
        raise TableError("查 Excel 需要 openpyxl 库（pip install openpyxl），当前环境没装。") from None
    budget, out = budget or _Budget(), []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        zf = zipfile.ZipFile(io.BytesIO(data))
        parts = _sheet_parts(zf)
    except Exception as e:
        raise TableError(f"读 Excel 失败：{e}（文件可能已加密或损坏）") from None
    try:
        for ws in book.worksheets:
            name, source = namer(ws.title)
            ws.reset_dimensions()                        # 有的程序把范围写成 A1：不重新认的话只读得到一格
            rows = []
            for line, cells in enumerate(ws.iter_rows(values_only=True), 1):
                if any(v is not None for v in cells):
                    budget.take(len(cells), source)
                    rows.append((line, list(cells)))
            merges, hidden, missing = _sheet_facts(zf, parts[ws.title]) if rows and ws.title in parts else ((), (), ())
            table = build(name, source, rows, header_row=header_row, merges=merges, hidden=hidden, no_result=missing)
            if getattr(ws, "sheet_state", "visible") != "visible":
                table.note("这个工作表是藏着的")
            out.append(table)
    finally:
        book.close()
        zf.close()
    return out


def raw_cells(path, encoding, title, lines, should_stop=None) -> dict:
    """{第几行: [(值, 数字格式)]}，文件里原来的样子，没有认过类型。title：工作表名。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in TEXTS:
        rows, _text, _mark = _csv_rows(path, encoding, title, _Budget(should_stop))
        return {line: [(v.strip() or None, "General") for v in cells] for line, cells in rows if line in lines}
    import openpyxl
    if ext == ".xls":
        from . import doc_upgrade
        data = doc_upgrade.upgrade(path, should_stop=should_stop)[0]
    else:
        with open(path, "rb") as f:
            data = f.read()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws, out, last = book[title], {}, max(lines, default=0)
        ws.reset_dimensions()
        for line, cells in enumerate(ws.iter_rows(max_row=last or None), 1):
            if line in lines:
                out[line] = [(c.value, getattr(c, "number_format", None) or "General") for c in cells]
        return out
    finally:
        book.close()


def base_name(path) -> str:
    return os.path.splitext(os.path.basename(path))[0]
