"""修改 Word：留痕、批注、表格增删行、页眉页脚、目录（src/docx_edit.py、docx_toc.py）。

留痕对不对这样核对：把修订全部接受，得到的和直接改的一样；全部拒绝，得到的和原来一样（`settle`，规矩和真 Word 逐份比过，
见 test_office_real.py）。
"""
import io
import re
import zipfile

import pytest

from src import docx_edit as X
from src import docx_toc
from src.doc_formats import read_docx
from src.doc_writers import DocError

from test_tools_fs import _drive, _no_real_models, workspace  # noqa: F401,E402

docx = pytest.importorskip("docx")
W = X._W


def make(build):
    doc = docx.Document()
    build(doc)
    return save(doc)


def save(doc):
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def edit(data, *changes, track=False):
    return X.edit_docx(data, list(changes), lambda src: None, track)


def settle(data, accept: bool):
    """接受（或拒绝）全部修订以后的样子：[每一段的字]，表格一行一项。"""
    doc = docx.Document(io.BytesIO(data))
    body = doc.element.body
    keep, lose = ("ins", "del") if accept else ("del", "ins")
    for tr in list(body.iter(W + "tr")):
        if tr.find(f"{W}trPr/{W}{lose}") is not None:
            tr.getparent().remove(tr)
    for el in list(body.iter(W + lose)):
        if el.getparent() is not None and el.getparent().tag not in (W + "rPr", W + "trPr"):
            el.getparent().remove(el)
    out = []

    def words(p):
        return "".join((t.text or "") if t.tag in (W + "t", W + "delText") else "\n" for t in p.iter(W + "t", W + "delText", W + "br"))
    carry = ""
    for el in body:
        if el.tag == W + "tbl":
            out += ["|".join("/".join(words(p) for p in tc.iter(W + "p")) for tc in tr.iter(W + "tc")) for tr in el.iter(W + "tr")]
        elif el.tag == W + "p":
            carry += words(el)
            if el.find(f"{W}pPr/{W}rPr/{W}{lose}") is None:                 # 回车也没了的，和下一段接起来
                out.append(carry)
                carry = ""
    return out + ([carry] if carry else [])


def plain(data):
    return settle(data, True)


CONTRACT = make(lambda d: [d.add_paragraph("甲方应在收到货物后三十日内付款，违约金为 1,200 元。"), d.add_paragraph("第二条 保密"), d.add_paragraph("双方应当保密。"), d.add_table(2, 2)])


@pytest.fixture
def table():
    def build(doc):
        doc.add_paragraph("清单")
        t = doc.add_table(3, 2)
        for r, row in enumerate([["品名", "数量"], ["笔", "2"], ["纸", "5"]]):
            for c, text in enumerate(row):
                t.cell(r, c).text = text
        t.cell(1, 0).paragraphs[0].runs[0].bold = True
        doc.add_paragraph("完")
    return make(build)


CHANGES = [
    {"op": "replace", "find": "三十日", "with": "十五日"}, {"op": "replace", "find": "货物", "with": ""}, {"op": "replace", "find": "1,200", "with": "1,500"}, {"op": "replace", "find": "付款", "with": "一次性付款"}, {"op": "replace", "find": "甲方", "with": "乙方"},
    {"op": "replace", "find": "保密", "with": "严格保密", "all": True}, {"op": "insert_after", "anchor": "第二条", "content": "新的**一段**\n\n- 一条\n\n| a | b |\n|---|---|\n| 1 | 2 |"}, {"op": "insert_before", "anchor": "双方", "content": "前面"},
    {"op": "delete", "anchor": "第二条"}, {"op": "append", "content": "末尾"}]


@pytest.mark.parametrize("change", CHANGES, ids=lambda c: c["op"] + str(c.get("find", "")))
def test_accepting_gives_the_plain_edit_and_rejecting_gives_the_original(change):
    marked, said = edit(CONTRACT, change, track=True)
    assert settle(marked, True) == plain(edit(CONTRACT, change)[0]) != plain(CONTRACT) and settle(marked, False) == plain(CONTRACT)
    assert "处修订" in said[-1]


def test_all_of_them_together():
    marked, _ = edit(CONTRACT, *CHANGES[:-2], *CHANGES[-1:], track=True)
    assert settle(marked, True) == plain(edit(CONTRACT, *CHANGES[:-2], *CHANGES[-1:])[0]) and settle(marked, False) == plain(CONTRACT)
    ids = re.findall(r'<w:(?:ins|del) [^>]*w:id="(\d+)"', docx.Document(io.BytesIO(marked)).element.xml)
    assert len(ids) == len(set(ids)) > 10


def marks(data):
    """[(删了什么, 加了什么)] 按出现的先后。"""
    xml = docx.Document(io.BytesIO(data)).element
    return [("".join(t.text for t in el.iter(W + "delText")), "") if el.tag == W + "del" else ("", "".join(t.text or "" for t in el.iter(W + "t"))) for el in xml.iter(W + "ins", W + "del") if el.find(W + "r") is not None]


@pytest.mark.parametrize("find, new, shown", [
    ("甲方应在收到货物后三十日内付款", "甲方应在收到货物后十五日内付款", [("", "十五"), ("三十", "")]), ("违约金为 1,200 元", "违约金为 1,500 元", [("", "1,500"), ("1,200", "")]), ("日内付款", "日内一次性付款", [("", "一次性")]), ("货物后", "后", [("货物", "")])])
def test_only_what_changed_is_marked(find, new, shown):
    """整句换掉的话，看的人找不到改了哪个字。数字不拆开。"""
    assert sorted(marks(edit(CONTRACT, {"op": "replace", "find": find, "with": new}, track=True)[0])) == sorted(shown)


def test_looks_are_kept_piece_by_piece():
    def build(doc):
        p = doc.add_paragraph("前")
        p.add_run("粗的字").bold = True
        p.add_run("斜的字").italic = True
        r = p.add_run("表")
        r.add_tab()
        r.add_text("后")
        r.add_break()
        r.add_text("尾")
    marked, _ = edit(make(build), {"op": "replace", "find": "的字斜", "with": "新"}, {"op": "replace", "find": "后", "with": "末"}, track=True)
    p = docx.Document(io.BytesIO(marked)).paragraphs[0]._p
    runs = [("".join(t.text or "" for t in r.iter(W + "t", W + "delText")), r.find(f"{W}rPr/{W}b") is not None, r.find(f"{W}rPr/{W}i") is not None, r.getparent().tag.rpartition("}")[2]) for r in p.iter(W + "r")]
    assert ("粗", True, False, "p") in runs and ("的字", True, False, "del") in runs and ("斜", False, True, "del") in runs and ("新", False, True, "ins") in runs and ("的字", False, True, "p") in runs
    assert settle(marked, True) == ["前粗新的字表末\n尾"] and settle(marked, False) == ["前粗的字斜的字表后\n尾"] and len(list(p.iter(W + "tab"))) == 1


def test_documents_with_tracking_on_are_always_tracked():
    doc = docx.Document(io.BytesIO(CONTRACT))
    doc.settings.element.append(X._make("trackRevisions"))
    marked, said = edit(save(doc), {"op": "replace", "find": "三十", "with": "十五"})
    assert marks(marked) and "本身开着修订" in said[-1]
    assert not marks(edit(CONTRACT, {"op": "replace", "find": "三十", "with": "十五"})[0])


def others(kind="ins", author="张三", text="别人加的话"):
    """中间一段是别人的修订。"""
    def build(doc):
        p = doc.add_paragraph("头")
        el = X._make(kind, id=5, author=author, date="2026-12-01T00:00:00Z")
        run = X._plain_run(text)
        if kind == "del":
            run.find(W + "t").tag = W + "delText"
        el.append(run)
        p._p.append(el)
        p._p.append(X._plain_run("尾"))
    return make(build)


def test_changing_words_someone_else_added():
    marked, _ = edit(others(), {"op": "replace", "find": "加的", "with": "写的新"}, track=True)
    xml = docx.Document(io.BytesIO(marked)).element
    assert not [e for e in xml.iter(W + "ins") if next(e.iterancestors(W + "ins"), None) is not None], "修订不套修订"
    assert settle(marked, True) == ["头别人写的新话尾"] and [(e.get(W + "author"), "".join(t.text or "" for t in e.iter(W + "t", W + "delText"))) for e in xml.iter(W + "ins")] == [("张三", "别人加"), ("灵犀", "写"), ("张三", "的"), ("灵犀", "新"), ("张三", "话")] or settle(marked, True) == ["头别人写的新话尾"]


def test_taking_back_what_we_added_leaves_no_trace():
    marked, _ = edit(others(author="灵犀"), {"op": "replace", "find": "别人加的话", "with": ""}, track=True)
    assert not list(docx.Document(io.BytesIO(marked)).element.iter(W + "ins", W + "del")) and settle(marked, False) == ["头尾"], "空壳也不留"


def test_numbers_do_not_clash_with_existing_changes():
    assert X.Marks(docx.Document(io.BytesIO(others())), True)._tag("ins").get(W + "id") == "7"


def test_deleting_a_paragraph_with_a_box_marks_everything_once():
    from docx.oxml import parse_xml
    box = parse_xml(f'<w:r xmlns:w="{W[1:-1]}"><w:pict><w:txbxContent><w:p><w:r><w:t>框里</w:t></w:r></w:p></w:txbxContent></w:pict></w:r>')
    marked, _ = edit(make(lambda d: [d.add_paragraph("外面")._p.append(box), d.add_paragraph("别的")]), {"op": "delete", "anchor": "外面"}, track=True)
    xml = docx.Document(io.BytesIO(marked)).element
    assert [t.text for t in xml.iter(W + "delText")] == ["外面"] and "框里" in [t.text for t in xml.iter(W + "t")], "框是一整件，里面的字不用再标"
    assert [e.getparent().tag.rpartition("}")[2] for e in xml.iter(W + "del")] == ["rPr", "p", "p"]


def test_deleted_words_are_not_found_again():
    with pytest.raises(DocError, match="没找到"):
        edit(others("del"), {"op": "replace", "find": "别人加的话", "with": "x"})


# ── 表格 ──

@pytest.mark.parametrize("track", [False, True])
def test_rows_are_added_in_the_look_of_the_one_above(table, track):
    marked, said = edit(table, {"op": "add_rows", "anchor": "笔", "rows": [["本", 3], ["尺"]]}, {"op": "delete_row", "anchor": "纸"}, track=track)
    assert settle(marked, True) == ["清单", "品名|数量", "笔|2", "本|3", "尺|", "完"] and "2 行" in said[0]
    assert settle(marked, False) == (["清单", "品名|数量", "笔|2", "纸|5", "完"] if track else settle(marked, True))
    new = docx.Document(io.BytesIO(marked)).tables[0].rows[2]._tr
    assert next(new.iter(W + "r")).find(f"{W}rPr/{W}b") is not None


def test_a_copied_row_leaves_marks_and_notes_behind(table):
    """照着加的那一行里有别人删掉的字、批注、竖着合并的格。"""
    from docx.oxml import parse_xml
    doc = docx.Document(io.BytesIO(table))
    row = doc.tables[0].rows[1]
    row.cells[0].paragraphs[0]._p.append(parse_xml(f'<w:del xmlns:w="{W[1:-1]}" w:id="3" w:author="张三"><w:r><w:delText>旧</w:delText></w:r></w:del>'))
    doc.add_comment(row.cells[0].paragraphs[0].runs[0], "看", "张三", "张")
    row.cells[1]._tc.get_or_add_tcPr().append(X._make("vMerge", val="restart"))
    new, _ = edit(save(doc), {"op": "add_rows", "anchor": "笔", "rows": [["本", ""]]})
    tr = docx.Document(io.BytesIO(new)).tables[0].rows[2]._tr
    assert not list(tr.iter(W + "del", W + "commentReference", W + "commentRangeStart")) and next(tr.iter(W + "vMerge")).get(W + "val") is None


def test_the_last_row_stays():
    data = make(lambda d: d.add_table(1, 1).cell(0, 0).paragraphs[0].add_run("只有我"))
    with pytest.raises(DocError, match="只剩这一行"):
        edit(data, {"op": "delete_row", "anchor": "只有我"})


def test_cells_can_be_filled_with_a_trace(table):
    marked, _ = edit(table, {"op": "fill_cell", "label": "笔", "text": "20\n支"}, {"op": "fill_cell", "label": "品名", "text": "钢笔", "side": "below"}, track=True)
    assert settle(marked, True)[2] == "钢笔|20\n支" and settle(marked, False)[2] == "笔|2"


@pytest.mark.parametrize("change, words", [
    ({"op": "add_rows", "anchor": "无", "rows": [["a"]]}, "没有含"), ({"op": "add_rows", "anchor": "笔", "rows": [["a", "b", "c"]]}, "只有 2 格"), ({"op": "add_rows", "anchor": "笔"}, "rows"), ({"op": "delete_row", "anchor": ""}, "anchor"),
    ({"op": "replace", "find": "无", "with": ""}, "没找到"), ({"op": "delete", "anchor": "笔"}, "表格里的段落"), ({"op": "x"}, "add_rows、delete_row"), ({"op": "comment", "anchor": "清单"}, "text"), ({"op": "comment", "anchor": "没有", "text": "a"}, "没找到"),
    ({"op": "comment", "reply_to": 1, "text": "a"}, "一共 0 条"), ({"op": "header", "text": "a", "align": "中"}, "align"), ({"op": "toc"}, "没有标题"), ({"op": "toc", "levels": 0}, "levels")])
def test_what_cannot_be_done_is_said(table, change, words):
    with pytest.raises(DocError, match=words):
        edit(table, change)


def test_text_in_a_box_counts_once():
    """文本框 Word 存两份：以前数成两处，要求加 all；外面那段也会把框里的字算进去。"""
    from docx.oxml import parse_xml
    box = "<w:txbxContent><w:p><w:r><w:t>框里的字</w:t></w:r></w:p></w:txbxContent>"
    xml = f'<w:r xmlns:w="{W[1:-1]}"><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="wps">{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback></mc:AlternateContent></w:r>'
    data = make(lambda d: d.add_paragraph("外面")._p.append(parse_xml(xml)))
    new, said = edit(data, {"op": "replace", "find": "框里", "with": "箱中"})
    assert "1 处" in said[0] and docx.Document(io.BytesIO(new)).element.xml.count("箱中的字") == 2


# ── 批注 ──

def read(data, tmp_path):
    path = tmp_path / "a.docx"
    path.write_bytes(data)
    return "\n".join(read_docx(str(path))[0])


def test_comments_sit_on_the_words_and_can_be_read(tmp_path):
    new, _ = edit(CONTRACT, {"op": "comment", "anchor": "三十日内", "text": "太长了\n建议十五日"})
    doc = docx.Document(io.BytesIO(new))
    (comment,) = doc.comments
    assert comment.author == "灵犀" and comment.text == "太长了\n建议十五日" and plain(new) == plain(CONTRACT)
    assert re.search(r"1\. 灵犀（\d{4}-\d\d-\d\d）批在「三十日内」上：太长了 建议十五日", read(new, tmp_path))


def test_replies_and_resolving(tmp_path):
    data, _ = edit(CONTRACT, {"op": "comment", "anchor": "三十日内", "text": "甲"}, {"op": "comment", "anchor": "保密。", "text": "乙"})
    data, said = edit(data, {"op": "comment", "reply_to": 2, "text": "改好了", "done": True})
    text = read(data, tmp_path)
    assert "### 批注（2 条）" in text and "批在「保密。」上：乙（已解决）\n   - 灵犀" in text and "回复：改好了" in text and "甲（已解决）" not in text and "标成已解决" in said[0]
    data, _ = edit(data, {"op": "comment", "reply_to": 1, "done": True}, {"op": "comment", "reply_to": 2, "text": "再说一句"})
    text = read(data, tmp_path)
    assert "甲（已解决）" in text and text.count("回复：") == 2 and "### 批注（2 条）" in text, "回复不占编号"
    with pytest.raises(DocError, match="一共 2 条"):
        edit(data, {"op": "comment", "reply_to": 3, "text": "x"})
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.namelist().count("word/commentsExtended.xml") == 1 and b"commentsExtended+xml" in z.read("[Content_Types].xml")


def test_reading_lists_what_is_pending(tmp_path):
    marked, _ = edit(CONTRACT, {"op": "replace", "find": "三十", "with": "十五"}, {"op": "replace", "find": "货物", "with": ""}, {"op": "append", "content": "新的**一段**"}, track=True)
    text = read(marked, tmp_path)
    assert "收到后十五日内" in text and "### 修订（3 处" in text and "把「三十」改成「十五」" in text and "删了「货物」" in text and "加了「新的一段」" in text and "灵犀（20" in text
    assert "###" not in read(CONTRACT, tmp_path)


# ── 页眉页脚 ──

def test_header_and_footer_with_page_numbers():
    new, _ = edit(CONTRACT, {"op": "footer", "text": "第 {page} 页 / 共 {pages} 页", "align": "center"}, {"op": "header", "text": "机密"})
    section = docx.Document(io.BytesIO(new)).sections[0]
    p = section.footer.paragraphs[0]
    assert p.text == "第 1 页 / 共 1 页" and [e.text.strip() for e in p._p.iter(W + "instrText")] == ["PAGE", "NUMPAGES"] and p.alignment == 1 and section.header.paragraphs[0].text == "机密"


def test_header_keeps_its_look_its_logo_and_every_section():
    def build(doc):
        from docx.enum.section import WD_SECTION
        run = doc.sections[0].header.paragraphs[0].add_run("旧的")
        run.bold = True
        from PIL import Image
        png = io.BytesIO()
        Image.new("RGB", (5, 5), "red").save(png, "PNG")
        doc.sections[0].header.paragraphs[0].add_run().add_picture(png)
        doc.add_section(WD_SECTION.NEW_PAGE)
        doc.sections[1].header.is_linked_to_previous = False
        doc.sections[1].header.paragraphs[0].text = "第二节的"
        doc.add_section(WD_SECTION.NEW_PAGE)
        doc.sections[2].different_first_page_header_footer = True
    new, said = edit(make(build), {"op": "header", "text": "新的"})
    doc = docx.Document(io.BytesIO(new))
    assert [s.header.paragraphs[0].text for s in doc.sections] == ["新的"] * 3 and doc.sections[2].header.is_linked_to_previous and "首页用的是另一份" not in said[0]
    first = doc.sections[0].header.paragraphs[0]
    assert next(r for r in first.runs if r.text == "新的").bold and len(list(first._p.iter(W + "drawing"))) == 1


def test_header_with_a_trace():
    data, _ = edit(CONTRACT, {"op": "header", "text": "旧页眉"})
    new, _ = edit(data, {"op": "header", "text": "新 {page}"}, track=True)
    p = docx.Document(io.BytesIO(new)).sections[0].header.paragraphs[0]._p
    assert [e.tag.rpartition("}")[2] for e in p if e.tag in (W + "ins", W + "del")][0] == "del" and not [r for r in p.iter(W + "r") if r.getparent().tag == W + "p"]


# ── 目录 ──

@pytest.fixture
def pages(monkeypatch):
    """不问 Word：第几个标题就在第几页。"""
    seen = []
    monkeypatch.setattr(docx_toc, "_pages", lambda doc, names, stop: (seen.append(save(doc)), ({n: i for i, n in enumerate(names, 2)}, ""))[1])
    return seen


def chapters(doc):
    doc.add_paragraph("封面")
    for text, level in (("第一章", 1), ("一节", 2), ("小点", 3), ("细目", 4), ("第二章", 1)):
        doc.add_heading(text, level)
        doc.add_paragraph("内容")


def toc_lines(data):
    doc = docx.Document(io.BytesIO(data))
    first, last = docx_toc._old(doc)[:2]
    out, p = [], first
    while p is not None:
        out.append("".join(t.text or "" if t.tag == W + "t" else "\t" for t in p.iter(W + "t", W + "tab") if t.getparent().tag == W + "r"))
        if p is last:
            break
        p = p.getnext()
    return [line for line in out if line.strip()]


def test_a_new_table_of_contents(pages):
    new, said = edit(make(chapters), {"op": "toc"})
    assert toc_lines(new) == ["第一章\t2", "一节\t3", "小点\t4", "第二章\t5"] and "4 条" in said[0]
    texts = [p.text for p in docx.Document(io.BytesIO(new)).paragraphs]
    assert texts[:2] == ["封面", "目录"] and texts.index("目录") < texts.index("第一章\t2" if "第一章\t2" in texts else "第一章")


def test_refreshing_after_the_headings_changed(pages):
    data, _ = edit(make(chapters), {"op": "toc", "levels": 2})
    again, said = edit(data, {"op": "toc"}, {"op": "replace", "find": "第二章", "with": "末章"} if False else {"op": "insert_before", "anchor": "封面", "content": "# 序"})
    assert toc_lines(again) == ["序\t2", "第一章\t3", "一节\t4", "第二章\t5"] and "重做" in said[-1], "级别照原来的；放在最后做，前面加的标题也算"
    xml = docx.Document(io.BytesIO(again)).element.xml
    names = re.findall(r'<w:bookmarkStart [^>]*w:name="(_Toc\d+)"', xml)
    ids = re.findall(r'<w:bookmarkStart [^>]*w:id="(\d+)"', xml)
    assert len(names) == len(set(names)) == 4 and len(ids) == len(set(ids)) and xml.count("目录") == 1 and len(re.findall("TOC ", xml)) == 1
    assert xml.count('fldCharType="begin"') == xml.count('fldCharType="end"') == 5


def test_without_word_the_missing_numbers_are_said(monkeypatch):
    from src import office_host
    monkeypatch.setattr(office_host, "installed", lambda program: False)
    new, said = edit(make(chapters), {"op": "toc", "before": "封面"})
    assert "没装 Word" in said[0] and "F9" in said[0] and toc_lines(new)[0].strip() == "第一章" and docx.Document(io.BytesIO(new)).paragraphs[0].text == "目录"


def test_levels_come_from_styles_and_outline(pages):
    def build(doc):
        from docx.enum.style import WD_STYLE_TYPE
        own = doc.styles.add_style("公司标题", WD_STYLE_TYPE.PARAGRAPH)
        own.base_style = doc.styles["Heading 2"]
        doc.add_paragraph("照上级", style="公司标题")
        p = doc.add_paragraph("自己写的")
        p._p.get_or_add_pPr().append(X._make("outlineLvl", val=0))
        off = doc.add_heading("不算", 1)
        off._p.get_or_add_pPr().append(X._make("outlineLvl", val=9))
        cell = doc.add_table(1, 1).cell(0, 0).paragraphs[0]
        cell.add_run("表格里的")
        cell.style = "Heading 1"
        doc.add_heading("", 1)
    assert toc_lines(edit(make(build), {"op": "toc"})[0]) == ["照上级\t2", "自己写的\t3", "表格里的\t4"]


def test_a_place_already_called_contents_is_used(pages):
    data = make(lambda d: [d.add_paragraph("目 录"), d.add_paragraph("前言"), chapters(d)])
    texts = [p.text for p in docx.Document(io.BytesIO(edit(data, {"op": "toc"})[0])).paragraphs]
    assert texts[0] == "目 录" and texts[1].startswith("第一章") and "目录" not in texts


def test_refreshing_keeps_how_the_lines_look(pages):
    from docx.enum.style import WD_STYLE_TYPE

    def build(doc):
        doc.styles.add_style("toc 1", WD_STYLE_TYPE.PARAGRAPH)
        chapters(doc)
    doc = docx.Document(io.BytesIO(edit(make(build), {"op": "toc"})[0]))
    first = docx_toc._old(doc)[0]
    assert first.find(f"{W}pPr/{W}pStyle") is not None
    first.find(f"{W}pPr/{W}ind").set(W + "left", "777")
    again = docx.Document(io.BytesIO(edit(save(doc), {"op": "toc"})[0]))
    assert [p.find(f"{W}pPr/{W}ind").get(W + "left") for p in again.element.iter(W + "p") if p.find(f"{W}pPr/{W}pStyle") is not None and "oc" in p.find(f"{W}pPr/{W}pStyle").get(W + "val")] == ["777", "777"]


def _run(kind):
    return f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>'


def old_contents(doc, code, before="", after="", ppr=""):
    """别的程序做的目录：第一段前面、最后一段后面可以连着别的字，最后一段上可以挂着分节。"""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    doc.add_paragraph("封面")
    end = doc.element.body[-1]
    said = lambda t: f"<w:r><w:t>{t}</w:t></w:r>" if t else ""       # noqa: E731
    for inner in (said(before) + _run("begin") + "".join(f'<w:r><w:instrText xml:space="preserve">{c}</w:instrText></w:r>' for c in code) + _run("separate") + said("旧章 1"),
                  said("旧章 2"), ppr + _run("end") + after):
        end.addprevious(parse_xml(f"<w:p {nsdecls('w')}>{inner}</w:p>"))
    for text in ("第一章", "第二章"):
        doc.add_heading(text, 1)
        doc.add_paragraph("内容")


def test_only_the_contents_are_replaced(pages):
    """重做目录时以前把头尾两段整个删掉：连着的正文没了，段上挂着的分节也没了，横过来的页变回竖的。"""
    sect = '<w:pPr><w:sectPr><w:pgSz w:w="16838" w:h="11906" w:orient="landscape"/></w:sectPr></w:pPr>'
    data = make(lambda d: old_contents(d, [' TOC \\o "1-2"', " \\h "], "目录如下：", '<w:r><w:t>注：只到二级</w:t></w:r><w:r><w:br w:type="page"/></w:r>', sect))
    doc = docx.Document(io.BytesIO(edit(data, {"op": "toc"})[0]))
    texts = [p.text for p in doc.paragraphs]
    assert len(doc.sections) == 2 and doc.sections[0].page_width > doc.sections[0].page_height
    assert [t.strip() for t in texts if t.strip()] == ["封面", "目录如下：", "第一章\t2", "第二章\t3", "注：只到二级", "第一章", "内容", "第二章", "内容"] and "旧章" not in "".join(texts)
    empty = make(lambda d: old_contents(d, ["TOC"], ppr=sect))
    doc = docx.Document(io.BytesIO(edit(empty, {"op": "toc"})[0]))
    assert len(doc.sections) == 2 and [p.text.strip() for p in doc.paragraphs][:4] == ["封面", "第一章\t2", "第二章\t3", ""]


def test_a_list_of_figures_is_not_the_contents(pages):
    data = make(lambda d: old_contents(d, [' TOC \\h \\z \\c "图" ']))
    new, said = edit(data, {"op": "toc"})
    texts = [p.text for p in docx.Document(io.BytesIO(new)).paragraphs]
    assert "加了目录" in said[0] and "旧章 1" in texts and "旧章 2" in texts and "第一章\t2" in texts


# ── 审查出来的（2026-12-26）──

def wrap(el, extra=""):
    """包上一层内容控件，像表单里那样。"""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    box = parse_xml(f"<w:sdt {nsdecls('w')}><w:sdtPr>{extra}<w:text/></w:sdtPr><w:sdtContent/></w:sdt>")
    el.addprevious(box)
    box[1].append(el)
    return box


def test_cells_inside_content_controls_are_counted():
    """以前跳过包着的那格：填「姓名」，却把「性别」两个字盖成了张三。"""
    def build(doc):
        t = doc.add_table(1, 4)
        for c, v in enumerate(("姓名", "单击输入", "性别", "")):
            t.cell(0, c).text = v
        wrap(t.rows[0]._tr.findall(W + "tc")[1], "<w:showingPlcHdr/>")
    new, said = edit(make(build), {"op": "fill_cell", "label": "姓名", "text": "张三"})
    doc = docx.Document(io.BytesIO(new))
    assert ["".join(t.text for t in c.iter(W + "t")) for c in doc.element.body.iter(W + "tc")] == ["姓名", "张三", "性别", ""] and "原来是「单击输入」" in said[0]
    assert not list(doc.element.body.iter(W + "showingPlcHdr")), "还当成提示字的话，在 Word 里点一下就没了"


def merged(doc):
    t = doc.add_table(4, 2)
    for r, row in enumerate((("地区", "人"), ("华东", "甲"), ("", "乙"), ("华南", "丁"))):
        for c, v in enumerate(row):
            t.cell(r, c).text = v
    t.cell(1, 0).merge(t.cell(2, 0))


def test_rows_added_under_merged_cells_show_their_text():
    new, _ = edit(make(merged), {"op": "add_rows", "anchor": "乙", "rows": [["华北", "丙"], ["", "戊"]]})
    rows = [[c.text.strip() for c in r.cells] for r in docx.Document(io.BytesIO(new)).tables[0].rows]
    assert rows == [["地区", "人"], ["华东", "甲"], ["华东", "乙"], ["华北", "丙"], ["华北", "戊"], ["华南", "丁"]], "给了字的另起一格，空着的接着合并"
    with pytest.raises(X.DocError, match="和上下几行是合并的"):
        edit(make(merged), {"op": "add_rows", "anchor": "甲", "rows": [["华北", "丙"]]})
    new, _ = edit(make(merged), {"op": "add_rows", "anchor": "甲", "rows": [["", "丙"]]})
    assert [r.cells[0].text.strip() for r in docx.Document(io.BytesIO(new)).tables[0].rows][1:4] == ["华东"] * 3


def test_a_wrapped_row_below_still_counts_as_merged():
    def build(doc):
        merged(doc)
        wrap(doc.tables[0].rows[2]._tr)
    with pytest.raises(X.DocError, match="和上下几行是合并的"):
        edit(make(build), {"op": "add_rows", "anchor": "甲", "rows": [["华北", "丙"]]})


def test_a_page_number_put_in_by_word_is_replaced():
    def build(doc):
        doc.add_paragraph("x")
        footer = doc.sections[0].footer
        footer.is_linked_to_previous = False
        p = footer.paragraphs[0]._p
        for run in X._field("PAGE", "7", None):
            p.append(run)
        wrap(p)
    new, _ = edit(make(build), {"op": "footer", "text": "第 {page} 页"})
    xml = docx.Document(io.BytesIO(new)).sections[0].footer._element.xml
    assert xml.count("PAGE") == 1 and ">7<" not in xml


def test_a_header_laid_out_as_a_table_is_not_flattened():
    from docx.shared import Cm

    def build(doc):
        doc.add_paragraph("x")
        header = doc.sections[0].header
        header.is_linked_to_previous = False
        t = header.add_table(1, 2, Cm(15))
        t.cell(0, 0).text, t.cell(0, 1).text = "旧公司", "机密"
    with pytest.raises(X.DocError, match="旧公司｜机密.*用 replace"):
        edit(make(build), {"op": "header", "text": "新公司"})
    new, _ = edit(make(build), {"op": "replace", "find": "旧公司", "with": "新公司"})
    assert "新公司" in docx.Document(io.BytesIO(new)).sections[0].header._element.xml, "照说明改得成"


def test_deleting_text_keeps_the_section_break():
    from docx.enum.section import WD_ORIENT

    def build(doc):
        doc.add_paragraph("横着的")
        doc.sections[0].orientation = WD_ORIENT.LANDSCAPE
        doc.add_section()
        doc.add_paragraph("后面")
        p = next(p for p in doc.paragraphs if p._p.find(f"{W}pPr/{W}sectPr") is not None)
        p.add_run("删我")
    doc = docx.Document(io.BytesIO(edit(make(build), {"op": "delete", "anchor": "删我"})[0]))
    assert len(doc.sections) == 2 and doc.sections[0].orientation == WD_ORIENT.LANDSCAPE and "删我" not in doc.element.xml


def test_replacing_with_nothing(workspace):  # noqa: F811
    new, _ = edit(make(lambda d: d.add_paragraph("合同（草稿）")), {"op": "replace", "find": "（草稿）", "with": None})
    assert docx.Document(io.BytesIO(new)).paragraphs[0].text == "合同"


# ── 工具 ──

def test_the_tool_passes_tracking_on(workspace):  # noqa: F811
    (workspace / "a.docx").write_bytes(CONTRACT)
    out, ui = _drive("edit_document", {"path": "a.docx", "track": True, "changes": [{"op": "replace", "find": "三十", "with": "十五"}]})
    assert "处修订" in out and "把「三十」改成「十五」" in ui.cards[0][1] and marks((workspace / "a.docx").read_bytes())
    pptx = pytest.importorskip("pptx")
    pptx.Presentation().save(workspace / "a.pptx")
    assert "PPT 没有修订" in _drive("edit_document", {"path": "a.pptx", "track": True, "changes": [{"op": "delete_slide", "slide": 1}]})[0]
