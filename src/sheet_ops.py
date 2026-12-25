"""edit_excel 里除了写格子以外的改动：插删行列、排序、筛选、格式、合并、冻结、加图表。

每个操作是一个函数 (wb, ws, ch) → 说明行。读文件、存文件、写格子在 doc_writers，引用怎么跟着挪在 sheet_shift。
格式、筛选、冻结这些在确认卡的文字对比里看不出来，说明用 `Unseen`，卡上会另外列出来。
"""
from __future__ import annotations

import ctypes
import datetime as _dt
import os
import re
from copy import copy

from . import sheet_shift
from .doc_writers import DocError, Unseen, _add_chart, _write_rows
from .number_text import general
from .sheet_shift import Area

_MAX_CELLS = 300_000


def run(wb, ws, op: str, ch: dict, ext: str) -> list:
    try:
        return OPS[op](wb, ws, ch, ext)
    except sheet_shift.ShiftError as e:
        raise DocError(str(e)) from None


# ── 参数 ──────────────────────────────────────────────

def _number(value, what, low=1):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value or value < low:
        raise DocError(f"{what} 要写成 {low} 或更大的整数，收到 {value!r}")
    return int(value)


def _col(value, what="col") -> int:
    text = str(value or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{1,3}", text) or sheet_shift._number(text) > sheet_shift.MAX["col"]:
        raise DocError(f"{what} 要写列字母（如 C），收到 {value!r}")
    return sheet_shift._number(text)


def _area(value, example) -> Area:
    text = str(value or "").replace("$", "").strip().upper()
    if not re.fullmatch(sheet_shift._AREA, text) or not (area := Area(text)).real:
        raise DocError(f"range 写错了：{value!r}（例：{example}）")
    return area


def _box(ws, area) -> tuple:
    """(上, 左, 下, 右)。整行整列的只到有内容的地方。"""
    top, bottom = area.row or (1, max(ws.max_row, 1))
    left, right = area.col or (1, max(ws.max_column, 1))
    return top, left, bottom, right


def _merged_in(ws, box):
    """和这一块有重叠的合并单元格。"""
    top, left, bottom, right = box
    return [m for m in ws.merged_cells.ranges if not (m.min_row > bottom or m.max_row < top or m.min_col > right or m.max_col < left)]


def _table_in(ws, box):
    top, left, bottom, right = box
    for table in ws.tables.values():
        t = Area(table.ref)
        if not (t.row[0] > bottom or t.row[1] < top or t.col[0] > right or t.col[1] < left):
            return table
    return None


# ── 插删行列 ──────────────────────────────────────────

def _insert(axis):
    def do(wb, ws, ch, _ext):
        rows = ch.get("rows") or []
        if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
            raise DocError("rows 要是二维列表：[[第一行的格子...], [第二行...]]")
        wide = len(rows) if axis == "row" else max((len(r) for r in rows), default=0)
        count = max(_number(ch.get("count", 1), "count"), wide)
        at = _number(ch.get("row"), "row") if axis == "row" else _col(ch.get("col"))
        op = sheet_shift.Op(axis, at, count)
        notes = sheet_shift.apply(wb, ws, op)
        if rows:
            _write_rows(ws, rows, *((at, 1) if axis == "row" else (1, at)))
        return [f"{ws.title} 插入{sheet_shift._what(op)}" + ("，原来的往后挪，引用跟着改了" if not rows else "并写入内容，原来的往后挪，引用跟着改了"), *notes]
    return do


def _delete(axis):
    def do(wb, ws, ch, _ext):
        at = _number(ch.get("row"), "row") if axis == "row" else _col(ch.get("col"))
        op = sheet_shift.Op(axis, at, _number(ch.get("count", 1), "count"), delete=True)
        return [f"{ws.title} 删除{sheet_shift._what(op)}", *sheet_shift.apply(wb, ws, op)]
    return do


# ── 每一格现在显示的数 ────────────────────────────────

def _values(wb, ws, cells, ext) -> dict:
    """{(行, 列): 值}。里面有公式的，先存一份让 Excel / LibreOffice 算出来。"""
    out = {(c.row, c.column): c.value for c in cells}
    formulas = [c for c in cells if c.data_type == "f"]
    if not formulas:
        return out
    import io

    import openpyxl

    from . import sheet_values, state
    from .doc_writers import _xlsx_bytes
    from .office_host import Stopped
    # 中途存一次，后面还要接着改、再存：openpyxl 存一次就把图片的数据关了，得还原
    pictures = [(image, image.ref.getvalue()) for sheet in wb.worksheets for image in sheet._images if isinstance(image.ref, io.BytesIO)]
    draft = _xlsx_bytes(wb)
    for image, raw in pictures:
        image.ref = io.BytesIO(raw)
    try:
        data, notes = sheet_values.with_results(draft, should_stop=lambda: bool(state.stop_flag), ext=ext)
    except Stopped:
        raise DocError("已停止：用户停止了，文件没有写") from None
    done = openpyxl.load_workbook(io.BytesIO(data), data_only=True)[ws.title]
    for c in formulas:
        out[c.row, c.column] = done.cell(c.row, c.column).value
    if all(out[c.row, c.column] is None for c in formulas):
        raise DocError("这一列是公式，要先算出结果才能排序或筛选，可是没算出来：" + "；".join(notes or ["没装 Excel 或 LibreOffice"]))
    return out


# ── 排序 ──────────────────────────────────────────────

_ERRORS = {"#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A", "#SPILL!", "#CALC!"}


def _text_key(text: str):
    """文字排先后和 Excel 一样：中文按拼音，不分大小写。Windows 自己就会。"""
    if os.name != "nt":
        return text.casefold()
    kernel = ctypes.windll.kernel32
    flags = 0x400 | 0x1 | 0x20000                        # 要排序键；不分大小写、不分全角半角
    size = kernel.LCMapStringEx("zh-CN", flags, text, len(text), None, 0, None, None, 0) if text else 0
    if not size:
        return b""
    buf = ctypes.create_string_buffer(size)
    kernel.LCMapStringEx("zh-CN", flags, text, len(text), buf, size, None, None, 0)
    return buf.raw


def _sort_key(value):
    """数字和日期 < 文字 < 逻辑值 < 错误值。空的另外放最后。"""
    if isinstance(value, bool):
        return 2, value
    if isinstance(value, (int, float)):
        return 0, value
    if isinstance(value, (_dt.date, _dt.time, _dt.timedelta)):
        from openpyxl.utils.datetime import to_excel
        return 0, to_excel(value)
    text = str(value)
    return (3, 0) if text in _ERRORS else (1, _text_key(text))


def _own_row(formula, row, lo, hi, title):
    """公式能不能跟着这一行走：返回 (跟着走的做法, 指着别的行的那个引用)。

    指着自己这一行的跟着走；范围外的（表头、参数）、整段都包住的（排名、占比）不变；单指着别的某一行的（累计、环比）排完意思就变了。"""
    stuck = []

    def look(sheet, area):
        if area.row and (sheet is None or sheet.casefold() == title.casefold()) and area.row != (row, row):
            a, b = area.row
            if not (b < lo or a > hi or a <= lo and b >= hi):
                stuck.append(str(area))
        return str(area)
    sheet_shift.each(formula, look)

    def moved(to):
        def change(sheet, area):
            if area.row == (row, row) and (sheet is None or sheet.casefold() == title.casefold()):
                area.row = (to, to)
            return str(area)
        return sheet_shift.each(formula, change)
    return moved, stuck[0] if stuck else ""


def _sort(wb, ws, ch, ext):
    area = _area(ch.get("range") or ws.auto_filter.ref or ws.dimensions, "A1:E20")
    top, left, bottom, right = _box(ws, area)
    bottom, right = min(bottom, ws.max_row), min(right, ws.max_column)
    lo = top + 1 if ch.get("header", True) else top
    where = f"{ws.title}!{sheet_shift._letters(left)}{top}:{sheet_shift._letters(right)}{bottom}"
    keys = []
    by = ch.get("by")
    for item in by if isinstance(by, list) else [by]:
        item = item if isinstance(item, dict) else {"col": item}
        col = _col(item.get("col"), "by 里的 col")
        if not left <= col <= right:
            raise DocError(f"按 {item.get('col')} 列排，可是它不在 {where} 里")
        keys.append((col, bool(item.get("desc"))))
    if bottom - lo < 1:
        raise DocError(f"{where} 里没有几行可排的")
    if _merged_in(ws, (lo, left, bottom, right)):
        raise DocError(f"{where} 里有合并单元格，排不了（Excel 也不让）。先用 unmerge 拆开")
    if any(ws.row_dimensions[r].hidden for r in range(lo, bottom + 1) if r in ws.row_dimensions):
        raise DocError(f"{where} 里有隐藏的行（可能正筛选着），排序会把看不见的也打乱。先取消筛选：{{\"op\": \"filter\", \"range\": null}}")
    table = _table_in(ws, (lo, left, bottom, right))
    if table is not None:
        t = Area(table.ref)
        if lo <= t.row[0] or bottom > t.row[1] - (table.totalsRowCount or 0):
            raise DocError(f"{where} 盖住了套用表格格式的 {table.ref} 的表头或汇总行，range 只写它的表头加数据那几行")

    moves = {}
    for r in range(lo, bottom + 1):
        for c in range(left, right + 1):
            cell = ws._cells.get((r, c))
            if cell is None:
                continue
            text = cell.value if cell.data_type == "f" else None
            if text is not None and not isinstance(text, str):
                raise DocError(f"{cell.coordinate} 是数组公式，不能参加排序")
            if text is not None:
                moves[r, c], stuck = _own_row(text, r, lo, bottom, ws.title)
                if stuck:
                    raise DocError(f"{cell.coordinate} 的公式 {text} 指着别的行（{stuck}），排完意思就变了（累计、环比这类）。先把它改成按条件算的写法（如 SUMIFS），或者不排")
    values = _values(wb, ws, [ws.cell(r, c) for c, _d in keys for r in range(lo, bottom + 1)], ext)
    order = list(range(lo, bottom + 1))
    for col, desc in reversed(keys):                     # 从最后一个条件往前排，每次都不打乱已经排好的
        full = [r for r in order if values[r, col] is not None]
        full.sort(key=lambda r, c=col: _sort_key(values[r, c]), reverse=desc)
        order = full + [r for r in order if values[r, col] is None]
    where_to = {old: new for new, old in enumerate(order, lo)}

    old = {(r, c): ws._cells.pop((r, c)) for r in range(lo, bottom + 1) for c in range(left, right + 1) if (r, c) in ws._cells}
    for (r, c), cell in old.items():
        cell.row = where_to[r]
        ws._cells[cell.row, c] = cell
        if (r, c) in moves:
            cell.value = moves[r, c](cell.row)
        if cell._hyperlink is not None:
            cell._hyperlink.ref = cell.coordinate
    said = "、".join(f"{sheet_shift._letters(c)} 列{'从大到小' if d else '从小到大'}" for c, d in keys)
    lines = [f"{where} 按 {said}排好了（{len(order)} 行）" if any(k != v for k, v in where_to.items()) else f"{where} 按 {said}本来就是排好的"]
    pointing = _pointing_at(wb, ws, lo, bottom, set(old))
    if pointing:
        lines.append(f"有 {len(pointing)} 处公式单独指着这里的某几行，排完指的是别的记录了，核对一下：" + "、".join(pointing[:12]) + ("……" if len(pointing) > 12 else ""))
    return lines


def _pointing_at(wb, ws, lo, hi, inside) -> list:
    out = []
    name = ws.title.casefold()
    for sheet in wb.worksheets:
        for (r, c), cell in sheet._cells.items():
            text = getattr(cell.value, "text", cell.value) if cell.data_type == "f" else None
            if not isinstance(text, str) or sheet is ws and (r, c) in inside:
                continue
            hit = []

            def look(s, area, here=sheet is ws, hit=hit):
                if (here if s is None else s.casefold() == name) and area.row:
                    a, b = area.row
                    if not (b < lo or a > hi or a <= lo and b >= hi):
                        hit.append(1)
                return str(area)
            sheet_shift.each(text, look)
            if hit:
                out.append(f"{sheet.title}!{cell.coordinate}")
    return out


# ── 筛选 ──────────────────────────────────────────────

def _shown(cell, value):
    """这一格在筛选列表里显示成什么。数字带格式的显示不一定是原来的数，说不准就不猜。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).upper()
    if isinstance(value, (int, float)) and cell.number_format in ("General", "0", "@"):
        return general(value) if cell.number_format != "0" else f"{value:.0f}"          # :g 只留 6 位，1234567 和 1234568 就分不开了
    return str(value) if isinstance(value, str) else None


def _filter(wb, ws, ch, ext):
    from openpyxl.worksheet.filters import FilterColumn, Filters
    f = ws.auto_filter
    if f.ref:                                            # 换范围、取消，都先把原来筛掉的行放出来
        if f.filterColumn:
            for r in range(Area(f.ref).row[0] + 1, max(ws.max_row, Area(f.ref).row[1]) + 1):
                if r in ws.row_dimensions:
                    ws.row_dimensions[r].hidden = False
        f.filterColumn, f.sortState = [], None
    if "range" in ch and ch["range"] is None:
        f.ref = None
        return [Unseen(f"{ws.title} 取消筛选")]
    box = top, left, bottom, right = _box(ws, _area(ch.get("range") or f.ref or ws.dimensions, "A1:E20"))
    if _table_in(ws, box) is not None:
        raise DocError(f"{ws.title} 的这一块套用了表格格式，本来就带筛选按钮，要筛选请用户在 Excel 里点")
    f.ref = f"{sheet_shift._letters(left)}{top}:{sheet_shift._letters(right)}{bottom}"
    where = ch.get("where") or {}
    if not isinstance(where, dict):
        raise DocError('where 要写成 {"列字母": [要留下的值…]}')
    keep = set(range(top + 1, bottom + 1))
    for letter, wanted in where.items():
        col = _col(letter, "where 的键")
        if not left <= col <= right:
            raise DocError(f"按 {letter} 列筛，可是它不在 {f.ref} 里")
        cells = [ws.cell(r, col) for r in range(top + 1, bottom + 1)]
        values = _values(wb, ws, cells, ext)
        shown = {c.row: _shown(c, values[c.row, col]) for c in cells}
        if None in shown.values():
            raise DocError(f"{letter} 列是日期或带格式的数字，按值筛不准。用 query_table 查出来写到新表，或者请用户在 Excel 里筛")
        texts = [_shown(cells[0], v) if not isinstance(v, str) else v for v in (wanted if isinstance(wanted, list) else [wanted])]
        folded = {str(t).casefold() for t in texts}
        keep &= {r for r, t in shown.items() if t.casefold() in folded}
        f.filterColumn.append(FilterColumn(colId=col - left, filters=Filters(blank="" in folded or None, filter=[str(t) for t in texts if t != ""])))
    if where:
        for r in range(top + 1, bottom + 1):
            if r not in keep:
                ws.row_dimensions[r].hidden = True
            elif r in ws.row_dimensions:
                ws.row_dimensions[r].hidden = False
        return [Unseen(f"{ws.title}!{f.ref} 筛选出 {len(keep)} 行，其余 {bottom - top - len(keep)} 行隐藏（数据还在）")]
    return [Unseen(f"{ws.title}!{f.ref} 加上筛选按钮")]


# ── 格式 ──────────────────────────────────────────────

def _color(value, what):
    text = str(value).strip().lstrip("#").upper()
    if not re.fullmatch(r"[0-9A-F]{6}", text):
        raise DocError(f"{what} 要写成 6 位颜色（如 FF0000），收到 {value!r}")
    return "FF" + text


_FONT = {"bold": "b", "italic": "i", "strike": "strike", "size": "sz", "font": "name"}
_LOOKS = {*_FONT, "underline", "color", "fill", "align", "valign", "wrap", "number_format", "border"}
_SIZES = {"width", "height", "hidden"}


def _format(_wb, ws, ch, _ext):
    from openpyxl.styles import Border, Color, PatternFill, Side
    area = _area(ch.get("range"), "A1:E1、B:B 或 2:5")
    wants = {k: v for k, v in ch.items() if k in _LOOKS}
    sizes = {k: v for k, v in ch.items() if k in _SIZES}
    odd = set(ch) - _LOOKS - _SIZES - {"op", "sheet", "range"}
    if odd or not (wants or sizes):
        raise DocError((f"format 不认识 {'、'.join(sorted(odd))}。" if odd else "format 没说要改什么。") + f"可以用 {'、'.join(sorted(_LOOKS | _SIZES))}")
    if "width" in sizes and not area.col or "height" in sizes and not area.row:
        raise DocError("width 要配列（如 B:D），height 要配行（如 2:5）")
    if wants.get("align", "left") not in ("left", "center", "right", None) or wants.get("valign", "top") not in ("top", "center", "bottom", None):
        raise DocError("align 用 left / center / right，valign 用 top / center / bottom")
    if "number_format" in wants and (bad := _bad_number_format(wants["number_format"])):
        raise DocError(f"数字格式 {wants['number_format']!r} {bad}")
    for name, low, high in (("size", 1, 409), ("width", 0, 255), ("height", 0, 409)):
        value = {**wants, **sizes}.get(name)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high):
            raise DocError(f"{name} 要写成 {low} 到 {high} 的数，收到 {value!r}")

    def dress(cell):
        font, align = copy(cell.font), copy(cell.alignment)
        for name, attr in _FONT.items():
            if name in wants:
                setattr(font, attr, wants[name])
        if "font" in wants:
            font.scheme = None                           # 不去掉的话，Excel 还是用主题里的字体
        if "underline" in wants:
            font.u = "single" if wants["underline"] else None
        if "color" in wants:
            font.color = Color(rgb=_color(wants["color"], "color")) if wants["color"] else None
        if "align" in wants:
            align.horizontal = wants["align"]
        if "valign" in wants:
            align.vertical = wants["valign"]
        if "wrap" in wants:
            align.wrap_text = bool(wants["wrap"])
        cell.font, cell.alignment = font, align
        if "fill" in wants:
            cell.fill = PatternFill("solid", fgColor=_color(wants["fill"], "fill")) if wants["fill"] else PatternFill()
        if "border" in wants:
            line = Side(style="thin", color="FF999999")
            cell.border = Border(left=line, right=line, top=line, bottom=line) if wants["border"] else Border()
        if "number_format" in wants:
            cell.number_format = str(wants["number_format"] or "General")
        return cell._style

    if wants:
        top, left, bottom, right = _box(ws, area)
        if (bottom - top + 1) * (right - left + 1) > _MAX_CELLS:
            raise DocError(f"{ch['range']} 太大了，一次最多改 {_MAX_CELLS} 格")
        done = {}
        for r in range(top, bottom + 1):
            for c in range(left, right + 1):
                cell = ws.cell(r, c)
                before = tuple(cell._style or ())        # 从没写过的格子还没有样子
                if before in done:
                    cell._style = copy(done[before])
                else:
                    done[before] = copy(dress(cell))
    if "width" in sizes or "hidden" in sizes and area.col and not area.row:
        _split_columns(ws, *area.col)
        for c in range(area.col[0], min(area.col[1], area.col[0] + 1000) + 1):
            dim = ws.column_dimensions[sheet_shift._letters(c)]
            if "width" in sizes:
                dim.width = float(sizes["width"])
            if "hidden" in sizes:
                dim.hidden = bool(sizes["hidden"])
    elif "hidden" in sizes and area.col:
        raise DocError("hidden 要配整行（2:5）或整列（B:D）")
    if area.row:
        for r in range(area.row[0], min(area.row[1], max(ws.max_row, area.row[0] + 1000)) + 1):
            if "height" in sizes:
                ws.row_dimensions[r].height = float(sizes["height"])
            if "hidden" in sizes and not area.col:
                ws.row_dimensions[r].hidden = bool(sizes["hidden"])
    said = "、".join(f"{k}={v}" for k, v in {**wants, **sizes}.items())
    return [Unseen(f"{ws.title}!{ch['range']} 格式：{said}")]


def _split_columns(ws, first, last):
    """好几列合着写一个宽度的（B 到 F 都是 12），拆成一列一条，才能只改其中几列。"""
    for letter, dim in list(ws.column_dimensions.items()):
        a, b = dim.min or sheet_shift._number(letter), dim.max or sheet_shift._number(letter)
        if a == b or b < first or a > last:
            continue
        b = min(b, max(last, ws.max_column, a) + 1) if b - a > 2000 else b
        for c in range(a, b + 1):
            new = copy(dim)
            new.index, new.min, new.max = sheet_shift._letters(c), c, c
            ws.column_dimensions[new.index] = new


def _bad_number_format(text) -> str:
    """数字格式写坏了，Excel 打开时会说文件损坏要修复。只查会出事的：引号、方括号不成对，段数太多，没加引号的英文字母。"""
    if text is None:
        return ""
    bare = re.sub(r'"[^"]*"|\\.|_.|\*.', "", str(text))
    if '"' in bare:
        return "引号不成对"
    bare = re.sub(r"\[[^\[\]]*\]", "", bare)
    if "[" in bare or "]" in bare:
        return "方括号不成对"
    if bare.count(";") > 3:
        return "最多四段（正数;负数;零;文字）"
    left = re.sub(r"General|AM/PM|A/P|上午/下午|E[+-]|a{3,4}|b{2,4}|[ymdhsge0#?.,%/@$¥€£()+\-:;!^&'~{}<>= \u00a0]|[^\x00-\x7f]", "", bare, flags=re.I)
    return f"里的 {left[:10]} 要加引号（如 0.0\"kg\"）" if left else ""


# ── 合并、冻结、图表 ──────────────────────────────────

def _merge(_wb, ws, ch, _ext):
    area = _area(ch.get("range"), "A1:C1")
    if not area.row or not area.col or area.row[0] == area.row[1] and area.col[0] == area.col[1]:
        raise DocError(f"合并的 range 要是一块格子（例：A1:C1），收到 {ch.get('range')!r}")
    box = top, left, bottom, right = _box(ws, area)
    if other := _merged_in(ws, box):
        raise DocError(f"{ch['range']} 和已经合并的 {other[0]} 重叠了，先用 unmerge 拆开")
    if _table_in(ws, box) is not None:
        raise DocError(f"{ch['range']} 套用了表格格式，表格里不能合并单元格（Excel 也不让）")
    lost = [c.coordinate for (r, k), c in sorted(ws._cells.items()) if top <= r <= bottom and left <= k <= right and (r, k) != (top, left) and c.value is not None]
    if lost:
        raise DocError(f"合并 {ch['range']} 只会留下左上角那一格，{'、'.join(lost[:8])} 的内容会丢。先挪走或清空再合并")
    ws.merge_cells(str(area))
    return [Unseen(f"{ws.title}!{area} 合并单元格")]


def _unmerge(_wb, ws, ch, _ext):
    found = _merged_in(ws, _box(ws, _area(ch.get("range"), "A1:C1")))
    if not found:
        raise DocError(f"{ch['range']} 里没有合并的单元格")
    for one in map(str, found):
        ws.unmerge_cells(one)
    return [Unseen(f"{ws.title} 拆开合并单元格 {'、'.join(map(str, found))}")]


def _freeze(_wb, ws, ch, _ext):
    if ch.get("cell") in (None, "", "A1"):
        ws.freeze_panes = None
        return [Unseen(f"{ws.title} 取消冻结")]
    area = _area(ch["cell"], "B2")
    if not area.single:
        raise DocError(f"freeze 的 cell 写一格（B2 是冻结第 1 行和 A 列），收到 {ch['cell']!r}")
    ws.freeze_panes = str(area)
    parts = [f"前 {area.row[0] - 1} 行"] * (area.row[0] > 1) + [f"前 {area.col[0] - 1} 列"] * (area.col[0] > 1)
    return [Unseen(f"{ws.title} 冻结{'和'.join(parts)}")]


def _chart(_wb, ws, ch, _ext):
    spec = ch.get("chart")
    if not isinstance(spec, dict):
        raise DocError('add_chart 要给 chart：{"type": "column", "data": "B1:C7", "categories": "A2:A7"}')
    if not spec.get("anchor"):                           # 不盖住已有的图
        bottoms = [getattr(getattr(c.anchor, "to", None), "row", None) or getattr(getattr(c.anchor, "_from", None), "row", 0) + 18 for c in ws._charts if not isinstance(c.anchor, str)]
        bottoms += [Area(c.anchor).row[0] + 17 for c in ws._charts if isinstance(c.anchor, str)]
        spec = {**spec, "anchor": f"{sheet_shift._letters(ws.max_column + 2)}{max(bottoms, default=0) + 2}"}
    _add_chart(ws, spec, ws.max_row, ws.max_column)
    return [Unseen(f"{ws.title}!{spec['anchor']} 加了图表" + (f"「{spec['title']}」" if spec.get("title") else "") + f"，数据 {spec.get('data')}")]


OPS = {"insert_rows": _insert("row"), "delete_rows": _delete("row"), "insert_cols": _insert("col"), "delete_cols": _delete("col"),
       "sort": _sort, "filter": _filter, "format": _format, "merge": _merge, "unmerge": _unmerge, "freeze": _freeze, "add_chart": _chart}
