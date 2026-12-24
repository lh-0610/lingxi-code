"""图片（src/pictures.py）：不碰 Qt，读不了的不抛，怪格式也缩得了。"""
import base64
import io
import subprocess
import sys

import pytest
from PIL import Image

from src import pictures


def png(w, h, color="red", mode="RGB", kind="PNG"):
    out = io.BytesIO()
    Image.new(mode, (w, h), color).save(out, kind)
    return out.getvalue()


def opened(url):
    head, _, body = url.partition(",")
    return head, Image.open(io.BytesIO(base64.b64decode(body)))


@pytest.mark.parametrize("bad", [b"", b"nope", "C:/没有/这个.png", None, 5, png(9, 9)[:40]])
def test_what_is_not_a_picture(bad, tmp_path):
    assert pictures.cover(bad, 5, 5) is None and pictures.shrink(bad, 5) is None and pictures.url(None) == "" and pictures.as_it_is(bad, 9, 9) == ""
    if bad != png(9, 9)[:40]:
        assert pictures.size(bad) is None


@pytest.mark.parametrize("mode,color", [("L", 128), ("P", 3), ("LA", (128, 60)), ("CMYK", (0, 99, 99, 0)), ("1", 1), ("I;16", 900)])
def test_odd_kinds_of_pictures(mode, color):
    image = Image.new(mode, (400, 200), color)
    for made in (pictures.cover(image, 36, 26), pictures.shrink(image, 40)):
        assert made.mode in ("RGB", "RGBA") and pictures.url(made).startswith("data:image/png;base64,") and pictures.url(made, small=True).startswith("data:image/")


def test_what_is_see_through_stays_so():
    made = pictures.shrink(png(400, 200, (255, 0, 0, 90), "RGBA"), 40)
    head, back = opened(pictures.url(made, small=True))
    assert head == "data:image/png;base64" and back.getpixel((3, 3))[3] == 90
    assert opened(pictures.url(pictures.shrink(png(400, 200), 40), small=True))[0] == "data:image/jpeg;base64"


def test_sizes():
    assert pictures.size(png(33, 44)) == (33, 44)
    assert pictures.shrink(png(400, 200), 40).size == (40, 20) and pictures.shrink(png(400, 200), 40, 30).size == (40, 30)
    assert pictures.shrink(png(30, 20), 40).size == (30, 20), "不放大"
    assert pictures.shrink(png(4000, 1), 40).size == (40, 1), "再扁也有一个像素高"
    for w, h in ((983, 1287), (3000, 20), (5, 900)):
        assert pictures.cover(png(w, h), 54, 39).size == (54, 39)


def test_a_small_png_is_not_repacked(tmp_path):
    path = tmp_path / "a.png"
    path.write_bytes(png(30, 20))
    assert base64.b64decode(pictures.as_it_is(str(path), 30, 20).partition(",")[2]) == path.read_bytes()
    assert pictures.as_it_is(str(path), 29, 20) == "" and pictures.as_it_is(path.read_bytes(), 99, 99) == ""
    (tmp_path / "b.png").write_bytes(png(30, 20, kind="JPEG"))
    assert pictures.as_it_is(str(tmp_path / "b.png"), 99, 99) == "", "扩展名是 png，其实不是"


def test_the_file_is_let_go(tmp_path):
    path = tmp_path / "a.png"
    path.write_bytes(png(300, 200))
    pictures.size(str(path)), pictures.cover(str(path), 5, 5), pictures.shrink(str(path), 5), pictures.as_it_is(str(path), 900, 900)
    path.unlink()


def test_no_qt():
    done = subprocess.run([sys.executable, "-c", "import sys\nfrom src import pictures\nprint(any(m.startswith('PySide6') for m in sys.modules))"], stdin=subprocess.DEVNULL, capture_output=True,
                          cwd=__file__.rsplit("scripts", 1)[0])
    assert done.stdout.strip() == b"False", done.stderr[-300:]
