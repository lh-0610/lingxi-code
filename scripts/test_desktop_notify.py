"""桌面通知：窗口不在最前时，等你确认 / 选、回复完了在右下角说一声；在最前不打扰、同一件事不重复、点了切过去。"""
import socket
import threading
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from src import config, session, state
from src.ui import desktop_notify


def _forbidden(*args, **kwargs):
    raise AssertionError("测试里不许联网 / 调模型")


class _Tray:
    def __init__(self):
        self.shown = []

    def isVisible(self):
        return True

    def icon(self):
        from PySide6.QtGui import QIcon
        return QIcon()

    def showMessage(self, title, body, icon=None, msecs=0):
        self.shown.append((title, body))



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
def ui(monkeypatch, isolated_memory):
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
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    monkeypatch.setattr(agent, "_create_llm", lambda *args: fake_llm)
    monkeypatch.setattr(agent, "_BOUND_LLM_CACHE", {})
    monkeypatch.setattr(state, "llm", state.llm)
    monkeypatch.setattr(state, "llm_with_tools", state.llm_with_tools)
    monkeypatch.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONFIRM", True)
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_DONE", True)
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", False)
    monkeypatch.setattr(QSystemTrayIcon, "supportsMessages", staticmethod(lambda: True))
    alerts = []
    monkeypatch.setattr(QApplication, "alert", staticmethod(lambda w, ms=0: alerts.append(w)))
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(state, "ui_ref", None)
    w = ChatUI()
    w._tray = _Tray()
    w.alerts = alerts
    monkeypatch.setattr(w, "_app_in_front", lambda: False)
    try:
        yield w
    finally:
        w._release_pending_confirm()
        w._release_pending_edit()
        w._release_pending_ask()
        _destroy_window(w, app)


def _sess(title="东京飞哈尔滨机票", reply="改了 3 个文件，测试全过。"):
    s = session.Session()
    s.current_session_title = title
    s.chat_history = [SystemMessage(content="t"), HumanMessage(content="q"), AIMessage(content=reply)]
    return s


def test_notifies_when_you_are_away_without_content_by_default(ui):
    s = _sess()
    assert ui._desktop_notify(s, "done", "改了 3 个文件") is True
    assert ui._tray.shown == [("回复完了 · 东京飞哈尔滨机票", "点这里回到灵犀看看")]
    assert ui.alerts == [ui]                                  # 任务栏也闪


def test_nothing_when_the_window_is_in_front(ui, monkeypatch):
    monkeypatch.setattr(ui, "_app_in_front", lambda: True)
    assert ui._desktop_notify(_sess(), "done", "x") is False
    assert ui._tray.shown == [] and ui.alerts == []


def test_content_shows_one_line_when_turned_on(ui, monkeypatch):
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", True)
    ui._desktop_notify(_sess(), "confirm", "pip install\n   pypdf")
    assert ui._tray.shown == [("灵犀在等你确认 · 东京飞哈尔滨机票", "pip install pypdf")]


def test_long_content_is_cut(ui, monkeypatch):
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", True)
    ui._desktop_notify(_sess(), "done", "字" * 500)
    body = ui._tray.shown[0][1]
    assert len(body) == desktop_notify._DETAIL_CHARS and body.endswith("…")


@pytest.mark.parametrize("flag,kind", [
    ("DESKTOP_NOTIFY_DONE", "done"),
    ("DESKTOP_NOTIFY_CONFIRM", "confirm"),
    ("DESKTOP_NOTIFY_CONFIRM", "ask"),
])
def test_each_switch_turns_its_kind_off(ui, monkeypatch, flag, kind):
    monkeypatch.setattr(config, flag, False)
    assert ui._desktop_notify(_sess(), kind) is False
    other = "confirm" if kind == "done" else "done"
    assert ui._desktop_notify(_sess(), other) is True        # 另一类不受影响


def test_same_thing_once_until_you_come_back(ui):
    from PySide6.QtCore import Qt
    s = _sess()
    assert ui._desktop_notify(s, "confirm")
    assert not ui._desktop_notify(s, "confirm")
    assert ui._desktop_notify(s, "done")                      # 另一件事照弹
    assert ui._desktop_notify(_sess(title="另一个对话"), "confirm")   # 另一个对话照弹
    ui._on_app_state_for_notify(Qt.ApplicationActive)
    assert ui._desktop_notify(s, "confirm")


def test_untitled_conversation_still_has_a_title(ui):
    ui._desktop_notify(_sess(title=None), "ask")
    assert ui._tray.shown[0][0] == "灵犀想问你 · 新对话"


def test_clicking_switches_to_that_conversation(ui, monkeypatch):
    s = _sess()
    s.current_session_id = "20261202_000000"
    session.register(s)
    try:
        loaded, shown = [], []
        monkeypatch.setattr(ui, "_load_session", lambda sid: loaded.append(sid))
        import src.floating as floating
        monkeypatch.setattr(floating, "show_window", lambda w: shown.append(w))
        ui._desktop_notify(s, "done")
        ui._on_notify_clicked()
        assert shown == [ui] and loaded == ["20261202_000000"]
        ui._on_notify_clicked()                               # 用过一次就清掉
        assert loaded == ["20261202_000000"]
    finally:
        session.drop(s.key)


def test_clicking_for_the_current_conversation_only_brings_the_window(ui, monkeypatch):
    loaded = []
    monkeypatch.setattr(ui, "_load_session", lambda sid: loaded.append(sid))
    import src.floating as floating
    monkeypatch.setattr(floating, "show_window", lambda w: None)
    active = session.get_active()
    active.current_session_id = "20261202_111111"         # 有 id、在注册表里：只靠「就是当前对话」这一条挡住
    session.register(active)
    assert session.get(active.key) is active
    ui._desktop_notify(active, "done")
    ui._on_notify_clicked()
    assert loaded == []


def test_command_confirm_notifies_before_the_window_is_raised(ui, monkeypatch):
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", True)
    order = []
    monkeypatch.setattr(ui, "_desktop_notify", lambda s, k, d="": order.append(("notify", k, d)))
    monkeypatch.setattr(ui, "show", lambda: order.append(("show",)))
    holder, done = {"_session": session.get_active()}, threading.Event()
    ui._on_confirm_request("pip install pypdf", holder, done)
    assert order[:2] == [("notify", "confirm", "pip install pypdf"), ("show",)]


def test_background_confirm_and_edit_and_ask_notify(ui):
    from src.tools_ask import normalize
    bg = _sess(title="后台对话")
    ui._on_confirm_request("git status", {"_session": bg}, threading.Event())
    bg.pending_confirm = None
    ui._notified.clear()
    ui._on_edit_confirm_request("a.py", "-x\n+y", {"_session": bg}, threading.Event())
    bg.pending_confirm = None
    qs, _ = normalize([{"question": "去哪个平台？", "header": "平台", "options": [{"label": "a"}, {"label": "b"}]}])
    ui._on_ask_user_request(qs, {"_session": bg}, threading.Event())
    bg.pending_confirm = None
    titles = [t for t, _b in ui._tray.shown]
    assert titles == ["灵犀在等你确认 · 后台对话", "灵犀在等你确认 · 后台对话", "灵犀想问你 · 后台对话"]


def test_edit_and_ask_detail_when_content_is_on(ui, monkeypatch):
    from src.tools_ask import normalize
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", True)
    bg = _sess()
    ui._on_edit_confirm_request("src/a.py", "-x\n+y", {"_session": bg}, threading.Event())
    qs, _ = normalize([{"question": "去哪个平台？", "header": "平台", "options": [{"label": "a"}, {"label": "b"}]}])
    ui._on_ask_user_request(qs, {"_session": bg}, threading.Event())
    bg.pending_confirm = None
    assert [b for _t, b in ui._tray.shown] == ["改文件：src/a.py", "去哪个平台？"]


def test_finishing_a_turn_notifies_with_the_last_reply(ui, monkeypatch):
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", True)
    bg = _sess(reply="比完了，最便宜的是 IJ213。")
    ui._on_finished_sess(bg)
    assert ui._tray.shown == [("回复完了 · 东京飞哈尔滨机票", "比完了，最便宜的是 IJ213。")]


def test_a_late_finish_from_an_old_worker_does_not_notify(ui):
    bg = _sess()
    bg.worker_token = object()
    ui._on_finished_sess(bg, token=object())
    assert ui._tray.shown == []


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
