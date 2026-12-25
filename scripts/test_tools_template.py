"""fill_template 工具：从表格取数、每份起名、问一次、写盘；以及 write_document 的 template 和 edit_document 的 fill_cell。"""
import datetime as dt
import io
import os

import pytest

import src.tools as tools
from src import hooks, run_records, state, streaming, table_query
from src import doc_writers as W
from src import docx_edit
from src.tools_template import fill_template
from test_tools_fs import _CardUI, _drive, _no_real_models, bound, workspace  # noqa: F401

docx = pytest.importorskip("docx")
openpyxl = pytest.importorskip("openpyxl")


@pytest.fixture(autouse=True)
def clean():
    yield
    table_query.forget()
    if table_query._timer is not None:
        table_query._timer.cancel()


def make_doc(path, *paragraphs, rows=()):
    doc = docx.Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    if rows:
        t = doc.add_table(len(rows), len(rows[0]))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                t.cell(r, c).text = text
    doc.save(path)


def text(path):
    doc = docx.Document(path)
    return "\n".join([*(p.text for p in doc.paragraphs), *("|".join(c.text for c in r.cells) for t in doc.tables for r in t.rows)])


@pytest.fixture
def people(workspace):  # noqa: F811
    """带格式的表：日期、金额、认不成数的「面议」、竖着合并的部门、合计行。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "名单"
    for row in (["姓名", "部门", "入职", "工资", "状态"], ["张三", "财务", dt.datetime(2026, 1, 5), 8000.5, "在职"], ["李四", None, dt.datetime(2025, 12, 31), 12000, "离职"], ["王五", "销售", dt.datetime(2024, 2, 29), "面议", "在职"],
                ["合计", None, None, 20000.5, None]):
        ws.append(row)
    ws.merge_cells("B2:B3")
    for r in range(2, 6):
        ws.cell(r, 3).number_format, ws.cell(r, 4).number_format = 'yyyy"年"m"月"d"日"', "#,##0.00"
    wb.create_sheet("别的").append(["x"])
    wb.save(workspace / "人员.xlsx")
    make_doc(workspace / "通知.docx", "{{姓名}}（{{部门}}）：{{入职}}入职，工资 {{工资}}。{{公司}}")
    return workspace


BATCH = {"template": "通知.docx", "output": "通知书/{{姓名}}.docx", "data": "人员.xlsx", "sheet": "名单", "values": {"公司": "某某公司"}}


def test_one_document_per_row_as_the_table_shows_it(people):
    out, ui = _drive("fill_template", BATCH)
    assert text(people / "通知书/张三.docx") == "张三（财务）：2026年1月5日入职，工资 8,000.50。某某公司"
    assert text(people / "通知书/李四.docx") == "李四（财务）：2025年12月31日入职，工资 12,000.00。某某公司", "合并的部门也有"
    assert text(people / "通知书/王五.docx") == "王五（销售）：2024年2月29日入职，工资 面议。某某公司", "认不成数的照写"
    assert "3 份 Word" in out and sorted(os.listdir(people / "通知书")) == ["张三.docx", "李四.docx", "王五.docx"], "合计行不算一个人"


def test_one_card_lists_every_file_and_the_first_one(people):
    _out, ui = _drive("fill_template", BATCH)
    ((path, diff, op),) = [c[:3] for c in ui.cards]
    assert path == "(3 份 Word)" and op == "edit" and all(f"{n}.docx" in diff for n in ("张三", "李四", "王五")) and "工资 8,000.50" in diff and "工资 面议" not in diff


def test_refused_means_nothing_written(people):
    out, _ui = _drive("fill_template", BATCH, _CardUI(approve=False))
    assert "拒绝" in out and not (people / "通知书").exists()


def test_each_file_can_be_undone_and_overwriting_is_said(people):
    _drive("fill_template", BATCH)
    make_doc(people / "通知书/张三.docx", "手改过")
    out, ui = _drive("fill_template", BATCH)
    assert "3 份会盖掉已有的" in ui.cards[0][1] and "张三（财务）" in text(people / "通知书/张三.docx")


def test_only_some_rows(people):
    out, _ui = _drive("fill_template", {**BATCH, "where": "状态 = '在职' ORDER BY 入职", "output": "{{序号}}_{{姓名}}.docx"})
    assert "2 份" in out and (people / "1_王五.docx").exists() and (people / "2_张三.docx").exists()
    assert "没有符合条件的行" in _drive("fill_template", {**BATCH, "where": "状态 = '没有'"})[0]
    assert "no such column" in _drive("fill_template", {**BATCH, "where": "状太 = '在职'"})[0]
    assert "只能查" in _drive("fill_template", {**BATCH, "where": "1=1; drop table 名单"})[0] or "一次只能查一句" in _drive("fill_template", {**BATCH, "where": "1=1; drop table 名单"})[0]


@pytest.mark.parametrize("change, words", [
    ({"values": {}}, "没有值：公司"), ({"sheet": ""}, "好几个工作表"), ({"sheet": "无"}, "没有叫「无」"), ({"output": "通知书.docx"}, "带上字段"), ({"output": "{{部门}}.docx"}, "重名"), ({"output": "{{姓名}}.pdf"}, "要写成 .docx"),
    ({"output": "{{名字}}.docx"}, "没有值：名字"), ({"data": "没有.xlsx"}, "文件不存在"), ({"template": "没有.docx"}, "模板不存在"), ({"template": "人员.xlsx"}, "模板只能是"), ({"items": [{"a": 1}]}, "只能给一个"),
    ({"group_by": "无"}, "没有「无」这一列"), ({"data": "", "group_by": "部门"}, "一起用"), ({"mark": "【】"}, "{{}}")])
def test_what_is_wrong_is_said_and_nothing_is_written(people, change, words):
    before = sorted(os.listdir(people))
    out, ui = _drive("fill_template", {**BATCH, **change})
    assert out.startswith("没有生成") and words in out and not ui.cards and sorted(os.listdir(people)) == before


def test_given_values_win_over_the_table(people):
    _drive("fill_template", {**BATCH, "values": {"公司": "某某", "部门": "总部"}})
    assert "张三（总部）" in text(people / "通知书/张三.docx")


def test_limits(people, monkeypatch):
    from src import tools_template
    monkeypatch.setattr(table_query, "PICK_MAX", 2)
    assert "有 3 行，一次最多 2 行" in _drive("fill_template", BATCH)[0]
    monkeypatch.undo()
    monkeypatch.setattr(tools_template, "MAX_DOCS", 2)
    assert "一共 3 份，一次最多 2 份" in _drive("fill_template", BATCH)[0]


def test_written_files_count_as_changed(people, monkeypatch):
    """不标的话，完成前不会要求看一眼改了什么。"""
    from src import tools_template
    seen = []
    monkeypatch.setattr(tools_template, "_mark_current_dirty", seen.append)
    _drive("fill_template", BATCH)
    assert sorted(map(os.path.basename, seen)) == sorted(os.listdir(people / "通知书"))


def test_a_sheet_that_lies_about_its_size(people):
    """有的程序把范围写成 A1，不重新认就只读得到一格。"""
    import zipfile
    path, out = people / "人员.xlsx", io.BytesIO()
    with zipfile.ZipFile(path) as z, zipfile.ZipFile(out, "w") as new:
        for n in z.namelist():
            new.writestr(n, z.read(n).replace(b'<dimension ref="A1:E5"', b'<dimension ref="A1"') if n.endswith("sheet1.xml") else z.read(n))
    assert b'ref="A1:E5"' not in zipfile.ZipFile(io.BytesIO(out.getvalue())).read("xl/worksheets/sheet1.xml").split(b"<sheetData")[0]
    path.write_bytes(out.getvalue())
    _drive("fill_template", BATCH)
    assert "8,000.50" in text(people / "通知书/张三.docx")


def test_blank_cells_are_reported(people):
    (people / "表.csv").write_text("姓名,电话\n甲,  \n乙,123\n丙,\n", encoding="utf-8")
    make_doc(people / "a.docx", "{{姓名}} {{电话}}")
    out, _ui = _drive("fill_template", {"template": "a.docx", "output": "{{姓名}}.docx", "data": "表.csv"})
    assert "电话 2 处（甲.docx、丙.docx）" in out and text(people / "甲.docx") == "甲 "


def test_error_cells_stop_it(people):
    wb = openpyxl.load_workbook(people / "人员.xlsx")
    wb["名单"]["D3"] = "#DIV/0!"
    wb.save(people / "人员.xlsx")
    assert "第 3 行的「工资」是错误值" in _drive("fill_template", BATCH)[0]


ORDERS = "单号,客户,品名,数量\nA1,甲公司,笔,2\nA2,乙公司,纸,5\nA1,甲公司,本,1\n"


def test_rows_with_the_same_number_go_into_one_document(people):
    (people / "订单.csv").write_text(ORDERS, encoding="utf-8")
    make_doc(people / "送货单.docx", "{{单号}} {{客户}}", rows=[["", "品名", "数量"], ["{{*序号}}", "{{*品名}}", "{{*数量}}"]])
    args = {"template": "送货单.docx", "data": "订单.csv", "output": "{{单号}}.docx"}
    out, _ui = _drive("fill_template", {**args, "group_by": "单号"})
    assert "合成 2 份" in out and "写得不一样" not in out
    assert text(people / "A1.docx") == "A1 甲公司\n|品名|数量\n1|笔|2\n2|本|1" and text(people / "A2.docx") == "A2 乙公司\n|品名|数量\n1|纸|5"
    assert "group_by" in _drive("fill_template", args)[0]
    (people / "订单.csv").write_text(ORDERS.replace("A1,甲公司,本", "A1,甲分公司,本"), encoding="utf-8")
    assert "「客户」写得不一样" in _drive("fill_template", {**args, "group_by": "单号"})[0]


def test_a_whole_table_into_one_document(people):
    (people / "明细.csv").write_text("品名,数量\n笔,2\n纸,5\n", encoding="utf-8")
    make_doc(people / "报价.docx", "给 {{客户}}", rows=[["{{*品名}}", "{{*数量}}"]])
    out, ui = _drive("fill_template", {"template": "报价.docx", "output": "甲.docx", "data": "明细.csv", "values": {"客户": "甲"}})
    assert text(people / "甲.docx") == "给 甲\n笔|2\n纸|5" and ui.cards[0][0].endswith("甲.docx") and out.startswith("已生成 Word")


def test_a_single_document_from_values(people):
    make_doc(people / "合同.docx", "甲方 {{甲方}}，{{金额|大写}}", rows=[["{{*项}}"]])
    out, _ui = _drive("fill_template", {"template": "合同.docx", "output": "out/合同.docx", "values": {"甲方": "某某", "金额": 1200.5, "多余": 1}, "items": [{"项": "a"}, {"项": "b"}]})
    assert text(people / "out/合同.docx") == "甲方 某某，壹仟贰佰元伍角整\na\nb" and "多余" in out and "没用上" in out
    assert "没有值：项" in _drive("fill_template", {"template": "合同.docx", "output": "x.docx", "values": {"甲方": 1, "金额": 1}, "items": [{"顶": 1}]})[0]
    assert "明细" in _drive("fill_template", {"template": "合同.docx", "output": "x.docx", "values": {"甲方": 1, "金额": 1}})[0]
    assert "把模板盖掉" in _drive("fill_template", {"template": "合同.docx", "output": "合同.docx", "values": {"甲方": 1, "金额": 1}, "items": [{"项": 1}]})[0]


def test_listing_the_fields(people):
    def ask(path):
        return fill_template.invoke({"template": path})
    make_doc(people / "a.docx", "{{甲}} {{乙}} {{甲}}", rows=[["{{*品名}}"]])
    assert "甲（2 处）、乙" in ask("a.docx") and "明细" in ask("a.docx") and "品名" in ask("a.docx")
    make_doc(people / "b.docx", "尊敬的【姓名】，【日期】")
    assert 'mark="【】"' in ask("b.docx") and "【姓名、日期】" in ask("b.docx")
    make_doc(people / "c.docx", "姓名：______ 电话：____")
    assert "2 处下划线空格" in ask("c.docx") and "edit_document" in ask("c.docx")


def test_outside_the_project_asks_every_time(people, bound, tmp_path_factory):  # noqa: F811
    away = tmp_path_factory.mktemp("外面")
    out, ui = _drive("fill_template", {**BATCH, "output": str(away / "{{姓名}}.docx")}, sess=bound)
    assert ui.cards[0][2] == "outside" and len(os.listdir(away)) == 3 and "3 份" in out


def test_stop_in_the_middle_says_how_many(people, monkeypatch):
    from src import tools_edit
    real, n = tools_edit._locked_write, []

    def slow(*a, **k):
        n.append(1)
        if len(n) == 2:
            state.stop_flag = True
        return real(*a, **k)
    monkeypatch.setattr(tools_edit, "_locked_write", slow)
    try:
        out = fill_template.invoke(BATCH)
    finally:
        state.stop_flag = False
    assert "只写了前 2 份" in out and len(os.listdir(people / "通知书")) == 2


def test_it_is_known_as_a_writing_tool():
    assert "fill_template" in hooks.EDIT_TOOLS and "fill_template" in run_records._FILE_ONLY_TOOLS and "fill_template" not in streaming.PLAN_MODE_READONLY_TOOLS and "fill_template" not in streaming.PARALLEL_SAFE_TOOLS
    assert "通知.docx → 通知书/{{姓名}}.docx · 数据 人员.xlsx" in str(streaming.describe_tool_call("fill_template", BATCH)) and "fill_template" in tools.TOOL_DISPLAY_NAMES
    ledger = {}
    state.record_tool_in_ledger(ledger, "fill_template", BATCH, "已生成 3 份 Word")
    state.record_tool_in_ledger(ledger, "write_excel", {"path": "a.xlsx"}, "已生成 Excel：a.xlsx")
    state.record_tool_in_ledger(ledger, "edit_document", {"path": "b.docx"}, "没有修改：x")
    assert ledger["files"] == {"通知书/{{姓名}}.docx": "已生成（套模板）", "a.xlsx": "已生成（表格）"}, "表格和文档的结果不是「成功」开头，以前一直没记进台账"


# ── 照公司模板的版面写 ──

@pytest.fixture
def company(workspace):  # noqa: F811
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt
    doc = docx.Document()
    doc.sections[0].header.paragraphs[0].text = "某某公司 机密"
    doc.add_paragraph("很长的一行但主要是字段：{{这里是一个名字特别特别长的字段一}}{{这里是一个名字特别特别长的字段二}}{{这里是一个名字特别特别长的字段三}}{{这里是一个名字特别特别长的字段四}}")
    doc.sections[0].left_margin = Cm(4)
    doc.add_paragraph("封面标题").alignment = WD_ALIGN_PARAGRAPH.CENTER
    for body in ("这是模板里的正文，每段都首行缩进，字体是直接设的，不在样式里。", "再来一段正文，写得长一点，和上面一段的样子一模一样。"):
        p = doc.add_paragraph()
        p.paragraph_format.first_line_indent = Pt(24)
        run = p.add_run(body)
        run.font.name, run.font.size = "仿宋", Pt(16)
    doc.add_paragraph("只出现一次的提示语，样子和正文不同，不该照着它写。")
    doc.add_table(1, 1, style="Light Grid Accent 1")
    doc.save(workspace / "公司.docx")
    return workspace


def test_a_new_document_in_the_company_look(company):
    from docx.shared import Cm, Pt
    out, _ui = _drive("write_document", {"path": "报告.docx", "content": "# 总结\n\n第一段**重点**。\n\n- 一条\n\n| a | b |\n|---|---|\n| 1 | 2 |", "template": "公司.docx"})
    doc = docx.Document(company / "报告.docx")
    p = next(p for p in doc.paragraphs if p.text == "第一段重点。")
    assert doc.sections[0].header.paragraphs[0].text == "某某公司 机密" and abs(doc.sections[0].left_margin - Cm(4)) < 1000
    assert p.paragraph_format.first_line_indent == Pt(24) and [(r.font.name, r.font.size, r.bold) for r in p.runs] == [("仿宋", Pt(16), None), ("仿宋", Pt(16), True), ("仿宋", Pt(16), None)]
    assert doc.tables[0].style.name == "Light Grid Accent 1" and "封面标题" not in text(company / "报告.docx") and "没有带过来" in out and doc.paragraphs[0].style.name == "Heading 1"


def test_the_place_for_the_body_can_be_marked(company):
    doc = docx.Document(company / "公司.docx")
    doc.add_paragraph("{{正文}}")
    doc.add_paragraph("盖章处")
    doc.save(company / "公司.docx")
    out, _ui = _drive("write_document", {"path": "报告.docx", "content": "新的内容", "template": "公司.docx"})
    lines = [p.text for p in docx.Document(company / "报告.docx").paragraphs]
    assert lines[1] == "封面标题" and lines[-2:] == ["新的内容", "盖章处"] and "带过来" not in out and "没填的字段：这里是一个名字特别特别长的字段一、" in out


def test_run_properties_stay_in_order(company):
    """rPr 里的先后是规定死的，乱了 Word 说文件损坏。"""
    _drive("write_document", {"path": "报告.docx", "content": "a**b***c*`d` [e](https://x.y)", "template": "公司.docx"})
    from docx.oxml.ns import qn
    order = [qn(f"w:{t}") for t in W._RPR_ORDER]
    for rpr in docx.Document(company / "报告.docx").element.body.iter(qn("w:rPr")):
        at = [order.index(c.tag) for c in rpr]
        assert at == sorted(at) and len(at) == len(set(at))


def test_templates_that_do_not_fit(company):
    for args, words in (({"path": "a.pptx", "template": "公司.docx"}, ".pptx / .potx"), ({"path": "a.pdf", "template": "公司.docx"}, "PDF 不能套模板"), ({"path": "a.docx", "template": "没有.docx"}, "不存在")):
        assert words in _drive("write_document", {"content": "x", **args})[0]


def test_slides_in_the_company_look(workspace):  # noqa: F811
    pptx = pytest.importorskip("pptx")
    prs = pptx.Presentation()
    from copy import deepcopy
    layout = prs.slide_layouts[1]
    layout.name = "公司内容页"
    more = deepcopy(layout.placeholders[1]._element)
    more.nvSpPr.nvPr.find("{http://schemas.openxmlformats.org/presentationml/2006/main}ph").set("idx", "20")
    layout.placeholders[1]._element.addnext(more)
    for _ in range(3):
        prs.slides.add_slide(prs.slide_layouts[0]).shapes.title.text = "旧的"
    prs.save(workspace / "公司.pptx")
    out, _ui = _drive("write_document", {"path": "新.pptx", "content": "# 封面\n\n副标题\n\n---\n\n# 第二页\n\n- 一条\n\n---\n\n# 只有标题", "template": "公司.pptx"})
    new = pptx.Presentation(workspace / "新.pptx")
    assert [s.shapes.title.text for s in new.slides] == ["封面", "第二页", "只有标题"] and new.slides[1].slide_layout.name == "公司内容页" and new.slide_width == prs.slide_width and "3 页幻灯片没有带过来" in out
    assert all(ph.text_frame.text.strip() for s in new.slides for ph in s.placeholders), "没用上的占位符不留"


# ── 表单里的空格子 ──

def form(*rows):
    buf = io.BytesIO()
    doc = docx.Document()
    t = doc.add_table(len(rows), len(rows[0]))
    for r, row in enumerate(rows):
        for c, one in enumerate(row):
            t.cell(r, c).text = one
    doc.save(buf)
    return buf.getvalue()


def cells(data):
    return [[c.text for c in r.cells] for t in docx.Document(io.BytesIO(data)).tables for r in t.rows]


def test_filling_the_blank_beside_a_label():
    data = form(["姓 名：", "", "电话", "旧的"], ["品名", "数量", "", ""], ["", "", "", ""])
    new, said = docx_edit.edit_docx(data, [{"op": "fill_cell", "label": "姓名", "text": "张三"}, {"op": "fill_cell", "label": "电话", "text": "123"}, {"op": "fill_cell", "label": "品名", "text": "{{*品名}}", "side": "below"}], None)
    assert cells(new) == [["姓 名：", "张三", "电话", "123"], ["品名", "数量", "", ""], ["{{*品名}}", "", "", ""]] and "原来是「旧的」" in said[1] and "原来" not in said[0]


def test_below_follows_the_column_when_cells_are_merged():
    doc = docx.Document(io.BytesIO(form(["甲", "", "乙"], ["", "", ""])))
    doc.tables[0].cell(0, 0).merge(doc.tables[0].cell(0, 1))
    buf = io.BytesIO()
    doc.save(buf)
    assert cells(docx_edit.edit_docx(buf.getvalue(), [{"op": "fill_cell", "label": "乙", "text": "x", "side": "below"}], None)[0])[1] == ["", "", "x"]


@pytest.mark.parametrize("change, words", [({"label": "无"}, "没有写着"), ({"label": "甲"}, "分不清"), ({"label": "尾"}, "没有格子了"), ({"label": ""}, "label"), ({"label": "尾", "side": "left"}, "side"), ({"label": "尾", "side": "below"}, "没有格子了")])
def test_when_the_label_does_not_decide(change, words):
    with pytest.raises(W.DocError, match=words):
        docx_edit.edit_docx(form(["甲", "甲"], ["a", "尾"]), [{"op": "fill_cell", "text": "x", **change}], None)


def test_people_filtered_out_are_mentioned(workspace):  # noqa: F811
    """名单里筛掉的行照样生成了一份，以前没说。"""
    import openpyxl
    wb = openpyxl.Workbook()
    for row in (["姓名"], ["张三"], ["李四"]):
        wb.active.append(row)
    wb.active.row_dimensions[3].hidden = True
    wb.save(workspace / "名单.xlsx")
    doc = docx.Document()
    doc.add_paragraph("{{姓名}}")
    doc.save(workspace / "模板.docx")
    out = tools.fill_template.invoke({"template": "模板.docx", "data": "名单.xlsx", "output": "出/{{姓名}}.docx"})
    assert "2 份" in out and "藏起来或筛掉" in out and "第 3 行" in out


# ── 真模型用出来的（2026-12-26，本机 qwen3.5）──

@pytest.mark.parametrize("output", ["出/{{姓名}.docx", "出/{姓名}}.docx"])
def test_a_field_written_wrong_in_the_name(people, output):
    """少写一个括号：以前报「要带上字段，如 {{姓名}_{{姓名}}.docx」，例子自己都是错的，模型又原样试了一遍。"""
    out = tools.fill_template.invoke({**BATCH, "output": output})
    assert "字段没写对" in out and "{{" in out.split("如 ")[1] and out.count("}}") >= 1 and "_{{" not in out


def test_looking_at_one_of_many_is_enough(people, workspace):  # noqa: F811
    """一百份通知不用一份份读回来；还没看过时，说的也是「读回来看看」，不是对二进制文件没用的 git_diff。"""
    from src import session, verification as V
    from src.tools_read import read_file
    v = session.get_verification()
    V.reset_verification(v)
    tools.fill_template.invoke({**BATCH, "output": "出/{{姓名}}.docx"})
    made = sorted((workspace / "出").glob("*.docx"))
    assert len(made) > 1 and len(v["dirty_files"]) == len(made)
    [gap] = V.gaps_from_state(v)
    assert "还没看过成品" in gap and "read_file" in gap
    read_file.invoke({"path": f"出/{made[0].name}"})
    assert V.gaps_from_state(v) == []
    tools.fill_template.invoke({**BATCH, "output": "出/{{姓名}}.docx"})
    assert V.gaps_from_state(v), "又写了一遍，要重新看"


def test_one_changed_afterwards_has_to_be_looked_at_itself(people, workspace):  # noqa: F811
    from src import session, verification as V
    from src.tools_read import read_file
    v = session.get_verification()
    V.reset_verification(v)
    tools.fill_template.invoke({**BATCH, "output": "出/{{姓名}}.docx"})
    first, second, *_ = sorted((workspace / "出").glob("*.docx"))
    tools.edit_document.invoke({"path": f"出/{second.name}", "changes": [{"op": "append", "content": "另外说一句"}]})
    read_file.invoke({"path": f"出/{first.name}"})
    assert V.gaps_from_state(v), "单独又改过的那份没人看过"
    read_file.invoke({"path": f"出/{second.name}"})
    assert V.gaps_from_state(v) == []
