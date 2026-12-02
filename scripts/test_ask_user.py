"""ask_user 选择卡：整理问题、交给模型的文字、工具行摘要、没界面时的退路，以及真实 Qt 卡片的交互。"""
import socket
import threading
import time
from unittest.mock import Mock

import pytest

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


# ── 真实 Qt 卡片 ──

def _forbidden(*args, **kwargs):
    raise AssertionError("测试里不许联网 / 调模型")



def _destroy_window(w, app):
    """真把窗口销毁：只 deleteLater + processEvents 不会执行延迟删除，窗口和它的定时器一直活着；
    一个 worker 里跑完几十个用例就攒下几十个窗口，后面别的测试文件的事件循环被拖慢（实测：
    test_confirmation_ownership 等确认卡等过 5 秒）。顺序同 test_sidebar_load_more._destroy_ui_cleanly。"""
    import gc
    import shiboken6
    from PySide6.QtCore import QEvent
    if not shiboken6.isValid(w):
        return
    if state.ui_ref is w:
        state.ui_ref = None
    w.close()                      # 真实 closeEvent：放掉挂着的确认 / 选择 / 方案卡
    app.processEvents()
    app.processEvents()
    w.deleteLater()
    gc.collect()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


@pytest.fixture
def card(monkeypatch, isolated_memory):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    from src import models, mcp_client, tools, agent
    fake_llm = Mock()
    fake_llm.bind_tools.return_value = fake_llm
    fake_llm.invoke.side_effect = _forbidden
    fake_llm.stream.side_effect = _forbidden
    monkeypatch.setattr(models, "_create_llm", lambda *args: fake_llm)
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: None)
    monkeypatch.setattr(tools, "get_mcp_tools", lambda: [])
    from src.ui.chat_window import ChatUI
    from PySide6.QtWidgets import QApplication
    monkeypatch.setattr(agent, "_create_llm", lambda *args: fake_llm)
    monkeypatch.setattr(agent, "_BOUND_LLM_CACHE", {})
    monkeypatch.setattr(state, "llm", state.llm)
    monkeypatch.setattr(state, "llm_with_tools", state.llm_with_tools)
    monkeypatch.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(state, "ui_ref", None)
    ui = ChatUI()
    try:
        yield ui, app
    finally:
        ui._release_pending_ask()
        _destroy_window(ui, app)


def _open(ui, *questions):
    qs, err = normalize(list(questions))
    assert not err
    holder, done = {"_session": session.get_active()}, threading.Event()
    ui._on_ask_user_request(qs, holder, done)
    return holder, done


# QTest.keyClicks 遇到中文字符会让 PySide6 直接崩掉（进程退出码 0xC0000409），键入一律用英文

def _key(ui, key, target=None):
    from PySide6.QtTest import QTest
    QTest.keyClick(target or ui.ask_user_bar, key)


def test_enter_accepts_the_preselected_recommendation(card):
    from PySide6.QtCore import Qt
    ui, _ = card
    holder, done = _open(ui, _q())
    assert ui.ask_user_bar.isVisibleTo(ui) and [r.on for r in ui._ask_option_rows] == [True, False, False]
    _key(ui, Qt.Key_Return)
    assert done.is_set() and holder["answers"] == [{"picked": ["携程"], "other": ""}]
    assert not ui.ask_user_bar.isVisibleTo(ui)


def test_number_keys_pick_and_clicking_a_row_picks_too(card):
    from PySide6.QtCore import Qt
    ui, _ = card
    holder, _done = _open(ui, _q())
    _key(ui, Qt.Key_3)
    assert [r.on for r in ui._ask_option_rows] == [False, False, True]
    ui._ask_option_rows[1].clicked.emit()
    _key(ui, Qt.Key_Return)
    assert holder["answers"] == [{"picked": ["航司官网"], "other": ""}]


def test_writing_other_replaces_the_pick_and_clearing_it_brings_it_back(card):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    ui, _ = card
    holder, _done = _open(ui, _q())
    _key(ui, Qt.Key_4)                                    # 最后一个数字进「其他」
    edit = ui._ask_other_row.input
    assert ui.focusWidget() is edit
    QTest.keyClicks(edit, "feizhu")
    assert [r.on for r in ui._ask_option_rows] == [False, False, False]
    edit.selectAll()
    QTest.keyClick(edit, Qt.Key_Backspace)
    assert [r.on for r in ui._ask_option_rows] == [True, False, False]
    QTest.keyClicks(edit, "feizhu")
    QTest.keyClick(edit, Qt.Key_Return)                   # 输入框里 Enter 也是提交
    assert holder["answers"] == [{"picked": [], "other": "feizhu"}]


def test_picking_an_option_after_writing_other_drops_the_text(card):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    ui, _ = card
    holder, _done = _open(ui, _q())
    QTest.keyClicks(ui._ask_other_row.input, "feizhu")
    _key(ui, Qt.Key_2)
    assert ui._ask_other_row.input.text() == ""
    _key(ui, Qt.Key_Return)
    assert holder["answers"] == [{"picked": ["航司官网"], "other": ""}]


def test_escape_in_other_goes_back_to_the_card_without_skipping(card):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    ui, _ = card
    _holder, done = _open(ui, _q())
    QTest.keyClicks(ui._ask_other_row.input, "feizhu")
    _key(ui, Qt.Key_Escape, ui._ask_other_row.input)
    assert not done.is_set() and ui._ask_other_row.input.text() == "feizhu"


def test_multi_select_toggles_and_keeps_other_as_an_extra(card):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    ui, _ = card
    holder, _done = _open(ui, _q(multi=True, options=[{"label": "users", "recommended": True},
                                                      {"label": "orders"}, {"label": "audit_log"}]))
    _key(ui, Qt.Key_2)
    _key(ui, Qt.Key_3)
    _key(ui, Qt.Key_3)                                    # 再按一次取消
    QTest.keyClicks(ui._ask_other_row.input, "add index")
    assert [r.on for r in ui._ask_option_rows] == [True, True, False]
    _key(ui, Qt.Key_Return)
    assert holder["answers"] == [{"picked": ["users", "orders"], "other": "add index"}]


def test_several_questions_walk_forward_and_warn_once_about_unanswered(card):
    from PySide6.QtCore import Qt
    ui, _ = card
    holder, done = _open(ui, _q(), _q(question="几个人？", header="人数",
                                      options=[{"label": "一个"}, {"label": "两个"}]))
    assert ui._ask_badge.text() == "1 / 2" and ui._ask_primary_btn.text() == "下一题"
    _key(ui, Qt.Key_Return)
    assert ui._ask_idx == 1 and ui._ask_primary_btn.text() == "提交"
    _key(ui, Qt.Key_Left)
    assert ui._ask_idx == 0
    _key(ui, Qt.Key_Right)
    _key(ui, Qt.Key_Return)                               # 第 2 题没答：提醒，不提交
    assert not done.is_set() and ui._ask_hint.property("warn") is True
    _key(ui, Qt.Key_Return)
    assert holder["answers"] == [{"picked": ["携程"], "other": ""}, None]


def test_unanswered_reminder_jumps_back_to_the_missing_question(card):
    from PySide6.QtCore import Qt
    ui, _ = card
    _holder, done = _open(ui, _q(question="几个人？", header="人数", options=[{"label": "一个"}, {"label": "两个"}]),
                          _q())
    _key(ui, Qt.Key_Return)
    _key(ui, Qt.Key_Return)
    assert not done.is_set() and ui._ask_idx == 0


def test_escape_skips_every_question(card):
    from PySide6.QtCore import Qt
    ui, _ = card
    holder, done = _open(ui, _q(), _q(question="几个人？", header="人数"))
    _key(ui, Qt.Key_Escape)
    assert done.is_set() and holder["answers"] == [None, None]


def test_stop_releases_the_worker_without_an_answer(card):
    ui, _ = card
    holder, done = _open(ui, _q())
    ui._release_pending_ask()
    assert done.is_set() and "answers" not in holder and not ui.ask_user_bar.isVisibleTo(ui)


def test_a_new_request_releases_the_old_one(card):
    ui, _ = card
    old_holder, old_done = _open(ui, _q())
    new_holder, new_done = _open(ui, _q(question="几个人？", header="人数"))
    assert old_done.is_set() and "answers" not in old_holder
    assert not new_done.is_set() and ui._ask_holder is new_holder


def test_background_session_parks_its_question_until_you_switch_to_it(card):
    ui, _ = card
    bg = session.Session()
    qs, _ = normalize([_q()])
    holder, done = {"_session": bg}, threading.Event()
    ui._on_ask_user_request(qs, holder, done)
    assert bg.pending_confirm == ("ask", qs, holder, done)
    assert not ui.ask_user_bar.isVisibleTo(ui)


def test_stopping_a_background_session_releases_its_parked_question(card, monkeypatch):
    ui, _ = card
    bg = session.Session()
    qs, _ = normalize([_q()])
    holder, done = {"_session": bg}, threading.Event()
    bg.pending_confirm = ("ask", qs, holder, done)
    monkeypatch.setattr(ui, "_worker_alive", lambda sess: True)
    ui._stop_session_generation(bg)
    assert done.is_set() and bg.pending_confirm is None and "answers" not in holder


def test_worker_waits_on_the_card_end_to_end(card, monkeypatch):
    from PySide6.QtCore import Qt
    ui, app = card
    monkeypatch.setattr(state, "ui_ref", ui)
    out = []
    worker = threading.Thread(target=lambda: out.append(tools_ask.ask_user.invoke({"questions": [_q()]})),
                              daemon=True)
    worker.start()
    deadline = time.monotonic() + 5
    while not ui.ask_user_bar.isVisibleTo(ui):
        app.processEvents()
        assert time.monotonic() < deadline, "卡片没弹出来"
    _key(ui, Qt.Key_2)
    _key(ui, Qt.Key_Return)
    worker.join(5)
    assert out == ["用户的回答：\n- 去哪个平台下单？ → 航司官网"]


def test_switching_to_a_background_session_shows_its_parked_question(card):
    from langchain_core.messages import HumanMessage, SystemMessage
    from src import memory
    ui, _ = card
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
        assert ui.ask_user_bar.isVisibleTo(ui) and ui._ask_holder is holder
    finally:
        ui._release_pending_ask()
        session.set_active(home)
        session.drop(bg.key)


def test_history_redraw_shows_the_answer_on_the_tool_row(card, monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
    ui, _ = card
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
