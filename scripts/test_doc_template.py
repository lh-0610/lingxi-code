"""往 Word / PPT 模板里填内容（src/doc_template.py）。"""
import datetime as dt
import io
import re
import zipfile

import pytest

from src import doc_template as D
from src.doc_writers import DocError

docx = pytest.importorskip("docx")
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def word(build):
    doc = docx.Document()
    build(doc)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def fill(data, values, items=(), ext=".docx", mark=D.MARK):
    return D.Template(data, ext, mark).fill(values, items)


def texts(data):
    return [p.text for p in docx.Document(io.BytesIO(data)).paragraphs]


def raw(paragraph, xml):
    """段落里直接放一段 XML。"""
    from docx.oxml import parse_xml
    for el in parse_xml(f"<w:p {W}>{xml}</w:p>"):
        paragraph._p.append(el)


def test_a_field_cut_in_pieces_is_still_found():
    """Word 常把 {{姓名}} 拆成好几截；换上去的字用开头那截的格式。"""
    def build(doc):
        p = doc.add_paragraph("尊敬的")
        p.add_run("{").bold = True
        for piece in ("{姓", "名", "}}，您"):
            p.add_run(piece)
        p.add_run("好 {{ 日期 }}").italic = True
    out = docx.Document(io.BytesIO(fill(word(build), {"姓名": "张三", "日期": "1月5日"}))).paragraphs[0]
    assert out.text == "尊敬的张三，您好 1月5日" and [(r.text, r.bold, r.italic) for r in out.runs if r.text] == [("尊敬的", None, None), ("张三", True, None), ("，您", None, None), ("好 1月5日", None, True)]


def test_every_place_is_filled():
    def build(doc):
        doc.sections[0].header.paragraphs[0].text = "编号 {{编号}}"
        doc.sections[0].footer.paragraphs[0].text = "{{编号}}"
        doc.add_table(1, 1).cell(0, 0).text = "{{姓名}}和{{姓名}}"
        raw(doc.add_paragraph("外面 {{姓名}}"), '<w:r><w:pict><v:shape xmlns:v="urn:schemas-microsoft-com:vml"><v:textbox><w:txbxContent><w:p><w:r><w:t>框里 {{姓名}}</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r>')
    data = word(build)
    assert D.Template(data, ".docx").names() == {("姓名", False): 4, ("编号", False): 2}
    with zipfile.ZipFile(io.BytesIO(fill(data, {"姓名": "李四 & <王>", "编号": 7}))) as z:
        whole = "".join(z.read(n).decode() for n in z.namelist() if n.startswith("word/") and n.endswith(".xml"))
    assert "{{" not in whole and whole.count("李四 &amp; &lt;王&gt;") == 4 and whole.count("编号 7") == 1


def test_text_boxes_are_stored_twice_and_counted_once():
    """Word 把文本框存两份，一份给老版本看。两份都要填，只数一次。"""
    def build(doc):
        box = "<w:txbxContent><w:p><w:r><w:t>{{姓名}}</w:t></w:r></w:p></w:txbxContent>"
        raw(doc.add_paragraph(), f'<w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="wps">{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback></mc:AlternateContent></w:r>')
    data = word(build)
    assert D.Template(data, ".docx").names() == {("姓名", False): 1}
    with zipfile.ZipFile(io.BytesIO(fill(data, {"姓名": "张三"}))) as z:
        assert z.read("word/document.xml").decode().count("张三") == 2


def test_untouched_parts_stay_byte_for_byte():
    data = word(lambda d: d.add_paragraph("{{a}}"))
    new = fill(data, {"a": 1})
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(io.BytesIO(new)) as z:
        assert z.namelist() == old.namelist() and [n for n in old.namelist() if old.read(n) != z.read(n)] == ["word/document.xml"]


def test_one_template_many_documents():
    template = D.Template(word(lambda d: d.add_paragraph("{{a}}")), ".docx")
    assert [texts(template.fill({"a": x})) for x in "甲乙"] == [["甲"], ["乙"]]


def items_doc(doc):
    t = doc.add_table(4, 3)
    for r, row in enumerate([["品名", "数量", "小计"], ["{{*品名}}", "{{*数量}}", "{{*小计|#,##0.00}}"], ["", "备注：{{*备注}}", ""], ["合计", "", "{{合计|大写}}"]]):
        for c, text in enumerate(row):
            t.cell(r, c).text = text


def test_rows_repeat_for_each_item():
    """一条明细占两行的，两行一起重复。"""
    rows = [{"品名": "笔", "数量": 2, "小计": 3, "备注": None}, {"品名": "纸", "数量": 10, "小计": "1234.5", "备注": "A4"}]
    table = docx.Document(io.BytesIO(fill(word(items_doc), {"合计": 1237.5}, rows))).tables[0]
    assert [[c.text for c in r.cells] for r in table.rows] == [["品名", "数量", "小计"], ["笔", "2", "3.00"], ["", "备注：", ""], ["纸", "10", "1,234.50"], ["", "备注：A4", ""], ["合计", "", "壹仟贰佰叁拾柒元伍角整"]]
    table = docx.Document(io.BytesIO(fill(word(items_doc), {"合计": 0}))).tables[0]
    assert [[c.text for c in r.cells] for r in table.rows][1:3] == [["", "", ""], ["", "备注：", ""]], "一条都没有：留一份空行，不剩 {{"


def test_a_star_outside_a_table_repeats_the_paragraph():
    out = texts(fill(word(lambda d: [d.add_paragraph(t) for t in ("名单", "{{*序号}}. {{*姓名}}（{{部门}}）", "完")]), {"部门": "财务"}, [{"序号": 1, "姓名": "甲"}, {"序号": 2, "姓名": "乙"}]))
    assert out == ["名单", "1. 甲（财务）", "2. 乙（财务）", "完"]


def test_copied_rows_have_no_duplicate_ids():
    def build(doc):
        t = doc.add_table(1, 1)
        t.cell(0, 0).text = "{{*a}}"
        t.rows[0]._tr.set("{http://schemas.microsoft.com/office/word/2010/wordml}paraId", "12345678")
    with zipfile.ZipFile(io.BytesIO(fill(word(build), {}, [{"a": 1}, {"a": 2}]))) as z:
        assert b"12345678" not in z.read("word/document.xml")


def test_line_breaks_in_a_value():
    p = docx.Document(io.BytesIO(fill(word(lambda d: d.add_paragraph("地址：{{地址}}。")), {"地址": "一行\r\n二行\n三行"}))).paragraphs[0]
    assert p.text == "地址：一行\n二行\n三行。" and p._p.xml.count("<w:br/>") == 2


def test_word_merge_fields_are_understood():
    """Word 自己的「插入合并域」，简单的和拆开写的两种；数据源设置去掉，不然每份打开都问。"""
    def build(doc):
        raw(doc.add_paragraph("甲："), '<w:fldSimple w:instr=" MERGEFIELD 姓名 \\* MERGEFORMAT "><w:r><w:rPr><w:b/></w:rPr><w:t>«姓名»</w:t></w:r></w:fldSimple>')
        raw(doc.add_paragraph("乙："), '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> MERGEFIELD "部 门" </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
                                      '<w:r><w:rPr><w:i/></w:rPr><w:t>«部 门»</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t>完</w:t></w:r>')
        raw(doc.add_paragraph("第"), '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>')
        from docx.oxml import parse_xml
        doc.settings.element.append(parse_xml(f'<w:mailMerge {W}><w:mainDocumentType w:val="formLetters"/></w:mailMerge>'))
    data = word(build)
    assert list(D.Template(data, ".docx").names()) == [("姓名", False), ("部 门", False)]
    new = fill(data, {"姓名": "张三", "部 门": "财务"})
    doc = docx.Document(io.BytesIO(new))
    assert [p.text for p in doc.paragraphs] == ["甲：张三", "乙：财务完", "第1"] and doc.paragraphs[0].runs[1].bold and doc.paragraphs[1].runs[1].italic
    with zipfile.ZipFile(io.BytesIO(new)) as z:
        assert b"mailMerge" not in z.read("word/settings.xml") and b" PAGE " in z.read("word/document.xml"), "页码域不动"


@pytest.mark.parametrize("mark, text", [("【】", "【姓名】{{不是}}"), ("[]", "[姓名]"), ("<<>>", "<<姓名>>"), ("《》", "《 姓名 》"), ("【】", "【姓名|@】")])
def test_other_marks(mark, text):
    assert texts(fill(word(lambda d: d.add_paragraph(text)), {"姓名": "张三"}, mark=mark))[0].replace("{{不是}}", "") == "张三"


@pytest.mark.parametrize("mark", ["", "【", "||", "abc"])
def test_bad_marks(mark):
    with pytest.raises(DocError, match="一对符号"):
        D.Template(word(lambda d: None), ".docx", mark)


@pytest.mark.parametrize("value, fmt, text", [
    ((dt.datetime(2026, 1, 5), "yyyy/m/d"), "", "2026/1/5"), ((1234.5, "#,##0.00"), "", "1,234.50"), ((1234.5, "#,##0.00"), "0", "1235"), ("2026-01-05", "yyyy年m月d日", "2026年1月5日"), ("20260105", "m月d日", "1月5日"),
    ("1,234.5", "大写", "壹仟贰佰叁拾肆元伍角整"), ((None, "0"), "", ""), (None, "大写", ""), ((110101199001011234, "General"), "", "110101199001011234"), ("007", "", "007"), ((12.0, "General"), "", "12"), (3, "", "3")])
def test_values_look_like_they_do_in_the_table(value, fmt, text):
    assert D.text_of(value, fmt) == text


@pytest.mark.parametrize("value, fmt", [("面议", "大写"), ("面议", "yyyy年"), (1e17, "大写")])
def test_values_that_cannot_be_written_that_way(value, fmt):
    with pytest.raises(DocError):
        D.text_of(value, fmt)


def test_file_names():
    assert D.file_name('a/b:c*"d"\n') == "a_b_c_d_" and D.file_name("con") == "_con" and D.file_name(" 张三. ") == "张三" and len(D.file_name("长" * 300)) == 80


def test_template_files_become_plain_documents():
    data = word(lambda d: d.add_paragraph("{{a}}"))
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as z, zipfile.ZipFile(out, "w") as new:
        for n in z.namelist():
            new.writestr(n, z.read(n).replace(b"wordprocessingml.document.main+xml", b"wordprocessingml.template.main+xml"))
    with pytest.raises(ValueError):
        docx.Document(io.BytesIO(out.getvalue()))
    assert texts(fill(out.getvalue(), {"a": 1}, ext=".dotx")) == ["1"]


def test_not_a_document():
    with pytest.raises(DocError, match="打不开"):
        D.Template(b"abc", ".docx")


# ── PPT ──

def test_slides():
    pptx = pytest.importorskip("pptx")
    from pptx.util import Inches
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "{{姓名}}的奖状"
    table = slide.shapes.add_table(2, 2, 0, 0, Inches(4), Inches(1)).table
    for r, c, text in ((0, 0, "项目"), (1, 0, "{{*项目}}"), (1, 1, "{{*分}}")):
        table.cell(r, c).text = text
    slide.notes_slide.notes_text_frame.text = "念：{{姓名}}"
    buf = io.BytesIO()
    prs.save(buf)
    out = pptx.Presentation(io.BytesIO(fill(buf.getvalue(), {"姓名": "张三\n李四"}, [{"项目": "跑", "分": 9}, {"项目": "跳", "分": 8}], ".pptx"))).slides[0]
    assert out.shapes.title.text_frame.text == "张三\v李四的奖状" and re.sub(r"\s", "", out.notes_slide.notes_text_frame.text) == "念：张三李四"
    table = next(s for s in out.shapes if s.has_table).table
    assert [[c.text for c in r.cells] for r in table.rows] == [["项目", ""], ["跑", "9"], ["跳", "8"]]
    ids = re.findall(r'rowId [^>]*val="(\d+)"', out.element.xml if hasattr(out.element, "xml") else "")
    assert len(ids) == len(set(ids))


# ── 审查出来的（2026-12-26）──

def _field(code, shown):
    return (f'<w:r><w:fldChar w:fldCharType="begin"/></w:r>{code}<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            f'<w:r><w:t>{shown}</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>')


def _code(text):
    return f'<w:r><w:instrText xml:space="preserve">{text}</w:instrText></w:r>'


def test_a_merge_field_inside_a_condition_is_not_ignored():
    """以前不填也不说：给李女士的信，抬头还是模板里那个「先生」。"""
    inner = _field(_code(" MERGEFIELD 性别 "), "男")
    data = word(lambda doc: raw(doc.add_paragraph("尊敬的"), _field(_code(" IF ") + inner + _code(' = "女" "女士" "先生" '), "先生")))
    with pytest.raises(DocError, match="条件域.*称呼"):
        D.Template(data, ".docx")


def test_the_format_a_merge_field_carries():
    data = word(lambda doc: [raw(doc.add_paragraph("应付"), _field(_code(' MERGEFIELD 金额 \\# "#,##0.00" '), "1.00")),
                             raw(doc.add_paragraph("日期"), _field(_code(' MERGEFIELD 日子 \\@ "yyyy年M月d日" \\* MERGEFORMAT '), "x"))])
    new = docx.Document(io.BytesIO(fill(data, {"金额": 1234.5, "日子": dt.date(2026, 1, 5)})))
    assert [p.text for p in new.paragraphs] == ["应付1,234.50", "日期2026年1月5日"]
    with pytest.raises(DocError, match="中文数字"):
        D.Template(word(lambda doc: raw(doc.add_paragraph(""), _field(_code(" MERGEFIELD 金额 \\* CHINESENUM2 "), "x"))), ".docx")


def test_merge_field_formats_the_way_word_does_them():
    """Word 的百分号不乘 100；日期域碰上「长期」照字写，不能一份都不给。"""
    data = word(lambda doc: [raw(doc.add_paragraph("涨"), _field(_code(' MERGEFIELD 涨幅 \\# "0.00%" '), "x")), raw(doc.add_paragraph("到"), _field(_code(' MERGEFIELD 到期 \\@ "yyyy-MM-dd" '), "x")),
                             raw(doc.add_paragraph("付"), _field(_code(' MERGEFIELD 钱 \\# "#,##0.00" '), "x"))])
    new = docx.Document(io.BytesIO(fill(data, {"涨幅": 12.5, "到期": "长期", "钱": "面议"})))
    assert [p.text for p in new.paragraphs] == ["涨12.50%", "到长期", "付面议"]
    new = docx.Document(io.BytesIO(fill(data, {"涨幅": "12.5", "到期": "2026/1/5", "钱": "1234.5"})))
    assert [p.text for p in new.paragraphs] == ["涨12.50%", "到2026-01-05", "付1,234.50"]
    with pytest.raises(DocError, match="不是日期"):
        fill(word(lambda doc: doc.add_paragraph("{{到期|yyyy-mm-dd}}")), {"到期": "长期"})
