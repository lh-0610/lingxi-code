"""文档交给 Office / LibreOffice 打开之前的检查：别让它们自己去取外面的东西。

看不见的 Office 关了宏、只读打开，照样会去取远程模板、链接图片，`WEBSERVICE` 这类公式在打开的那一刻
就把格子里的内容发出去，没有任何提示（2026-12-16 实测）。两道处理：

- `make_safe_copy`：临时副本里指向文档外面的关系（远程模板、链接图片、链接的对象……，超链接除外）改成指向一个
  不存在的本地位置；Word 里打开就会更新的域（LINK、DDEAUTO……）换成不取东西的域，保留原来显示的内容；
  Excel 数据连接的「打开时刷新」关掉。**关系不能直接删**：正文里还引用着它，删了 PowerPoint / Excel 打不开、
  Word 报错（实测），改指向就都正常。
- `scan_workbook`：表格里有没有会联网、取外部数据的公式。有就整份不交出去（`external_source` 是唯一的判定处）。
  公式不能像关系那样改掉——改了算出来的就不是这份表了。
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

from .doc_formats import MAX_PART_BYTES

_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_NOWHERE = "file:///C:/lingxi-removed/external"
# 取外部内容的域。LINK 实测一打开就发请求、还会弹出「安全声明」把看不见的 Word 卡住；其余的有的要等更新才取，一起处理
_EXTERNAL_FIELDS = {"LINK", "DDE", "DDEAUTO", "INCLUDEPICTURE", "INCLUDETEXT", "INCLUDE", "IMPORT", "DATABASE"}


class BadDocument(ValueError):
    """这份文件打不开，文字直接给模型 / 用户看。"""


def open_package(data: bytes) -> zipfile.ZipFile:
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise BadDocument("这份文件设了打开密码，或者其实是老格式（.doc / .xls / .ppt）改了扩展名，没法转")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise BadDocument("文件已损坏，或者不是真正的 Office 文档") from None
    for info in zf.infolist():
        if info.file_size > MAX_PART_BYTES and info.filename.lower().endswith((".xml", ".rels")):
            raise BadDocument(f"{info.filename} 解压后有 {info.file_size // (1024 * 1024)} MB，太大，不处理")
    return zf


def _parse(zf, name):
    try:
        return ET.fromstring(zf.read(name))
    except KeyError:
        return None
    except (ET.ParseError, zipfile.BadZipFile) as e:
        raise BadDocument(f"文件已损坏（{name}：{e}）") from None


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


# ══════════════════════════════════════
# 去掉外部引用
# ══════════════════════════════════════

def _safe_rels(root):
    """关系表里指向外面的改指到不存在的地方。返回 (新内容, 改了几处)；没有要改的返回 (None, 0)。"""
    rows, changed = [], 0
    for rel in root:
        attrs = dict(rel.attrib)
        external = attrs.get("TargetMode", "").lower() == "external"
        if external and not attrs.get("Type", "").lower().endswith("/hyperlink"):
            attrs["Target"] = _NOWHERE
            changed += 1
        rows.append("<Relationship " + " ".join(f"{k}={quoteattr(v)}" for k, v in attrs.items()) + "/>")
    if not changed:
        return None, 0
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<Relationships xmlns="{_REL_NS}">{"".join(rows)}</Relationships>').encode("utf-8"), changed


_FIELD_TOKENS = re.compile(
    r"""<(?:\w+:)?fldChar\b[^>]*?\bfldCharType\s*=\s*["'](?P<mark>begin|separate|end)["']"""
    r"""|<(?:\w+:)?instrText\b[^>]*(?<!/)>(?P<code>.*?)</(?:\w+:)?instrText>"""
    r"""|<(?:\w+:)?fldSimple\b[^>]*?\binstr\s*=\s*(?P<simple>"[^"]*"|'[^']*')""", re.S)


def _is_external_field(code: str) -> bool:
    words = code.split(None, 1)
    return bool(words) and words[0].upper() in _EXTERNAL_FIELDS


def _safe_fields(text: str):
    """取外部内容的域：指令换成 QUOTE，显示的结果不动。指令可能拆在几段里，拼起来再认。"""
    edits, stack, changed = [], [], 0           # stack：还没结束的域，每个是它的指令各段的位置；None = 指令已经完了

    def settle():
        nonlocal changed
        spans = stack[-1]
        if spans and _is_external_field("".join(text[a:b] for a, b in spans)):
            edits.extend((a, b, " QUOTE " if i == 0 else "") for i, (a, b) in enumerate(spans))
            changed += 1
        stack[-1] = None

    for m in _FIELD_TOKENS.finditer(text):
        mark = m.group("mark")
        if m.group("simple") is not None:
            a, b = m.span("simple")
            if _is_external_field(text[a + 1:b - 1]):
                edits.append((a, b, '" QUOTE "'))
                changed += 1
        elif mark == "begin":
            stack.append([])
        elif mark and stack:
            if stack[-1] is not None:
                settle()
            if mark == "end":
                stack.pop()
        elif mark is None and stack and stack[-1] is not None:
            stack[-1].append(m.span("code"))
    for a, b, new in sorted(edits, reverse=True):
        text = text[:a] + new + text[b:]
    return text, changed


def _decode(data: bytes):
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"
    return data.decode(encoding, errors="surrogateescape"), encoding


def _safe_part(name: str, data: bytes):
    """正文部件里不靠关系表的外部引用。返回 (新内容, 改了几处)。"""
    low = name.lower()
    if low.startswith("word/") and (b"instrText" in data or b"fldSimple" in data or b"mailMerge" in data
                                    or data[:2] in (b"\xff\xfe", b"\xfe\xff")):
        text, encoding = _decode(data)
        text, n = _safe_fields(text)
        # 邮件合并的主文档：打开时要连数据源、问要不要执行 SQL
        text, merges = re.subn(r"<(\w+:)?mailMerge>.*?</\1?mailMerge>", "", text, flags=re.S)
        if n + merges:
            return text.encode(encoding, errors="surrogateescape"), n + merges
    elif (low == "xl/connections.xml" or low.startswith("xl/querytables/")
          or (low.startswith("xl/pivotcache/pivotcachedefinition") and b'type="external"' in data)):
        text, encoding = _decode(data)
        text, n = re.subn(r"""\brefreshOnLoad\s*=\s*["'](?:1|true)["']""", 'refreshOnLoad="0"', text)
        if n:
            return text.encode(encoding, errors="surrogateescape"), n
    return None, 0


def make_safe_copy(data: bytes, dst: str) -> int:
    """把文档内容写到 dst，指向外面的引用去掉。返回去掉了几处；一处都没有时 dst 和原文件一个字节不差。"""
    with open_package(data) as zf:
        names = zf.namelist()
        changed, total = {}, 0
        for name in set(names):
            low = name.lower()
            if low.endswith(".rels"):
                root = _parse(zf, name)
                new, n = _safe_rels(root) if root is not None else (None, 0)
            elif low.endswith(".xml"):
                new, n = _safe_part(name, zf.read(name))
            else:
                continue
            if n:
                changed[name] = new
                total += n
        # 同名部件：各家取哪一个不一样，检查的是这一个、打开的可能是另一个，所以重写成只剩一个
        twice = len({n.lower() for n in names}) != len(names)
        if not changed and not twice:
            with open(dst, "wb") as f:
                f.write(data)
            return 0
        seen = set()
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_STORED) as out:     # 临时副本，不压缩，快
            for name in reversed(names):
                if name.lower() in seen or name.endswith("/"):
                    continue
                seen.add(name.lower())
                out.writestr(name, changed.get(name) or zf.read(name))
        return total


# ══════════════════════════════════════
# 表格里的公式
# ══════════════════════════════════════

# 会联网、连别的程序或外部数据源的函数。新函数在文件里带 _xlfn. / _xlfn._xlws. 前缀，两种写法都认
_EXTERNAL_FUNCS = ("WEBSERVICE", "RTD", "IMAGE", "STOCKHISTORY", "IMPORTTEXT", "IMPORTCSV", "TRANSLATE",
                   "DETECTLANGUAGE", "COPILOT", "PY", "CUBEKPIMEMBER", "CUBEMEMBER", "CUBEMEMBERPROPERTY",
                   "CUBERANKEDMEMBER", "CUBESET", "CUBESETCOUNT", "CUBEVALUE", "SQL.REQUEST", "CALL", "REGISTER.ID")
_FUNC_RE = re.compile(r"(?<![\w.])((?:_xl\w+\.)*)(" + "|".join(re.escape(f) for f in _EXTERNAL_FUNCS)
                      + r")(?![\w.])\s*(\()?", re.I)
_QUOTED_RE = re.compile(r'"(?:[^"]|"")*"|' r"'(?:[^']|'')*'")


def external_source(formula: str) -> str:
    """这个公式会不会去外面取东西；会就返回用的是什么，不会返回空串。**所有判定都在这里。**"""
    bare = _QUOTED_RE.sub("", formula or "")
    while True:
        # 方括号里是列名、别的工作簿的编号，可以嵌套：从里往外去掉
        shorter = re.sub(r"\[[^\[\]]*\]", "", bare)
        if shorter == bare:
            break
        bare = shorter
    for m in _FUNC_RE.finditer(bare):
        if m.group(1) or m.group(3):            # 没带前缀又没跟括号的，是同名的名称 / 工作表
            return m.group(2).upper()
    # 公式里没有 | 这个运算符，只有「=程序名|主题!项目」（DDE，调用别的程序）用它
    return "DDE（=程序名|…）" if "|" in bare else ""


@dataclass
class Sheet:
    name: str
    hidden: bool
    part: str = ""                                  # 在文件里是哪个部件：xl/worksheets/sheet1.xml
    formulas: list = field(default_factory=list)    # [(行, 列, 公式原文；共用公式里后面的格是空串)]
    merged: list = field(default_factory=list)      # ["A1:C1", ...]
    hidden_rows: set = field(default_factory=set)
    dynamic: set = field(default_factory=set)       # 会铺开成好几格的公式（动态数组）在哪一格：{(行, 列)}


@dataclass
class Workbook:
    sheets: list = field(default_factory=list)
    blocked: list = field(default_factory=list)     # [(在哪, 用了什么)]：非空就不能交给 Excel


def cell_position(ref: str):
    """"AB12" → (12, 28)。"""
    m = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?(\d+)", ref or "")
    if not m:
        return 0, 0
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + ord(ch) - 64
    return int(m.group(2)), col


def column_letter(col: int) -> str:
    out = ""
    while col:
        col, rest = divmod(col - 1, 26)
        out = chr(65 + rest) + out
    return out


def _scan_sheet(zf, part, sheet, book, dde_books):
    """逐个元素读工作表：记下公式格和合并单元格，会取外部数据的记进 book.blocked。"""
    row = col = 0
    in_cell = marked = False
    with zf.open(part) as f:
        for event, el in ET.iterparse(f, events=("start", "end")):
            tag = _local(el.tag)
            if event == "start":
                if tag == "row":
                    row, col = int(el.get("r") or row + 1), 0
                    if el.get("hidden") in ("1", "true"):
                        sheet.hidden_rows.add(row)
                elif tag == "c":
                    in_cell, marked = True, bool(el.get("cm"))
                    at = cell_position(el.get("r"))
                    col = at[1] or col + 1          # 地址可以省略，按顺序数
                continue
            if tag == "f" and in_cell:
                text = el.text or ""
                sheet.formulas.append((row, col, text))
                if marked and el.get("t") == "array":
                    sheet.dynamic.add((row, col))
                used = external_source(text)
                if not used and any(re.search(rf"\[{n}\]!", text) for n in dde_books):
                    used = "DDE（=程序名|…）"
                if used:
                    book.blocked.append((f"「{sheet.name}」{column_letter(col)}{row}", used))
            elif tag in ("f", "formula", "formula1", "formula2"):
                used = external_source(el.text or "")
                if used:
                    book.blocked.append((f"「{sheet.name}」的条件格式或数据验证", used))
            elif tag == "mergeCell":
                sheet.merged.append(el.get("ref", ""))
            elif tag == "c":
                in_cell = False
            elif tag == "row":
                el.clear()


def scan_workbook(data: bytes) -> Workbook:
    """扫一遍表格的公式。blocked 非空 = 里面有会联网 / 取外部数据的公式，不能交给 Excel 或 LibreOffice 打开。"""
    book = Workbook()
    with open_package(data) as zf:
        root = _parse(zf, "xl/workbook.xml")
        rels = _parse(zf, "xl/_rels/workbook.xml.rels")
        if root is None or rels is None:
            raise BadDocument("不是有效的 Excel 文件（缺少 xl/workbook.xml）")
        targets = {}
        for rel in rels:
            target = rel.get("Target", "")
            targets[rel.get("Id")] = (target.lstrip("/") if target.startswith("/")
                                      else posixpath.normpath(posixpath.join("xl", target)))
        names = set(zf.namelist())

        def rel_id(el):
            return next((v for k, v in el.attrib.items() if k.endswith("}id")), "")

        if any(n.lower().startswith("xl/macrosheets/") for n in names):
            # 「禁用宏」的设置管不住 Excel 4.0 宏表
            book.blocked.append(("工作簿", "Excel 4.0 宏表"))
        dde_books = []
        links = [el for el in root.iter() if _local(el.tag) == "externalReference"]
        for n, el in enumerate(links, 1):
            part = targets.get(rel_id(el), "")
            if part in names and b"ddeLink" in zf.read(part):
                dde_books.append(n)
        for el in root.iter():
            if _local(el.tag) == "definedName":
                used = external_source(el.text or "")
                if used:
                    book.blocked.append((f"名称「{el.get('name', '')}」", used))
        try:
            for el in root.iter():
                if _local(el.tag) != "sheet":
                    continue
                part = targets.get(rel_id(el), "")
                sheet = Sheet(el.get("name", ""), el.get("state", "visible") != "visible", part)
                if part.lower().startswith("xl/worksheets/") and part in names:
                    _scan_sheet(zf, part, sheet, book, dde_books)
                    book.sheets.append(sheet)
        except (ET.ParseError, ValueError) as e:
            raise BadDocument(f"文件已损坏（{e}）") from None
        if dde_books and not book.blocked:
            book.blocked.append(("工作簿", "DDE 链接"))
        for name in names:
            if name.lower().startswith("xl/tables/"):
                for el in _parse(zf, name).iter():
                    if _local(el.tag) in ("calculatedColumnFormula", "totalsRowFormula"):
                        used = external_source(el.text or "")
                        if used:
                            book.blocked.append((f"表「{name.rsplit('/', 1)[-1]}」的列公式", used))
    return book
