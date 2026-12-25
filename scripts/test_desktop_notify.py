"""桌面通知接在哪几件事上：等你确认 / 选、一轮结束，在最前不打扰。说什么、同一件事只说一次在 test_shell_rules.py，
点了切过去、托盘图标上写着在等在 test_shell_tray.py。
"""
import threading

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from src import config, session
from src.control.notices import DETAIL_CHARS, GENERIC, Notices
from src.ui import desktop_notify
from test_shell_view import ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture(autouse=True)
def _switches(monkeypatch):
    for name, on in (("CONFIRM", True), ("DONE", True), ("CONTENT", False)):
        monkeypatch.setattr(config, f"DESKTOP_NOTIFY_{name}", on)


@pytest.fixture
def away(ui):
    """窗口开着，但不在最前。`.notified()`：弹过的 [(标题, 正文)]。"""
    was = ui.presence.front
    ui.presence.front = False
    ui._notices.told.clear()
    ui.wire.said.clear()
    ui.notified = lambda: [tuple(m) for m in ui.wire.told("notify")]
    yield ui
    ui.presence.front = was
    ui._notices.told.clear()


def _sess(title="东京飞哈尔滨机票", reply="改了 3 个文件，测试全过。"):
    s = session.Session()
    s.current_session_title = title
    s.chat_history = [SystemMessage(content="t"), HumanMessage(content="q"), AIMessage(content=reply)]
    return s


@pytest.mark.parametrize("flag,kind", [
    ("DESKTOP_NOTIFY_DONE", "done"),
    ("DESKTOP_NOTIFY_CONFIRM", "confirm"),
    ("DESKTOP_NOTIFY_CONFIRM", "ask"),
])
def test_each_switch_turns_its_kind_off(monkeypatch, flag, kind):
    monkeypatch.setattr(config, flag, False)
    assert Notices().make(_sess(), kind, "", False) is None
    assert Notices().make(_sess(), "confirm" if kind == "done" else "done", "", False), "另一类不受影响"


def test_untitled_conversation_still_has_a_title():
    assert Notices().make(_sess(title=None), "ask", "", False)[0] == "灵犀想问你 · 新对话"


def test_long_content_is_cut_with_a_mark(monkeypatch):
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", True)
    body = Notices().make(_sess(), "done", "字" * 500, False)[1]
    assert len(body) == DETAIL_CHARS and body.endswith("…")


def test_clicking_for_the_current_conversation_goes_nowhere():
    active = session.get_active()
    active.current_session_id = "20261202_111111"         # 有 id、在注册表里：只靠「就是当前对话」这一条挡住
    session.register(active)
    notes = Notices()
    assert session.get(active.key) is active and notes.make(active, "done", "", False)
    assert notes.take_target() == ""


def _ask():
    from src.tools_ask import normalize
    return normalize([{"question": "去哪个平台？", "header": "平台", "options": [{"label": "a"}, {"label": "b"}]}])[0]


@pytest.mark.parametrize("content, bodies", [
    (False, [GENERIC["confirm"], GENERIC["confirm"], GENERIC["ask"]]),
    (True, ["pip install pypdf", "改文件：src/a.py", "去哪个平台？"])])
def test_cards_of_a_background_conversation_are_announced(away, monkeypatch, content, bodies):
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", content)
    bg = _sess(title="后台对话")
    for request in (lambda h, d: away._on_confirm_request("pip install\n   pypdf", h, d),
                    lambda h, d: away._on_edit_confirm_request("src/a.py", "-x\n+y", h, d), lambda h, d: away._on_ask_user_request(_ask(), h, d)):
        away._notices.told.clear()
        request({"_session": bg}, threading.Event())
        bg.pending_confirm = None
    assert away.notified() == list(zip(["灵犀在等你确认 · 后台对话", "灵犀在等你确认 · 后台对话", "灵犀想问你 · 后台对话"], bodies))


def test_finishing_a_turn_notifies_with_the_last_reply(away, monkeypatch):
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", True)
    away._on_finished_sess(_sess(reply="比完了，最便宜的是 IJ213。"))
    assert away.notified() == [("回复完了 · 东京飞哈尔滨机票", "比完了，最便宜的是 IJ213。")]


def test_nothing_when_the_window_is_in_front(away):
    away.presence.front = True
    away._on_finished_sess(_sess())
    assert away.notified() == []


def test_a_late_finish_from_an_old_worker_does_not_notify(away):
    bg = _sess()
    bg.worker_token = object()
    away._on_finished_sess(bg, token=object())
    assert away.notified() == []


@pytest.mark.parametrize("history,expect", [
    ([AIMessage(content="第一句"), HumanMessage(content="q"), AIMessage(content="最后一句")], "最后一句"),
    ([AIMessage(content="正文"), AIMessage(content="")], "正文"),
    ([AIMessage(content=[{"type": "thinking", "thinking": "想"}, {"type": "text", "text": "列表正文"}])], "列表正文"),
    ([HumanMessage(content="只有问题")], ""),
])
def test_last_reply_text(history, expect):
    s = session.Session()
    s.chat_history = history
    assert desktop_notify.last_reply_text(s) == expect
