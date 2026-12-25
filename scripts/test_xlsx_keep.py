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
    ("xl/worksheets/sheet1.xml", b'<ext uri="{78C0D931-6437-407d-A8EE-F0AAD7539E65}" xmlns:z="x"><z:conditionalFormatting><z:cfRule type="iconSet"/></z:conditionalFormatting></ext>', "条件格式"),
    ("xl/worksheets/sheet1.xml", b'<ext uri="{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}" xmlns:z="x"><z:dataValidation type="list"/></ext>', "下拉框"),
    ("xl/worksheets/sheet1.xml", b'<ext uri="{05C60535-1F16-4fd2-B633-F4F36F0B64E0}" xmlns:z="x"><z:sparkline></z:sparkline></ext>', "迷你图"),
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


# ── 工作表末尾的扩展区（2026-12-26 真 Excel 存出来抄的，去掉了没用的颜色）──

X14 = 'xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"'
XM = 'xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main"'
BAR = "{A7E68BC6-46FD-4040-8408-5B3D03227733}"
IN_FRONT = (f'<conditionalFormatting sqref="B1:B8"><cfRule type="dataBar" priority="2"><dataBar><cfvo type="min"/><cfvo type="max"/><color rgb="FF638EC6"/></dataBar><extLst>'
            f'<ext uri="{{B025F937-C7B1-47D3-B67F-A62EFF666E3E}}" {X14}><x14:id>{BAR}</x14:id></ext></extLst></cfRule></conditionalFormatting>')
AT_END = (f'<extLst><ext uri="{{78C0D931-6437-407d-A8EE-F0AAD7539E65}}" {X14}><x14:conditionalFormattings>'
          f'<x14:conditionalFormatting {XM}><x14:cfRule type="expression" priority="1" stopIfTrue="1" id="{{C5594FD1-C8E6-4103-AF8A-03933DCAE7BC}}"><xm:f>A1&gt;\'选 项\'!$B$1+3</xm:f>'
          '<x14:dxf><fill><patternFill><bgColor rgb="FFFF0000"/></patternFill></fill></x14:dxf></x14:cfRule><xm:sqref>A1:A8</xm:sqref></x14:conditionalFormatting>'
          f'<x14:conditionalFormatting {XM}><x14:cfRule type="dataBar" id="{BAR}"><x14:dataBar minLength="0" maxLength="100"><x14:cfvo type="min"/><x14:cfvo type="max"/></x14:dataBar></x14:cfRule><xm:sqref>B1:B8</xm:sqref></x14:conditionalFormatting>'
          f'<x14:conditionalFormatting {XM}><x14:cfRule type="iconSet" priority="3" id="{{4E93A08A-BC53-4D76-A382-55251BC82660}}"><x14:iconSet iconSet="3Stars"><x14:cfvo type="percent"><xm:f>0</xm:f></x14:cfvo>'
          '<x14:cfvo type="formula"><xm:f>$C$6</xm:f></x14:cfvo><x14:cfvo type="percent"><xm:f>67</xm:f></x14:cfvo></x14:iconSet></x14:cfRule><xm:sqref>C1:C8</xm:sqref></x14:conditionalFormatting></x14:conditionalFormattings></ext>'
          f'<ext uri="{{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}}" {X14}><x14:dataValidations count="1" {XM}><x14:dataValidation type="list" allowBlank="1" showErrorMessage="1" xr:uid="{{9F75C4AB-896E-48A1-B5F4-FAD8CEA73F43}}">'
          "<x14:formula1><xm:f>'选 项'!$A$1:$A$3</xm:f></x14:formula1><xm:sqref>D1:D8</xm:sqref></x14:dataValidation></x14:dataValidations></ext>"
          f'<ext uri="{{05C60535-1F16-4fd2-B633-F4F36F0B64E0}}" {X14}><x14:sparklineGroups {XM}><x14:sparklineGroup displayEmptyCellsAs="gap" xr2:uid="{{BE332274-6EF1-40FB-A861-2F10A04FAF3B}}"><x14:sparklines>'
          + "".join(f"<x14:sparkline><xm:f>数据!A{r}:C{r}</xm:f><xm:sqref>E{r}</xm:sqref></x14:sparkline>" for r in (1, 5, 8)) + "</x14:sparklines></x14:sparklineGroup></x14:sparklineGroups></ext></extLst>")


@pytest.fixture
def fancy():
    data, _ = W.build_xlsx([{"name": "数据", "rows": [[r, r, r, None, None] for r in range(8)], "header": False}, {"name": "选 项", "rows": [["甲", 1]], "header": False}])

    def add(name, text):
        if name != "xl/worksheets/sheet1.xml":
            return text
        text = text.replace(b"<worksheet ", b'<worksheet xmlns:xr="http://a" xmlns:xr2="http://b" ')
        return text.replace(b"</sheetData>", b"</sheetData>" + IN_FRONT.encode()).replace(b"</worksheet>", AT_END.encode() + b"</worksheet>")
    return by_excel(rebuilt(data, add))


def end_of(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        text = z.read("xl/worksheets/sheet1.xml").decode()
    return text[text.index("</sheetData>"):]


def test_rules_that_excel_keeps_at_the_end_survive(fancy):
    """选项放在别的工作表的下拉框很常见，以前这种表一律改不了。"""
    new, _ = W.edit_xlsx(fancy, [{"op": "set", "sheet": "数据", "cell": "A1", "value": 1}])
    ws = openpyxl.load_workbook(io.BytesIO(new))["数据"]
    (dv,) = ws.data_validations.dataValidation
    assert (str(dv.sqref), dv.formula1, dv.allowBlank) == ("D1:D8", "'选 项'!$A$1:$A$3", True)
    rule = next(r for block in ws.conditional_formatting for r in block.rules if r.type == "expression")
    assert rule.formula == ["A1>'选 项'!$B$1+3"] and rule.dxf.fill.bgColor.rgb == "FFFF0000" and rule.stopIfTrue and rule.priority == 1
    text = end_of(new)
    assert text.count(BAR) == 2 and "3Stars" in text and text.count("<x14:sparkline>") == 3 and "xr" not in text.replace("xr:uid", "xr"), "数据条的两半还连着"
    assert "{78C0D931-6437-407d-A8EE-F0AAD7539E65}" in text and "{05C60535-1F16-4fd2-B633-F4F36F0B64E0}" in text and "{B025F937-C7B1-47D3-B67F-A62EFF666E3E}" in text, "编号照 Excel 的大小写，不然它不认"
    assert end_of(W.edit_xlsx(new, [{"op": "set", "sheet": "数据", "cell": "A1", "value": 0}])[0]) == text, "再改一次也一样"


def test_they_follow_inserted_and_deleted_rows(fancy):
    text = end_of(W.edit_xlsx(fancy, [{"op": "insert_rows", "sheet": "数据", "row": 6}, {"op": "delete_rows", "sheet": "数据", "row": 1}])[0])
    assert "<xm:f>数据!A4:C4</xm:f><xm:sqref>E4</xm:sqref>" in text and "<xm:sqref>E8</xm:sqref>" in text and text.count("<x14:sparkline>") == 2, "第一行的删掉了"
    assert "<xm:f>$C$6</xm:f>" in text and "<xm:sqref>B1:B8</xm:sqref>" in text and "<xm:sqref>C1:C8</xm:sqref>" in text and 'sqref="B1:B8"' in text
    text = end_of(W.edit_xlsx(fancy, [{"op": "delete_cols", "sheet": "数据", "col": "B"}])[0])
    assert BAR not in text and "3Stars" in text and "数据!A8:B8" in text
    assert "<extLst>" not in end_of(W.edit_xlsx(fancy, [{"op": "delete_cols", "sheet": "数据", "col": "A", "count": 5}])[0])


def test_they_follow_a_rename(fancy):
    text = end_of(W.edit_xlsx(fancy, [{"op": "rename_sheet", "sheet": "数据", "new_name": "a b"}, {"op": "rename_sheet", "sheet": "选 项", "new_name": "list"}])[0])
    assert "<xm:f>'a b'!A5:C5</xm:f>" in text and "list!$A$1:$A$3" in text and "选 项" not in text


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
