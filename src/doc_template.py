"""往 Word / PPT 模板里填内容：{{姓名}} 换成字，{{*品名}} 所在的表格行有几条就重复几行。

直接改包里的 XML，不经 python-docx：没碰到的部件一个字节不动，几百份也快（模板只解析一次）。一个 {{字段}} 在文件里常常
被拆成好几截（拼写检查、改过一个字），要按整段的文字找，换上去的字用开头那一截的格式。
Word 的邮件合并域（插入合并域）先换成 {{域名}} 再填；它记着的数据源也去掉，不然每份打开都要问一次。
"""
from __future__ import annotations

import datetime as _dt
import io
import re
import zipfile
from copy import deepcopy
from dataclasses import dataclass

from . import number_text
from .doc_writers import DocError

MARK = "{{}}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_PARTS = re.compile(r"word/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml|ppt/(?:slides|notesSlides)/[^/]+\.xml")
_MERGE = re.compile(r'\s*MERGEFIELD\s+(?:"([^"]+)"|(\S+))', re.I)
_MERGE_IN = re.compile(r"\bMERGEFIELD\b", re.I)
_LOOSE = "\u2060"                 # 邮件合并域带来的格式：值对不上格式时照字写，不算错
_MAX_PART = 64 * 1024 * 1024


@dataclass(frozen=True)
class Spot:
    """模板里的一个 {{字段}}。"""
    name: str
    star: bool                   # {{*字段}}：所在的那一行按明细重复
    fmt: str                     # {{金额|#,##0.00}}
    start: int = 0
    stop: int = 0


class Template:
    def __init__(self, data: bytes, ext: str, mark: str = MARK):
        from lxml import etree
        self.ext, self.find = ext, _finder(mark)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if any(i.file_size > _MAX_PART for i in z.infolist()):
                    raise DocError("模板里有太大的部件，没有填")
                self.files = [(i, z.read(i.filename)) for i in z.infolist()]
        except zipfile.BadZipFile:
            raise DocError("模板打不开，可能损坏了，或者是加了密码的") from None
        self.files = [(info, _as_document(info.filename, raw)) for info, raw in self.files]
        self.trees, self.every = {}, []                  # 有字段的、全部的
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        for info, raw in self.files:
            if _PARTS.fullmatch(info.filename):
                tree = etree.fromstring(raw, parser)
                _plain_fields(tree, mark)
                self.every.append(tree)
                if any(self.spots(p) for p in _paragraphs(tree)):
                    self.trees[info.filename] = tree

    def spots(self, paragraph) -> list:
        text = "".join(t.text or "" for t in _texts(paragraph))
        return [Spot(m["name"].strip(), bool(m["star"]), (m["fmt"] or "").strip(), m.start(), m.end()) for m in self.find.finditer(text)]

    def names(self) -> dict:
        """{(字段, 是不是明细): 出现几次}，照文档里的先后。"""
        out = {}
        for tree in self.trees.values():
            for p in _paragraphs(tree):
                if next(p.iterancestors(_FALLBACK), None) is None:          # 文本框存了两份，给老版本看的那份不数
                    for spot in self.spots(p):
                        out[spot.name, spot.star] = out.get((spot.name, spot.star), 0) + 1
        return out

    def fill(self, values: dict, items=()) -> bytes:
        """values：{字段: 值}；items：明细，一条一个 {字段: 值}。"""
        from lxml import etree
        done = {}
        for name, tree in self.trees.items():
            tree = deepcopy(tree)
            self._repeat(tree, items)
            for p in _paragraphs(tree):
                self._put(p, values)
            done[name] = etree.tostring(tree, xml_declaration=True, encoding="UTF-8", standalone=True)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for info, raw in self.files:
                z.writestr(info.filename, done.get(info.filename, raw))
        return out.getvalue()

    def _repeat(self, tree, items):
        blocks, seen = [], set()
        for p in _paragraphs(tree):
            if any(s.star for s in self.spots(p)):
                row = next((a for a in p.iterancestors() if a.tag in (_W + "tr", _A + "tr")), p)          # 不在表格里的：重复这一段
                if row not in seen:
                    seen.add(row)
                    if blocks and blocks[-1][-1].getnext() is row and row.tag == blocks[-1][-1].tag:       # 一条明细占两行的，两行一起重复
                        blocks[-1].append(row)
                    else:
                        blocks.append([row])
        for block in blocks:
            last = block[-1]
            for item in list(items) or [{}]:             # 一条都没有：留一行空的
                for row in block:
                    new = deepcopy(row)
                    _fresh(new)
                    last.addnext(new)
                    last = new
                    for p in [new] if new.tag in (_W + "p", _A + "p") else _paragraphs(new):
                        self._put(p, item, star=True, empty=not items)
            for row in block:
                row.getparent().remove(row)

    def _put(self, paragraph, values, star=False, empty=False):
        spots = [s for s in self.spots(paragraph) if s.star == star]
        if spots:
            texts = _texts(paragraph)
            splice(texts, [(s.start, s.stop, "" if empty else text_of(values.get(s.name), s.fmt)) for s in spots])
            for t in texts:
                if "\n" in (t.text or ""):
                    _break_lines(t)


def as_document(data: bytes) -> bytes:
    """模板格式（.dotx / .potx）→ 普通文档，python-docx / python-pptx 才肯打开。"""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info.filename, _as_document(info.filename, src.read(info.filename)))
    return out.getvalue()


def _finder(mark: str):
    mark = "".join(mark.split())
    half = len(mark) // 2
    if not mark or len(mark) % 2 or mark[:half] == mark[half:]:
        raise DocError(f"mark 要写成一对符号，如 {{{{}}}} 或 【】，收到 {mark!r}")
    a, b = re.escape(mark[:half]), re.escape(mark[half:])
    inside = rf"(?!{a}|{b})[^\n]"
    return re.compile(rf"{a}\s*(?P<star>[*＊]?)\s*(?P<name>(?:{inside})+?)\s*(?:\|(?P<fmt>(?:{inside})*))?{b}")


def _as_document(name, raw):
    """.dotx / .potx 和普通文档只差一句「我是模板」；邮件合并的数据源设置去掉。"""
    if name == "[Content_Types].xml":
        return raw.replace(b"wordprocessingml.template.main+xml", b"wordprocessingml.document.main+xml").replace(b"presentationml.template.main+xml", b"presentationml.presentation.main+xml")
    if name == "word/settings.xml":
        return re.sub(rb"<w:mailMerge>.*?</w:mailMerge>", b"", raw, flags=re.S)
    return raw


def _paragraphs(tree) -> list:
    return [p for p in tree.iter(_W + "p", _A + "p")]


def _texts(paragraph) -> list:
    """这一段自己的文字；锚在这一段里的文本框另有自己的段落，不算进来。"""
    tag = _W + "p" if paragraph.tag == _W + "p" else _A + "p"
    return [t for t in paragraph.iter(_W + "t", _A + "t") if next(t.iterancestors(tag), None) is paragraph]


def splice(texts, spans) -> None:
    """texts 是一段里的几截文字，连起来数的第 start–stop 个字换成 new。换上的字放在开头那一截里。"""
    parts = [t.text or "" for t in texts]
    for start, stop, new in sorted(spans, reverse=True):
        at, fresh = 0, True
        for k, part in enumerate(parts):
            a, b = max(start - at, 0), min(stop - at, len(part))
            at += len(part)
            if a < b:
                parts[k] = part[:a] + (new if fresh else "") + part[b:]
                fresh = False
    for t, part in zip(texts, parts):
        if (t.text or "") != part:
            t.text = part
            if t.tag == _W + "t":
                t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _break_lines(t) -> None:
    """值里的换行：Word 是同一截里的 <w:br/>，PPT 要拆成几截，中间放 <a:br/>。"""
    lines = t.text.split("\n")
    t.text = lines[0]
    if t.tag == _W + "t":
        for line in reversed(lines[1:]):
            more = deepcopy(t)
            more.text, more.tail = line, None
            t.addnext(more)
            t.addnext(t.makeelement(_W + "br", {}))
        return
    run = t.getparent()
    for line in reversed(lines[1:]):
        more = deepcopy(run)
        more.find(_A + "t").text, more.tail = line, None
        run.addnext(more)
        br = run.makeelement(_A + "br", {})
        if run.find(_A + "rPr") is not None:
            br.append(deepcopy(run.find(_A + "rPr")))
        run.addnext(br)


def _fresh(row) -> None:
    """复制出来的行去掉只能有一个的编号。"""
    for el in row.iter():
        if not isinstance(el.tag, str):
            continue
        for key in [k for k in el.attrib if k.endswith(("}paraId", "}textId"))]:
            del el.attrib[key]
    for ext in [e for e in row.iter(_A + "extLst") if e.getparent().tag == _A + "tr"]:
        ext.getparent().remove(ext)


def _plain_fields(tree, mark) -> None:
    """邮件合并域 → {{域名}}，显示的样子留用。"""
    a, b = mark[:len(mark) // 2], mark[len(mark) // 2:]

    def name_of(code):
        m = _MERGE.match(code)
        if not m:
            if _MERGE_IN.search(code):                   # { IF { MERGEFIELD 性别 } = "女" "女士" "先生" }：不会算，填出来每份都是模板里那个
                raise DocError(f"模板里有条件域（{' '.join(code.split())[:80]}），这里算不了，填出来每一份都会是模板里原来那几个字。"
                               f"把它换成 {a}称呼{b} 这样的字段，在名单里加一列写好")
            return None
        if re.search(r"\\\*\s*(chinesenum|dbchar|dbnum)", code, re.I):
            raise DocError(f"「{m[1] or m[2]}」这个域要写成中文数字，换成 {a}{m[1] or m[2]}|大写{b} 再填")
        fmt = re.search(r'\\[#@]\s*(?:"([^"]*)"|(\S+))', code)            # 域自己带的数字、日期格式
        # 打个记号（_LOOSE）：域里的格式是给数和日期的，碰上「长期」「面议」照字写，Word 也是这样；Word 的 % 不乘 100
        return (m[1] or m[2]) + (f"|{_LOOSE}{(fmt[1] or fmt[2]).replace('%', chr(34) + '%' + chr(34))}" if fmt else "")
    for field in list(tree.iter(_W + "fldSimple")):
        name = name_of(field.get(_W + "instr") or "")
        runs = field.findall(_W + "r")
        if name and runs:
            _only_text(runs[0], a + name + b)
            field.addprevious(runs[0])
            field.getparent().remove(field)
    for p in tree.iter(_W + "p"):
        runs, inside, depth = [r for r in p.iter(_W + "r") if next(r.iterancestors(_W + "p"), None) is p], [], 0
        for run in runs:
            kinds = [c.get(_W + "fldCharType") for c in run.iter(_W + "fldChar")]
            depth += kinds.count("begin")
            if depth:
                inside.append(run)
            depth -= kinds.count("end")
            if inside and depth == 0:
                code = "".join(t.text or "" for r in inside for t in r.iter(_W + "instrText"))
                if name := name_of(code):
                    shown = next((r for r in inside if r.find(_W + "t") is not None), inside[0])
                    _only_text(shown, a + name + b)
                    for r in inside:
                        if r is not shown:
                            r.getparent().remove(r)
                inside = []


def _only_text(run, text) -> None:
    for child in list(run):
        if child.tag != _W + "rPr":
            run.remove(child)
    t = run.makeelement(_W + "t", {})
    t.text = text
    run.append(t)


def text_of(value, fmt="") -> str:
    """一个值写成字。value 可以是 (值, 它在表格里的数字格式)。"""
    own = "General"
    if isinstance(value, tuple):
        value, own = value
    if value is None:
        return ""
    loose, fmt = fmt.startswith(_LOOSE), fmt.removeprefix(_LOOSE)
    if fmt:
        plain, value = value, _typed(value, number_text.is_date(fmt))
        if loose and isinstance(plain, str) and (isinstance(value, str) or number_text.is_date(fmt) != isinstance(value, (_dt.date, _dt.time, _dt.timedelta))):
            return plain
        if fmt == "大写":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise DocError(f"「{value}」不是数字，写不成大写金额")
            try:
                return number_text.amount(value)
            except ValueError as e:
                raise DocError(str(e)) from None
        if number_text.is_date(fmt) and not isinstance(value, (_dt.date, _dt.time, _dt.timedelta)):
            raise DocError(f"「{value}」不是日期，不能按 {fmt} 写")
        return number_text.show(value, fmt)
    return number_text.show(value, own).strip() if not isinstance(value, str) else value.replace("\r\n", "\n").replace("\r", "\n")


def _typed(value, dated):
    """写成文字的数和日期，要按格式写时先认出来。"""
    if not isinstance(value, str):
        return value
    from .table_load import to_date, to_number
    got = to_date(value, compact=True) if dated else to_number(value)
    return value if got is None else got


def file_name(text: str) -> str:
    """值要放进文件名：去掉不能用的字。"""
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", text).strip(" .")[:80]
    return "_" + text if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", text) else text
