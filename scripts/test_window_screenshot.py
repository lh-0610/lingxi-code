"""看桌面窗口（src/tools_window.py、win_windows.py）。

用自己的小窗口试（quiet_window.py）：在所有屏幕之外、不抢焦点。用例只看自己造的窗口，绝不去拍用户桌面上的。"""
import base64
import io
import os
import subprocess
import sys
import time
import uuid

import pytest

import src.tools as tools
from src import background, permission_modes as pm, run_records, session, state, streaming
from src import tools_window as T
from src import win_windows as V
from src.tool_images import WithImages
from src.tools_exec import _run_command
from test_tools_fs import _no_real_models, workspace  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只在 Windows 上")
HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quiet_window.py")


class UI:
    def __init__(self, allow=True):
        self.allow, self.seen = allow, []

    def show_message(self, *a, **k):
        pass

    def confirm_command(self, text, kind="command", **_k):
        self.seen.append((kind, text))
        return (self.allow, "" if self.allow else "别看") if kind == pm.KIND_SCREEN else (True, "")


@pytest.fixture(autouse=True)
def ui(workspace, monkeypatch):  # noqa: F811
    from src import tool_images
    monkeypatch.setattr(tool_images, "model_sees_images", lambda *a, **k: True)
    state.ui_ref = UI()
    yield state.ui_ref
    background.stop_all(5)
    state.ui_ref = None


@pytest.fixture
def name():
    return f"灵犀测试窗口 {uuid.uuid4().hex[:8]}"


@pytest.fixture
def foreign():
    """不是这个会话起的程序。"""
    started = []

    def start(title, *more):
        proc = subprocess.Popen([sys.executable, HELPER, title, *more], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        started.append(proc)
        assert proc.stdout.readline().strip() == "ready"
        return proc
    yield start
    for proc in started:
        proc.kill()
        proc.wait(10)


def ours(title, *more):
    out = _run_command(subprocess.list2cmdline([sys.executable, HELPER, title, *more]), None, True)
    bg_id = out.split("[")[1].split("]")[0]
    end = time.monotonic() + 15
    while "ready" not in "".join(background.get_snapshot(bg_id)["output_tail"]):
        assert time.monotonic() < end
        time.sleep(.05)
    return bg_id


def look(title="", **more):
    return T.window_screenshot.invoke({"title": title, **more})


def picture(got):
    from PIL import Image
    assert isinstance(got, WithImages), got
    ((mime, data),) = got.images
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")


@pytest.mark.parametrize("kind", [[], ["aware"]], ids=["不认缩放的老程序", "认缩放的"])
def test_our_own_program_is_seen_without_asking(ui, name, kind):
    """不认缩放的程序在 150% 的屏幕上，按放大后的大小拍是一片黑。"""
    ours(name, *kind)
    got = look()
    im = picture(got)
    assert im.size == (400, 200) and im.getpixel((200, 50)) == (255, 0, 0) and im.getpixel((200, 150)) == (0, 0, 255) and im.getpixel((5, 5)) == (0, 255, 0), "方向和颜色都对"
    assert name in str(got) and "这个会话起的" in str(got) and not [k for k, _t in ui.seen if k == pm.KIND_SCREEN]


def test_somebody_elses_window_is_asked_every_time(ui, name, foreign):
    foreign(name)
    assert picture(look(name[2:])).size == (400, 200)
    look(name)
    asked = [t for k, t in ui.seen if k == pm.KIND_SCREEN]
    assert len(asked) == 2 and name in asked[0] and "python" in asked[0].lower() and "整个交给模型" in asked[0]
    ui.allow = False
    out = look(name)
    assert isinstance(out, str) and not isinstance(out, WithImages) and "不允许看" in out and "别看" in out


@pytest.mark.parametrize("mode, allowed", [("manual", False), ("accept_edits", False), ("auto", False), ("bypass", True)])
def test_never_remembered(workspace, mode, allowed):  # noqa: F811
    sess = session.current_session()
    pm.apply(sess, mode)
    got = pm.check_command(sess, "x", kind=pm.KIND_SCREEN)
    assert got.allowed == allowed and got.remember_key == ""


def test_other_titles_are_never_told(ui, name, foreign, monkeypatch):
    """标题里就有聊天对象、文件名：对上好几个时只说几个。"""
    foreign(name + " 甲")
    foreign(name + " 乙")
    out = look(name)
    assert "有 2 个" in out and "甲" not in out and "乙" not in out and not ui.seen
    assert "没有标题里带" in look(uuid.uuid4().hex) and "写长一点" in look("a")
    foreign(name)
    assert picture(look(name)).size == (400, 200), "一字不差的那个优先"
    monkeypatch.setattr(state, "headless_auto_approve", False)
    state.ui_ref = None
    assert "没有确认界面" in look(name + " 甲")
    monkeypatch.setattr(session.current_session(), "is_subagent", True, raising=False)
    assert "子 Agent" in look(name + " 甲")


def test_several_windows_of_our_own(ui, name):
    ours(name + " 甲")
    ours(name + " 乙")
    out = look()
    assert "2 个窗口" in out and "甲" in out and "乙" in out and "甲" in str(look(name + " 甲"))


def test_nothing_to_see_yet(ui):
    out = look()
    assert "现在没有窗口" in out and not ui.seen


def test_minimised_and_hung(ui, name):
    bg_id = ours(name, "min")
    assert "最小化了" in look()
    background.stop(bg_id)
    ours(name + " 卡", "hang")
    begin = time.monotonic()
    out = look()
    assert isinstance(out, str) and time.monotonic() - begin < 15, "卡住的程序不能把灵犀也卡住"


def test_one_colour_is_pointed_out(monkeypatch):
    from PIL import Image
    assert "一整片同样的颜色" in str(T._show(V.Window(1, "x", 1, False), Image.new("RGB", (50, 50), "black"), "", False))
    big = T._show(V.Window(1, "x", 1, False), Image.effect_noise((4000, 1000), 50).convert("RGB"), "", True)
    assert max(picture(big).size) == T.LONG_EDGE and "4000×1000" in str(big) and "这个会话起的" not in str(big)


def test_a_reused_number_is_not_family(monkeypatch):
    """1234 早就退了，它起过的程序还在；新的 1234 是我们的：不能把那个程序当成自己人。"""
    from src import win_tree
    births = {100: 50, 200: 60, 300: 10, 400: 70}

    class Kernel:
        def OpenProcess(self, access, inherit, pid):
            return pid

        def CloseHandle(self, handle):
            pass
    monkeypatch.setattr(win_tree, "_kernel", Kernel)
    monkeypatch.setattr(win_tree, "_table", lambda k: [(100, 1), (200, 100), (300, 100), (400, 200)])
    monkeypatch.setattr(win_tree, "_born", lambda k, handle: births.get(handle, 0))
    assert V.family([100]) == {100, 200, 400} and V.family([999]) == set()


def test_how_it_is_listed():
    assert "window_screenshot" not in streaming.PLAN_MODE_READONLY_TOOLS and not run_records.needs_record("window_screenshot") and "window_screenshot" in tools.TOOL_DISPLAY_NAMES and "记事本" in str(streaming.describe_tool_call("window_screenshot", {"title": "记事本"}))
