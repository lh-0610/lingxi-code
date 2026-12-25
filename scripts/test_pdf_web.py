"""PDF 用浏览器排版（src/pdf_web.py）。

这里测不起 Electron 的那半：@page 解析、拼 HTML、没排成时怎么说。真打印在 test_shell_print.py（窗口的外壳）和
test_headless_electron.py（命令行用的那个）。
"""
import pytest

from src import pdf_web
from src.doc_writers import DocError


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


class TestNotes:
    def test_blocked_network_files_are_named(self, monkeypatch):
        """拦下的网络资源说得出是哪几个，太多只列前五个。"""
        urls = [f"https://example.com/{i}.png" for i in range(6)]
        monkeypatch.setattr(pdf_web, "render", lambda html, setup: {"pdf": b"%PDF", "pages": 2, "blocked": urls})
        data, notes = pdf_web.build_pdf("# x", lambda s: None)
        assert data == b"%PDF" and notes[0] == "共 2 页"
        assert "网络资源不加载" in notes[1] and urls[4] in notes[1] and urls[5] not in notes[1] and "…" in notes[1]


class TestFailure:
    def test_empty_content_is_refused(self):
        with pytest.raises(DocError, match="空"):
            pdf_web.build_pdf("  ", lambda s: None)

    def test_a_crash_while_printing_is_an_error(self, monkeypatch):
        """没排成就说没排成、说为什么，不做出一份别的样子的顶上。"""
        def boom(*a, **k):
            raise RuntimeError("内核起不来")
        monkeypatch.setattr(pdf_web, "render", boom)
        with pytest.raises(DocError, match="没排成.*内核起不来"):
            pdf_web.build_pdf("# x", lambda s: None, "h1{}")

    def test_an_error_result_says_why(self, monkeypatch):
        monkeypatch.setattr(pdf_web, "render", lambda html, setup: {"error": "排版超时", "blocked": []})
        with pytest.raises(DocError, match="没排成.*排版超时"):
            pdf_web.build_pdf("# x", lambda s: None)

    def test_stop_says_stopped(self, monkeypatch):
        def stopped(*a, **k):
            raise pdf_web._Stopped()
        monkeypatch.setattr(pdf_web, "render", stopped)
        with pytest.raises(DocError, match="已停止"):
            pdf_web.build_pdf("# x", lambda s: None)

