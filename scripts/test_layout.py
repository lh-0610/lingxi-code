"""窗口里哪块在哪（src/control/layout.py）：几种典型的窗口大小各是多少写死在这里。

2026-12-25 之前是和真的 Qt 窗口逐个大小比的，一个像素不差；下面这张表是那时候算出来的。谁让位、各多宽的规矩在 test_panel_rules.py，
外壳里的窗口照着它摆在 test_shell_window.py。"""
import itertools

import pytest

from src.control import layout
from src.control import panels as rules
from src.control.panels import RightPanels


def place(width, *, side=True, opened=True, overlay=False, task=360, tab=False, wanted=460, expanded=False):
    """返回 (摆法, 任务面板停靠着没有)。"""
    p = RightPanels()
    p.task_open, p.overlay_open, p.file_wanted, p.expanded = opened, overlay, wanted, expanded
    return layout.place(p, layout.Window(width, 800, side=side, task=task, file_kept=tab)), p.docked


# 窗口多宽、各块的开关 → 对话区多宽, 文件面板 (多宽, 离右边多远), 任务面板 (多宽, 是不是浮层)。
# 夹着每条规矩的分界：对话区至少 592，侧栏 260，文件面板 320～680，任务面板 300～560
@pytest.mark.parametrize("width, how, chat, file, task", [
    (1100, {}, 840, None, None),                                                    # 停靠不下、又没点开浮层
    (1212, {}, 592, None, (360, False)),                                            # 刚好放得下
    (1211, {}, 951, None, None),                                                    # 差一个像素
    (1211, {"overlay": True}, 951, None, (360, True)),                              # 浮层盖着，不占地方
    (1440, {}, 820, None, (360, False)),
    (1440, {"opened": False}, 1180, None, None),
    (1440, {"side": False}, 1080, None, (360, False)),
    (1440, {"tab": True}, 720, (460, 0), None),                                     # 看着文件：任务面板先让位
    (1440, {"tab": True, "overlay": True}, 720, (460, 0), (360, True)),
    (1531, {"tab": True}, 811, (460, 0), None),
    (1532, {"tab": True}, 592, (320, 360), (360, False)),                           # 三栏都在，文件面板压到最窄
    (1700, {"tab": True}, 620, (460, 360), (360, False)),
    (1920, {"tab": True}, 840, (460, 360), (360, False)),
    (1920, {"tab": True, "task": 560, "wanted": 680}, 592, (508, 560), (560, False)),
    (2560, {"tab": True, "task": 560, "wanted": 680}, 1060, (680, 560), (560, False)),
    (1171, {"tab": True, "opened": False}, 911, None, None),                        # 文件面板也放不下：先藏起来
    (1172, {"tab": True, "opened": False}, 592, (320, 0), None),
    (1100, {"tab": True, "opened": False, "side": False, "wanted": 680}, 592, (508, 0), None),
    (900, {"tab": True, "overlay": True}, 640, None, (360, True)),
    (700, {"overlay": True, "task": 560}, 440, None, (320, True)),                  # 浮层再宽，左边也露出 120
    (640, {"tab": True, "overlay": True, "side": False}, 640, None, (360, True)),
])
def test_where_everything_is(width, how, chat, file, task):
    got, docked = place(width, **how)
    left = 260 if how.get("side", True) else 0
    right = sum(p[0] for p in (file, task and not task[1] and task) if p)
    assert got == {"chat": {"left": left, "top": 56, "right": right, "bottom": 31}, "shown": True, "side": left,
                   "file": file and {"width": file[0], "right": file[1]}, "task": task and {"width": task[0], "over": task[1]}}
    assert width - left - right == chat
    assert docked is (task is not None and not task[1]) or task is None


def test_the_enlarged_browser():
    for width in (1300, 1920):
        got, _docked = place(width, tab=True, expanded=True)
        assert got["file"]["width"] == 0 and got["shown"] is False and got["chat"]["left"] == 260
    assert place(1300, expanded=True)[0]["shown"] is True, "没有标签就没有放大这回事"
    narrow, _docked = place(900, tab=True, expanded=True)
    assert narrow["file"]["width"] == 0 and narrow["shown"] is False, "放大着的时候窗口再窄也铺满，不会两块都没了"


def test_the_chat_always_keeps_its_room():
    """停靠着的两块加起来也不会把对话区挤到放不下顶栏。"""
    for width, side, task, wanted, tab, opened in itertools.product(range(860, 2600, 7), [True, False], [300, 420, 560], [320, 680], [True, False], [True, False]):
        got, _docked = place(width, side=side, task=task, wanted=wanted, tab=tab, opened=opened)
        left, right = got["chat"]["left"], got["chat"]["right"]
        assert width - left - right >= rules.MIN_CHAT, (width, side, task, wanted, tab, opened)
