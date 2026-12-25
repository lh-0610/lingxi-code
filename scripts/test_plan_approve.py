"""「方案好了」卡（propose_plan）：工具本身、交给模型的话、工具行摘要、Plan 放行，以及卡片在真窗口里的交互（按键归谁在 Cards.test.tsx）。"""
import threading

import pytest

from card_helpers import buttons, drawn, press, write
from fake_shell import one_window, post, ready, spin
from src import config, permission_modes as pm, session, state
from src import tools_ask
from src.loop import loop as thread
from src.tools_ask import default_exec_mode, plan_result_text, plan_summary_from_result

PLAN = "1. 新建 `src/ratelimit.py`\n2. 改 `src/api/login.py`"


class _FakeUI:
    def __init__(self, holder):
        self.holder = holder
        self.asked = []

    def propose_plan(self, title, plan, mode):
        self.asked.append((title, plan, mode))
        return self.holder


@pytest.fixture
def plan_mode(monkeypatch):
    sess = session.Session()
    sess.agent_mode = "plan"
    sess.permission_mode = "accept_edits"
    monkeypatch.setattr(session, "current_session", lambda: sess)
    monkeypatch.setattr(state, "agent_mode", "plan", raising=False)
    return sess


def _invoke(**kw):
    args = {"title": "登录接口加限流", "plan": PLAN, **kw}
    return tools_ask.propose_plan.invoke(args)


# ── 工具 ──

def test_approval_tells_the_model_which_mode_it_runs_in(plan_mode, monkeypatch):
    ui = _FakeUI({"decision": "approve", "mode": "auto"})
    monkeypatch.setattr(state, "ui_ref", ui)
    out = _invoke()
    assert out.startswith("用户批准了方案，已切到 Act（自动）模式")
    assert ui.asked == [("登录接口加限流", PLAN, "accept_edits")]    # 默认是进 Plan 之前的模式


def test_revise_passes_the_feedback(plan_mode, monkeypatch):
    monkeypatch.setattr(state, "ui_ref", _FakeUI({"decision": "revise", "feedback": " 别动 config "}))
    out = _invoke()
    assert out.startswith("用户要改方案：别动 config\n") and "propose_plan" in out


def test_cancel_says_stop(plan_mode, monkeypatch):
    monkeypatch.setattr(state, "ui_ref", _FakeUI({"decision": "cancel"}))
    assert _invoke().startswith("用户先不做这个方案")


def test_stopped_has_no_decision(plan_mode, monkeypatch):
    monkeypatch.setattr(state, "ui_ref", _FakeUI({}))
    assert _invoke() == "没等到回答：用户停止了这一轮。"


def test_in_act_mode_no_card(plan_mode, monkeypatch):
    ui = _FakeUI({"decision": "approve", "mode": "manual"})
    monkeypatch.setattr(state, "ui_ref", ui)
    monkeypatch.setattr(state, "agent_mode", "act", raising=False)
    assert _invoke().startswith("现在已经是 Act 模式") and ui.asked == []


@pytest.mark.parametrize("kw,needle", [
    ({"title": " "}, "title 和 plan 都要给"),
    ({"plan": ""}, "title 和 plan 都要给"),
    ({"plan": "x" * (tools_ask.PLAN_MAX_CHARS + 1)}, "方案太长"),
])
def test_bad_arguments_never_reach_the_card(plan_mode, monkeypatch, kw, needle):
    ui = _FakeUI({"decision": "approve"})
    monkeypatch.setattr(state, "ui_ref", ui)
    assert needle in _invoke(**kw) and ui.asked == []


@pytest.mark.parametrize("where", ["remote", "subagent", "no_ui"])
def test_without_a_card_the_user_switches_by_hand(plan_mode, monkeypatch, where):
    ui = _FakeUI({"decision": "approve"})
    monkeypatch.setattr(state, "ui_ref", object() if where == "no_ui" else ui)
    plan_mode.remote_session = where == "remote"
    plan_mode.is_subagent = where == "subagent"
    out = _invoke()
    assert out.startswith("没法弹批准卡") and "切到 Act" in out and ui.asked == []


def test_long_title_is_cut(plan_mode, monkeypatch):
    ui = _FakeUI({"decision": "cancel"})
    monkeypatch.setattr(state, "ui_ref", ui)
    _invoke(title="一" * 40)
    assert ui.asked[0][0] == "一" * tools_ask.PLAN_TITLE_CHARS


@pytest.mark.parametrize("mode,expect", [
    ("manual", "manual"), ("accept_edits", "accept_edits"), ("auto", "auto"),
    ("bypass", "manual"), ("nonsense", "manual"),
])
def test_default_exec_mode(mode, expect):
    s = session.Session()
    s.permission_mode = mode
    assert default_exec_mode(s) == expect


@pytest.mark.parametrize("result,expect", [
    (plan_result_text("approve", "接受编辑"), "登录接口加限流 → 批准，用「接受编辑」执行"),
    (plan_result_text("revise", feedback="别动 config"), "登录接口加限流 → 要改：别动 config"),
    (plan_result_text("cancel"), "登录接口加限流 → 先不做"),
    ("没等到回答：用户停止了这一轮。", ""),
    ("现在已经是 Act 模式，不用批准，直接按方案做。", ""),
])
def test_row_summary(result, expect):
    assert plan_summary_from_result({"title": "登录接口加限流"}, result) == expect


def test_plan_mode_lets_it_run_and_the_row_shows_the_answer(plan_mode, monkeypatch, isolated_memory):
    from src import streaming
    from src.subagent import HeadlessUI

    class RowUI(HeadlessUI):
        def __init__(self):
            super().__init__()
            self.rows = []

        def show_message(self, text, tag="ai_msg"):
            self.rows.append((tag, text))

    assert "propose_plan" in streaming.PLAN_MODE_READONLY_TOOLS
    monkeypatch.setattr(state, "ui_ref", _FakeUI({"decision": "approve", "mode": "manual"}))
    ui = RowUI()
    streaming._execute_tool({"name": "propose_plan", "args": {"title": "限流", "plan": PLAN}, "id": "c1"}, ui)
    details = [t.strip() for tag, t in ui.rows if tag == "tool_detail"]
    assert details == ["限流", "限流 → 批准，用「手动」执行"]


def test_no_side_effect_record():
    from src import run_records
    assert "propose_plan" in run_records.SIDE_EFFECT_FREE_TOOLS


def test_prompt_tells_plan_mode_to_propose(plan_mode):
    from src import roles
    text = roles.get_volatile_context()
    assert "当前是 Plan" in text and "propose_plan" in text and "提醒他切到 Act 模式" not in text


# ── 真窗口里的卡片 ──

@pytest.fixture
def card(monkeypatch, isolated_memory):
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    with one_window() as ui:
        ready(ui)
        ui.notified = []
        monkeypatch.setattr(ui, "_desktop_notify", lambda s, k, d="": ui.notified.append((s, k, d)))
        sess = session.get_active()
        sess.agent_mode = "plan"
        sess.permission_mode = "manual"
        yield ui, sess
        ui._release_pending_plan()
        sess.agent_mode = "act"
        sess.stop_flag = False


def _open(ui, sess=None, mode="manual"):
    holder, done = {"_session": sess or session.get_active()}, threading.Event()
    ui._on_plan_request({"title": "限流", "plan": PLAN, "mode": mode}, holder, done)
    return holder, done


def _pick_mode(ui, mode):
    post(ui, t="planMode", id=ui._cards.open["plan"].id, mode=mode)


def test_card_shows_the_plan_and_the_default_mode(card):
    ui, sess = card
    _open(ui, mode="accept_edits")
    view = drawn(ui, "plan")
    assert "src/ratelimit.py" in view["plan"] and "限流" in view["plan"]
    assert [m["key"] for m in view["modes"] if m["on"]] == ["accept_edits"]
    assert view["modeDesc"] == pm.describe("accept_edits")
    assert ui.notified and ui.notified[0][1] == "confirm"


def test_enter_approves_and_switches_this_session_to_act(card):
    ui, sess = card
    holder, done = _open(ui)
    _pick_mode(ui, "auto")
    press(ui, "plan", "enter")
    assert done.is_set() and holder["decision"] == "approve" and holder["mode"] == "auto"
    assert pm.current(sess) == "auto" and sess.agent_mode == "act"
    assert drawn(ui, "plan") is None
    assert sess.stop_flag is False


def test_revise_needs_feedback_and_keeps_plan_mode(card):
    ui, sess = card
    holder, done = _open(ui)
    assert "revise" not in buttons(ui, "plan")
    press(ui, "plan", "revise")
    ui._resolve_plan("revise")                        # 没写意见：什么都不做
    assert not done.is_set()
    write(ui, "plan", "use env vars")
    assert "revise" in buttons(ui, "plan") and "按意见改方案" in drawn(ui, "plan")["hint"]
    press(ui, "plan", "enter")                        # 写了意见，Enter 就是按意见改
    assert holder == {"_session": sess, "decision": "revise", "feedback": "use env vars"}
    assert sess.agent_mode == "plan"


def test_cancelling_stops_the_turn(card):
    ui, sess = card
    holder, done = _open(ui)
    press(ui, "plan", "cancel")
    assert holder["decision"] == "cancel" and sess.stop_flag is True and sess.agent_mode == "plan"


def test_stop_releases_without_a_decision(card):
    ui, sess = card
    holder, done = _open(ui)
    ui._release_pending_plan()
    assert done.is_set() and "decision" not in holder and sess.agent_mode == "plan"


def test_new_request_releases_the_old_one(card):
    ui, sess = card
    old_holder, old_done = _open(ui)
    new_holder, new_done = _open(ui)
    assert old_done.is_set() and "decision" not in old_holder and ui._plan_holder is new_holder


def test_background_session_parks_and_shows_when_switched_to(card):
    from langchain_core.messages import HumanMessage, SystemMessage
    from src import memory
    ui, home = card
    bg = session.Session()
    bg.agent_mode = "plan"
    bg.chat_history = [SystemMessage(content="t"), HumanMessage(content="q")]
    session.register(bg)
    memory.save_session(session=bg)
    holder, done = _open(ui, sess=bg)
    assert bg.pending_confirm[0] == "plan" and drawn(ui, "plan") is None
    try:
        ui._switch_to_session(bg, bg.key)
        assert drawn(ui, "plan") and ui._plan_holder is holder
        ui._resolve_plan("approve")
        assert bg.agent_mode == "act" and home.agent_mode == "plan"     # 切的是发方案的那个会话
    finally:
        session.set_active(home)
        session.drop(bg.key)


def test_approval_switches_the_session_that_proposed_not_the_one_on_screen(card):
    """A 出了方案，你去看 B：卡停靠回 A，不留在 B 的界面上；回来点「按这个做」切的是 A。"""
    ui, home = card
    other = session.Session()
    other.agent_mode = "plan"
    holder, done = _open(ui, sess=home)
    session.register(other)
    session.set_active(other)
    try:
        assert ui._plan_done is None and home.pending_confirm[0] == "plan" and not done.is_set()
        session.set_active(home)
        thread.spin_once()
        ui._resolve_plan("approve")
        assert done.is_set() and home.agent_mode == "act" and other.agent_mode == "plan"
    finally:
        session.set_active(home)
        session.drop(other.key)


def test_feedback_from_an_earlier_card_is_gone(card):
    ui, sess = card
    _open(ui)
    write(ui, "plan", "old note")
    ui._release_pending_plan()
    _open(ui)
    assert drawn(ui, "plan")["text"] == "" and "revise" not in buttons(ui, "plan")


def test_stopping_a_background_session_releases_its_plan(card, monkeypatch):
    ui, home = card
    bg = session.Session()
    holder, done = {"_session": bg}, threading.Event()
    bg.pending_confirm = ("plan", {"title": "t", "plan": "p", "mode": "manual"}, holder, done)
    monkeypatch.setattr(ui, "_worker_alive", lambda s: True)
    ui._stop_session_generation(bg)
    assert done.is_set() and "decision" not in holder


def test_worker_waits_on_the_card_end_to_end(card, monkeypatch):
    ui, sess = card
    monkeypatch.setattr(state, "ui_ref", ui)
    out = []

    def worker():
        session.bind_thread(sess)
        try:
            out.append(tools_ask.propose_plan.invoke({"title": "限流", "plan": PLAN}))
        finally:
            session.unbind_thread()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    spin(lambda: ui._cards.open, what="卡片弹出来")
    press(ui, "plan", "enter")
    t.join(5)
    assert out and out[0].startswith("用户批准了方案，已切到 Act（手动）模式")
    assert sess.agent_mode == "act"
