"""文档看一眼（doc_convert + read_image 看文档）：不需要 Office 的部分。

选哪家排版、缓存、页码、渲染、给模型的说法。真 Office 在 test_office_real.py；LibreOffice 那条用真的跑，没装就跳过。
"""
import base64
import json
import os
import shutil
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from src import doc_convert as C
from src import doc_writers as W
from src import models, office_host, tool_images, tools
from test_doc_sanitize import add_external, repack

REPORT = "# 季度报告\n\n第一页的正文。\n\n---\n\n## 第二页\n\n| 月份 | 金额 |\n|---|---|\n| 1 月 | 120 |\n\n---\n\n## 第三页\n\n结尾。"
needs_libreoffice = pytest.mark.skipif(not C.soffice_path(), reason="没装 LibreOffice")


@pytest.fixture(autouse=True)
def _isolated(project_dir, isolated_memory, monkeypatch):
    """缓存、实例记录都落在这个用例自己的数据目录里。

    isolated_memory 只管当前线程；用例自己起的线程会落到整次测试共用的目录，命中别的用例留下的缓存、
    根本不去转（2026-12-17 踩过），所以缓存目录对所有线程一起换掉。"""
    from src import paths
    cache = paths.doc_cache_dir()
    monkeypatch.setattr(paths, "doc_cache_dir", lambda: cache)
    yield


def make_docx(path, md=REPORT):
    path.write_bytes(W.build_docx(md, lambda p: None)[0])
    return str(path)


def make_pdf(path, pages=3):
    from PySide6.QtGui import QPainter, QPdfWriter
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    writer = QPdfWriter(str(path))
    painter = QPainter(writer)
    for i in range(pages):
        if i:
            writer.newPage()
        painter.fillRect(500, 500, 2000, 2000, 0xFF000000)
    painter.end()
    return str(path)


class _FakeOffice:
    """装了 Office 的样子：每次「转换」复制一份现成的 PDF，calls 记下转了几次；action 可以换成别的结果。"""

    def __init__(self, sample):
        self.calls = []
        self.action = lambda held: shutil.copy(sample, next(v for v in held if str(v).endswith("doc.pdf")))

    def run(self, program, work, timeout, should_stop=None):
        self.calls.append(program)
        self.action([c.cell_contents for c in work.__closure__])      # 这件活手里的东西：副本、PDF 路径……


@pytest.fixture()
def fake_office(monkeypatch, tmp_path):
    office = _FakeOffice(make_pdf(tmp_path / "sample.pdf"))
    monkeypatch.setattr(office_host, "installed", lambda program: True)
    monkeypatch.setattr(office_host, "run", office.run)
    return office


# ── 页码 ──

@pytest.mark.parametrize("text, pages", [("", [1, 2]), ("3", [3]), ("1-3", [1, 2, 3]), (" 2 - 4 ", [2, 3, 4])])
def test_parse_pages(text, pages):
    assert C.parse_pages(text, 2, 4) == (pages, "", "")


def test_parse_pages_caps_and_says_how_to_go_on():
    pages, note, bad = C.parse_pages("2-9", 2, 4)
    assert pages == [2, 3, 4, 5] and 'pages="6-9"' in note and not bad


@pytest.mark.parametrize("text", ["0", "3-1", "abc", "1,3", "-2"])
def test_parse_pages_rejects(text):
    assert C.parse_pages(text, 2, 4)[2]


# ── 渲染 ──

def test_render_pages_in_a_worker_thread(tmp_path):
    from PySide6.QtGui import QColor, QImage
    pdf, got = make_pdf(tmp_path / "a.pdf"), []
    t = threading.Thread(target=lambda: got.append(C.render_pages(pdf, [2, 9])))
    t.start()
    t.join(20)
    (total, shots), = got
    assert total == 3 and [p for p, _, _ in shots] == [2], "超出范围的页码跳过"
    image = QImage.fromData(shots[0][2])
    assert max(image.width(), image.height()) == C.LONG_EDGE
    assert QColor(image.pixel(2, 2)) == QColor("white"), "没画底色的地方要垫白，不能是透明 / 黑"


def test_render_reports_broken_and_locked_pdf(tmp_path):
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-1.4 nothing")
    with pytest.raises(C.ConvertError, match="损坏"):
        C.render_pages(str(tmp_path / "bad.pdf"), [1])
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter(clone_from=PdfReader(make_pdf(tmp_path / "a.pdf")))
    writer.encrypt("secret", algorithm="RC4-128")
    writer.write(str(tmp_path / "locked.pdf"))
    with pytest.raises(C.ConvertError, match="密码"):
        C.render_pages(str(tmp_path / "locked.pdf"), [1])


# ── 选谁排版、缓存 ──

def test_same_content_is_converted_once_whatever_the_name(tmp_path, fake_office):
    a = make_docx(tmp_path / "a.docx")
    shutil.copy(a, tmp_path / "b.docx")
    first, second = C.convert(a), C.convert(str(tmp_path / "b.docx"))
    assert fake_office.calls == ["Word"] and first.pdf == second.pdf and second.engine == "Word"
    make_docx(tmp_path / "a.docx", REPORT + "\n\n改了")
    C.convert(a)
    assert fake_office.calls == ["Word", "Word"], "内容变了要重转"


def test_libreoffice_result_is_not_reused_once_office_is_installed(tmp_path, fake_office, monkeypatch):
    path = make_docx(tmp_path / "a.docx")
    monkeypatch.setattr(office_host, "installed", lambda program: False)
    monkeypatch.setattr(C, "soffice_path", lambda: "soffice")
    monkeypatch.setattr(C, "_libreoffice_pdf", lambda src, workdir, *a: make_pdf(tmp_path / f"{time.time_ns()}.pdf"))
    assert C.convert(path).engine == "LibreOffice"
    assert C.convert(path).engine == "LibreOffice" and fake_office.calls == []
    monkeypatch.setattr(office_host, "installed", lambda program: True)
    assert C.convert(path).engine == "Word" and fake_office.calls == ["Word"]


def test_cache_keeps_only_the_most_recent(tmp_path, fake_office, monkeypatch):
    from src.paths import doc_cache_dir
    monkeypatch.setattr(C, "KEEP", 3)
    paths = [make_docx(tmp_path / f"{i}.docx", f"# 第 {i} 份") for i in range(5)]
    for p in paths[:3]:
        C.convert(p)
        time.sleep(0.02)
    C.convert(paths[0])             # 又用了一次：不该先淘汰它
    time.sleep(0.02)
    C.convert(paths[3])
    assert len(os.listdir(doc_cache_dir())) == 3
    n = len(fake_office.calls)
    C.convert(paths[0])
    assert len(fake_office.calls) == n, "刚用过的还在"
    C.convert(paths[1])
    assert len(fake_office.calls) == n + 1, "最久没用的被淘汰了"


def test_office_failure_falls_back_and_says_so(tmp_path, fake_office, monkeypatch):
    def boom(held):
        raise office_host.OfficeError("文件可能已损坏")
    fake_office.action = boom
    monkeypatch.setattr(C, "soffice_path", lambda: "soffice")
    monkeypatch.setattr(C, "_libreoffice_pdf", lambda src, workdir, *a: make_pdf(tmp_path / "lo.pdf"))
    made = C.convert(make_docx(tmp_path / "a.docx"))
    assert made.engine == "LibreOffice" and any("Word 没转成（文件可能已损坏）" in n for n in made.notes)


@pytest.mark.parametrize("error", [office_host.TimedOut("Word 超过 120 秒没转完，放弃了"), office_host.Stopped("已停止")])
def test_timeout_and_stop_do_not_try_another_program(tmp_path, fake_office, monkeypatch, error):
    def boom(held):
        raise error
    fake_office.action = boom
    monkeypatch.setattr(C, "_libreoffice_pdf", lambda *a: pytest.fail("不该再换一家"))
    with pytest.raises(C.ConvertError, match=str(error)[:4]):
        C.convert(make_docx(tmp_path / "a.docx"))


def test_nothing_installed_is_said_plainly(tmp_path, monkeypatch):
    monkeypatch.setattr(office_host, "installed", lambda program: False)
    monkeypatch.setattr(C, "soffice_path", lambda: "")
    out = tools.read_image.func(make_docx(tmp_path / "a.docx"))
    assert out.startswith("看文档失败") and "没装 Word" in out and "LibreOffice" in out


def test_old_format_is_upgraded_then_goes_the_usual_way(tmp_path, fake_office, sees, monkeypatch):
    from src import doc_upgrade
    new = open(make_docx(tmp_path / "new.docx"), "rb").read()
    monkeypatch.setattr(doc_upgrade, "upgrade", lambda path, stop: (new, ".docx", "原文件是老格式（.doc）"))
    (tmp_path / "a.doc").write_bytes(b"x")
    out = tools.read_image.func(str(tmp_path / "a.doc"))
    assert out.startswith("[文档页面 · a.doc · 由 Word 排版") and "原文件是老格式" in out and len(out.images) == 2
    out = tools.read_image.func(str(tmp_path / "a.doc"))
    assert out.count("原文件是老格式") == 1 and fake_office.calls == ["Word"], "页面从缓存里取，说明不重复累加"


def test_original_is_never_touched_or_handed_over(tmp_path, fake_office, monkeypatch):
    path = make_docx(tmp_path / "a.docx")
    before = (open(path, "rb").read(), os.stat(path).st_mtime_ns)
    seen = []
    monkeypatch.setattr(C, "make_safe_copy", lambda data, dst: seen.append(dst) or open(dst, "wb").write(data) * 0)
    C.convert(path)
    assert (open(path, "rb").read(), os.stat(path).st_mtime_ns) == before
    assert os.path.dirname(seen[0]) != str(tmp_path) and not os.path.exists(seen[0]), "副本用完清掉"


def test_workbook_that_fetches_is_never_opened(tmp_path, monkeypatch):
    """带联网函数的表格：Excel、LibreOffice 都不给，说清是哪一格。"""
    monkeypatch.setattr(office_host, "run", lambda *a, **k: pytest.fail("不该打开"))
    monkeypatch.setattr(C, "_libreoffice_pdf", lambda *a: pytest.fail("不该打开"))
    path = tmp_path / "ws.xlsx"
    path.write_bytes(W.build_xlsx([{"name": "数据", "rows": [["价", 1], ["取", '=_xlfn.WEBSERVICE("http://127.0.0.1:9/?"&B1)']]}])[0])
    out = tools.read_image.func(str(path))
    assert "没有打开" in out and "「数据」B2 用了 WEBSERVICE" in out and "没核对" in out


# ── 给模型的说法 ──

@pytest.fixture()
def sees(monkeypatch):
    monkeypatch.setattr(tool_images, "model_sees_images", lambda: True)


def test_model_gets_the_pages_and_who_laid_them_out(tmp_path, fake_office, sees):
    out = tools.read_image.func(make_docx(tmp_path / "报告.docx"))
    assert out.startswith("[文档页面 · 报告.docx · 由 Word 排版 · 第 1–2 页，共 3 页]")
    assert "依次是：第 1 页、第 2 页" in out and len(out.images) == 2 and out.to_model
    assert base64.b64decode(out.images[0][1])[:4] == b"\x89PNG"


def test_pages_argument_and_out_of_range(tmp_path, fake_office, sees):
    path = make_docx(tmp_path / "a.docx")
    assert len(tools.read_image.func(path, pages="3").images) == 1
    out = tools.read_image.func(path, pages="8")
    assert "没有第 8 页，一共 3 页" in out and not getattr(out, "images", None)
    assert "写法不对" in tools.read_image.func(path, pages="前两页")


def test_pdf_needs_no_conversion(tmp_path, sees, monkeypatch):
    monkeypatch.setattr(office_host, "run", lambda *a, **k: pytest.fail("PDF 不用转"))
    out = tools.read_image.func(make_pdf(tmp_path / "a.pdf", pages=6), pages="1-6")
    assert "PDF 原件" in out and len(out.images) == 4 and 'pages="5-6"' in out


def test_libreoffice_layout_is_flagged_as_approximate(tmp_path, sees, monkeypatch):
    monkeypatch.setattr(office_host, "installed", lambda program: False)
    monkeypatch.setattr(C, "soffice_path", lambda: "soffice")
    monkeypatch.setattr(C, "_libreoffice_pdf", lambda src, workdir, *a: make_pdf(tmp_path / f"{time.time_ns()}.pdf"))
    assert "由 LibreOffice 排版" in tools.read_image.func(make_docx(tmp_path / "a.docx"))
    path = tmp_path / "t.xlsx"
    path.write_bytes(W.build_xlsx([{"name": "a", "rows": [[1, "=1/0"]]}])[0])
    out = tools.read_image.func(str(path))
    assert "可能有出入" in out and "都没核对" in out and "没有出错" not in out


def test_removed_references_are_mentioned(tmp_path, fake_office, sees):
    data = repack(open(make_docx(tmp_path / "a.docx"), "rb").read(),
                  lambda f: add_external(f, "word/document.xml", "rId90", "image", "http://127.0.0.1:9/x.png"))
    (tmp_path / "b.docx").write_bytes(data)
    assert "去掉了 1 处指向文档外面的引用" in tools.read_image.func(str(tmp_path / "b.docx"))
    assert "去掉了 1 处" in tools.read_image.func(str(tmp_path / "b.docx")), "从缓存里取的也要说"


def test_blind_model_goes_through_the_recognition_model(tmp_path, fake_office, monkeypatch):
    seen = {}

    def vision(text, images, *, as_question=False):
        seen.update(text=text, images=images, as_question=as_question)
        return "TestVL", "第 1 页：标题；第 2 页：表格"
    monkeypatch.setattr(tool_images, "model_sees_images", lambda: False)
    monkeypatch.setattr(models, "get_vision_model_index", lambda: 0)
    monkeypatch.setattr(models, "describe_images_with_vision", vision)
    out = tools.read_image.func(make_docx(tmp_path / "a.docx"), question="表格折行了吗")
    assert "[图片识别结果 · TestVL · 第 1 页、第 2 页]" in out and "由 Word 排版" in out
    assert "表格折行了吗" in seen["text"] and seen["as_question"] and len(seen["images"]) == 2
    assert not out.to_model, "图只给界面看"
    monkeypatch.setattr(models, "get_vision_model_index", lambda: -1)
    assert "页面图没看" in tools.read_image.func(make_docx(tmp_path / "a.docx"))


def test_sheet_findings_survive_without_any_vision_model(tmp_path, fake_office, monkeypatch):
    """表格的核对结果不靠看图：没有识别模型也照样给。"""
    def action(held):
        made = next(v for v in held if isinstance(v, C.Converted))
        made.sheet_lines = ["显示成 #### 的格：「a」A1"]
        made.notes.append("页面没导出来：没有打印机")
    fake_office.action = action
    monkeypatch.setattr(tool_images, "model_sees_images", lambda: False)
    monkeypatch.setattr(models, "get_vision_model_index", lambda: -1)
    path = tmp_path / "t.xlsx"
    path.write_bytes(W.build_xlsx([{"name": "a", "rows": [[1]]}])[0])
    out = tools.read_image.func(str(path))
    assert "没有页面图" in out and "「a」A1" in out and "没有打印机" in out
    from src.paths import doc_cache_dir
    assert not os.path.isdir(doc_cache_dir()), "没转全的不进缓存，下次重来"


def test_tool_row_shows_the_pages():
    from src.streaming import describe_tool_call
    assert describe_tool_call("read_image", {"path": "a.docx", "pages": "1-3"})[1] == "a.docx 第 1-3 页"


# ── LibreOffice（真的跑）──

@needs_libreoffice
def test_libreoffice_really_converts_with_its_own_profile(tmp_path, monkeypatch, sees):
    from src.paths import memory_dir
    monkeypatch.setattr(office_host, "installed", lambda program: False)
    path = tmp_path / "稿子.pptx"
    path.write_bytes(W.build_pptx("# 封面\n\n副标题\n\n---\n\n## 第二页\n\n- 一条", lambda p: None)[0])
    out = tools.read_image.func(str(path))
    assert "由 LibreOffice 排版" in out and "共 2 页" in out and len(out.images) == 2
    settings = os.path.join(memory_dir(), "libreoffice_profile", "user", "registrymodifications.xcu")
    text = open(settings, encoding="utf-8").read()
    assert "DisableMacrosExecution" in text and "ooInetHTTPSProxyPort" in text, "灵犀自己的配置：宏关着，连不出去"


def test_profile_made_before_the_proxy_is_rebuilt(monkeypatch):
    from src.paths import memory_dir
    user = os.path.join(memory_dir(), "libreoffice_profile", "user")
    os.makedirs(user)
    open(os.path.join(user, "registrymodifications.xcu"), "w", encoding="utf-8").write("<old DisableMacrosExecution/>")
    C._lo_profile()
    text = open(os.path.join(user, "registrymodifications.xcu"), encoding="utf-8").read()
    assert "ooInetHTTPProxyName" in text


@needs_libreoffice
def test_libreoffice_can_be_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(office_host, "installed", lambda program: False)
    began = time.monotonic()
    with pytest.raises(C.ConvertError, match="已停止"):
        C.convert(make_docx(tmp_path / "a.docx"), should_stop=lambda: time.monotonic() - began > 1)
    assert time.monotonic() - began < 10


# ── 实例的记录与归属（不启动 Office）──

def test_only_automation_processes_with_the_same_birth_are_ours():
    import subprocess
    import sys
    plain = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL)
    marked = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "/automation", "-Embedding"],
                              stdin=subprocess.DEVNULL)
    try:
        born = office_host.process_info(plain.pid)[0]
        assert not office_host.end_process("Word", plain.pid, born), "命令行不是程序启动的那种：不杀"
        born = office_host.process_info(marked.pid)[0]
        assert not office_host.end_process("Word", marked.pid, born + 1), "创建时间对不上（进程号被复用）：不杀"
        assert plain.poll() is None and marked.poll() is None
        assert office_host.end_process("Word", marked.pid, born)
        assert marked.wait(10) is not None
    finally:
        plain.kill()
        marked.kill()


def test_cleanup_spares_the_instances_of_a_living_lingxi(tmp_path, monkeypatch):
    from src import paths
    monkeypatch.setattr(paths, "office_instances_dir", lambda: str(tmp_path / "inst"))
    ended = []
    monkeypatch.setattr(office_host, "end_process", lambda app, pid, created: ended.append(pid) or True)
    office_host._write_record("Word", 111, 1)
    me = json.loads((tmp_path / "inst" / "111.json").read_text(encoding="utf-8"))
    (tmp_path / "inst" / "222.json").write_text(json.dumps({**me, "pid": 222, "owner_created": 5}), encoding="utf-8")
    (tmp_path / "inst" / "333.json").write_text("{坏的", encoding="utf-8")
    assert office_host.cleanup_leftovers() == [222] == ended
    assert [p.name for p in (tmp_path / "inst").iterdir()] == ["111.json"], "还活着的灵犀的不动，其余清掉"


class _FakeApp:
    def __init__(self, visible=False, decks=0):
        self.visible, self.decks, self.calls = visible, decks, []

    def get(self, name, *a):
        return {"Visible": self.visible, "Count": self.decks}.get(name, self)

    def put(self, name, value):
        self.calls.append((name, value))

    def call(self, name, *a):
        self.calls.append(name)


@pytest.mark.parametrize("app_name, app, window, ours", [
    ("Word", _FakeApp(), False, True), ("Word", _FakeApp(visible=True), False, False), ("Word", _FakeApp(), True, False),
    ("PowerPoint", _FakeApp(decks=1), False, False), ("PowerPoint", _FakeApp(), False, True)])
def test_instance_the_user_is_using_is_left_alone(monkeypatch, app_name, app, window, ours):
    """用户双击的文档会落进我们看不见的 Word / PPT：有窗口、有别的演示文稿就松手，不退出、之后也不结束它。"""
    monkeypatch.setattr(office_host, "has_visible_window", lambda pid, cls: window)
    monkeypatch.setattr(office_host, "_drop_record", lambda pid: None)
    monkeypatch.setattr(office_host._Host, "_watch_leaving", lambda self, grace=None: None)
    monkeypatch.setattr(office_host.time, "sleep", lambda s: self_clear(host))
    inst = office_host._Instance.__new__(office_host._Instance)
    inst.name, inst.spec, inst.app = app_name, office_host.PROGRAMS[app_name], app
    inst.pid, inst.created, inst.owned = 1, 1, True
    host = office_host._Host(app_name)
    host.inst = inst
    waiting = []

    def self_clear(h):
        waiting[:] = h._leaving
        h._leaving.clear()
    host._let_go()
    left = waiting or host._leaving
    assert bool(left) == ours and host.inst is None, "还归自己管的，才盯着它退没退"
    assert ("Quit" in app.calls) == (ours and app_name == "Word"), "PowerPoint 放掉引用就会自己退，不叫它"


# ── 打印机：不等默认打印机，也不动它（不启动 Office）──

def test_cache_follows_the_printer_it_was_laid_out_with(tmp_path, fake_office, monkeypatch):
    path = make_docx(tmp_path / "a.docx")
    convert = fake_office.run
    used = ["旧打印机"]
    monkeypatch.setattr(office_host, "run", lambda *a, **k: convert(*a, **k) or used[0])
    monkeypatch.setattr(office_host, "default_printer", lambda: "旧打印机")
    assert C.convert(path).printer == "旧打印机"
    C.convert(path)
    assert len(fake_office.calls) == 1
    monkeypatch.setattr(office_host, "default_printer", lambda: "新打印机")
    used[0] = office_host.VIRTUAL_PRINTER
    assert C.convert(path).printer == office_host.VIRTUAL_PRINTER and len(fake_office.calls) == 2, "按别的打印机排的，重排"
    C.convert(path)
    assert len(fake_office.calls) == 2


@pytest.mark.parametrize("text", ["iR C3322 在 Ne01:", "iR C3322 on Ne01:", "Ne01: の iR C3322", "iR C3322"])
def test_printer_name_is_found_whatever_the_wording(text):
    ports = {"iR C3322": "Ne01:", "iR": "Ne07:", "Microsoft Print to PDF": "Ne00:"}
    assert office_host._printer_in(text, ports) == "iR C3322"


class _PrinterApp:
    """记着当前打印机的假 Office。stubborn：换了也不生效；touches_system：老毛病，连系统默认一起改。"""

    def __init__(self, text, stubborn=False, system=None, touches_system=False):
        self.text, self.stubborn, self.system, self.touches = text, stubborn, system, touches_system
        self.visible, self.calls = True, []

    def get(self, name, *a):
        return {"ActivePrinter": self.text, "Visible": self.visible, "Count": 1}.get(name, self)

    def put(self, name, value):
        self.calls.append((name, value))
        if name == "ActivePrinter" and not self.stubborn:
            self.text = value

    def call(self, name, *a):
        self.calls.append((name, *a))
        if name == "FilePrintSetup":
            assert a[-1] == 1, "最后一个参数 1 = 不设为系统默认"
            if not self.stubborn:
                self.text = a[0]
            if self.touches:
                self.system.append(a[0])
        return self


def _instance(app_name, app):
    inst = office_host._Instance.__new__(office_host._Instance)
    inst.name, inst.spec, inst.app = app_name, office_host.PROGRAMS[app_name], app
    inst.pid, inst.created, inst.owned = 1, 1, True
    return inst


@pytest.fixture()
def printers(monkeypatch):
    system = ["iR C3322"]
    monkeypatch.setattr(office_host, "default_printer", lambda: system[-1])
    monkeypatch.setattr(office_host, "_printer_ports", lambda: {"iR C3322": "Ne01:", office_host.VIRTUAL_PRINTER: "Ne00:"})
    return system


@pytest.mark.parametrize("app_name, text, want", [
    ("Excel", "iR C3322 on Ne01:", "Microsoft Print to PDF on Ne00:"), ("Word", "iR C3322", "Microsoft Print to PDF")])
def test_switching_keeps_the_wording(printers, app_name, text, want):
    inst = _instance(app_name, _PrinterApp(text))
    inst.avoid_waiting_for_printer()
    assert inst.app.text == want


def test_failed_switch_is_logged_not_claimed(printers, caplog):
    inst = _instance("Excel", _PrinterApp("iR C3322 on Ne01:", stubborn=True))
    inst.avoid_waiting_for_printer()
    assert "没换成" in caplog.text


def test_unknown_wording_is_not_guessed(printers):
    inst = _instance("Excel", _PrinterApp("\\\\server\\某台不在列表里的打印机"))
    inst.avoid_waiting_for_printer()
    assert not any(c[0] == "ActivePrinter" for c in inst.app.calls)


def test_windows_default_is_put_back_if_word_touches_it(printers, monkeypatch):
    class _Spool:
        def SetDefaultPrinterW(self, name):
            printers.append(name.value)
    real = office_host.ctypes.WinDLL
    monkeypatch.setattr(office_host.ctypes, "WinDLL", lambda n, **k: _Spool() if n == "winspool.drv" else real(n, **k))
    inst = _instance("Word", _PrinterApp("iR C3322", system=printers, touches_system=True))
    inst.avoid_waiting_for_printer()
    assert printers == ["iR C3322", office_host.VIRTUAL_PRINTER, "iR C3322"]


@pytest.fixture()
def hidden_word(printers, monkeypatch):
    """一个正闲着的、看不见的 Word，线程真的在跑。visible[0] = 有没有露出窗口。"""
    visible, dropped = [False], []
    monkeypatch.setattr(office_host, "has_visible_window", lambda pid, cls: visible[0])
    monkeypatch.setattr(office_host, "is_our_process", lambda pid, created: True)
    monkeypatch.setattr(office_host, "process_info", lambda pid: None)
    monkeypatch.setattr(office_host, "_drop_record", dropped.append)
    app = _PrinterApp("iR C3322")
    app.visible = False
    host = office_host._Host("Word")
    host.inst = _instance("Word", app)
    host.inst.avoid_waiting_for_printer()
    app.calls.clear()
    monkeypatch.setattr(office_host, "_hosts", {"Word": host})
    host.start()
    yield SimpleNamespace(host=host, app=app, visible=visible, dropped=dropped)
    host.jobs.put(None)
    host.join(10)
    assert not host.is_alive()


def _wait(check, secs=20):
    end = time.monotonic() + secs
    while not check():
        assert time.monotonic() < end, "等不到"
        time.sleep(0.02)


def test_user_document_in_our_word_is_let_go_without_touching_the_printer(hidden_word):
    """换回网络打印机要在 Word 的窗口线程里连它：不通时用户的窗口卡住 47 秒（2026-12-17 实测）。"""
    inst, hidden_word.visible[0] = hidden_word.host.inst, True
    _wait(lambda: hidden_word.dropped)
    _wait(lambda: hidden_word.host.inst is None and inst.app is None)
    assert hidden_word.app.calls == [], "不换打印机、不叫它退"


@pytest.fixture()
def opened(monkeypatch):
    started = []
    monkeypatch.setattr(office_host, "_opens_with", lambda path: r"C:\Office\WINWORD.EXE")
    monkeypatch.setattr(office_host.subprocess, "Popen", lambda cmd, **k: started.append(cmd))
    return started


def test_opening_from_lingxi_starts_another_word(hidden_word, opened):
    assert office_host.open_apart("D:/资料/报告.docx")
    assert opened == [[r"C:\Office\WINWORD.EXE", "/w", r"D:\资料\报告.docx"]]
    _wait(lambda: ("Quit",) in hidden_word.app.calls)         # 不等 60 秒：下一份双击的别又落进来
    _wait(lambda: hidden_word.host.inst is None)
    assert not hidden_word.host.retire, "只退这一次，以后的照常留着"


def test_ordinary_opening_is_left_to_windows(hidden_word, opened, monkeypatch):
    monkeypatch.setattr(office_host, "_opens_with", lambda path: r"C:\WPS\wps.exe")
    assert not office_host.open_apart("D:/a.docx"), "用户平时用别的程序打开"
    monkeypatch.setattr(office_host, "_opens_with", lambda path: "")
    assert not office_host.open_apart("D:/文件夹")
    assert opened == [] and not hidden_word.host.retire


def test_no_hidden_word_means_nothing_special(opened, monkeypatch):
    monkeypatch.setattr(office_host, "_hosts", {})
    assert not office_host.open_apart("D:/a.docx") and opened == []


def test_failing_to_start_word_falls_back(hidden_word, opened, monkeypatch):
    def broken(*a, **k):
        raise OSError("拒绝访问")
    monkeypatch.setattr(office_host.subprocess, "Popen", broken)
    assert not office_host.open_apart("D:/a.docx") and not hidden_word.host.retire


@pytest.mark.parametrize("apart", [True, False])
def test_open_button_uses_the_default_program_unless_opened_apart(monkeypatch, apart):
    from PySide6.QtGui import QDesktopServices

    from src.ui import helpers
    used = []
    monkeypatch.setattr(office_host, "open_apart", lambda path: apart)
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: used.append(url.toLocalFile()))
    helpers.open_with_default_app("D:/a.docx")
    assert used == ([] if apart else ["D:/a.docx"])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的文件关联")
def test_association_lookup_survives_odd_names():
    assert office_host._opens_with("没有扩展名") == "" and office_host._opens_with("a.没人认识的扩展名") in ("", r"C:\Windows\system32\OpenWith.exe")


def test_libreoffice_is_told_to_leave_printers_alone(tmp_path, monkeypatch):
    """它转 PDF 前也要连默认打印机：网络打印机不通时每份等 50 秒（2026-12-17 实测）。"""
    started = []

    class _Done:
        def __init__(self, cmd, env=None, **_):
            started.append(env)
            out = os.path.join(cmd[cmd.index("--outdir") + 1], "a.pdf")
            with open(out, "wb") as f:
                f.write(b"%PDF")

        def poll(self):
            return 0
    monkeypatch.setattr(C, "soffice_path", lambda: "soffice")
    monkeypatch.setattr(C.subprocess, "Popen", _Done)
    C.libreoffice_convert(str(tmp_path / "a.docx"), str(tmp_path), "pdf", ".pdf", time.monotonic() + 5, None)
    assert started[0]["SAL_DISABLE_PRINTERLIST"] == started[0]["SAL_DISABLE_DEFAULTPRINTER"] == "1"
    assert started[0].get("PATH") == os.environ.get("PATH"), "别的环境变量照旧"


# ── 模型和预览同时要同一份 ──

def test_same_document_asked_twice_at_once_is_converted_once(tmp_path, fake_office):
    path, real = make_docx(tmp_path / "a.docx"), fake_office.action
    fake_office.action = lambda held: (time.sleep(0.5), real(held))
    got = []
    threads = [threading.Thread(target=lambda: got.append(C.convert(path).pdf)) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(fake_office.calls) == 1 and len(set(got)) == 1 and len(got) == 3 and C._running == {}


def test_waiting_for_the_same_document_can_be_stopped(tmp_path, fake_office):
    path, real = make_docx(tmp_path / "a.docx"), fake_office.action
    fake_office.action = lambda held: (time.sleep(2), real(held))
    first = threading.Thread(target=lambda: C.convert(path))
    first.start()
    began = time.monotonic()
    while not fake_office.calls:            # 等它真的开始转，不猜要多久
        assert time.monotonic() - began < 20, "第一个一直没开始转"
        time.sleep(0.02)
    began = time.monotonic()
    with pytest.raises(C.ConvertError, match="已停止"):
        C.convert(path, should_stop=lambda: True)
    assert time.monotonic() - began < 1
    first.join(20)
    assert C._running == {}


def test_pages_are_named_after_their_sheets_only_when_the_count_matches(tmp_path, fake_office, sees):
    path, real = tmp_path / "t.xlsx", fake_office.action

    def action(held, sheets):
        real(held)
        made = next(v for v in held if isinstance(v, C.Converted))
        made.sheet_lines, made.page_sheets = ["出错的格：没有"], sheets
    path.write_bytes(W.build_xlsx([{"name": "a", "rows": [[1]]}])[0])
    fake_office.action = lambda held: action(held, ["销售", "销售", "说明"])
    assert "第 1 页（工作表「销售」）、第 2 页（工作表「销售」）" in tools.read_image.func(str(path))
    path.write_bytes(W.build_xlsx([{"name": "a", "rows": [[2]]}])[0])
    fake_office.action = lambda held: action(held, ["销售"])
    assert "工作表「" not in tools.read_image.func(str(path)), "页数对不上就不说，别把页安到别的表上"
