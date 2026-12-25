"""改已有的 Excel 不悄悄丢东西（src/xlsx_keep.py）：该拦的拦，不该拦的别拦，图表原样留着。

真 Excel 存的文件在 test_office_real.py 里试；这里用照着它写的标记，没装 Office 也能跑。
"""
import io
import re
import zipfile

import pytest

from src import doc_writers as W
from src import xlsx_keep as K

openpyxl = pytest.importorskip("openpyxl")

# 真 Excel 每次存盘都会写进去的三个空标记（2026-12-26 存出来抄的）
BOOK_EXT = (b'<extLst><ext uri="{B58B0392-4F1F-4190-BB64-5DF3571DCE5F}" xmlns:xcalcf="http://schemas.microsoft.com/office/spreadsheetml/2018/calcfeatures">'
            b'<xcalcf:calcFeatures><xcalcf:feature name="microsoft.com:RD"/></xcalcf:calcFeatures></ext></extLst></workbook>')
STYLE_EXT = (b'<extLst><ext uri="{EB79DEF2-80B8-43e5-95BD-54CBDDF9020C}" xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">'
             b'<x14:slicerStyles defaultSlicerStyle="SlicerStyleLight1"/></ext><ext uri="{9260A510-F301-46a8-8635-F512D64BE5F5}" '
             b'xmlns:x15="http://schemas.microsoft.com/office/spreadsheetml/2010/11/main"><x15:timelineStyles defaultTimelineStyle="TimeSlicerStyleLight1"/></ext></extLst></styleSheet>')
CHANGE = [{"op": "set", "cell": "B2", "value": 99}]


def rebuilt(data, swap=None, add=None):
    """改包里的原文；add 加几个部件。"""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for n in src.namelist():
            dst.writestr(n, swap(n, src.read(n)) if swap else src.read(n))
        for n, text in (add or {}).items():
            dst.writestr(n, text)
    return out.getvalue()


def by_excel(data):
    """像是 Excel 存的：带上那三个空标记和它自己会重建的部件。"""
    def swap(name, text):
        if name == "xl/workbook.xml":
            return re.sub(rb"<extLst>.*?</extLst>", b"", text).replace(b"</workbook>", BOOK_EXT)
        return text.replace(b"</styleSheet>", STYLE_EXT) if name == "xl/styles.xml" else text
    return rebuilt(data, swap, {"xl/calcChain.xml": b"<calcChain/>"})


@pytest.fixture
def plain():
    return by_excel(W.build_xlsx([{"name": "数据", "rows": [["a", "b"], ["x", 1], ["y", "=B2*2"]]}])[0])


def test_a_book_saved_by_excel_can_be_changed(plain):
    """以前凡是用 Excel 存过的都改不了：三个空标记被当成会丢的东西。"""
    new, summary = W.edit_xlsx(plain, CHANGE)
    ws = openpyxl.load_workbook(io.BytesIO(new))["数据"]
    assert ws["B2"].value == 99 and ws["B3"].value == "=B2*2" and len(summary) == 1


@pytest.mark.parametrize("part, words", [
    ("xl/charts/chartEx1.xml", "新式图表"), ("xl/slicers/slicer1.xml", "切片器"), ("xl/threadedComments/threadedComment1.xml", "讨论批注"), ("xl/diagrams/data1.xml", "SmartArt"),
    ("xl/embeddings/oleObject1.bin", "嵌入的文件"), ("xl/model/item.data", "数据模型"), ("xl/connections.xml", "数据连接"), ("xl/richData/rdrichvalue.xml", "单元格里的图片"),
    ("xl/ink/ink1.xml", "手写墨迹"), ("xl/以后才有的/x1.xml", "认不得的内容")])
def test_parts_that_would_vanish_are_named(plain, part, words):
    """没想到的也要拦：不是列出会丢的，是少了的都算。"""
    data = rebuilt(plain, add={part: b"<x/>"})
    with pytest.raises(W.XlsxLossError, match=words):
        W.edit_xlsx(data, CHANGE)


@pytest.mark.parametrize("where, ext, words", [
    ("xl/styles.xml", b'<ext uri="{EB79DEF2-80B8-43e5-95BD-54CBDDF9020C}" xmlns:x14="x"><x14:slicerStyles defaultSlicerStyle="a"><x14:slicerStyle name="\xe6\x88\x91\xe7\x9a\x84"/></x14:slicerStyles></ext>', "扩展设置"),
    ("xl/worksheets/sheet1.xml", b'<ext uri="{78C0D931-6437-407d-A8EE-F0AAD7539E65}" xmlns:x14="x"><x14:conditionalFormattings/></ext>', "新式条件格式"),
    ("xl/worksheets/sheet1.xml", b'<ext uri="{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}" xmlns:x14="x"><x14:dataValidations/></ext>', "下拉框"),
    ("xl/worksheets/sheet1.xml", b'<ext uri="{11111111-2222-3333-4444-555555555555}"><y/></ext>', "扩展设置")])
def test_marks_that_mean_something_are_named(plain, where, ext, words):
    end = {"xl/styles.xml": b"</styleSheet>", "xl/worksheets/sheet1.xml": b"</worksheet>"}[where]
    data = rebuilt(plain, lambda n, t: re.sub(rb"<extLst>.*?</extLst>", b"", t, flags=re.S).replace(end, b"<extLst>" + ext + b"</extLst>" + end) if n == where else t)
    with pytest.raises(W.XlsxLossError, match=words):
        W.edit_xlsx(data, CHANGE)


@pytest.mark.parametrize("part, text, words", [
    ("xl/printerSettings/printerSettings1.bin", b"\x00", "打印机自己的设置"), ("customXml/item1.xml", b"<p/>", "文档库"), ("docMetadata/LabelInfo.xml", b"<l/>", "保密标签")])
def test_small_things_are_said_not_refused(plain, part, text, words):
    _new, summary = W.edit_xlsx(rebuilt(plain, add={part: text}), CHANGE)
    assert any(words in line for line in summary), summary


def test_power_query_is_not_a_small_thing(plain):
    with pytest.raises(W.XlsxLossError, match="Power Query"):
        W.edit_xlsx(rebuilt(plain, add={"customXml/item1.xml": b"<DataMashup>AAA</DataMashup>"}), CHANGE)


def test_japanese_readings(plain):
    """日文 Excel 里打的字都带着读音，放在共用的文字表里（openpyxl 自己存的没有这张表）。"""
    table = ('<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" uniqueCount="1"><si><t>\u682a</t>'
             '<rPh sb="0" eb="1"><t>\u30ab\u30d6</t></rPh><phoneticPr fontId="1"/></si></sst>').encode()

    def add(name, text):
        if name.endswith("sheet1.xml"):
            return re.sub(rb'<c r="A1"[^>]*>.*?</c>', b'<c r="A1" t="s"><v>0</v></c>', text, flags=re.S)
        if name == "xl/_rels/workbook.xml.rels":
            return text.replace(b"</Relationships>", b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>')
        if name == "[Content_Types].xml":
            return text.replace(b"</Types>", b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>')
        return text
    data = rebuilt(plain, add, {"xl/sharedStrings.xml": table})
    assert any("ふりがな" in line for line in W.edit_xlsx(data, CHANGE)[1])
    used = rebuilt(data, lambda n, t: t.replace(b"B2*2", b"PHONETIC(A2)") if n.endswith("sheet1.xml") else t)
    with pytest.raises(W.XlsxLossError, match="读音"):
        W.edit_xlsx(used, CHANGE)


# ── 图表 ──

def charted(n=1):
    data, _ = W.build_xlsx([{"name": "数 据", "rows": [["月", "量"], ["1月", 3], ["2月", 5]],
                             "charts": [{"type": "column", "data": "B1:B3", "categories": "A2:A3", "title": f"图{i}"} for i in range(n)]}])

    def fancy(name, text):
        """加上 openpyxl 重写就会丢的：整张图的字体、删掉的标题、数据点编号、从格子取的标签。"""
        if not re.fullmatch(r"xl/charts/chart\d+\.xml", name):
            return text
        text = re.sub(rb"<(/?)([a-z]\w*)(?=[ >/])", rb"<\1c:\2", text.replace(b'xmlns="http://schemas.openxmlformats.org/drawingml/2006/chart"', b'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"')) \
            if b"<c:chartSpace" not in text else text
        return text.replace(b"</c:chartSpace>", b'<c:txPr><a:bodyPr xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"/><a:p xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                                                b'<a:pPr><a:defRPr sz="1800"/></a:pPr></a:p></c:txPr></c:chartSpace>')
    return by_excel(rebuilt(data, fancy))


def charts_in(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return [z.read(n).decode() for n in sorted(z.namelist()) if re.fullmatch(r"xl/charts/chart\d+\.xml", n)]


def test_charts_stay_exactly_as_they_were():
    data = charted(3)
    before = charts_in(data)
    assert len(before) == 3 and "sz=\"1800\"" in before[0]
    new, _ = W.edit_xlsx(data, CHANGE)
    assert charts_in(new) == before


def test_renaming_the_sheet_reaches_the_chart_as_well():
    new, _ = W.edit_xlsx(charted(), [{"op": "rename_sheet", "sheet": "数 据", "new_name": "A&B 表"}])
    (xml,) = charts_in(new)
    assert "数 据" not in xml and "'A&amp;B 表'!$B$2:$B$3" in xml and 'sz="1800"' in xml, "其余的还是原样"
    wb = openpyxl.load_workbook(io.BytesIO(new))
    assert wb["A&B 表"]._charts[0].series[0].val.numRef.f == "'A&B 表'!$B$2:$B$3"


def test_a_new_chart_beside_an_old_one():
    data = charted(2)
    new, _ = W.edit_xlsx(data, [{"op": "add_sheet", "name": "新", "rows": [["a", "b"], ["x", 1]], "charts": [{"type": "line", "data": "B1:B2"}]}])
    assert len(charts_in(new)) == 3 and set(charts_in(data)) <= set(charts_in(new)) and any("<lineChart>" in x or "lineChart" in x for x in charts_in(new))


def test_a_chart_tied_to_other_parts_is_written_the_old_way():
    """图里嵌着图片的：换回原来那份会指向不存在的部件，文件就打不开了。照 openpyxl 写的来，丢没丢由前后比说。"""
    data = rebuilt(charted(), lambda n, t: t.replace(b"</c:chartSpace>", b'<c:userShapes xmlns:r="r" r:id="rId9"/></c:chartSpace>') if n.startswith("xl/charts/chart") else t)
    wb = W._load_xlsx(data, ".xlsx")
    assert all(getattr(c, "source", None) is None for ws in wb.worksheets for c in ws._charts)


def test_deleting_the_sheet_takes_its_chart_away():
    data = charted()
    new, _ = W.edit_xlsx(data, [{"op": "add_sheet", "name": "新", "rows": [["a"]]}, {"op": "delete_sheet", "sheet": "数 据"}])
    assert charts_in(new) == []


def test_new_charts_have_square_corners():
    (xml,) = charts_in(W.build_xlsx([{"name": "a", "rows": [["月", "量"], ["1月", 3]], "charts": [{"type": "column", "data": "B1:B2"}]}])[0])
    assert re.search(r'roundedCorners val="0"', xml)


def test_every_exemption_is_an_upper_case_id():
    assert all(re.fullmatch(r"\{[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}\}", k) for k in {**K._FINE_EXTS, **K._EXT_NAMES})
