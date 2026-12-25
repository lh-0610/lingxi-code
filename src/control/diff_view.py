"""看一个文件的差异（或者全文）：每行什么颜色、行号那一栏写什么、打开后停在哪一行。

内容是 `[(行号, 种类, 文字)]`，由 tools_git 取好、截断好（file_diff_lines / doc_diff_lines）。文字是文件里的，不可信，
画的那边一律当纯文本。颜色给的是主题里的键。
"""

# 每一类行的字色：新增绿、删除红，其余走常规文字色
_COLOR = {"add": "mv_ok", "del": "mv_bad", "hunk": "mv_indigo", "meta": "mv_muted", "ctx": "mv_text", "note": "mv_text_sec"}
# 整行铺的底色：(主题里的键, 百分之几兑进面板底色)。绿 / 红兑得很淡，亮暗两套都看得清；段落头用现成的浅色
_GROUND = {"add": ("mv_ok", 14), "del": ("mv_bad", 14), "hunk": ("mv_indigo_soft", 100)}


def color(kind) -> str:
    return _COLOR.get(kind, "mv_text")


def ground(kind) -> tuple:
    """(主题里的键, 百分之几)；不铺底色是 ("", 0)。"""
    return _GROUND.get(kind, ("", 0))


def number_width(rows) -> int:
    """行号那一栏多宽：按最大的行号，最少三位；一个行号都没有就没有这一栏。"""
    numbers = [no for no, _kind, _text in rows if isinstance(no, int)]
    return max(3, len(str(max(numbers)))) if numbers else 0


def number(no, width) -> str:
    """没有行号的行（删掉的、段落头）留空位，正文左边才对得齐。"""
    return ((str(no) if isinstance(no, int) else "").rjust(width) + " │ ") if width else ""


def line_near(rows, i) -> int:
    """第 i 行在文件里是第几行。删掉的、段落头没有行号：算它下面最近的一行，下面没有了算上面的；整份都没有是 0。"""
    for no, _kind, _text in [*rows[max(i, 0):], *reversed(rows[:max(i, 0)])]:
        if isinstance(no, int):
            return no
    return 0


def row_of(rows, line) -> int | None:
    """带行号打开：第一个是这一行的（新文件一侧的行号）；没给行号、没有这一行是 None，停在开头。"""
    return next((i for i, (no, _kind, _text) in enumerate(rows) if no == line), None) if line else None
