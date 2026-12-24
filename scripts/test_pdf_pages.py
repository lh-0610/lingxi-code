"""把 PDF 的页画成图（src/pdf_pages.py）：不碰 Qt、几个线程一起用不出错、拼起来严丝合缝、打不开说得清为什么。"""
import os
import subprocess
import sys
import threading

import pytest
from PIL import Image, ImageChops

from src import doc_convert, pdf_pages
from test_doc_convert import make_pdf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def pdf(tmp_path):
    with pdf_pages.Pdf(make_pdf(tmp_path / "a.pdf", pages=3)) as doc:
        yield doc


def locked(path):
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter(clone_from=PdfReader(make_pdf(path, pages=1)))
    writer.encrypt("secret")
    writer.write(str(path))
    return str(path)


def test_it_draws_on_white_paper_at_the_size_asked(pdf):
    assert pdf.total == 3 and [round(n) for n in pdf.sizes()[0]] == [595, 842]
    page = pdf.draw(1, 300, 424)
    assert page.size == (300, 424) and page.mode == "RGB" and page.getpixel((299, 423)) == (255, 255, 255)
    assert page.convert("L").getextrema() == (0, 255), "黑块画出来了"


def test_pieces_fit_together(pdf):
    """一块一块画的拼起来和整页一样：QtPdf 只画一块时会偏，拼接处对不上。"""
    whole, put = pdf.draw(1, 900, 1273), Image.new("RGB", (900, 1273))
    for x in range(0, 900, 256):
        for y in range(0, 1273, 256):
            put.paste(pdf.draw(1, 900, 1273, (x, y, min(256, 900 - x), min(256, 1273 - y))), (x, y))
    assert max(top for _low, top in ImageChops.difference(whole, put).getextrema()) <= 2


@pytest.mark.parametrize("what,why,says", [("坏的", "broken", "PDF 打不开"), ("空的", "broken", "PDF 打不开"), ("不在", "missing", "文件不在了"), ("有密码", "locked", "打开密码")])
def test_it_says_why_it_cannot_be_opened(tmp_path, what, why, says):
    path = tmp_path / "x.pdf"
    if what == "有密码":
        locked(path)
    elif what != "不在":
        path.write_bytes(b"%PDF-1.7 nope" if what == "坏的" else b"")
    with pytest.raises(pdf_pages.PdfError) as e:
        pdf_pages.Pdf(str(path))
    assert e.value.why == why and pdf_pages.page_count(str(path)) == 0
    with pytest.raises(doc_convert.ConvertError, match=says):
        doc_convert.render_pages(str(path), [1])
    if what != "不在":
        with pytest.raises(pdf_pages.PdfError):
            pdf_pages.Pdf(path.read_bytes())


def test_closing_twice_and_drawing_after(pdf):
    pdf.close()
    pdf.close()
    with pytest.raises(pdf_pages.PdfError):
        pdf.draw(1, 10, 10)


def test_the_file_is_let_go(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", pages=1)
    doc_convert.render_pages(path, [1])
    os.remove(path)                              # 还攥着的话 Windows 不让删


def test_many_threads_at_once(tmp_path):
    """PDFium 自己不能几个线程同时用（不加锁会崩、会画花）。真起一个进程来试，崩了也只崩它。"""
    path = make_pdf(tmp_path / "a.pdf", pages=4)
    code = ("import sys, threading\nfrom src import pdf_pages as P\npath, bad = sys.argv[1], []\nwant = [P.Pdf(path).draw(i, 500, 707).tobytes() for i in range(1, 5)]\n"
            "def go():\n    for _ in range(12):\n        with P.Pdf(path) as doc:\n            for i in range(4):\n                if doc.draw(i + 1, 500, 707).tobytes() != want[i]: bad.append(i)\n"
            "ts = [threading.Thread(target=go) for _ in range(6)]\n[t.start() for t in ts]\n[t.join() for t in ts]\nprint('bad', len(bad), any(m.startswith('PySide6') for m in sys.modules))")
    done = subprocess.run([sys.executable, "-c", code, path], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
    assert done.returncode == 0 and done.stdout.decode().split() == ["bad", "0", "False"], (done.returncode, done.stderr[-600:])


def test_the_lock_is_held_while_drawing(pdf, monkeypatch):
    """上面那条不加锁也可能碰巧没事：直接看画的时候别的线程进不进得来。"""
    import pypdfium2
    real, free = pypdfium2.raw.FPDF_RenderPageBitmap, []

    def draw(*args):
        t = threading.Thread(target=lambda: free.append(pdf_pages._lock.acquire(blocking=False)))
        t.start()
        t.join()
        return real(*args)
    monkeypatch.setattr(pypdfium2.raw, "FPDF_RenderPageBitmap", draw)
    pdf.draw(1, 50, 70)
    assert free == [False]


def test_a_page_full_of_noise_is_kept_as_jpeg():
    noise = Image.frombytes("RGB", (1200, 1200), os.urandom(1200 * 1200 * 3))
    assert pdf_pages.pack(noise)[0] == "image/jpeg" and pdf_pages.pack(Image.new("RGB", (900, 900)))[0] == "image/png"
    assert pdf_pages.data_url(noise).startswith("data:image/jpeg;base64,")
