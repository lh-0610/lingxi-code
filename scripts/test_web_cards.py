"""等用户点的卡画在网页里（src/ui/web_cards.py + web/src/composer/Cards.tsx）：真主窗口、真 WebEngine 页面。

点击、按键发给网页那层控件，和真操作走同一条路。规则在 test_card_rules.py，组件的细节在 Cards.test.tsx；
这里看两边接得对不对，和换成网页以后才有的风险：迟到的点击、打字时弹出来、页面崩了、对话区藏着。
"""
import json
import os
import signal
import threading

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from src import config, permission_modes as pm, permission_rules, session
from test_card_window_rules import HOOKS, KINDS, PLAN, assert_let_go, show
from test_web_composer import CHAT, finish_run, ime, js, laid_out, press, sent, spin, text, texts, typing, ui, value, window  # noqa: F401

K = Qt.Key
CARD = "document.querySelector('.gate')"


@pytest.fixture(autouse=True)
def fresh(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    spin(lambda: js(ui, "performance.now() > 1"), what="页面")
    js(ui, "new Promise(r => 1) && 1")
    idle(ui)
    yield
    ui._cards.release_all()
    sess = session.get_active()
    ui._cards.release_docked(sess)
    sess.stop_flag = False
    pm.apply(sess, "manual")
    for allowed in (sess.command_prefix_allowlist, sess.edit_path_allowlist, sess.browser_origin_allowlist):
        allowed.clear()
    js(ui, "1")


def idle(w):
    """离上次按键够久了（「正在打字」按两秒算）：直接把页面的钟拨快，不真等。"""
    js(w, "(p => { const real = Performance.prototype.now; window.__skip = (window.__skip || 0) + 3000;"
          " if (!window.__real) window.__real = real; performance.now = () => window.__real.call(performance) + window.__skip; return 1; })()")


def settled(w):
    """卡弹出来了，而且过了刚弹出来那半秒（同样是把钟拨快；真等半秒的在 Cards.test.tsx 和双击那条）。"""
    spin(lambda: js(w, "!!document.querySelector('.gate')"), 5000, "卡弹出来")
    idle(w)


def pop(w, kind, sess=None, /, wait=True, **extra):
    holder, done = show(w, kind, sess or session.get_active(), **extra)
    if wait:
        settled(w)
    return holder, done


def tap(w, words, nth=0):
    """在写着 words 的按钮上真点一下（鼠标事件）。"""
    x, y = js(w, f"(b => {{ const r = b.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})"
                 f"([...document.querySelectorAll('.gate button')].filter(b => b.textContent.endsWith({words!r}))[{nth}])")
    target = w.chat_area.view.focusProxy()
    for kind, held in ((QEvent.Type.MouseButtonPress, Qt.LeftButton), (QEvent.Type.MouseButtonRelease, Qt.NoButton)):
        pos = QPointF(x, y)
        QApplication.sendEvent(target, QMouseEvent(kind, pos, target.mapToGlobal(pos), Qt.LeftButton, held, Qt.NoModifier))
    js(w, "1")
    js(w, "1")


def key(w, k, chars=""):
    press(w, k, chars)
    js(w, "1")
    js(w, "1")


def shown(w):
    return texts(w, ".chead b")


def card_id(w):
    return js(w, f"{CARD}.dataset.id")


def post(w, **event):
    """网页发来一条事件（迟到的、伪造的）。"""
    w.chat_area._channel.post(json.dumps(event))
    js(w, "1")


def has_keyboard(w):
    """快捷键归这张卡：焦点在卡上，或者（多数时候）焦点留在输入框里、由它代接。"""
    return js(w, f"{CARD}.matches(':focus, .keys')")


# ── 五种卡各走一遍 ──

class TestFiveCards:
    def test_command(self, ui):  # noqa: F811
        holder, done = pop(ui, "command", cwd="D:/p/sub", stdin="print('<b>x</b>')", rewrite="改写了\n前\n后", remember_key="git")
        assert shown(ui) == ["确认执行命令"] and texts(ui, ".ctext") == ["git status"]
        assert texts(ui, ".cstdin") == ["print('<b>x</b>')"] and texts(ui, ".cwas") == ["前\n后"] and texts(ui, ".gate > .cpath") == ["工作目录  D:/p/sub"]
        assert has_keyboard(ui)
        key(ui, K.Key_1, "1")
        assert done.is_set() and holder["allow"] is True and shown(ui) == [] and value(ui) == ""
        assert js(ui, "document.activeElement.id") == "input"

    def test_edit_with_a_comment(self, ui):  # noqa: F811
        holder, done = pop(ui, "edit")
        assert texts(ui, ".gate > .cpath") == ["a.py"] and texts(ui, ".s-del, .s-add") == ["-old\n", "+new\n"]
        js(ui, "(document.querySelector('.cfield').focus(), 1)")
        for ch in "use 1":
            press(ui, K(ord(ch.upper())), ch)
        key(ui, K.Key_Return, "\r")
        assert done.is_set() and holder["allow"] is False and holder["feedback"] == "use 1" and not session.get_active().stop_flag

    def test_refusing_stops_the_turn(self, ui):  # noqa: F811
        holder, done = pop(ui, "command")
        tap(ui, "拒绝")
        assert done.is_set() and holder["allow"] is False and session.get_active().stop_flag

    @pytest.mark.parametrize("kind", ["command", "edit"])
    def test_remembering(self, ui, kind):  # noqa: F811
        sess = session.get_active()
        holder, done = pop(ui, kind, remember_key="git")
        tap(ui, "允许并记住" if kind == "command" else "接受所有")
        assert done.is_set() and holder["allow"] is True and len(permission_rules.list_rules()) == 1
        assert (sess.command_prefix_allowlist, sess.edit_path_allowlist) == (({"git"}, set()) if kind == "command" else (set(), {"a.py"}))

    def test_question(self, ui):  # noqa: F811
        holder, done = pop(ui, "ask")
        assert texts(ui, ".aopt.on .alabel > span") == ["甲推荐"]
        key(ui, K.Key_2, "2")
        assert texts(ui, ".aopt.on .alabel > span") == ["乙"]
        key(ui, K.Key_3, "3")
        assert js(ui, "document.activeElement.className") == "cother"
        press(ui, K.Key_C, "c")
        js(ui, "1")
        assert texts(ui, ".aopt.on") == [], "写了「其他」就不算选了上面哪项"
        key(ui, K.Key_Return, "\r")
        assert done.is_set() and holder["answers"] == [{"picked": [], "other": "c"}]

    def test_plan(self, ui):  # noqa: F811
        sess = session.get_active()
        sess.agent_mode = "plan"
        holder, done = pop(ui, "plan")
        assert texts(ui, ".cplan strong") == ["限流"] and texts(ui, ".cplan li") == ["加中间件"]
        tap(ui, "自动")
        assert texts(ui, ".cmode.on") == ["自动"]
        key(ui, K.Key_Return, "\r")
        assert done.is_set() and holder["decision"] == "approve" and pm.current(sess) == "auto" and texts(ui, "#mode") == ["自动"]

    def test_enter_right_after_writing_on_the_plan_never_approves(self, ui):  # noqa: F811
        """写了意见马上回车：按钮状态还没跟上也按「按意见改」算。"""
        holder, done = pop(ui, "plan")
        js(ui, "(document.querySelector('.cfield').focus(), 1)")
        press(ui, K.Key_X, "x")
        press(ui, K.Key_Return, "\r")
        spin(done.is_set, 3000, "交了")
        assert holder["decision"] == "revise" and holder["feedback"] == "x"

    def test_project_hooks(self, ui, tmp_path):  # noqa: F811
        path = tmp_path / "hooks.json"
        path.write_text("{}", encoding="utf-8")
        run = r"<title>nul sub\pwn.bat & rem </title>pytest -q"
        holder, done = {"_session": session.get_active()}, threading.Event()
        ui._on_hooks_trust_request({**HOOKS, "path": str(path), "hooks": [{"label": "说完成之前", "name": "<b>t</b>", "run": run}]}, holder, done)
        settled(ui)
        assert texts(ui, ".crow > *") == ["说完成之前", "<b>t</b>", run]
        for k, ch in ((K.Key_Return, "\r"), (K.Key_Space, " "), (K.Key_1, "1"), (K.Key_3, "3")):
            key(ui, k, ch)
        assert not done.is_set() and shown(ui), "没有回车，也没有数字键"
        tap(ui, "查看 hooks.json")
        assert not done.is_set() and str(path) in str(ui.file_panel.paths()).replace("\\\\", "\\")
        tap(ui, "信任并运行")
        assert holder["decision"] == "trust"
        ui.file_panel.close_all()

    def test_from_a_worker_to_the_answer(self, ui):  # noqa: F811
        sess, out = session.get_active(), []

        def work():
            session.bind_thread(sess)
            try:
                out.append(ui.confirm_command("git log"))
                out.append(ui.confirm_command("git status"))         # 上一条点了「记住」：不再问
            finally:
                session.unbind_thread()
        t = threading.Thread(target=work, daemon=True)
        t.start()
        settled(ui)
        key(ui, K.Key_3, "3")
        t.join(5)
        assert out == [(True, ""), (True, "")] and sess.command_prefix_allowlist == {"git"}


# ── 迟到的、重复的、多给的点击 ──

class TestClicksThatMustNotCount:
    @pytest.mark.parametrize("how", ["decided", "replaced", "switched", "stopped"])
    def test_a_late_click_on_an_old_card(self, ui, how):  # noqa: F811
        a, b = session.get_active(), session.Session()
        holder, done = pop(ui, "command")
        old = card_id(ui)
        if how == "decided":
            tap(ui, "允许")
        elif how == "switched":
            session.set_active(b)
        elif how == "stopped":
            ui._cards.release_all()
        nxt, nxt_done = pop(ui, "command", b if how == "switched" else a, remember_key="git")
        try:
            assert card_id(ui) != old
            before = dict(holder)
            for action in ("allow", "remember", "deny"):
                post(ui, t="cardPress", id=old, action=action)
            assert not nxt_done.is_set() and "allow" not in nxt and holder == before | ({"allow": False} if how == "replaced" else {})
            assert not a.stop_flag and permission_rules.list_rules() == [] and shown(ui) == ["确认执行命令"]
        finally:
            session.set_active(a)

    def test_a_double_click_does_not_reach_the_next_card(self, ui):  # noqa: F811
        """点「允许」以后下一张紧接着弹在同一个位置：第二下不算，过了半秒再点才算。"""
        _first, first_done = pop(ui, "edit")
        tap(ui, "接受并写入")
        assert first_done.is_set()
        second, done = pop(ui, "edit", wait=False)
        js(ui, "1")
        tap(ui, "接受并写入")
        assert not done.is_set() and "allow" not in second
        spin(lambda: js(ui, "!document.querySelector('.settling')"), 3000, "真等过半秒")
        tap(ui, "接受并写入")
        assert second["allow"] is True

    @pytest.mark.parametrize("kind, extra", [
        ("command", {"destructive": True}), ("command", {"script_write": True}), ("command", {"kind": pm.KIND_HOOK_ASK}),
        ("command", {"remember_key": ""}), ("edit", {"_op": "delete"}), ("edit", {"_op": "outside"})])
    def test_an_option_the_card_did_not_offer(self, ui, kind, extra):  # noqa: F811
        """没给「记住」：按 3 没反应；网页硬报一个 remember，整个当没点，不变成「允许」。"""
        holder, done = pop(ui, kind, **extra)
        assert js(ui, f"{CARD}.querySelectorAll('.cbtn').length") == 2
        key(ui, K.Key_3, "3")
        for action in ("remember", "approve", "trust", "enter", "", None):
            post(ui, t="cardPress", id=card_id(ui), action=action)
        assert not done.is_set() and "allow" not in holder and shown(ui)
        key(ui, K.Key_Escape)
        assert holder["allow"] is False

    def test_answers_to_a_question_that_moved_on(self, ui):  # noqa: F811
        """题已经换了，迟到的选择、「下一题」不能落到新的题上。"""
        q = {"question": "？", "header": "题", "options": [{"label": "一"}, {"label": "二"}]}
        holder, done = {"_session": session.get_active()}, threading.Event()
        ui._on_ask_user_request([q, q], holder, done)
        settled(ui)
        form, i = ui._cards.open["ask"].form, card_id(ui)
        key(ui, K.Key_1, "1")
        key(ui, K.Key_Return, "\r")
        assert form.idx == 1
        post(ui, t="askPick", id=i, q=0, k=1)
        post(ui, t="askNext", id=i, q=0)
        post(ui, t="askOther", id=i, rev=0, text="旧的")
        assert form.picked == [[0], []] and form.other == ["", ""] and not form.warned and not done.is_set()


# ── 打字时弹出来 ──

class TestTypingWhenItPops:
    def test_what_you_are_typing_goes_on_in_the_box(self, ui):  # noqa: F811
        """正打着字弹出来：后面的 1、空格、回车都还是在打字，一个都不能变成放行。"""
        typing(ui, "run")
        press(ui, K.Key_Return, "\r")
        js(ui, "1")
        assert sent() == ["run"] and session.get_active().is_generating
        typing(ui, "then ")
        for kind in KINDS:
            holder, done = pop(ui, kind)
            assert not has_keyboard(ui)
            typing(ui, "1 ")
            assert not done.is_set() and shown(ui), kind
            ui._cards.release_all()
        assert text(ui) == "then " + "1 " * len(KINDS)
        holder, done = pop(ui, "plan")
        press(ui, K.Key_Return, "\r")
        js(ui, "1")
        assert not done.is_set() and text(ui) == "" and [it["text"] for it in session.get_active().input_queue["items"]] == ["then " + ("1 " * len(KINDS)).strip()]
        ui._cards.release_all()
        finish_run(ui)

    def test_an_empty_box_you_were_just_typing_in(self, ui):  # noqa: F811
        typing(ui, "a")
        press(ui, K.Key_Backspace)
        _holder, done = pop(ui, "command")
        assert not has_keyboard(ui)
        key(ui, K.Key_1, "1")
        assert not done.is_set() and text(ui) == "1"

    def test_a_card_right_after_sending_waits_for_a_click(self, ui):  # noqa: F811
        """刚按回车发出去、输入框空着，卡就来了：接着打的下一句（开头是 1）进输入框，不会变成放行。"""
        typing(ui, "go")
        press(ui, K.Key_Return, "\r")
        js(ui, "1")
        assert sent() == ["go"] and text(ui) == ""
        _holder, done = pop(ui, "command")
        assert not has_keyboard(ui)
        key(ui, K.Key_1, "1")
        assert not done.is_set() and text(ui) == "1"
        ui._cards.release_all()
        finish_run(ui)

    def test_clicking_the_card_gives_it_the_keyboard(self, ui):  # noqa: F811
        typing(ui, "half")
        holder, done = pop(ui, "command")
        assert js(ui, "getComputedStyle(document.querySelector('.nokeys')).display") != "none"
        x, y = js(ui, "(r => [r.x + 5, r.y + 5])(document.querySelector('.chead').getBoundingClientRect())")
        target = ui.chat_area.view.focusProxy()
        QTest.mouseClick(target, Qt.LeftButton, Qt.NoModifier, QPointF(x, y).toPoint())
        spin(lambda: has_keyboard(ui), 3000, "点了卡，键盘归它")
        assert js(ui, "getComputedStyle(document.querySelector('.nokeys')).display") == "none"
        key(ui, K.Key_1, "1")
        assert holder["allow"] is True and text(ui) == "half", "草稿原样还在"

    def test_keys_in_the_first_half_second_do_nothing(self, ui):  # noqa: F811
        _holder, done = pop(ui, "command", wait=False)
        js(ui, "1")
        assert has_keyboard(ui)
        for _ in range(3):
            key(ui, K.Key_1, "1")
        assert not done.is_set() and value(ui) == ""

    def test_a_letter_goes_back_to_the_box(self, ui):  # noqa: F811
        _holder, done = pop(ui, "command")
        typing(ui, "hi 1")
        assert text(ui) == "hi 1" and not done.is_set() and not has_keyboard(ui)

    def test_chinese_goes_on_from_the_first_letter(self, ui):  # noqa: F811
        """卡拿着快捷键时接着打中文：系统照样开着输入法，第一个拼音就在选字，不会先漏一个英文字母；选字时的回车不算。"""
        _holder, done = pop(ui, "command")
        view = ui.chat_area.view.focusProxy()
        assert has_keyboard(ui) and view.inputMethodQuery(Qt.InputMethodQuery.ImEnabled), "焦点在卡上的话这里是关的"
        ime(ui, "ni")
        js(ui, "1")
        assert js(ui, "document.activeElement.id") == "input" and not has_keyboard(ui)
        key(ui, K.Key_Return, "\r")
        ime(ui, "", "你")
        key(ui, K.Key_1, "1")
        assert text(ui) == "你1" and not done.is_set() and shown(ui) and sent() == []

    def test_after_clicking_the_card_too(self, ui):  # noqa: F811
        """发完马上来的卡要点一下才接快捷键：点过以后也一样，1 算数，改打中文也不漏字。"""
        typing(ui, "a")
        press(ui, K.Key_Backspace)
        for turn in ("ime", "press"):
            holder, done = pop(ui, "command", wait=turn == "ime")
            if turn == "press":                          # 刚按过键：先不给
                spin(lambda: js(ui, "!!document.querySelector('.gate') && !document.querySelector('.settling')"), 3000, "真等过半秒")
                assert not has_keyboard(ui)
            x, y = js(ui, "(r => [r.x + 5, r.y + 5])(document.querySelector('.chead').getBoundingClientRect())")
            QTest.mouseClick(ui.chat_area.view.focusProxy(), Qt.LeftButton, Qt.NoModifier, QPointF(x, y).toPoint())
            spin(lambda: has_keyboard(ui) and js(ui, "document.activeElement.id") == "input", 3000, "还是由输入框代接")
            if turn == "ime":
                ime(ui, "ni")
                ime(ui, "", "你")
                js(ui, "1")
                assert text(ui) == "你" and not done.is_set()
                ui._cards.release_all()
                press(ui, K.Key_Backspace)
                js(ui, "1")
            else:
                key(ui, K.Key_1, "1")
                assert holder["allow"] is True and text(ui) == ""

    def test_typing_elsewhere_in_the_window_is_left_alone(self, ui):  # noqa: F811
        box = QLineEdit(ui)
        box.show()
        box.setFocus()
        try:
            _holder, done = pop(ui, "command")
            assert ui.focusWidget() is box and not has_keyboard(ui)
            QTest.keyClick(box, K.Key_1)
            assert box.text() == "1" and not done.is_set()
        finally:
            box.deleteLater()


# ── 卡跟着会话走、停止、关窗 ──

class TestSessions:
    def test_half_filled_cards_come_back_after_switching(self, ui):  # noqa: F811
        a, b = session.get_active(), session.Session()
        try:
            holder, done = pop(ui, "command")
            js(ui, "(document.querySelector('.cfield').focus(), 1)")
            for ch in "later":
                press(ui, K(ord(ch.upper())), ch)
            js(ui, "1")
            first = card_id(ui)
            session.set_active(b)
            assert shown(ui) == [] and not done.is_set() and a.pending_confirm[0] == "command"
            session.set_active(a)
            settled(ui)
            assert card_id(ui) != first and js(ui, "document.querySelector('.cfield').value") == "later"
            tap(ui, "拒绝")
            assert holder["feedback"] == "later" and not a.stop_flag and not b.stop_flag
        finally:
            session.set_active(a)

    def test_background_request_shows_when_you_get_there(self, ui):  # noqa: F811
        a, b = session.get_active(), session.Session()
        holder, done = show(ui, "edit", b)
        assert shown(ui) == [] and b.pending_confirm is not None
        try:
            session.set_active(b)
            settled(ui)
            assert shown(ui) == ["确认应用修改"]
            tap(ui, "拒绝")
            assert done.is_set() and b.stop_flag and not a.stop_flag, "停的是发起请求的会话"
        finally:
            session.set_active(a)

    @pytest.mark.parametrize("kind", KINDS)
    @pytest.mark.parametrize("how", ["stop", "close"])
    def test_stopping_and_closing_let_it_go(self, ui, kind, how):  # noqa: F811
        typing(ui, "one")
        press(ui, K.Key_Return, "\r")
        js(ui, "1")
        holder, done = pop(ui, kind)
        if how == "stop":
            ui.entry.setFocus()
            js(ui, "1")                               # 焦点和按键走两条路：先等焦点到了输入框，不然 Esc 落在卡上算拒绝
            key(ui, K.Key_Escape)                     # 输入框里按 Esc：停止
            spin(lambda: not session.get_active().is_generating, 3000, "停止")
        else:
            ui.close()
            ui.show()
        assert_let_go(kind, holder, done)
        assert shown(ui) == [] and permission_rules.list_rules() == []
        finish_run(ui)

    def test_clearing_the_messages_does_not_drop_the_card(self, ui):  # noqa: F811
        """切会话会清消息区：排着没发出去的操作里，卡不能跟着丢。"""
        show(ui, "command", session.get_active())
        ui.chat_area.clear()
        settled(ui)

    def test_you_are_told_and_the_window_comes_up(self, ui, monkeypatch):  # noqa: F811
        told = []
        for name in ("show", "raise_", "activateWindow"):
            monkeypatch.setattr(ui, name, lambda name=name: told.append(name))
        monkeypatch.setattr(ui, "_desktop_notify", lambda sess, kind, detail="": told.append((sess, kind, detail)))
        pop(ui, "command")
        assert told == [(session.get_active(), "confirm", "git status"), "show", "raise_", "activateWindow"], "先判断在不在前面，再叫窗口"


# ── 页面崩了、没反应 ──

def kill_page(w):
    """真把渲染进程杀掉。"""
    view = w.chat_area
    view._ready = False
    os.kill(view._page.renderProcessPid(), signal.SIGTERM)


class TestPageTrouble:
    @pytest.fixture(autouse=True)
    def recover(self, ui):  # noqa: F811
        yield
        w = ui.chat_area
        if ui.web_composer.cards.lost or not w._ready:
            w._ready = False
            w.reload()
        spin(lambda: w._ready and not ui.web_composer.cards.lost, 20000, "页面恢复")
        w._crashes.clear()
        idle(ui)

    def test_a_crash_brings_the_same_card_back(self, ui):  # noqa: F811
        holder, done = pop(ui, "command")
        post(ui, t="cardText", id=card_id(ui), text="写了一半")
        kill_page(ui)
        spin(lambda: ui.chat_area._ready, 20000, "重新加载")
        settled(ui)
        assert not done.is_set() and "allow" not in holder, "页面没了不算点过"
        assert texts(ui, ".ctext") == ["git status"] and js(ui, "document.querySelector('.cfield').value") == "写了一半"
        assert not has_keyboard(ui), "重来以后不抢键盘"
        tap(ui, "允许")
        assert holder["allow"] is True and holder["feedback"] == "写了一半"

    def test_a_replaced_page_brings_it_back_too(self, ui):  # noqa: F811
        _holder, done = pop(ui, "ask")
        key(ui, K.Key_2, "2")
        ui.chat_area._page.runJavaScript("location.href='about:blank'")
        spin(lambda: not ui.chat_area._ready, 10000, "页面被换掉")
        spin(lambda: ui.chat_area._ready, 20000, "重新加载")
        settled(ui)
        assert not done.is_set() and texts(ui, ".aopt.on .alabel > span") == ["乙"]

    def test_crashing_again_and_again_ends_on_qt_cards(self, ui):  # noqa: F811
        """反复崩、不再重来：同一张卡改用 Qt 画，点得了确认，也点得了停止；重新加载以后换回来。"""
        holder, done = pop(ui, "command", remember_key="git")
        post(ui, t="cardText", id=card_id(ui), text="别急")
        ui.chat_area._crashes = [__import__("time").monotonic()] * 3
        kill_page(ui)
        spin(lambda: ui.web_composer.cards.lost, 10000, "放弃网页")
        QApplication.processEvents()
        assert not done.is_set() and ui.command_confirm_bar.isVisible() and ui.command_confirm_text.toPlainText() == "git status"
        assert ui.command_confirm_feedback.text() == "别急" and ui.page_lost_bar.isVisible() and ui._cmd_remember_btn.isVisible()
        ui.page_lost_bar.reload_btn.click()
        spin(lambda: ui.chat_area._ready, 20000, "重新加载")
        settled(ui)
        assert not ui.command_confirm_bar.isVisible() and not ui.page_lost_bar.isVisible() and not done.is_set()
        assert js(ui, "document.querySelector('.cfield').value") == "别急", "写了一半的意见两边都在"
        tap(ui, "拒绝")
        assert holder["allow"] is False and holder["feedback"] == "别急"

    @pytest.mark.parametrize("kind", KINDS)
    def test_without_a_page_new_cards_are_qt_ones(self, ui, kind):  # noqa: F811
        ui.chat_area.page_lost.emit("测试")
        holder, done = show(ui, kind, session.get_active())
        QApplication.processEvents()
        bar = {"command": "command_confirm_bar", "edit": "edit_confirm_bar", "ask": "ask_user_bar", "plan": "plan_bar", "hooks_trust": "hook_trust_bar"}[kind]
        bar = getattr(ui, bar)
        assert bar.isVisible() and ui.focusWidget() is not bar, "备用卡也不抢键盘：页面可能只是慢，用户还在打字"
        QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, QPointF(4, 4).toPoint())
        assert ui.focusWidget() is bar, "点一下卡就归它"
        QTest.keyClick(ui.focusWidget(), K.Key_Escape)
        assert done.is_set() and not holder.get("allow") and holder.get("decision") in (None, "cancel", "skip")

    def test_you_can_stop_without_a_page(self, ui):  # noqa: F811
        typing(ui, "one")
        press(ui, K.Key_Return, "\r")
        js(ui, "1")
        ui.chat_area.page_lost.emit("测试")
        holder, done = show(ui, "edit", session.get_active())
        ui.page_lost_bar.stop_btn.click()
        assert_let_go("edit", holder, done)
        assert not session.get_active().is_generating
        finish_run(ui)

    def test_a_page_that_never_draws_the_card(self, ui, monkeypatch):  # noqa: F811
        """页面还在、但卡没画出来：等一阵改用 Qt 的；后来画出来了再换回去。"""
        cards = ui.web_composer.cards
        real = ui.web_composer.send
        monkeypatch.setattr(cards._wait, "start", lambda: None)
        monkeypatch.setattr(ui.web_composer, "send", lambda *op: None if op[0] == "waitCards" else real(*op))
        _holder, done = show(ui, "command", session.get_active())
        js(ui, "1")
        cards._wait.timeout.emit()
        QApplication.processEvents()
        assert cards.lost and ui.command_confirm_bar.isVisible() and not done.is_set()
        monkeypatch.undo()
        post(ui, t="cardDrawn", id=ui._cards.open["command"].id)
        settled(ui)
        assert not cards.lost and not ui.command_confirm_bar.isVisible() and shown(ui) == ["确认执行命令"]

    def test_a_drawn_card_stops_the_clock(self, ui):  # noqa: F811
        pop(ui, "command")
        cards = ui.web_composer.cards
        assert not cards._wait.isActive() and cards._undrawn == set()


# ── 对话区藏着（浏览器放大）、窗口小 ──

class TestAround:
    def test_the_banner_while_the_browser_is_expanded(self, ui, monkeypatch):  # noqa: F811
        """放大时对话区藏着：面板顶上照样提示，卡照样画好；决出了提示收掉。"""
        panel = ui.file_panel
        monkeypatch.setattr(panel, "has_browser", lambda: True)
        monkeypatch.setattr(panel, "paths", lambda: ["x"])
        panel.setVisible(True)
        ui._set_browser_expanded(True)
        try:
            assert ui._browser_expanded and not ui.chat_area.isVisible()
            holder, done = show(ui, "command", session.get_active())
            assert panel.banner_kind() == "confirm" and panel.is_expanded(), "只提示，不自己变回布局"
            cards = ui.web_composer.cards
            spin(lambda: not cards._undrawn, 5000, "藏着也画得出来，不会误判成页面坏了")
            ui._set_browser_expanded(False)
            settled(ui)
            tap(ui, "允许")
            assert done.is_set() and holder["allow"] is True and panel.banner_kind() == ""
            panel.setVisible(True)
            ui._set_browser_expanded(True)
            assert ui._browser_expanded
            show(ui, "ask", session.get_active())
            assert panel.banner_kind() == "confirm"
            ui._cards.release_all()
            assert panel.banner_kind() == ""
        finally:
            ui._set_browser_expanded(False)
            monkeypatch.undo()
            panel.setVisible(False)

    @pytest.mark.parametrize("size", [(1100, 760), (600, 420)])
    @pytest.mark.parametrize("kind", ["command", "edit", "plan", "hooks_trust", "ask"])
    def test_everything_long_can_be_scrolled_to(self, ui, size, kind):  # noqa: F811
        """长命令、大差异：按钮和输入框始终在窗口里，中间那块滚得到最后一行。"""
        sess, done = session.get_active(), threading.Event()
        many = [f"line {i}" for i in range(400)]
        ui.resize(*size)
        try:
            {"command": lambda: ui._on_confirm_request("\n".join(many), {"_session": sess, "stdin": "\n".join(many)}, done),
             "edit": lambda: ui._on_edit_confirm_request("a.py", "\n".join("+" + x for x in many), {"_session": sess}, done),
             "plan": lambda: ui._on_plan_request({**PLAN, "plan": "\n".join(f"{i}. {x}" for i, x in enumerate(many, 1))}, {"_session": sess}, done),
             "hooks_trust": lambda: ui._on_hooks_trust_request({"path": "p", "hooks": [{"label": "l", "name": "n", "run": "x" * 900}] * 8}, {"_session": sess}, done),
             "ask": lambda: ui._on_ask_user_request([{"question": "？", "header": "h", "options": [{"label": "很长" * 60, "description": "说明" * 80}] * 6}],
                                                    {"_session": sess}, done)}[kind]()
            settled(ui)
            laid_out(ui)
            box = {"command": ".cbody", "edit": ".cbody", "plan": ".cplan", "hooks_trust": ".crows", "ask": ".aopts"}[kind]
            got = js(ui, f"""(() => {{ const c = {CHAT}, e = document.querySelector({box!r}); e.scrollTop = 1e9; const last = e.lastElementChild.getBoundingClientRect(), r = e.getBoundingClientRect();
                return {{scrolls: e.scrollHeight > e.clientHeight, end: last.bottom <= r.bottom + 14,
                         inside: [...document.querySelectorAll('.gate .cbtn, .chead, .frame')].every(x => {{ const b = x.getBoundingClientRect(); return b.top >= c.top && b.bottom <= c.bottom && b.right <= c.right; }})}}; }})()""")
            assert got == {"scrolls": True, "end": True, "inside": True}
        finally:
            ui._cards.release_all()
            ui.resize(1100, 760)

    @pytest.mark.parametrize("kind", KINDS)
    def test_card_fills_the_column_like_the_box_does(self, ui, kind):  # noqa: F811
        """和输入框左右对齐、标题那行撑满。样式名撞上消息区的过（.wait）：内容全挤在中间，功能测试看不出来。"""
        pop(ui, kind)
        got = js(ui, "(b => [b('.gate'), b('.frame'), b('.chead'), b('.cfoot')])(s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.right]; })")
        assert got[0] == got[1] and got[2] == got[3] == [got[0][0] + 17, got[0][1] - 17]
        taken = js(ui, """(() => { const mine = new Set(['on', 'warn', 'done', 'main', 'ic', 'md', 'code', 'code-head', 'ib']);
            const used = new Set([...document.querySelectorAll('.gate, .gate *')].flatMap(e => [...e.classList]).filter(c => !mine.has(c)));
            const rules = [...document.styleSheets[0].cssRules].map(r => r.selectorText || ''), first = rules.findIndex(s => s.includes('.gates'));
            return [...used].filter(c => rules.slice(0, first).some(s => new RegExp('(^|[ ,>])\\\\.' + c + '(?![\\\\w-])').test(s))); })()""")
        assert taken == [], "卡里用的样式名，前面的样式表里已经有了"

    def test_theme_reaches_the_card(self, ui):  # noqa: F811
        from src.ui.theme import THEMES
        pop(ui, "command")
        try:
            for _ in range(2):
                ui._toggle_theme()
                assert js(ui, "getComputedStyle(document.documentElement).getPropertyValue('--badge-warn-bg')") == THEMES[ui.theme]["badge_warn_bg"]
                assert shown(ui) == ["确认执行命令"]
        finally:
            js(ui, "1")
