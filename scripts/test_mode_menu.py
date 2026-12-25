"""输入框底栏的模式按钮和菜单：五种模式、当前的打勾、跳过权限确认先问而且从不记住。

真窗口、假外壳；真点、真按数字键在 test_web_composer.py。
"""
import pytest

from src import permission_modes as pm
from src import session
from test_model_menu import _button, _checked, _open, _press
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture()
def w(ui):
    pm.apply(session.get_active(), "manual")
    ui._refresh_mode_btn()
    yield ui
    pm.apply(session.get_active(), "manual")
    ui._refresh_mode_btn()


def _mode(w):
    return _button(w, "modeButton")


def test_menu_lists_five_modes_with_numbers_and_a_check(w):
    assert _mode(w) == "手动"
    pm.apply(session.get_active(), "auto")
    items = _open(w, "mode")
    assert [(i["title"], i["number"]) for i in items] == [("自动", 1), ("手动", 2), ("接受编辑", 3), ("计划", 4), ("跳过权限确认", 5)]
    assert _checked(items) == ["自动"]


def test_number_key_picks_a_mode(w):
    _press(w, _open(w, "mode"), 3)
    assert pm.current(session.get_active()) == "accept_edits"
    assert _mode(w) == "接受编辑"


def test_plan_is_still_plan_mode(w):
    w._choose_mode("plan")
    assert session.get_active().agent_mode == "plan" and _mode(w) == "计划"
    w._choose_mode("manual")
    assert session.get_active().agent_mode == "act"


def test_bypass_asks_first_and_is_never_remembered(w, monkeypatch):
    from src.prefs import _load_ui_prefs, inherited_permission_mode
    w._choose_mode("auto")
    monkeypatch.setattr(w, "_confirm_bypass_mode", lambda: False, raising=False)
    _press(w, _open(w, "mode"), 5)
    assert pm.current(session.get_active()) == "auto", "取消就不切"

    monkeypatch.setattr(w, "_confirm_bypass_mode", lambda: True, raising=False)
    _press(w, _open(w, "mode"), 5)
    assert pm.current(session.get_active()) == "bypass" and _mode(w) == "跳过权限确认"
    w.chat_area._flush()
    assert w.wire.ops("modeButton")[-1][3] is True, "警示色：一眼看得出现在什么都不问"
    assert _load_ui_prefs().get("permission_mode") == "auto", "默认还是上次的非跳过模式"
    assert inherited_permission_mode(session.get_active()) == "auto", "新会话不继承跳过"


def test_the_question_before_bypass_defaults_to_no(w):
    """真的弹出来问：回车等于取消（点「仍要切换」才切在 test_shell_popups.py）。"""
    from src.loop import Timer
    w._choose_mode("manual")
    seen = []

    def answer():
        popup = w.web_popups.desk.top
        seen.append((popup.view["title"], popup.view["focus"]))
        post(w, t="popupEnter", id=popup.id, on=popup.view["focus"], text="")
        w.web_popups.desk.release_all()
    Timer.singleShot(0, answer)
    w._choose_mode("bypass")
    assert seen and seen[0][0] == "跳过权限确认？"
    assert pm.current(session.get_active()) == "manual"


def test_button_follows_the_active_session(w):
    other = session.Session()
    pm.apply(other, "accept_edits")
    session.register(other)
    session.set_active(other)
    w._sync_header_from_session()
    assert _mode(w) == "接受编辑"
