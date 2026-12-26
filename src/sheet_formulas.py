"""平常写的公式 ↔ Excel 文件里的存法。

2010 年以后的函数，在文件里要带前缀，Excel 界面上看不到：`=XLOOKUP(…)` 存成 `_xlfn.XLOOKUP(…)`。不带的话显示
`#NAME?`；`FILTER`、`SORT` 更糟，**整个文件打不开**。LET / LAMBDA 里的变量名也要带前缀。
名单和规矩是 2026-12-17 让真 Excel 把每个函数写一遍、存盘、看它存成什么得来的，不是凭印象列的。

**会铺开成好几格的公式**（FILTER、SORT、UNIQUE……）另外要标成「动态数组」：公式格带 `cm="1"`，包里多一个
`xl/metadata.xml`。只加前缀不标的话文件能打开，但 `SORT(A1:A3)` 变成 `@SORT(A1:A3)`，只显示第一个值、也不报错
（实测），比打不开还误导人。openpyxl 不认这个标记，读写一遍就没了，所以由这里读出来、存盘后再补回去。

会联网的函数（WEBSERVICE、IMAGE……）**故意不加前缀**：加了，用户一打开文件它就真的去取，能把表里的内容带出去。
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from xml.etree import ElementTree as ET

# 带一层前缀的
_NEW = frozenset("""
ACOT ACOTH AGGREGATE ANCHORARRAY ARABIC ARRAYTOTEXT BASE BETA.DIST BETA.INV BINOM.DIST BINOM.DIST.RANGE BINOM.INV BITAND
BITLSHIFT BITOR BITRSHIFT BITXOR BYCOL BYROW CEILING.MATH CEILING.PRECISE CHISQ.DIST CHISQ.DIST.RT CHISQ.INV CHISQ.INV.RT
CHISQ.TEST CHOOSECOLS CHOOSEROWS COMBINA CONCAT CONFIDENCE.NORM CONFIDENCE.T COT COTH COVARIANCE.P COVARIANCE.S CSC CSCH
DAYS DECIMAL DROP ENCODEURL ERF.PRECISE ERFC.PRECISE EXPAND EXPON.DIST F.DIST F.DIST.RT F.INV F.INV.RT F.TEST FIELDVALUE
FILTERXML FLOOR.MATH FLOOR.PRECISE FORECAST.ETS FORECAST.ETS.CONFINT FORECAST.ETS.SEASONALITY FORECAST.ETS.STAT
FORECAST.LINEAR FORMULATEXT GAMMA GAMMA.DIST GAMMA.INV GAMMALN.PRECISE GAUSS GROUPBY HSTACK HYPGEOM.DIST IFNA IFS IMCOSH
IMCOT IMCSC IMCSCH IMSEC IMSECH IMSINH IMTAN ISFORMULA ISOMITTED ISOWEEKNUM LAMBDA LET LOGNORM.DIST LOGNORM.INV MAKEARRAY
MAP MAXIFS MINIFS MODE.MULT MODE.SNGL MUNIT NEGBINOM.DIST NORM.DIST NORM.INV NORM.S.DIST NORM.S.INV NUMBERVALUE PDURATION
PERCENTILE.EXC PERCENTILE.INC PERCENTOF PERCENTRANK.EXC PERCENTRANK.INC PERMUTATIONA PHI PIVOTBY POISSON.DIST QUARTILE.EXC
QUARTILE.INC RANDARRAY RANK.AVG RANK.EQ REDUCE REGEXEXTRACT REGEXREPLACE REGEXTEST RRI SCAN SEC SECH SEQUENCE SHEET SHEETS
SINGLE SKEW.P SORTBY STDEV.P STDEV.S SWITCH T.DIST T.DIST.2T T.DIST.RT T.INV T.INV.2T T.TEST TAKE TEXTAFTER TEXTBEFORE
TEXTJOIN TEXTSPLIT TOCOL TOROW TRIMRANGE UNICHAR UNICODE UNIQUE VALUETOTEXT VAR.P VAR.S VSTACK WEIBULL.DIST WRAPCOLS
WRAPROWS XLOOKUP XMATCH XOR Z.TEST
""".split())
_NEW_TWICE = frozenset({"FILTER", "SORT"})          # 带两层的：_xlfn._xlws.
# 结果可能是好几格的：公式里有它就标成动态数组（结果只有一格时标了也没影响）
_SPILLS = frozenset("""
BYCOL BYROW CHOOSECOLS CHOOSEROWS DROP EXPAND FILTER GROUPBY HSTACK LAMBDA MAKEARRAY MAP MODE.MULT MUNIT PIVOTBY RANDARRAY
REDUCE REGEXEXTRACT SCAN SEQUENCE SORT SORTBY TAKE TEXTSPLIT TOCOL TOROW TRIMRANGE UNIQUE VSTACK WRAPCOLS WRAPROWS
""".split())
# 参数里可以直接写函数名的：BYROW(A1:B3,SUM) 里的 SUM 存成 _xleta.SUM
_TAKES_FUNCTION = frozenset({"BYCOL", "BYROW", "GROUPBY", "MAKEARRAY", "MAP", "PIVOTBY", "REDUCE", "SCAN"})

_CELL = r"\$?[A-Za-z]{1,3}\$?\d{1,7}"
_SHEET = r"(?:(?:'(?:[^']|'')*'|[^\W\d][\w.]*)!)?"
_TOKEN = re.compile(rf"""
    (?P<string>"(?:[^"]|"")*")
  | (?P<spilled>{_SHEET}{_CELL})\#                       # F2\#：F2 铺开的整块
  | (?P<error>\#(?:N/A|[A-Z][A-Z_0-9/]*[!?]))
  | (?P<ref>{_SHEET}{_CELL}(?![\w.(]))                   # 单元格，带不带工作表名
  | (?P<quoted>'(?:[^']|'')*')
  | (?P<number>\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<name>[^\W\d][\w.\\]*)
  | (?P<other>.)
""", re.X | re.S)


# 绝大多数公式里没有这些，先筛掉，不逐个拆
_WORTH_A_LOOK = re.compile(r"[@#]|(?<![\w.])(?:" + "|".join(re.escape(n) for n in sorted(_NEW | _NEW_TWICE)) + r")\s*\(", re.I)


class _Odd(Exception):
    """括号不配对之类，看不懂的公式：原样不动。"""


def _tokens(text):
    """[(种类, 文字)]；方括号（列名、别的工作簿）整块算一个，里面不看。"""
    out, pos = [], 0
    while pos < len(text):
        if text[pos] == "[":
            depth, end = 0, pos
            while end < len(text):
                depth += {"[": 1, "]": -1}.get(text[end], 0)
                end += 1
                if not depth:
                    break
            if depth:
                raise _Odd
            out.append(("bracket", text[pos:end]))
            pos = end
            continue
        m = _TOKEN.match(text, pos)
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


def _closing(tokens, start, end):
    """tokens[start] 是 "("：返回配对的 ")" 在哪，以及每个参数的起止。"""
    depth, args, begin = 0, [], start + 1
    for i in range(start, end):
        text = tokens[i][1] if tokens[i][0] == "other" else ""
        if text in ("(", "{"):
            depth += 1
        elif text in (")", "}"):
            depth -= 1
            if not depth:
                return i, [*args, (begin, i)]
        elif text == "," and depth == 1:
            args.append((begin, i))
            begin = i + 1
    raise _Odd


def _bare(name):
    """去掉已有前缀的大写函数名，以及原来有没有前缀。"""
    short = re.sub(r"^(?:_xl\w+\.)+", "", name)
    return short.upper(), short != name


def _prefixed(upper):
    return ("_xlfn._xlws." if upper in _NEW_TWICE else "_xlfn." if upper in _NEW else "") + upper


def _only(tokens, start, end):
    """这一段去掉空白后只有一个东西就返回它的位置，否则 None。"""
    found = [i for i in range(start, end) if not (tokens[i][0] == "other" and tokens[i][1].isspace())]
    return found[0] if len(found) == 1 else None


class _Writer:
    def __init__(self, tokens, spills):
        self.t, self.spills = tokens, spills

    def walk(self, start, end, scope) -> str:
        out, i = [], start
        while i < end:
            text, i = self.one(i, end, scope)
            out.append(text)
        return "".join(out)

    def one(self, i, end, scope):
        """写出从 i 开始的一个东西，返回 (文字, 下一个位置)。"""
        kind, text = self.t[i]
        if kind == "spilled":
            return f"_xlfn.ANCHORARRAY({text})", i + 1
        if kind == "other" and text == "@":
            return self.single(i, end, scope)
        if kind != "name":
            return text, i + 1
        if i + 1 < end and self.t[i + 1] == ("other", "("):
            return self.call(i, end, scope)
        if text.lower() in scope:
            return "_xlpm." + text, i + 1
        return text, i + 1

    def single(self, i, end, scope):
        """@ = 只取和公式同一行 / 列的那一个。整条公式不铺开时本来就是这个意思，去掉就行。"""
        if i + 1 >= end:
            raise _Odd
        inner, j = self.one(i + 1, end, scope)
        while j + 1 < end and self.t[j] == ("other", ":"):          # @A1:A3 整段都是它管的
            more, j = self.one(j + 1, end, scope)
            inner += ":" + more
        return (f"_xlfn.SINGLE({inner})" if self.spills else inner), j

    def call(self, i, end, scope):
        name = self.t[i][1]
        upper, had = _bare(name)
        close, args = _closing(self.t, i + 1, end)
        if name.lower() in scope:               # LET(f, LAMBDA(…), f(2))
            shown = "_xlpm." + name
        else:
            shown = name if had or _prefixed(upper) == upper else _prefixed(upper)
        done, scope = [], set(scope)
        for n, (a, b) in enumerate(args):
            last = n == len(args) - 1
            only = _only(self.t, a, b)
            if upper in ("LET", "LAMBDA") and not last and only is not None and (upper == "LAMBDA" or n % 2 == 0):
                done.append(self.declare(only, scope))
            elif (upper in _TAKES_FUNCTION and n and only is not None and self.t[only][0] == "name"
                  and self.t[only][1].lower() not in scope and _is_function(self.t[only][1])):
                done.append("_xleta." + _bare(self.t[only][1])[0])
            else:
                done.append(self.walk(a, b, scope))
        return f"{shown}({','.join(done)})", close + 1

    def declare(self, i, scope):
        kind, text = self.t[i]
        optional = kind == "bracket" or text.startswith("_xlop.")       # LAMBDA(a,[b],…)
        name = re.sub(r"^_xl(?:pm|op)\.", "", text.strip("[]").strip())
        if not re.fullmatch(r"[^\W\d][\w.]*", name):
            raise _Odd
        scope.add(name.lower())
        return ("_xlop." if optional else "_xlpm.") + name


def _is_function(name) -> bool:
    from openpyxl.utils import FORMULAE
    upper = _bare(name)[0]
    return upper in FORMULAE or upper in _NEW or upper in _NEW_TWICE


def _xlookup_spills(tokens) -> bool:
    """XLOOKUP / XMATCH 平常只给一格；一次查一片、或者要返回整行整列时会铺开。"""
    for i, (kind, text) in enumerate(tokens[:-1]):
        if kind != "name" or tokens[i + 1] != ("other", "(") or _bare(text)[0] not in ("XLOOKUP", "XMATCH"):
            continue
        _close, args = _closing(tokens, i + 1, len(tokens))
        if any(tokens[k] == ("other", ":") for k in range(*args[0])):
            return True
        if _bare(text)[0] == "XLOOKUP" and len(args) > 2:
            cells = [tokens[k][1] for k in range(*args[2]) if tokens[k][0] in ("ref", "name")]
            columns = {re.sub(r"[$\d]", "", c.rsplit("!", 1)[-1]).upper() for c in cells}
            if len(cells) == 2 and len(columns) == 2:
                return True
    return False


def to_stored(formula: str) -> tuple:
    """平常写的公式（带不带开头的 = 都行）→ (文件里的存法, 是不是动态数组)。已经是存法的、看不懂的原样返回。"""
    if not _WORTH_A_LOOK.search(formula):
        return formula, False
    lead = "=" if formula.startswith("=") else ""
    try:
        tokens = _tokens(formula[len(lead):])
        calls = {_bare(t[1])[0] for t, after in zip(tokens, tokens[1:]) if t[0] == "name" and after == ("other", "(")}
        spills = bool(calls & _SPILLS) or _xlookup_spills(tokens)
        return lead + _Writer(tokens, spills).walk(0, len(tokens), set()), spills
    except _Odd:
        return formula, False


def to_shown(formula: str) -> str:
    """文件里的存法 → 平常看到的样子（读表格、列出错的格时用）。字符串里的不动。"""
    if "_xl" not in formula:
        return formula
    out = []
    for part in re.split(r'("(?:[^"]|"")*")', formula):
        if not part.startswith('"'):
            part = re.sub(rf"_xlfn\.ANCHORARRAY\(({_SHEET}{_CELL})\)", r"\1#", part)
            part = re.sub(r"_xlfn\.SINGLE\(([^()]*)\)", r"@\1", part)
            part = re.sub(r"_xlop\.([\w.]+)", r"[\1]", part)
            part = re.sub(r"(?:_xl(?:fn|ws|pm|eta)\.)+", "", part)
        out.append(part)
    return "".join(out)


# ══════════════════════════════════════
# 动态数组的标记
# ══════════════════════════════════════

_METADATA = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<metadata xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:xda="http://schemas.microsoft.com/office/spreadsheetml/2017/dynamicarray"><metadataTypes count="1"><metadataType name="XLDAPR" minSupportedVersion="120000" copy="1" pasteAll="1" pasteValues="1" merge="1" splitFirst="1" rowColShift="1" clearFormats="1" clearComments="1" assign="1" coerce="1" cellMeta="1"/></metadataTypes><futureMetadata name="XLDAPR" count="1"><bk><extLst><ext uri="{bdbb8cdc-fa1e-496e-a857-3c3f30c029c3}"><xda:dynamicArrayProperties fDynamic="1" fCollapsed="0"/></ext></extLst></bk></futureMetadata><cellMetadata count="1"><bk><rc t="1" v="0"/></bk></cellMetadata></metadata>"""
_TYPE = ('<Override PartName="/xl/metadata.xml" ContentType="application/vnd.openxmlformats-officedocument.'
         'spreadsheetml.sheetMetadata+xml"/>')
_LINK = ('<Relationship Id="rIdLingxiMetadata" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
         'sheetMetadata" Target="metadata.xml"/>')


def _sheet_parts(zf) -> dict:
    """工作表名 → 部件。"""
    rels = {r.get("Id"): r.get("Target", "") for r in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))}
    out = {}
    for el in ET.fromstring(zf.read("xl/workbook.xml")).iter():
        if el.tag.endswith("}sheet"):
            target = rels.get(next((v for k, v in el.attrib.items() if k.endswith("}id")), ""), "")
            out[el.get("name")] = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
    return out


def dynamic_cells(data: bytes) -> dict:
    """标着动态数组的公式格：{工作表: {地址: 现在铺开的范围}}。"""
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if "xl/metadata.xml" not in zf.namelist():
            return out
        for name, part in _sheet_parts(zf).items():
            if part not in zf.namelist():
                continue
            for m in re.finditer(r"<c\b([^>]*)>\s*<f\b([^>]*)>", zf.read(part).decode("utf-8")):
                cell, formula = (dict(re.findall(r'(?<!\w)(\w+)="([^"]*)"', attrs)) for attrs in m.groups())
                if cell.get("cm") and formula.get("t") == "array":
                    out.setdefault(name, {})[cell.get("r")] = formula.get("ref", cell.get("r"))
    return out


def mark_dynamic(data: bytes, cells: dict) -> bytes:
    """存盘后补标记：cells = {工作表: {地址, ...}}。"""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zf, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
        wanted = {part: cells[name] for name, part in _sheet_parts(zf).items() if cells.get(name)}
        for info in zf.infolist():
            body = zf.read(info.filename)
            if info.filename in wanted:
                refs = wanted[info.filename]
                body = re.sub(r'<c r="([A-Z]+\d+)"', lambda m: m.group(0) + (' cm="1"' if m.group(1) in refs else ""),
                              body.decode("utf-8")).encode("utf-8")
            elif info.filename == "[Content_Types].xml":
                body = body.replace(b"</Types>", _TYPE.encode() + b"</Types>")
            elif info.filename == "xl/_rels/workbook.xml.rels":
                body = body.replace(b"</Relationships>", _LINK.encode() + b"</Relationships>")
            made.writestr(info, body)
        made.writestr("xl/metadata.xml", _METADATA)
    return out.getvalue()
