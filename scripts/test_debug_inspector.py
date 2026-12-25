"""「调试」（原 F12 独立窗口）和「后台」是对话区右边文件面板里的标签：和文件标签并存、关掉只是收起，标签上带还在跑几条。

F12 开关、记录怎么列在 test_web_debug.py，后台任务页在 test_web_background.py。
"""
import pytest

from src.ui.file_panel import BACKGROUND_KEY, DEBUG_KEY
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture()
def w(ui):
    ui.resize(1400, 860)
    yield ui
    ui.file_panel.close_all()
    ui.resize(1100, 760)


def _tabs(w):
    w.chat_area._flush()
    return {t["text"]: t for t in w.wire.ops("fileShell")[-1][1]["tabs"]}


def test_debug_and_background_tabs_coexist_with_files(w):
    w.file_panel.open_file("a.py", [])
    for _ in range(2):
        w._open_background_panel()
    w._toggle_debug_inspector()
    w._open_background_panel()
    assert list(_tabs(w)) == ["a.py", "后台", "调试"], "再开只是切过去"
    assert w.file_panel.is_tab_current(BACKGROUND_KEY) and not w.file_panel.is_tab_current(DEBUG_KEY)
    insp, commands = w._debug_inspector, w._background_panel
    w.file_panel.close_all()
    assert not commands.isVisible() and not commands._timer.isActive() and not insp.isVisible()
    w._toggle_debug_inspector()
    w._open_background_panel()
    assert (w._debug_inspector, w._background_panel) == (insp, commands), "常驻复用，不重建"


def test_background_tab_shows_running_count(w):
    w._open_background_panel()
    w.file_panel.set_tab_badge(BACKGROUND_KEY, 2)
    assert list(_tabs(w)) == ["后台 2"]
    w.file_panel.set_tab_badge(BACKGROUND_KEY, 0)
    assert list(_tabs(w)) == ["后台"]
    post(w, t="closeTab", key=_tabs(w)["后台"]["key"])
    w.file_panel.set_tab_badge(BACKGROUND_KEY, 3)
    assert _tabs(w) == {}, "关掉以后数变了也不冒出来"
