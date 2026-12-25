"""生成与修改办公文档（Excel / Word / PPT / PDF）：纯函数，进去的是内容和改法，出来的是文件字节。

写盘、确认卡、撤销都不在这里（见 tools_office.py）；这里只管「内容 → 字节」「旧字节 + 改法 → 新字节」。

- Excel：openpyxl。新建按 sheets 结构写（公式、日期、表头样式、列宽、数字格式、合并、简单图表）；
  修改在原文件上改格子 / 追加行 / 增删改名工作表。openpyxl 读不全所有东西：实测打开再保存会丢掉
  图片、形状 / 文本框、迷你图等，所以修改前先做一次「什么都不改的打开再保存」，比对各类元素的个数，
  少了任何一样就拒绝（XlsxLossError），说清会丢什么，不写。
- Word：python-docx。Markdown（标题、段落、列表、表格、代码、引用、图片、链接、--- 分页）→ docx；
  修改：替换文字（保留原有格式）、在某段前后插入、删段、末尾追加。
- PPT：python-pptx。Markdown 按单独一行的 --- 分页，每页第一个标题当页标题，引用块当演讲者备注；
  修改：替换文字、加页、删页、重写某页、挪页。
- PDF 不在这里（pdf_web.py 用浏览器排版），也不支持修改，重新生成。

公式在这里只写不算：openpyxl 不写结果，连没碰过的公式格原来存着的结果也会丢（审查 D2），所以保存时标上「打开时
全部重算」。结果由 sheet_values 在写盘前补上（要装了 Excel 或 LibreOffice）。
"""
import datetime as _dt
import io
import os
import re
import zipfile
from html.parser import HTMLParser

from . import sheet_formulas, xlsx_keep


class DocError(ValueError):
    """内容或改法不对（给模型看的说明）。"""


class XlsxLossError(DocError):
    """openpyxl 保存会丢掉原文件里的东西：不写。"""


# ══════════════════════════════════════
# Markdown → 块
# ══════════════════════════════════════
# 用 markdown 库转成 HTML，再把 HTML 收成几种块；Word / PPT 都从块生成，PDF 直接用 HTML。

_VOID = {"br", "img", "hr", "input", "meta", "link"}


class _Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag, attrs=None):
        self.tag = tag
        self.attrs = dict(attrs or {})
        self.children = []


class _TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_Node(tag, attrs))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def md_to_html(md: str) -> str:
    import markdown
    return markdown.markdown(md or "", extensions=["tables", "fenced_code", "sane_lists"])


def _tree(md: str) -> _Node:
    builder = _TreeBuilder()
    builder.feed(md_to_html(md))
    builder.close()
    return builder.root


def _merge_runs(runs):
    out = []
    for text, fmt in runs:
        if not text:
            continue
        if out and out[-1][1] == fmt:
            out[-1] = (out[-1][0] + text, fmt)
        else:
            out.append((text, fmt))
    if out:                                   # 首尾空白去掉
        out[0] = (out[0][0].lstrip(), out[0][1])
        out[-1] = (out[-1][0].rstrip(), out[-1][1])
    return [r for r in out if r[0]]


def _inline(node, fmt=None) -> list:
    """一个节点里的行内内容 → [(文字, 格式)]。格式键：b 粗体、i 斜体、code 代码、link 链接地址。"""
    fmt = dict(fmt or {})
    if isinstance(node, str):
        return [(re.sub(r"\s*\n\s*", " ", node), fmt)]
    tag = node.tag
    if tag == "br":
        return [("\n", fmt)]
    if tag == "img":
        alt = node.attrs.get("alt") or os.path.basename(node.attrs.get("src") or "")
        return [(f"[图：{alt}]", fmt)]
    if tag in ("strong", "b"):
        fmt["b"] = True
    elif tag in ("em", "i"):
        fmt["i"] = True
    elif tag == "code":
        fmt["code"] = True
        return [("".join(_plain(c) for c in node.children), fmt)]
    elif tag == "a":
        fmt["link"] = node.attrs.get("href") or ""
    runs = []
    for child in node.children:
        runs.extend(_inline(child, fmt))
    return runs


def _plain(node) -> str:
    if isinstance(node, str):
        return node
    if node.tag == "br":
        return "\n"
    return "".join(_plain(c) for c in node.children)


def runs_text(runs) -> str:
    return "".join(t for t, _ in runs)


def _list_items(node, level, out):
    ordered = node.tag == "ol"
    number = int(node.attrs.get("start") or 1) if ordered else 0
    for li in node.children:
        if not isinstance(li, _Node) or li.tag != "li":
            continue
        runs = []
        for child in li.children:
            if isinstance(child, _Node) and child.tag in ("ul", "ol"):
                continue
            if isinstance(child, _Node) and child.tag == "p":
                if runs:
                    runs.append(("\n", {}))
                runs.extend(_inline(child))
            else:
                runs.extend(_inline(child))
        out.append({"level": level, "ordered": ordered, "number": number, "runs": _merge_runs(runs)})
        number += 1
        for child in li.children:
            if isinstance(child, _Node) and child.tag in ("ul", "ol"):
                _list_items(child, level + 1, out)


def _table_rows(node):
    rows, header = [], False
    for part in node.children:
        if not isinstance(part, _Node):
            continue
        trs = [part] if part.tag == "tr" else [c for c in part.children if isinstance(c, _Node) and c.tag == "tr"]
        for tr in trs:
            cells = [c for c in tr.children if isinstance(c, _Node) and c.tag in ("td", "th")]
            if part.tag == "thead" or (cells and all(c.tag == "th" for c in cells)):
                header = header or not rows
            rows.append([_merge_runs(_inline(c)) for c in cells])
    width = max((len(r) for r in rows), default=0)
    rows = [r + [[] for _ in range(width - len(r))] for r in rows]
    return rows, header


def md_blocks(md: str) -> list:
    """Markdown → 块列表。块：heading / para / list / table / code / quote / image / break。"""
    blocks = []

    def walk(node):
        for child in node.children:
            if isinstance(child, str):
                if child.strip():
                    blocks.append({"type": "para", "runs": _merge_runs(_inline(child))})
                continue
            tag = child.tag
            if re.fullmatch(r"h[1-6]", tag):
                blocks.append({"type": "heading", "level": int(tag[1]), "runs": _merge_runs(_inline(child))})
            elif tag == "p":
                kids = [c for c in child.children if not (isinstance(c, str) and not c.strip())]
                if len(kids) == 1 and isinstance(kids[0], _Node) and kids[0].tag == "img":
                    blocks.append({"type": "image", "src": kids[0].attrs.get("src") or "",
                                   "alt": kids[0].attrs.get("alt") or ""})
                else:
                    runs = _merge_runs(_inline(child))
                    if runs:
                        blocks.append({"type": "para", "runs": runs})
            elif tag in ("ul", "ol"):
                items = []
                _list_items(child, 0, items)
                blocks.append({"type": "list", "items": items})
            elif tag == "table":
                rows, header = _table_rows(child)
                if rows:
                    blocks.append({"type": "table", "rows": rows, "header": header})
            elif tag == "pre":
                blocks.append({"type": "code", "text": _plain(child).rstrip("\n")})
            elif tag == "blockquote":
                parts = []
                for c in child.children:
                    text = runs_text(_merge_runs(_inline(c))) if isinstance(c, _Node) else c.strip()
                    if text:
                        parts.append(text)
                blocks.append({"type": "quote", "text": "\n".join(parts)})
            elif tag == "hr":
                blocks.append({"type": "break"})
            elif tag == "img":
                blocks.append({"type": "image", "src": child.attrs.get("src") or "", "alt": child.attrs.get("alt") or ""})
            else:
                walk(child)

    walk(_tree(md))
    return blocks


def split_slides(md: str) -> list:
    """按单独一行的 --- 分页（前一行是空行或开头；「文字\\n---」是 Markdown 的二级标题，不算分页）。"""
    chunks, cur = [], []
    lines = (md or "").replace("\r\n", "\n").split("\n")
    in_fence = False
    for i, line in enumerate(lines):
        if line.strip().startswith(("```", "~~~")):
            in_fence = not in_fence
        if (not in_fence and re.fullmatch(r"\s*-{3,}\s*", line)
                and (i == 0 or not lines[i - 1].strip())):
            chunks.append("\n".join(cur))
            cur = []
            continue
        cur.append(line)
    chunks.append("\n".join(cur))
    return [c for c in chunks if c.strip()]


# ══════════════════════════════════════
# Excel
# ══════════════════════════════════════

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATETIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?")
_BAD_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")


def _cell_value(value):
    """模型给的一格 → 写进 Excel 的值。返回 (值, 数字格式或 None)。"""
    if value is None or isinstance(value, bool):
        return value, None
    if isinstance(value, (int, float)):
        if value != value or value in (float("inf"), float("-inf")):
            raise DocError(f"数字 {value} 写不进 Excel")
        return value, None
    if isinstance(value, (list, dict)):
        raise DocError(f"一格里只能放一个值，收到了 {type(value).__name__}：{str(value)[:60]}")
    text = str(value)
    if text.startswith("'"):                      # 'xxx：原样存文字（比如要存 "=" 开头的字）
        return text[1:], "@"
    if text.startswith("="):
        return text, None
    if _DATETIME_RE.fullmatch(text):
        try:
            return _dt.datetime.fromisoformat(text.replace(" ", "T")), "yyyy-mm-dd hh:mm"
        except ValueError:
            return text, None
    if _DATE_RE.fullmatch(text):
        try:
            return _dt.date.fromisoformat(text), "yyyy-mm-dd"
        except ValueError:
            return text, None
    return text, None


class Unseen(str):
    """一行说明，讲的是文字对比里看不出来的改动（格式、筛选、冻结……）：确认卡上要另外列出来。"""


def _put(cell, raw):
    """把模型给的一格写进去。"""
    value, fmt = _cell_value(raw)
    if type(cell).__name__ == "MergedCell":
        if value is None:
            return
        raise DocError(f"{cell.parent.title}!{cell.coordinate} 在合并单元格里面，只能改合并区域左上角那一格")
    cell.value = value
    if fmt:
        cell.number_format = fmt
    if fmt == "@":
        cell.data_type = "s"            # 「'=…」是文字：openpyxl 见 = 开头就当公式


def _sheet_name(name, index, taken) -> str:
    name = _BAD_SHEET_CHARS.sub("_", str(name or f"Sheet{index}")).strip("'")[:31] or f"Sheet{index}"
    if name.lower() in taken:
        raise DocError(f"工作表名重复：{name}")
    taken.add(name.lower())
    return name


def _display_width(value) -> float:
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    if isinstance(value, (_dt.date, _dt.datetime)):
        return 11 if isinstance(value, _dt.date) and not isinstance(value, _dt.datetime) else 17
    if text.startswith("="):
        return 10
    longest = max((sum(2 if ord(ch) > 0x2E80 else 1 for ch in line) for line in text.split("\n")), default=0)
    return longest


def _write_rows(ws, rows, start_row=1, start_col=1):
    if not isinstance(rows, list):
        raise DocError("rows 要是二维列表：[[第一行的格子...], [第二行...]]")
    for r, row in enumerate(rows):
        if not isinstance(row, list):
            raise DocError(f"rows 的第 {r + 1} 行不是列表：{str(row)[:60]}")
        for c, raw in enumerate(row):
            _put(ws.cell(row=start_row + r, column=start_col + c), raw)


def _style_header(ws, ncols):
    from openpyxl.styles import Border, Font, PatternFill, Side
    bold, fill = Font(bold=True), PatternFill("solid", fgColor="F2F2F2")
    border = Border(bottom=Side(style="thin", color="999999"))
    for c in range(1, ncols + 1):
        cell = ws.cell(row=1, column=c)
        cell.font, cell.fill, cell.border = bold, fill, border


def _auto_widths(ws, rows, overrides):
    from openpyxl.utils import get_column_letter
    width = max((len(r) for r in rows if isinstance(r, list)), default=0)
    for c in range(width):
        letter = get_column_letter(c + 1)
        if letter in overrides:
            continue
        need = max((_display_width(_cell_value(r[c])[0]) for r in rows if isinstance(r, list) and c < len(r)),
                   default=8)
        ws.column_dimensions[letter].width = min(max(need + 2, 8), 60)
    for letter, w in overrides.items():
        ws.column_dimensions[letter].width = float(w)


def _letters(mapping, what) -> dict:
    if not mapping:
        return {}
    if not isinstance(mapping, dict):
        raise DocError(f"{what} 要写成 {{\"列字母\": 值}}，比如 {{\"A\": 20}}")
    out = {}
    for key, value in mapping.items():
        letter = str(key).strip().upper()
        if not re.fullmatch(r"[A-Z]{1,3}", letter):
            raise DocError(f"{what} 的键要是列字母（A、B、AA…），收到 {key!r}")
        out[letter] = value
    return out


def _add_chart(ws, spec, nrows, ncols, index=0):
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.utils import get_column_letter, range_boundaries
    if not isinstance(spec, dict) or not spec.get("data"):
        raise DocError("图表要写成 {\"type\": \"column\", \"data\": \"B1:C7\", \"categories\": \"A2:A7\"}")
    kind = str(spec.get("type") or "column").lower()
    if kind in ("column", "col", "bar"):
        chart = BarChart()
        chart.type = "bar" if kind == "bar" else "col"
    elif kind == "line":
        chart = LineChart()
    elif kind == "pie":
        chart = PieChart()
    else:
        raise DocError(f"不认识的图表类型 {kind}：可以用 column（柱形）、bar（条形）、line（折线）、pie（饼图）")
    try:
        c1, r1, c2, r2 = range_boundaries(str(spec["data"]))
    except Exception:
        raise DocError(f"图表的 data 范围写错了：{spec['data']}（例：B1:C7）")
    chart.add_data(Reference(ws, min_col=c1, min_row=r1, max_col=c2, max_row=r2), titles_from_data=True)
    if spec.get("categories"):
        try:
            k1, q1, k2, q2 = range_boundaries(str(spec["categories"]))
        except Exception:
            raise DocError(f"图表的 categories 范围写错了：{spec['categories']}（例：A2:A7）")
        chart.set_categories(Reference(ws, min_col=k1, min_row=q1, max_col=k2, max_row=q2))
    if spec.get("title"):
        chart.title = str(spec["title"])
    if kind != "pie":
        # openpyxl 3.1 不写 <c:delete val="0"/>：LibreOffice 照样画坐标轴，Excel 却按「删掉了」不显示
        chart.x_axis.delete = False
        chart.y_axis.delete = False
        if spec.get("y_title"):
            chart.y_axis.title = str(spec["y_title"])
        if spec.get("x_title"):
            chart.x_axis.title = str(spec["x_title"])
    # 同一类缺省：不写 overlay="0" 时 Excel 把标题、图例压在绘图区上面（实测标题盖住柱子顶、图例盖住最右一根）
    if chart.title is not None:
        chart.title.overlay = False
    if chart.legend is not None:
        chart.legend.overlay = False
    chart.roundedCorners = False         # 同样是不写就按「是」：四个角变成圆的
    chart.width, chart.height = 16, 8.5
    # 没给位置：放在数据右边，好几个图从上往下排（图高 8.5cm 约占 18 行），不叠在一起
    anchor = str(spec.get("anchor") or f"{get_column_letter(ncols + 2)}{2 + index * 18}")
    ws.add_chart(chart, anchor)


def _fill_sheet(ws, spec):
    rows = spec.get("rows") or []
    _write_rows(ws, rows)
    ncols = max((len(r) for r in rows if isinstance(r, list)), default=0)
    header = spec.get("header", True) and len(rows) >= 1 and ncols > 0
    if header:
        _style_header(ws, ncols)
        if len(rows) > 1:
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
    formats = _letters(spec.get("formats"), "formats")
    first = 2 if header else 1
    for letter, fmt in formats.items():
        for r in range(first, len(rows) + 1):
            ws[f"{letter}{r}"].number_format = str(fmt)
    _auto_widths(ws, rows, _letters(spec.get("widths"), "widths"))
    for rng in spec.get("merge") or []:
        try:
            ws.merge_cells(str(rng))
        except Exception:
            raise DocError(f"合并范围写错了：{rng}（例：A1:C1）")
    if spec.get("freeze"):
        ws.freeze_panes = str(spec["freeze"])
    for i, chart in enumerate(spec.get("charts") or []):
        _add_chart(ws, chart, len(rows), ncols, i)
    return len(rows), ncols


def _xlsx_bytes(wb) -> bytes:
    try:
        wb.calculation.fullCalcOnLoad = True       # 打开时让 Excel / WPS 全部重算：以它算的为准
    except Exception:
        pass
    dynamic = _store_formulas(wb)
    buf = io.BytesIO()
    wb.save(buf)
    out = xlsx_keep.put_back(wb, buf.getvalue())
    return sheet_formulas.mark_dynamic(out, dynamic) if dynamic else out


def _store_formulas(wb) -> dict:
    """公式换成文件里的存法（sheet_formulas）。返回要标成动态数组的格：{工作表: {地址}}。"""
    from openpyxl.worksheet.formula import ArrayFormula
    dynamic = {}
    for ws in wb.worksheets:
        for cell in list(ws._cells.values()):
            if cell.data_type != "f":
                continue
            value = cell.value
            if isinstance(value, str):
                stored, spills = sheet_formulas.to_stored(value)
                if spills:
                    cell.value = ArrayFormula(cell.coordinate, stored)      # 铺开多大由 Excel 打开时定
                    cell.value.dynamic = True
                elif stored != value:
                    cell.value = stored
            elif isinstance(value, ArrayFormula):
                value.text = sheet_formulas.to_stored(value.text)[0]
            if getattr(cell.value, "dynamic", False):
                dynamic.setdefault(ws.title, set()).add(cell.coordinate)
    return dynamic


def place_spills(data: bytes, ext: str, spills: dict) -> bytes:
    """算出来才知道铺开多大的公式：把其余各格的数写进去，范围记在公式上（Excel 自己也是这么存的）。

    spills = {(工作表, 行, 列): [[(类型, 文字), ...], ...]}，左上角就是公式那一格。"""
    from openpyxl.utils import get_column_letter
    wb = _load_xlsx(data, ext)
    for (name, row, col), block in spills.items():
        ws = wb[name]
        anchor = ws.cell(row=row, column=col)
        anchor.value.ref = (f"{anchor.coordinate}:{get_column_letter(col + len(block[0]) - 1)}{row + len(block) - 1}")
        for r, line in enumerate(block):
            for c, (kind, text) in enumerate(line):
                if not (r or c):
                    continue
                cell = ws.cell(row=row + r, column=col + c)
                cell.value = {"n": float, "b": lambda t: t == "1"}.get(kind, str)(text)
                cell.data_type = {"str": "s"}.get(kind, kind)
                if not c:
                    cell.number_format = anchor.number_format       # 同一列跟着公式那格的格式走
    return _xlsx_bytes(wb)


def build_xlsx(sheets) -> tuple:
    """按 sheets 结构新建一个工作簿。返回 (字节, 说明行)。"""
    import openpyxl
    if not isinstance(sheets, list) or not sheets:
        raise DocError("sheets 要是非空列表：[{\"name\": \"数据\", \"rows\": [[...], ...]}]")
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    taken, summary = set(), []
    for i, spec in enumerate(sheets, 1):
        if not isinstance(spec, dict):
            raise DocError(f"第 {i} 个工作表要写成 {{\"name\": ..., \"rows\": [...]}}")
        ws = wb.create_sheet(_sheet_name(spec.get("name"), i, taken))
        nrows, ncols = _fill_sheet(ws, spec)
        extra = f"，{len(spec.get('charts') or [])} 个图表" if spec.get("charts") else ""
        summary.append(f"{ws.title}：{nrows} 行 × {ncols} 列{extra}")
    return _xlsx_bytes(wb), summary


# ── 读进来、存出去（保不住的东西见 xlsx_keep）──

def _load_xlsx(data: bytes, ext: str):
    import openpyxl
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # rich_text：一格里只有几个字加粗 / 变色的，照原样读写；默认会压成纯文字，局部格式全没了
            wb = openpyxl.load_workbook(io.BytesIO(data), keep_vba=(ext == ".xlsm"), rich_text=True)
            _collapse_spills(wb, sheet_formulas.dynamic_cells(data))
            xlsx_keep.remember_charts(wb, data)
            xlsx_keep.remember_exts(wb, data)
            return wb
    except Exception as e:
        raise DocError(f"打不开这个 Excel 文件（{type(e).__name__}: {e}）")


def _collapse_spills(wb, dynamic):
    """动态数组铺开的那些格，文件里存的是普通的数：openpyxl 不知道它们归公式管，留着的话会挡住重新铺开。
    只留公式那一格，其余清掉，等重算时再铺。"""
    from openpyxl.worksheet.formula import ArrayFormula
    for name, cells in dynamic.items():
        ws = wb[name]
        for where, area in cells.items():
            formula = ws[where].value
            if not isinstance(formula, ArrayFormula):
                continue
            formula.dynamic = True
            if ":" in area:
                for line in ws[area]:
                    for cell in line:
                        if cell.coordinate != where and type(cell).__name__ != "MergedCell":
                            cell.value = None
            formula.ref = where


def xlsx_round_trip_losses(data: bytes, ext: str = ".xlsx") -> list:
    """什么都不改、openpyxl 打开再保存一次，会少掉的东西：[(类别, 原来几个, 之后几个)]。"""
    return xlsx_keep.losses(data, _xlsx_bytes(_load_xlsx(data, ext)))[0]


def _find_sheet(wb, name):
    if name in (None, ""):
        if len(wb.sheetnames) == 1:
            return wb[wb.sheetnames[0]]
        raise DocError(f"这个工作簿有多个工作表，要写明 sheet：{'、'.join(wb.sheetnames)}")
    for title in wb.sheetnames:
        if title == name or title.lower() == str(name).lower():
            return wb[title]
    raise DocError(f"没有叫「{name}」的工作表。现有：{'、'.join(wb.sheetnames)}")


def _sheet_ref_pattern(name):
    """公式里对这个工作表的引用：数据!B2、'月度 数据'!B2（大小写不分，和 Excel 一样）。"""
    return re.compile(r"(?<![A-Za-z0-9_一-鿿'])(?:'" + re.escape(name.replace("'", "''")) + r"'|"
                      + re.escape(name) + r")!", re.IGNORECASE)


def _formula_holders(node, seen):
    """一个图表对象里所有带引用公式的小对象（NumRef / StrRef 的 f）：系列的值、分类、名字、误差线、
    从单元格取的标题……逐个字段列总会漏，按结构整棵走一遍。"""
    from openpyxl.descriptors.serialisable import Serialisable
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _formula_holders(item, seen)
        return
    if not isinstance(node, Serialisable):
        return
    if isinstance(getattr(node, "f", None), str):
        yield node
    for value in list(vars(node).values()):
        yield from _formula_holders(value, seen)


def _rename_refs(wb, old, new) -> int:
    """改名后把对旧表名的引用一起改掉（openpyxl 自己不改）：公式、定义的名称、图表、数据验证、条件格式、
    文档内的超链接、数据透视表的来源。"""
    def ref(name):
        plain = re.fullmatch(r"[A-Za-z_一-鿿][A-Za-z0-9_一-鿿]*", name)
        # Q1、R2C3 这样的表名不加引号会被当成单元格地址
        looks_like_cell = re.fullmatch(r"[A-Za-z]{1,3}\d+|[Rr]\d*[Cc]\d*", name)
        return f"{name}!" if plain and not looks_like_cell else "'" + name.replace("'", "''") + "'!"
    pattern = _sheet_ref_pattern(old)
    changed = 0

    def swap(text):
        nonlocal changed
        if not isinstance(text, str):
            return text
        new_text = pattern.sub(lambda _m: ref(new), text)
        changed += new_text != text
        return new_text

    names = list(wb.defined_names.values())
    for ws in wb.worksheets:
        names += list(ws.defined_names.values())
        for row in ws.iter_rows():
            for cell in row:
                value = cell.value
                if isinstance(value, str) and value.startswith("="):
                    new_value = swap(value)
                    if new_value != value:
                        cell.value = new_value
                elif isinstance(getattr(value, "text", None), str) and hasattr(value, "ref"):
                    value.text = swap(value.text)            # 数组公式
                link = cell.hyperlink
                if link is not None and link.location:
                    link.location = swap(link.location)
        for holder in _formula_holders([c for c in ws._charts], set()):
            holder.f = swap(holder.f)
        for chart in ws._charts:
            xlsx_keep.each_ref(chart, lambda f: pattern.sub(lambda _m: ref(new), f))
        xlsx_keep.each_ref(ws, lambda f: pattern.sub(lambda _m: ref(new), f))
        for rule in ws.data_validations.dataValidation:
            rule.formula1, rule.formula2 = swap(rule.formula1), swap(rule.formula2)
        for block in ws.conditional_formatting:
            for rule in block.rules:
                rule.formula = [swap(f) for f in rule.formula]
        for pivot in ws._pivots:
            source = getattr(getattr(pivot.cache, "cacheSource", None), "worksheetSource", None)
            if source is not None and (source.sheet or "").lower() == old.lower():
                source.sheet = new
                changed += 1
    for dn in names:
        dn.attr_text = swap(dn.attr_text)
    return changed


_REF_TEXT = re.compile(rb"<(?:\w+:)?(?:f|formula|formula1|formula2|definedName)(?: [^>]*)?>([^<]+)<")


def _stale_sheet_refs(data: bytes, names) -> list:
    """成品里还指着这些（已经不存在的）表名的公式引用：[(部件, 几处)]。"""
    from html import unescape                # openpyxl 可能把中文写成 &#25968; 这样的字符引用
    patterns = [_sheet_ref_pattern(n) for n in names]
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for part in z.namelist():
            if not part.endswith(".xml"):
                continue
            texts = [unescape(m.decode("utf-8", "replace")) for m in _REF_TEXT.findall(z.read(part))]
            n = sum(1 for t in texts if any(p.search(t) for p in patterns))
            if n:
                out.append((part, n))
    return out


def edit_xlsx(data: bytes, changes, ext: str = ".xlsx") -> tuple:
    """在原工作簿上按 changes 改。返回 (字节, 说明行)。会丢东西时抛 XlsxLossError（什么都不写）。"""
    from openpyxl.utils import range_boundaries
    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
    if not isinstance(changes, list) or not changes:
        raise DocError("changes 要是非空列表，每项一个改动，例：{\"op\": \"set\", \"sheet\": \"数据\", \"cell\": \"B3\", \"value\": 42}")
    losses, small = xlsx_keep.losses(data, _xlsx_bytes(_load_xlsx(data, ext)))
    if losses:
        lost = "；".join(f"{label}（{n} 个 → {m} 个）" for label, n, m in losses)
        raise XlsxLossError(
            f"没有修改：这个文件里有 openpyxl 保存时保不住的东西，改完保存会丢掉——{lost}。"
            "可以用 write_excel 另存一份新文件（原文件不动），或者请用户在 Excel / WPS 里手动改。")
    from . import sheet_ops
    wb = _load_xlsx(data, ext)
    summary, renamed, deleted = [], set(), set()
    for i, ch in enumerate(changes, 1):
        if not isinstance(ch, dict):
            raise DocError(f"第 {i} 个改动要写成对象，例：{{\"op\": \"set\", \"cell\": \"B3\", \"value\": 42}}")
        op = str(ch.get("op") or "set")
        if op == "set":
            ws = _find_sheet(wb, ch.get("sheet"))
            cell = str(ch.get("cell") or "")
            try:
                col_letter, row = coordinate_from_string(cell.upper())
            except Exception:
                raise DocError(f"第 {i} 个改动的 cell 写错了：{cell!r}（例：B3）")
            col = column_index_from_string(col_letter)
            if "rows" in ch:
                rows = ch["rows"]
                _write_rows(ws, rows, start_row=row, start_col=col)
                summary.append(f"{ws.title}!{cell.upper()} 起写入 {len(rows)} 行")
            elif "value" in ch:
                _put(ws.cell(row=row, column=col), ch["value"])
                summary.append(f"{ws.title}!{cell.upper()} = {ch['value']!r}")
            else:
                raise DocError(f"第 {i} 个改动（set）要给 value（一格）或 rows（从这格起写一块）")
        elif op == "append_rows":
            ws = _find_sheet(wb, ch.get("sheet"))
            rows = ch.get("rows") or []
            # 空表的 max_row 也是 1：看第 1 行有没有任何内容，只看 A1 会把 A1 空着的表头盖掉
            first_used = any(cell.value is not None for cell in ws[1])
            start = ws.max_row + 1 if (ws.max_row > 1 or first_used) else 1
            _write_rows(ws, rows, start_row=start)
            summary.append(f"{ws.title} 追加 {len(rows)} 行（第 {start}–{start + len(rows) - 1} 行）")
        elif op == "clear":
            ws = _find_sheet(wb, ch.get("sheet"))
            try:
                c1, r1, c2, r2 = range_boundaries(str(ch.get("range") or ""))
            except Exception:
                raise DocError(f"第 {i} 个改动（clear）的 range 写错了：{ch.get('range')!r}（例：A2:C10）")
            for r in range(r1 or 1, (r2 or ws.max_row) + 1):                 # 整列、整行的只到有内容的地方
                for c in range(c1 or 1, (c2 or ws.max_column) + 1):
                    cell = ws.cell(row=r, column=c)
                    if type(cell).__name__ != "MergedCell":
                        cell.value = None
            summary.append(f"{ws.title}!{ch['range']} 清空")
        elif op == "add_sheet":
            taken = {n.lower() for n in wb.sheetnames}
            ws = wb.create_sheet(_sheet_name(ch.get("name"), len(wb.sheetnames) + 1, taken))
            nrows, ncols = _fill_sheet(ws, ch)
            summary.append(f"新增工作表 {ws.title}（{nrows} 行 × {ncols} 列）")
        elif op == "delete_sheet":
            ws = _find_sheet(wb, ch.get("sheet") or ch.get("name"))
            if len(wb.sheetnames) == 1:
                raise DocError("不能删掉唯一的工作表")
            wb.remove(ws)
            deleted.add(ws.title)
            summary.append(f"删除工作表 {ws.title}")
        elif op == "rename_sheet":
            ws = _find_sheet(wb, ch.get("sheet"))
            old = ws.title
            taken = {n.lower() for n in wb.sheetnames if n != old}
            ws.title = _sheet_name(ch.get("new_name"), 0, taken)
            n = _rename_refs(wb, old, ws.title)
            renamed.add(old)
            summary.append(f"工作表 {old} 改名为 {ws.title}" + (f"（顺带改了 {n} 处公式 / 图表等的引用）" if n else ""))
        elif op in sheet_ops.OPS:
            try:
                summary += sheet_ops.run(wb, _find_sheet(wb, ch.get("sheet")), op, ch, ext)
            except DocError as e:
                raise DocError(f"第 {i} 个改动（{op}）做不了：{e}") from None
        else:
            raise DocError(f"第 {i} 个改动的 op 不认识：{op}。可以用 set、append_rows、clear、add_sheet、delete_sheet、rename_sheet、{'、'.join(sheet_ops.OPS)}")
    out = _xlsx_bytes(wb)
    gone = [n for n in renamed if n.lower() not in {t.lower() for t in wb.sheetnames}]
    stale = _stale_sheet_refs(out, gone) if gone else []
    if stale:
        summary.append("还有引用指着改名前的表名，没能改到，要在 Excel 里手动改："
                       + "、".join(f"{part}（{n} 处）" for part, n in stale))
    left = {t.lower() for t in wb.sheetnames}
    if stale := _stale_sheet_refs(out, names) if (names := [n for n in deleted if n.lower() not in left]) else []:
        summary.append("还有公式指着删掉的工作表，会显示 #REF!：" + "、".join(f"{part}（{n} 处）" for part, n in stale))
    return out, summary + small


# ══════════════════════════════════════
# Word
# ══════════════════════════════════════

_EAST_ASIA_FONT = "微软雅黑"
_LATIN_FONT = "Calibri"
_CODE_FONT = "Consolas"
# 正文 / 标题的字号与间距（磅）。python-docx 自带模板：正文 11 磅、段后 10 磅、1.15 倍行距，
# 一级标题才 14 磅、段前 24 磅——实测一份 4 页的简历生成出来 7 页，名字（一级标题）还偏小
# 纸张也要改：自带模板是美国 Letter 纸、左右边距 3.17cm（正文只有 15cm 宽）。同一份简历内容比原 PDF
# 还少两成，排出来却是 7 页对 4 页（实测）。改成中文文档常用的 A4、边距 2cm、五号字、单倍行距
_BODY_PT = 10.5
_LINE_SPACING = 1.0
_PAGE_CM = (21.0, 29.7)
_MARGIN_CM = 2.0
_HEADINGS = {1: (20, 12, 6), 2: (14, 12, 4), 3: (12, 8, 2)}    # 级别: (字号, 段前, 段后)


def _set_fonts(rpr, *, latin=_LATIN_FONT, east_asia=_EAST_ASIA_FONT):
    """rFonts 写成明确的字体，并去掉主题字体属性——同一个 rFonts 上 asciiTheme 比 ascii 优先，
    自带模板的正文主题字体是 Cambria（衬线），留着它英文数字就是衬线体，和中文的雅黑不搭（实测）。"""
    from docx.oxml.ns import qn
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.insert(0, fonts)
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        fonts.attrib.pop(qn(attr), None)
    fonts.set(qn("w:ascii"), latin)
    fonts.set(qn("w:hAnsi"), latin)
    fonts.set(qn("w:eastAsia"), east_asia)


def _set_east_asia(style_or_run_element, font=_EAST_ASIA_FONT):
    _set_fonts(style_or_run_element.get_or_add_rPr(), east_asia=font)


def _docx_setup(doc):
    from docx.oxml.ns import qn
    from docx.shared import Pt
    defaults = doc.styles.element.find(qn("w:docDefaults"))
    if defaults is not None:
        rpr = defaults.find(qn("w:rPrDefault") + "/" + qn("w:rPr"))
        if rpr is not None:
            _set_fonts(rpr)
    for name in ["Normal"] + [f"Heading {n}" for n in range(1, 10)] + ["Title"]:
        try:
            _set_east_asia(doc.styles[name].element)
        except KeyError:
            pass
    normal = doc.styles["Normal"]
    normal.font.size = Pt(_BODY_PT)
    normal.paragraph_format.space_after = Pt(4)
    normal.paragraph_format.line_spacing = _LINE_SPACING
    from docx.shared import Cm
    for section in doc.sections:
        section.page_width, section.page_height = Cm(_PAGE_CM[0]), Cm(_PAGE_CM[1])
        section.left_margin = section.right_margin = Cm(_MARGIN_CM)
        section.top_margin = section.bottom_margin = Cm(_MARGIN_CM)
    for level, (size, before, after) in _HEADINGS.items():
        try:
            style = doc.styles[f"Heading {level}"]
        except KeyError:
            continue
        style.font.size = Pt(size)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
    for name in ("List Bullet", "List Bullet 2", "List Bullet 3"):
        try:
            doc.styles[name].paragraph_format.space_after = Pt(2)
        except KeyError:
            pass


def _add_hyperlink(paragraph, url, text, fmt):
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    rpr.append(color)
    rpr.append(underline)
    if fmt.get("b"):
        rpr.append(OxmlElement("w:b"))
    if fmt.get("i"):
        rpr.append(OxmlElement("w:i"))
    run.append(rpr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def _docx_runs(paragraph, runs):
    from docx.shared import Pt
    for text, fmt in runs:
        if fmt.get("link") and re.match(r"https?://|mailto:", fmt["link"]):
            _add_hyperlink(paragraph, fmt["link"], text, fmt)
            continue
        parts = text.split("\n")
        for j, part in enumerate(parts):
            run = paragraph.add_run(part)
            run.bold = bool(fmt.get("b")) or None
            run.italic = bool(fmt.get("i")) or None
            if fmt.get("code"):
                run.font.name = _CODE_FONT
                run.font.size = Pt(9.5)
            if j < len(parts) - 1:
                run.add_break()


def _style_or_none(doc, name):
    try:
        return doc.styles[name]
    except KeyError:
        return None


def _shade(paragraph, fill="F3F3F3"):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    ppr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    ppr.append(shd)


class _Like:
    """照着写的样子：模板正文里最常见的那种段落（首行缩进、字体多半是直接设的，不在样式里）、第一个表格。"""

    def __init__(self, doc):
        from docx.oxml.ns import qn
        seen = {}
        for p in doc.element.body.iterchildren(qn("w:p")):
            text, ppr = re.sub(r"\{\{.*?\}\}", "", "".join(t.text or "" for t in p.iter(qn("w:t")))), p.find(qn("w:pPr"))
            style = ppr.find(qn("w:pStyle")) if ppr is not None else None
            name = doc.styles.element.find(f"{qn('w:style')}[@{qn('w:styleId')}='{style.get(qn('w:val'))}']/{qn('w:name')}") if style is not None else None
            name = (name.get(qn("w:val")) if name is not None else "").lower()
            if len(text.strip()) < 15 or re.match(r"heading|title|toc|标题|目录|caption|题注|list|header|footer", name) or ppr is not None and ppr.find(qn("w:numPr")) is not None:
                continue
            run = next((r for r in p.iter(qn("w:r")) if r.find(qn("w:t")) is not None), None)
            ppr, rpr = self._copy(ppr, ("w:sectPr", "w:rPr")), self._copy(run.find(qn("w:rPr")) if run is not None else None, ())
            key = tuple("" if el is None else _xml(el) for el in (ppr, rpr))
            count, _first = seen.get(key, (0, None))
            seen[key] = count + len(text), (ppr, rpr)
        self.para, self.run = max(seen.values(), key=lambda v: v[0])[1] if seen else (None, None)
        table = doc.element.body.find(qn("w:tbl"))
        self.table = self._copy(table.find(qn("w:tblPr")), ("w:tblW", "w:tblpPr")) if table is not None else None

    @staticmethod
    def _copy(el, without):
        from copy import deepcopy

        from docx.oxml.ns import qn
        if el is None:
            return None
        el = deepcopy(el)
        for tag in without:
            for child in el.findall(qn(tag)):
                el.remove(child)
        return el

    def dress(self, paragraph) -> None:
        from copy import deepcopy
        if self.para is not None:
            old = paragraph._p.pPr
            if old is not None:
                paragraph._p.remove(old)
            paragraph._p.insert(0, deepcopy(self.para))
        self.dress_runs(paragraph)

    def dress_runs(self, paragraph) -> None:
        """字体、字号跟着模板；这几个字自己的粗体、链接颜色留着。"""
        from copy import deepcopy

        from docx.oxml.ns import qn
        for r in paragraph._p.iter(qn("w:r")) if self.run is not None else ():
            mine, new = r.find(qn("w:rPr")), deepcopy(self.run)
            for child in list(mine) if mine is not None else ():
                for same in new.findall(child.tag):
                    new.remove(same)
            fresh = r.makeelement(qn("w:rPr"), {})
            order = [qn(f"w:{t}") for t in _RPR_ORDER]
            for child in sorted([*new, *(mine if mine is not None else ())], key=lambda c: order.index(c.tag) if c.tag in order else len(order)):
                fresh.append(child)
            if mine is not None:
                r.remove(mine)
            r.insert(0, fresh)


# rPr 里各项的先后是规定死的，乱了 Word 会说文件损坏
_RPR_ORDER = ("rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow", "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing", "w", "kern",
              "position", "sz", "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "em", "lang", "eastAsianLayout", "specVanish", "oMath")


def _xml(el) -> bytes:
    from lxml import etree
    return etree.tostring(el, method="c14n")


def _docx_add_blocks(doc, blocks, resolve_image, warnings_out, like=None) -> list:
    """把块加到文档末尾。返回新加的 body 子元素（插入到别处时按序挪过去）。like：照着写的样子（_Like）。"""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt
    body = doc.element.body
    # python-docx 把新段落插在末尾的 sectPr（节属性）前面：新加的就是「原来的最后一个内容元素之后、
    # sectPr 之前」这一截。按位置取，不按 id()——lxml 的元素代理对象随取随建，id 会被复用
    has_sect = len(body) and body[-1].tag.endswith("}sectPr")
    start = len(body) - (1 if has_sect else 0)
    for block in blocks:
        kind = block["type"]
        if kind == "heading":
            level = min(max(block["level"], 1), 9)
            try:
                p = doc.add_heading("", level)
            except KeyError:
                p = doc.add_paragraph()
                for run_text, _fmt in block["runs"]:
                    r = p.add_run(run_text)
                    r.bold = True
                    r.font.size = Pt(max(18 - 2 * level, 11))
                continue
            _docx_runs(p, block["runs"])
        elif kind == "para":
            p = doc.add_paragraph()
            _docx_runs(p, block["runs"])
            if like is not None:
                like.dress(p)
        elif kind == "list":
            for item in block["items"]:
                level = min(item["level"], 2)
                if item["ordered"]:
                    p = doc.add_paragraph()
                    p.paragraph_format.left_indent = Cm(0.75 * (level + 1))
                    p.paragraph_format.first_line_indent = Cm(-0.6)
                    p.paragraph_format.space_after = Pt(2)
                    p.add_run(f"{item['number']}. ")
                else:
                    name = "List Bullet" + (f" {level + 1}" if level else "")
                    style = _style_or_none(doc, name)
                    p = doc.add_paragraph(style=style) if style is not None else doc.add_paragraph()
                    if style is None:
                        p.paragraph_format.left_indent = Cm(0.75 * (level + 1))
                        p.add_run("• ")
                _docx_runs(p, item["runs"])
                if like is not None:
                    like.dress_runs(p)
        elif kind == "table":
            rows = block["rows"]
            table = doc.add_table(rows=len(rows), cols=len(rows[0]))
            style = _style_or_none(doc, "Table Grid")
            if style is not None:
                table.style = style
            if like is not None and like.table is not None:
                table._tbl.replace(table._tbl.tblPr, like._copy(like.table, ()))
            for r, row in enumerate(rows):
                for c, runs in enumerate(row):
                    cell_p = table.cell(r, c).paragraphs[0]
                    cell_p.paragraph_format.space_after = Pt(0)
                    if r == 0 and block["header"]:
                        runs = [(t, dict(f, b=True)) for t, f in runs]
                    _docx_runs(cell_p, runs)
        elif kind == "code":
            p = doc.add_paragraph()
            _shade(p)
            lines = block["text"].split("\n")
            for j, line in enumerate(lines):
                run = p.add_run(line)
                run.font.name = _CODE_FONT
                run.font.size = Pt(9.5)
                if j < len(lines) - 1:
                    run.add_break()
        elif kind == "quote":
            style = _style_or_none(doc, "Quote")
            p = doc.add_paragraph(style=style) if style is not None else doc.add_paragraph()
            run = p.add_run(block["text"])
            if style is None:
                run.italic = True
                p.paragraph_format.left_indent = Cm(1)
        elif kind == "image":
            path = resolve_image(block["src"])
            if path and os.path.isfile(path):
                try:
                    doc.add_picture(path)
                    pic_p = doc.paragraphs[-1]
                    pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    shape = doc.inline_shapes[-1]
                    section = doc.sections[-1]
                    max_w = section.page_width - section.left_margin - section.right_margin
                    if shape.width > max_w:
                        shape.height = int(shape.height * max_w / shape.width)
                        shape.width = max_w
                    continue
                except Exception as e:
                    warnings_out.append(f"图片 {block['src']} 插不进去（{e}）")
            else:
                warnings_out.append(f"图片 {block['src']} 找不到，留了一行文字占位")
            doc.add_paragraph(f"[图：{block['alt'] or block['src']}]")
        elif kind == "break":
            doc.add_page_break()
    end = len(body) - (1 if has_sect else 0)
    return list(body)[start:end]


BODY_MARK = "{{正文}}"


def _say_unfilled(data: bytes, ext: str, notes: list) -> None:
    """模板的页眉、封面里还留着的 {{字段}}。"""
    from .doc_template import Template
    if left := list(dict.fromkeys(name for name, _star in Template(data, ext).names())):
        notes.append(f"还有没填的字段：{'、'.join(left)}（在页眉、封面这些从模板带来的地方），用 edit_document 的 replace 或 fill_template 填上")


def build_docx(md: str, resolve_image, template: bytes | None = None) -> tuple:
    """template：照哪个 Word 的版面写。页眉页脚、纸张、样式都用它的；它有一段 {{正文}} 就写在那里，没有就把原来的正文清掉再写。"""
    import docx
    warnings_out = []
    blocks = md_blocks(md)
    if not blocks:
        raise DocError("content 是空的")
    if template is None:
        doc = docx.Document()
        _docx_setup(doc)
        _docx_add_blocks(doc, blocks, resolve_image, warnings_out)
    else:
        from docx.oxml.ns import qn

        from .doc_template import as_document
        try:
            doc = docx.Document(io.BytesIO(as_document(template)))
        except Exception as e:
            raise DocError(f"打不开模板（{type(e).__name__}: {e}）")
        body, like = doc.element.body, _Like(doc)
        mark = next((p for p in body.iterchildren(qn("w:p")) if "".join(t.text or "" for t in p.iter(qn("w:t"))).strip() == BODY_MARK), None)
        if mark is None:
            old = [el for el in body if el.tag != qn("w:sectPr")]
            had = sum(1 for el in old if "".join(t.text or "" for t in el.iter(qn("w:t"))).strip())
            for el in old:
                body.remove(el)
            if had:
                warnings_out.append(f"模板原来的正文（{had} 段）没有带过来；要保留封面之类的，在模板里要写正文的地方单独放一段 {BODY_MARK}")
        added = _docx_add_blocks(doc, blocks, resolve_image, warnings_out, like)
        if mark is not None:
            for el in added:
                mark.addprevious(el)
            body.remove(mark)
        buf = io.BytesIO()
        doc.save(buf)
        _say_unfilled(buf.getvalue(), ".docx", warnings_out)
        return buf.getvalue(), warnings_out
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), warnings_out


# ── 跨 run 替换文字（Word 和 PPT 共用：Word 的 w:t、PPT 的 a:t）──

def _paragraph_texts(p_el, t_tag):
    return [t for t in p_el.iter(t_tag)]


def _count_in(p_el, t_tag, find) -> int:
    return "".join(t.text or "" for t in _paragraph_texts(p_el, t_tag)).count(find)


def _replace_in(p_el, t_tag, find, repl) -> int:
    """一个段落里把 find 换成 repl（可能跨好几个 run）。替换后的字沿用匹配开头那个 run 的格式。"""
    ts = _paragraph_texts(p_el, t_tag)
    texts = [t.text or "" for t in ts]
    full = "".join(texts)
    hits = [m.start() for m in re.finditer(re.escape(find), full)]
    if not hits:
        return 0
    bounds, pos = [], 0
    for s in texts:
        bounds.append((pos, pos + len(s)))
        pos += len(s)

    def locate(offset, end=False):
        for k, (a, b) in enumerate(bounds):
            if (a <= offset < b) or (end and a < offset <= b):
                return k, offset - a
        return len(bounds) - 1, len(texts[-1])

    for start in reversed(hits):
        stop = start + len(find)
        k1, o1 = locate(start)
        k2, o2 = locate(stop, end=True)
        if k1 == k2:
            texts[k1] = texts[k1][:o1] + repl + texts[k1][o2:]
        else:
            texts[k1] = texts[k1][:o1] + repl
            for k in range(k1 + 1, k2):
                texts[k] = ""
            texts[k2] = texts[k2][o2:]
    for t, s in zip(ts, texts):
        if t.text != s:
            t.text = s
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return len(hits)


def _replace_everywhere(paragraph_elements, t_tag, find, repl, replace_all, where) -> int:
    if not find:
        raise DocError("replace 要给 find（要找的原文）")
    total = sum(_count_in(p, t_tag, find) for p in paragraph_elements)
    if total == 0:
        raise DocError(f"{where}里没找到「{find}」（只在同一段落里找；文字被拆到两个段落就找不到）")
    if total > 1 and not replace_all:
        raise DocError(f"「{find}」在{where}里出现了 {total} 次：全部替换加 \"all\": true，只换一处就把 find 写长一点")
    for p in paragraph_elements:
        _replace_in(p, t_tag, find, repl)
    return total


def _docx_all_paragraphs(doc):
    from docx.oxml.ns import qn
    els = list(doc.element.body.iter(qn("w:p")))
    for rel in doc.part.rels.values():
        if rel.is_external:
            continue
        if rel.reltype.endswith(("/header", "/footer", "/footnotes", "/endnotes")):
            els.extend(rel.target_part.element.iter(qn("w:p")))
    return els


def _docx_anchor(doc, anchor, allow_many=False):
    from docx.oxml.ns import qn
    if not anchor:
        raise DocError("要给 anchor（目标段落里的一段原文）")
    hits = [p for p in doc.element.body.iterchildren(qn("w:p"))
            if anchor in "".join(t.text or "" for t in p.iter(qn("w:t")))]
    if not hits:
        raise DocError(f"正文里没找到含「{anchor}」的段落（表格里的段落不算锚点）")
    if len(hits) > 1 and not allow_many:
        raise DocError(f"含「{anchor}」的段落有 {len(hits)} 个，把 anchor 写长一点，让它只对上一个")
    return hits


def _docx_fill_cell(doc, label, text, side, table_no) -> str:
    """表单里「姓名｜（空）」这样的：找到写着 label 的格子，往它右边（或下面）那格写字。"""
    from docx.oxml.ns import qn

    def words(tc):
        return "".join(t.text or "" for p in tc.findall(qn("w:p")) for t in p.iter(qn("w:t")))

    def plain(s):
        return re.sub(r"[\s:：*＊]", "", s)

    def spans(tr):
        """[(从第几列起, 格子)]：横着合并的占好几列。"""
        out, at = [], 0
        for tc in tr.findall(qn("w:tc")):
            out.append((at, tc))
            span = tc.find(f"{qn('w:tcPr')}/{qn('w:gridSpan')}")
            at += int(span.get(qn("w:val"))) if span is not None else 1
        return out
    if not plain(label) or side not in ("right", "below"):
        raise DocError('fill_cell 要给 label（旁边那格里的字，如 "姓名"）、text，side 是 right（默认，填右边那格）或 below（填下面那格）')
    tables = list(doc.element.body.iter(qn("w:tbl")))
    hits = []
    for n, table in enumerate(tables, 1):
        rows = table.findall(qn("w:tr"))
        for r, tr in enumerate(rows):
            cells = spans(tr)
            for k, (at, tc) in enumerate(cells):
                if plain(words(tc)) == plain(label) and table_no in (None, n):
                    target = (cells[k + 1][1] if k + 1 < len(cells) else None) if side == "right" else next((c for a, c in spans(rows[r + 1]) if a == at), None) if r + 1 < len(rows) else None
                    hits.append((n, r + 1, target))
    where = "右边" if side == "right" else "下面"
    if not hits:
        raise DocError(f"表格里没有写着「{label}」的格子")
    if len(hits) > 1:
        raise DocError(f"写着「{label}」的格子有 {len(hits)} 个（第 {'、'.join(str(n) for n, _r, _t in hits)} 个表格），用 table 说是第几个表格" if len({h[0] for h in hits}) > 1 else f"第 {hits[0][0]} 个表格里写着「{label}」的格子有 {len(hits)} 个，分不清是哪个")
    n, r, target = hits[0]
    if target is None:
        raise DocError(f"「{label}」{where}没有格子了")
    old = words(target)
    paragraphs = target.findall(qn("w:p"))
    p = paragraphs[0]
    for extra in paragraphs[1:]:
        target.remove(extra)
    run = next((x for x in p.iter(qn("w:r"))), None)
    look = run.find(qn("w:rPr")) if run is not None else p.find(f"{qn('w:pPr')}/{qn('w:rPr')}")
    for child in [c for c in p if c.tag != qn("w:pPr")]:
        p.remove(child)
    from docx.text.paragraph import Paragraph
    new = Paragraph(p, None).add_run(text)
    if look is not None:
        fresh = _Like._copy(look, ("w:ins", "w:del", "w:moveFrom", "w:moveTo", "w:rPrChange"))
        fresh.tag = qn("w:rPr")
        if new._r.rPr is not None:
            new._r.remove(new._r.rPr)
        new._r.insert(0, fresh)
    return f"第 {n} 个表格「{label}」{where}那格填上「{text}」" + (f"（原来是「{old}」）" if old.strip() else "")


def edit_docx(data: bytes, changes, resolve_image) -> tuple:
    import docx
    from docx.oxml.ns import qn
    if not isinstance(changes, list) or not changes:
        raise DocError("changes 要是非空列表，例：[{\"op\": \"replace\", \"find\": \"旧\", \"with\": \"新\"}]")
    try:
        doc = docx.Document(io.BytesIO(data))
    except Exception as e:
        raise DocError(f"打不开这个 Word 文件（{type(e).__name__}: {e}）")
    summary, warnings_out = [], []
    t_tag = qn("w:t")
    for i, ch in enumerate(changes, 1):
        if not isinstance(ch, dict):
            raise DocError(f"第 {i} 个改动要写成对象")
        op = str(ch.get("op") or "")
        if op == "replace":
            n = _replace_everywhere(_docx_all_paragraphs(doc), t_tag, str(ch.get("find") or ""),
                                    str(ch.get("with", "")), bool(ch.get("all")), "文档")
            summary.append(f"替换「{ch['find']}」→「{ch.get('with', '')}」{n} 处")
        elif op in ("insert_after", "insert_before"):
            anchor_el = _docx_anchor(doc, str(ch.get("anchor") or ""))[0]
            blocks = md_blocks(str(ch.get("content") or ""))
            if not blocks:
                raise DocError(f"第 {i} 个改动（{op}）的 content 是空的")
            added = _docx_add_blocks(doc, blocks, resolve_image, warnings_out)
            target = anchor_el
            for el in added:
                if op == "insert_after":
                    target.addnext(el)
                    target = el
                else:
                    anchor_el.addprevious(el)
            summary.append(f"在含「{ch['anchor']}」的段落{'后' if op == 'insert_after' else '前'}插入 {len(blocks)} 块内容")
        elif op == "delete":
            hits = _docx_anchor(doc, str(ch.get("anchor") or ""), allow_many=bool(ch.get("all")))
            for p in hits:
                p.getparent().remove(p)
            summary.append(f"删除含「{ch['anchor']}」的段落 {len(hits)} 个")
        elif op == "fill_cell":
            summary.append(_docx_fill_cell(doc, str(ch.get("label") or ""), str(ch.get("text") or ""), str(ch.get("side") or "right"), ch.get("table")))
        elif op == "append":
            blocks = md_blocks(str(ch.get("content") or ""))
            if not blocks:
                raise DocError(f"第 {i} 个改动（append）的 content 是空的")
            _docx_add_blocks(doc, blocks, resolve_image, warnings_out)
            summary.append(f"末尾追加 {len(blocks)} 块内容")
        else:
            raise DocError(f"Word 不支持的 op：{op}。可以用 replace、insert_after、insert_before、delete、append、fill_cell")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), summary + warnings_out


# ══════════════════════════════════════
# PPT
# ══════════════════════════════════════

_LAYOUT_NAMES = {
    "title": ("Title Slide", "标题幻灯片"),
    "content": ("Title and Content", "标题和内容"),
    "title_only": ("Title Only", "仅标题"),
}


def _layout(prs, kind):
    from pptx.enum.shapes import PP_PLACEHOLDER
    for layout in prs.slide_layouts:
        if layout.name in _LAYOUT_NAMES[kind]:
            return layout
    for layout in prs.slide_layouts:              # 自定义模板：按占位符的组成认
        types = [ph.placeholder_format.type for ph in layout.placeholders]
        has_title = any(t in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE) for t in types)
        has_body = any(t in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT) for t in types)
        if kind == "title" and PP_PLACEHOLDER.CENTER_TITLE in types:
            return layout
        if kind == "content" and has_title and has_body:
            return layout
        if kind == "title_only" and has_title and not has_body:
            return layout
    return prs.slide_layouts[0]


def _body_placeholder(slide):
    from pptx.enum.shapes import PP_PLACEHOLDER
    for ph in slide.placeholders:
        if ph.placeholder_format.type in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE):
            return ph
    return None


def _pptx_runs(paragraph, runs, size=None):
    from pptx.util import Pt
    for text, fmt in runs:
        run = paragraph.add_run()
        run.text = text.replace("\n", "\v")
        if fmt.get("b"):
            run.font.bold = True
        if fmt.get("i"):
            run.font.italic = True
        if fmt.get("code"):
            run.font.name = _CODE_FONT
        if fmt.get("link") and re.match(r"https?://|mailto:", fmt["link"]):
            run.hyperlink.address = fmt["link"]
        if size:
            run.font.size = Pt(size)


def _no_bullet(paragraph):
    from pptx.oxml.ns import qn
    ppr = paragraph._p.get_or_add_pPr()
    for tag in ("a:buNone", "a:buChar", "a:buAutoNum"):
        for el in ppr.findall(qn(tag)):
            ppr.remove(el)
    el = ppr.makeelement(qn("a:buNone"), {})
    later = [c for c in ppr if c.tag in (qn("a:tabLst"), qn("a:defRPr"), qn("a:extLst"))]
    if later:                                   # 架构要求的顺序：项目符号设置在 tabLst / defRPr / extLst 前面
        later[0].addprevious(el)
    else:
        ppr.append(el)


def _fill_text_frame(tf, blocks, size=None):
    first = True

    def para():
        nonlocal first
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        return p
    for block in blocks:
        if block["type"] in ("para", "heading"):
            p = para()
            runs = block["runs"] if block["type"] == "para" else [(t, dict(f, b=True)) for t, f in block["runs"]]
            _pptx_runs(p, runs, size)
        elif block["type"] == "list":
            for item in block["items"]:
                p = para()
                p.level = min(item["level"], 4)
                runs = ([(f"{item['number']}. ", {})] if item["ordered"] else []) + item["runs"]
                _pptx_runs(p, runs, size)
                if item["ordered"]:
                    _no_bullet(p)           # 编号自己写了：占位符默认的项目符号去掉，不然是「• 1.」
        elif block["type"] == "code":
            for line in block["text"].split("\n"):
                p = para()
                _pptx_runs(p, [(line, {"code": True})], size or 14)
        elif block["type"] == "quote":
            p = para()
            _pptx_runs(p, [(block["text"], {"i": True})], size)
    if first:
        tf.paragraphs[0].text = ""
    try:
        from pptx.enum.text import MSO_AUTO_SIZE
        tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
        tf.word_wrap = True
    except Exception:
        pass


def _pptx_add_slide(prs, md, resolve_image, warnings_out, *, first_slide=False):
    from pptx.util import Pt
    blocks = md_blocks(md)
    title_block = next((b for b in blocks if b["type"] == "heading"), None)
    rest = [b for b in blocks if b is not title_block]
    notes = [b["text"] for b in rest if b["type"] == "quote"]
    rest = [b for b in rest if b["type"] not in ("quote", "break")]
    title = runs_text(title_block["runs"]) if title_block else ""
    visual = [b for b in rest if b["type"] in ("table", "image")]
    text_blocks = [b for b in rest if b["type"] not in ("table", "image")]
    is_cover = (first_slide and title_block is not None and title_block["level"] == 1 and not visual
                and len(text_blocks) <= 1 and all(b["type"] == "para" for b in text_blocks))
    if is_cover:
        slide = prs.slides.add_slide(_layout(prs, "title"))
        if slide.shapes.title is not None:
            slide.shapes.title.text = title
        sub = _body_placeholder(slide)
        if sub is not None:
            if text_blocks:
                _fill_text_frame(sub.text_frame, text_blocks)
            else:
                sub.element.getparent().remove(sub.element)
    elif not visual:
        slide = prs.slides.add_slide(_layout(prs, "content"))
        if slide.shapes.title is not None:
            slide.shapes.title.text = title
        body = _body_placeholder(slide)
        if body is not None:
            if text_blocks:
                _fill_text_frame(body.text_frame, text_blocks)
            else:
                body.element.getparent().remove(body.element)
    else:
        slide = prs.slides.add_slide(_layout(prs, "title_only"))
        if slide.shapes.title is not None:
            slide.shapes.title.text = title
        sw, sh = prs.slide_width, prs.slide_height
        margin = int(sw * 0.06)
        top = int(sh * 0.22) if title else margin
        width = sw - 2 * margin
        if text_blocks:
            box_h = int(sh * 0.16)
            box = slide.shapes.add_textbox(margin, top, width, box_h)
            _fill_text_frame(box.text_frame, text_blocks, size=16)
            top += box_h + int(sh * 0.02)
        avail = sh - top - margin
        each = int(avail / len(visual))
        for block in visual:
            if block["type"] == "table":
                rows = block["rows"]
                row_h = min(int(each / max(len(rows), 1)), Pt(34))
                shape = slide.shapes.add_table(len(rows), len(rows[0]), margin, top, width, row_h * len(rows))
                table = shape.table
                size = 14 if len(rows) <= 8 else 11
                for r, row in enumerate(rows):
                    for c, runs in enumerate(row):
                        cell_tf = table.cell(r, c).text_frame
                        cell_tf.paragraphs[0].text = ""
                        _pptx_runs(cell_tf.paragraphs[0], runs, size)
                top += row_h * len(rows) + int(sh * 0.02)
            else:
                path = resolve_image(block["src"])
                if not (path and os.path.isfile(path)):
                    warnings_out.append(f"图片 {block['src']} 找不到，这一页没放")
                    continue
                try:
                    from PIL import Image
                    with Image.open(path) as im:
                        iw, ih = im.size
                    scale = min(width / iw, each / ih)
                    w, h = int(iw * scale), int(ih * scale)
                    slide.shapes.add_picture(path, margin + (width - w) // 2, top, w, h)
                    top += h + int(sh * 0.02)
                except Exception as e:
                    warnings_out.append(f"图片 {block['src']} 插不进去（{e}）")
    if notes:
        slide.notes_slide.notes_text_frame.text = "\n".join(notes)
    return slide


def _new_presentation():
    import pptx
    from pptx.util import Inches
    prs = pptx.Presentation()
    old_w = prs.slide_width
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    # 自带模板是 4:3：只改页面尺寸的话，母版和各版式里的占位符还按 4:3 摆，标题只占左边四分之三、
    # 看着偏左（实测）。按宽度比例把母版和版式上的占位符横向拉开
    ratio = prs.slide_width / old_w
    # 先版式后母版：版式里没写位置的占位符读的是母版的值，母版先拉开的话版式会被拉两遍
    for holder in list(prs.slide_layouts) + [prs.slide_master]:
        for shape in holder.placeholders:
            # 四个值先都读出来再一起写：版式里没写位置的占位符，单设 left / width 会新建一个
            # 只有这两项的位置，top / height 变成 0——PowerPoint 里标题被挤到最上面切掉一半（实测）
            left, top, width, height = shape.left, shape.top, shape.width, shape.height
            if None in (left, top, width, height):
                continue
            shape.left, shape.top = int(left * ratio), top
            shape.width, shape.height = int(width * ratio), height
    return prs


def build_pptx(md: str, resolve_image, template: bytes | None = None) -> tuple:
    """template：用哪个 PPT 的母版和版式。它原来的幻灯片不带过来。"""
    chunks = split_slides(md)
    if not chunks:
        raise DocError("content 是空的")
    warnings_out = []
    if template is None:
        prs = _new_presentation()
    else:
        import pptx

        from .doc_template import as_document
        try:
            prs = pptx.Presentation(io.BytesIO(as_document(template)))
        except Exception as e:
            raise DocError(f"打不开模板（{type(e).__name__}: {e}）")
        if had := len(prs.slides):
            _drop_slides(prs)
            warnings_out.append(f"模板原来的 {had} 页幻灯片没有带过来，只用了它的母版和版式")
    for i, chunk in enumerate(chunks):
        slide = _pptx_add_slide(prs, chunk, resolve_image, warnings_out, first_slide=(i == 0))
        if template is not None:                         # 公司版式里常有好几个占位符，没用上的会留下「单击此处添加文本」
            for ph in list(slide.placeholders):
                if ph.has_text_frame and not ph.text_frame.text.strip():
                    ph.element.getparent().remove(ph.element)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), [f"共 {len(chunks)} 页"] + warnings_out


def _slide_ids(prs):
    return prs.slides._sldIdLst


def _renumber(prs):
    """按当前顺序把幻灯片部件重新编号成 slide1..N。python-pptx 新加的页按「页数 + 1」起名，
    只在第一次取 prs.slides 时编号一次：删过页再加页，新页会和留下的某页同名，保存时互相覆盖。"""
    prs.part.rename_slide_parts([s.rId for s in _slide_ids(prs)])


def _move_slide(prs, old_index, new_index):
    ids = _slide_ids(prs)
    el = ids[old_index]
    ids.remove(el)
    ids.insert(new_index, el)
    _renumber(prs)


def _delete_slide(prs, index):
    ids = _slide_ids(prs)
    el = ids[index]
    prs.part.drop_rel(el.rId)
    ids.remove(el)
    _renumber(prs)


def _drop_slides(prs) -> None:
    """只留母版和版式。幻灯片分的节也去掉：节里记着页的编号，页没了会对不上。"""
    for _ in range(len(prs.slides)):
        _delete_slide(prs, 0)
    for ext in [e for e in prs.element.iter() if isinstance(e.tag, str) and e.tag.endswith("}ext") and any(c.tag.endswith("}sectionLst") for c in e)]:
        ext.getparent().remove(ext)


def _slide_no(prs, value, what, allow_end=False):
    count = len(prs.slides)
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise DocError(f"{what} 要写页码（第几页，从 1 数）")
    low = 0 if allow_end else 1
    if not (low <= n <= count):
        raise DocError(f"{what} = {n} 超出范围：现在一共 {count} 页")
    return n


def _pptx_all_paragraphs(prs):
    from pptx.oxml.ns import qn
    els = []
    for slide in prs.slides:
        els.extend(slide.element.iter(qn("a:p")))
        if slide.has_notes_slide:
            els.extend(slide.notes_slide.element.iter(qn("a:p")))
    return els


def edit_pptx(data: bytes, changes, resolve_image) -> tuple:
    import pptx
    from pptx.oxml.ns import qn
    if not isinstance(changes, list) or not changes:
        raise DocError("changes 要是非空列表，例：[{\"op\": \"replace\", \"find\": \"旧\", \"with\": \"新\"}]")
    try:
        prs = pptx.Presentation(io.BytesIO(data))
    except Exception as e:
        raise DocError(f"打不开这个 PPT 文件（{type(e).__name__}: {e}）")
    summary, warnings_out = [], []
    for i, ch in enumerate(changes, 1):
        if not isinstance(ch, dict):
            raise DocError(f"第 {i} 个改动要写成对象")
        op = str(ch.get("op") or "")
        if op == "replace":
            n = _replace_everywhere(_pptx_all_paragraphs(prs), qn("a:t"), str(ch.get("find") or ""),
                                    str(ch.get("with", "")), bool(ch.get("all")), "幻灯片")
            summary.append(f"替换「{ch['find']}」→「{ch.get('with', '')}」{n} 处")
        elif op == "add_slide":
            after = _slide_no(prs, ch.get("after", len(prs.slides)), "after", allow_end=True)
            content = str(ch.get("content") or "")
            if not content.strip():
                raise DocError(f"第 {i} 个改动（add_slide）的 content 是空的")
            _pptx_add_slide(prs, content, resolve_image, warnings_out)
            _move_slide(prs, len(prs.slides) - 1, after)
            summary.append(f"在第 {after} 页后加了一页（现在是第 {after + 1} 页）")
        elif op == "delete_slide":
            n = _slide_no(prs, ch.get("slide"), "slide")
            if len(prs.slides) == 1:
                raise DocError("不能删掉唯一的一页")
            _delete_slide(prs, n - 1)
            summary.append(f"删除第 {n} 页")
        elif op == "set_slide":
            n = _slide_no(prs, ch.get("slide"), "slide")
            content = str(ch.get("content") or "")
            if not content.strip():
                raise DocError(f"第 {i} 个改动（set_slide）的 content 是空的")
            _pptx_add_slide(prs, content, resolve_image, warnings_out)
            _move_slide(prs, len(prs.slides) - 1, n - 1)
            _delete_slide(prs, n)
            summary.append(f"重写第 {n} 页")
        elif op == "move_slide":
            n = _slide_no(prs, ch.get("slide"), "slide")
            to = _slide_no(prs, ch.get("to"), "to")
            _move_slide(prs, n - 1, to - 1)
            summary.append(f"第 {n} 页挪到第 {to} 页")
        else:
            raise DocError(f"PPT 不支持的 op：{op}。可以用 replace、add_slide、delete_slide、set_slide、move_slide")
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), summary + warnings_out


# ══════════════════════════════════════
# PDF
# ══════════════════════════════════════


# ══════════════════════════════════════
# 预览：字节 → 文字（复用 read_file 的读取器）
# ══════════════════════════════════════

PREVIEW_MAX_LINES = 2000


def render_text(data: bytes, ext: str) -> str:
    """文件字节 → read_file 看到的那份文字（确认卡和 git_diff 用）。读不了时给一句说明。"""
    import tempfile
    from . import doc_formats
    if not data:
        return ""
    fd, tmp = tempfile.mkstemp(suffix=ext)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        lines, note = doc_formats.read_document(tmp, ext)
    except Exception as e:
        return f"（{len(data)} 字节，转成文字失败：{e}）"
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    if note:
        return f"（{len(data)} 字节）{note}"
    lines = [str(line).rstrip("\n") for line in (lines or [])]
    if len(lines) > PREVIEW_MAX_LINES:
        rest = len(lines) - PREVIEW_MAX_LINES
        lines = lines[:PREVIEW_MAX_LINES] + [f"……（后面还有 {rest} 行，预览只列前 {PREVIEW_MAX_LINES} 行）"]
    return "\n".join(lines) + "\n"


OFFICE_WRITE_EXTS = {".xlsx", ".xlsm", ".docx", ".pptx", ".pdf"}
