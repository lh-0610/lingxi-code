"""写表格时把公式算好，结果填进文件：不用 Excel 打开也看得到数（手机、网盘预览、read_file）。

openpyxl 只写公式不写结果，连没碰过的公式格原来存着的结果也会丢。所以 write_excel / edit_excel 生成好内容之后、
弹确认卡之前在这里补：**Excel 只算不存**——只读打开临时副本、重算、把公式格的结果读出来，不保存就关掉；
再把结果填进我们自己生成的那份文件。让 Excel 自己存的话，它会往文件里加自己的扩展标记，edit_excel 之后就拒绝再改
（怕丢东西），所以不用它存出来的文件。要在写盘之前做：写完再改文件，撤销会当成「写后被别人改过」而拒绝。

- 没装 Excel 用 LibreOffice 算，同样只取数值；都没有就保持原样（文件里标了「打开时重算」），并告诉模型。
- 公式还在，旁边多了算好的结果；文件里仍标着「打开时重算」，用 Excel 打开时以它算的为准。
- Excel 打不开这份文件时**不换 LibreOffice**：多半是公式的写法 Excel 不认，LibreOffice 认得，换它算等于报个假平安。
- 会联网 / 取外部数据的表格不算（doc_sanitize）。算不出来绝不挡着写文件。
"""
from __future__ import annotations

import io
import os
import re
import shutil
import tempfile
import time
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from . import doc_writers, office_host
from .doc_sanitize import BadDocument, cell_position, column_letter, make_safe_copy, scan_workbook
from .office_host import OfficeError, Stopped
from .paths import logger
from .sheet_formulas import to_shown

CALC_TIMEOUT_S = 40             # 确认卡要等算完才弹，别让人等太久；平时 1–4 秒
_MAX_LISTED = 20

PENDING_NOTE = "公式只写进去、没有算：在 Excel / WPS 里打开时自动算出结果（read_file 读回时公式格还没有结果）"


class _CannotOpen(OfficeError):
    """Excel 打不开我们生成的这份文件。"""


def with_results(data: bytes, should_stop=None, ext: str = ".xlsx") -> tuple:
    """给表格的公式格填上结果。返回 (字节, 给模型的说明行)；没有公式原样返回、没有说明。

    用户停止时抛 Stopped；别的任何问题都不挡着写文件，原样返回并说明没算。"""
    try:
        book = scan_workbook(data)
    except BadDocument as e:
        logger.warning(f"刚生成的表格扫不了公式: {e}")
        return data, []
    formulas = {(s.name, row, col): text for s in book.sheets for row, col, text in s.formulas}
    if not formulas:
        return data, []
    if book.blocked:
        where = "；".join(f"{place} 用了 {what}" for place, what in book.blocked[:_MAX_LISTED])
        return data, [f"{PENDING_NOTE}。没替你算，因为里面有会联网或取外部数据的内容（{where}），"
                      "Excel 一打开就会照着去取，可能把表里的内容发出去"]
    dynamic = {(s.name, row, col) for s in book.sheets for row, col in s.dynamic}
    try:
        who, results, spills = _compute(data, formulas, dynamic, should_stop)
        if spills:                      # 铺开的其余各格也写上数；公式那格和别的公式一起填
            data = doc_writers.place_spills(data, ext, spills)
    except Stopped:
        raise
    except _CannotOpen as e:
        return data, [f"⚠️ Excel 打不开这份表格（{e}），多半是某个公式的写法它不认。用户用 Excel 打开时会报错或要求修复，"
                      "请检查公式后重新写", PENDING_NOTE]
    except Exception as e:
        logger.warning(f"算公式失败，照旧只写公式: {type(e).__name__}: {e}")
        return data, [f"{PENDING_NOTE}。这次没算成：{e}"]
    if not who:
        return data, [f"{PENDING_NOTE}。这台电脑没装 Excel，也没装 LibreOffice，没法先算"]
    filled, count = _fill(data, book, results)
    return filled, _report(who, formulas, results, count)


def _report(who, formulas, results, count):
    lines = []
    if count:
        lines.append(f"公式的结果已经算好写进文件（{who} 算的，{count} 个公式格）"
                     + ("，和用 Excel 打开算出来的可能不一样" if who == "LibreOffice" else ""))
    missing = len(formulas) - count
    if missing:
        lines.append(f"还有 {missing} 个公式格没拿到结果，在 Excel / WPS 里打开时会自动算")
    errors = [(key, text) for key, (kind, text) in sorted(results.items()) if kind == "e" and key in formulas]
    if errors:
        shown = "；".join(f"「{name}」{column_letter(col)}{row} {text}"
                         + (f"（={to_shown(formulas[name, row, col])[:60]}）" if formulas[name, row, col] else "")
                         for (name, row, col), text in errors[:_MAX_LISTED])
        more = f"……共 {len(errors)} 个" if len(errors) > _MAX_LISTED else ""
        lines.append(f"⚠️ 算出来是错误的格（{len(errors)} 个）：{shown}{more}")
    return lines


# ══════════════════════════════════════
# 算
# ══════════════════════════════════════

def _compute(data, formulas, dynamic, should_stop):
    """返回 (谁算的, {(工作表, 行, 列): (类型, 文字)}, {铺开的公式格: 整块的数})；两个程序都没有时是 ("", {}, {})。"""
    from . import doc_convert
    workdir = tempfile.mkdtemp(prefix="lingxi_calc_")
    try:
        src = os.path.join(workdir, "book.xlsx")
        make_safe_copy(data, src)
        failed = ""
        if office_host.installed("Excel"):
            try:
                results, spills = office_host.run("Excel", _excel_job(src, formulas, dynamic), CALC_TIMEOUT_S, should_stop)
                return "Excel", results, spills
            except (Stopped, _CannotOpen, office_host.TimedOut):
                raise
            except OfficeError as e:
                failed = str(e)
                if failed.startswith(_OPEN_FAILED):
                    raise _CannotOpen(failed[len(_OPEN_FAILED):]) from None
                logger.info(f"Excel 没算成，改用 LibreOffice: {failed}")
        if doc_convert.soffice_path():
            made = doc_convert.libreoffice_convert(src, workdir, "xlsx:Calc MS Excel 2007 XML", ".xlsx",
                                                   time.monotonic() + CALC_TIMEOUT_S, should_stop)
            with open(made, "rb") as f:
                results = _stored_results(f.read())
            # 它不会自动铺开，只算得出第一格：拿一格当整条的结果会误导人，当作没算
            return "LibreOffice", {k: v for k, v in results.items() if k not in dynamic}, {}
        if failed:
            raise OfficeError(failed)
        return "", {}, {}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


_OPEN_FAILED = "打不开|"         # 实例线程只带得回文字，用这个开头认出是「打不开」


def _excel_job(src, formulas, dynamic):
    from . import sheet_check

    def work(xl):
        try:
            book = sheet_check.open_workbook(xl, src)
        except Exception as e:
            raise OfficeError(_OPEN_FAILED + office_host.com_message(e)) from None
        try:
            xl.call("CalculateFull")
            deadline = time.monotonic() + CALC_TIMEOUT_S / 2
            grids, sheets = {}, book.get("Worksheets")
            names = {name for name, _, _ in formulas}
            for i in range(1, sheets.get("Count") + 1):
                ws = sheets.get("Item", i)
                name = ws.get("Name")
                if name in names:
                    grids[name] = sheet_check._Grid(ws, deadline)
            out = {}
            for name, row, col in formulas:
                value = grids[name].value(row, col) if name in grids else None
                if value is not None:
                    out[name, row, col] = _typed(value)
            return out, _spilled(sheets, dynamic)
        finally:
            book.call("Close", False)
    return work


_SPILL_CELLS = 200_000          # 铺开得比这还大就不存结果，打开时再算


def _spilled(sheets, dynamic) -> dict:
    """动态数组铺开成了多大、每格是什么；只有一格的不用管。"""
    from .sheet_check import _rows_of
    out = {}
    for name, row, col in sorted(dynamic):
        cell = sheets.get("Item", name).get("Range", f"{column_letter(col)}{row}")
        if not cell.get("HasSpill"):
            continue
        area = cell.get("SpillingToRange")
        if 1 < area.get("Rows").get("Count") * area.get("Columns").get("Count") <= _SPILL_CELLS:
            out[name, row, col] = [[_typed("" if v is None else v) for v in line] for line in _rows_of(area.get("Value2"))]
    return out


def _typed(value) -> tuple:
    """Excel 读出来的值 → 文件里的 (类型, 文字)。数字都是小数类型，整数类型的是错误码。"""
    from .sheet_check import _ERRORS
    if isinstance(value, bool):
        return "b", "1" if value else "0"
    if isinstance(value, int):
        return "e", _ERRORS.get(value, "#VALUE!")
    if isinstance(value, float):
        return "n", str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    return "str", str(value)


def _stored_results(data: bytes) -> dict:
    """一份存好的表格里公式格的结果（LibreOffice 存出来的那份）。直接读 XML：openpyxl 会把日期换成日期对象，
    填回去时还得换算。"""
    out = {}
    book = scan_workbook(data)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for sheet in book.sheets:
            with zf.open(sheet.part) as f:
                for _event, el in ET.iterparse(f):
                    if not el.tag.endswith("}c"):
                        continue
                    ns = el.tag[:-1]
                    value = el.find(ns + "v")
                    if el.find(ns + "f") is not None and value is not None and value.text is not None:
                        kind = el.get("t", "n")
                        if kind in ("n", "str", "b", "e"):
                            out[(sheet.name, *cell_position(el.get("r")))] = (kind, value.text)
                    el.clear()
    return out


# ══════════════════════════════════════
# 填
# ══════════════════════════════════════

# 一个公式格：<c r="B2" s="1"><f>…</f><v/></c>（openpyxl 写出来的样子，结果是空的或没有）
_FORMULA_CELL = re.compile(r"<c\b([^>]*)>\s*(<f\b[^>]*?(?:/>|>.*?</f>))\s*(?:<v\s*/>|<v\b[^>]*>.*?</v>)?\s*</c>", re.S)
_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _fill(data: bytes, book, results) -> tuple:
    """把结果填进公式格，别的一个字不动。返回 (字节, 填了几格)。"""
    parts = {s.part: s.name for s in book.sheets}
    count = 0
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zf, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
        for info in zf.infolist():
            body = zf.read(info.filename)
            name = parts.get(info.filename)
            if name is not None and b"<f" in body:
                def put(m):
                    nonlocal count
                    attrs, formula = m.group(1), m.group(2)
                    ref = re.search(r'\br="([A-Za-z]+\d+)"', attrs)
                    got = results.get((name, *cell_position(ref.group(1)))) if ref else None
                    if got is None:
                        return m.group(0)
                    kind, text = got
                    count += 1
                    attrs = re.sub(r'(?<!\s)\s+t="[^"]*"', "", attrs) + ("" if kind == "n" else f' t="{kind}"')
                    return f"<c{attrs}>{formula}<v>{escape(_ILLEGAL.sub('', text))}</v></c>"
                body = _FORMULA_CELL.sub(put, body.decode("utf-8")).encode("utf-8")
            made.writestr(info, body)
    return out.getvalue(), count
