"""文件差异每一行什么颜色、行号那一栏怎么写：每一种行都过一遍（control/diff_view.py，发给网页的样子在 web_bodies.diff_of）。

一段段怎么并、停在哪一行、高亮标记怎么数在 test_pane_rules.py；文档预览在 test_doc_preview.py；网页真画出来的样子在 test_web_files.py。
"""
import pytest

from src.ui.theme import THEMES
from src.ui.web_bodies import WebPane, diff_of


@pytest.mark.parametrize("kind,color,ground,percent", [
    ("add", "mv_ok", "mv_ok", 14), ("del", "mv_bad", "mv_bad", 14), ("hunk", "mv_indigo", "mv_indigo_soft", 100), ("meta", "mv_muted", "", 0),
    ("ctx", "mv_text", "", 0), ("note", "mv_text_sec", "", 0), ("没见过的", "mv_text", "", 0)])
def test_each_kind_of_row(kind, color, ground, percent):
    """新增绿、删除红，底色兑得很淡；段落头用现成的浅色，不再兑。"""
    (run,) = diff_of([(None, kind, "字")], {})["runs"]
    assert (run["color"], run["ground"], run["percent"]) == (color, ground, percent)
    for theme in THEMES.values():
        assert color in theme and (not ground or ground in theme)


@pytest.mark.parametrize("numbers,want", [
    ([1, None, 2], ["  1 │ ", "    │ ", "  2 │ "]), ([999, 1000], [" 999 │ ", "1000 │ "]), ([None, None], ["", ""])])
def test_the_number_column(numbers, want):
    """最少三位，按最大的行号加宽；一个行号都没有就不留这一栏。"""
    (run,) = diff_of([(n, "ctx", "x") for n in numbers], {})["runs"]
    assert run["numbers"].split("\n")[:-1] == want


def test_the_first_row_with_that_number():
    """新文件一侧的行号：删掉的行没有号，不会认错；没有这一行、没给行号就停在开头。"""
    rows = [(None, "hunk", "@@ -1 +60 @@"), (None, "del", "-60")] + [(i, "ctx", f" {i}") for i in range(60, 260)] + [(60, "ctx", "又一个")]
    assert [diff_of(rows, {}, line)["row"] for line in (60, 200, 5, 0)] == [2, 142, -1, -1]


def test_nothing_to_show():
    sent = []
    view = type("View", (), {"_send": lambda self, *op: sent.append(op)})()
    pane = WebPane(view)
    pane.show_rows([], {})
    assert sent == [("diff", pane.key, {"runs": [], "gutter": 0, "row": -1})]
