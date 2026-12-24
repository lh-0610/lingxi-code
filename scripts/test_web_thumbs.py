"""工具截图的缩略图在后台画（src/ui/web_thumbs.py）：打开带很多截图的对话不用等它们，补上来的不能补错地方。"""
import os
import subprocess
import sys
import threading
import time

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QColor, QImage

from src import pictures
from src.ui import mv_tool_cards, web_thumbs
from test_web_message_view import ROOT, app, js, mv, page, start, tool  # noqa: F401 - 夹具

THUMBS = "[...document.querySelectorAll('.thumb')].map(e => [e.offsetWidth, e.offsetHeight, !!e.getAttribute('src')])"


def png(folder, name, color="blue", w=400, h=300):
    path = str(folder / name)
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor(color))
    assert img.save(path)
    return path.replace("\\", "/")


def shot(v, path):
    v.handle("\nbrowser_screenshot", "tool_tag")
    v.handle("  网页\n", "tool_detail")
    v.handle("好了", "tool_result")
    v.handle(path, "tool_image")
    v.handle("", "reset_ai_reply")


def spin(until, ms=5000):
    end = time.monotonic() + ms / 1000
    while not until():
        assert time.monotonic() < end, "等不到"
        loop = QEventLoop()
        QTimer.singleShot(5, loop.quit)
        loop.exec()


@pytest.fixture(autouse=True)
def fresh(app):
    web_thumbs._made.clear()
    yield
    web_thumbs._jobs.clear()


@pytest.fixture()
def gate(monkeypatch):
    """画到一半停住，开了才接着画。drawn：按什么先后画的、在哪个线程。"""
    go, drawn, real = threading.Event(), [], pictures.cover

    def slow(path, *a):
        drawn.append((os.path.basename(path), threading.current_thread()))
        assert go.wait(20)
        return real(path, *a)
    monkeypatch.setattr(pictures, "cover", slow)
    go.drawn = drawn
    yield go
    go.set()


def test_the_place_is_there_at_once_and_the_picture_follows(mv, tmp_path, gate):
    start(mv)
    shot(mv, png(tmp_path, "a.png"))
    assert js(mv, THUMBS) == [[36, 26, False]], "没画好也先占着同样大的位置，补上时下面的字不挪"
    gate.set()
    spin(lambda: js(mv, THUMBS) == [[36, 26, True]])
    assert js(mv, "document.querySelector('.thumb').title") == "看原图（400×300）"
    assert all(t is not threading.main_thread() for _n, t in gate.drawn), "读图不占界面线程"


def test_each_lands_on_its_own_row_and_opens_its_own_picture(mv, tmp_path):
    start(mv)
    sizes = [(100 + 10 * i, 100) for i in range(6)]
    for i, (w, h) in enumerate(sizes):
        shot(mv, png(tmp_path, f"{i}.png", ("red", "blue")[i % 2], w, h))
    spin(lambda: js(mv, THUMBS) == [[36, 26, True]] * 6)
    middle = """(async () => { const out = []; for (const e of document.querySelectorAll('.thumb')) { await e.decode(); const c = document.createElement('canvas'); c.width = c.height = 1;
        const g = c.getContext('2d'); g.drawImage(e, 18, 13, 1, 1, 0, 0, 1, 1); const [r, , b] = g.getImageData(0, 0, 1, 1).data; out.push(r > b ? 'red' : 'blue'); } window.colors = out; })() && 1"""
    js(mv, middle)
    spin(lambda: js(mv, "window.colors ?? null") is not None)
    assert js(mv, "window.colors") == ["red", "blue"] * 3
    got = []
    mv.image_clicked.connect(lambda pm: got.append((pm.width(), pm.height())))
    try:
        js(mv, "document.querySelectorAll('.thumb').forEach(e => e.click()) ?? 1")
        spin(lambda: len(got) == 6)
    finally:
        mv.image_clicked.disconnect()
    assert got == sizes, "没画好的那会儿点也一样，认的是编号"


def test_the_last_ones_come_first(mv, tmp_path, gate):
    """打开时停在最后面：先看见的是最后几张。"""
    start(mv)
    for i in range(4):
        shot(mv, png(tmp_path, f"{i}.png"))
        spin(lambda: gate.drawn)                 # 第一张已经画着了
    gate.set()
    spin(lambda: len(gate.drawn) == 4)
    assert [n for n, _t in gate.drawn] == ["0.png", "3.png", "2.png", "1.png"]


def test_opening_again_does_not_draw_again(mv, tmp_path, gate):
    gate.set()
    path = png(tmp_path, "a.png")
    start(mv)
    shot(mv, path)
    spin(lambda: js(mv, THUMBS) == [[36, 26, True]])
    mv.clear()
    start(mv)
    shot(mv, path)
    assert js(mv, THUMBS) == [[36, 26, True]] and len(gate.drawn) == 1, "当场就有"
    png(tmp_path, "a.png", "red", 500, 300)                                      # 图换过了：不能拿旧的
    mv.clear()
    start(mv)
    shot(mv, path)
    spin(lambda: js(mv, THUMBS) == [[36, 26, True]])
    assert len(gate.drawn) == 2 and js(mv, "document.querySelector('.thumb').title") == "看原图（500×300）"


def test_switching_away_drops_what_is_waiting(mv, tmp_path, gate):
    start(mv)
    for i in range(5):
        shot(mv, png(tmp_path, f"{i}.png"))
    spin(lambda: gate.drawn)
    mv.clear()                                   # 换到别的会话
    start(mv)
    shot(mv, png(tmp_path, "new.png"))
    sent = []
    real = mv._send
    mv._send = lambda *op: (sent.append(op), real(*op))
    try:
        gate.set()
        spin(lambda: js(mv, THUMBS) == [[36, 26, True]])
    finally:
        del mv._send
    assert [n for n, _t in gate.drawn] == ["0.png", "new.png"], "排着没画的不画了"
    assert len([op for op in sent if op[0] == "toolThumb"]) == 1, "上一个会话正画着的那张不往这边补"


@pytest.mark.parametrize("what", ["没有这个文件", "不是图", "头是好的里面坏了"])
def test_a_picture_that_cannot_be_read_leaves_nothing(mv, tmp_path, what):
    path = png(tmp_path, "a.png")
    if what == "没有这个文件":
        os.remove(path)
    elif what == "不是图":
        open(path, "wb").write(b"nope")
    else:
        data = open(path, "rb").read()
        open(path, "wb").write(data[:40] + b"\x00" * 60)
    start(mv)
    shot(mv, path)
    spin(lambda: js(mv, THUMBS) == [])
    tool(mv, "read_file", "b.py", "1\n")
    shot(mv, path)
    assert js(mv, THUMBS) == [], "知道画不出来，第二次不再占位"


@pytest.mark.parametrize("fails", [lambda *_a: None, lambda *_a: 1 / 0])
def test_the_place_goes_away_when_drawing_fails(mv, tmp_path, monkeypatch, fails):
    """看文件头是好的，真画的时候才发现不行：占着的位置要拿掉，后面的照画。"""
    real = pictures.cover
    monkeypatch.setattr(pictures, "cover", lambda path, *a: fails() if "bad" in path else real(path, *a))
    start(mv)
    for name in ("a.png", "bad.png", "c.png"):
        shot(mv, png(tmp_path, name))
    spin(lambda: js(mv, THUMBS) == [[36, 26, True]] * 2)


def test_it_is_the_same_picture_as_the_qt_view(app, tmp_path):
    """裁哪一块、缩多大和 Qt 版一样（圆角和边框 Qt 版画在图上，网页版由样式画，所以比中间）。上红下蓝的图看得出裁得对不对。"""
    path = str(tmp_path / "a.png")
    src = QImage(983, 1287, QImage.Format.Format_RGB32)
    src.fill(QColor("blue"))
    from PySide6.QtGui import QPainter
    p = QPainter(src)
    p.fillRect(0, 0, 983, 350, QColor("red"))
    p.fillRect(600, 0, 383, 350, QColor("yellow"))
    p.end()
    src.save(path)
    qt = mv_tool_cards._render_thumb(path, 1.5)[0].toImage()
    web = pictures.cover(path, 54, 39)
    assert web.size == (qt.width(), qt.height()) == (54, 39)
    for x in range(6, 48, 3):
        for y in range(6, 33, 3):
            c = qt.pixelColor(x, y)
            assert max(abs(a - b) for a, b in zip((c.red(), c.green(), c.blue()), web.getpixel((x, y)))) < 90 or 25 < x < 40 or 17 < y < 23, (x, y)


def test_quitting_while_it_draws(tmp_path):
    """正画着的时候退出：等手上这张画完，不崩、不卡住。"""
    for i in range(12):
        png(tmp_path, f"{i}.png", w=2500, h=2000)
    code = ("import sys, glob; from PySide6.QtCore import QTimer; from PySide6.QtWidgets import QApplication\n"
            "app = QApplication(['x', '-platform', 'offscreen']); from src.ui import web_thumbs as t\n"
            "got = []; t.relay().made.connect(lambda n, s: got.append(n))\n"
            "[t.want(p, 1.5) for p in glob.glob(sys.argv[1] + '/*.png')]\n"
            "import time; t0 = time.monotonic(); QTimer.singleShot(30, app.quit); app.exec(); assert t._thread is None and len(got) < 12\n"
            "print(time.monotonic() - t0); sys.exit(0)")
    p = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")[-1500:]
    assert float(p.stdout.split()[-1]) < 10, "只算退出那一下，不算导入"


def test_markdown_is_ready_before_the_first_conversation(page, monkeypatch):
    """第一次排版要准备 0.1 秒：启动后空着的时候先备好。"""
    from src.ui import markdown_render, web_message_view
    monkeypatch.setattr(web_message_view, "_WARM_MS", 0)
    monkeypatch.setattr(markdown_render, "_md", None)
    page._warm = False
    page._got_ready()
    spin(lambda: markdown_render._md is not None)
    built = markdown_render._md
    page._got_ready()                            # 页面重新加载过：不用再来一遍
    spin(lambda: True)
    assert markdown_render._md is built and page._warm
