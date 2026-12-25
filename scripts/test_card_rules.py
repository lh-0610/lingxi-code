"""等用户点的卡的规则（src/control/cards.py 等）：不起窗口，用假界面走。

谁能放行、能不能记住、记到哪里、卡归哪个会话、什么时候算拒绝，还有「网页报回来的点击算不算数」。
真窗口里的见 test_card_window_rules.py，网页画成什么样、键盘归谁见 test_web_cards.py。
"""
import threading

import pytest

from src import config, permission_modes as pm, permission_rules, session
from src.control import card_view, cards
from src.control.remote_confirm import (
    _finish_remote_confirm, _pending_remote_confirms, _register_remote_confirm, _resolve_remote_confirm)
from test_chat_control import FakeUI

ORIGIN = "http://localhost:5173"
QUESTIONS = [
    {"question": "用哪个库？", "header": "库", "options": [{"label": "甲", "recommended": True}, {"label": "乙"}, {"label": "丙"}]},
    {"question": "要哪些表？", "header": "表", "multi_select": True, "options": [{"label": "users"}, {"label": "orders"}]}]
REQUESTS = {
    "command": ("git status",), "edit": ("a.py", "-old\n+new"), "ask": (QUESTIONS,),
    "plan": ({"title": "限流", "plan": "1. 加中间件", "mode": "auto"},),
    "hooks_trust": ({"path": "h.json", "hooks": [{"label": "改完文件后", "name": "x", "run": "ruff"}]},)}
KINDS = tuple(REQUESTS)


class CardUI(FakeUI):
    """假界面：弹过、收过哪些卡都记下来；worker 推来的卡在 until / settle 里才交给确认台。"""

    def __init__(self):
        super().__init__()
        self.desk = self.control.cards
        self.shown, self.hidden = [], []

    def show_card(self, card):
        self.shown.append(card)

    def hide_card(self, card):
        self.hidden.append(card)

    def handle(self, event, args):
        if event == "card_decided":
            self.desk.dismiss_decided()
        elif event.startswith("card_"):
            *request, holder, done = args
            self.desk.request(event.removeprefix("card_"), tuple(request), holder, done)
        else:
            super().handle(event, args)

    def ask(self, kind, sess, /, **extra):
        holder, done = {"_session": sess, **extra}, threading.Event()
        self.desk.request(kind, REQUESTS[kind], holder, done)
        return holder, done

    def say(self, name):
        return [c[1:] for c in self.calls if c[0] == name]


@pytest.fixture
def ui(isolated_memory, monkeypatch):
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    return CardUI()


@pytest.fixture
def two(ui):
    a, b = session.Session(), session.Session()
    session.register(a), session.register(b)
    session.set_active(a)
    yield ui, a, b
    session.drop(a.key), session.drop(b.key)


def let_go(kind, holder, done):
    return done.is_set() and not holder.get("allow") and not {"answers", "decision"} & set(holder) and (
        kind not in ("command", "edit") or holder["allow"] is False)


def in_worker(ui, sess, call):
    """在绑着 sess 的工作线程里调 call(desk)；卡弹出来（或停靠好）才返回。"""
    out = []

    def work():
        session.bind_thread(sess)
        try:
            out.append(call(ui.desk))
        finally:
            session.unbind_thread()
    t = threading.Thread(target=work, daemon=True)
    t.start()
    assert ui.until(lambda: sess.pending_confirm or out or any(c.holder["_session"] is sess for c in ui.desk.open.values()))
    return t, out


# ── 没点过的卡 ──

class TestLettingGo:
    @pytest.mark.parametrize("kind", KINDS)
    def test_replaced_by_the_same_session(self, two, kind):
        ui, a, _b = two
        old, old_done = ui.ask(kind, a)
        _new, new_done = ui.ask(kind, a)
        assert let_go(kind, old, old_done) and not new_done.is_set() and not a.stop_flag
        assert len(ui.shown) == 2 and ui.hidden == ui.shown[:1] and ui.desk.open[kind] is ui.shown[1]

    @pytest.mark.parametrize("kind", KINDS)
    def test_replaced_while_docked(self, two, kind):
        """停靠着的也一样：同一个后台会话又来一条，前一条的 worker 不能一直等下去。"""
        ui, _a, b = two
        old, old_done = ui.ask(kind, b)
        _new, new_done = ui.ask(kind, b)
        assert let_go(kind, old, old_done) and not new_done.is_set() and b.pending_confirm[-1] is new_done

    @pytest.mark.parametrize("kind", KINDS)
    def test_release_all_and_release_docked(self, two, kind):
        ui, a, b = two
        shown, docked = ui.ask(kind, a), ui.ask(kind, b)
        ui.desk.release_all()
        assert let_go(kind, *shown) and not docked[1].is_set(), "别的会话停靠着的不跟着放"
        ui.desk.release_docked(b)
        assert let_go(kind, *docked) and b.pending_confirm is None and ui.desk.open == {}

    @pytest.mark.parametrize("kind", KINDS)
    def test_a_card_that_cannot_be_drawn_is_not_consent(self, two, monkeypatch, kind):
        ui, a, _b = two
        monkeypatch.setattr(ui, "show_card", lambda card: 1 / 0)
        assert let_go(kind, *ui.ask(kind, a)) and ui.desk.open == {}

    def test_one_card_that_will_not_fold_does_not_hold_up_the_rest(self, two, monkeypatch):
        """关窗时几张卡一起放：收第一张出了错，后面的照样放掉，不然它们的 worker 一直等着。"""
        ui, a, _b = two
        asked = [(kind, *ui.ask(kind, a)) for kind in KINDS]
        monkeypatch.setattr(ui, "hide_card", lambda card: 1 / 0)
        ui.desk.release_all()
        assert all(let_go(*x) for x in asked) and ui.desk.open == {}


# ── 卡跟着会话走 ──

class TestSessions:
    @pytest.mark.parametrize("kind", KINDS)
    def test_background_request_waits_on_its_own_session(self, two, kind):
        ui, a, b = two
        holder, done = ui.ask(kind, b)
        assert ui.shown == [] and b.pending_confirm == (kind, *REQUESTS[kind], holder, done) and not done.is_set()
        assert ui.say("refresh_sessions") and not ui.say("bring_to_front")
        assert ui.say("notify_waiting")[0][:2] == (b, "ask" if kind == "ask" else "confirm")
        session.set_active(b)
        ui.desk.switched(b)
        ui.settle(0.02)
        assert [c.holder for c in ui.shown] == [holder] and b.pending_confirm is None and a.pending_confirm is None

    def test_half_filled_cards_come_back_as_they_were(self, two):
        ui, a, b = two
        for kind in KINDS:
            session.set_active(a)
            holder, done = ui.ask(kind, a)
            form = ui.shown[-1].form
            if kind == "ask":
                form.pick(2), form.go(1), form.write_other("audit")
            elif kind != "hooks_trust":
                form.feedback = "写了一半"
            if kind == "plan":
                form.mode = "accept_edits"
            session.set_active(b)
            ui.desk.switched(b)
            assert ui.desk.open == {} and not done.is_set() and a.pending_confirm[0] == kind, kind
            session.set_active(a)
            ui.desk.switched(a)
            ui.settle(0.02)
            back = ui.desk.open[kind]
            assert back.form is form and set(holder) == {"_session"}, "填了一半的不当结果写出去"
            ui.desk.release_all()
        assert form.feedback == "" and ui.shown[-1].kind == "hooks_trust"

    def test_decided_while_docked_is_not_shown_again(self, two):
        ui, _a, b = two
        _holder, done = ui.ask("command", b)
        done.set()
        session.set_active(b)
        ui.desk.show_docked()
        assert ui.shown == [] and b.pending_confirm is None

    def test_refusal_stops_the_session_that_asked(self, two):
        """拒绝停的是发起请求的会话；卡显示着时前台被直接换掉（没走 switched）也不会停错。"""
        ui, a, b = two
        for kind in ("command", "edit"):
            a.stop_flag = False
            holder, _done = ui.ask(kind, a)
            session.set_active(b)
            ui.desk.confirm(kind, False)
            assert holder["allow"] is False and a.stop_flag and not b.stop_flag
            session.set_active(a)

    def test_refusal_with_a_comment_goes_on(self, two):
        ui, a, _b = two
        holder, _done = ui.ask("command", a)
        ui.shown[-1].form.feedback = "  换 pnpm  "
        ui.desk.confirm("command", False)
        assert holder["feedback"] == "换 pnpm" and not a.stop_flag

    def test_plan_choices(self, two):
        ui, a, b = two
        for sess in (a, b):
            sess.agent_mode = "plan"
        holder, done = ui.ask("plan", a)
        ui.desk.decide_plan("revise")
        assert not done.is_set(), "没写意见：什么都不做"
        ui.shown[-1].form.feedback = "用环境变量"
        ui.desk.decide_plan("revise")
        assert holder["decision"] == "revise" and holder["feedback"] == "用环境变量" and a.agent_mode == "plan"
        holder, _done = ui.ask("plan", a)
        ui.desk.decide_plan("cancel")
        assert holder["decision"] == "cancel" and a.stop_flag
        holder, _done = ui.ask("plan", a)
        ui.desk.decide_plan("approve")
        assert holder["mode"] == "auto" and pm.current(a) == "auto" and b.agent_mode == "plan" and ui.say("sync_mode")


# ── 能不能记住、记到哪里 ──

class TestRemember:
    @pytest.mark.parametrize("holder", [
        {"destructive": True, "remember_key": "git"}, {"script_write": True, "remember_key": "python"},
        {"kind": pm.KIND_HOOK_ASK, "remember_key": "git"}, {"remember_key": ""},
        {"kind": pm.KIND_BROWSER, "destructive": True, "browser_origin": ORIGIN}])
    def test_commands_without_the_option(self, two, holder):
        """没给「记住」的卡：带着 remember 来也只放行这一次，什么都不记。"""
        ui, a, _b = two
        ui.ask("command", a, **holder)
        assert card_view.offered(ui.shown[-1]) == {"allow", "deny"}
        ui.desk.confirm("command", True, remember=True)
        assert not (a.command_prefix_allowlist or a.browser_origin_allowlist or a.browser_open_allowlist)
        assert permission_rules.list_rules() == []

    @pytest.mark.parametrize("path, op, given", [
        ("a.py", "edit", True), ("a.py", "copy", True), ("a.py", "delete", False), ("a.py", "move", False),
        ("C:/x/a.docx", "outside", False), ("(patch)", "edit", False), ("", "edit", False)])
    def test_edits(self, two, path, op, given):
        ui, a, _b = two
        ui.desk.request("edit", (path, "+x"), {"_session": a, "_op": op}, threading.Event())
        assert ("remember" in card_view.offered(ui.shown[-1])) is given
        ui.desk.confirm("edit", True, remember=True)
        assert a.edit_path_allowlist == ({path} if given else set()) and len(permission_rules.list_rules()) == given

    @pytest.mark.parametrize("action, mine, other", [
        ("open", "browser_open_allowlist", "browser_origin_allowlist"),
        ("interact", "browser_origin_allowlist", "browser_open_allowlist")])
    def test_browser_origins_stay_in_the_session(self, two, action, mine, other):
        ui, a, b = two
        ui.ask("command", a, kind=pm.KIND_BROWSER, destructive=False, remember_key="", browser_origin=ORIGIN, browser_action=action)
        ui.desk.confirm("command", True, remember=True)
        assert getattr(a, mine) == {ORIGIN} and getattr(a, other) == set() and getattr(b, mine) == set()
        assert permission_rules.list_rules() == [] and a.command_prefix_allowlist == set()

    @pytest.mark.parametrize("kind", ["command", "edit"])
    def test_rules_go_to_the_project_that_asked(self, two, tmp_path, kind):
        ui, a, b = two
        a.project, b.project = str(tmp_path / "a"), str(tmp_path / "b")
        ui.ask(kind, a, remember_key="git")
        session.set_active(b)                       # 点的时候前台已经是别的项目
        ui.desk.confirm(kind, True, remember=True)
        allows = {"command": lambda p: permission_rules.allows_command("git", p),
                  "edit": lambda p: permission_rules.allows_edit("a.py", p)}[kind]
        assert allows(a.project) and not allows(b.project)


# ── 网页报回来的点击 ──

class TestPresses:
    ALL = ("allow", "deny", "remember", "approve", "revise", "cancel", "enter", "trust", "skip", "view", "next", "prev", "", None)

    def test_every_showing_has_its_own_number(self, two):
        ui, a, b = two
        ui.ask("command", a)
        first = ui.shown[-1].id
        session.set_active(b)
        ui.desk.switched(b)
        session.set_active(a)
        ui.desk.switched(a)
        ui.settle(0.02)
        assert len(ui.shown) == 2 and ui.shown[-1].id != first, "同一个请求切走再回来也换编号"
        assert ui.desk.find(first) is None and ui.desk.find(ui.shown[-1].id) is ui.shown[-1]

    @pytest.mark.parametrize("late", ["decided", "replaced", "docked", "released"])
    def test_late_clicks_reach_nothing(self, two, late):
        """旧卡的迟到点击、重复点击、被取代的卡、切走后才到的点击：都落不到别的请求上。"""
        ui, a, b = two
        holder, done = ui.ask("command", a)
        old = ui.shown[-1].id
        if late == "decided":
            assert ui.desk.press(old, "deny")
        elif late == "docked":
            session.set_active(b)
            ui.desk.switched(b)
        elif late == "released":
            ui.desk.release_all()
        before = dict(holder)
        nxt, nxt_done = ui.ask("command", b if late == "docked" else a)
        if late == "replaced":
            before["allow"] = False
        for action in self.ALL:
            assert ui.desk.press(old, action) is False
        assert holder == before | ({"_draft": holder["_draft"]} if late == "docked" else {})
        assert not nxt_done.is_set() and "allow" not in nxt and done.is_set() is (late != "docked")

    @pytest.mark.parametrize("kind", KINDS)
    def test_options_the_card_does_not_have_count_as_nothing(self, two, kind):
        """报了一个这张卡没给的选项：整个当没点，不降级成「允许」。"""
        ui, a, _b = two
        holder, done = ui.ask(kind, a, destructive=True, _op="delete")
        card = ui.shown[-1]
        given = card_view.offered(card)
        assert "remember" not in given and "revise" not in given, "没写意见时「按意见改」点不了"
        for action in set(self.ALL) - given:
            assert ui.desk.press(card.id, action) is False
        assert not done.is_set() and not {"allow", "decision", "answers"} & set(holder) and not a.stop_flag
        assert ui.desk.open[kind] is card

    def test_each_option_does_what_it_says(self, two):
        ui, a, _b = two

        def press(kind, action, **extra):
            holder, done = ui.ask(kind, a, **extra)
            assert ui.desk.press(ui.shown[-1].id, action) and done.is_set()
            return holder
        assert press("command", "allow")["allow"] is True and not a.command_prefix_allowlist
        assert press("command", "remember", remember_key="git")["allow"] is True and a.command_prefix_allowlist == {"git"}
        assert press("edit", "deny")["allow"] is False and a.stop_flag
        assert press("hooks_trust", "trust")["decision"] == "trust"
        assert press("hooks_trust", "skip")["decision"] == "skip"
        assert press("plan", "enter")["decision"] == "approve"
        assert press("ask", "skip")["answers"] == [None, None]

    def test_enter_on_the_plan_follows_what_is_written(self, two):
        """按 Enter 时写没写意见由这边看：网页的按钮状态还没跟上时，写了意见也不能变成批准。"""
        ui, a, _b = two
        holder, _done = ui.ask("plan", a)
        ui.shown[-1].form.feedback = "别动 config"
        assert ui.desk.press(ui.shown[-1].id, "enter")
        assert holder["decision"] == "revise" and holder["feedback"] == "别动 config"

    def test_looking_at_the_hooks_file_decides_nothing(self, two):
        ui, a, _b = two
        _holder, done = ui.ask("hooks_trust", a)
        assert ui.desk.press(ui.shown[-1].id, "view") and not done.is_set() and ui.say("open_file") == [("h.json", None)]


# ── 提问卡填到哪了 ──

class TestAskForm:
    def test_walking_and_the_one_warning(self, two):
        ui, a, _b = two
        holder, done = ui.ask("ask", a)
        card = ui.shown[-1]
        assert card.form.picked == [[0], []] and not card.form.next() and card.form.idx == 1
        assert ui.desk.press(card.id, "next") and not done.is_set() and card.form.warned, "第 2 题没答：提醒一次"
        assert card_view.describe(card)["warn"] and "再按一次提交" in card_view.describe(card)["hint"]
        assert ui.desk.press(card.id, "next") and holder["answers"] == [{"picked": ["甲"], "other": ""}, None]

    def test_other_replaces_a_single_pick_and_joins_a_multi_pick(self):
        form = cards.new_form("ask", (QUESTIONS,))
        form.write_other("丁")
        assert form.picked[0] == [] and form.answers(False)[0] == {"picked": [], "other": "丁"}
        form.write_other("")
        assert form.picked[0] == [0], "清空又回到原来选的"
        form.write_other("丁")
        rev = form.rev
        form.pick(1)
        assert form.other[0] == "" and form.picked[0] == [1] and form.rev == rev + 1
        form.pick(9)
        assert form.picked[0] == [1]
        form.go(1)
        form.pick(1), form.pick(0), form.pick(1), form.write_other("audit")
        assert form.answers(False)[1] == {"picked": ["users"], "other": "audit"}


# ── 从 worker 到结果，手机先点 ──

class TestPhone:
    @pytest.fixture(autouse=True)
    def _leave_nothing_waiting(self):
        """登记表是进程里共用的：留着没决出的，同一个进程里后面的测试会把它当成自己那条。"""
        yield
        _pending_remote_confirms.clear()

    @pytest.fixture
    def phone(self, two, monkeypatch):
        monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", True)
        offered = []
        monkeypatch.setattr("src.telegram_push.push_confirm",
                            lambda text, cid, is_destructive=False: offered.append((text, not is_destructive)) and None)
        monkeypatch.setattr("src.telegram_push.edit_message_text", lambda *a: True)
        return (*two, offered)

    def _cid(self, sess):
        return next(cid for cid, e in _pending_remote_confirms.items() if e["result"]["_session"] is sess)

    def test_stopping_beats_a_phone_tap_at_the_same_moment(self):
        """停止要写「拒绝」再唤醒 worker。手机的「允许」正好落在这两步中间，也不能把拒绝盖掉。"""
        done, taps = threading.Event(), []

        class Holder(dict):
            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                if key == "allow" and value is False and not taps:
                    tap = threading.Thread(target=lambda: taps.append(_resolve_remote_confirm(cid, True)), daemon=True)
                    taps.append(tap)
                    tap.start()
                    tap.join(0.3)          # 没有锁的话，手机这一下现在就写进去了

        holder = Holder(_session=session.Session())
        cid = _register_remote_confirm(holder, done, None)
        cards._let_go("command", holder, done)
        taps[0].join(3)
        assert done.is_set() and holder["allow"] is False and "by_remote" not in holder
        assert taps[1] is False, "手机上看到的是「已过期」"

    def test_only_the_decided_card_goes(self, phone):
        ui, a, b, _offered = phone
        ta, ra = in_worker(ui, a, lambda d: d.confirm_command("git status"))
        tb, rb = in_worker(ui, b, lambda d: d.confirm_command("git log"))
        assert _resolve_remote_confirm(self._cid(b), True)
        tb.join(5)
        assert ui.until(lambda: b.pending_confirm is None)
        assert rb == [(True, "")] and ui.desk.open["command"].args == ("git status",) and ra == [] and ta.is_alive()
        assert _resolve_remote_confirm(self._cid(a), False)
        ta.join(5)
        assert ui.until(lambda: not ui.desk.open) and ra == [(False, "")] and a.stop_flag and not b.stop_flag

    def test_whoever_comes_first_wins(self, phone):
        """手机和电脑几乎同时点：先到的算，后到的一点都不改——包括「记住」和停不停这一轮。"""
        ui, a, _b, _offered = phone
        t, out = in_worker(ui, a, lambda d: d.confirm_command("git status"))
        card = ui.desk.open["command"]
        assert _resolve_remote_confirm(self._cid(a), False)
        ui.desk.confirm("command", True, remember=True)        # 收卡的通知还没处理，卡还在
        t.join(5)
        assert out == [(False, "")] and card.holder["allow"] is False and not a.command_prefix_allowlist
        assert permission_rules.list_rules() == []
        a.stop_flag = False
        assert ui.until(lambda: not ui.desk.open)

        holder, done = {"_session": a}, threading.Event()
        said = []
        cid = _register_remote_confirm(holder, done, lambda: said.append(1))
        ui.desk.request("command", ("git log",), holder, done)
        ui.shown[-1].form.feedback = "先别"
        ui.desk.confirm("command", False)
        assert not _resolve_remote_confirm(cid, True, remember=True), "电脑上先点了：手机上看到「已过期」"
        assert holder["allow"] is False and "remember" not in holder and said == [] and cid in _pending_remote_confirms
        _finish_remote_confirm(cid, holder)

    @pytest.mark.parametrize("call, given", [
        (lambda d: d.confirm_command("git status"), True), (lambda d: d.confirm_command("git reset --hard"), False),
        (lambda d: d.confirm_command("点", kind=pm.KIND_BROWSER, browser_origin=ORIGIN), True),
        (lambda d: d.confirm_command("点", kind=pm.KIND_BROWSER, browser_origin=""), False)])
    def test_the_phone_offers_to_remember_only_what_can_be(self, phone, call, given):
        ui, a, _b, offered = phone
        t, out = in_worker(ui, a, call)
        assert ui.until(lambda: offered) and offered[0][1] is given
        assert _resolve_remote_confirm(self._cid(a), True, remember=True)
        t.join(5)
        remembered = a.command_prefix_allowlist | a.browser_origin_allowlist
        assert out == [(True, "")] and bool(remembered) is given


# ── 卡上画什么 ──

@pytest.mark.parametrize("command", [
    "", "git status", "  a  \t b\r\n\n c ", r'type C:\a\b.txt > "x y.txt" | find ''"q"', "echo don't && rm -rf /", "中文 <b>x</b> &amp; \u2028y"])
def test_segments_add_up_to_the_command(command):
    assert "".join(t for _s, t in card_view.command_segments(command)) == command


def test_everything_the_user_consents_to_is_on_the_card(two):
    ui, a, _b = two
    ui.ask("command", a, stdin="open('x','w')", cwd="D:/p/sub", rewrite="改写\n前\n后", script_write=True, script_write_reason="第 1 行")
    v = card_view.describe(ui.shown[-1])
    assert (v["stdin"], v["cwd"], v["rewrite"], v["badge"]) == ("open('x','w')", "工作目录  D:/p/sub", "改写\n前\n后", "脚本改文件")
    assert "依据：第 1 行" in v["desc"] and "".join(t for _s, t in v["body"]) == "git status"
    ui.ask("edit", a, rewrite="改写")
    v = card_view.describe(ui.shown[-1])
    assert v["body"] == [("del", "-old"), ("add", "+new")] and v["path"] == "a.py" and v["rewrite"] == "改写"


def test_trust_card_says_how_many_it_left_out(two):
    ui, a, _b = two
    hooks = [{"label": "l", "name": f"n{i}", "run": f"r{i}"} for i in range(11)]
    ui.desk.request("hooks_trust", ({"hooks": hooks, "path": "p"},), {"_session": a}, threading.Event())
    v = card_view.describe(ui.shown[-1])
    assert "11 个" in v["title"] and len(v["rows"]) == 8 and "还有 3 个" in v["more"]
    assert not any("Enter" in str(x) for x in (v["hint"], v["buttons"]))
