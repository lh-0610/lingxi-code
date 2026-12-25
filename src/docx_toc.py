"""Word 目录：没有就加一个，有就照现在的标题重新做。

目录在文件里是一个域，后面跟着上次算好的几行字，标题改了它不会自己变，要在 Word 里按 F9。这里直接把那几行写对：
标题从正文里取，每个标题加一个书签；**页码问 Word**——把写好目录的副本只读打开，问每个书签在第几页，再填进去。
不让 Word 存盘：打开的是去掉了外部引用的副本，存出来的不是原来的文件。没装 Word 就不写页码，说清楚要按 F9。
"""
from __future__ import annotations

import io
import os
import re
import shutil
import tempfile
from copy import deepcopy

from .doc_writers import DocError
from .doc_template import _FALLBACK
from .docx_edit import _W, _anchor, _field, _make, _runs, _text, text_of
from .paths import logger

TIMEOUT_S = 90
_CODE = re.compile(r'\s*TOC\b(?P<rest>.*)', re.I | re.S)


def _level(p, styles) -> int:
    """标题的级别；不是标题是 0，明说是正文的是 10。段落自己写的大纲级别优先，再看样式和它的上级。"""
    own = p.find(f"{_W}pPr/{_W}outlineLvl")
    if own is not None:
        return int(own.get(_W + "val")) + 1
    ref, seen = p.find(f"{_W}pPr/{_W}pStyle"), set()
    name = ref.get(_W + "val") if ref is not None else None
    while name and name not in seen and name in styles:
        seen.add(name)
        style = styles[name]
        title = style.find(_W + "name")
        if m := re.fullmatch(r"(?:heading|标题) ?([1-9])", (title.get(_W + "val") if title is not None else "").lower()):
            return int(m[1])
        level = style.find(f"{_W}pPr/{_W}outlineLvl")
        if level is not None:
            return int(level.get(_W + "val")) + 1
        base = style.find(_W + "basedOn")
        name = base.get(_W + "val") if base is not None else None
    return 0


def _old(doc) -> tuple:
    """现在的目录：(从哪一段, 到哪一段, 域代码, 开头那个 run, 结尾那个 run)。没有是 (None, None, "", None, None)。

    `\\c`、`\\a` 的是图目录、表目录，不是它。域代码可能分在几个 run 里，看到分隔处才算完。"""
    depth, first, code, opened = 0, None, "", (None, None)
    for p in doc.element.body.iter(_W + "p"):
        for run in _runs(p):
            for el in run:
                kind = el.get(_W + "fldCharType") if el.tag == _W + "fldChar" else ""
                if kind and depth == 1 and first is None and (m := _CODE.match(code)) and not re.search(r"\\[ac]\b", m["rest"], re.I):
                    first = opened[0]
                if kind == "begin":
                    depth += 1
                    if depth == 1:
                        opened, code = (p, run), ""
                elif kind == "end":
                    depth = max(depth - 1, 0)
                    if first is not None and depth == 0:
                        return first, p, code, opened[1], run
                elif el.tag == _W + "instrText" and depth == 1 and first is None:
                    code += el.text or ""
    return None, None, "", None, None


def _take_out(inside, first, last, begin, end) -> bool:
    """去掉旧目录。它头一段前面、最后一段后面可能还连着别的字，段落上还可能挂着分节：那些不是目录，留着。返回头一段前面有没有字。"""
    before = False
    for p in inside:
        kids = [c for c in p if c.tag != _W + "pPr"]
        inner = lambda run: next((i for i, c in enumerate(kids) if c is run or run in c.iter(run.tag)), None)       # noqa: E731  域可能包在链接里
        start = inner(begin) if p is first else 0
        stop = inner(end) if p is last else len(kids) - 1
        for c in kids[start:stop + 1]:
            p.remove(c)
        left = [c for c in p if c.tag != _W + "pPr"]
        has = bool(text_of(p).strip()) or any(c.tag.endswith(("}drawing", "}pict")) or c.tag == _W + "br" and c.get(_W + "type") for c in p.iter())
        before |= p is first and has and bool(kids[:start])
        if not has and p.find(f"{_W}pPr/{_W}sectPr") is None:
            p.getparent().remove(p)
        elif not left or not has:                        # 只剩分节：别带着目录的样子占一行
            for c in left:
                p.remove(c)
    return before


def put(doc, before: str, levels, should_stop=None) -> str:
    first, last, code, begin, end = _old(doc)
    if levels in (None, ""):
        m = re.search(r'\\o\s*"\d-(\d)"', code)
        levels = int(m[1]) if m else 3
    if isinstance(levels, bool) or not isinstance(levels, int) or not 1 <= levels <= 9:
        raise DocError(f"levels 是目录收到第几级标题，写 1–9，收到 {levels!r}")
    styles = {s.get(_W + "styleId"): s for s in doc.styles.element.iter(_W + "style")}
    inside = set()
    if first is not None:
        if first.getparent() is not last.getparent():
            raise DocError("现在的目录跨在不同的地方（可能在表格里），改不了，请用户在 Word 里右键更新")
        p = first
        while p is not None:
            inside.add(p)
            if p is last:
                break
            p = p.getnext()
    # 表格里、文本框里的标题也算，和 Word 一样；文本框存了两份，只取一份
    heads = [(p, n) for p in doc.element.body.iter(_W + "p") if 0 < (n := _level(p, styles)) <= levels and text_of(p).strip() and next(p.iterancestors(_FALLBACK), None) is None]
    if not heads:
        raise DocError("正文里没有标题（用标题样式的段落），做不出目录")

    names = [_bookmark(doc, p, n) for n, (p, _level_) in enumerate(heads, 1)]
    looks = {}
    for p in sorted(inside, key=lambda e: e.getparent().index(e)):
        style = p.find(f"{_W}pPr/{_W}pStyle")
        label = styles.get(style.get(_W + "val")) if style is not None else None
        label = label.find(_W + "name").get(_W + "val").lower() if label is not None else ""
        if m := re.fullmatch(r"toc (\d)", label):
            looks.setdefault(int(m[1]), deepcopy(p.find(_W + "pPr")))
    made, shown = [], []
    for (p, level), name in zip(heads, names):
        entry = _make("p")
        look = looks.get(level)
        entry.append(deepcopy(look) if look is not None else _entry_look(doc, level))
        link = _make("hyperlink", anchor=name, history="1")
        for piece in (_text(text_of(p).strip()), _make("tab")):
            run = _make("r")
            run.append(piece)
            link.append(run)
        number = _field(f"PAGEREF {name} \\h", "", None)
        shown.append(next(number[3].iter(_W + "t")))
        for run in number:
            link.append(run)
        entry.append(link)
        made.append(entry)
    opening = _field(code.strip() if code else f'TOC \\o "1-{levels}" \\h \\z \\u', "", None)
    if code:
        opening[1].find(_W + "instrText").text = re.sub(r'(\\o\s*"\d-)\d"', rf'\g<1>{levels}"', code)
    at = 1 if made[0].find(_W + "pPr") is not None else 0
    for run in reversed(opening[:3]):
        made[0].insert(at, run)
    closing = _make("p")
    closing.append(opening[4])
    made.append(closing)

    if first is not None:
        spot = _make("p")                                # 先占着位置：头一段可能会去掉
        first.addprevious(spot)
        if _take_out(sorted(inside, key=lambda e: e.getparent().index(e)), first, last, begin, end):
            first.addnext(spot)
        for el in made:
            spot.addprevious(el)
        spot.getparent().remove(spot)
        said = f"目录按现在的标题重做了（{len(heads)} 条）"
    else:
        ready = None if before else next((p for p in doc.element.body.iterchildren(_W + "p") if re.sub(r"\s", "", text_of(p)) == "目录"), None)
        if ready is not None:                            # 已经写好「目录」两个字、等着放的
            for el in reversed(made):
                ready.addnext(el)
        place = _anchor(doc, before)[0] if before else next((p for p, _n in heads if p.getparent() is doc.element.body), doc.element.body[0])
        title = _make("p")
        ppr = _make("pPr")
        ppr.append(_make("jc", val="center"))
        title.append(ppr)
        run = _make("r")
        rpr = _make("rPr")
        for el in (_make("b"), _make("sz", val="32")):
            rpr.append(el)
        run.append(rpr)
        run.append(_text("目录"))
        title.append(run)
        for el in [title, *made] if ready is None else ():
            place.addprevious(el)
        said = f"加了目录（{len(heads)} 条，收到第 {levels} 级标题）"
    pages, why = _pages(doc, names, should_stop)
    for t, name in zip(shown, names):
        t.text = str(pages.get(name, ""))
    return said + (f"；页码没填上（{why}），请用户在 Word 里点一下目录按 F9" if why else "，页码是 Word 排出来的")


def _bookmark(doc, p, n) -> str:
    """标题上的书签。Word 自己加过的就用它的。"""
    for el in p.iter(_W + "bookmarkStart"):
        if (el.get(_W + "name") or "").startswith("_Toc"):
            return el.get(_W + "name")
    used = {el.get(_W + "name") for el in doc.element.iter(_W + "bookmarkStart")}
    ids = [int(v) for el in doc.element.iter(_W + "bookmarkStart") if (v := el.get(_W + "id") or "").isdigit()]
    number = 100000000 + n
    while f"_Toc{number}" in used:
        number += 1000
    start, end = _make("bookmarkStart", id=max(ids, default=0) + 1, name=f"_Toc{number}"), _make("bookmarkEnd", id=max(ids, default=0) + 1)
    ppr = p.find(_W + "pPr")
    p.insert(0, start) if ppr is None else ppr.addnext(start)
    p.append(end)
    return f"_Toc{number}"


def _entry_look(doc, level):
    """目录一行的样子：缩进一级比一级多，页码靠右、中间用点连起来。文档里有「TOC n」样式的带上。"""
    section = doc.sections[0]
    width = int(((section.page_width or 7560310) - (section.left_margin or 1143000) - (section.right_margin or 1143000)) / 635)          # 没写的按 A4、默认边距
    ppr = _make("pPr")
    for s in doc.styles.element.iter(_W + "style"):
        name = s.find(_W + "name")
        if name is not None and name.get(_W + "val").lower() == f"toc {level}":
            ppr.append(_make("pStyle", val=s.get(_W + "styleId")))
    tabs = _make("tabs")
    tabs.append(_make("tab", val="right", leader="dot", pos=width))
    ppr.append(tabs)
    ppr.append(_make("ind", left=420 * (level - 1)))
    return ppr


def _pages(doc, names, should_stop) -> tuple:
    """({书签: 第几页}, 没问成的原因)。"""
    from . import office_host
    from .doc_sanitize import make_safe_copy
    if not office_host.installed("Word"):
        return {}, "没装 Word"
    workdir = tempfile.mkdtemp(prefix="lingxi_toc_")
    try:
        buf = io.BytesIO()
        doc.save(buf)
        src = os.path.join(workdir, "doc.docx")
        make_safe_copy(buf.getvalue(), src)

        def work(word):
            opened = word.get("Documents").call("Open", src, False, True, False, "-", "-", False, "-", "-", 0, word.SKIP, False)
            try:
                opened.call("Repaginate")
                marks = opened.get("Bookmarks")
                marks.put("ShowHidden", True)            # _Toc 开头的是藏着的书签
                return {name: int(marks.call("Item", name).get("Range").get("Information", 1)) for name in names}         # 1：印在页脚上的那个页码
            finally:
                opened.call("Close", 0)
        return office_host.run("Word", work, TIMEOUT_S, should_stop), ""
    except office_host.Stopped:
        raise DocError("已停止：用户停止了，文件没有写") from None
    except Exception as e:
        logger.info(f"问目录页码没成: {type(e).__name__}: {e}")
        return {}, "Word 没排成"
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
