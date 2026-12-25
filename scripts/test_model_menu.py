"""输入框底栏的模型按钮（模型 + 思考强度一个菜单）：按钮上写什么、菜单里有哪些、选了做什么。

真窗口、假外壳；真点、真按数字键在 test_web_composer.py。模型清单用一份固定的 4 项：Claude Code（不用 Key）、一个缺 Key 的 deepseek、
一个本地 ollama（只能开关思考）、一个 Responses 模型（可选四档）。
"""
import pytest

from src import agent, models, session
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811

# 下标 → 名字 / 用途
CLAUDE_CODE = 0      # 不需要 Key，不支持思考
NO_KEY_DEEPSEEK = 1  # 缺 Key → 进「更多模型」
LOCAL_OLLAMA = 2     # 本地模型，不需要 Key，思考只有 关 / 开
RESPONSES = 3        # 四档：关 / 低 / 高 / 最高

MODELS = [
    ("Claude Code", "claude-code", "claude", False),
    ("deepseek-flash", "deepseek", "deepseek-flash", False),
    ("qwen3.5:latest", "ollama", "qwen3.5:latest", True),
    ("deepseek-v4.1-flash", "responses", "deepseek-flash", True),
]


@pytest.fixture()
def w(ui, monkeypatch):
    """固定模型清单；Responses 那条填好 key（其余缺 key 的走「更多模型」）。建 LLM 一律失败（_activate_llm 会吞掉并置空）。"""
    def _forbidden(*args, **kwargs):
        raise AssertionError("测试不许调用真实模型")
    monkeypatch.setattr(models, "MODEL_LIST", MODELS)
    monkeypatch.setattr(agent, "MODEL_LIST", MODELS)
    monkeypatch.setattr(models.config, "RESPONSES_API_KEY", "sk-test", raising=False)
    monkeypatch.setattr(agent, "_create_llm", _forbidden)
    monkeypatch.setattr(models, "_LLM_CACHE", {})
    yield ui
    monkeypatch.undo()
    session.get_active().is_generating = False
    ui._refresh_model_btn()


def _button(w, op="modelButton"):
    w.chat_area._flush()
    return w.wire.ops(op)[-1][1]


def _open(w, name="model"):
    """点开一个菜单，返回里面的行（分隔线不算）。"""
    post(w, t="askMenu", name=name)
    w.chat_area._flush()
    _op, which, _title, _note, items = w.wire.ops("openMenu")[-1]
    assert which == name
    return [i for i in items if i["key"]]


def _titles(items):
    return [i["title"] for i in items]


def _checked(items):
    return [i["title"] for i in items if i["checked"]]


def _press(w, items, number):
    """按数字键：网页报的是写着这个数字的那一行。"""
    post(w, t="pickMenu", key=next(i["key"] for i in items if i["number"] == number))


def _set_current(w, index, effort="high"):
    session.get_active().current_model_index = index
    session.get_active().reasoning_effort = effort
    w._refresh_model_btn()


def test_button_shows_model_and_effort_only_when_supported(w):
    _set_current(w, CLAUDE_CODE)
    assert _button(w) == "Claude Code", "不支持思考的只显示模型名"
    _set_current(w, RESPONSES, "high")
    assert _button(w) == "deepseek-v4.1-flash · 高"
    _set_current(w, LOCAL_OLLAMA, "low")
    assert _button(w) == "qwen3.5:latest · 开", "只能开关的模型按 开 / 关 显示"


def test_menu_lists_usable_models_with_numbers_and_a_check(w):
    _set_current(w, LOCAL_OLLAMA)
    items = _open(w)
    # 缺 Key 的 deepseek 不在主菜单里（它进「更多模型」）
    assert _titles(items) == ["Claude Code", "qwen3.5:latest", "deepseek-v4.1-flash", "思考强度", "更多模型"]
    assert [(i["number"], i["more"]) for i in items] == [(1, False), (2, False), (3, False), (0, True), (0, True)]
    assert _checked(items) == ["qwen3.5:latest"]


def test_number_key_picks_a_model(w):
    _set_current(w, CLAUDE_CODE)
    _press(w, _open(w), 3)
    assert session.get_active().current_model_index == RESPONSES
    assert session.get_active().model_user_choice is True, "亲手选的模型要记下来"
    assert _button(w) == "deepseek-v4.1-flash · 高"


def test_effort_submenu_lists_supported_levels_and_applies_the_choice(w):
    _set_current(w, RESPONSES, "low")
    items = _open(w, "effort")
    assert [(i["title"], i["number"]) for i in items] == [("关", 1), ("低", 2), ("高", 3), ("最高", 4)]
    assert _checked(items) == ["低"]
    _press(w, items, 4)
    assert session.get_active().reasoning_effort == "max"
    assert _button(w) == "deepseek-v4.1-flash · 最高"


def test_only_switchable_model_gets_off_and_on(w):
    _set_current(w, LOCAL_OLLAMA, "high")
    items = _open(w, "effort")
    assert _titles(items) == ["关", "开"]
    assert _checked(items) == ["开"]


def test_no_effort_item_for_a_model_without_thinking(w):
    _set_current(w, CLAUDE_CODE)
    assert "思考强度" not in _titles(_open(w)), "不支持思考就没有这一项"


def test_more_models_lists_the_ones_missing_keys_and_only_explains(w):
    _set_current(w, CLAUDE_CODE)
    more = next(i for i in _open(w) if i["title"] == "更多模型")
    post(w, t="pickMenu", key=more["key"])                    # 点「更多模型 ›」：换成下一层
    w.chat_area._flush()
    _op, which, _title, _note, items = w.wire.ops("openMenu")[-1]
    assert which == "more" and _titles(items) == ["deepseek-flash"]
    assert "deepseek_api_key" in items[0]["desc"]

    post(w, t="pickMenu", key=items[0]["key"])
    assert session.get_active().current_model_index == CLAUDE_CODE, "缺 Key 的模型不切换过去"
    assert "设置" in w.wire.told("toast")[-1]


def test_a_menu_item_works_once(w):
    """选过以后、或者又开了别的菜单：旧的那一行迟到的点击不算。"""
    _set_current(w, CLAUDE_CODE)
    items = _open(w)
    _press(w, items, 3)
    _press(w, items, 1)
    assert session.get_active().current_model_index == RESPONSES


def test_switching_while_generating_stops_the_run_first(w, monkeypatch):
    stops = []
    monkeypatch.setattr(w, "_force_stop_generation", lambda *a, **k: stops.append(session.get_active().current_model_index), raising=False)
    _set_current(w, CLAUDE_CODE)
    session.get_active().is_generating = True
    _press(w, _open(w), 3)
    assert stops == [CLAUDE_CODE], "生成中切模型先把这一轮停掉"
    assert session.get_active().current_model_index == RESPONSES


def test_switch_to_a_model_without_thinking_turns_effort_off(w):
    _set_current(w, RESPONSES, "max")
    w._choose_model(CLAUDE_CODE)
    assert session.get_active().reasoning_effort == "off"
    assert _button(w) == "Claude Code"


def test_button_follows_the_active_session(w):
    other = session.Session()
    other.current_model_index = LOCAL_OLLAMA
    other.reasoning_effort = "off"
    session.register(other)
    session.set_active(other)
    w._sync_header_from_session()
    assert _button(w) == "qwen3.5:latest · 关"
    assert other.model_user_choice is False, "切会话的同步不算用户亲手选模型"
