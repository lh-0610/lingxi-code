"""ask_user 选择卡：整理问题、交给模型的文字、工具行摘要、没界面时的退路，以及卡片在真窗口里的交互（按键归谁在 Cards.test.tsx）。"""
import threading

import pytest

from card_helpers import drawn, press
from fake_shell import one_window, post, ready, spin
from src import config, session, state
from src import tools_ask
from src.tools_ask import normalize, answer_text, summary, result_text, summary_from_result


def _q(question="去哪个平台下单？", header="出行平台", options=None, multi=False):
    if options is None:
        options = [{"label": "航司官网"}, {"label": "携程", "recommended": True}, {"label": "都比一下"}]
    return {"question": question, "header": header, "options": options, "multi_select": multi}


# ── 整理问题 ──

@pytest.mark.parametrize("questions,needle", [
    ([], "至少给 1 个问题"),
    ([_q()] * 5, "最多问 4 个"),
    ([_q(header="")], "缺 question 或 header"),
    ([_q(question=" ")], "缺 question 或 header"),
    ([_q(options=[{"label": "a"}])], "2–4 个选项"),
    ([_q(options=[{"label": str(i)} for i in range(5)])], "2–4 个选项"),
    ([_q(options=[{"label": "a"}, {"label": "a"}])], "不能为空、不能重复"),
    ([_q(options=[{"label": "a"}, {"label": " "}])], "不能为空、不能重复"),
])
def test_bad_questions_are_rejected_with_a_reason(questions, needle):
    qs, err = normalize(questions)
    assert qs == [] and needle in err


def test_recommended_option_goes_first_and_order_is_kept_otherwise():
    qs, err = normalize([_q(options=[{"label": "a"}, {"label": "b"}, {"label": "c", "recommended": True},
                                     {"label": "d"}])])
    assert not err
    assert [o["label"] for o in qs[0]["options"]] == ["c", "a", "b", "d"]


def test_single_choice_keeps_only_the_first_recommendation():
    qs, _ = normalize([_q(options=[{"label": "a", "recommended": True}, {"label": "b", "recommended": True}])])
    assert [o["recommended"] for o in qs[0]["options"]] == [True, False]


def test_multi_choice_keeps_every_recommendation():
    qs, _ = normalize([_q(multi=True, options=[{"label": "a", "recommended": True},
                                               {"label": "b", "recommended": True}, {"label": "c"}])])
    assert [o["recommended"] for o in qs[0]["options"]] == [True, True, False]


def test_header_is_cut_to_a_short_name():
    qs, _ = normalize([_q(header="一个特别特别长的题目短名")])
    assert qs[0]["header"] == "一个特别特别长的"


def test_pydantic_arguments_are_accepted():
    q = tools_ask.AskQuestion(question="选哪个？", header="选择",
                              options=[tools_ask.AskOption(label="a"), tools_ask.AskOption(label="b")])
    qs, err = normalize([q])
    assert not err and qs[0]["options"][1]["label"] == "b"


# ── 答案 → 文字 ──

@pytest.mark.parametrize("answer,expect", [
    (None, ""),
    ({"picked": ["携程"], "other": ""}, "携程"),
    ({"picked": ["users", "orders"], "other": ""}, "users、orders"),
    ({"picked": [], "other": "飞猪"}, "飞猪"),
    ({"picked": ["users"], "other": "顺便加索引"}, "users；另外：顺便加索引"),
])
def test_answer_text(answer, expect):
    assert answer_text(answer) == expect


def test_result_names_each_question_and_says_what_to_do_with_skipped_ones():
    qs, _ = normalize([_q(), _q(question="几个人？", header="人数")])
    text = result_text(qs, [{"picked": ["携程"], "other": ""}, None])
    assert text.splitlines()[0] == "用户的回答："
    assert "- 去哪个平台下单？ → 携程" in text
    assert "- 几个人？ → 跳过了：按你自己的判断来" in text


def test_all_skipped_tells_the_model_to_decide_itself():
    qs, _ = normalize([_q()])
    assert result_text(qs, [None]).startswith("用户跳过了这些问题，让你自己判断")


def test_row_summary_before_and_after_answering():
    one, _ = normalize([_q()])
    two, _ = normalize([_q(), _q(question="几个人？", header="人数")])
    assert summary(one) == "出行平台"
    assert summary(two) == "2 个问题：出行平台、人数"
    assert summary(one, [{"picked": ["携程"]}]) == "出行平台 → 携程"
    assert summary(two, [{"picked": ["携程"]}, None]) == "出行平台：携程 · 人数：跳过了"


@pytest.mark.parametrize("answers", [
    [{"picked": ["携程"], "other": ""}, {"picked": [], "other": "两个人"}],
    [{"picked": ["航司官网", "携程"], "other": "还有飞猪"}, None],
    [None, None],
])
def test_row_summary_is_recovered_from_what_the_model_got(answers):
    args = {"questions": [_q(), _q(question="几个人？", header="人数")]}
    qs, _ = normalize(args["questions"])
    assert summary_from_result(args, result_text(qs, answers)) == summary(qs, answers)


@pytest.mark.parametrize("result", ["没等到回答：用户停止了这一轮。", "没法弹选择框：…", "参数不对：…", ""])
def test_no_answer_summary_when_nothing_was_answered(result):
    assert summary_from_result({"questions": [_q()]}, result) == ""


# ── 工具本身 ──

class _FakeCardUI:
    def __init__(self, holder):
        self.holder = holder
        self.asked = []

    def ask_user(self, questions):
        self.asked.append(questions)
        return self.holder


def test_tool_returns_the_answer_from_the_card(monkeypatch):
    ui = _FakeCardUI({"answers": [{"picked": ["携程"], "other": ""}]})
    monkeypatch.setattr(state, "ui_ref", ui)
    out = tools_ask.ask_user.invoke({"questions": [_q()]})
    assert out == "用户的回答：\n- 去哪个平台下单？ → 携程"
    assert ui.asked[0][0]["options"][0]["label"] == "携程"     # 卡片拿到的是整理过的


def test_tool_says_when_the_user_stopped(monkeypatch):
    monkeypatch.setattr(state, "ui_ref", _FakeCardUI({}))
    assert tools_ask.ask_user.invoke({"questions": [_q()]}) == "没等到回答：用户停止了这一轮。"


def test_bad_arguments_never_reach_the_card(monkeypatch):
    ui = _FakeCardUI({"answers": [None]})
    monkeypatch.setattr(state, "ui_ref", ui)
    out = tools_ask.ask_user.invoke({"questions": [_q(options=[{"label": "a"}])]})
    assert out.startswith("参数不对") and ui.asked == []


@pytest.mark.parametrize("where,reason", [
    ("remote", "遥控会话"),
    ("subagent", "子 Agent"),
    ("no_ui", "没有界面"),
])
def test_without_a_card_the_model_is_told_to_ask_in_its_reply(monkeypatch, where, reason):
    ui = _FakeCardUI({"answers": [None]})
    monkeypatch.setattr(state, "ui_ref", object() if where == "no_ui" else ui)
    sess = session.Session()
    sess.remote_session = where == "remote"
    sess.is_subagent = where == "subagent"
    monkeypatch.setattr(session, "current_session", lambda: sess)
    out = tools_ask.ask_user.invoke({"questions": [_q()]})
    assert out.startswith("没法弹选择框") and reason in out and "写进回复" in out
    assert ui.asked == []


def test_tool_row_shows_the_answer_after_it_runs(monkeypatch, isolated_memory):
    from src import streaming
    from src.subagent import HeadlessUI

    class RowUI(HeadlessUI):
        def __init__(self):
            super().__init__()
            self.rows = []

        def show_message(self, text, tag="ai_msg"):
            self.rows.append((tag, text))

    monkeypatch.setattr(state, "ui_ref", _FakeCardUI({"answers": [{"picked": ["携程"], "other": ""}]}))
    ui = RowUI()
    streaming._execute_tool({"name": "ask_user", "args": {"questions": [_q()]}, "id": "c1"}, ui)
    details = [text.strip() for tag, text in ui.rows if tag == "tool_detail"]
    assert details == ["出行平台", "出行平台 → 携程"]


def test_asking_is_allowed_in_plan_mode_and_has_no_side_effects():
    from src import streaming, run_records
    assert "ask_user" in streaming.PLAN_MODE_READONLY_TOOLS
    assert "ask_user" in run_records.SIDE_EFFECT_FREE_TOOLS


# ── 真窗口里的卡片 ──

@pytest.fixture
def ui(monkeypatch, isolated_memory):
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    with one_window() as w:
        ready(w)
        yield w
        w._release_pending_ask()


def _open(ui, *questions):
    qs, err = normalize(list(questions))
    assert not err
    holder, done = {"_session": session.get_active()}, threading.Event()
    ui._on_ask_user_request(qs, holder, done)
    return holder, done


def _form(ui):
    return ui._cards.open["ask"].form


def _say(ui, event, **more):
    """网页在这张提问卡上做的一件事（选、写「其他」、切题、下一题），都带着它画的是第几题。"""
    form = _form(ui)
    post(ui, t=event, id=ui._cards.open["ask"].id, **({"rev": form.rev} if event == "askOther" else {"q": form.idx}), **more)


def _on(ui):
    """网页上选中的是哪几项。"""
    return [o["on"] for o in drawn(ui, "ask")["ask"]["options"]]


def test_enter_accepts_the_preselected_recommendation(ui):
    holder, done = _open(ui, _q())
    assert _on(ui) == [True, False, False]
    _say(ui, "askNext")
    assert done.is_set() and holder["answers"] == [{"picked": ["携程"], "other": ""}]
    assert drawn(ui, "ask") is None


def test_picking_another_option(ui):
    holder, _done = _open(ui, _q())
    _say(ui, "askPick", k=2)
    assert _on(ui) == [False, False, True]
    _say(ui, "askPick", k=1)
    _say(ui, "askNext")
    assert holder["answers"] == [{"picked": ["航司官网"], "other": ""}]


def test_writing_other_replaces_the_pick_and_clearing_it_brings_it_back(ui):
    holder, _done = _open(ui, _q())
    _say(ui, "askOther", text="飞猪")
    assert _on(ui) == [False, False, False]
    _say(ui, "askOther", text="")
    assert _on(ui) == [True, False, False]
    _say(ui, "askOther", text="飞猪")
    _say(ui, "askNext")
    assert holder["answers"] == [{"picked": [], "other": "飞猪"}]


def test_picking_an_option_after_writing_other_drops_the_text(ui):
    holder, _done = _open(ui, _q())
    _say(ui, "askOther", text="飞猪")
    _say(ui, "askPick", k=1)
    assert drawn(ui, "ask")["ask"]["other"] == ""
    _say(ui, "askNext")
    assert holder["answers"] == [{"picked": ["航司官网"], "other": ""}]


def test_multi_select_toggles_and_keeps_other_as_an_extra(ui):
    holder, _done = _open(ui, _q(multi=True, options=[{"label": "users", "recommended": True},
                                                      {"label": "orders"}, {"label": "audit_log"}]))
    _say(ui, "askPick", k=1)
    _say(ui, "askPick", k=2)
    _say(ui, "askPick", k=2)                              # 再按一次取消
    _say(ui, "askOther", text="加索引")
    assert _on(ui) == [True, True, False]
    _say(ui, "askNext")
    assert holder["answers"] == [{"picked": ["users", "orders"], "other": "加索引"}]


def _buttons(ui):
    return {b["key"]: b["text"] for b in drawn(ui, "ask")["buttons"]}


def test_several_questions_walk_forward_and_warn_once_about_unanswered(ui):
    holder, done = _open(ui, _q(), _q(question="几个人？", header="人数",
                                      options=[{"label": "一个"}, {"label": "两个"}]))
    assert drawn(ui, "ask")["badge"] == "1 / 2" and _buttons(ui)["next"] == "下一题"
    _say(ui, "askNext")
    assert _form(ui).idx == 1 and _buttons(ui)["next"] == "提交"
    _say(ui, "askGo", to=0)
    assert _form(ui).idx == 0
    _say(ui, "askGo", to=1)
    _say(ui, "askNext")                                   # 第 2 题没答：提醒，不提交
    assert not done.is_set() and drawn(ui, "ask")["warn"] is True
    _say(ui, "askNext")
    assert holder["answers"] == [{"picked": ["携程"], "other": ""}, None]


def test_unanswered_reminder_jumps_back_to_the_missing_question(ui):
    _holder, done = _open(ui, _q(question="几个人？", header="人数", options=[{"label": "一个"}, {"label": "两个"}]),
                          _q())
    _say(ui, "askNext")
    _say(ui, "askNext")
    assert not done.is_set() and _form(ui).idx == 0


def test_skipping_skips_every_question(ui):
    holder, done = _open(ui, _q(), _q(question="几个人？", header="人数"))
    press(ui, "ask", "skip")
    assert done.is_set() and holder["answers"] == [None, None]


def test_stop_releases_the_worker_without_an_answer(ui):
    holder, done = _open(ui, _q())
    ui._release_pending_ask()
    assert done.is_set() and "answers" not in holder and drawn(ui, "ask") is None


def test_a_new_request_releases_the_old_one(ui):
    old_holder, old_done = _open(ui, _q())
    new_holder, new_done = _open(ui, _q(question="几个人？", header="人数"))
    assert old_done.is_set() and "answers" not in old_holder
    assert not new_done.is_set() and ui._ask_holder is new_holder


def test_background_session_parks_its_question_until_you_switch_to_it(ui):
    bg = session.Session()
    qs, _ = normalize([_q()])
    holder, done = {"_session": bg}, threading.Event()
    ui._on_ask_user_request(qs, holder, done)
    assert bg.pending_confirm == ("ask", qs, holder, done)
    assert drawn(ui, "ask") is None


def test_stopping_a_background_session_releases_its_parked_question(ui, monkeypatch):
    bg = session.Session()
    qs, _ = normalize([_q()])
    holder, done = {"_session": bg}, threading.Event()
    bg.pending_confirm = ("ask", qs, holder, done)
    monkeypatch.setattr(ui, "_worker_alive", lambda sess: True)
    ui._stop_session_generation(bg)
    assert done.is_set() and bg.pending_confirm is None and "answers" not in holder


def test_worker_waits_on_the_card_end_to_end(ui, monkeypatch):
    monkeypatch.setattr(state, "ui_ref", ui)
    out = []
    worker = threading.Thread(target=lambda: out.append(tools_ask.ask_user.invoke({"questions": [_q()]})),
                              daemon=True)
    worker.start()
    spin(lambda: ui._cards.open, what="卡片弹出来")
    _say(ui, "askPick", k=1)
    _say(ui, "askNext")
    worker.join(5)
    assert out == ["用户的回答：\n- 去哪个平台下单？ → 航司官网"]


def test_switching_to_a_background_session_shows_its_parked_question(ui):
    from langchain_core.messages import HumanMessage, SystemMessage
    from src import memory
    home = session.get_active()
    bg = session.Session()
    bg.chat_history = [SystemMessage(content="test"), HumanMessage(content="question")]
    session.register(bg)
    memory.save_session(session=bg)
    qs, _ = normalize([_q()])
    holder, done = {"_session": bg}, threading.Event()
    ui._on_ask_user_request(qs, holder, done)
    assert bg.pending_confirm is not None
    try:
        ui._switch_to_session(bg, bg.key)
        assert bg.pending_confirm is None
        assert drawn(ui, "ask") and ui._ask_holder is holder
    finally:
        ui._release_pending_ask()
        session.set_active(home)
        session.drop(bg.key)


def test_history_redraw_shows_the_answer_on_the_tool_row(ui, monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
    args = {"questions": [_q()]}
    qs, _ = normalize(args["questions"])
    answer = result_text(qs, [{"picked": ["携程"], "other": ""}])
    monkeypatch.setattr(state, "chat_history", [
        SystemMessage(content="test"), HumanMessage(content="帮我比价"),
        AIMessage(content="", tool_calls=[{"name": "ask_user", "args": args, "id": "c1"}]),
        ToolMessage(content=answer, tool_call_id="c1"),
        AIMessage(content="好，按携程比。"),
    ])
    rows = []
    real = ui._append_html
    monkeypatch.setattr(ui, "_append_html", lambda text, tag, *a, **k: (rows.append((tag, text)),
                                                                          real(text, tag, *a, **k)))
    ui._redraw_chat()
    details = [text.strip() for tag, text in rows if tag == "tool_detail"]
    assert details == ["出行平台", "出行平台 → 携程"]
