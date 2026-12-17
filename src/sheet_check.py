"""表格不靠看图核对：让真 Excel 算一遍，把公式结果、出错的格、显示成 #### 的格列出来。

在 office_host 的 Excel 线程里、对临时副本做，副本改了也不保存。`####` 只有真 Excel 说得出来（LibreOffice
里同一份表看着是好的）。

**`####` 怎么找**：逐格问显示文字每格 4 毫秒，20 万格要 13 分钟。改成把工作表另存成「带格式文本」，写出来的
就是屏幕上的样子，20 万格 2.4 秒。2026-12-16 实测出来的规矩，下面按它对回每一格：
- 从 A1 开始，一行一条记录、以 CRLF 结尾；隐藏的行列不写；格子里的换行只写 LF，不会多出记录。
- 每列占「列宽去掉小数」那么多**字节**（汉字两字节）；列宽不到 1 的一个字节都没有。放不下的文字和屏幕上一样
  溢到旁边的空格子里，旁边有内容就截掉。横着合并的格按整块的宽度写，这一行后面的位置跟着挪，推不准，只能逐个问。
- 一条记录最多 240 字节，更宽的表整块折到后面去。所以按列分批：每批只露出放得下的那些列。
- 隐藏的工作表激活不了，也不报错，写出来的是**别的表**——存之前必须核对当前是哪张表。
对回来的每一格（太多就抽查）再问一次显示文字，对不上就说没查清，不报假的。

超过时限就停，结果里写明查到哪：没查完不能说成没有。
"""
from __future__ import annotations

import os
import time

from .doc_sanitize import cell_position, column_letter
from .paths import logger
from .sheet_formulas import to_shown

HASH_BUDGET_S = 10              # 找 #### 每个工作簿最多花这么久
VALUES_BUDGET_S = 20            # 读数值、找出错的格最多花这么久
MAX_LIST = 40                   # 每一类最多列多少条
_PRN_WIDTH = 240
_PRN_FORMAT = 36                # xlTextPrinter
_READ_CELLS = 200_000           # 一次从 Excel 里读多少格
_MAX_COLS = 500
_SECONDS_PER_CELL = 12e-6       # 另存带格式文本的速度（实测 20 万格 2.4 秒）
_VERIFY_ALL = 150               # 不超过这么多处就逐个再问一次显示文字，多了抽查
_ASK_MAX = 500                  # 位置推不准、要逐个问的，超过这么多就不问了，说没查清

# 整块读数值时，数字都是小数类型，整数类型的是错误码（按类型分，不按数值猜）
_ERRORS = {-2146826281: "#DIV/0!", -2146826246: "#N/A", -2146826259: "#NAME?", -2146826288: "#NULL!",
           -2146826252: "#NUM!", -2146826265: "#REF!", -2146826273: "#VALUE!", -2146826245: "#GETTING_DATA",
           -2146826243: "#SPILL!", -2146826242: "#CONNECT!", -2146826241: "#BLOCKED!", -2146826240: "#UNKNOWN!",
           -2146826239: "#FIELD!", -2146826238: "#CALC!"}


def _ref(row, col) -> str:
    return f"{column_letter(col)}{row}"


def _rows_of(value):
    """Range.Value2：只有一格时给的是值本身，其余是行的元组。"""
    return value if isinstance(value, tuple) else ((value,),)


def _span(ws, r1, c1, r2, c2):
    return ws.get("Range", f"{_ref(r1, c1)}:{_ref(r2, c2)}")


class _Grid:
    """一张表已用区域的数值，按块读，有时限。"""

    def __init__(self, ws, deadline):
        used = ws.get("UsedRange")
        self.top, self.left = used.get("Row"), used.get("Column")
        rows, cols = used.get("Rows").get("Count"), used.get("Columns").get("Count")
        self.bottom, self.right = self.top + rows - 1, self.left + cols - 1
        self.data = []
        self.too_wide = cols > _MAX_COLS
        self.read_to = self.top - 1             # 读到第几行
        if self.too_wide:
            return
        step = max(1, _READ_CELLS // cols)
        for start in range(self.top, self.bottom + 1, step):
            if time.monotonic() > deadline:
                break
            end = min(start + step - 1, self.bottom)
            self.data.extend(_rows_of(_span(ws, start, self.left, end, self.right).get("Value2")))
            self.read_to = end

    @property
    def complete(self):
        return self.read_to >= self.bottom

    def value(self, row, col):
        r, c = row - self.top, col - self.left
        return self.data[r][c] if 0 <= r < len(self.data) and 0 <= c < len(self.data[r]) else None

    def errors(self):
        for r, line in enumerate(self.data):
            for c, v in enumerate(line):
                if type(v) is int:              # True / False 是 bool，不是错误码
                    yield self.top + r, self.left + c, _ERRORS.get(v, f"错误 {v}")

    def number_columns(self) -> set:
        """有数字的列：只有数字（含日期）会显示成 ####。"""
        cols, want = set(), range(self.right - self.left + 1)
        for line in self.data:
            cols.update(c for c in want if c not in cols and type(line[c]) is float)
            if len(cols) == len(want):
                break
        return {self.left + c for c in cols}


def _column_widths(ws, last):
    """每列的宽（隐藏的是 0）。一段里都一样时一次就问出来，不一样再对半分，不逐列问。

    要按整列问（A:G）：按单元格问（A1:G1）时，各列不一样也只给第一列的宽，看不出来。"""
    out, todo = {}, [(1, last)]
    while todo:
        a, b = todo.pop()
        width = ws.get("Range", f"{column_letter(a)}:{column_letter(b)}").get("ColumnWidth")
        if width is None and a < b:
            mid = (a + b) // 2
            todo += [(a, mid), (mid + 1, b)]
        else:
            out.update(dict.fromkeys(range(a, b + 1), width or 0))
    return out


def _hash_runs(cells):
    """[(行, 列)] → 按列收成段：「D14」「C2:C20001（20000 格）」。"""
    by_col = {}
    for row, col in sorted(cells, key=lambda rc: (rc[1], rc[0])):
        runs = by_col.setdefault(col, [])
        if runs and row == runs[-1][1] + 1:
            runs[-1][1] = row
        else:
            runs.append([row, row])
    return [_ref(a, col) if a == b else f"{_ref(a, col)}:{_ref(b, col)}（{b - a + 1} 格）"
            for col, runs in sorted(by_col.items()) for a, b in runs]


def _shown_as_hashes(ws, row, col) -> bool:
    text = ws.get("Range", _ref(row, col)).get("Text")
    return bool(text) and set(str(text)) == {"#"}


class _HashFinder:
    """在一个工作簿的副本上找显示成 #### 的格。"""

    def __init__(self, xl, book, tmpdir):
        self.xl, self.book, self.tmpdir = xl, book, tmpdir
        self.deadline = time.monotonic() + HASH_BUDGET_S
        self.per_cell = _SECONDS_PER_CELL
        self.files = 0

    def check(self, ws, grid, hidden_rows, merged):
        """返回 (格子列表, 没查到的说明；空串 = 这张表查完了)。"""
        shifted = _merge_shifts(merged, grid.read_to)
        wanted = sorted(grid.number_columns())
        if not wanted:
            return [], "" if grid.complete else f"只读到第 {grid.read_to} 行"
        ws.call("Activate")
        if self.book.get("ActiveSheet").get("Index") != ws.get("Index"):
            return [], "这张表激活不了，没查"
        widths = _column_widths(ws, grid.right)
        chars = {c: int(w) for c, w in widths.items() if w >= 1}
        notes = []
        thin = [c for c in wanted if 0 < widths[c] < 1]
        if thin:
            more = f" 等 {len(thin)}" if len(thin) > 20 else ""
            notes.append(f"{'、'.join(column_letter(c) for c in thin[:20])}{more} 列窄到几乎看不见，没查")
        wanted = [c for c in wanted if c in chars and chars[c] <= _PRN_WIDTH]
        batches = [sorted(chars)] if sum(chars.values()) <= _PRN_WIDTH else self._batches(wanted, chars)
        if not wanted:
            return [], "；".join(notes)
        rows = [r for r in range(1, grid.read_to + 1) if r not in hidden_rows]
        # 时间不够看整张表时少看几行，别一头扎进去停不下来
        left = max(0.0, self.deadline - time.monotonic())
        fit = int(left / (self.per_cell * max(1, sum(len(b) for b in batches))))
        if fit < 1:
            return [], "时间用完了，没查"
        last_row = rows[fit - 1] if fit < len(rows) else grid.read_to
        rows = rows[:fit]
        try:
            if last_row < grid.bottom:
                _span(ws, last_row + 1, 1, grid.bottom, 1).get("EntireRow").put("Hidden", True)
                notes.append(f"只查了前 {last_row} 行（共 {grid.bottom} 行）")
            found, unsure = [], []
            for i, batch in enumerate(batches):
                if time.monotonic() > self.deadline:
                    missed = [c for b in batches[i:] for c in b if c in wanted]
                    notes.append(f"{column_letter(missed[0])} 列往后没查")
                    break
                if len(batches) > 1:
                    _span(ws, 1, 1, 1, grid.right).get("EntireColumn").put("Hidden", True)
                    for c in batch:
                        ws.get("Range", f"{column_letter(c)}1").get("EntireColumn").put("Hidden", False)
                sure, maybe, problem = self._read_batch(grid, rows, batch, chars, shifted)
                if problem:
                    return [], "；".join(notes + [problem])
                found += sure
                unsure += maybe
            if len(batches) > 1:            # 藏着的列问不出显示文字，核对之前先全露出来
                for c in wanted:
                    ws.get("Range", f"{column_letter(c)}1").get("EntireColumn").put("Hidden", False)
        except Exception as e:
            logger.debug(f"找 #### 时: {e}")
            return [], "；".join(notes + ["工作表受保护或另存失败，没查"])
        return self._verified(ws, found, unsure, notes)

    @staticmethod
    def _batches(wanted, chars):
        out, room = [], 0
        for c in wanted:
            if not out or chars[c] > room:
                out.append([])
                room = _PRN_WIDTH
            out[-1].append(c)
            room -= chars[c]
        return out

    def _read_batch(self, grid, rows, batch, chars, shifted):
        """另存一次，读回来。返回 (多半是 #### 的, 拿不准、要逐个问的, 出了什么问题)。"""
        self.files += 1
        path = os.path.join(self.tmpdir, f"shown{self.files}.prn")
        began = time.monotonic()
        self.book.call("SaveAs", path, _PRN_FORMAT)
        cells = len(rows) * len(batch)
        if cells > 20_000:              # 小表的时间主要花在别处，拿来估速度会偏得离谱
            self.per_cell = max(self.per_cell, (time.monotonic() - began) / cells)
        with open(path, "rb") as f:
            records = f.read().split(b"\r\n")     # 文件还被 Excel 占着删不掉，关了工作簿随临时目录一起清
        if records and not records[-1]:
            records.pop()
        if len(records) != len(rows):
            return [], [], "写出来的行数和表对不上，没查清"
        found, unsure, at = [], [], 0
        for c in batch:
            width = chars[c]
            for row, record in zip(rows, records):
                if c >= shifted.get(row, c + 1):
                    # 合并过的地方往右，位置推不准：这一行后面有 # 的话，数字逐个问
                    if b"#" in record and type(grid.value(row, c)) is float:
                        unsure.append((row, c))
                    continue
                piece = record[at:at + width]
                if b"#" not in piece:
                    continue
                value = grid.value(row, c)
                if type(value) is float:
                    (found if piece == b"#" * width else unsure).append((row, c))
                elif not (type(value) is int or "#" in str(value)
                          or value is None and self._text_spills_here(grid, row, c)):
                    return [], [], "位置对不上，没查清"      # 这一格不该有 #：对应关系错了，别的格也信不过
            at += width
        return found, unsure, ""

    @staticmethod
    def _text_spills_here(grid, row, col) -> bool:
        """空格子里出现 #：左右最近的那格是本来就带 # 的文字，溢过来的。"""
        for step, end in ((-1, grid.left - 1), (1, grid.right + 1)):
            for c in range(col + step, end, step):
                value = grid.value(row, c)
                if value is not None:
                    if isinstance(value, str) and "#" in value:
                        return True
                    break
        return False

    @staticmethod
    def _verified(ws, found, unsure, notes):
        """再问一次显示文字：不多就逐个问；多了只抽查，拿不准的（含合并单元格）照样逐个问。"""
        if len(unsure) > _ASK_MAX:
            return [], "；".join(notes + ["拿不准的格子太多，没查清"])
        sample = found if len(found) <= _VERIFY_ALL else found[::max(1, len(found) // 30)][:30]
        wrong = {rc for rc in sample if not _shown_as_hashes(ws, *rc)}
        if wrong and (len(sample) < len(found) or len(wrong) * 5 > len(sample)):
            return [], "；".join(notes + ["位置对不上，没查清"])
        good = [rc for rc in found if rc not in wrong] + [rc for rc in unsure if _shown_as_hashes(ws, *rc)]
        return good, "；".join(notes)


def _merge_shifts(merged, last_row) -> dict:
    """行 → 这一行从第几列起位置推不准：横着合并的格按整块的宽度写，和各列相加的字节数不一样，后面的都跟着挪。"""
    out = {}
    for ref in merged:
        a, _, b = ref.partition(":")
        (r1, c1), (r2, c2) = cell_position(a), cell_position(b or a)
        if c2 > c1:
            for row in range(r1, min(r2, last_row) + 1):
                out[row] = min(c1, out.get(row, c1))
    return out


def _value_text(ws, row, col, value) -> str:
    """公式格的结果：给屏幕上显示的样子；显示成 #### 的给数值。"""
    shown = str(ws.get("Range", _ref(row, col)).get("Text") or "")
    if shown and set(shown) == {"#"}:
        return f"{value:.15g}（显示成 ####）" if type(value) is float else "（显示成 ####）"
    if shown:
        return shown
    return "（空文字）" if value in (None, "") else str(value)


def _pick(formulas, limit):
    """公式格太多时挑着列：每列的最后一格（多半是合计）和第一格优先。"""
    if len(formulas) <= limit:
        return formulas
    first, last = {}, {}
    for f in formulas:
        first.setdefault(f[1], f)
        last[f[1]] = f
    picked = list(dict.fromkeys([*last.values(), *first.values()]))[:limit]
    return sorted(picked)


def inspect(xl, src, book_info, tmpdir, charts_dir=None, max_charts=4) -> dict:
    """打开 src（临时副本）核对一遍，不保存就关掉。

    返回 {"lines": 给模型的文字行, "charts": [(说明, 图片路径)]}。"""
    errors, hashes, values, notes, charts = [], [], [], [], []
    unread, unchecked = [], []          # 没读全的表（出错的格可能漏）、没查全 #### 的表
    book = open_workbook(xl, src)
    try:
        xl.call("CalculateFull")
        xl.put("Calculation", -4135)    # 之后改成手动：隐藏行列不该引起重算
        sheets = book.get("Worksheets")
        infos = {s.name: s for s in book_info.sheets}
        value_deadline = time.monotonic() + VALUES_BUDGET_S
        count = sheets.get("Count")
        share = max(5, MAX_LIST // max(1, sum(bool(s.formulas) for s in book_info.sheets)))
        grids, formula_total = [], 0
        for i in range(1, count + 1):
            ws = sheets.get("Item", i)
            name = ws.get("Name")
            info = infos.get(name)
            grid = _Grid(ws, value_deadline)
            grids.append((ws, name, info, grid))
            errors += [f"「{name}」{_ref(r, c)} {text}" for r, c, text in grid.errors()]
            if grid.too_wide:
                unread.append(f"「{name}」有 {grid.right - grid.left + 1} 列，太宽，没读")
            elif not grid.complete:
                unread.append(f"「{name}」只读到第 {grid.read_to} 行（共 {grid.bottom} 行）")
            formulas = info.formulas if info else []
            formula_total += len(formulas)
            for r, c, text in _pick(formulas, share):
                if time.monotonic() > value_deadline:
                    break
                text = to_shown(text)
                source = f"（={text[:60]}{'…' if len(text) > 60 else ''}）" if text else ""
                values.append(f"「{name}」{_ref(r, c)} = {_value_text(ws, r, c, grid.value(r, c))}{source}")
        if charts_dir:
            charts = _export_charts(book, grids, charts_dir, max_charts, notes)
        finder = _HashFinder(xl, book, tmpdir)
        for ws, name, info, grid in grids:
            if grid.too_wide:
                unchecked.append(f"「{name}」太宽，没查")
            elif ws.get("Visible") != -1:
                unchecked.append(f"「{name}」是隐藏的工作表，没查")
            else:
                found, why = finder.check(ws, grid, info.hidden_rows if info else (), info.merged if info else ())
                hashes += [f"「{name}」{ref}" for ref in _hash_runs(found)]
                if why:
                    unchecked.append(f"「{name}」{why}")
    finally:
        try:
            xl.put("Calculation", -4105)    # 改回自动，这个设置跟着程序走，不跟着工作簿
        finally:
            book.call("Close", False)
    return {"lines": _report(errors, hashes, values, formula_total, unread, unchecked, notes), "charts": charts}


def open_workbook(xl, src):
    """只读打开：不更新链接；给个假密码，要密码的就直接报错，不弹框等人输。"""
    skip = xl.SKIP
    return xl.get("Workbooks").call("Open", src, 0, True, skip, "-", "-", True, skip, skip, False, False, skip, False)


# 一张表压进一页后缩到这个比例以下就看不清了（11 磅的字剩 5 磅）：改成一页宽、往下排多页
_READABLE_SCALE = 0.45
_LAYOUT_BUDGET_S = 30           # 设页面每张表约 0.4 秒；表特别多时，超过这么久后面的就按它自己的打印设置排
_A4, _MARGIN = (595, 842), 28   # 磅


def one_page_per_sheet(xl, book) -> list:
    """在副本上把每个工作表排成一页（行多的一页宽、往下排多页），返回 PDF 的每一页各是哪个工作表。

    按打印分页的话，宽表和图表会被切成几块，看的人拼不起来。原来的纸张、方向、打印区域在这里不作数。"""
    deadline = time.monotonic() + _LAYOUT_BUDGET_S
    worksheets = book.get("Worksheets")
    names = {worksheets.get("Item", i).get("Name") for i in range(1, worksheets.get("Count") + 1)}
    pages, sheets = [], book.get("Sheets")
    for i in range(1, sheets.get("Count") + 1):
        sheet = sheets.get("Item", i)
        name = sheet.get("Name")
        if sheet.get("Visible") != -1:
            continue                    # 隐藏的表不会导出来
        if name in names and time.monotonic() < deadline:
            try:
                _fit_sheet(xl, sheet)
            except Exception as e:      # 工作表受保护之类：按它自己的打印设置排
                logger.debug(f"「{name}」没能排成一页: {e}")
        pages += [name] * (sheet.get("PageSetup").get("Pages").get("Count") if name in names else 1)
    return pages


def _fit_sheet(xl, ws):
    used = ws.get("UsedRange")
    width, height = used.get("Left") + used.get("Width"), used.get("Top") + used.get("Height")
    shapes = ws.get("Shapes")
    for i in range(1, min(shapes.get("Count"), 50) + 1):        # 图表、图片可能在数据外面
        shape = shapes.call("Item", i)
        width = max(width, shape.get("Left") + shape.get("Width"))
        height = max(height, shape.get("Top") + shape.get("Height"))
    portrait = tuple(side - 2 * _MARGIN for side in _A4)
    scales = {1: min(portrait[0] / width, portrait[1] / height), 2: min(portrait[1] / width, portrait[0] / height)}
    orientation = max(scales, key=scales.get)
    whole = scales[orientation] >= _READABLE_SCALE
    if not whole:
        orientation = 2 if width > portrait[0] * 1.3 else 1
    setup = ws.get("PageSetup")
    xl.put("PrintCommunication", False)         # 攒着一次交给打印机，不然每设一项都要问它一遍
    try:
        for key, value in (("PrintArea", ""), ("Orientation", orientation), ("PaperSize", 9), ("LeftMargin", _MARGIN),
                           ("RightMargin", _MARGIN), ("TopMargin", _MARGIN), ("BottomMargin", _MARGIN),
                           ("Zoom", False), ("FitToPagesWide", 1), ("FitToPagesTall", 1 if whole else False)):
            setup.put(key, value)
    finally:
        xl.put("PrintCommunication", True)


def _export_charts(book, grids, outdir, limit, notes):
    """图表单独存成图：打印分页会把图表切成两半。"""
    out, total = [], 0
    todo = []
    for ws, name, _info, _grid in grids:
        objects = ws.call("ChartObjects")
        for i in range(1, objects.get("Count") + 1):
            todo.append((objects, i, name))
    sheets = book.get("Charts")
    todo += [(sheets, i, "") for i in range(1, sheets.get("Count") + 1)]
    for holder, i, name in todo:
        total += 1
        if len(out) >= limit:
            continue
        item = holder.get("Item", i)
        chart = item.get("Chart") if name else item
        title = chart.get("ChartTitle").get("Text") if chart.get("HasTitle") else item.get("Name")
        label = f"图表「{str(title).strip()[:40]}」（{'工作表「' + name + '」' if name else '图表工作表'}）"
        path = os.path.join(outdir, f"chart{total}.png")
        try:
            chart.call("Export", path, "PNG")
            if not os.path.getsize(path):
                raise OSError("导出来是空的")
            out.append((label, path))
        except Exception as e:
            logger.debug(f"导出图表失败: {e}")
            notes.append(f"{label}没导出来")
    if total > len(out) and total > limit:
        notes.append(f"共 {total} 个图表，只给了前 {limit} 个的图")
    return out


def _listed(items, what):
    more = f"……共 {len(items)} {what}，只列了前 {MAX_LIST} {what}" if len(items) > MAX_LIST else ""
    return "；".join(items[:MAX_LIST]) + more


def _report(errors, hashes, values, formula_total, unread, unchecked, notes):
    lines = []
    if errors:
        lines.append(f"出错的格（{len(errors)} 个）：{_listed(errors, '个')}")
    if unread:
        lines.append(("出错的格没查完：" if errors else "没看到出错的格，但没查完，不能当作没有：") + "；".join(unread))
    elif not errors:
        lines.append("出错的格：没有")
    if hashes:
        lines.append(f"显示成 #### 的格（列太窄放不下，或者日期是负数）：{_listed(hashes, '处')}")
    if unchecked:
        lines.append(("显示成 #### 的格没查完：" if hashes else "没看到显示成 #### 的格，但没查完，不能当作没有：")
                     + "；".join(unchecked))
    elif not hashes:
        lines.append("显示成 #### 的格：没有")
    if values:
        left = formula_total - len(values)
        lines.append(f"公式的结果（共 {formula_total} 个公式格" + (f"，挑着列了 {len(values)} 个" if left else "") + "）：")
        lines += ["  " + v for v in values]
    elif formula_total:
        lines.append(f"有 {formula_total} 个公式格，时间用完了，结果一个都没读")
    else:
        lines.append("表里没有公式")
    return lines + notes
