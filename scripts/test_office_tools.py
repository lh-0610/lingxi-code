"""办公文档的生成与修改：write_excel / edit_excel / write_document / edit_document，以及 doc_writers。

工具用例走真实入口 `streaming._execute_tool`（确认卡、撤销记录、验证标记、Plan 拦截都在那条路上）；
生成的文件用 openpyxl / python-docx / python-pptx / pypdf 读回核对，不只看工具返回的字。
要钉住的：
- 内容写对：公式、日期、表头样式、列宽、数字格式、合并、图表；Word 的标题 / 列表 / 表格 / 代码 /
  图片 / 链接 / 分页；PPT 的封面、内容页、表格页、备注；PDF 的分页、中文、图片；
- 修改只动该动的：替换文字保留原格式、插入位置正确、删页加页后包里没有重名部件（python-pptx
  只编号一次，删过页再加页会重名、互相覆盖——实测踩过）；
- Excel 修改前核对 openpyxl 会不会丢东西（实测会丢图片、文本框、迷你图），会丢就不写；
- 确认卡给人看的是文字，拒绝就不写；能撤销；Plan 拦下；作废旧验证；git_diff 按文字对比。
"""
import contextlib
import io
import os
import subprocess
import zipfile

import openpyxl
import pytest

from src import doc_writers as W
from src import file_history as fh
from test_b11a_file_history import (  # noqa: F401  夹具按名字导入才会生效
    _FakeUI, _drive, _memory_write_guard, _no_real_models, bound_session, workspace,
)


@pytest.fixture(scope="module", autouse=True)
def _qt():
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


@pytest.fixture()
def picture(workspace):
    from PIL import Image
    path = workspace / "pic.png"
    Image.new("RGB", (1600, 500), "#3a7bd5").save(path)
    return path


class _RecordingUI(_FakeUI):
    def confirm_edit(self, full, diff_text, op="edit"):
        self.diffs = getattr(self, "diffs", []) + [diff_text]
        self.ops = getattr(self, "ops", []) + [op]
        return super().confirm_edit(full, diff_text, op)


@contextlib.contextmanager
def _confirming(ui):
    """写盘确认卡走 state.ui_ref（不是传给 _drive 的 ui）：没挂界面时直接按无界面放行 / 拒绝，卡根本不弹。"""
    from src import state
    state.ui_ref = ui
    try:
        yield ui
    finally:
        state.ui_ref = None


def _resolver(base):
    return lambda src: os.path.join(str(base), src)


SALES = [{"name": "销售", "rows": [["月份", "收入", "成本", "利润率"],
                                  ["2026-01-01", 1200, 800, "=(B2-C2)/B2"],
                                  ["2026-02-01", 1500, 900, "=(B3-C3)/B3"],
                                  ["合计", "=SUM(B2:B3)", "=SUM(C2:C3)", None]],
          "formats": {"D": "0.0%"},
          "charts": [{"type": "column", "data": "B1:C3", "categories": "A2:A3", "title": "收支"}]},
         {"name": "说明", "rows": [["一段很长很长很长很长的中文说明文字"]], "header": False}]


# ══════════════════════════════════════
# Excel：生成
# ══════════════════════════════════════

class TestBuildXlsx:
    def _wb(self, sheets=SALES):
        data, _ = W.build_xlsx(sheets)
        return openpyxl.load_workbook(io.BytesIO(data))

    def test_values_formulas_and_dates(self):
        import datetime as dt
        ws = self._wb()["销售"]
        assert ws["B2"].value == 1200 and ws["D2"].value == "=(B2-C2)/B2"
        assert ws["A2"].value == dt.datetime(2026, 1, 1) and ws["A2"].number_format == "yyyy-mm-dd"
        assert ws["B4"].value == "=SUM(B2:B3)" and ws["D4"].value is None

    def test_header_style_freeze_filter_and_column_formats(self):
        ws = self._wb()["销售"]
        assert ws["A1"].font.bold and ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:D4"
        assert ws["D2"].number_format == "0.0%" and ws["D1"].number_format != "0.0%", "表头不套数字格式"

    def test_no_header_sheet_has_no_header_style(self):
        ws = self._wb()["说明"]
        assert not ws["A1"].font.bold and ws.freeze_panes is None

    def test_widths_follow_content_and_count_cjk_double(self):
        ws = self._wb()["说明"]
        assert ws.column_dimensions["A"].width >= 30, "17 个汉字的列要够宽"

    def test_chart_is_written(self):
        wb = self._wb()
        assert len(wb["销售"]._charts) == 1

    def test_chart_axes_and_overlays_are_explicit_for_excel(self):
        """openpyxl 3.1 缺省不写 delete / overlay：LibreOffice 照样画，Excel 却不显示坐标轴、
        把标题和图例压在绘图区上（用 Excel 导出实测）。必须显式写 0。"""
        import re
        data, _ = W.build_xlsx(SALES)
        xml = zipfile.ZipFile(io.BytesIO(data)).read("xl/charts/chart1.xml").decode()
        assert len(re.findall(r'<(?:c:)?delete val="0"', xml)) == 2, xml
        assert len(re.findall(r'<(?:c:)?overlay val="0"', xml)) == 2, xml

    def test_several_charts_without_anchor_do_not_overlap(self):
        sheet = dict(SALES[0], charts=[{"type": "line", "data": "B1:B3"}, {"type": "pie", "data": "B1:B3"}])
        ws = self._wb([sheet])["销售"]
        rows = [c.anchor._from.row for c in ws._charts]
        assert len(set(rows)) == 2 and abs(rows[0] - rows[1]) >= 18, rows

    def test_formulas_recalculate_on_open(self):
        data, _ = W.build_xlsx(SALES)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            assert b'fullCalcOnLoad="1"' in z.read("xl/workbook.xml")

    def test_quote_prefix_keeps_text_and_merge_widths_overrides(self):
        ws = self._wb([{"name": "t", "rows": [["'=不是公式", "x"]], "header": False,
                        "merge": ["A2:B2"], "widths": {"b": 33}}])["t"]
        assert ws["A1"].value == "=不是公式" and ws["A1"].number_format == "@"
        assert "A2:B2" in [str(r) for r in ws.merged_cells.ranges]
        assert ws.column_dimensions["B"].width == 33

    @pytest.mark.parametrize("sheets, words", [
        ([], "非空"),
        ([{"name": "a", "rows": [[1]]}, {"name": "A", "rows": [[2]]}], "重复"),
        ([{"name": "a", "rows": [[[1, 2]]]}], "一个值"),
        ([{"name": "a", "rows": [1, 2]}], "不是列表"),
        ([{"name": "a", "rows": [[1]], "charts": [{"type": "radar", "data": "A1:A1"}]}], "图表类型"),
        ([{"name": "a", "rows": [[1]], "widths": {"1": 3}}], "列字母"),
    ])
    def test_bad_input_says_what_is_wrong(self, sheets, words):
        with pytest.raises(W.DocError, match=words):
            W.build_xlsx(sheets)

    def test_sheet_name_illegal_chars_are_replaced(self):
        assert self._wb([{"name": "a/b:c", "rows": [[1]]}]).sheetnames == ["a_b_c"]


# ══════════════════════════════════════
# Excel：修改
# ══════════════════════════════════════

def _rich_xlsx(tmp_path):
    """XlsxWriter 造一个带图片、文本框、迷你图的表：openpyxl 打开再保存会丢掉它们（实测）。"""
    import xlsxwriter
    from PIL import Image
    img = tmp_path / "red.png"
    Image.new("RGB", (40, 30), "red").save(img)
    path = tmp_path / "rich.xlsx"
    wb = xlsxwriter.Workbook(str(path))
    ws = wb.add_worksheet("数据")
    for r in range(4):
        ws.write_row(r, 0, [f"项{r}", r * 10, r * 3])
    ws.insert_image("E5", str(img))
    ws.insert_textbox("H2", "文本框")
    ws.add_sparkline("D1", {"range": "数据!B1:C1"})
    wb.close()
    return path.read_bytes()


class TestEditXlsx:
    def test_set_append_clear_and_sheets(self):
        data, _ = W.build_xlsx(SALES)
        new, summary = W.edit_xlsx(data, [
            {"op": "set", "sheet": "销售", "cell": "b2", "value": 1300},
            {"op": "set", "sheet": "销售", "cell": "F1", "rows": [["备注"], ["好"]]},
            {"op": "append_rows", "sheet": "销售", "rows": [["2026-03-01", 1700, 1000]]},
            {"op": "clear", "sheet": "说明", "range": "A1:A1"},
            {"op": "add_sheet", "name": "新表", "rows": [["a", "b"], [1, 2]]},
            {"op": "delete_sheet", "sheet": "说明"},
        ])
        wb = openpyxl.load_workbook(io.BytesIO(new))
        ws = wb["销售"]
        assert ws["B2"].value == 1300 and ws["F2"].value == "好" and ws["B5"].value == 1700
        assert wb.sheetnames == ["销售", "新表"] and wb["新表"]["A1"].font.bold
        assert ws["D2"].value == "=(B2-C2)/B2" and len(ws._charts) == 1, "没改的格子和图表都在"
        assert len(summary) == 7 and "公式" in summary[6], "每个改动一行，再加一行说公式结果没存"

    def test_rename_updates_formula_references(self):
        data, _ = W.build_xlsx([{"name": "数据", "rows": [["a"], [5]]},
                                {"name": "汇总", "rows": [["x"], ["=数据!A2*2"], ["=SUM(数据!A1:A2)"]]}])
        new, summary = W.edit_xlsx(data, [{"op": "rename_sheet", "sheet": "数据", "new_name": "原始 数据"}])
        ws = openpyxl.load_workbook(io.BytesIO(new))["汇总"]
        assert ws["A2"].value == "='原始 数据'!A2*2" and ws["A3"].value == "=SUM('原始 数据'!A1:A2)"
        assert "顺带改了 2 处" in summary[0]

    def test_single_sheet_may_omit_sheet_name(self):
        data, _ = W.build_xlsx([{"name": "only", "rows": [["a"]]}])
        new, _ = W.edit_xlsx(data, [{"op": "set", "cell": "A2", "value": "b"}])
        assert openpyxl.load_workbook(io.BytesIO(new))["only"]["A2"].value == "b"

    @pytest.mark.parametrize("changes, words", [
        ([], "非空"),
        ([{"op": "set", "cell": "A1", "value": 1}], "多个工作表"),
        ([{"op": "set", "sheet": "无", "cell": "A1", "value": 1}], "没有叫"),
        ([{"op": "set", "sheet": "销售", "cell": "1A", "value": 1}], "cell 写错"),
        ([{"op": "set", "sheet": "销售", "cell": "A1"}], "value"),
        ([{"op": "explode"}], "op 不认识"),
        ([{"op": "delete_sheet", "sheet": "销售"}, {"op": "delete_sheet", "sheet": "说明"}], "唯一"),
    ])
    def test_bad_changes_say_what_is_wrong(self, changes, words):
        data, _ = W.build_xlsx(SALES)
        with pytest.raises(W.DocError, match=words):
            W.edit_xlsx(data, changes)

    def test_merged_cell_interior_is_refused(self):
        data, _ = W.build_xlsx([{"name": "t", "rows": [["a", "b"]], "merge": ["A1:B1"], "header": False}])
        with pytest.raises(W.DocError, match="合并单元格"):
            W.edit_xlsx(data, [{"op": "set", "cell": "B1", "value": 1}])

    def test_file_that_would_lose_pictures_and_shapes_is_refused(self, tmp_path):
        rich = _rich_xlsx(tmp_path)
        with pytest.raises(W.XlsxLossError) as e:
            W.edit_xlsx(rich, [{"op": "set", "sheet": "数据", "cell": "A1", "value": "x"}])
        msg = str(e.value)
        assert "图片" in msg and "文本框" in msg and "迷你图" in msg and msg.startswith("没有修改")

    def test_loss_check_sees_each_kind(self, tmp_path):
        losses = {label for label, _n, _m in W.xlsx_round_trip_losses(_rich_xlsx(tmp_path))}
        assert {"图片", "形状 / 文本框", "迷你图"} <= losses

    def test_own_files_with_charts_pass_the_loss_check(self):
        data, _ = W.build_xlsx(SALES)
        assert W.xlsx_round_trip_losses(data) == []


# ══════════════════════════════════════
# Markdown 解析
# ══════════════════════════════════════

class TestMarkdown:
    def test_blocks(self):
        blocks = W.md_blocks("# 标题\n\n段落 **粗** *斜* `码` [链](https://a.b)\n\n- a\n    - b\n\n1. x\n2. y\n\n"
                             "| h1 | h2 |\n|---|---|\n| 1 | 2 |\n\n```py\nprint(1)\n```\n\n> 备注\n\n![图](p.png)\n")
        kinds = [b["type"] for b in blocks]
        assert kinds == ["heading", "para", "list", "list", "table", "code", "quote", "image"]
        runs = blocks[1]["runs"]
        assert ("粗", {"b": True}) in runs and ("斜", {"i": True}) in runs and ("码", {"code": True}) in runs
        assert ("链", {"link": "https://a.b"}) in runs
        assert [(i["level"], W.runs_text(i["runs"])) for i in blocks[2]["items"]] == [(0, "a"), (1, "b")]
        assert [i["number"] for i in blocks[3]["items"]] == [1, 2]
        assert blocks[4]["header"] and blocks[5]["text"] == "print(1)"

    def test_split_slides_only_on_standalone_rules(self):
        md = "# A\n\n---\n\n标题\n---\n\n```\n---\n```\n\n---\n\nC"
        chunks = W.split_slides(md)
        assert len(chunks) == 3, chunks
        assert "标题\n---" in chunks[1] and "```\n---\n```" in chunks[1], "setext 标题和代码块里的 --- 不算分页"


# ══════════════════════════════════════
# Word
# ══════════════════════════════════════

DOC_MD = """# 季度报告

第一段，有 **粗体** 和 [官网](https://example.com)。

## 要点

- 收入增长
    - 子项

1. 第一步
2. 第二步

| 项目 | 金额 |
|---|---|
| 收入 | 1,200 |

```
code line 1
code line 2
```

---

![图表](pic.png)

结尾。
"""


class TestDocx:
    def _doc(self, workspace, picture, md=DOC_MD):
        import docx
        data, warns = W.build_docx(md, _resolver(workspace))
        return docx.Document(io.BytesIO(data)), data, warns

    def test_structure(self, workspace, picture):
        doc, _data, warns = self._doc(workspace, picture)
        styles = [(p.style.name, p.text) for p in doc.paragraphs if p.text]
        assert ("Heading 1", "季度报告") in styles and ("Heading 2", "要点") in styles
        assert ("List Bullet", "收入增长") in styles and ("List Bullet 2", "子项") in styles
        assert any(t == "1. 第一步" for _s, t in styles), "有序列表写明编号，不跨列表接着数"
        assert doc.tables[0].cell(1, 1).text == "1,200" and doc.tables[0].cell(0, 0).paragraphs[0].runs[0].bold
        assert len(doc.inline_shapes) == 1 and not warns

    def test_bold_hyperlink_code_and_page_break(self, workspace, picture):
        doc, data, _ = self._doc(workspace, picture)
        para = doc.paragraphs[1]
        assert any(r.bold and r.text == "粗体" for r in para.runs)
        xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
        assert "<w:hyperlink" in xml and 'w:type="page"' in xml
        assert any(r.font.name == "Consolas" and "code line 1" in r.text for p in doc.paragraphs for r in p.runs)

    def test_wide_image_is_scaled_to_the_page(self, workspace, picture):
        doc, _data, _ = self._doc(workspace, picture)
        s = doc.sections[0]
        assert doc.inline_shapes[0].width <= s.page_width - s.left_margin - s.right_margin + 1

    def test_missing_image_leaves_placeholder_and_warns(self, workspace):
        doc, _data, warns = self._doc(workspace, None, "![没有](nope.png)\n")
        assert "[图：没有]" in [p.text for p in doc.paragraphs] and "找不到" in warns[0]

    def test_chinese_font_is_set(self, workspace, picture):
        _doc, data, _ = self._doc(workspace, picture)
        styles = zipfile.ZipFile(io.BytesIO(data)).read("word/styles.xml").decode("utf-8")
        assert 'w:eastAsia="微软雅黑"' in styles


class TestDocxDefaults:
    """自带模板是 Letter 纸、左右边距 3.17cm、正文主题字体 Cambria（衬线）、段后 10 磅：同一份简历内容比原
    PDF 少两成，排出来 7 页对 4 页，英文数字还是衬线体（2026-12-15 实测，用 Word 数的页数）。"""

    def _doc(self):
        import docx
        data, _ = W.build_docx("# 名字\n\n正文 English 123\n\n## 小节\n\n- 一项", lambda s: None)
        return docx.Document(io.BytesIO(data)), data

    def test_a4_and_two_centimetre_margins(self):
        from docx.shared import Cm
        doc, _ = self._doc()
        s = doc.sections[0]
        assert abs(s.page_width - Cm(21.0)) < Cm(0.05) and abs(s.page_height - Cm(29.7)) < Cm(0.05)
        assert all(abs(m - Cm(2.0)) < Cm(0.05) for m in (s.left_margin, s.right_margin, s.top_margin, s.bottom_margin))

    def test_latin_text_is_a_sans_font_not_the_theme_serif(self):
        import re
        _doc, data = self._doc()
        styles = zipfile.ZipFile(io.BytesIO(data)).read("word/styles.xml").decode()
        defaults = re.search(r"<w:docDefaults>.*?</w:docDefaults>", styles, re.S).group(0)
        assert 'w:ascii="Calibri"' in defaults and "asciiTheme" not in defaults and "hAnsiTheme" not in defaults
        normal = re.search(r'w:styleId="Normal">.*?</w:style>', styles, re.S).group(0)
        assert 'w:ascii="Calibri"' in normal and 'w:eastAsia="微软雅黑"' in normal and "Theme" not in normal

    def test_sizes_and_spacing(self):
        from docx.shared import Pt
        doc, _ = self._doc()
        normal = doc.styles["Normal"]
        assert normal.font.size == Pt(10.5) and normal.paragraph_format.line_spacing == 1.0
        assert normal.paragraph_format.space_after == Pt(4)
        assert doc.styles["Heading 1"].font.size == Pt(20) and doc.styles["Heading 2"].font.size == Pt(14)


class TestEditDocx:
    def _base(self, workspace, picture):
        data, _ = W.build_docx(DOC_MD, _resolver(workspace))
        return data

    def _texts(self, data):
        import docx
        return [p.text for p in docx.Document(io.BytesIO(data)).paragraphs if p.text]

    def test_replace_across_runs_keeps_first_run_format(self):
        import docx
        d = docx.Document()
        p = d.add_paragraph()
        p.add_run("前面")
        r = p.add_run("加粗的")
        r.bold = True
        p.add_run("后面")
        buf = io.BytesIO()
        d.save(buf)
        new, _ = W.edit_docx(buf.getvalue(), [{"op": "replace", "find": "粗的后", "with": "X"}], lambda s: None)
        para = docx.Document(io.BytesIO(new)).paragraphs[0]
        assert para.text == "前面加X面"
        assert [(r.text, bool(r.bold)) for r in para.runs] == [("前面", False), ("加X", True), ("面", False)]

    def test_insert_delete_append_land_in_place(self, workspace, picture):
        new, summary = W.edit_docx(self._base(workspace, picture), [
            {"op": "insert_after", "anchor": "收入增长", "content": "甲\n\n乙"},
            {"op": "insert_before", "anchor": "结尾", "content": "丙"},
            {"op": "delete", "anchor": "第一段"},
            {"op": "append", "content": "末尾"},
        ], _resolver(workspace))
        texts = self._texts(new)
        assert texts[texts.index("收入增长") + 1: texts.index("收入增长") + 3] == ["甲", "乙"]
        assert texts[texts.index("结尾。") - 1] == "丙" and texts[-1] == "末尾"
        assert not any("第一段" in t for t in texts) and texts[0] == "季度报告"
        assert len(summary) == 4

    def test_replace_in_table_cells(self, workspace, picture):
        import docx
        new, _ = W.edit_docx(self._base(workspace, picture), [{"op": "replace", "find": "1,200", "with": "1,300"}],
                             _resolver(workspace))
        assert docx.Document(io.BytesIO(new)).tables[0].cell(1, 1).text == "1,300"

    @pytest.mark.parametrize("change, words", [
        ({"op": "replace", "find": "不存在的字", "with": "x"}, "没找到"),
        ({"op": "replace", "find": "第", "with": "x"}, "出现了 .* 次"),
        ({"op": "insert_after", "anchor": "没有这段", "content": "x"}, "没找到含"),
        ({"op": "insert_after", "anchor": "收入", "content": ""}, "空"),
        ({"op": "explode"}, "不支持的 op"),
    ])
    def test_bad_changes(self, workspace, picture, change, words):
        with pytest.raises(W.DocError, match=words):
            W.edit_docx(self._base(workspace, picture), [change], _resolver(workspace))

    def test_replace_all(self, workspace, picture):
        new, summary = W.edit_docx(self._base(workspace, picture),
                                   [{"op": "replace", "find": "第", "with": "D", "all": True}], _resolver(workspace))
        assert not any("第" in t for t in self._texts(new)) and "处" in summary[0]


# ══════════════════════════════════════
# PPT
# ══════════════════════════════════════

PPT_MD = """# 年度汇报

2026 年

---

## 要点

- 收入 **增长**
    - 细节

> 这页讲两分钟

---

## 数据

说明文字

| 项目 | 金额 |
|---|---|
| 收入 | 1,200 |

---

## 图

![图](pic.png)
"""


def _prs(data):
    import pptx
    return pptx.Presentation(io.BytesIO(data))


def _slide_texts(prs):
    out = []
    for s in prs.slides:
        out.append(s.shapes.title.text if s.shapes.title is not None and s.shapes.title.has_text_frame else "")
    return out


class TestPptx:
    def test_slides_layouts_and_content(self, workspace, picture):
        data, info = W.build_pptx(PPT_MD, _resolver(workspace))
        prs = _prs(data)
        assert info[0] == "共 4 页" and _slide_texts(prs) == ["年度汇报", "要点", "数据", "图"]
        assert prs.slides[0].slide_layout.name == "Title Slide"
        assert prs.slides[1].slide_layout.name == "Title and Content"
        assert prs.slide_width > prs.slide_height, "16:9 宽屏"
        body = [sh for sh in prs.slides[1].placeholders if sh.placeholder_format.idx == 1][0]
        paras = body.text_frame.paragraphs
        assert [(p.level, p.text) for p in paras] == [(0, "收入 增长"), (1, "细节")]
        assert any(r.font.bold for r in paras[0].runs)
        assert prs.slides[1].notes_slide.notes_text_frame.text == "这页讲两分钟"
        tables = [sh for sh in prs.slides[2].shapes if sh.has_table]
        assert tables and tables[0].table.cell(1, 1).text == "1,200"
        assert any(sh.shape_type == 13 for sh in prs.slides[3].shapes), "图片页放了图"

    def test_placeholders_span_the_wide_slide_symmetrically(self):
        """自带模板是 4:3，改成 16:9 后占位符要跟着拉开：不然标题只占左边四分之三，看着偏左（实测）。"""
        prs = _prs(W.build_pptx("# 封面\n\n副标题\n\n---\n\n## 内容\n\n- a", lambda s: None)[0])
        for slide in prs.slides:
            for ph in slide.placeholders:
                right = prs.slide_width - ph.left - ph.width
                assert abs(ph.left - right) < prs.slide_width * 0.01, (ph.name, ph.left, right)

    def test_widening_keeps_every_placeholder_top_and_height(self):
        """只设 left / width 会给没写位置的占位符新建一个 top / height 为 0 的位置：PowerPoint 里
        标题被挤到最上面切掉一半（实测；LibreOffice 看不出来）。上下方向必须和原模板一样。"""
        import pptx
        orig, new = pptx.Presentation(), W._new_presentation()
        pairs = list(zip(orig.slide_layouts, new.slide_layouts)) + [(orig.slide_master, new.slide_master)]
        checked = 0
        for a_holder, b_holder in pairs:
            for a, b in zip(a_holder.placeholders, b_holder.placeholders):
                assert (b.top, b.height) == (a.top, a.height), (b_holder.name, b.name)
                checked += 1
        assert checked > 40

    def test_numbered_items_have_no_extra_bullet(self):
        from pptx.oxml.ns import qn
        prs = _prs(W.build_pptx("## 步骤\n\n1. 甲\n2. 乙\n\n- 丙", lambda s: None)[0])
        body = [sh for sh in prs.slides[0].placeholders if sh.placeholder_format.idx == 1][0]
        marks = [(p.text, p._p.pPr is not None and p._p.pPr.find(qn("a:buNone")) is not None)
                 for p in body.text_frame.paragraphs]
        assert marks == [("1. 甲", True), ("2. 乙", True), ("丙", False)], marks

    def test_edit_add_delete_set_move_and_no_duplicate_parts(self, workspace, picture):
        data, _ = W.build_pptx(PPT_MD, _resolver(workspace))
        new, summary = W.edit_pptx(data, [
            {"op": "replace", "find": "年度汇报", "with": "全年汇报"},
            {"op": "add_slide", "after": 1, "content": "## 新页\n\n- 甲"},
            {"op": "delete_slide", "slide": 5},
            {"op": "move_slide", "slide": 2, "to": 3},
            {"op": "set_slide", "slide": 1, "content": "# 重写封面\n\n副标题"},
            {"op": "add_slide", "after": 0, "content": "## 最前"},
        ], _resolver(workspace))
        names = zipfile.ZipFile(io.BytesIO(new)).namelist()
        assert len(names) == len(set(names)), "删过页再加页：python-pptx 默认会起重名部件，互相覆盖"
        assert _slide_texts(_prs(new)) == ["最前", "重写封面", "要点", "新页", "数据"]
        assert len(summary) == 6

    def test_replace_reaches_tables_and_notes(self, workspace, picture):
        data, _ = W.build_pptx(PPT_MD, _resolver(workspace))
        new, _ = W.edit_pptx(data, [{"op": "replace", "find": "1,200", "with": "9"},
                                    {"op": "replace", "find": "两分钟", "with": "三分钟"}], _resolver(workspace))
        prs = _prs(new)
        assert [sh for sh in prs.slides[2].shapes if sh.has_table][0].table.cell(1, 1).text == "9"
        assert prs.slides[1].notes_slide.notes_text_frame.text == "这页讲三分钟"

    @pytest.mark.parametrize("change, words", [
        ({"op": "delete_slide", "slide": 9}, "超出范围"),
        ({"op": "set_slide", "slide": "x", "content": "a"}, "页码"),
        ({"op": "add_slide", "after": 1, "content": " "}, "空"),
        ({"op": "insert_after", "anchor": "a", "content": "b"}, "不支持的 op"),
    ])
    def test_bad_changes(self, workspace, picture, change, words):
        data, _ = W.build_pptx(PPT_MD, _resolver(workspace))
        with pytest.raises(W.DocError, match=words):
            W.edit_pptx(data, [change], _resolver(workspace))


# ══════════════════════════════════════
# PDF
# ══════════════════════════════════════

def _run_pdf_script(code: str, *, platform: str = "windows", fonts: bool = True) -> str:
    """PDF 依赖进程里那个 QGuiApplication 的平台和字体：同一个 xdist 进程里前面的测试文件可能已经建了
    offscreen 的（还不一定指了字体目录），所以内容类用例放进干净的子进程跑，平台和字体都由用例指定。"""
    import sys
    env = {k: v for k, v in os.environ.items() if k not in ("QT_QPA_PLATFORM", "QT_QPA_FONTDIR")}
    env["QT_QPA_PLATFORM"] = platform
    if fonts and platform == "offscreen":
        env["QT_QPA_FONTDIR"] = os.path.join(os.environ.get("WINDIR", r"C:\\Windows"), "Fonts")
    env["PYTHONIOENCODING"] = "utf-8"
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    prelude = ("import sys, io, threading\nsys.path.insert(0, '.')\n"
               "from PySide6.QtGui import QGuiApplication\napp = QGuiApplication([])\n"
               "from src import doc_writers as W\n")
    done = subprocess.run([sys.executable, "-c", prelude + code], cwd=root, env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=120, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


class TestPdf:
    def test_pages_text_table_and_image(self, workspace, picture):
        out = _run_pdf_script(
            "import pypdf\n"
            f"data, info = W.build_pdf('# 报告 Report\\n\\n中文正文 body\\n\\n| a | b |\\n|---|---|\\n| 1 | 2 |\\n\\n---\\n\\n"
            f"## 第二页\\n\\n![图](pic.png)\\n', lambda s: {str(workspace)!r} + '/' + s)\n"
            "r = pypdf.PdfReader(io.BytesIO(data))\n"
            "print(len(r.pages), info[0], sum(len(p.images) for p in r.pages))\n"
            "print(r.pages[0].extract_text().replace('\\n', ' '))\n")
        head, text = out.splitlines()[0], out.splitlines()[1]
        assert head == "2 共 2 页 1", out
        assert "Report" in text and "body" in text and "报告" in text and "中文正文" in text, text

    def test_can_be_built_on_a_worker_thread(self):
        out = _run_pdf_script(
            "res = {}\n"
            "t = threading.Thread(target=lambda: res.setdefault('r', W.build_pdf('# 线程里 thread', lambda s: None)))\n"
            "t.start(); t.join()\nprint(res['r'][0][:5])\n")
        assert "%PDF" in out, out

    def test_no_fonts_is_refused_not_a_blank_pdf(self):
        """offscreen 不指字体目录：Qt 一个字体都没有，照样能出 PDF 但一个字没有（实测）。要明确拒绝。"""
        out = _run_pdf_script(
            "try:\n    W.build_pdf('# x', lambda s: None)\n    print('生成了')\n"
            "except W.DocError as e:\n    print('拒绝', e)\n", platform="offscreen", fonts=False)
        assert out.startswith("拒绝") and "QT_QPA_FONTDIR" in out, out

    def test_offscreen_with_font_dir_has_text(self):
        """命令行无界面运行（headless）建 offscreen 的 QApplication 时会指字体目录：有字。
        残留（已记在 core.md）：「文」这类和康熙部首共用字形的字，复制出来是部首，NFKC 归一化后一致。"""
        import unicodedata
        out = _run_pdf_script(
            "import pypdf\ndata, _ = W.build_pdf('# 报告 Report 中文', lambda s: None)\n"
            "print(pypdf.PdfReader(io.BytesIO(data)).pages[0].extract_text())\n", platform="offscreen")
        assert "Report" in out and "中文" in unicodedata.normalize("NFKC", out), out

    def test_empty_content_is_refused(self):
        with pytest.raises(W.DocError, match="空|图形环境|字体"):
            W.build_pdf("  ", lambda s: None)


# ══════════════════════════════════════
# 工具：走真实入口
# ══════════════════════════════════════

class TestTools:
    def test_write_excel_end_to_end(self, bound_session, workspace):
        with _confirming(_RecordingUI()) as ui:
            out, _ = _drive("write_excel", {"path": "out/报表.xlsx", "sheets": SALES})
        path = workspace / "out" / "报表.xlsx"
        assert out.startswith("已生成 Excel") and path.is_file(), out
        assert "销售：4 行 × 4 列，1 个图表" in out and "公式只写进去" in out
        assert "| 2 | 2026-01-01 | 1200 | 800 |" in ui.diffs[0], "确认卡上是读成文字的成品"
        assert any("报表.xlsx" in f for f in bound_session.verification["dirty_files"])

    def test_rejected_confirmation_writes_nothing(self, bound_session, workspace):
        with _confirming(_RecordingUI(approve=False)) as ui:
            out, _ = _drive("write_document", {"path": "a.docx", "content": "# x"})
        assert ui.diffs and "+# x" in ui.diffs[0], "确认卡真的弹了，给人看的是文字"
        assert "已拒绝" in out and not (workspace / "a.docx").exists(), out

    def test_undo_restores_original_bytes(self, bound_session, workspace):
        _drive("write_excel", {"path": "t.xlsx", "sheets": [{"name": "a", "rows": [["v1"]]}]})
        before = (workspace / "t.xlsx").read_bytes()
        out, _ = _drive("edit_excel", {"path": "t.xlsx", "changes": [{"op": "set", "cell": "A1", "value": "v2"}]})
        assert out.startswith("已修改 Excel"), out
        rec = fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())
        assert rec and rec["tool"] == "edit_excel"
        done = fh.execute_undo(rec["checkpoint_id"], session_id=bound_session.current_session_id,
                               workspace=fh.session_workspace())
        assert done["status"] == "ok" and (workspace / "t.xlsx").read_bytes() == before

    def test_edit_confirmation_shows_old_and_new_text(self, bound_session, workspace):
        _drive("write_excel", {"path": "t.xlsx", "sheets": [{"name": "a", "rows": [["旧值"]]}]})
        with _confirming(_RecordingUI()) as ui:
            _drive("edit_excel", {"path": "t.xlsx", "changes": [{"op": "set", "cell": "A1", "value": "新值"}]})
        assert "-| 1 | 旧值 |" in ui.diffs[0] and "+| 1 | 新值 |" in ui.diffs[0], ui.diffs[0]

    def test_loss_refusal_leaves_file_untouched(self, bound_session, workspace, tmp_path):
        (workspace / "rich.xlsx").write_bytes(_rich_xlsx(tmp_path))
        before = (workspace / "rich.xlsx").read_bytes()
        out, _ = _drive("edit_excel", {"path": "rich.xlsx",
                                       "changes": [{"op": "set", "sheet": "数据", "cell": "A1", "value": 1}]})
        assert out.startswith("没有修改") and "图片" in out and "write_excel 另存" in out, out
        assert (workspace / "rich.xlsx").read_bytes() == before

    @pytest.mark.parametrize("ext", [".docx", ".pptx", ".pdf"])
    def test_write_document_each_format(self, bound_session, workspace, picture, ext):
        from PySide6.QtGui import QFontDatabase
        out, _ = _drive("write_document", {"path": f"r{ext}", "content": PPT_MD})
        if ext == ".pdf" and not QFontDatabase.families() and not out.startswith("已生成"):
            # 浏览器排版用不了、退回简易排版，而这个 xdist 进程前面的测试建了没指字体目录的 offscreen 应用：
            # 必须明确拒绝、不写空白 PDF（浏览器排版自己找字体，不受影响）
            assert "找不到任何字体" in out and not (workspace / "r.pdf").exists(), out
            return
        assert out.startswith("已生成") and (workspace / f"r{ext}").stat().st_size > 1000, out
        assert "找不到" not in out, "相对路径的图片按项目根找到了"

    def test_edit_document_docx_and_pptx(self, bound_session, workspace, picture):
        _drive("write_document", {"path": "r.docx", "content": DOC_MD})
        _drive("write_document", {"path": "r.pptx", "content": PPT_MD})
        out1, _ = _drive("edit_document", {"path": "r.docx", "changes": [{"op": "replace", "find": "结尾", "with": "完"}]})
        out2, _ = _drive("edit_document", {"path": "r.pptx", "changes": [{"op": "delete_slide", "slide": 4}]})
        assert out1.startswith("已修改 Word") and out2.startswith("已修改 PPT"), (out1, out2)
        assert len(_prs((workspace / "r.pptx").read_bytes()).slides) == 3

    @pytest.mark.parametrize("tool, args, words", [
        ("edit_document", {"path": "x.pdf", "changes": [{"op": "replace", "find": "a", "with": "b"}]}, "PDF 改不了"),
        ("edit_document", {"path": "none.docx", "changes": [{"op": "append", "content": "a"}]}, "文件不存在"),
        ("edit_excel", {"path": "none.xlsx", "changes": [{"op": "set", "cell": "A1", "value": 1}]}, "新建用 write_excel"),
        ("write_excel", {"path": "a.xls", "sheets": [{"name": "a", "rows": [[1]]}]}, "老格式"),
        ("write_document", {"path": "a.txt", "content": "x"}, "只处理"),
        ("write_excel", {"path": "a.xlsx", "sheets": []}, "没有生成"),
    ])
    def test_refusals(self, bound_session, workspace, tool, args, words):
        out, _ = _drive(tool, args)
        assert words in out, out
        assert not any((workspace / n).exists() for n in ("a.xls", "a.txt", "a.xlsx"))

    def test_missing_library_says_what_to_install(self, bound_session, workspace, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, "pptx", None)          # import pptx 时报 ModuleNotFoundError
        out, _ = _drive("write_document", {"path": "m.pptx", "content": "# x"})
        assert "pip install python-pptx" in out and not (workspace / "m.pptx").exists(), out

    def test_writing_outside_the_project_asks_with_its_own_card(self, bound_session, workspace, tmp_path):
        """粘贴了桌面上的简历：修改版要能写在它旁边。以前点了允许才被拒、理由还是「符号链接」，
        模型只好写进工作区再用 copy 命令搬过去。现在弹「项目外」专用的确认卡，允许了就写。"""
        outside = tmp_path / "桌面" / "简历-修改版.docx"
        outside.parent.mkdir()
        with _confirming(_RecordingUI()) as ui:
            out, _ = _drive("write_document", {"path": str(outside), "content": "# x"})
        assert ui.ops == ["outside"], ui.ops
        assert out.startswith("已生成 Word") and outside.is_file(), out
        with _confirming(_RecordingUI(approve=False)) as ui:
            out, _ = _drive("write_document", {"path": str(tmp_path / "桌面" / "另一份.docx"), "content": "# y"})
        assert "已拒绝" in out and not (tmp_path / "桌面" / "另一份.docx").exists()

    def test_outside_writes_always_ask_even_in_accept_edits_mode(self, bound_session, workspace, tmp_path):
        from src import permission_modes as pm
        path = str(tmp_path / "外面.docx")
        bound_session.edit_path_allowlist.add(path)                 # 就算这个路径"信任过"
        for mode, allowed in (("accept_edits", False), ("auto", False), ("bypass", True)):
            pm.apply(bound_session, mode)
            assert pm.check_edit(bound_session, path, "outside") is allowed, mode
        pm.apply(bound_session, "manual")

    def test_an_outside_write_needs_the_users_approval_to_land(self, bound_session, workspace, tmp_path, monkeypatch):
        """项目外写入必须有确认卡上那次批准：哪条路径漏了批准，写盘这一步也不放行。"""
        from src import tools_edit
        monkeypatch.setattr(tools_edit, "approve_outside_write", lambda full: None)
        outside = tmp_path / "外面.docx"
        with _confirming(_RecordingUI()):
            out, _ = _drive("write_document", {"path": str(outside), "content": "# x"})
        assert "不在当前项目" in out and not outside.exists(), out

    def test_outside_write_can_be_undone(self, bound_session, workspace, tmp_path):
        outside = tmp_path / "外面.docx"
        with _confirming(_RecordingUI()):
            _drive("write_document", {"path": str(outside), "content": "# 第一版"})
            before = outside.read_bytes()
            _drive("edit_document", {"path": str(outside),
                                     "changes": [{"op": "replace", "find": "第一版", "with": "第二版"}]})
        assert outside.read_bytes() != before
        rec = fh.latest_undoable(bound_session.current_session_id, fh.session_workspace())
        assert rec and rec["tool"] == "edit_document"
        done = fh.execute_undo(rec["checkpoint_id"], session_id=bound_session.current_session_id,
                               workspace=fh.session_workspace())
        assert done["status"] == "ok" and outside.read_bytes() == before, done

    def test_delete_and_move_stay_inside_the_project_copy_out_asks(self, bound_session, workspace, tmp_path):
        outside = tmp_path / "外面"
        outside.mkdir()
        (outside / "来源.txt").write_text("外面的文件", encoding="utf-8")
        (workspace / "a.txt").write_text("项目里的", encoding="utf-8")
        out_del, _ = _drive("delete_path", {"path": str(outside / "来源.txt")})
        out_mv, _ = _drive("move_path", {"source": str(outside / "来源.txt"), "destination": "c.txt"})
        assert "删除和移动只限当前项目" in out_del and "删除和移动只限当前项目" in out_mv, (out_del, out_mv)
        assert (outside / "来源.txt").exists()
        with _confirming(_RecordingUI()) as ui:
            out_cp, _ = _drive("copy_path", {"source": "a.txt", "destination": str(outside / "b.txt")})
        assert ui.ops == ["outside"] and (outside / "b.txt").read_text(encoding="utf-8") == "项目里的", out_cp
        _drive("copy_path", {"source": str(outside / "来源.txt"), "destination": "d.txt"})
        assert (workspace / "d.txt").read_text(encoding="utf-8") == "外面的文件", "项目外的文件可以复制进来"

    def test_outside_code_file_only_needs_a_look_not_tests(self, bound_session, workspace, tmp_path):
        """项目外的 .py 不归这个项目的测试管：只要求看过（读回或 git_diff 指到它）。"""
        from src.verification import get_verification_gaps
        script = tmp_path / "桌面脚本.py"
        with _confirming(_RecordingUI()):
            _drive("write_file", {"path": str(script), "content": "print(1)\n"})
        v = bound_session.verification
        gaps = get_verification_gaps(v)
        assert not v["code_dirty_files"] and not any("run_tests" in g for g in gaps), gaps
        assert any("git_diff" in g for g in gaps)
        out, _ = _drive("git_diff", {"path": str(script)})
        assert "项目外" in out and "print(1)" in out, out
        assert not get_verification_gaps(v), get_verification_gaps(v)

    def test_reading_a_written_document_back_counts_as_reviewed(self, bound_session, workspace):
        """生成 Word 后 read_file 整份读回核对过，以前还因为没调 git_diff 被标「验证仍未完整完成」。"""
        from src.verification import get_verification_gaps
        _drive("write_document", {"path": "r.docx", "content": DOC_MD.replace("![图表](pic.png)", "")})
        v = bound_session.verification
        assert any("git_diff" in g for g in get_verification_gaps(v))
        _drive("read_file", {"path": "r.docx", "limit": 3})                      # 只读了一部分：不算
        assert any("git_diff" in g for g in get_verification_gaps(v))
        _drive("read_file", {"path": "r.docx"})
        assert not get_verification_gaps(v), get_verification_gaps(v)

    def test_reading_back_does_not_clear_code_changes(self, bound_session, workspace):
        """代码文件要看改动（diff），读最终内容不算；有代码改动时整个范围也不因为读回文档就算看过。"""
        from src.verification import get_verification_gaps
        _drive("write_file", {"path": "app.py", "content": "x = 1\n"})
        _drive("write_document", {"path": "r.docx", "content": "# 说明"})
        _drive("read_file", {"path": "app.py"})
        _drive("read_file", {"path": "r.docx"})
        assert any("git_diff" in g for g in get_verification_gaps(bound_session.verification))

    def test_plan_mode_blocks_them(self, bound_session, workspace):
        bound_session.agent_mode = "plan"
        try:
            out, _ = _drive("write_excel", {"path": "p.xlsx", "sheets": [{"name": "a", "rows": [[1]]}]})
        finally:
            bound_session.agent_mode = "act"
        assert "Plan" in out and not (workspace / "p.xlsx").exists(), out


# ══════════════════════════════════════
# git_diff：办公文档按文字对比
# ══════════════════════════════════════

def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, stdin=subprocess.DEVNULL)


class TestGitDiff:
    def test_tracked_untracked_and_staged_documents_show_as_text(self, bound_session, workspace):
        _git(workspace, "init", "-q")
        _git(workspace, "config", "user.email", "t@t")
        _git(workspace, "config", "user.name", "t")
        _drive("write_excel", {"path": "a.xlsx", "sheets": [{"name": "s", "rows": [["旧"]]}]})
        _git(workspace, "add", "a.xlsx")
        _git(workspace, "commit", "-qm", "init")
        _drive("edit_excel", {"path": "a.xlsx", "changes": [{"op": "set", "cell": "A1", "value": "新"}]})
        _drive("write_document", {"path": "n.docx", "content": "# 新文档"})
        out, _ = _drive("git_diff", {})
        assert "Binary files" not in out, out
        assert "-| 1 | 旧 |" in out and "+| 1 | 新 |" in out and "+# 新文档" in out, out
        _git(workspace, "add", "a.xlsx")
        staged, _ = _drive("git_diff", {"staged": True})
        assert "-| 1 | 旧 |" in staged and "+| 1 | 新 |" in staged, staged

    def test_without_git_documents_show_as_text(self, bound_session, workspace):
        _drive("write_document", {"path": "w.docx", "content": "# 第一版"})
        _drive("edit_document", {"path": "w.docx", "changes": [{"op": "replace", "find": "第一版", "with": "第二版"}]})
        out, _ = _drive("git_diff", {})
        assert "二进制" not in out and "+# 第二版" in out, out
