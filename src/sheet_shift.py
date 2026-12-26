"""给已有的工作表插入、删除行列：别处指着这些格子的，一起挪过去。

openpyxl 自己的 insert_rows 只挪格子，公式、合并、条件格式、图表都还指着老地方——不报错，算出来是错的。这里照 Excel 的规矩全挪
（2026-12-26 让真 Excel 做同样的事、逐条比出来的；`test_office_real.py` 里随机做一遍再比）：

- 插在引用范围中间，范围变大；插在它前面，整个往后挪。删掉一部分，范围变小；全删了变 #REF!，这种会数出来告诉模型。
- 带工作表名的引用只有指着这张表的才动；`"A5"` 这种引号里的、别的工作簿里的不动。跨好几张表的（一月:三月!A1）Excel 也不动，说一声。
- 条件格式、下拉框里的公式是「每一格各看各的」：指到分界线两边的，要拆成几段。
- 套用了表格格式的，插删列、删表头要动表格自己的列定义，不做。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MAX = {"row": 1_048_576, "col": 16_384}
_CELL = r"\$?[A-Za-z]{1,3}\$?\d{1,7}"
_AREA = rf"(?:{_CELL}(?::{_CELL})?|\$?[A-Za-z]{{1,3}}:\$?[A-Za-z]{{1,3}}|\$?\d{{1,7}}:\$?\d{{1,7}})"
_SHEET = r"(?:'(?:[^']|'')+'|[^\W\d][\w.]*)"
_TOKEN = re.compile(rf"""
    (?P<skip>"(?:[^"]|"")*"|\#(?:N/A|[A-Z][A-Z_0-9/]*[!?]))
  | (?P<far>(?:{_SHEET}:{_SHEET}|'(?:[^':]|'')+:(?:[^':]|'')+')!{_AREA})        # 一月:三月!A1
  | (?:(?P<sheet>{_SHEET})!)?(?P<area>{_AREA})(?![\w.(!])
  | (?P<word>(?:{_SHEET}!)?[^\W\d][\w.\\]*|\d[\w.]*)
  | (?P<any>.)
""", re.X | re.S)
_ONE = re.compile(r"(\$?)([A-Za-z]{1,3})?(\$?)(\d{1,7})?$")


class ShiftError(Exception):
    """这个位置插删不了，说明直接给模型看。"""


@dataclass(frozen=True)
class Op:
    axis: str                    # row / col
    at: int                      # 从第几行（列）起，从 1 数
    count: int
    delete: bool = False

    def span(self, a: int, b: int):
        """第 a 到 b 行（列）之后在哪；整个删没了是 None。"""
        top, n = MAX[self.axis], self.count
        if not self.delete:
            a2 = a + n if a >= self.at else a
            b2 = b + n if b >= self.at else b
            return (a2, min(b2, top)) if a2 <= top else None
        end = self.at + n - 1
        a2 = a if a < self.at else self.at if a <= end else a - n
        b2 = b if b < self.at or b == top else self.at - 1 if b <= end else b - n
        return (a2, b2) if a2 <= b2 else None

    def one(self, i: int):
        """第 i 行（列）之后是第几；删掉了是 None。"""
        got = self.span(i, i)
        return got[0] if got else None


# ── 一个引用 ──────────────────────────────────────────

def _letters(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _number(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


class Area:
    """A1、A1:B5、A:C、3:7。col / row 是 (起, 止)，没写的那一头是 None；fixed 是四个角的 $。"""

    def __init__(self, text: str):
        ends = [_ONE.match(end).groups() for end in text.split(":")]
        self.single = len(ends) == 1
        ends = ends * 2 if self.single else ends
        self.col = tuple(_number(e[1]) for e in ends) if ends[0][1] else None
        self.row = tuple(int(e[3]) for e in ends) if ends[0][3] else None
        # 5:$6 这样只有行号的，$ 落在第一组里
        self.fixed = {"col": tuple(bool(e[0]) if e[1] else False for e in ends), "row": tuple(bool(e[2]) or not e[1] and bool(e[0]) for e in ends)}
        for axis in ("col", "row"):                      # A6:A5 和 A5:A6 是一回事
            pair = getattr(self, axis)
            if pair and pair[0] > pair[1]:
                setattr(self, axis, pair[::-1])
                self.fixed[axis] = self.fixed[axis][::-1]

    def __str__(self):
        ends = []
        for i in (0, 1):
            text = ""
            if self.col:
                text += "$" * self.fixed["col"][i] + _letters(self.col[i])
            if self.row:
                text += "$" * self.fixed["row"][i] + str(self.row[i])
            ends.append(text)
        return ends[0] if self.single else ":".join(ends)

    @property
    def real(self) -> bool:
        """表里真有这个位置。XYZ2024 看着像格子，其实列数超了，是个名称。"""
        return (not self.col or self.col[1] <= MAX["col"]) and (not self.row or 1 <= self.row[0] and self.row[1] <= MAX["row"])

    def shifted(self, op: Op) -> str:
        pair = getattr(self, op.axis)
        if pair is None:
            return str(self)
        got = op.span(*pair)
        if got is None:
            return "#REF!"
        setattr(self, op.axis, got)
        return str(self)

    def slid(self, axis: str, by: int) -> str:
        """像把公式抄到下面第 by 行：没写 $ 的跟着走。超出表的边是 #REF!。"""
        pair, fixed = getattr(self, axis), self.fixed[axis]
        if pair:
            pair = tuple(v if keep else v + by for v, keep in zip(pair, fixed))
            if min(pair) < 1 or max(pair) > MAX[axis]:
                return "#REF!"
            setattr(self, axis, pair)
        return str(self)


def _bare(sheet: str) -> str:
    return sheet[1:-1].replace("''", "'") if sheet.startswith("'") else sheet


def each(formula: str, change, far=None) -> str:
    """公式里每个引用过一遍 change(工作表名或 None, Area) → 新文字。far(原文)：碰到跨好几张表的叫一声。"""
    out, pos, outside = [], 0, False
    while pos < len(formula):
        if formula[pos] == "[":                          # 列名、别的工作簿：整块不看，紧跟着的工作表和格子也是别处的
            depth, end = 0, pos
            while end < len(formula):
                depth += {"[": 1, "]": -1}.get(formula[end], 0)
                end += 1
                if not depth:
                    break
            out.append(formula[pos:end])
            pos, outside = end, True
            continue
        m = _TOKEN.match(formula, pos)
        text = m[0]
        if m["area"] and not (outside and m["sheet"]):
            sheet, area = _bare(m["sheet"]) if m["sheet"] else None, Area(m["area"])
            if area.real:                                # '[别的.xlsx]表'!A1 的表名带着文件名，和谁都对不上，不会动
                new = change(sheet, area)
                text = f"{m['sheet']}!{new}" if m["sheet"] else new
        elif m["far"] and far is not None:
            far(text)
        out.append(text)
        pos, outside = m.end(), False
    return "".join(out)


def shift_formula(formula: str, op: Op, sheet: str, here: bool, far=None, seen=None) -> str:
    """sheet 上插删以后公式该写成什么。here：公式自己就在这张表上（没写表名的引用才算它的）。seen(Area)：每个要挪的引用挪之前叫一声。"""
    name = sheet.casefold()
    if not here and ":" not in formula and name.replace("'", "''") not in formula.casefold():
        return formula

    def change(s, area):
        if not (here if s is None else s.casefold() == name):
            return str(area)
        if seen is not None:
            seen(area)
        return area.shifted(op)
    return each(formula, change, far)


def slide_formula(formula: str, axis: str, by: int) -> str:
    return each(formula, lambda _s, area: area.slid(axis, by)) if by else formula


# ── 「每一格各看各的」公式：条件格式、下拉框 ──────────────

def _breaks(formulas, op, start) -> set:
    """这一片里从哪几行起公式要换个写法：指到的格子正好落在分界线两边。"""
    lines = {op.at, op.at + op.count} if op.delete else {op.at}
    out = set(lines)

    def look(_sheet, area):
        pair, fixed = getattr(area, op.axis), area.fixed[op.axis]
        for v, keep in zip(pair or (), fixed):
            if not keep:
                out.update(line - (v - start) for line in lines)
        return str(area)
    for f in formulas:
        each(f, look)
    return out


def shift_pieces(ref: str, formulas, op: Op, sheet: str, side: str = "") -> list:
    """一片格子（可以是空格隔开的几块）和它的公式 → [(新的范围, [公式…])]。公式是照左上角那格写的。

    side：插进来的行跟着哪边（above / below），那边有这条规矩的，新的行也有。"""
    areas = [Area(a) for a in ref.split()]
    if not areas:
        return []
    axis = op.axis
    origin = min((getattr(a, axis) or (1, 1))[0] for a in areas)
    pieces = []
    for area in areas:
        lo, hi = getattr(area, axis) or (1, MAX[axis])
        cuts = sorted({lo, *(c for c in _breaks(formulas, op, origin) if lo < c <= hi)})
        for a, b in zip(cuts, [*(c - 1 for c in cuts[1:]), hi]):
            got = op.span(a, b)
            if got is None:
                continue
            moved = Area(str(area))
            setattr(moved, axis, got)
            moved.single = False
            # 换成照这一段头一格写的，再挪；写回时都换算成离第一行多远，好认出哪几段其实一样
            mine = [shift_formula(slide_formula(f, axis, a - origin), op, sheet, True) for f in formulas]
            if side == "above" and got[1] == op.at - 1 and hi == b:
                setattr(moved, axis, (got[0], got[1] + op.count))
            elif side == "below" and a == lo == op.at:
                up = [slide_formula(f, axis, -op.count) for f in mine]
                if not any("#REF!" in f for f in up):
                    mine = up
                    setattr(moved, axis, (op.at, got[1]))
            top = getattr(moved, axis)[0]
            pieces.append((moved, tuple(slide_formula(f, axis, 1 - top) if "#REF!" not in f else f for f in mine), mine))
    if not op.delete:                                    # 插在一片中间：空出来的那几行跟着上面那段
        for one, after in zip(pieces, pieces[1:]):
            if getattr(one[0], axis)[1] == op.at - 1 and getattr(after[0], axis)[0] == op.at + op.count:
                setattr(one[0], axis, (getattr(one[0], axis)[0], op.at + op.count - 1))
    out = []
    for moved, key, mine in pieces:
        last = out[-1] if out else None
        other = "col" if axis == "row" else "row"
        if last and last[1] == key and getattr(last[0], other) == getattr(moved, other) and getattr(last[0], axis)[1] + 1 >= getattr(moved, axis)[0]:
            setattr(last[0], axis, (getattr(last[0], axis)[0], getattr(moved, axis)[1]))
        else:
            out.append([moved, key, mine])
    return [(_tidy(moved), list(mine)) for moved, _key, mine in out]


def _tidy(area: Area) -> str:
    text = str(area)
    a, _, b = text.partition(":")
    return a if a == b else text


# ── 整张表 ────────────────────────────────────────────

def apply(wb, ws, op: Op) -> list:
    """在 ws 上插入（空的）或删掉几行 / 几列，全工作簿跟着挪。返回要说明的几句。"""
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
    _refuse(ws, op)
    notes, broken, far = [], [], []
    side = "" if op.delete else _like(ws, op)
    like = _look(ws, op.axis, op.at - 1 if side == "above" else op.at) if side else None
    tall = ws.row_dimensions[op.at - 1 if side == "above" else op.at].height if side and op.axis == "row" else None
    merged = [str(r) for r in ws.merged_cells.ranges]
    for ref in merged:
        ws.unmerge_cells(ref)

    # 格子
    cells = {}
    for (row, col), cell in sorted(ws._cells.items()):
        where = {"row": row, "col": col}
        got = op.one(where[op.axis])
        if got is None:
            if not op.delete and cell.value is not None:
                raise ShiftError("最后面的内容会被挤出表格的边")
            continue
        where[op.axis] = got
        cell.row, cell.column = where["row"], where["col"]
        if cell._hyperlink is not None:
            cell._hyperlink.ref = cell.coordinate
        cells[where["row"], where["col"]] = cell
    ws._cells.clear()
    ws._cells.update(cells)
    _lines(ws, op)
    if like is not None:
        _dress(ws, op, like, tall)
    for ref in merged:
        if (new := _area(ref, op)) and ":" in new:
            ws.merge_cells(new)

    # 公式和名字
    def across(text):
        """一月:三月!A1 这种：真碰得到这次插删的才说。"""
        names, area = text.rsplit("!", 1)
        ends = [n.casefold() for n in _bare(names).split(":")]
        titles = [s.casefold() for s in wb.sheetnames]
        if len(ends) == 2 and all(e in titles for e in ends):
            a, b = sorted(titles.index(e) for e in ends)
            if a <= titles.index(ws.title.casefold()) <= b and Area(area).shifted(op) != str(Area(area)):
                far.append(text)

    beside, where = [], [""]

    def edge(area):
        """范围正好到插进来的行为止：=SUM(C2:C5) 在第 6 行插一行，新行没算进去。Excel 也是这样，可是不说谁也看不出来。"""
        pair = getattr(area, op.axis)
        if side and pair and pair[0] < pair[1] and (pair[1] == op.at - 1 if side == "above" else pair[0] == op.at) and where[0] not in beside:
            beside.append(where[0])

    def fix(text, here):
        new = shift_formula(text, op, ws.title, here, across, edge)
        if new.count("#REF!") > text.count("#REF!"):
            broken.append(1)
        return new
    for sheet in wb.worksheets:
        here = sheet is ws
        for cell in list(sheet._cells.values()):
            value, before, where[0] = cell.value, len(broken), f"{sheet.title}!{cell.coordinate}"
            if isinstance(value, DataTableFormula):
                continue
            if isinstance(value, ArrayFormula):
                value.text = fix(value.text, here)
                if here:
                    value.ref = _area(value.ref, op) or cell.coordinate
            elif cell.data_type == "f" and isinstance(value, str):
                cell.value = fix(value, here)
            if len(broken) > before:
                broken[-1] = where[0]
    for holder in [wb.defined_names, *(s.defined_names for s in wb.worksheets)]:
        for name in holder.values():
            before, where[0] = len(broken), f"名称「{name.name}」"
            name.attr_text = fix(name.attr_text, False)
            if len(broken) > before:
                broken[-1] = where[0]

    _rules(wb, ws, op, side)
    _extras(wb, ws, op, side)
    _view(ws, op)
    _others(wb, ws, op)
    where[0] = "图表"
    _pictures(wb, ws, op, edge)
    if beside:
        notes.append(f"新插的{'行' if op.axis == 'row' else '列'}没算进这些范围（它们正好到旁边为止）：" + "、".join(beside[:12]) + ("……" if len(beside) > 12 else "") + "。要算进去就把范围改大")
    if broken:
        notes.append(f"有 {len(broken)} 处引用的格子被删掉了，变成了 #REF!：" + "、".join(map(str, broken[:12])) + ("……" if len(broken) > 12 else ""))
    if far:
        notes.append(f"有 {len(far)} 处一次引用好几张表的（{far[0]}），这种 Excel 也不会跟着挪，现在指的格子可能不对了")
    return notes


def _area(ref: str, op: Op) -> str:
    """一片格子之后在哪，没了是空串。"""
    text = Area(ref).shifted(op)
    return "" if text == "#REF!" else _tidy(Area(text))


def _what(op) -> str:
    unit = "行" if op.axis == "row" else "列"
    a, b = op.at, op.at + op.count - 1
    where = (str(a), str(b)) if op.axis == "row" else (_letters(a), _letters(b))
    return f"第 {where[0]}{'–' + where[1] if a != b else ''} {unit}"


def _refuse(ws, op):
    """插删不了的先说，一格都不动。"""
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
    if op.count < 1 or op.at < 1 or op.at + op.count - 1 > MAX[op.axis]:
        raise ShiftError(f"位置写错了：{op.at}，{op.count}")
    first, last = op.at, op.at + op.count - 1
    for table in ws.tables.values():
        area = Area(table.ref)
        lo, hi = getattr(area, op.axis)
        if op.axis == "col" and first <= hi and (last >= lo if op.delete else first > lo):
            raise ShiftError(f"「{ws.title}」的 {table.ref} 套用了表格格式，在里面插删列要改表格自己的列名，做不了。请用户在 Excel 里做，或者先取消套用（转换为区域）")
        head = area.row[0] + (table.headerRowCount or 0) - 1
        if op.axis == "row" and op.delete and first <= hi and last >= lo and (first <= head or first <= head + 1 and last >= hi):
            raise ShiftError(f"「{ws.title}」的 {table.ref} 套用了表格格式，不能删它的表头，也不能把数据全删光")
        if op.axis == "row" and op.delete and table.totalsRowCount and first <= hi <= last:
            raise ShiftError(f"「{ws.title}」的 {table.ref} 的最后一行是表格的汇总行，不能删")
    if getattr(ws, "_pivots", None):
        raise ShiftError(f"「{ws.title}」上有数据透视表，插删行列会把它弄坏，请用户在 Excel 里做")
    for cell in ws._cells.values():
        value = cell.value
        if isinstance(value, DataTableFormula):
            raise ShiftError(f"「{ws.title}」上有模拟运算表，插删行列会把它弄坏")
        if isinstance(value, ArrayFormula) and ":" in (value.ref or ""):
            lo, hi = getattr(Area(value.ref), op.axis)
            if (lo < first <= hi) if not op.delete else (first <= hi and last >= lo and not (first <= lo and last >= hi)):
                raise ShiftError(f"{_what(op)}穿过了数组公式 {value.ref}，Excel 也不让在它中间插删")


def _lines(ws, op):
    """行高、列宽、隐藏、分组跟着走。"""
    from openpyxl.worksheet.dimensions import ColumnDimension, DimensionHolder
    if op.axis == "row":
        old = dict(ws.row_dimensions)
        ws.row_dimensions.clear()
        for i, dim in sorted(old.items()):
            if (new := op.one(i)) is not None:
                dim.index = new
                ws.row_dimensions[new] = dim
        return
    spans = []
    for letter, dim in ws.column_dimensions.items():
        a, b = dim.min or _number(letter), dim.max or _number(letter)
        spans.append((a, b, dim))
    fresh = DimensionHolder(worksheet=ws, default_factory=ws.column_dimensions.default_factory)
    for a, b, dim in sorted(spans, key=lambda s: s[0]):
        # 插在一段中间：分成两段，空出来的那几列另外照旁边的来
        parts = [(a, op.at - 1), (op.at, b)] if not op.delete and a < op.at <= b else [(a, b)]
        for lo, hi in parts:
            if got := op.span(lo, hi):
                new = ColumnDimension(ws, index=_letters(got[0]), width=dim.width, bestFit=dim.bestFit, hidden=dim.hidden, outlineLevel=dim.outlineLevel,
                                      collapsed=dim.collapsed, min=got[0], max=got[1], customWidth=dim.customWidth)
                new._style = dim._style
                fresh[_letters(got[0])] = new
    ws.column_dimensions = fresh


def _look(ws, axis, i):
    """第 i 行（列）每一格长什么样。"""
    return {(c if axis == "row" else r): cell._style for (r, c), cell in ws._cells.items() if (r if axis == "row" else c) == i}


def _like(ws, op):
    """插进来的跟着哪一边：above / below / 哪边都不跟。Excel 总是跟上面那行，插在表头下面就成了表头的样子；这里挑和再远一行长得一样的那边。"""
    if op.at == 1:                                       # 插在最前面：不是表里的，什么都不带
        return ""
    near = {i: _look(ws, op.axis, i) for i in (op.at - 2, op.at - 1, op.at, op.at + 1) if i >= 1}
    above, below = near.get(op.at - 1), near.get(op.at)
    if above and above == near.get(op.at - 2):
        return "above"
    if below and below == near.get(op.at + 1) or op.at == 2 and below:
        return "below"
    return "above" if above else ""


def _dress(ws, op, like, tall):
    from copy import copy
    for i in range(op.at, op.at + op.count):
        if tall:
            ws.row_dimensions[i].height = tall
        for k, style in like.items():
            row, col = (i, k) if op.axis == "row" else (k, i)
            ws.cell(row, col)._style = copy(style)


def _rules(wb, ws, op, side):
    """条件格式、下拉框。"""
    from copy import copy

    from openpyxl.formatting.formatting import ConditionalFormattingList
    fresh = ConditionalFormattingList()
    for block in ws.conditional_formatting:
        for rule in block.rules:
            for ref, formulas in shift_pieces(str(block.sqref), list(rule.formula or []), op, ws.title, side):
                new = copy(rule)
                new.formula = formulas
                if rule.colorScale or rule.dataBar or rule.iconSet:
                    _thresholds(new, op, ws.title)
                fresh.add(ref, new)
    ws.conditional_formatting = fresh
    kept = []
    for dv in ws.data_validations.dataValidation:
        same = {}
        for ref, formulas in shift_pieces(str(dv.sqref), [f or "" for f in (dv.formula1, dv.formula2)], op, ws.title, side):
            same.setdefault(tuple(formulas), []).append(ref)
        for formulas, refs in same.items():
            new = copy(dv)
            new.sqref = type(dv.sqref)(" ".join(refs))
            new.formula1, new.formula2 = (f or None for f in formulas)
            kept.append(new)
    ws.data_validations.dataValidation = kept
    for other in wb.worksheets:
        if other is ws:
            continue
        for block in other.conditional_formatting:
            for rule in block.rules:
                rule.formula = [shift_formula(f, op, ws.title, False) for f in rule.formula or []]
        for dv in other.data_validations.dataValidation:
            dv.formula1, dv.formula2 = (f and shift_formula(f, op, ws.title, False) for f in (dv.formula1, dv.formula2))


def _extras(wb, ws, op, side):
    """数据条、图标集、迷你图：原文留着的那些（xlsx_keep.remember_exts）。"""
    from .xlsx_keep import each_ref
    for sheet in wb.worksheets:
        each_ref(sheet, lambda text, here=sheet is ws: shift_formula(text, op, ws.title, here))
    kept = []
    for kind, xml in getattr(ws, "extras", None) or []:
        if kind == "cf":
            ref = " ".join(r for r, _f in shift_pieces(re.search(r"<xm:sqref>([^<]*)<", xml)[1], [], op, ws.title, side))
            xml = re.sub(r"<xm:sqref>[^<]*<", f"<xm:sqref>{ref}<", xml) if ref else ""
        else:
            def one(m):
                at = _area(m[2], op)
                return f"{m[1]}{at}{m[3]}" if at and "#REF!" not in m[1] else ""
            xml = re.sub(r"(<x14:sparkline>(?:(?!</x14:sparkline>).)*?<xm:sqref>)([^<]*)(</xm:sqref>\s*</x14:sparkline>)", one, xml, flags=re.S)
            xml = xml if "<x14:sparkline>" in xml else ""
        if xml:
            kept.append((kind, xml))
    if getattr(ws, "extras", None):
        ws.extras = kept


def _thresholds(rule, op, sheet):
    """色阶、数据条、图标集的界限写成公式的。"""
    from copy import deepcopy
    for name in ("colorScale", "dataBar", "iconSet"):
        part = getattr(rule, name)
        if part is None:
            continue
        part = deepcopy(part)
        for limit in part.cfvo:
            if limit.type == "formula" and isinstance(limit.val, str):
                limit.val = shift_formula(limit.val, op, sheet, True)
        setattr(rule, name, part)


def _view(ws, op):
    """筛选、冻结、打印区域、分页、套用的表格。"""
    f = ws.auto_filter
    if f.ref:
        lo = getattr(Area(f.ref), op.axis)[0]
        new = _area(f.ref, op)
        if op.axis == "col":
            kept = []
            for column in f.filterColumn:
                if (at := op.one(lo + column.colId)) is not None and new:
                    column.colId = at - getattr(Area(new), "col")[0]
                    kept.append(column)
            f.filterColumn = kept
        if op.axis == "row" and op.one(lo) is None:      # 筛选按钮那一行删掉了，筛选也就没了
            new, f.filterColumn = "", []
        f.ref = new or None
        if f.sortState is not None:
            f.sortState = None                           # 上次按哪列排的，只是个记号
    _frozen(ws.sheet_view, op)
    if ws.print_area:
        areas = ws.print_area if isinstance(ws.print_area, list) else _NAMED.sub("", str(ws.print_area)).split(",")          # 表名里可能有逗号，先去掉
        new = [t for a in areas if (t := _area(a.rpartition("!")[2].replace("$", ""), op))]
        ws.print_area = ",".join(new) if new else None
    title = "print_title_rows" if op.axis == "row" else "print_title_cols"
    if getattr(ws, title):
        text = Area(getattr(ws, title).replace("$", "")).shifted(op)
        setattr(ws, title, None if text == "#REF!" else text)
    breaks = ws.row_breaks if op.axis == "row" else ws.col_breaks
    for mark in list(breaks.brk):
        new = op.one(mark.id)
        if new is None:
            breaks.brk.remove(mark)
        else:
            mark.id = new
    for table in ws.tables.values():
        table.ref = _area(table.ref, op)
        if table.autoFilter is not None and table.autoFilter.ref:
            table.autoFilter.ref = _area(table.autoFilter.ref, op)


def _frozen(view, op):
    """冻住了几行看 ySplit，不看 topLeftCell：那是下面那块现在滚到了哪，冻一行、滚到第 50 行存的表两个差得远。"""
    pane = view.pane
    if pane is None or pane.state not in ("frozen", "frozenSplit"):
        return
    side = "ySplit" if op.axis == "row" else "xSplit"
    count = int(getattr(pane, side) or 0)
    first = getattr(Area(view.topLeftCell or "A1"), op.axis)[0]          # 冻的时候上面有几行没露出来的，从露出来的那行算
    if count:
        got = op.span(first, first + count - 1) if first > 1 else op.span(1, count)
        kept = 1 if got is None else got[1] - (got[0] if first > 1 else 1) + 1          # 冻住的全删了，Excel 也还留一行
        if first > 1 and got is not None:
            corner = Area(view.topLeftCell)
            setattr(corner, op.axis, (got[0], got[0]))
            view.topLeftCell = str(corner)
            first = got[0]
        setattr(pane, side, kept)
        count = kept
    if pane.topLeftCell:
        corner = Area(pane.topLeftCell)
        at = getattr(corner, op.axis)[0]
        at = max(op.one(at) or op.at, first + count)
        setattr(corner, op.axis, (at, at))
        pane.topLeftCell = str(corner)


# 表名只从它的开头配：引号的前面不是两个引号（隔两个开始，结果一样），没引号的前面不是表名里的字。不然一长串引号、一长串字是平方
_NAMED = re.compile(r"(?:(?<!'')'(?:[^']|'')*'|(?<![^'!,])[^'!,]+)!")


def _others(wb, ws, op):
    """不在格子里、但也指着这张表的：表格的计算列和汇总行公式（以后新增的行照它填）、别的表上透视表的数据来源。"""
    done = set()
    for sheet in wb.worksheets:
        here = sheet is ws
        for table in sheet.tables.values():
            for column in table.tableColumns:
                for name in ("calculatedColumnFormula", "totalsRowFormula"):
                    formula = getattr(column, name)
                    if formula is not None and formula.attr_text:
                        formula.attr_text = shift_formula(formula.attr_text, op, ws.title, here)
        for pivot in getattr(sheet, "_pivots", None) or []:
            source = getattr(getattr(pivot.cache, "cacheSource", None), "worksheetSource", None)
            if source is None or id(source) in done or not source.ref or (source.sheet or "").casefold() != ws.title.casefold():
                continue
            done.add(id(source))                         # 几个透视表可以共用一份来源
            source.ref = _area(source.ref, op) or source.ref


def _pictures(wb, ws, op, seen):
    """图表、图片：引用的数据跟着挪；这张表上的，位置也跟着格子走。"""
    from .doc_writers import _formula_holders
    from .xlsx_keep import each_ref
    for sheet in [*wb.worksheets, *wb.chartsheets]:
        for holder in _formula_holders(list(sheet._charts), set()):
            holder.f = shift_formula(holder.f, op, ws.title, False, seen=seen)
        for chart in sheet._charts:
            each_ref(chart, lambda text: shift_formula(text, op, ws.title, False))
    for thing in [*ws._charts, *ws._images]:
        anchor = thing.anchor
        if isinstance(anchor, str):
            where = Area(anchor)
            got = op.one(getattr(where, op.axis)[0]) or op.at
            setattr(where, op.axis, (got, got))
            thing.anchor = str(where)
            continue
        if getattr(anchor, "editAs", None) == "absolute":
            continue
        for corner in (getattr(anchor, "_from", None), getattr(anchor, "to", None)):
            if corner is not None:
                i = getattr(corner, op.axis) + 1
                got = op.one(i)
                if got is None:                          # 那一角所在的行删掉了：落到分界线上
                    got = op.at
                    setattr(corner, op.axis + "Off", 0)
                setattr(corner, op.axis, got - 1)
