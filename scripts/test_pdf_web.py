"""PDF 用浏览器排版（src/pdf_web.py）。

纯逻辑（@page 解析、拼 HTML、退回简易排版）在本进程测；真打印放进干净的子进程：要一个建之前就设好
共享 OpenGL 上下文的 QApplication，再像界面 / 命令行模式那样由工具线程调、主线程跑事件循环。
生成的 PDF 用 pypdf 读回核对，不只看返回的字。
"""
import os
import subprocess
import sys

import pytest

from src import pdf_web
from src.doc_writers import DocError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestPageSetup:
    def test_default_is_a4_portrait_with_margins(self):
        s = pdf_web.page_setup(pdf_web.DEFAULT_CSS)
        assert s == {"size": "A4", "landscape": False, "margins_mm": (15.0, 17.0, 15.0, 17.0)}

    def test_size_and_orientation(self):
        assert pdf_web.page_setup("@page { size: Letter landscape }")["size"] == "Letter"
        assert pdf_web.page_setup("@page { size: A3 landscape }")["landscape"] is True
        assert pdf_web.page_setup("@page{size:landscape}")["size"] == "A4"

    @pytest.mark.parametrize("value, expected", [
        ("10mm", (10, 10, 10, 10)),
        ("1cm 2cm", (10, 20, 10, 20)),
        ("1in 0 2in", (25.4, 0, 50.8, 0)),
        ("72pt 96px 0 5mm", (25.4, 25.4, 0, 5)),
    ])
    def test_margin_shorthand(self, value, expected):
        got = pdf_web.page_setup(f"@page {{ margin: {value}; }}")["margins_mm"]
        assert got == pytest.approx(expected)

    def test_single_side_and_later_rules_win(self):
        css = "@page { margin: 10mm } /* @page { margin: 99mm } */ @page { margin-left: 30mm !important }"
        assert pdf_web.page_setup(css)["margins_mm"] == pytest.approx((10, 10, 10, 30))

    def test_unknown_values_are_ignored(self):
        s = pdf_web.page_setup("@page { size: banana; margin: 2em; margin-top: auto }")
        assert s["size"] == "A4" and s["margins_mm"] == (15.0, 17.0, 15.0, 17.0)


class TestBuildHtml:
    def test_pages_images_html_blocks_and_css_order(self, tmp_path):
        pic = tmp_path / "图 1.png"
        pic.write_bytes(b"\x89PNG")
        warnings = []
        md = ('# 标题\n\n<div class="head" markdown="1">**粗**</div>\n\n![a](图 1.png)\n\n'
              '![b](missing.png)\n\n---\n\n第二页')
        html = pdf_web.build_html(md, lambda s: str(tmp_path / s), "h1{color:red}", str(tmp_path), warnings)
        assert html.count('class="page-break"') == 1
        assert '<div class="head">' in html and "<strong>粗</strong>" in html, "markdown=1 的块里照样解析"
        assert "file:///" in html and "%E5%9B%BE%201.png" in html, "本地图片换成 file:// 地址"
        assert "[图：missing.png]" in html and warnings == ["图片 missing.png 找不到"]
        assert html.index(pdf_web.DEFAULT_CSS[:20]) < html.index("h1{color:red}"), "自带 CSS 在默认样式后面，能覆盖"
        assert '<base href="file:///' in html

    def test_network_image_is_not_loaded(self, tmp_path):
        warnings = []
        html = pdf_web.build_html("![x](https://example.com/a.png)", lambda s: None, "", str(tmp_path), warnings)
        assert "https://example.com/a.png" not in html.split("<body>")[1].split("[图：")[0]
        assert warnings == [], "网络图片的说明由工具的图片解析器给（不下载），这里不重复"


class TestFallback:
    def test_empty_content_is_refused(self):
        with pytest.raises(DocError, match="空"):
            pdf_web.build_pdf("  ", lambda s: None)

    def test_render_failure_falls_back_to_plain_engine(self, monkeypatch):
        from src import doc_writers

        def boom(*a, **k):
            raise RuntimeError("内核起不来")
        monkeypatch.setattr(pdf_web, "render", boom)
        monkeypatch.setattr(doc_writers, "build_pdf", lambda md, r: (b"%PDF-plain", ["共 1 页"]))
        data, notes = pdf_web.build_pdf("# x", lambda s: None, "h1{}")
        assert data == b"%PDF-plain"
        assert notes[0] == "共 1 页" and "简易排版" in notes[1] and "内核起不来" in notes[1]

    def test_render_error_result_falls_back_too(self, monkeypatch):
        from src import doc_writers
        monkeypatch.setattr(pdf_web, "render", lambda html, setup: {"error": "排版超时", "blocked": []})
        monkeypatch.setattr(doc_writers, "build_pdf", lambda md, r: (b"%PDF-plain", ["共 1 页"]))
        _, notes = pdf_web.build_pdf("# x", lambda s: None)
        assert "排版超时" in notes[1]

    def test_stop_is_not_a_fallback(self, monkeypatch):
        def stopped(*a, **k):
            raise pdf_web._Stopped()
        monkeypatch.setattr(pdf_web, "render", stopped)
        with pytest.raises(DocError, match="已停止"):
            pdf_web.build_pdf("# x", lambda s: None)


def _run(code: str) -> str:
    """干净的子进程：先设共享 OpenGL 上下文再建 QApplication（同 main.py / headless），
    工具线程调 build_pdf、主线程跑事件循环（同界面和命令行模式）。"""
    env = {k: v for k, v in os.environ.items() if k not in ("QT_QPA_PLATFORM", "QT_QPA_FONTDIR")}
    env.update(QT_QPA_PLATFORM="offscreen", QTWEBENGINE_CHROMIUM_FLAGS="--disable-gpu", PYTHONIOENCODING="utf-8")
    prelude = (
        "import sys, io, threading\nsys.path.insert(0, '.')\n"
        "from PySide6.QtCore import QCoreApplication, Qt, QEventLoop\n"
        "from PySide6.QtWidgets import QApplication\n"
        "QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)\n"
        "app = QApplication([])\n"
        "from src import pdf_web\nimport pypdf\n"
        "def build(*a, **k):\n"
        "    res = {}\n"
        "    t = threading.Thread(target=lambda: res.setdefault('r', pdf_web.build_pdf(*a, **k)))\n"
        "    t.start()\n"
        "    while t.is_alive():\n"
        "        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)\n"
        "    return res['r']\n")
    done = subprocess.run([sys.executable, "-c", prelude + code], cwd=ROOT, env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=180, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="和界面一样只在 Windows 上跑")
class TestRealPrint:
    def test_text_pages_image_and_no_script(self, tmp_path):
        from PIL import Image
        Image.new("RGB", (1600, 500), "#3a7bd5").save(tmp_path / "pic.png")
        md = ("# 报告 Report\n\n中文正文 body\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
              "<script>document.body.insertAdjacentHTML('beforeend', '<p>JS-RAN</p>')</script>\n\n"
              "---\n\n## 第二页\n\n![图](pic.png)\n")
        out = _run(
            f"data, notes = build({md!r}, lambda s: {str(tmp_path)!r} + '/' + s, base_dir={str(tmp_path)!r})\n"
            "r = pypdf.PdfReader(io.BytesIO(data))\n"
            "text = ' '.join(p.extract_text() for p in r.pages).replace('\\n', ' ')\n"
            "print(len(r.pages), notes, sum(len(p.images) for p in r.pages))\n"
            "print(text)\n")
        head, text = out.splitlines()[0], out.splitlines()[1]
        assert head == "2 ['共 2 页'] 1", out
        assert "Report" in text and "body" in text and "中文正文" in text, text
        assert "JS-RAN" not in text, "页面里的脚本不该跑"

    def test_css_sets_paper_and_network_is_blocked(self):
        css = "@page { size: A4 landscape; margin: 0 } body { background: url(https://example.com/bg.png) }"
        out = _run(
            f"data, notes = build('# 横向 wide', lambda s: None, {css!r})\n"
            "box = pypdf.PdfReader(io.BytesIO(data)).pages[0].mediabox\n"
            "print(round(float(box.width)), round(float(box.height)))\nprint(notes)\n")
        size, notes = out.splitlines()[0], out.splitlines()[1]
        assert size == "842 595", out
        assert "网络资源不加载" in notes and "example.com/bg.png" in notes, notes

    def test_css_margin_is_applied(self):
        """Chromium 打印时不认 CSS 里的页边距（纸张大小认），要靠解析 @page 交给打印参数：
        同样的长内容，页边距 60mm 一定比 5mm 排出更多页。"""
        md = "\\n\\n".join(f"第 {i} 段：一段足够长的正文，用来把页面排满。" * 3 for i in range(60))
        out = _run(
            f"_, a = build({md!r}, lambda s: None, '@page {{ margin: 5mm }}')\n"
            f"_, b = build({md!r}, lambda s: None, '@page {{ margin: 60mm }}')\n"
            "print(a[0], b[0])\n")
        small, big = (int(x.strip("共页 ")) for x in out.split("页")[:2])
        assert big > small, out
