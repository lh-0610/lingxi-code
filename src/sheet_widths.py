"""有数字放不下的列加宽：列太窄时 Excel 不显示数字，显示一串 ####。

公式算完、结果填好之后做（sheet_values 之后、弹确认卡之前）：按每一格的数和它的数字格式估出要几个字宽，比现在的
列宽大就加宽。**只加不减**，文字列不管（放不下的文字是截断或溢到旁边，不会变成 ####）。改已有的表格时只管这次
改动之后才放不下的列，原来就那样的是用户自己的版面，不碰。直接改工作表 XML 里的 `<cols>`，不经 openpyxl 再读写
一遍，也不需要装 Excel。

宽度是估的：一个数字占一个单位，逗号、小数点其实更窄，所以估出来一般略宽。真 Excel 上核对过各种格式和字体
（test_office_real.py）。估漏了的，模型用 read_image 看表格时还会被告知是哪几格。公式没算出结果的格不知道要多宽，不管。
"""
from __future__ import annotations

import io
import math
import re
import zipfile
from xml.etree import ElementTree as ET

from .doc_sanitize import cell_position, column_letter
from .sheet_formulas import _sheet_parts

_DEFAULT_WIDTH = 9.14           # 没写列宽时 Excel 用的（8.43 个字 + 边距）
_PADDING = 1.5                  # 左右边距，连同四舍五入的余量
_MAX_WIDTH = 255
_LAST_DATE = 2958466            # 9999-12-31 的后一天：再往后不是日期，加多宽都是 ####
# 一个数字比 Calibri（和宋体差不多）宽多少：(平常, 粗体)。Excel 自动列宽量出来的；没列的按宋体算
_DIGIT = {
    "calibri": (1, 1.05), "times new roman": (1, 1.05), "aptos narrow": (1, 1.05), "等线": (1.1, 1.13), "dengxian": (1.1, 1.13),
    "微软雅黑": (1.2, 1.29), "microsoft yahei": (1.2, 1.29), "arial": (1.13, 1.13), "consolas": (1.13, 1.13),
    "courier new": (1.2, 1.2), "verdana": (1.29, 1.48), "tahoma": (1.1, 1.29), "segoe ui": (1.1, 1.19),
    "cambria": (1.13, 1.2), "arial black": (1.38, 1.38),
}
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _text_width(text: str) -> int:
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


# ══════════════════════════════════════
# 一个数按它的格式显示出来有多宽
# ══════════════════════════════════════

def _general(value: float) -> int:
    """「常规」格式放不下小数会自己四舍五入，整数部分放不下才变科学计数：只要整数部分放得下。"""
    whole = len(str(math.ceil(abs(value))))             # 999.9 放不下小数时显示成 1000
    return min(whole, 11) + (value < 0)


def _sections(fmt: str) -> list:
    """格式按分号分成几段（正数;负数;零;文字），引号和转义里的分号不算。"""
    out, now, i = [], "", 0
    while i < len(fmt):
        if fmt[i] == '"':
            end = fmt.find('"', i + 1)
            end = len(fmt) - 1 if end < 0 else end
            now += fmt[i:end + 1]
            i = end + 1
        elif fmt[i] == "\\" and i + 1 < len(fmt):
            now += fmt[i:i + 2]
            i += 2
        elif fmt[i] == ";":
            out.append(now)
            now, i = "", i + 1
        else:
            now += fmt[i]
            i += 1
    return [*out, now]


def _split(section: str) -> tuple:
    """一段格式 → (固定文字占多宽, 剩下的占位符)。"""
    fixed, body, i = 0, "", 0
    while i < len(section):
        ch = section[i]
        if ch == '"':
            end = section.find('"', i + 1)
            end = len(section) if end < 0 else end
            fixed += _text_width(section[i + 1:end])
            i = end + 1
        elif ch in "\\_" and i + 1 < len(section):      # \x 原样显示 x；_x 空出 x 那么宽
            fixed += _text_width(section[i + 1])
            i += 2
        elif ch == "*":                                 # *x 用 x 填满剩下的地方：不占宽
            i += 2
        elif ch == "[":
            end = section.find("]", i)
            end = len(section) if end < 0 else end
            inside = section[i + 1:end]
            if inside.startswith("$"):                  # [$¥-804]：货币符号
                fixed += _text_width(inside[1:].split("-")[0])
            elif re.fullmatch(r"[hms]+", inside, re.I):  # [h]：累计的小时数
                body += "[" + inside[0].lower() + "]"
            i = end + 1
        else:
            body += ch
            i += 1
    return fixed, body


_DATE_TOKEN = re.compile(r"\[[hms]\]|am/pm|a/p|y+|m+|d+|a{3,4}|h+|s+|e+|.", re.I | re.S)


def _date_width(value: float, body: str) -> int:
    total = 0
    for token in _DATE_TOKEN.findall(body):
        low = token.lower()
        if low.startswith("["):
            total += len(str(int(abs(value) * {"h": 24, "m": 1440, "s": 86400}[low[1]])))
        elif low in ("am/pm", "a/p"):
            total += 4
        elif low[0] == "y":
            total += 2 if len(low) < 3 else 4
        elif low[0] in "md" and len(low) > 2:
            total += {3: 3, 4: 9}.get(len(low), 1)
        elif low[0] == "a" and len(low) > 2:            # aaaa：星期一
            total += 2 if len(low) == 3 else 6
        elif low[0] == "e":
            total += 4
        elif low[0] in "mdhs":
            total += 2
        else:
            total += _text_width(token)
    return total


def number_width(value: float, fmt: str) -> int:
    """这个数按这个格式显示出来占几个字宽（一个数字算 1，汉字算 2）。"""
    sections = _sections(fmt if (fmt or "").strip() else "General")         # 末尾的空格也占宽，不能去掉
    if any(re.search(r"\[[<>=]", s) for s in sections):
        # [>=10000]0.0,"万";0 这样按条件选写法的：不去判断条件，取最宽的那段
        return max(number_width(value, re.sub(r"\[[<>=][^\]]*\]", "", s)) for s in sections if "@" not in s)
    sign = int(value < 0)
    section = sections[0]
    if value < 0 and len(sections) > 1:
        section, sign = sections[1], 0                  # 负数有自己的写法（括号之类），不再自动加负号
    elif value == 0 and len(sections) > 2:
        section = sections[2]
    fixed, body = _split(section)
    if not body.strip():
        return fixed
    if re.search("general|^@$", body, re.I):
        return fixed + _general(value)
    # 0 只看第一个：它后面是「.000s」这种的话，再往后的 0 也都是；一个一个看，一长串 0 是平方
    if re.search(r"[ymdhse]|a{3}", body, re.I) and not re.search(r"[#?]|^[^0]*0(?!\.?0*s?$)|[eE][+-]", re.sub(r"s\.0+", "s", body, flags=re.I)):
        # 负的、太大的不是日期，加多宽都是 ####
        return fixed + _date_width(value, body) if 0 <= value < _LAST_DATE else 0
    value = abs(value) * 100 ** body.count("%")
    others = sum(_text_width(ch) for ch in re.sub(r"[eE][+-]", "", body) if ch not in "0#?,./") + 0.5 * body.count("%")     # % 比数字宽
    if re.search(r"[eE][+-]", body):
        mantissa = re.split(r"[eE][+-]", body)[0]
        decimals = len(re.findall(r"[0#?]", mantissa.partition(".")[2]))
        exponent = len(str(abs(int(math.floor(math.log10(value)))))) if value else 1
        lead = max(1, len(re.findall(r"[0#?]", mantissa.partition(".")[0])))       # ##0.0E+0：整数部分可以有三位
        return fixed + others + sign + lead + (1 + decimals if decimals else 0) + 2 + max(2, exponent)
    if "/" in body:                                     # 分数：# ?/?
        return fixed + others + sign + len(str(int(value))) + 1 + 2 * len(re.findall(r"[0#?\d]", body.split("/")[1])) + 1
    whole, _, tail = body.partition(".")
    decimals = len(re.findall(r"[0#?]", tail))
    scale = re.search(r"[0#?](,+)[^0#?,]*$", whole if not decimals else tail) or re.search(r"[0#?](,+)$", whole)
    if scale:
        value /= 1000 ** len(scale.group(1))            # 末尾的逗号：按千、百万显示
    digits = len(str(int(round(value, decimals))))
    if round(value, decimals) < 1 and "0" not in whole:
        digits = 0                                      # #.00 的 0.5 显示成 .50
    digits = max(digits, whole.count("0") + whole.count("?"))       # ? 没有数字也空出一格
    groups = max(0, digits - 1) // 3 if re.search(r"[0#?],+[0#?]", whole) else 0
    return fixed + others + sign + digits + groups + (1 + decimals if "." in body else 0)


# ══════════════════════════════════════
# 加宽
# ══════════════════════════════════════

def _styles(zf) -> list:
    """每种单元格样式：(数字格式, 字号相对默认字号的倍数)；「缩小字体填充」的不会出 ####，给 None。"""
    from openpyxl.styles.numbers import BUILTIN_FORMATS
    if "xl/styles.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/styles.xml"))
    custom = {el.get("numFmtId"): el.get("formatCode", "") for el in root.iter(_NS + "numFmt")}
    sizes = []
    for font in root.findall(f"{_NS}fonts/{_NS}font"):
        size, bold, name = (font.find(_NS + tag) for tag in ("sz", "b", "name"))
        wide = _DIGIT.get(name.get("val", "").lower() if name is not None else "", (1, 1.1))
        sizes.append(float(size.get("val") if size is not None else 11)
                     * wide[bold is not None and bold.get("val") not in ("0", "false")])
    out = []
    for xf in root.findall(f"{_NS}cellXfs/{_NS}xf"):
        number, font = xf.get("numFmtId", "0"), int(xf.get("fontId", 0))
        fmt = custom.get(number) or BUILTIN_FORMATS.get(int(number), "General")
        align = xf.find(_NS + "alignment")
        shrink = align is not None and align.get("shrinkToFit") in ("1", "true")
        out.append(None if shrink else (fmt, sizes[font] / sizes[0] if font < len(sizes) and sizes[0] else 1))
    return out


_VALUE_CELL = re.compile(r'<c\b([^>]*)>\s*(?:<f\b[^>]*?(?:/>|>[^<]*</f>)\s*)?<v>([^<]+)</v>')
_CELL_REF = re.compile(r'\br="([A-Z]+)(\d+)"')


def _needed(xml: str, styles: list) -> dict:
    """每列要多宽：{列号: 宽度}。同一列、同一种样式只用看最大和最小的那个数。"""
    merged = set()
    for ref in re.findall(r'<mergeCell ref="([^"]+)"', xml):
        a, _, b = ref.partition(":")
        (r1, c1), (r2, c2) = cell_position(a), cell_position(b or a)
        if c2 > c1:                                     # 横着合并的有好几列宽
            merged.update((r, c1) for r in range(r1, min(r2, r1 + 10000) + 1))
    extremes, need = {}, {}
    for attrs, text in _VALUE_CELL.findall(xml):
        ref = _CELL_REF.search(attrs)
        if not ref:
            continue
        letters, row = ref.groups()
        kind = re.search(r'\bt="(\w+)"', attrs)
        kind = kind.group(1) if kind else "n"
        if kind not in ("n", "b", "e") or merged and (int(row), cell_position(letters + "1")[1]) in merged:
            continue
        style = re.search(r'\bs="(\d+)"', attrs)
        key = letters, int(style.group(1)) if style else 0
        if kind == "n":
            try:
                value = float(text)
            except ValueError:
                continue
            low, high, *zero = extremes.get(key, (value, value))
            extremes[key] = (min(low, value), max(high, value), *([0.0] if zero or value == 0 else []))     # 0 可以有自己的写法
        else:
            need[key] = max(need.get(key, 0), 5 if kind == "b" else len(text))
    for (letters, style), values in extremes.items():
        look = styles[style] if style < len(styles) else ("General", 1)
        if look is not None:
            need[letters, style] = max(need.get((letters, style), 0), *(number_width(v, look[0]) for v in values))
    out = {}
    for (letters, style), chars in need.items():
        look = styles[style] if style < len(styles) else ("General", 1)
        if look is not None and chars:
            col = cell_position(letters + "1")[1]
            out[col] = max(out.get(col, 0), min(_MAX_WIDTH, chars * look[1] + _PADDING))
    return out


def _measure(zf) -> dict:
    """每个工作表：{表名: (部件, XML, <cols> 里的各段, {列号: (现在的宽度, 要的宽度)})}，隐藏的列不算。"""
    styles, out = _styles(zf), {}
    for name, part in _sheet_parts(zf).items():
        if not part.startswith("xl/worksheets/") or part not in zf.namelist():
            continue
        xml = zf.read(part).decode("utf-8")
        prefix = re.search(r"<(\w+):worksheet\b", xml)
        if prefix:                                      # 有的软件导出的标签都带前缀（<x:c>）；只会是改之前的文件
            xml = re.sub(rf"(</?){prefix.group(1)}:", r"\1", xml)
        block = re.search(r"<cols>(.*?)</cols>", xml, re.S)
        base = re.search(r'<sheetFormatPr\b[^>]*\bdefaultColWidth="([\d.]+)"', xml)
        spans = [dict(re.findall(r'(?<!\w)(\w+)="([^"]*)"', col))
                 for col in re.findall(r"<col\b([^>]*)/?>", block.group(1) if block else "")]
        columns = {}
        for col, need in sorted(_needed(xml, styles).items()):
            span = next((s for s in spans if int(s["min"]) <= col <= int(s["max"])), {})
            if span.get("hidden") not in ("1", "true"):
                columns[col] = float(span.get("width", base.group(1) if base else _DEFAULT_WIDTH)), need
        out[name] = part, xml, spans, columns
    return out


def fit_numbers(data: bytes, before: bytes | None = None) -> tuple:
    """返回 (字节, [(第几个工作表, 工作表, 列字母, 原来的宽度, 现在的宽度)])；都放得下就原样返回。

    before 是改之前的文件：数字没变宽、列也没变窄的列照旧，不管它原来放不放得下。"""
    old = {}
    if before is not None:
        with zipfile.ZipFile(io.BytesIO(before)) as zf:
            old = {name: columns for name, (_p, _x, _s, columns) in _measure(zf).items()}
    changes, new = [], {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        sheets = _measure(zf)
        gone = [columns for name, columns in old.items() if name not in sheets]         # 改了名的在这里面找
        for index, (name, (part, xml, spans, columns)) in enumerate(sheets.items()):
            was = [old[name]] if name in old else gone
            wider = {}
            for col, (width, need) in columns.items():
                if need <= width or any(col in w and need <= w[col][1] and width >= w[col][0] for w in was):
                    continue
                wider[col] = min(_MAX_WIDTH, math.ceil(need))
                changes.append((index, name, column_letter(col), width, wider[col]))
            if wider:
                cols = _with_widths(spans, wider)
                new[part] = (re.sub(r"<cols>.*?</cols>", lambda _m: cols, xml, count=1, flags=re.S) if "<cols>" in xml
                             else xml.replace("<sheetData", cols + "<sheetData", 1)).encode("utf-8")
        if not new:
            return data, []
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
            for info in zf.infolist():
                made.writestr(info, new.get(info.filename) or zf.read(info.filename))
    return out.getvalue(), changes


def _with_widths(spans: list, wider: dict) -> str:
    """重写 <cols>：加宽的列单独一段，它原来所在的那一段拆开，别的属性（样式、隐藏、分组）照旧。"""
    pieces = []
    for span in spans:
        first, last = int(span["min"]), int(span["max"])
        for col in sorted(c for c in wider if first <= c <= last):
            if first < col:
                pieces.append({**span, "min": first, "max": col - 1})
            pieces.append({**span, "min": col, "max": col, "width": wider[col], "customWidth": 1})
            first = col + 1
        if first <= last:
            pieces.append({**span, "min": first, "max": last})
    covered = {c for p in pieces for c in wider if int(p["min"]) <= c <= int(p["max"])}
    pieces += [{"min": c, "max": c, "width": wider[c], "customWidth": 1} for c in wider if c not in covered]
    rows = ("<col " + " ".join(f'{k}="{v}"' for k, v in p.items()) + "/>" for p in sorted(pieces, key=lambda p: int(p["min"])))
    return f"<cols>{''.join(rows)}</cols>"
