"""外壳的窗口收在托盘里、最小化、不在最前的时候（src/ui/shell_view.py、web_popups.py）：真窗口、假的外壳那头，不起 Electron。

要紧的：**收着不等于拒绝，也绝不等于同意**——等你点的卡和弹窗原样等着，这时的点击、按键不算，露出来重新等半秒；**真的退出前先问，
没人能点时交给外壳用系统的框问**，不能变成退不掉，也不能变成不问就退。规则本身在 test_shell_rules.py，真 Electron 的在 test_shell_daily.py。
"""
import json
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication

from src import background, config, prefs, session
from src.control import notices, popups, presence
from test_card_window_rules import KINDS, assert_let_go, show
from test_shell_popups import answer, click, close, crash, crash_for_good, enter, quits  # noqa: F401
from test_shell_view import card_id, post, shown, spin, ui, window  # noqa: F401

PRESS = {"command": "allow", "edit": "allow", "ask": "next", "plan": "approve", "hooks_trust": "trust"}
REFUSE = {"command": "deny", "edit": "deny", "ask": "skip", "plan": "cancel", "hooks_trust": "skip"}


@pytest.fixture(autouse=True)
def fresh(ui, monkeypatch):  # noqa: F811
    """窗口露着、不在最前，通知都开着、没说过。"""
    for name, on in (("CONFIRM", True), ("DONE", True), ("CONTENT", False)):
        monkeypatch.setattr(config, f"DESKTOP_NOTIFY_{name}", on)
    ui._notices.told.clear()
    ui._notices.target = None
    stand(ui, True)
    ui.chat_area.presence.since = 0.0
    ui.leaving.over = ui.leaving.asking = False
    ui.wire.said.clear()
    yield
    stand(ui, True)


def stand(w, shown, front=False):
    w.heard(json.dumps({"stand": [shown, front]}))


def seen_then(w, go):
    """页面先画出来，再答。"""
    return lambda p: (post(w, t="popupDrawn", id=p.id), go(p))


def outs(w):
    return [(m["out"], m["how"]) for m in w.wire.said if "out" in m]


@pytest.fixture
def busy(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(background, "list_snapshots", lambda **kw: [{"running": True}])


# ── 藏着的卡 ──

@pytest.mark.parametrize("kind", KINDS)
def test_a_card_that_comes_while_hidden_just_waits(ui, kind):  # noqa: F811
    """页面被放慢，迟迟没说画好了：藏着的时候不算「没人能点」。露出来以后还是画不出来才放掉。"""
    cards = ui.web_composer.cards
    was = cards._wait.interval()
    cards._wait.setInterval(60)
    try:
        stand(ui, False)
        holder, done = show(ui, kind, session.get_active())
        late = time.monotonic() + 0.4
        spin(lambda: time.monotonic() > late)
        assert not done.is_set() and ui._cards.open, "不算同意也不算拒绝"
        stand(ui, True)
        assert not done.is_set()
        spin(done.is_set, what="露出来了还是画不出来")
        assert_let_go(kind, holder, done)
    finally:
        cards._wait.setInterval(was)


def test_hiding_stops_the_clock_of_one_already_there(ui):  # noqa: F811
    cards = ui.web_composer.cards
    _holder, done = show(ui, "command", session.get_active())
    assert cards._wait.isActive()
    stand(ui, False)
    assert not cards._wait.isActive()
    cards.restore()                                                    # 藏着的时候页面重新加载过
    assert not cards._wait.isActive()
    stand(ui, True)
    assert cards._wait.isActive()
    post(ui, t="cardDrawn", id=card_id(ui, "command"))
    assert not cards._wait.isActive()
    stand(ui, False)
    stand(ui, True)
    assert not cards._wait.isActive() and not done.is_set(), "画好了的，不用再等它画"


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_pressed_while_hidden_counts(ui, kind):  # noqa: F811
    _holder, done = show(ui, kind, session.get_active())
    stand(ui, False)
    for action in (PRESS[kind], REFUSE[kind], "enter"):
        post(ui, t="cardPress", id=card_id(ui, kind), action=action)
    post(ui, t="escape")
    assert not done.is_set() and not session.get_active().stop_flag
    post(ui, t="typed", n=max((op[1] for op in ui.wire.ops("draft")), default=0), text="打了一半")
    assert ui._compose_input() == "打了一半", "打了什么字照收，不然草稿丢了"
    post(ui, t="sendClick")
    assert ui.wire.ops("userText") == []


@pytest.mark.parametrize("kind", ["command", "edit", "plan", "hooks_trust"])
def test_half_a_second_again_once_it_shows(ui, kind, monkeypatch):  # noqa: F811
    holder, done = show(ui, kind, session.get_active())
    stand(ui, False)
    stand(ui, True)
    post(ui, t="cardPress", id=card_id(ui, kind), action=PRESS[kind])
    assert not done.is_set(), "按钮刚出现在鼠标底下"
    monkeypatch.setattr(presence, "SETTLE_S", 0)
    post(ui, t="cardPress", id=card_id(ui, kind), action=PRESS[kind])
    assert done.is_set() and (holder.get("allow") or holder.get("decision"))


def test_saying_no_at_once_is_fine(ui):  # noqa: F811
    holder, done = show(ui, "command", session.get_active())
    stand(ui, False)
    stand(ui, True)
    post(ui, t="cardPress", id=card_id(ui, "command"), action="deny")
    assert done.is_set() and holder["allow"] is False


def test_a_card_that_came_while_hidden_does_not_get_the_keys(ui):  # noqa: F811
    stand(ui, False)
    show(ui, "command", session.get_active())
    shown(ui)
    assert ui.wire.ops("waitCards")[-1][2] is False
    ui._cards.release_all()
    stand(ui, True)
    show(ui, "command", session.get_active())
    shown(ui)
    assert ui.wire.ops("waitCards")[-1][2] is True, "露着的照旧"


@pytest.mark.parametrize("kind", KINDS)
def test_hidden_or_not_the_real_ends_are_still_a_no(ui, quits, kind):  # noqa: F811
    """收着的时候页面崩了、断线、真的退出：照旧一律算没同意。"""
    stand(ui, False)
    holder, done = show(ui, kind, session.get_active())
    crash(ui)
    assert_let_go(kind, holder, done)
    post(ui, t="ready")
    ui.web_composer.cards.gone = ""
    holder, done = show(ui, kind, session.get_active())
    assert not done.is_set()
    ui.heard('{"quit": true}')
    assert_let_go(kind, holder, done)
    assert quits


# ── 藏着的弹窗 ──

def test_a_dialog_that_opens_while_hidden_brings_the_window_out_and_waits(ui, answer, monkeypatch):  # noqa: F811
    part = ui.web_popups
    monkeypatch.setattr(popups, "SETTLE_S", 0)

    def there(p):
        assert ui.wire.told("emerge") and not part._late.isActive(), "藏着：不计时"
        for event in ({"t": "popupPress", "id": p.id, "key": "b1", "text": "新"}, {"t": "popupEnter", "id": p.id, "on": "b1", "text": "新"}, {"t": "popupClose", "id": p.id}):
            post(ui, **event)
        assert not p.done, "藏着时按的不算，取消也不算"
        stand(ui, True)
        assert part._late.isActive()
        click(ui, "确定")(p)
    answer(there)
    stand(ui, False)
    assert ui._chat_control.ui.ask_session_title("旧") == "旧"


def test_hiding_stops_the_clock_of_a_dialog_too(ui, answer):  # noqa: F811
    part = ui.web_popups

    def there(p):
        assert part._late.isActive()
        stand(ui, False)
        assert not part._late.isActive()
        stand(ui, True)
        assert part._late.isActive()
        post(ui, t="popupDrawn", id=p.id)
        stand(ui, False)
        stand(ui, True)
        assert not part._late.isActive(), "画好了的不再计时"
        post(ui, t="popupClose", id=p.id)
    answer(there)
    assert ui._chat_control.ui.confirm_delete_session("x") is False


def test_a_dialog_settles_again_when_the_window_is_back(ui, answer, monkeypatch):  # noqa: F811
    def back(p):
        p.since = 0.0
        stand(ui, False)
        stand(ui, True)
        monkeypatch.setattr(popups, "SETTLE_S", 0.45)
        click(ui, "删除")(p)
        assert not p.done
        monkeypatch.setattr(popups, "SETTLE_S", 0)
        click(ui, "删除")(p)
    answer(back)
    assert ui._chat_control.ui.confirm_delete_session("x") is True


# ── 通知 ──

def test_the_shell_says_whether_it_is_in_front(ui):  # noqa: F811
    """offscreen 的 Qt 窗口在不在最前没有意义，只认外壳报来的。"""
    s = session.get_active()
    stand(ui, True, front=True)
    assert not ui._desktop_notify(s, "done", "x") and ui.wire.told("notify") == []
    stand(ui, True)
    assert ui._desktop_notify(s, "done", "密码是 123") and not ui._desktop_notify(s, "done", "x")
    (title, body), = ui.wire.told("notify")
    assert title.startswith("回复完了 · ") and body == notices.GENERIC["done"], "默认不带内容"
    stand(ui, False)
    assert not ui._desktop_notify(s, "done", "x"), "收起来不算回来过"
    stand(ui, True, front=True)
    stand(ui, False)
    assert ui._desktop_notify(s, "done", "x"), "回来看过了，之后的事再说"


@pytest.mark.parametrize("kind,words", [("command", "灵犀在等你确认"), ("edit", "灵犀在等你确认"), ("ask", "灵犀想问你")])
def test_a_card_is_announced_and_does_not_interrupt(ui, kind, words):  # noqa: F811
    """收着、或者被别的窗口挡着：右下角说一声，窗口不自己跳出来；托盘图标上也写着在等。"""
    for shown in (False, True):
        ui.wire.said.clear()
        ui._notices.told.clear()
        stand(ui, shown)
        _holder, done = show(ui, kind, session.get_active())
        assert ui.wire.told("notify")[0][0].startswith(words) and ui.wire.told("waiting")[-1] is True
        assert not ui.wire.told("emerge") and not ui.wire.told("front") and not done.is_set()


def test_with_that_notice_off_the_window_still_comes_out(ui, monkeypatch):  # noqa: F811
    """通知关了还不露出来，就没人知道它在等了。"""
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONFIRM", False)
    stand(ui, False)
    show(ui, "command", session.get_active())
    assert ui.wire.told("emerge") and not ui.wire.told("notify")


def test_the_tray_says_somebody_waits_as_long_as_somebody_does(ui):  # noqa: F811
    stand(ui, False)
    assert ui.wire.told("waiting") == [False], "没有在等的"
    show(ui, "command", session.get_active())
    ui.wire.said.clear()
    stand(ui, True)
    stand(ui, False)                             # 看了一眼没点，又收起来
    assert ui.wire.told("waiting") == [False, True]
    stand(ui, True)
    ui.chat_area.presence.since = 0.0
    post(ui, t="cardPress", id=card_id(ui, "command"), action="deny")
    ui.wire.said.clear()
    stand(ui, False)
    assert ui.wire.told("waiting") == [False]
    other = session.Session()
    session.register(other)
    try:
        show(ui, "command", other)               # 停在别的会话上的也算
        ui.wire.said.clear()
        stand(ui, True)
        stand(ui, False)
        assert ui.wire.told("waiting") == [False, True]
    finally:
        other.pending_confirm = None
        session.drop(other.key)


def test_a_background_card_stays_with_its_conversation(ui):  # noqa: F811
    other = session.Session()
    session.register(other)
    try:
        stand(ui, False)
        _holder, done = show(ui, "command", other)
        assert ui.wire.told("notify") and not ui.wire.told("emerge") and not done.is_set()
        assert other.pending_confirm is not None
    finally:
        other.pending_confirm = None
        session.drop(other.key)


def test_clicking_it_goes_to_that_conversation(ui, monkeypatch):  # noqa: F811
    loaded = []
    monkeypatch.setattr(ui, "_load_session", lambda sid: loaded.append(sid))
    other = session.Session()
    other.current_session_id = "20261224_000000"
    session.register(other)
    try:
        ui._desktop_notify(other, "done", "")
        ui.heard('{"noticed": true}')
        ui.heard('{"noticed": true}')
        assert loaded == ["20261224_000000"]
    finally:
        session.drop(other.key)


# ── 点 × ──

@pytest.fixture
def on_close(ui, isolated_memory, monkeypatch):  # noqa: F811
    monkeypatch.setattr(popups, "SETTLE_S", 0)
    prefs._save_ui_prefs({"别的": 1})
    return lambda how: prefs._save_ui_prefs({"别的": 1, "shell_on_close": how})


@pytest.mark.parametrize("pick,said", [("收进托盘", ("tuck", "close")), ("退出灵犀", ("go", "quit")), (None, None)])
@pytest.mark.parametrize("keep", [False, True])
def test_closing_asks(ui, on_close, answer, pick, said, keep):  # noqa: F811
    def choose(p):
        assert p.view["check"] and "还在运行" not in p.view["text"]
        if keep:
            post(ui, t="popupCheck", id=p.id, on=True)
        (click(ui, pick) if pick else close(ui))(p)
    answer(seen_then(ui, choose))
    ui.heard('{"closing": true}')
    assert outs(ui) == [("asking", "close")] + ([said] if said else [])
    kept = {"tuck": "tray", "go": "quit"}[said[0]] if keep and said else None
    assert prefs._load_ui_prefs() == {"别的": 1, **({"shell_on_close": kept} if kept else {})}, "不关了就什么也不记"
    assert ui.wire.told("closes") == ([kept] if kept else [])
    assert not ui.wire.told("balloon") and not ui.wire.told("notify"), "收起来不再冒提示"


def test_the_box_says_what_quitting_would_stop(ui, on_close, busy, answer):  # noqa: F811
    """框上写明了在跑什么，点退出就是答应中断，不再问第二遍；回车还是收进托盘。"""
    def look(p):
        assert "1 个后台命令还在运行" in p.view["text"] and p.view["buttons"][0]["look"] == "danger"
        click(ui, "退出灵犀")(p)
    answer(seen_then(ui, look))
    ui.heard('{"closing": true}')
    assert outs(ui) == [("asking", "close"), ("go", "quit")]
    ui.wire.said.clear()
    answer(seen_then(ui, enter(ui)))
    ui.heard('{"closing": true}')
    assert outs(ui)[-1] == ("tuck", "close")


def test_a_remembered_answer_is_used(ui, on_close, answer, monkeypatch):  # noqa: F811
    on_close("tray")
    ui.heard('{"closing": true}')
    on_close("quit")
    ui.heard('{"closing": true}')
    assert outs(ui) == [("tuck", "close"), ("go", "quit")] and ui.wire.ops("popup") == []
    monkeypatch.setattr(background, "list_snapshots", lambda **kw: [{"running": True}])
    answer(seen_then(ui, close(ui)))
    ui.heard('{"closing": true}')
    assert outs(ui)[-1] == ("asking", "quit"), "记住了退出，有在跑的照样先问"
    on_close("乱写的")
    assert ui._on_close() == "ask"
    ui.heard('{"ask_again": true}')
    assert prefs._load_ui_prefs()["shell_on_close"] == "ask" and ui.wire.told("closes")[-1] == "ask"


def test_when_the_page_cannot_ask_it_goes_to_the_tray(ui, on_close, answer):  # noqa: F811
    """页面崩了问不出来：收起来什么都不丢，绝不能当成选了退出。"""
    answer(lambda p: crash(ui))
    ui.heard('{"closing": true}')
    assert outs(ui) == [("asking", "close"), ("tuck", "close")] and "shell_on_close" not in prefs._load_ui_prefs()


# ── 退出、重启 ──

@pytest.mark.parametrize("how", ["quit", "restart"])
def test_with_nothing_running_it_goes_at_once(ui, how):  # noqa: F811
    """等着你确认的卡也有一个对话在跑；这里什么都没有。"""
    ui.heard(json.dumps({"out": how}))
    assert outs(ui) == [("go", how)] and ui.wire.ops("popup") == []


@pytest.mark.parametrize("how,yes", [("quit", "仍然退出"), ("restart", "仍然重启")])
def test_running_work_is_asked_about_on_the_page(ui, busy, answer, quits, monkeypatch, how, yes):  # noqa: F811
    monkeypatch.setattr(popups, "SETTLE_S", 0)
    a = answer(seen_then(ui, close(ui)), seen_then(ui, enter(ui)), seen_then(ui, click(ui, yes)))
    want = {"quit": ui.request_quit, "restart": ui.restart}[how]
    want()
    ui.heard(json.dumps({"out": how}))
    assert outs(ui) == [("asking", how)] * 2, "关掉、回车都是取消"
    assert a.views[0]["danger"] and "1 个后台命令还在运行" in a.views[0]["text"]
    assert ui.wire.told("front"), "窗口收着的话要拿出来"
    want()
    assert outs(ui)[-1] == ("go", how) and not quits, "这边不自己退，等外壳说"


def test_clicking_quit_again_and_again(ui, busy, answer):  # noqa: F811
    def again(p):
        for _ in range(4):
            ui.heard('{"out": "quit"}')
        assert ui.web_popups.desk.open == [p] and outs(ui) == [("asking", "quit")] * 5
        post(ui, t="popupClose", id=p.id)
    answer(again)
    ui.heard('{"out": "quit"}')
    assert "go" not in dict(outs(ui))


GONE = {"页面崩了": crash, "反复崩": crash_for_good, "一直没画出来": lambda w: w.web_popups._late.timeout.emit()}


@pytest.mark.parametrize("how", GONE)
@pytest.mark.parametrize("when", ["先没了", "问着的时候没的"])
def test_when_the_page_cannot_ask_the_shell_does(ui, busy, answer, how, when):  # noqa: F811
    if when == "先没了":
        GONE[how](ui)
    else:
        answer(lambda _p: GONE[how](ui))
    ui.heard('{"out": "quit"}')
    assert outs(ui) == [("asking", "quit"), ("outside", "quit")]
    said = next(m for m in ui.wire.said if m.get("out") == "outside")
    assert "1 个后台命令还在运行" in said["text"] and said["yes"] == "仍然退出" and said["title"]


def test_a_dialog_the_page_failed_to_draw_was_not_answered(ui, busy, answer):  # noqa: F811
    """网页画不出来会自己收掉它：没画好就收的，不是用户点的取消。"""
    answer(close(ui))
    ui.heard('{"out": "quit"}')
    assert outs(ui)[-1] == ("outside", "quit")


def test_a_cancel_after_it_was_drawn_is_a_cancel(ui, busy, answer):  # noqa: F811
    answer(seen_then(ui, close(ui)))
    ui.heard('{"out": "quit"}')
    assert outs(ui) == [("asking", "quit")]


def test_losing_the_shell_while_asking(ui, busy, answer, quits):  # noqa: F811
    answer(lambda _p: ui.close_down("外壳那头断开了"))
    ui.heard('{"out": "quit"}')
    assert quits and outs(ui) == [("asking", "quit")]
    ui.heard('{"out": "quit"}')
    assert outs(ui) == [("asking", "quit")], "已经在退了"


def test_a_waiting_card_means_work_is_running(ui, answer):  # noqa: F811
    """等着你确认的那个对话还没完：退出要先问，取消以后卡还在。"""
    sess, gate = session.get_active(), threading.Event()
    sess.last_worker = threading.Thread(target=gate.wait, args=(10,), daemon=True)
    sess.last_worker.start()
    try:
        _holder, done = show(ui, "command", sess)
        answer(seen_then(ui, close(ui)))
        ui.heard('{"out": "quit"}')
        assert outs(ui)[0] == ("asking", "quit") and ("go", "quit") not in outs(ui)
        assert not done.is_set() and ui._cards.open
    finally:
        gate.set()
        sess.last_worker = None


def test_the_page_cannot_ask_to_leave(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(QApplication, "quit", lambda *a: pytest.fail("退了"))
    for raw in ('{"out":"quit"}', '{"stand":[false,false]}', '{"t":"stand"}', '{"t":["cardPress"]}', '{"t":{"a":1},"action":["allow"]}'):
        ui.heard(json.dumps({"n": ui.chat_area._page_id, "post": raw}))
    assert outs(ui) == [] and ui.chat_area.presence.shown
