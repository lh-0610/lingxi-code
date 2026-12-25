"""文件面板里的正文，在 Python 这边的一半：文件差异，和差异、文档预览（web_docs.py）共用的那部分。
每行什么颜色、停在哪一行在 control/diff_view.py，这里发给网页、把点击转回去。

- 每开一次是一个新编号（`key`），关掉以后才到的点击找不到人、不算；文档重新转过，`n` 换一个，按旧的那份点的翻页、缩放也不算。
- 网页只报编号，路径由这里拿自己存的。
- 它们在文件面板里是空的标签页，跟着露出来、藏起来。
"""
from itertools import count

from ..box import Box
from ..control import diff_view
from .web_background import _lines, _units

COLOUR_MAX = 20_000              # 有一行比这还长（压缩过的脚本）就不上色：几十万字一行、十几万段颜色，页面要排三秒、涨到七百 MB（实测）
_numbers = count()


def diff_of(rows, spans, line=0) -> dict:
    """[(行号, 种类, 文字)] → 发给网页的样子：种类一样的几行并成一段，几万行也只有几个元素。
    spans：{第几行: [(起, 止, 类别)]}，按 Python 的字数数。"""
    width, target = diff_view.number_width(rows), diff_view.row_of(rows, line)
    runs, at, stop, last = [], 0, -1, None
    for i, (no, kind, text) in enumerate(rows):
        text = _lines(str(text))
        if i == target:
            stop = at
        if kind != last:
            last = kind
            ground, percent = diff_view.ground(kind)
            runs.append({"numbers": [], "text": [], "rows": 0, "color": diff_view.color(kind), "ground": ground, "percent": percent, "marks": []})
            told = here = 0              # 这一段里标到第几个字、写到第几个字
        run, tall = runs[-1], text.count("\n") + 1
        run["numbers"] += [diff_view.number(no if k == 0 else None, width) for k in range(tall)]
        run["text"].append(text)
        run["rows"] += tall
        wide = _units(text) != len(text)         # 有表情这类占两个的字，才用一段段换算
        for start, end, category in spans.get(i) or ():
            if wide:
                start, end = _units(text[:start]), _units(text[:end])
            run["marks"].append((here + start - told, end - start, category))
            told = here + end
        here += (_units(text) if wide else len(text)) + 1
        at += tall
    for run in runs:
        run["numbers"], run["text"] = "\n".join(run["numbers"]) + "\n", "\n".join(run["text"]) + "\n"
    return {"runs": runs, "gutter": width + 3 if width else 0, "row": stop}


class WebBody(Box):
    """文件面板的一个标签，内容归网页画。"""

    kind = ""

    def __init__(self, view):
        super().__init__()
        self._view = view
        self.key = f"{self.kind}{next(_numbers)}"
        self._told = {}                  # 操作名 → 上次发的，页面重来照着再发一遍
        self._scroll = None              # 滚到哪了；还没滚过、没露出来过是 None，停在打开时该停的那一行
        self._rows = None                # 差异正文里是哪一份

    def apply_theme(self, *_colors):
        """颜色跟着页面的 CSS 变量走。"""

    def tell(self, name, *args):
        if self._told.get(name) != args:
            self._told[name] = args
            self._view._send(name, self.key, *args)

    def show_rows(self, rows, spans, line=0):
        """换上这份内容。同一份（换主题时会再来一遍）不重发；重新打开的另算，要重新滚到那一行。"""
        if rows is self._rows:
            return
        self._rows, self._scroll = rows, None
        self._told.pop("diff", None)
        self.tell("diff", diff_of(rows, spans, line))

    def scrolled(self, top, left):
        self._scroll = (top, left)

    def restore(self):
        """页面重新加载：照着再发一遍，滚回原来的地方。"""
        for name, args in self._told.items():
            self._view._send(name, self.key, *args)
        if self._scroll is not None:
            self._view._send("bodyScroll", self.key, *self._scroll)

    def close_body(self):
        self._view._send("dropBody", self.key)
        self.key = ""


class WebPane(WebBody):
    """一个文件的差异正文。goto_line 同 file_panel.PaneView。"""

    kind = "diff"
    goto_line = 0

    def line_at(self, shown) -> int:
        """页面上的第 shown 行（从 0 数）在文件里是第几行。一行里有换行符的在页面上占几行。"""
        rows, i = self._rows or [], 0
        for i, (_no, _kind, text) in enumerate(rows):
            shown -= _lines(str(text)).count("\n") + 1
            if shown < 0:
                break
        return diff_view.line_near(rows, i)


class WebBodies:
    """差异和预览的点击从这里分给那一份（`view.panels.bodies`）。find(编号)：还开着的那一份，关掉的是 None。"""

    def __init__(self, find):
        self._find = find

    def _doc(self, key, n=None):
        body = self._find(key)
        return body if body is not None and body.kind == "doc" and n in (None, body.n) else None

    def _got_bodyScrolled(self, key, top, left):
        body = self._find(key)
        if body is not None:
            body.scrolled(top, left)

    def _got_docTab(self, key, changes):
        if doc := self._doc(key):
            doc.tab(changes)

    def _got_docStep(self, key, n, by):
        if doc := self._doc(key, n):
            doc.step(by)

    def _got_docScale(self, key, n, by, scale):
        if doc := self._doc(key, n):
            doc.scale(by, scale)

    def _got_docAt(self, key, n, page, place):
        if doc := self._doc(key, n):
            doc.at(page, place)

    def _got_docWant(self, key, n, tiles):
        if doc := self._doc(key, n):
            doc.want(tiles)

    def _got_docFile(self, key, what):
        if doc := self._doc(key):
            doc.file(what)
