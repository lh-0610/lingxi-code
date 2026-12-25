"""修改已有的 Word：换字、插删段落、表格增删行、填空格子、批注、页眉页脚、目录；可以留痕（修订模式）。

- **留痕**（`Marks`）：改的地方用 Word 自己的修订标记（w:ins / w:del），用户在 Word 里逐条接受或拒绝。文档本身开着修订的
  （settings 里 trackRevisions），不管有没有要求都留痕——在 Word 里改也会留。只标真正变了的那几个字，数字和英文单词不拆开。
- 不留痕时直接改，和以前一样：换上去的字沿用开头那几个字的格式。
- **目录**（`docx_toc.py`）放在最后做：别的改完了，标题和页码才定得下来。
"""
from __future__ import annotations

import datetime as _dt
import io
import re
from copy import deepcopy

from .doc_template import _FALLBACK, _texts, splice
from .doc_writers import DocError, _docx_add_blocks, _docx_all_paragraphs, _Like, md_blocks

AUTHOR, INITIALS = "灵犀", "灵"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
_W15 = "{http://schemas.microsoft.com/office/word/2012/wordml}"
OPS = ("replace", "insert_after", "insert_before", "delete", "append", "fill_cell", "add_rows", "delete_row", "comment", "header", "footer", "toc")


def _make(tag, **attrs):
    from docx.oxml import OxmlElement
    el = OxmlElement(f"w:{tag}")
    for key, value in attrs.items():
        el.set(_W + key, str(value))
    return el


def text_of(p) -> str:
    return "".join(t.text or "" for t in _texts(p))


# ── 留痕 ──────────────────────────────────────────────

class Marks:
    """on 是 False 时，加的就是加了，删的就是删了。"""

    def __init__(self, doc, on: bool):
        self.on = on or doc.settings.element.find(_W + "trackRevisions") is not None
        self.when = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.next = 1 + max((int(v) for el in doc.element.iter(_W + "ins", _W + "del", _W + "moveFrom", _W + "moveTo", _W + "rPrChange", _W + "pPrChange") if (v := el.get(_W + "id") or "").isdigit()), default=0)
        self.count = 0

    def _tag(self, kind):
        self.next += 1
        self.count += 1
        return _make(kind, id=self.next, author=AUTHOR, date=self.when)

    def added_run(self, run) -> None:
        """刚放进去的一截字。放在别人加的那一段修订中间的，把那段从这里切开：修订不套修订。"""
        if not self.on:
            return
        outer = run.getparent()
        mark = self._tag("ins")
        if outer.tag != _W + "ins":
            run.addprevious(mark)
        else:
            rest = _make("ins")
            rest.attrib.update(outer.attrib)
            for later in list(run.itersiblings()):
                rest.append(later)
            outer.addnext(mark)
            if len(rest):
                mark.addnext(rest)
            if len(outer) == 1:                          # 只剩 run 自己，马上要搬走
                outer.addprevious(mark)
                outer.getparent().remove(outer)
        mark.append(run)

    def drop_run(self, run) -> None:
        outer = run.getparent()
        if not self.on or outer.tag == _W + "ins" and outer.get(_W + "author") == AUTHOR:         # 自己刚加的，删掉就是没加过
            outer.remove(run)
            if outer.tag == _W + "ins" and not len(outer):
                outer.getparent().remove(outer)
            return
        mark = self._tag("del")
        run.addprevious(mark)
        mark.append(run)
        for t in run.findall(_W + "t") + run.findall(_W + "instrText"):          # 文本框里的字跟着整个框走，不改
            t.tag = _W + ("delText" if t.tag == _W + "t" else "delInstrText")

    def _paragraph(self, p, kind) -> None:
        """段落末尾的回车也是一处改动，不标的话接受以后会剩一个空行。"""
        ppr = p.get_or_add_pPr()
        rpr = ppr.find(_W + "rPr")
        if rpr is None:
            rpr = _make("rPr")
            later = next((c for c in ppr if c.tag in (_W + "sectPr", _W + "pPrChange")), None)
            ppr.append(rpr) if later is None else later.addprevious(rpr)
        rpr.insert(0, self._tag(kind))

    def added(self, el) -> None:
        """刚插进去的一段或一个表格。"""
        if not self.on:
            return
        for tr in [el] if el.tag == _W + "tr" else el.iter(_W + "tr"):
            trpr = tr.find(_W + "trPr")
            if trpr is None:
                trpr = _make("trPr")
                before = tr.find(_W + "tblPrEx")
                tr.insert(0, trpr) if before is None else before.addnext(trpr)
            trpr.append(self._tag("ins"))
        for p in _paragraphs_of(el):
            self._paragraph(p, "ins")
            for run in _runs(p):
                self.added_run(run)

    def drop(self, el) -> None:
        """整段或表格的整行不要了。"""
        if not self.on:
            el.getparent().remove(el)
            return
        if el.tag == _W + "tr":
            trpr = el.find(_W + "trPr")
            if trpr is None:
                trpr = _make("trPr")
                before = el.find(_W + "tblPrEx")
                el.insert(0, trpr) if before is None else before.addnext(trpr)
            trpr.append(self._tag("del"))
        for p in _paragraphs_of(el):
            for run in _runs(p):
                self.drop_run(run)
            self._paragraph(p, "del")


def _paragraphs_of(el) -> list:
    """一段，或者表格一行里的各段。文本框是一整件东西，框里的段落不算。"""
    return [p for p in el.iter(_W + "p") if next(p.iterancestors(_W + "txbxContent"), None) is None]


def _runs(p) -> list:
    """这一段自己的、还没被删掉的各截。"""
    return [r for r in p.iter(_W + "r") if next(r.iterancestors(_W + "p"), None) is p and next(r.iterancestors(_W + "del", _W + "moveFrom"), None) is None]


def _isolate(p, start, stop) -> list:
    """把第 start–stop 个字单独切成几截（w:r），格式照旧。返回这几截。"""
    out, at = [], 0
    for t in _texts(p):
        size = len(t.text or "")
        a, b = max(start - at, 0), min(stop - at, size)
        at += size
        if a >= b:
            continue
        run = next(t.iterancestors(_W + "r"))
        for other in [c for c in run if c.tag != _W + "rPr"]:           # 一截里还有别的（换行、制表符、图）：各自分开
            if other is t or t in other.iterdescendants():
                break
            before = _beside(run, [other])
            run.addprevious(before)
        after = [c for c in run if c.tag != _W + "rPr" and c is not t]
        if after:
            run.addnext(_beside(run, after))
        text = t.text
        for side, piece in (("before", text[:a]), ("after", text[b:])):
            if piece:
                new = _beside(run, [_text(piece)])
                run.addprevious(new) if side == "before" else run.addnext(new)
        t.text = text[a:b]
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        out.append(run)
    return out


def _beside(run, children):
    new = _make("r")
    if run.find(_W + "rPr") is not None:
        new.append(deepcopy(run.find(_W + "rPr")))
    for c in children:
        new.append(c)
    return new


def _text(text):
    t = _make("t")
    t.text = text
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return t


def _words(text) -> list:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9.,%]*|.", text, re.S)


def _trim(old, new) -> tuple:
    """两头一样的字不标。返回 (开头一样几个字, 结尾一样几个字)。"""
    a, b = _words(old), _words(new)
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    m = 0
    while m < min(len(a), len(b)) - n and a[-1 - m] == b[-1 - m]:
        m += 1
    return sum(map(len, a[:n])), sum(map(len, a[len(a) - m:]))


def swap_text(p, start, stop, new, marks) -> None:
    """一段里第 start–stop 个字换成 new。"""
    if not marks.on:
        splice(_texts(p), [(start, stop, new)])
        return
    old = text_of(p)[start:stop]
    head, tail = _trim(old, new)
    start, stop, new = start + head, stop - tail, new[head:len(new) - tail]
    if start < stop:
        gone = _isolate(p, start, stop)
        beside = gone[-1]
    else:                                                # 只加不删：挨着前面（或后面）那个字
        gone = []
        beside = _isolate(p, start - 1, start)[0] if start else _isolate(p, 0, 1)[0]
    if new:
        fresh = _beside(beside, [_text(new)])
        beside.addnext(fresh) if gone or start else beside.addprevious(fresh)
        marks.added_run(fresh)
    for run in gone:
        marks.drop_run(run)


# ── 找地方 ────────────────────────────────────────────

def _anchor(doc, anchor, allow_many=False):
    """正文里（不含表格）含这段原文的段落。"""
    if not anchor:
        raise DocError("要给 anchor（目标段落里的一段原文）")
    hits = [p for p in doc.element.body.iterchildren(_W + "p") if anchor in text_of(p)]
    if not hits:
        raise DocError(f"正文里没找到含「{anchor}」的段落（表格里的段落不算锚点）")
    if len(hits) > 1 and not allow_many:
        raise DocError(f"含「{anchor}」的段落有 {len(hits)} 个，把 anchor 写长一点，让它只对上一个")
    return hits


def _row(doc, anchor):
    if not anchor:
        raise DocError("要给 anchor（那一行里的一段原文）")
    hits = []
    for tr in doc.element.body.iter(_W + "tr"):
        if anchor in "\n".join(text_of(p) for p in tr.iter(_W + "p") if next(p.iterancestors(_W + "tr")) is tr):
            hits.append(tr)
    if len(hits) != 1:
        raise DocError(f"表格里没有含「{anchor}」的行" if not hits else f"表格里含「{anchor}」的行有 {len(hits)} 个，把 anchor 写长一点")
    return hits[0]


# ── 各种改动 ──────────────────────────────────────────

def _replace(doc, ch, marks, _tools) -> str:
    find, new, every = str(ch.get("find") or ""), "" if ch.get("with") is None else str(ch["with"]), bool(ch.get("all"))
    if not find:
        raise DocError("replace 要给 find（要找的原文）")
    paragraphs = _docx_all_paragraphs(doc)
    total = sum(text_of(p).count(find) for p in paragraphs if next(p.iterancestors(_FALLBACK), None) is None)       # 文本框存了两份，只数一份
    if not total:
        raise DocError(f"文档里没找到「{find}」（只在同一段落里找；文字被拆到两个段落就找不到）")
    if total > 1 and not every:
        raise DocError(f"「{find}」在文档里出现了 {total} 次：全部替换加 \"all\": true，只换一处就把 find 写长一点")
    for p in paragraphs:
        for start in reversed([m.start() for m in re.finditer(re.escape(find), text_of(p))]):
            swap_text(p, start, start + len(find), new, marks)
    return f"替换「{find}」→「{new}」{total} 处"


def _insert(doc, ch, marks, tools) -> str:
    op = ch["op"]
    anchor = None if op == "append" else _anchor(doc, str(ch.get("anchor") or ""))[0]
    blocks = md_blocks(str(ch.get("content") or ""))
    if not blocks:
        raise DocError("content 是空的")
    added = _docx_add_blocks(doc, blocks, *tools)
    target = anchor
    for el in added:
        if op == "insert_after":
            target.addnext(el)
            target = el
        elif op == "insert_before":
            anchor.addprevious(el)
        marks.added(el)
    if op == "append":
        return f"末尾追加 {len(blocks)} 块内容"
    return f"在含「{ch['anchor']}」的段落{'后' if op == 'insert_after' else '前'}插入 {len(blocks)} 块内容"


def _delete(doc, ch, marks, _tools) -> str:
    hits = _anchor(doc, str(ch.get("anchor") or ""), allow_many=bool(ch.get("all")))
    for p in hits:
        if not marks.on and p.find(f"{_W}pPr/{_W}sectPr") is not None:         # 段落上挂着分节：删字不删它，不然前面那节的纸张方向、页眉跟着变
            for child in [c for c in p if c.tag != _W + "pPr"]:
                p.remove(child)
        else:
            marks.drop(p)
    return f"删除含「{ch['anchor']}」的段落 {len(hits)} 个"


def _kids(parent, tag) -> list:
    """下一层的行 / 格 / 段。表单里的常包着一层内容控件（w:sdt），不看进去就数漏了，后面的全错位。"""
    out = []
    for el in parent:
        if el.tag == _W + tag:
            out.append(el)
        elif el.tag in (_W + "sdt", _W + "sdtContent", _W + "customXml"):
            out += _kids(el, tag)
    return out


def _spans(tr) -> list:
    """[(从第几列起, 格子)]：横着合并的占好几列。"""
    out, at = [], 0
    for tc in _kids(tr, "tc"):
        out.append((at, tc))
        span = tc.find(f"{_W}tcPr/{_W}gridSpan")
        at += int(span.get(_W + "val")) if span is not None else 1
    return out


def _cell_text(tc) -> str:
    return "".join(text_of(p) for p in _kids(tc, "p"))


def _set_cell(tc, text, marks, look=None) -> None:
    """一格的字换成 text，字体照这一格原来的（空格子照回车的，再没有就照 look）。"""
    paragraphs = _kids(tc, "p") or [tc.add_p()]
    p = paragraphs[0]
    for sdt in [*tc.iterancestors(_W + "sdt"), *tc.iter(_W + "sdt")]:          # 「单击此处输入文字」：记着这个的话，Word 把填的字也当提示，点一下就没了
        for hint in sdt.findall(f"{_W}sdtPr/{_W}showingPlcHdr"):
            hint.getparent().remove(hint)
    first = next(iter(_runs(p)), None)
    style = first.find(_W + "rPr") if first is not None else p.find(f"{_W}pPr/{_W}rPr")
    style = _Like._copy(style if style is not None else look, ("w:ins", "w:del", "w:moveFrom", "w:moveTo", "w:rPrChange"))
    for one in paragraphs:
        for run in _runs(one):
            marks.drop_run(run)
    for extra in paragraphs[1:]:
        if not marks.on:
            extra.getparent().remove(extra)
    if not marks.on:                                     # 空的链接、书签之类的壳也不留
        for child in [c for c in p if c.tag != _W + "pPr"]:
            p.remove(child)
    if text:
        run = _make("r")
        if style is not None:
            style.tag = _W + "rPr"
            run.append(style)
        for n, line in enumerate(text.split("\n")):
            if n:
                run.append(_make("br"))
            run.append(_text(line))
        p.append(run)
        marks.added_run(run)


def _fill_cell(doc, ch, marks, _tools) -> str:
    """表单里「姓名｜（空）」这样的：找到写着 label 的格子，往它右边（或下面）那格写字。"""
    label, text, side, table_no = str(ch.get("label") or ""), str(ch.get("text") or ""), str(ch.get("side") or "right"), ch.get("table")

    def plain(s):
        return re.sub(r"[\s:：*＊]", "", s)
    if not plain(label) or side not in ("right", "below"):
        raise DocError('fill_cell 要给 label（旁边那格里的字，如 "姓名"）、text，side 是 right（默认，填右边那格）或 below（填下面那格）')
    hits = []
    for n, table in enumerate(doc.element.body.iter(_W + "tbl"), 1):
        rows = _kids(table, "tr")
        for r, tr in enumerate(rows):
            cells = _spans(tr)
            for k, (at, tc) in enumerate(cells):
                if plain(_cell_text(tc)) == plain(label) and table_no in (None, n):
                    if side == "right":
                        target = cells[k + 1][1] if k + 1 < len(cells) else None
                    else:
                        target = next((c for a, c in _spans(rows[r + 1]) if a == at), None) if r + 1 < len(rows) else None
                    hits.append((n, target))
    where = "右边" if side == "right" else "下面"
    if not hits:
        raise DocError(f"表格里没有写着「{label}」的格子")
    if len(hits) > 1:
        raise DocError(f"写着「{label}」的格子有 {len(hits)} 个（第 {'、'.join(str(n) for n, _t in hits)} 个表格），用 table 说是第几个表格" if len({n for n, _t in hits}) > 1 else f"第 {hits[0][0]} 个表格里写着「{label}」的格子有 {len(hits)} 个，分不清是哪个")
    n, target = hits[0]
    if target is None:
        raise DocError(f"「{label}」{where}没有格子了")
    old = _cell_text(target)
    _set_cell(target, text, marks)
    return f"第 {n} 个表格「{label}」{where}那格填上「{text}」" + (f"（原来是「{old}」）" if old.strip() else "")


def _add_rows(doc, ch, marks, _tools) -> str:
    """照 anchor 那一行的样子在它下面加几行。"""
    rows = ch.get("rows")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, list) for r in rows):
        raise DocError("add_rows 要给 rows：[[第一格, 第二格, …], …]")
    like = last = _row(doc, str(ch.get("anchor") or ""))
    cells = _kids(like, "tc")
    lines = _kids(next(like.iterancestors(_W + "tbl")), "tr")
    after = next(iter(lines[lines.index(like) + 1:]), None)          # 下一行可能包在内容控件里，不是紧挨着的兄弟
    goes_on = {at for at, tc in _spans(after) if (m := tc.find(f"{_W}tcPr/{_W}vMerge")) is not None and m.get(_W + "val") != "restart"} if after is not None else set()
    for row in rows:
        if len(row) > len(cells):
            raise DocError(f"那一行只有 {len(cells)} 格，给了 {len(row)} 个")
        new = _clean_row(like)
        for (at, tc), value in zip(_spans(new), [*row, *[""] * (len(cells) - len(row))]):
            value = "" if value is None else str(value)
            merge = tc.find(f"{_W}tcPr/{_W}vMerge")
            if merge is not None and value:              # 接着上面合并的格子里的字看不见：给了字就另起一格
                if at in goes_on:
                    raise DocError(f"「{value}」要写的那格和上下几行是合并的，放在中间会把它拆开。anchor 换成合并的最后一行，或者那一格留空")
                merge.set(_W + "val", "restart")
            _set_cell(tc, value, _Silent())
        last.addnext(new)
        last = new
        marks.added(new)
    return f"在含「{ch['anchor']}」的行下面加了 {len(rows)} 行"


class _Silent(Marks):
    """新行里换字用：整行都是新加的，里面不用再一处处标。"""

    def __init__(self):
        self.on, self.count = False, 0


def _clean_row(tr):
    """复制一行：编号、别人的修订和批注记号不带过来，竖着合并的照样接着合并。"""
    new = deepcopy(tr)
    for el in [e for e in new.iter(_W + "del", _W + "moveFrom", _W + "bookmarkStart", _W + "bookmarkEnd", _W + "commentRangeStart", _W + "commentRangeEnd", _W + "commentReference")]:
        el.getparent().remove(el)
    for ins in list(new.iter(_W + "ins")):
        for child in list(ins):
            ins.addprevious(child)
        ins.getparent().remove(ins)
    for el in new.iter():
        for key in [k for k in el.attrib if k.endswith(("}paraId", "}textId"))]:
            del el.attrib[key]
    for merge in new.iter(_W + "vMerge"):
        merge.attrib.pop(_W + "val", None)
    return new


def _delete_row(doc, ch, marks, _tools) -> str:
    tr = _row(doc, str(ch.get("anchor") or ""))
    table = tr.getparent()
    if len(_kids(table, "tr")) == 1:
        raise DocError("这个表格只剩这一行了，删了就剩一个空壳")
    marks.drop(tr)
    return f"删除表格里含「{ch['anchor']}」的行"


# ── 批注 ──────────────────────────────────────────────

def _comment(doc, ch, _marks, _tools) -> str:
    text = str(ch.get("text") or "").strip()
    if ch.get("reply_to") is not None:
        return _reply(doc, ch["reply_to"], text, bool(ch.get("done")))
    anchor = str(ch.get("anchor") or "")
    if not anchor or not text:
        raise DocError("comment 要给 anchor（批在哪几个字上）和 text（批注的话）；回复别人的批注给 reply_to（第几条）和 text")
    from docx.text.run import Run
    hits = [(p, m.start()) for p in doc.element.body.iter(_W + "p") if next(p.iterancestors(_FALLBACK), None) is None for m in re.finditer(re.escape(anchor), text_of(p))]
    if len(hits) != 1:
        raise DocError(f"正文里没找到「{anchor}」（只在同一段落里找）" if not hits else f"「{anchor}」出现了 {len(hits)} 次，写长一点，让它只对上一处")
    p, start = hits[0]
    runs = _isolate(p, start, start + len(anchor))
    doc.add_comment([Run(runs[0], None), Run(runs[-1], None)], text=text, author=AUTHOR, initials=INITIALS)
    return f"给「{anchor}」加批注：{text}"


def _reply(doc, number, text, done) -> str:
    """回复别人的批注、标成已解决：都记在另一个部件里，靠段落编号对上。"""
    comments = [c for c in doc.part._comments_part.element.iter(_W + "comment")] if _has_comments(doc) else []
    order = [c for c in comments if not _parent_of(doc, c)]
    try:
        old = order[int(number) - 1] if int(number) > 0 else None
    except (TypeError, ValueError, IndexError):
        old = None
    if old is None:
        raise DocError(f"没有第 {number} 条批注，一共 {len(order)} 条")
    if not text and not done:
        raise DocError("回复批注要给 text，只是标成已解决就给 \"done\": true")
    mine = None
    if text:
        ident = old.get(_W + "id")
        start = next((e for e in doc.element.iter(_W + "commentRangeStart") if e.get(_W + "id") == ident), None)
        end = next((e for e in doc.element.iter(_W + "commentRangeEnd") if e.get(_W + "id") == ident), None)
        mark = next((e for e in doc.element.iter(_W + "commentReference") if e.get(_W + "id") == ident), None)
        if mark is None:
            raise DocError(f"第 {number} 条批注在正文里找不到位置，回复不了")
        mine = doc.comments.add_comment(text=text, author=AUTHOR, initials=INITIALS)._comment_elm
        fresh = mine.get(_W + "id")
        if start is not None and end is not None:
            start.addnext(_make("commentRangeStart", id=fresh))
            end.addnext(_make("commentRangeEnd", id=fresh))
        run = _make("r")
        run.append(_make("commentReference", id=fresh))
        next(mark.iterancestors(_W + "r")).addnext(run)
    tree = _extended(doc)
    top = _entry(tree, old)
    if done:
        top.set(_W15 + "done", "1")
    if mine is not None:
        _entry(tree, mine).set(_W15 + "paraIdParent", top.get(_W15 + "paraId"))
    _save_extended(doc, tree)
    return f"第 {number} 条批注" + (f"回复：{text}" if text else "") + ("，标成已解决" if done and text else "标成已解决" if done else "")


_EXTENDED = "http://schemas.microsoft.com/office/2011/relationships/commentsExtended"


def _has_comments(doc) -> bool:
    return any(r.reltype.endswith("/comments") for r in doc.part.rels.values())


def _extended_part(doc):
    return next((r.target_part for r in doc.part.rels.values() if r.reltype == _EXTENDED), None)


def _extended(doc):
    from lxml import etree
    part = _extended_part(doc)
    return etree.fromstring(part.blob) if part is not None else etree.Element(_W15 + "commentsEx", nsmap={"w15": _W15[1:-1]})


def _save_extended(doc, tree) -> None:
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    from lxml import etree
    blob, part = etree.tostring(tree, xml_declaration=True, encoding="UTF-8", standalone=True), _extended_part(doc)
    if part is None:
        part = Part(PackURI("/word/commentsExtended.xml"), "application/vnd.openxmlformats-officedocument.wordprocessingml.commentsExtended+xml", blob, doc.part.package)
        doc.part.relate_to(part, _EXTENDED)
    part._blob = blob


def _para_id(comment) -> str:
    """一条批注最后一段的编号，没有就给一个。"""
    p = list(comment.iter(_W + "p"))[-1]
    if not p.get(_W14 + "paraId"):
        used = {e.get(_W14 + "paraId") for e in comment.getparent().iter(_W + "p")}
        n = 0x10000000
        while f"{n:08X}" in used:
            n += 1
        p.set(_W14 + "paraId", f"{n:08X}")
    return p.get(_W14 + "paraId")


def _entry(tree, comment):
    ident = _para_id(comment)
    found = next((e for e in tree if e.get(_W15 + "paraId") == ident), None)
    if found is None:
        from lxml import etree
        found = etree.SubElement(tree, _W15 + "commentEx")
        found.set(_W15 + "paraId", ident)
        found.set(_W15 + "done", "0")
    return found


def _parent_of(doc, comment) -> str:
    ids = {p.get(_W14 + "paraId") for p in comment.iter(_W + "p")} - {None}
    return next((e.get(_W15 + "paraIdParent") for e in _extended(doc) if e.get(_W15 + "paraId") in ids and e.get(_W15 + "paraIdParent")), "")


# ── 页眉页脚 ──────────────────────────────────────────

def _field(code, shown, look) -> list:
    """域（页码这类）：开头、代码、分隔、现在显示的、结尾。"""
    out = []
    for kind, value in (("begin", None), ("code", code), ("separate", None), ("text", shown), ("end", None)):
        run = _make("r")
        if look is not None:
            run.append(deepcopy(look))
        if kind == "code":
            el = _make("instrText")
            el.text = f" {value} "
            el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        else:
            el = _text(value) if kind == "text" else _make("fldChar", fldCharType=kind)
        run.append(el)
        out.append(run)
    return out


def _edge(doc, ch, marks, _tools) -> str:
    """页眉 / 页脚：每一节的都换。{page} 是页码，{pages} 是总页数。"""
    top, text, align = ch["op"] == "header", str(ch.get("text") or ""), ch.get("align")
    name = "页眉" if top else "页脚"
    if align not in (None, "left", "center", "right"):
        raise DocError("align 用 left / center / right")
    others, boxes = 0, False
    for n, section in enumerate(doc.sections):
        part = section.header if top else section.footer
        if n and part.is_linked_to_previous:
            continue
        if part.is_linked_to_previous:
            part.is_linked_to_previous = False           # 第一节还没有页眉：新建一个
        holder = part._element
        if inside := [t for tc in holder.iter(_W + "tc") if (t := _cell_text(tc).strip())]:
            raise DocError(f"{name}是用表格排的（{'｜'.join(inside[:6])}），整个换掉会弄乱。用 replace 改里面的字")
        paragraphs = _kids(holder, "p") or [holder.add_p()]          # Word 自带的「插入页码」包在内容控件里，也算
        boxes |= any(text_of(p).strip() for p in holder.iter(_W + "p") if next(p.iterancestors(_W + "txbxContent"), None) is not None)
        keep = next((p for p in paragraphs if text_of(p).strip()), paragraphs[0])
        first = next((r for r in _runs(keep) if r.find(_W + "t") is not None), None)
        look = _Like._copy(first.find(_W + "rPr"), ("w:rPrChange",)) if first is not None else None
        for p in paragraphs:
            for run in _runs(p):
                if next(run.iter(_W + "drawing", _W + "pict"), None) is None:         # 徽标留着
                    marks.drop_run(run)
        for piece in re.split(r"(\{pages?\})", text):
            if not piece:
                continue
            runs = _field({"{page}": "PAGE", "{pages}": "NUMPAGES"}[piece], "1", look) if piece in ("{page}", "{pages}") else [_beside(first, [_text(piece)]) if first is not None else _plain_run(piece)]
            for run in runs:
                keep.append(run)
                marks.added_run(run)
        if align:
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from docx.text.paragraph import Paragraph
            Paragraph(keep, None).alignment = getattr(WD_ALIGN_PARAGRAPH, align.upper())
        others += section.different_first_page_header_footer
    said = f"{name}写成「{text}」" if text else f"{name}清空"
    return said + ("（里面还有带字的文本框，没有动）" if boxes else "") + ("（首页用的是另一份，没有动）" if others else "") + ("（奇偶页不同，只改了奇数页那份）" if doc.settings.odd_and_even_pages_header_footer else "")


def _plain_run(text):
    run = _make("r")
    run.append(_text(text))
    return run


# ── 入口 ──────────────────────────────────────────────

_DO = {"replace": _replace, "insert_after": _insert, "insert_before": _insert, "append": _insert, "delete": _delete, "fill_cell": _fill_cell, "add_rows": _add_rows, "delete_row": _delete_row, "comment": _comment,
       "header": _edge, "footer": _edge}


def edit_docx(data: bytes, changes, resolve_image, track: bool = False, should_stop=None) -> tuple:
    """按 changes 的顺序改。返回 (字节, 说明行)。"""
    import docx
    if not isinstance(changes, list) or not changes:
        raise DocError("changes 要是非空列表，例：[{\"op\": \"replace\", \"find\": \"旧\", \"with\": \"新\"}]")
    try:
        doc = docx.Document(io.BytesIO(data))
    except Exception as e:
        raise DocError(f"打不开这个 Word 文件（{type(e).__name__}: {e}）")
    marks, summary, warnings_out, toc = Marks(doc, track), [], [], None
    for i, ch in enumerate(changes, 1):
        if not isinstance(ch, dict):
            raise DocError(f"第 {i} 个改动要写成对象")
        op = str(ch.get("op") or "")
        if op == "toc":
            toc = ch
            continue
        if op not in _DO:
            raise DocError(f"Word 不支持的 op：{op}。可以用 {'、'.join(OPS)}")
        try:
            summary.append(_DO[op](doc, ch, marks, (resolve_image, warnings_out)))
        except DocError as e:
            raise DocError(f"第 {i} 个改动（{op}）做不了：{e}") from None
    if toc is not None:
        from . import docx_toc
        summary.append(docx_toc.put(doc, str(toc.get("before") or ""), toc.get("levels"), should_stop))
    if marks.count:
        summary.append(f"留了 {marks.count} 处修订（作者「{AUTHOR}」），在 Word 的「审阅」里逐条接受或拒绝" + ("" if track else "；这个文档本身开着修订，所以都留了痕"))
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), summary + warnings_out
