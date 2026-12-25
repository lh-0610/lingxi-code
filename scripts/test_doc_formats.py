"""read_file 读 Office 文档：Excel（重点）、Word、PPT；老格式说清楚怎么转；坏文件 / 压缩炸弹不读。

Excel 用 openpyxl 生成，再往工作表 XML 里补公式的缓存值（openpyxl 写不出缓存值，Excel 保存过的文件才有），
模拟「在 Excel 里算过、保存过」的真实文件。Word / PPT 按真实 Office 的 XML 结构手搓（样式表、标题、
列表、表格、修订、幻灯片顺序、演讲者备注）。
"""
import datetime as dt
import re
import zipfile

import pytest

from src import doc_formats, tools


def _read(path, **kw):
    return tools.read_file.func(str(path), **kw)


# ── Excel ────────────────────────────────────────────────────

def _set_raw_value(path, cell, value):
    """直接改一个数值格在 XML 里存的原文：Excel 存 17 位有效数字（0.1+0.2 存成 0.30000000000000004），
    openpyxl 写的时候会先四舍五入，造不出这种值。"""
    with zipfile.ZipFile(path) as zf:
        parts = {n: zf.read(n) for n in zf.namelist()}
    name = "xl/worksheets/sheet1.xml"
    xml, n = re.subn(rf'(<c r="{cell}"[^>]*><v>)[^<]*(</v>)', rf"\g<1>{value}\g<2>", parts[name].decode("utf-8"))
    assert n == 1
    parts[name] = xml.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for k, v in parts.items():
            zf.writestr(k, v)


def _cache_formula_value(path, cell, value):
    """给公式格补上缓存值：Excel 保存时会写 <v>，openpyxl 写不出来。"""
    with zipfile.ZipFile(path) as zf:
        parts = {n: zf.read(n) for n in zf.namelist()}
    name = "xl/worksheets/sheet1.xml"
    xml = parts[name].decode("utf-8")
    xml, n = re.subn(rf'(<c r="{cell}"[^>]*>)(<f>[^<]*</f>)(<v\s*/>|<v></v>)?',
                     rf"\1\2<v>{value}</v>", xml)
    assert n == 1, xml[:500]
    parts[name] = xml.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for k, v in parts.items():
            zf.writestr(k, v)


@pytest.fixture()
def workbook(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "贷借对照表"
    ws["A1"] = "资产负债表"
    ws.merge_cells("A1:C1")
    ws.append(["科目", "金额", "日期"])
    ws.append(["現金", 1200.5, dt.datetime(2026, 3, 31)])
    ws.append(["売掛金", 0.1 + 0.2, dt.datetime(2026, 4, 1, 9, 30)])
    ws["A6"] = "合计"
    ws["B6"] = "=SUM(B3:B4)"
    ws["D3"] = "备注|含竖线\n第二行"
    hidden = wb.create_sheet("参数")
    hidden.sheet_state = "hidden"
    hidden["A1"] = True
    wb.create_sheet("空表")
    path = tmp_path / "bs.xlsx"
    wb.save(path)
    _cache_formula_value(path, "B6", "1200.8")
    _set_raw_value(path, "B4", "0.30000000000000004")
    return path


class TestExcel:
    def test_each_sheet_is_a_table_with_row_numbers_and_column_letters(self, workbook):
        out = _read(workbook)
        assert "### 工作表 1「贷借对照表」" in out
        assert "| 行 | A | B | C | D |" in out
        assert "| 3 | 現金 | 1200.5 | 2026-03-31 | 备注\\|含竖线 ↵ 第二行 |" in out, out

    def test_formula_cells_show_the_result_and_the_formula(self, workbook):
        assert "| 6 | 合计 | 1200.8（=SUM(B3:B4)） |" in _read(workbook)

    def test_numbers_dates_merges_and_hidden_sheets(self, workbook):
        out = _read(workbook)
        assert "| 4 | 売掛金 | 0.3 | 2026-04-01 09:30:00 |" in out          # 不是 0.30000000000000004
        assert "合并单元格：A1:C1" in out
        assert "「参数」（1 行有内容 × 1 列，隐藏）" in out and "| 1 | TRUE |" in out
        assert "「空表」" in out and "（空工作表）" in out
        assert "| 5 |" not in out, "整行空着的不列，但行号照实（第 6 行还是 6）"

    def test_rows_beyond_the_cap_are_counted_not_listed(self, tmp_path, monkeypatch):
        import openpyxl
        wb = openpyxl.Workbook()
        for i in range(30):
            wb.active.append([i])
        path = tmp_path / "long.xlsx"
        wb.save(path)
        monkeypatch.setattr(doc_formats, "MAX_SHEET_ROWS", 10)
        out = _read(path)
        assert "（30 行有内容" in out and "| 10 | 9 |" in out and "| 11 |" not in out
        assert "还有 20 行有内容没列出来" in out

    def test_big_files_use_read_only_mode_and_say_so(self, workbook, monkeypatch):
        monkeypatch.setattr(doc_formats, "XLSX_READ_ONLY_BYTES", 10)
        out = _read(workbook)
        assert out.count("只读方式") == 1 and "| 6 | 合计 | 1200.8 |" in out

    def test_paging_works_like_other_files(self, workbook):
        out = _read(workbook, offset=1, limit=3)
        assert "继续读用 offset=4" in out

    def test_without_openpyxl_says_how_to_install(self, workbook, monkeypatch):
        import builtins
        real = builtins.__import__

        def no_openpyxl(name, *a, **k):
            if name.startswith("openpyxl"):
                raise ImportError(name)
            return real(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", no_openpyxl)
        assert "pip install openpyxl" in _read(workbook)


# ── Word ─────────────────────────────────────────────────────

_CT = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
       'content-types"><Default Extension="xml" ContentType="application/xml"/></Types>')
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _docx(path, body, styles=True):
    style_xml = (f'<w:styles {W}><w:style w:styleId="1"><w:name w:val="heading 1"/></w:style>'
                 f'<w:style w:styleId="Heading2"><w:name w:val="heading 2"/></w:style></w:styles>')
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", _CT)
        zf.writestr("word/document.xml", f'<w:document {W}><w:body>{body}</w:body></w:document>')
        if styles:
            zf.writestr("word/styles.xml", style_xml)
    return path


def _p(text, style=None, numbered=False):
    ppr = ""
    if style or numbered:
        ppr = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + \
              ('<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>' if numbered else "") + "</w:pPr>"
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


class TestWord:
    def test_headings_lists_tables_and_order(self, tmp_path):
        body = (_p("年度报告", "1") + _p("一、概况", "Heading2") + _p("正文第一段")
                + _p("要点甲", numbered=True)
                + "<w:tbl><w:tr><w:tc>" + _p("项目") + "</w:tc><w:tc>" + _p("金额") + "</w:tc></w:tr>"
                + "<w:tr><w:tc>" + _p("收入") + "</w:tc><w:tc>" + _p("100|万") + "</w:tc></w:tr></w:tbl>"
                + _p("结尾"))
        lines = _read(_docx(tmp_path / "r.docx", body)).splitlines()
        text = "\n".join(lines)
        assert "# 年度报告" in text and "## 一、概况" in text and "- 要点甲" in text
        assert "| 项目 | 金额 |" in text and "| 收入 | 100\\|万 |" in text
        assert text.index("正文第一段") < text.index("| 项目") < text.index("结尾"), "按原文顺序"

    def test_tracked_deletions_are_not_read_and_images_are_marked(self, tmp_path):
        body = ("<w:p><w:r><w:t>保留</w:t></w:r><w:del><w:r><w:delText>删掉的</w:delText></w:r></w:del>"
                "<w:ins><w:r><w:t>插入的</w:t></w:r></w:ins><w:r><w:drawing/></w:r></w:p>")
        out = _read(_docx(tmp_path / "t.docx", body))
        assert "保留插入的[图片]" in out and "删掉的" not in out.split("### 修订")[0]
        assert "把「删掉的」改成「插入的」" in out, "删了什么列在最后"

    def test_without_a_style_sheet_still_reads(self, tmp_path):
        assert "正文" in _read(_docx(tmp_path / "n.docx", _p("正文", "1"), styles=False))


# ── PPT ──────────────────────────────────────────────────────

P = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
     'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
     'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
SLIDE_T = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
NOTES_T = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"


def _sp(text, ph=None):
    nv = f'<p:nvSpPr><p:cNvPr id="1" name="x"/><p:cNvSpPr/><p:nvPr>{f"<p:ph type={chr(34)}{ph}{chr(34)}/>" if ph else ""}</p:nvPr></p:nvSpPr>'
    return f'<p:sp>{nv}<p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>'


def _pptx(path, slides, notes=None):
    """slides：每页的 spTree 内容；按 rId 倒序登记，验证读的是 sldIdLst 的顺序而不是文件名顺序。"""
    notes = notes or {}
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", _CT)
        ids = "".join(f'<p:sldId id="{256 + i}" r:id="rId{i + 1}"/>' for i in range(len(slides)))
        zf.writestr("ppt/presentation.xml", f"<p:presentation {P}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>")
        rels = "".join(f'<Relationship Id="rId{i + 1}" Type="{SLIDE_T}" Target="slides/slide{len(slides) - i}.xml"/>'
                       for i in range(len(slides)))
        zf.writestr("ppt/_rels/presentation.xml.rels", f'<Relationships xmlns="{REL}">{rels}</Relationships>')
        for i, tree in enumerate(slides):
            name = f"slide{len(slides) - i}.xml"
            zf.writestr(f"ppt/slides/{name}", f"<p:sld {P}><p:cSld><p:spTree>{tree}</p:spTree></p:cSld></p:sld>")
            if i in notes:
                zf.writestr(f"ppt/slides/_rels/{name}.rels",
                            f'<Relationships xmlns="{REL}"><Relationship Id="rId1" Type="{NOTES_T}" '
                            f'Target="../notesSlides/notes{i}.xml"/></Relationships>')
                zf.writestr(f"ppt/notesSlides/notes{i}.xml",
                            f"<p:notes {P}><p:cSld><p:spTree>{_sp('幻灯片缩略图', 'sldImg')}"
                            f"{_sp(notes[i], 'body')}</p:spTree></p:cSld></p:notes>")
    return path


class TestPowerPoint:
    def test_slides_in_presentation_order_with_titles_tables_and_notes(self, tmp_path):
        table = ('<p:graphicFrame><a:graphic><a:graphicData><a:tbl>'
                 '<a:tr><a:tc><a:txBody><a:p><a:r><a:t>季度</a:t></a:r></a:p></a:txBody></a:tc>'
                 '<a:tc><a:txBody><a:p><a:r><a:t>营收</a:t></a:r></a:p></a:txBody></a:tc></a:tr>'
                 '</a:tbl></a:graphicData></a:graphic></p:graphicFrame>')
        path = _pptx(tmp_path / "d.pptx", [
            _sp("开场", "ctrTitle") + _sp("副标题"),
            _sp("数据", "title") + table + '<p:grpSp>' + _sp("组合里的字") + '</p:grpSp><p:pic/>',
        ], notes={1: "讲到这里停一下"})
        out = _read(path)
        assert out.index("### 第 1 页") < out.index("## 开场") < out.index("### 第 2 页") < out.index("## 数据")
        assert "| 季度 | 营收 |" in out and "组合里的字" in out and "[图片]" in out
        assert "备注：讲到这里停一下" in out and "幻灯片缩略图" not in out


# ── 老格式、坏文件、压缩炸弹 ─────────────────────────────────

class TestRefusals:
    @pytest.mark.parametrize("ext, new", [(".xls", ".xlsx"), (".doc", ".docx"), (".ppt", ".pptx")])
    def test_broken_old_files_say_why_and_what_to_do(self, tmp_path, ext, new):
        """好的老格式会先转成新格式再读（test_doc_upgrade.py）；坏的说清楚。"""
        path = tmp_path / f"old{ext}"
        path.write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 100)   # OLE 复合文档的文件头
        out = _read(path)
        assert "老格式" in out and "损坏" in out and f"另存为 {new}" in out

    @pytest.mark.parametrize("ext", [".docx", ".pptx", ".xlsx"])
    def test_broken_or_encrypted_files_get_a_clear_error(self, tmp_path, ext):
        path = tmp_path / f"bad{ext}"
        path.write_bytes(b"\xd0\xcf\x11\xe0 encrypted office file" + b"\x00" * 50)
        out = _read(path)
        assert out.startswith("读取失败") and ("加密" in out or "损坏" in out), out

    def test_a_zip_bomb_part_is_not_read(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doc_formats, "MAX_PART_BYTES", 1000)
        path = _docx(tmp_path / "big.docx", _p("x" * 5000))
        out = _read(path)
        assert out.startswith("读取失败") and "超过上限" in out
