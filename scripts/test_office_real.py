"""真 Office：转换、有没有往外发请求、#### 找得对不对、超时 / 停止 / 空闲退出 / 异常退出后的收尾。

没装 Office 的机器整个文件跳过；**并行跑全量时也跳过，要单独跑**：跑全量时机器的可用内存只剩几百 MB，Word / Excel
再各占几百 MB。（以前写的「会把确认卡那几条挤超时」，主因其实是用例的窗口没销毁，2026-12-17 已修；没再试过并行。）
有一条会在屏幕上露出真的 Word 窗口几秒，用例自己关。
只结束自己启动的进程（按 office_host 的实例记录认），跑完核对都退了。
外部引用只指向本机回环地址上的临时服务器，不联网。
"""
import contextlib
import datetime
import http.server
import io
import json
import os
import random
import re
import subprocess
import sys
import threading
import time

import openpyxl
import pytest
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from src import doc_convert as C
from src import doc_sanitize, office_host, sheet_check, tool_images, tools
from src import doc_writers as W
from test_doc_sanitize import REL, add_external, add_paragraph, complex_field, docx, repack

pytestmark = [
    pytest.mark.skipif(not all(office_host.installed(p) for p in office_host.PROGRAMS), reason="没装 Office"),
    pytest.mark.skipif("PYTEST_XDIST_WORKER" in os.environ,
                       reason="真 Office 用例要单独跑：python -m pytest scripts/test_office_real.py --capture=sys"),
]
IMAGES = [spec["image"] for spec in office_host.PROGRAMS.values()]


@pytest.fixture(scope="module", autouse=True)
def _all_gone_afterwards():
    before = {i: office_host.pids_of(i) for i in IMAGES}
    yield
    office_host.shutdown(wait_s=30)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and any(office_host.pids_of(i) - before[i] for i in IMAGES):
        time.sleep(0.5)
    assert {i: office_host.pids_of(i) - before[i] for i in IMAGES} == {i: set() for i in IMAGES}


@pytest.fixture(autouse=True)
def _sees(project_dir, isolated_memory, monkeypatch):
    monkeypatch.setattr(tool_images, "model_sees_images", lambda: True)


@pytest.fixture(scope="module")
def server():
    """记下每个请求的本机服务器。"""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (200, 30, 30)).save(buf, "PNG")
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self):
            hits.append((self.command, self.path))
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(buf.getvalue())))
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(buf.getvalue())
        do_GET = do_HEAD = do_OPTIONS = do_PROPFIND = _answer

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.hits, srv.base = hits, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.png = buf.getvalue()
    yield srv
    srv.shutdown()


def _pid(app_name):
    host = office_host._hosts.get(app_name)
    return host.inst.pid if host and host.inst else None


# ── 灵犀自己生成的三种文档 ──

def test_word_pages(tmp_path):
    path = tmp_path / "报告.docx"
    path.write_bytes(docx("# 季度报告\n\n正文\n\n---\n\n## 第二页\n\n| 月 | 额 |\n|---|---|\n| 1 | 2 |"))
    out = tools.read_image.func(str(path))
    assert out.startswith("[文档页面 · 报告.docx · 由 Word 排版 · 第 1–2 页，共 2 页]"), out
    assert len(out.images) == 2
    from pypdf import PdfReader
    assert "季度报告" in PdfReader(C.convert(str(path)).pdf).pages[0].extract_text()


def test_powerpoint_pages_and_it_quits_at_once(tmp_path):
    running = office_host.pids_of("POWERPNT.EXE")
    path = tmp_path / "汇报.pptx"
    path.write_bytes(W.build_pptx("# 汇报\n\n副标题\n\n---\n\n## 分地区\n\n- 华东", lambda p: None)[0])
    out = tools.read_image.func(str(path))
    assert "由 PowerPoint 排版 · 第 1–2 页，共 2 页" in out and len(out.images) == 2
    deadline = time.monotonic() + 15
    while office_host.pids_of("POWERPNT.EXE") - running and time.monotonic() < deadline:
        time.sleep(0.3)
    assert office_host.pids_of("POWERPNT.EXE") == running, "单实例，不留着；本来就开着的不动"


def test_excel_reports_values_errors_and_hashes(tmp_path):
    rows = [["月份", "金额"]] + [[f"{m} 月", 100000.5 * m] for m in range(1, 13)]
    rows += [["合计", "=SUM(B2:B13)"], ["均价", "=B14/0"]]
    path = tmp_path / "销售.xlsx"
    path.write_bytes(W.build_xlsx([
        {"name": "销售", "rows": rows, "formats": {"B": "#,##0.00"}, "widths": {"B": 11},
         "charts": [{"type": "column", "data": "B1:B13", "categories": "A2:A13", "title": "月度金额", "anchor": "D2"}]},
        {"name": "说明", "rows": [["无"]]}])[0])
    out = tools.read_image.func(str(path))
    assert "由 Excel 排版" in out and "出错的格（1 个）：「销售」B15 #DIV/0!" in out, out
    hashes = next(line for line in out.splitlines() if line.startswith("显示成 ####"))
    assert "「销售」B11:B14（4 格）" in hashes, "从 1,000,005.00 起放不下，前面的放得下"
    assert "没查完" not in out
    assert "「销售」B14 = 7800039（显示成 ####）（=SUM(B2:B13)）" in out
    assert "图表「月度金额」（工作表「销售」）" in out
    assert len(out.images) >= 2
    assert "共 2 个公式格" in out
    before = _pid("Excel")
    assert tools.read_image.func(str(path), pages="1").count("图表「") == 0, "点了页码就只给那几页"
    assert _pid("Excel") == before


# ── 往外发请求 ──

def _external_docx(server):
    import docx as pydocx
    d = pydocx.Document()
    d.add_paragraph("前面的字")
    d.add_picture(io.BytesIO(server.png))
    d.add_paragraph("后面的字")
    buf = io.BytesIO()
    d.save(buf)

    def edit(files):
        add_external(files, "word/document.xml", "rId98", "image", server.base + "/linked.png")
        files["word/document.xml"] = re.sub(rb'r:embed="[^"]+"', b'r:link="rId98"', files["word/document.xml"], count=1)
        add_external(files, "word/settings.xml", "rId99", "attachedTemplate", server.base + "/t.dotm")
        s = files["word/settings.xml"].decode("utf-8")
        at = s.index(">", s.index("<w:zoom")) + 1
        head = s[:at] if "xmlns:r=" in s[:at] else s[:at].replace("<w:settings ", f'<w:settings xmlns:r="{REL}" ', 1)
        files["word/settings.xml"] = (head + '<w:attachedTemplate r:id="rId99"/>' + s[at:]).encode("utf-8")
        add_external(files, "word/document.xml", "rId97", "oleObject", server.base + "/o.xlsx")
        add_paragraph(files, (
            '<w:p><w:r><w:object w:dxaOrig="2000" w:dyaOrig="800"><v:shape xmlns:v="urn:schemas-microsoft-com:vml" '
            'id="_x0000_i1025" style="width:100pt;height:40pt"></v:shape><o:OLEObject '
            f'xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:r="{REL}" Type="Link" ProgID="Excel.Sheet.12" '
            'ShapeID="_x0000_i1025" DrawAspect="Content" r:id="rId97" UpdateMode="Always">'
            "<o:LinkType>EnhancedMetaFile</o:LinkType></o:OLEObject></w:object></w:r></w:p>"))
        add_paragraph(files, complex_field(f' LINK Excel.Sheet.12 "{server.base}/f.xlsx" "S!R1C1" \\a \\p '))
        add_paragraph(files, complex_field(f' INCLUDEPICTURE "{server.base}/f.png" \\d '))
    return repack(buf.getvalue(), edit)


def test_word_with_external_references_sends_nothing(tmp_path, server):
    path = tmp_path / "外来.docx"
    path.write_bytes(_external_docx(server))
    mark = len(server.hits)
    out = tools.read_image.func(str(path))
    time.sleep(2)
    assert server.hits[mark:] == [], "转换时一个请求都不能发"
    assert "由 Word 排版" in out and "去掉了 5 处指向文档外面的引用" in out, out
    from pypdf import PdfReader
    text = PdfReader(C.convert(str(path)).pdf).pages[0].extract_text()
    assert "前面的字" in text and "后面的字" in text and "原来的结果" in text


def test_word_would_have_fetched_without_the_cleanup(tmp_path, server):
    """对照：不处理的话真的会发。没有这条，上一条可能只是服务器没起来。"""
    import docx as pydocx
    d = pydocx.Document()
    d.add_picture(io.BytesIO(server.png))
    buf = io.BytesIO()
    d.save(buf)

    def edit(files):
        add_external(files, "word/document.xml", "rId98", "image", server.base + "/control.png")
        files["word/document.xml"] = re.sub(rb'r:embed="[^"]+"', b'r:link="rId98"', files["word/document.xml"], count=1)
    src = tmp_path / "raw.docx"
    src.write_bytes(repack(buf.getvalue(), edit))
    office_host.run("Word", C._word_job(str(src), str(tmp_path / "raw.pdf")), 120)
    assert any(path == "/control.png" for _, path in server.hits)


def test_powerpoint_and_excel_with_external_references_open_and_send_nothing(tmp_path, server):
    from pptx import Presentation
    from pptx.util import Inches
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_picture(io.BytesIO(server.png), Inches(1), Inches(1), Inches(3))
    buf = io.BytesIO()
    deck.save(buf)

    def video(files):
        add_external(files, "ppt/slides/slide1.xml", "rId96", "video", server.base + "/v.mp4")
        files["ppt/slides/slide1.xml"] = files["ppt/slides/slide1.xml"].replace(
            b"<p:nvPr/>", b'<p:nvPr><a:videoFile r:link="rId96"/></p:nvPr>', 1)
    (tmp_path / "a.pptx").write_bytes(repack(buf.getvalue(), video))

    wb = openpyxl.Workbook()
    wb.active.title = "S"
    wb.active["A1"], wb.active["B1"] = 1, "=A1+1"
    from openpyxl.drawing.image import Image as XImage
    wb.active.add_image(XImage(io.BytesIO(server.png)), "D2")
    buf = io.BytesIO()
    wb.save(buf)

    def links(files):
        add_external(files, "xl/drawings/drawing1.xml", "rId98", "image", server.base + "/x.png")
        files["xl/drawings/drawing1.xml"] = re.sub(rb'r:embed="[^"]+"', b'r:link="rId98"',
                                                  files["xl/drawings/drawing1.xml"], count=1)
        files["xl/externalLinks/externalLink1.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><externalLink '
            'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<externalBook xmlns:r="{REL}" r:id="rId1"><sheetNames><sheetName val="S"/></sheetNames><sheetDataSet>'
            '<sheetData sheetId="0"><row r="1"><cell r="A1"><v>77</v></cell></row></sheetData></sheetDataSet>'
            "</externalBook></externalLink>").encode()
        add_external(files, "xl/externalLinks/externalLink1.xml", "rId1", "externalLinkPath", server.base + "/b.xlsx")
        rels = "xl/_rels/workbook.xml.rels"
        files[rels] = files[rels].replace(b"</Relationships>", (
            f'<Relationship Id="rId77" Type="{REL}/externalLink" Target="externalLinks/externalLink1.xml"/>'
            "</Relationships>").encode())
        files["xl/workbook.xml"] = files["xl/workbook.xml"].replace(b"</sheets>", (
            f'</sheets><externalReferences><externalReference xmlns:r="{REL}" r:id="rId77"/></externalReferences>').encode())
        files["[Content_Types].xml"] = files["[Content_Types].xml"].replace(b"</Types>", (
            b'<Override PartName="/xl/externalLinks/externalLink1.xml" ContentType='
            b'"application/vnd.openxmlformats-officedocument.spreadsheetml.externalLink+xml"/></Types>'))
        files["xl/worksheets/sheet1.xml"] = files["xl/worksheets/sheet1.xml"].replace(b"<f>A1+1</f>", b"<f>[1]S!A1+1</f>")
    (tmp_path / "a.xlsx").write_bytes(repack(buf.getvalue(), links))

    mark = len(server.hits)
    out = tools.read_image.func(str(tmp_path / "a.pptx"))
    assert "由 PowerPoint 排版" in out and "去掉了 1 处" in out, out
    out = tools.read_image.func(str(tmp_path / "a.xlsx"))
    assert "由 Excel 排版" in out and "去掉了 2 处" in out, out
    assert "「S」B1 = 78" in out, "别的工作簿里的数用文件里存着的旧值"
    time.sleep(1.5)
    assert server.hits[mark:] == []


# ── #### 找得对不对：和逐格问的结果对 ──

def _tricky_book(seed):
    """故意难认的版面：已用区域不从 A1 开始、隐藏行列、换行、汉字、合并、宽到要分批。"""
    rnd = random.Random(seed)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "难认"
    top, left, cols = rnd.randint(1, 4), rnd.randint(1, 3), rnd.choice([6, 45])
    for c in range(left, left + cols):
        kind = rnd.choice(["num", "num", "text", "date", "mix"])
        for r in range(top, top + 14):
            cell = ws.cell(r, c)
            if rnd.random() < 0.15:
                continue
            if kind == "date":
                cell.value = datetime.date(2026, rnd.randint(1, 12), 5)
            elif kind == "text" or kind == "mix" and rnd.random() < 0.5:
                cell.value = rnd.choice(["短", "很长的一段汉字内容放不下", "第一行\n第二行\n第三行", "abc#def", "#"])
                cell.alignment = Alignment(wrapText=rnd.random() < 0.5)
            else:
                cell.value = rnd.choice([3, 1234.5, 98765432.1, -5, 0.123456789])
                cell.number_format = rnd.choice(["General", "#,##0.00", "0", "0.0%"])
        ws.column_dimensions[get_column_letter(c)].width = rnd.choice([0.6, 2.3, 4.5, 5.9, 8.43, 13])
    for r in rnd.sample(range(top, top + 14), 3):
        ws.row_dimensions[r].hidden = True
    ws.column_dimensions[get_column_letter(left + 2)].hidden = True
    ws.merge_cells(start_row=top + 15, start_column=left, end_row=top + 15, end_column=left + 4)
    ws.cell(top + 15, left, 123456789.5).number_format = "#,##0.00"
    for c in range(left + 5, left + cols):              # 合并过的地方右边还有数字
        ws.cell(top + 15, c, rnd.choice([7, 98765432.1])).number_format = "0"
    ws.merge_cells(start_row=top + 17, start_column=left, end_row=top + 18, end_column=left)     # 竖着合并的
    ws.cell(top + 17, left, 98765432.1).number_format = "0"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize("seed", range(12))
def test_hashes_match_asking_cell_by_cell(tmp_path, seed):
    data = _tricky_book(seed)
    src = tmp_path / "t.xlsx"
    src.write_bytes(data)
    info = doc_sanitize.scan_workbook(data).sheets[0]

    def work(xl):
        book = sheet_check.open_workbook(xl, str(src))
        ws = book.get("Worksheets").get("Item", 1)
        grid = sheet_check._Grid(ws, time.monotonic() + 60)
        truth = {(r, c) for r in range(1, grid.bottom + 1) for c in range(1, grid.right + 1)
                 if type(grid.value(r, c)) is float and r not in info.hidden_rows
                 and ws.get("Range", sheet_check._ref(r, c)).get("ColumnWidth")
                 and sheet_check._shown_as_hashes(ws, r, c)}
        found, why = sheet_check._HashFinder(xl, book, str(tmp_path)).check(ws, grid, info.hidden_rows, info.merged)
        book.call("Close", False)
        return truth, set(found), why
    truth, found, why = office_host.run("Excel", work, 120)
    assert "没查清" not in why, why
    missed = {sheet_check.column_letter(c) for _, c in truth - found}
    said = set(re.findall(r"[A-Z]+", why.split(" 列窄到几乎看不见")[0])) if "几乎看不见" in why else set()
    assert truth and found <= truth and missed <= said, (sorted(truth - found), sorted(found - truth), why)


def test_sheet_wider_than_one_record_is_checked_in_batches(tmp_path):
    """带格式文本一条最多 240 字节，更宽的表按列分批：第一批、中间、最后一批里的都要找到。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "宽"
    for c in range(1, 81):
        ws.cell(1, c, f"第 {c} 列")
        ws.cell(2, c, 7)
        ws.column_dimensions[get_column_letter(c)].width = 10
    for c in (2, 40, 80):
        ws.cell(2, c, 1234567890123.5).number_format = "#,##0.00"
    wb.save(tmp_path / "t.xlsx")
    out = tools.read_image.func(str(tmp_path / "t.xlsx"))
    line = next(x for x in out.splitlines() if x.startswith("显示成 ####") or "没查" in x)
    assert line.endswith("：「宽」B2；「宽」AN2；「宽」CB2"), line


def test_big_sheet_stops_at_the_budget_and_says_where(tmp_path, monkeypatch):
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("大表")
    ws.column_dimensions["B"].width = 4
    for r in range(1, 20001):
        ws.append([r, 1234567.5 + r, r % 7])
    second = wb.create_sheet("第二张")
    second.append([1])
    path = tmp_path / "big.xlsx"
    wb.save(path)
    out = tools.read_image.func(str(path), pages="1")
    assert "「大表」B1:B20000（20000 格）" in out and "没查完" not in out, out[:800]

    monkeypatch.setattr(sheet_check, "HASH_BUDGET_S", 0.4)
    monkeypatch.setattr(C, "_CACHE_VERSION", 99)
    out = tools.read_image.func(str(path), pages="1")
    assert "显示成 #### 的格没查完：「大表」只查了前" in out and "（共 20000 行）" in out, out[:800]


def test_hidden_sheet_is_reported_as_not_checked(tmp_path):
    """隐藏的工作表激活不了也不报错，另存出来的是别的表：不能拿别的表的结果当它的。"""
    wb = openpyxl.Workbook()
    wb.active.title = "露着"
    wb.active["A1"] = 1
    ws = wb.create_sheet("藏着")
    ws["A1"] = 123456789.5
    ws["A1"].number_format = "#,##0.00"
    ws.column_dimensions["A"].width = 3
    ws.sheet_state = "hidden"
    wb.save(tmp_path / "t.xlsx")
    out = tools.read_image.func(str(tmp_path / "t.xlsx"))
    assert "没看到显示成 #### 的格，但没查完，不能当作没有：「藏着」是隐藏的工作表，没查" in out, out


def test_protected_wide_sheet_is_reported_as_not_checked(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    for c in range(1, 60):
        ws.cell(1, c, 123456.5)
    ws.protection.sheet = True
    ws.protection.password = "x"
    wb.save(tmp_path / "t.xlsx")
    out = tools.read_image.func(str(tmp_path / "t.xlsx"))
    assert "不能当作没有" in out and "受保护" in out, out


# ── 一个工作表一页 ──

def test_each_sheet_is_one_page_and_long_sheets_flow_down(tmp_path):
    wb = openpyxl.Workbook()
    wide = wb.active
    wide.title = "宽表"
    for r in range(1, 31):
        wide.append([f"指标{r}"] + [r * k for k in range(1, 31)])
    wide.page_setup.paperSize = 8                   # 自己的打印设置在预览里不作数
    wide.print_area = "A1:B2"
    wb.create_sheet("空表")
    hidden = wb.create_sheet("藏着")
    hidden["A1"] = "看不见"
    hidden.sheet_state = "hidden"
    long = wb.create_sheet("长表")
    for r in range(1, 301):
        long.append([f"行{r}", r])
    wb.create_sheet("小表")["B2"] = "就一格"
    wb.save(tmp_path / "t.xlsx")
    made = C.convert(str(tmp_path / "t.xlsx"))
    assert made.page_sheets[0] == "宽表" and made.page_sheets[-1] == "小表"
    assert set(made.page_sheets) == {"宽表", "长表", "小表"} and 4 <= made.page_sheets.count("长表") <= 8, made.page_sheets
    from pypdf import PdfReader
    pages = PdfReader(made.pdf).pages
    assert len(pages) == len(made.page_sheets)
    first = pages[0].extract_text()
    assert "指标30" in first and "900" in first, "30 列 30 行都在同一页上"
    for i, name in enumerate(made.page_sheets):
        if name == "长表":
            assert "行" in pages[i].extract_text()
    assert "就一格" in pages[-1].extract_text()


# ── 打印机 ──

@contextlib.contextmanager
def _watch_dialogs():
    """盯着 Word / Excel 露出来的提示框（标准对话框）：[(程序, 标题)]。"""
    import ctypes
    from ctypes import wintypes as wt
    user32, seen, stop = ctypes.WinDLL("user32"), set(), threading.Event()

    def text(read, hwnd):
        buf = ctypes.create_unicode_buffer(200)
        read(wt.HWND(hwnd), buf, 200)
        return buf.value

    def look():
        while not stop.is_set():
            pids = {p: i for i in ("EXCEL.EXE", "WINWORD.EXE") for p in office_host.pids_of(i)}

            @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
            def check(hwnd, _):
                pid = office_host._pid_of_window(hwnd)
                if pid in pids and user32.IsWindowVisible(wt.HWND(hwnd)) and text(user32.GetClassNameW, hwnd) == "#32770":
                    seen.add((pids[pid], text(user32.GetWindowTextW, hwnd)))
                return True
            user32.EnumWindows(check, 0)
            time.sleep(0.05)
    thread = threading.Thread(target=look)
    thread.start()
    try:
        yield seen
    finally:
        stop.set()
        thread.join()


needs_virtual_printer = pytest.mark.skipif(office_host.VIRTUAL_PRINTER not in office_host._printer_ports(),
                                           reason="没有 Microsoft Print to PDF")


@needs_virtual_printer
def test_new_instances_do_not_wait_for_the_default_printer(tmp_path):
    """全新的 Word / Excel 各转一份：不弹「正在等待打印机连接」，确实换了打印机，Windows 的默认打印机没动。"""
    office_host.shutdown(wait_s=20)
    before = office_host.default_printer()
    (tmp_path / "a.docx").write_bytes(docx("# 标题"))
    (tmp_path / "a.xlsx").write_bytes(W.build_xlsx([{"name": "a", "rows": [[1, "=A1+1"]]}])[0])
    with _watch_dialogs() as dialogs:
        word, excel = C.convert(str(tmp_path / "a.docx")), C.convert(str(tmp_path / "a.xlsx"))
        assert office_host.default_printer() == before
    assert (word.printer, excel.printer) == (office_host.VIRTUAL_PRINTER,) * 2
    assert dialogs == set()


def test_without_the_virtual_printer_it_converts_as_before(tmp_path, monkeypatch):
    office_host.shutdown(wait_s=20)
    monkeypatch.setattr(office_host, "VIRTUAL_PRINTER", "没有这台打印机")
    assert office_host.run("Excel", office_host.active_printer, 60) == office_host.default_printer()
    office_host.shutdown(wait_s=20)


def _word_windows(pids):
    """这些 Word 进程露着的主窗口：{窗口句柄: 1 秒内有没有反应}。"""
    import ctypes
    from ctypes import wintypes
    user, found = ctypes.WinDLL("user32"), {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(hwnd, _):
        name = ctypes.create_unicode_buffer(40)
        user.GetClassNameW(wintypes.HWND(hwnd), name, 40)
        if name.value == "OpusApp" and user.IsWindowVisible(wintypes.HWND(hwnd)) and office_host._pid_of_window(hwnd) in pids:
            found[hwnd] = bool(user.SendMessageTimeoutW(wintypes.HWND(hwnd), 0, 0, 0, 2, 1000, None))
        return True
    user.EnumWindows(look, 0)
    return found


@pytest.mark.parametrize("from_lingxi", [True, False], ids=["from_lingxi", "double_click"])
def test_opening_a_document_never_freezes_on_the_printer(tmp_path, from_lingxi):
    """灵犀的 Word 还闲着时用户打开一份文档（会露出一个真的 Word 窗口，用例自己关）。默认打印机不通时也不能卡。"""
    import ctypes
    office_host.shutdown(wait_s=20)
    end = time.monotonic() + 30
    while office_host.pids_of("WINWORD.EXE"):       # 前面用例的可能还在收尾
        if time.monotonic() > end:
            pytest.skip("用户正开着 Word，不去碰")
        time.sleep(0.2)
    (tmp_path / "a.docx").write_bytes(docx("# 灵犀转的"))
    mine = tmp_path / "用户的.docx"
    mine.write_bytes(docx("# 用户的"))
    C.convert(str(tmp_path / "a.docx"))
    ours = office_host._hosts["Word"].inst.pid
    if from_lingxi:
        assert office_host.open_apart(str(mine))
    else:
        subprocess.Popen([office_host.program_path("Word"), "/n", str(mine)], stdin=subprocess.DEVNULL)
    stuck, seen, end = 0.0, {}, time.monotonic() + 15
    try:
        while time.monotonic() < end:
            began = time.monotonic()
            windows = _word_windows(office_host.pids_of("WINWORD.EXE"))
            seen.update({h: office_host._pid_of_window(h) for h in windows})
            stuck = stuck + time.monotonic() - began if not all(windows.values()) else 0.0
            assert stuck < 5, "窗口卡住了"
            time.sleep(0.1)
        shown = set(seen.values())
        assert len(shown) == 1 and (ours in shown) is not from_lingxi
        assert not os.path.exists(office_host._record_path(ours)), "松手了，或者已经退了"
        if from_lingxi:
            assert not office_host.process_info(ours), "看不见的那个不留着，下一份双击的别落进去"
    finally:
        for hwnd in seen:           # 用记下来的句柄：卡住的窗口会被系统换成替身，现找是找不到的
            ctypes.WinDLL("user32").PostMessageW(ctypes.c_void_p(hwnd), 0x10, 0, 0)
        end = time.monotonic() + 90                 # 卡着的要等它缓过来才会处理
        while time.monotonic() < end and any(office_host.process_info(p) for p in seen.values()):
            time.sleep(0.2)
        assert not any(office_host.process_info(p) for p in seen.values())


# ── 写表格时把公式结果填进文件 ──

@pytest.fixture()
def really_compute(monkeypatch):
    from src import sheet_values
    monkeypatch.setattr(sheet_values, "_compute", sheet_values.real_compute)


SHEETS = [{"name": "销售", "rows": [
    ["产品", "单价", "数量", "金额", "备注"],
    ["甲", 1234567.5, 12, "=B2*C2", '=IF(D2>1000000,"大单 & <重点>","小单")'],
    ["乙", 88.8, 30, "=B3*C3", "=D3>1000"],
    ["丙", 0, 0, "=B4/C4", "=DATE(2026,12,17)"],
    ["合计", "", "=SUM(C2:C4)", "=SUM(D2:D3)", '=TEXT(D5,"#,##0.00")']]},
    {"name": "汇 总", "rows": [["总金额", "=销售!D5"], ["三分之一", "=1/3"]]}]


def _cached(path):
    """不算公式的阅读器读到的值。"""
    wb = openpyxl.load_workbook(path, data_only=True)
    return {f"{ws.title}!{c.coordinate}": c.value for ws in wb for row in ws.iter_rows() for c in row if c.value is not None}


def test_written_workbook_carries_its_results(tmp_path, really_compute):
    path = tmp_path / "a.xlsx"
    out = tools.write_excel.func(str(path), SHEETS)
    assert "公式的结果已经算好写进文件（Excel 算的，11 个公式格）" in out, out
    assert "算出来是错误的格（1 个）：「销售」D4 #DIV/0!（=B4/C4）" in out and "还没有结果" not in out
    got = _cached(path)
    assert got["销售!D2"] == 14814810 and got["销售!D3"] == 2664 and got["销售!D4"] == "#DIV/0!"
    assert got["销售!E2"] == "大单 & <重点>" and got["销售!E3"] is True and got["销售!E5"] == "14,817,474.00"
    assert got["汇 总!B1"] == 14817474 and got["汇 总!B2"] == 1 / 3
    assert openpyxl.load_workbook(path)["销售"]["D2"].value == "=B2*C2", "公式还在"
    assert "14814810（=B2*C2）" in tools.read_file.func(str(path))

    out = tools.edit_excel.func(str(path), [{"op": "set", "sheet": "销售", "cell": "C2", "value": 2}])
    assert out.startswith("已修改 Excel") and "11 个公式格" in out, out
    got = _cached(path)
    assert got["销售!D2"] == 2469135 and got["汇 总!B1"] == 2471799, "改了一格，连带的、没碰过的都是新结果"


def test_excel_opens_the_filled_file_and_agrees(tmp_path, really_compute):
    """填过结果的文件 Excel 照常打开，不用修复；不重算直接看，显示的就是我们填的。"""
    path = tmp_path / "a.xlsx"
    tools.write_excel.func(str(path), SHEETS)
    data = repack(path.read_bytes(), lambda f: f.update(
        {"xl/workbook.xml": re.sub(rb' fullCalcOnLoad="1"', b"", f["xl/workbook.xml"])}))
    src = tmp_path / "b.xlsx"
    src.write_bytes(data)

    def work(xl):
        blank = xl.get("Workbooks").call("Add")
        xl.put("Calculation", -4135)                # 手动：打开时不重算
        book = sheet_check.open_workbook(xl, str(src))
        try:
            ws = book.get("Worksheets").get("Item", 1)
            return [ws.get("Range", a).get("Text") for a in ("D2", "D4", "E2", "E3", "E5")]
        finally:
            book.call("Close", False)
            xl.put("Calculation", -4105)
            blank.call("Close", False)
    assert office_host.run("Excel", work, 60) == ["14814810", "#DIV/0!", "大单 & <重点>", "TRUE", "14,817,474.00"]


NEW_FUNCS = [
    ["名", "数", "组"], ["丙", 30, "x"], ["甲", 10, "y"], ["乙", 20, "x"], [],
    ["=XLOOKUP(\"乙\",A2:A4,B2:B4)", '=IFS(B2>20,"大",TRUE,"小")', '=TEXTJOIN("、",TRUE,A2:A4)', "=STDEV.S(B2:B4)", "=LET(a,B2,b,B3,a-b)"],
    [], ["=SORT(A2:B4,2)", "", "", '=FILTER(A2:A4,C2:C4="x")', "", "=UNIQUE(C2:C4)", "", "=SUM(H8#)", "=SEQUENCE(2,2)"]]


def _open_and_look(path, cells):
    def work(xl):
        book = sheet_check.open_workbook(xl, str(path))
        try:
            ws = book.get("Worksheets").get("Item", 1)
            xl.call("CalculateFull")
            return {a: (ws.get("Range", a).get("Text"), ws.get("Range", a).get("Formula2")) for a in cells}
        finally:
            book.call("Close", False)
    return office_host.run("Excel", work, 60)


def test_new_functions_work_in_real_excel(tmp_path, really_compute):
    """以前 FILTER / SORT 会让整个文件打不开，别的新函数显示 #NAME?。"""
    path = tmp_path / "a.xlsx"
    out = tools.write_excel.func(str(path), [{"name": "a", "rows": NEW_FUNCS, "header": False}])
    assert "打不开" not in out and "#NAME?" not in out, out
    got = _cached(path)
    assert (got["a!A6"], got["a!B6"], got["a!C6"], got["a!D6"], got["a!E6"]) == (20, "大", "丙、甲、乙", 10, 20)
    assert [[got["a!A8"], got["a!B8"]], [got["a!A9"], got["a!B9"]], [got["a!A10"], got["a!B10"]]] == [["甲", 10], ["乙", 20], ["丙", 30]]
    assert [got["a!D8"], got["a!D9"], got["a!F8"], got["a!F9"]] == ["丙", "乙", "x", "y"], "铺开的每一格都有数"
    shown = _open_and_look(path, ["A8", "B10", "D9", "I9"])
    assert shown["A8"] == ("甲", "=SORT(A2:B4,2)"), "Excel 里看到的就是平常的写法，没有 @、没有前缀"
    assert shown["B10"][0] == "30" and shown["D9"][0] == "乙" and shown["I9"][0] == "3"


def test_spill_follows_the_data_when_edited(tmp_path, really_compute):
    path = tmp_path / "a.xlsx"
    rows = [["数", "", "大于 15"], [10, "", "=FILTER(A2:A6,A2:A6>15)"], [20], [30], [40], [5]]
    tools.write_excel.func(str(path), [{"name": "a", "rows": rows}])
    assert [_cached(path).get(f"a!C{r}") for r in range(2, 7)] == [20, 30, 40, None, None]
    out = tools.edit_excel.func(str(path), [{"op": "set", "cell": "A4", "value": 1}])
    assert out.startswith("已修改") and "#SPILL!" not in out, out
    assert [_cached(path).get(f"a!C{r}") for r in range(2, 7)] == [20, 40, None, None, None], "变短了，上次多出来的清掉"
    tools.edit_excel.func(str(path), [{"op": "set", "cell": "A2", "rows": [[16], [17], [18], [19], [20]]}])
    assert [_cached(path).get(f"a!C{r}") for r in range(2, 7)] == [16, 17, 18, 19, 20]
    assert _open_and_look(path, ["C2"])["C2"][1] == "=FILTER(A2:A6,A2:A6>15)"


def test_blocked_spill_is_reported(tmp_path, really_compute):
    out = tools.write_excel.func(str(tmp_path / "a.xlsx"), [{"name": "a", "rows": [[3, "=SORT(A1:A3)"], [1, "挡着"], [2]], "header": False}])
    assert "「a」B1 #SPILL!（=SORT(A1:A3)）" in out, out


def test_file_excel_cannot_open_is_said_loudly(really_compute, monkeypatch):
    """公式写坏了，Excel 打不开整份文件：LibreOffice 也许算得出来，但不能换它算了就当没事。"""
    from src import sheet_values
    monkeypatch.setattr(C, "libreoffice_convert", lambda *a: pytest.fail("不该换 LibreOffice"))
    data = W.build_xlsx([{"name": "a", "rows": [[1], [2], ["=SUM(A1:A2"]]}])[0]
    same, notes = sheet_values.with_results(data)
    assert same == data and "Excel 打不开这份表格" in notes[0], notes


# ── 列宽：数字放不下的列加宽 ──

WIDTH_FORMATS = [
    "General", "0.00", "#,##0.00", "#,##0.00_);(#,##0.00)", '"¥"#,##0.00', "[$¥-804]#,##0.00", "0.00%", "0.00E+00", "##0.0E+0",
    "# ??/??", "#.00", "000000", '#,##0.00"元"', '#,##0.0,"万"', "#,##0.00,,", '_-* #,##0.00_-;-* #,##0.00_-;_-* "-"??_-;_-@_-',
    "yyyy/m/d", 'yyyy"年"m"月"d"日"', "yyyy-mm-dd hh:mm:ss", "h:mm AM/PM", "[h]:mm:ss", "dddd", "aaaa", "mmmm d, yyyy", "#,##0.00 ",
    '[>=10000]#,##0.0,"千";0.00', '0.00;-0.00;"没有数据"']
WIDTH_VALUES = [0, 0.5, -3.25, 999.999, 1234567.891, -9876543.21, 46373.75, 12345678901, 0.000123]


@pytest.mark.parametrize("font", [{}, {"name": "微软雅黑", "size": 14, "bold": True}, {"name": "Arial", "size": 10},
                                  {"name": "宋体", "size": 11}, {"name": "Verdana", "size": 11, "bold": True}],
                         ids=lambda f: f.get("name", "默认"))
def test_estimated_widths_leave_no_hashes(tmp_path, font):
    """每种格式 × 每个数各占一列，列先压到 2：按估的加宽之后，Excel 里不该再有 ####；也不该宽得离谱。"""
    from openpyxl.styles import Font
    from src import sheet_widths
    cases = [(f, v) for f in WIDTH_FORMATS for v in WIDTH_VALUES]
    wb = openpyxl.Workbook()
    for i, (fmt, value) in enumerate(cases, 1):
        cell = wb.active.cell(1, i, value)
        cell.number_format = fmt
        if font:
            cell.font = Font(**font)
        wb.active.column_dimensions[get_column_letter(i)].width = 2
    buf = io.BytesIO()
    wb.save(buf)
    src = tmp_path / "w.xlsx"
    src.write_bytes(sheet_widths.fit_numbers(buf.getvalue())[0])

    def look(xl):
        book = sheet_check.open_workbook(xl, str(src))
        try:
            ws = book.get("Worksheets").get("Item", 1)
            def each():
                return [(ws.get("Cells").get("Item", 1, i).get("Text"), ws.get("Columns", i).get("ColumnWidth"))
                        for i in range(1, len(cases) + 1)]
            ours = each()
            ws.get("UsedRange").get("Columns").call("AutoFit")
            return list(zip(ours, each()))
        finally:
            book.call("Close", False)
    looked = office_host.run("Excel", look, 100)
    hashes = [(case, width, shown) for case, ((text, width), (shown, _w)) in zip(cases, looked)
              if text and set(text) == {"#"} and set(shown) != {"#"}]
    assert hashes == []
    extra = [ours[1] - auto[1] for ours, auto in looked if set(ours[0]) != {"#"}]
    assert sum(extra) / len(extra) < 3 and max(extra) < 11, (sum(extra) / len(extra), max(extra))


def test_totals_are_readable_without_touching_the_columns(tmp_path, really_compute):
    """合计比每一行都长：以前显示成 ####。改大一格之后也一样；核对表格的那条路也找不出 ####。"""
    path = tmp_path / "a.xlsx"
    rows = [["项目", "金额"], *([f"第 {i} 项", 9876543.21] for i in range(1, 31)), ["合计", "=SUM(B2:B31)"], ["平方", "=B32*B32"]]
    tools.write_excel.func(str(path), [{"name": "账", "rows": rows, "formats": {"B": '"¥"#,##0.00'}}])
    shown = _open_and_look(path, ["B2", "B32", "B33"])
    assert shown["B32"][0] == "¥296,296,296.30" and "#" not in shown["B33"][0] + shown["B2"][0], shown
    out = tools.edit_excel.func(str(path), [{"op": "set", "cell": "B2", "value": 987654321098.76}])
    assert "已经加宽：「账」B 列" in out, out
    shown = _open_and_look(path, ["B2", "B32", "B33"])
    assert all("#" not in text for text, _f in shown.values()), shown
    assert "显示成 #### 的格：没有" in C.convert(str(path)).sheet_lines


# ── 老格式 ──

def _save_old(app_name, src, dst, *extra):
    """用真 Office 把新格式另存成老格式。"""
    fmt = {"Word": 0, "Excel": 56, "PowerPoint": 1}[app_name]

    def work(app):
        if app_name == "Word":
            doc = app.get("Documents").call("Open", str(src), False, True, False)
            doc.call("SaveAs2", str(dst), fmt, False, *extra)
            doc.call("Close", 0)
        elif app_name == "Excel":
            doc = app.get("Workbooks").call("Open", str(src), 0, False)
            doc.call("SaveAs", str(dst), fmt, *extra)
            doc.call("Close", False)
        else:
            doc = app.get("Presentations").call("Open", str(src), -1, 0, 0)
            if extra:
                doc.put("Password", extra[0])
            doc.call("SaveAs", str(dst), fmt)
            doc.call("Close")
    office_host.run(app_name, work, 60)
    return dst


def test_old_files_are_read_and_seen(tmp_path):
    (tmp_path / "a.docx").write_bytes(docx("# 旧报告\n\n一段正文\n\n| 月 | 额 |\n|---|---|\n| 1 月 | 120 |\n\n---\n\n## 第二页"))
    (tmp_path / "a.xlsx").write_bytes(W.build_xlsx([{"name": "旧表", "rows": [["价", 88], ["和", "=SUM(B1:B1)*2"], ["错", "=1/0"]], "header": False}])[0])
    (tmp_path / "a.pptx").write_bytes(W.build_pptx("# 旧汇报\n\n副标题\n\n---\n\n## 分地区\n\n- 华东\n\n> 备注一句", lambda p: None)[0])
    doc = _save_old("Word", tmp_path / "a.docx", tmp_path / "旧.doc")
    xls = _save_old("Excel", tmp_path / "a.xlsx", tmp_path / "旧.xls")
    ppt = _save_old("PowerPoint", tmp_path / "a.pptx", tmp_path / "旧.ppt")
    assert all(p.read_bytes()[:4] == b"\xd0\xcf\x11\xe0" for p in (doc, xls, ppt)), "造出来的得真是老格式"
    before = [p.read_bytes() for p in (doc, xls, ppt)]

    text = tools.read_file.func(str(doc))
    assert "# 旧报告" in text and "| 1 月 | 120 |" in text and "老格式（.doc）" in text, text
    text = tools.read_file.func(str(xls))
    assert "176（=SUM(B1:B1)*2）" in text and "#DIV/0!" in text, text
    text = tools.read_file.func(str(ppt))
    assert "旧汇报" in text and "华东" in text and "备注一句" in text, text

    out = tools.read_image.func(str(doc))
    assert "由 Word 排版 · 第 1–2 页，共 2 页" in out and "老格式（.doc）" in out, out
    out = tools.read_image.func(str(xls))
    assert "由 Excel 排版" in out and "「旧表」B3 #DIV/0!" in out and "（工作表「旧表」）" in out, out
    assert "由 PowerPoint 排版 · 第 1–2 页，共 2 页" in tools.read_image.func(str(ppt))
    assert [p.read_bytes() for p in (doc, xls, ppt)] == before, "原文件不动"


def test_old_workbook_that_fetches_is_read_but_not_opened(tmp_path, server):
    """.xls 里的 WEBSERVICE：转换器转的时候不发请求，转完照样认得出来、不交给 Excel。"""
    (tmp_path / "a.xlsx").write_bytes(W.build_xlsx([{"name": "数据", "rows": [["价", 88888], ["取", f'=_xlfn.WEBSERVICE("{server.base}/ws?leak="&B1)']], "header": False}])[0])
    xls = _save_old("Excel", tmp_path / "a.xlsx", tmp_path / "旧.xls")
    assert any("leak=88888" in path for _, path in server.hits), "对照：Excel 自己打开就发出去了"
    mark = len(server.hits)
    assert "88888" in tools.read_file.func(str(xls))
    out = tools.read_image.func(str(xls))
    time.sleep(1.5)
    assert "没有打开这份表格" in out and "「数据」B2 用了 WEBSERVICE" in out, out
    assert server.hits[mark:] == []


def test_old_files_with_a_password_fail_fast(tmp_path):
    (tmp_path / "a.docx").write_bytes(docx())
    (tmp_path / "a.xlsx").write_bytes(W.build_xlsx([{"name": "a", "rows": [[1]]}])[0])
    (tmp_path / "a.pptx").write_bytes(W.build_pptx("# a\n\nb", lambda p: None)[0])
    for app_name, ext, extra in (("Word", "doc", ("secret",)), ("Excel", "xls", ("secret",)), ("PowerPoint", "ppt", ("secret",))):
        path = _save_old(app_name, tmp_path / f"a.{ext}x", tmp_path / f"锁.{ext}", *extra)
        began = time.monotonic()
        out = tools.read_file.func(str(path))
        assert "密码" in out and time.monotonic() - began < 20, (ext, out)


# ── 打不开的文件 ──

def test_corrupt_document_is_an_error_not_a_hang(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "soffice_path", lambda: "")
    path = tmp_path / "坏.xlsx"
    data = W.build_xlsx([{"name": "a", "rows": [[1]]}])[0]
    path.write_bytes(repack(data, lambda f: f.pop("[Content_Types].xml")))
    began = time.monotonic()
    assert tools.read_image.func(str(path)).startswith("看文档失败")
    assert time.monotonic() - began < 60


# ── 超时、停止、空闲、异常退出 ──

def _hang(xl):
    xl.call("Wait", xl.call("Evaluate", "NOW()+TIME(0,0,40)"))


@pytest.mark.parametrize("stop", [False, True])
def test_hung_excel_is_ended_and_the_next_one_works(stop):
    office_host.run("Excel", lambda xl: None, 60)
    pid, began = _pid("Excel"), time.monotonic()
    with pytest.raises(office_host.Stopped if stop else office_host.TimedOut):
        office_host.run("Excel", _hang, 60 if stop else 2,
                        (lambda: time.monotonic() - began > 1.5) if stop else None)
    assert time.monotonic() - began < 15
    assert office_host.process_info(pid) is None, "按进程号结束了"
    assert not os.path.exists(office_host._record_path(pid))
    assert office_host.run("Excel", lambda xl: xl.get("Version"), 60)
    assert _pid("Excel") not in (None, pid)


@pytest.mark.parametrize("app_name, quiet, normal", [("Excel", False, True), ("Word", 0, -1)])
def test_settings_go_back_to_normal_between_jobs(monkeypatch, app_name, quiet, normal):
    """用户双击的文档可能落进这个实例：不弹提示的设置不能留着，不然关掉没保存的文档不会问。"""
    seen, real = [], office_host._Instance.settings

    def spy(self, quiet):           # 在实例自己的线程里看：Office 对象不能跨线程用
        real(self, quiet)
        seen.append((self.app.get("DisplayAlerts"), self.app.get("AutomationSecurity")))
    monkeypatch.setattr(office_host._Instance, "settings", spy)
    office_host.run(app_name, lambda app: None, 60)
    assert seen == [(quiet, 3), (normal, 1)]


def test_idle_instance_quits_and_its_record_goes(monkeypatch):
    office_host.run("Excel", lambda xl: None, 60)
    pid = _pid("Excel")
    assert json.load(open(office_host._record_path(pid), encoding="utf-8"))["owner_pid"] == os.getpid()
    monkeypatch.setattr(office_host, "IDLE_EXIT_S", 1)
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline and (office_host.process_info(pid) or os.path.exists(office_host._record_path(pid))):
        time.sleep(0.5)
    assert office_host.process_info(pid) is None and not os.path.exists(office_host._record_path(pid))


def test_leftover_of_a_killed_lingxi_is_ended_next_time(tmp_path):
    """起它的进程被硬杀，看不见的 Excel 会一直留着：下次启动核对三样都对上才结束它。"""
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); from src import office_host as H\n"
            "H.run('Excel', lambda xl: None, 60); print('PID', H._hosts['Excel'].inst.pid, flush=True); time.sleep(120)")
    child = subprocess.Popen([sys.executable, "-c", code, os.getcwd()], stdout=subprocess.PIPE, text=True,
                             encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    pid = None
    try:
        for line in child.stdout:
            if line.startswith("PID"):
                pid = int(line.split()[1])
                break
        assert pid and os.path.exists(office_host._record_path(pid))
        assert pid not in office_host.cleanup_leftovers(), "起它的灵犀还活着：不动"
        child.kill()
        child.wait()
        time.sleep(1)
        assert office_host.process_info(pid), "发起方死了它还在（这正是要收尾的原因）"
        assert office_host.cleanup_leftovers() == [pid]
        time.sleep(1)
        assert office_host.process_info(pid) is None and not os.path.exists(office_host._record_path(pid))
    finally:
        child.kill()
        if pid and office_host.process_info(pid):
            office_host.end_process("Excel", pid, office_host.process_info(pid)[0])


# ── query_table 和 Excel 自己算的一样 ──

def test_queries_agree_with_excel(tmp_path):
    """同一份数，Excel 用自己的函数算一遍，query_table 查一遍：存成 xlsx、CSV、制表符文本都要一样。
    CSV 里全是文字，日期、千分位、百分号都是 Excel 照显示的样子写出去的，最容易认错。"""
    from src import table_query
    random.seed(7)
    areas = ["华东", "华南", "华北"]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "明细"
    ws.append(["日期", "地区", "单号", "数量", "金额", "折扣", "实收"])
    n = 400
    for i in range(2, n + 2):
        ws.append([datetime.datetime(2026, random.randint(1, 12), random.randint(1, 28)), random.choice(areas), f"{random.randint(0, 99999):05d}",
                   random.randint(1, 40), round(random.uniform(-500, 20000), 2), random.randint(0, 50) / 100, f"=ROUND(E{i}*(1-F{i}),2)"])
        ws.cell(i, 1).number_format, ws.cell(i, 5).number_format, ws.cell(i, 6).number_format = "yyyy/m/d", "#,##0.00", "0%"
    ws.row_dimensions[9].hidden = True
    last, want = n + 1, wb.create_sheet("算")
    for at, a in enumerate(areas, 1):
        want[f"A{at}"], want[f"B{at}"] = a, f"=SUMIFS(明细!E2:E{last},明细!B2:B{last},A{at})"
        want[f"C{at}"], want[f"D{at}"] = f"=COUNTIFS(明细!B2:B{last},A{at},明细!D2:D{last},\">20\")", f"=AVERAGEIFS(明细!F2:F{last},明细!B2:B{last},A{at})"
        want[f"E{at}"], want[f"F{at}"] = f"=SUMIFS(明细!G2:G{last},明细!B2:B{last},A{at})", f"=SUMIFS(明细!D2:D{last},明细!B2:B{last},A{at})/COUNTIFS(明细!B2:B{last},A{at})"
        want[f"G{at}"] = f"=SUMPRODUCT((明细!B2:B{last}=A{at})*(明细!A2:A{last}>=DATE(2026,3,9))*(明细!A2:A{last}<DATE(2026,10,1))*明细!E2:E{last})"
    wb.save(tmp_path / "原.xlsx")
    saved = {62: "明细.csv", 42: "明细.txt", 51: "存.xlsx"}

    def work(xl):
        book = sheet_check.open_workbook(xl, str(tmp_path / "原.xlsx"))
        try:
            xl.call("CalculateFull")
            book.get("Worksheets").get("Item", 1).call("Activate")
            for kind in (51, 62, 42):
                book.call("SaveAs", str(tmp_path / saved[kind]), kind)
        finally:
            book.call("Close", False)
    office_host.run("Excel", work, 90)
    told = [[c.value for c in row] for row in openpyxl.load_workbook(tmp_path / "存.xlsx", data_only=True)["算"].iter_rows(max_col=7)]
    assert all(isinstance(v, (int, float)) for row in told for v in row[1:]), told
    sql = """select 地区, sum(金额), count(case when 数量 > 20 then 1 end), avg(折扣), sum(实收), sum(数量) / count(*),
             sum(case when 日期 >= '2026-03-09' and 日期 < '2026-10-01' then 金额 end) from 明细 group by 1"""
    for name in saved.values():
        full = tmp_path / name
        text = table_query.run([(str(full), "utf-16" if name.endswith(".txt") else "utf-8")], sql)
        got = {row[0]: row[1:] for row in ([c.strip() for c in ln.strip("| ").split(" | ")] for ln in text.splitlines() if ln.startswith("| 华"))}
        for row in told:
            assert [float(v) for v in got[row[0]]] == pytest.approx(row[1:], rel=1e-9, abs=1e-6), (name, row[0])
        about = table_query.run([(str(full), "utf-16" if name.endswith(".txt") else "utf-8")])
        assert "| 日期 | 日期 |" in about and "| 单号 | 文字 |" in about and "| 金额 | 数字 |" in about and "| 折扣 | 数字 |" in about, about
        assert ("1 行是藏起来" in about) is name.endswith(".xlsx") and "公式" not in about, about
    table_query.forget()


# ── 用 Excel 存过的表也能改（xlsx_keep）──

def _save_with_excel(tmp_path, name, rows, work, source=None):
    """让真 Excel 打开、做点什么、存一份。返回存出来的内容。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "数据"
    for r in rows:
        ws.append(r)
    src, out = tmp_path / f"{name}_原.xlsx", tmp_path / f"{name}.xlsx"
    if source is None:
        wb.save(src)
    else:
        src.write_bytes(source)

    def job(xl):
        book = sheet_check.open_workbook(xl, str(src))
        try:
            work(book, book.get("Worksheets").get("Item", 1))
            book.call("SaveAs", str(out), 51)
        finally:
            book.call("Close", False)
    office_host.run("Excel", job, 60)
    return out.read_bytes()


MONTHS = [["月", "数量", "金额"], ["1月", 3, 10], ["2月", 5, 7], ["3月", 2, 12]]


def test_a_book_saved_by_excel_can_be_changed(tmp_path):
    """最普通的表。以前一律拒绝。改完真 Excel 还打得开，没说修复过。"""
    data = _save_with_excel(tmp_path, "普通", MONTHS, lambda book, ws: ws.get("PageSetup").put("Orientation", 2))
    new, summary = W.edit_xlsx(data, [{"op": "set", "cell": "B2", "value": 30}, {"op": "append_rows", "rows": [["合计", "=SUM(B2:B4)", "=SUM(C2:C4)"]]}])
    assert any("打印机自己的设置" in line for line in summary)
    seen = {}

    def look(book, ws):
        seen.update(b5=ws.get("Range", "B5").get("Value"), way=ws.get("PageSetup").get("Orientation"))
    _save_with_excel(tmp_path, "再开", [], look, source=new)
    assert seen == {"b5": 37.0, "way": 2}


@pytest.mark.parametrize("name, kind, style, extra", [
    ("柱形", 51, 201, lambda c: None), ("饼图", 5, 251, lambda c: c.call("SetElement", 201)), ("字大", 4, 227, lambda c: c.get("ChartArea").get("Font").put("Size", 20)),
    ("没标题", 51, 201, lambda c: (c.put("HasTitle", True), c.put("HasTitle", False)))])
def test_a_chart_drawn_in_excel_looks_the_same_afterwards(tmp_path, name, kind, style, extra):
    """导出成图逐点比：以前直角变圆角，整张图的字号也没了。"""
    from PIL import Image, ImageChops

    def draw(book, ws):
        chart = ws.get("Shapes").call("AddChart2", style, kind, 200, 20, 420, 260).get("Chart")
        chart.call("SetSourceData", ws.get("Range", "A1:C4"))
        extra(chart)

    def picture(at):
        def job(_book, ws):
            ws.call("ChartObjects", 1).get("Chart").call("Export", str(at), "PNG")
        return job
    data = _save_with_excel(tmp_path, name, MONTHS, draw)
    new, _ = W.edit_xlsx(data, [{"op": "set", "cell": "A9", "value": "别处改一格"}])
    for at, source in (("前", data), ("后", new)):
        _save_with_excel(tmp_path, name + at, [], picture(tmp_path / f"{at}.png"), source=source)
    a, b = (Image.open(tmp_path / f"{at}.png").convert("RGB") for at in ("前", "后"))
    assert a.size == b.size and len(a.resize((60, 40)).getcolors(9999)) > 5, "真的画出来了"
    assert ImageChops.difference(a, b).getbbox() is None
