"""看视频（src/video_frames.py + electron/frames.ts）。three_colors.webm：红、绿、蓝各一秒，浏览器录的（文件里没写总长）。"""
import io
import os
import shutil
import sys

import pytest

from src import electron_app, headless, pdf_web, state
from src import tools_image as T
from src import video_frames as V

CLIP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_fixtures", "three_colors.webm")
real = pytest.mark.skipif(sys.platform != "win32" or not electron_app.usable(), reason="没有能用的 Electron")


@pytest.mark.parametrize("text, want", [("", (0, 0)), ("0:05-0:20", (5, 20)), ("5-7.5", (5, 7.5)), ("1:02:03～1:02:04", (3723, 3724)), ("0：05-", (5, 0)), ("7", (6, 8)), ("0", (0, 1))])
def test_which_part(text, want):
    assert V.span(text) == want


@pytest.mark.parametrize("text", ["五秒", "0:20-0:05", "1:2:3:4", "-5", "a-b"])
def test_parts_that_make_no_sense(text):
    assert [V.clock(t) for t in (0, 59.94, 59.97, 125.25)] == ["0:00.0", "0:59.9", "1:00.0", "2:05.2"]
    with pytest.raises(V.FrameError):
        V.span(text)


@pytest.fixture(scope="module")
def electron():
    yield
    electron_app.stop()


def sheet(*args):
    """像平时一样在工作线程里叫，这边转着界面线程的活。"""
    return headless.run_in_worker(lambda: V.sheet(*args))


def colors(jpeg, across, count):
    """每一格中间是什么颜色。"""
    from PIL import Image
    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    down = -(-count // across)
    w, h = im.width // across, im.height // down
    return ["RGB"[max(range(3), key=im.getpixel((i % across * w + w // 2, i // across * h + h // 2)).__getitem__)] for i in range(count)]


@real
def test_a_whole_clip(electron):
    jpeg, said = sheet(CLIP)
    seen = colors(jpeg, 3, 12)
    assert "".join(seen) == "".join(sorted(seen, key="RGB".index)) and set(seen) == set("RGB"), "按时间排，三种颜色都看得到"
    assert "12 帧" in said and "320×180" in said and "0:03" in said.split("，")[0] or "0:02.9" in said
    if shots := os.environ.get("LINGXI_SHOTS"):
        with open(os.path.join(shots, "frames.jpg"), "wb") as f:
            f.write(jpeg)


@real
def test_one_part_of_it(electron):
    jpeg, said = sheet(CLIP, "0:01.2-0:01.8")
    assert set(colors(jpeg, 3, said and int(said.split("均匀抽的 ")[1].split(" 帧")[0]))) == {"G"} and "从 0:01.2 到 0:01.8" in said


@real
def test_what_cannot_be_shown(electron, tmp_path):
    with pytest.raises(V.FrameError, match="没有要看的那一段"):
        sheet(CLIP, "0:50-0:55")
    bad = tmp_path / "名字 带空格#%.mp4"
    bad.write_bytes(b"not a video" * 50)
    with pytest.raises(V.FrameError, match="编码放不出来"):
        sheet(str(bad))
    good = tmp_path / "录屏 1#50%.webm"
    shutil.copy(CLIP, good)
    assert len(sheet(str(good))[0]) > 1000, "文件名里有特殊字符也行"


def test_through_the_tool(monkeypatch, tmp_path):
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    asked = []
    monkeypatch.setattr(electron_app, "frames", lambda *a: asked.append(a[:4]) or {"jpeg": b"jpg", "times": [1.0, 2.5], "duration": 65.0, "width": 10, "height": 20})
    monkeypatch.setattr(pdf_web, "outside", None)
    monkeypatch.setattr(T, "show_picture", lambda data, ext, name, question, note="", full="": (data, ext, name, question, note))
    data, ext, name, question, note = T.read_image.func(str(clip), "", "0:01-0:03")
    assert (data, ext, name) == (b"jpg", ".jpg", "a.mp4") and "和前一格比变了什么" in question and "一共 1:05.0" in note and "从 0:01.0 到 0:02.5" in note
    assert asked == [(str(clip), 1.0, 3.0, V.COUNT)]
    monkeypatch.setattr(electron_app, "frames", lambda *a: {"error": "没有 Electron"})
    assert T.read_image.func(str(clip)) == "看视频失败: 没有 Electron"
    monkeypatch.setattr(electron_app, "frames", lambda *a: None)
    assert "停止" in T.read_image.func(str(clip)) and "写不对" in T.read_image.func(str(clip), "", "五秒")


@real
def test_too_flat_to_show(electron, tmp_path, monkeypatch):
    """4000×2 这种拼出来一格是 0 高，以前交出一张 0 字节的「图」。"""
    monkeypatch.setattr(V, "WIDE", 2)
    with pytest.raises(V.FrameError, match="拼不成图|没有画面"):
        got = sheet(CLIP)
        assert got[0], "交出了一张空的图"


def test_a_part_of_a_video_is_not_a_page():
    from src.streaming import describe_tool_call
    assert describe_tool_call("read_image", {"path": "a.mp4", "pages": "0:05-0:20"})[1] == "a.mp4 0:05-0:20" and describe_tool_call("read_image", {"path": "a.pdf", "pages": "2"})[1] == "a.pdf 第 2 页"


def test_the_window_is_asked_when_there_is_one(monkeypatch):
    class Printer:
        def frames(self, *a):
            return {"error": "窗口那头"}
    monkeypatch.setattr(pdf_web, "outside", Printer())
    monkeypatch.setattr(electron_app, "frames", lambda *a: pytest.fail("开着窗口就不另起一个"))
    monkeypatch.setattr(state, "stop_flag", False)
    with pytest.raises(V.FrameError, match="窗口那头"):
        V.sheet(CLIP)
