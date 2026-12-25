"""五种等用户点的卡（命令 / 改文件 / 提问 / 方案 / 钩子信任）在真窗口里的规矩：以前没有测试说明现状的那些。

规则从 src/ui/ 的 mixin 搬到 src/control/cards.py 之前先写下来（2026-12-23），搬完一条断言都没改。已有的不重复：
归属和手机见 test_confirmation_ownership.py、test_review_ui_flow.py，提问 / 方案 / 信任卡各见 test_ask_user.py、
test_plan_approve.py、test_hooks.py；不起窗口的在 test_card_rules.py，页面没了、断线的在 test_shell_view.py，
键盘、打字时弹出来的在 test_web_cards.py 和 web/src/composer/Cards.test.tsx。
"""
import threading

import pytest

from card_helpers import HOOKS, KINDS, PLAN, QUESTIONS, ask_in_worker, assert_let_go, body, buttons, drawn, press, show, write  # noqa: F401 - 别的用例从这里拿
from src import loop, permission_modes as pm, permission_rules, session, state, telegram_poll
from test_confirmation_ownership import confirmation_ui  # noqa: F401 - 夹具
from test_review_ui_flow import phone  # noqa: F401 - 夹具


@pytest.fixture
def one(confirmation_ui):
    """一个在前台的会话。"""
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    yield ui, a
    a.stop_flag = False


# ── 没点过的卡：停止、关窗、退出、删会话、被取代 ──

@pytest.mark.parametrize("kind", KINDS)
def test_a_new_request_from_the_same_session_lets_the_old_card_go(one, kind):
    ui, a = one
    old, old_done = show(ui, kind, a)
    new, new_done = show(ui, kind, a)
    assert_let_go(kind, old, old_done)
    assert not a.stop_flag, "被取代不是用户按了拒绝，这一轮不停"
    assert not new_done.is_set() and drawn(ui, kind)["id"] == ui._cards.open[kind].id
    getattr(ui, {"command": "_release_pending_confirm", "edit": "_release_pending_edit", "ask": "_release_pending_ask",
                 "plan": "_release_pending_plan", "hooks_trust": "_release_pending_hook_trust"}[kind])()
    assert_let_go(kind, new, new_done)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("how", ["stop", "close", "quit"])
def test_stopping_and_leaving_let_every_card_go(one, monkeypatch, kind, how):
    ui, a = one
    holder, done = show(ui, kind, a)
    if how == "stop":
        gate = threading.Event()
        a.last_worker = threading.Thread(target=gate.wait, args=(10,), daemon=True)
        a.last_worker.start()
        ui._force_stop_generation()
        gate.set()
    else:
        gone = []
        monkeypatch.setattr(loop, "quit_app", lambda *a: gone.append(1))
        monkeypatch.setattr(ui.leaving, "_busy", lambda: "")       # 别的用例留下的会话不算
        if how == "close":                           # 记住了「点 × 就退出」
            ui._remember_close("quit")
            ui.heard('{"closing": true}')
        else:
            ui.heard('{"out": "quit"}')
        assert ui.wire.told("out") == ["go"] and not done.is_set(), "先答应走，外壳说真退了才放"
        ui.heard('{"quit": true}')
        assert gone
    assert_let_go(kind, holder, done)
    assert drawn(ui, kind) is None
    assert not a.command_prefix_allowlist and not a.edit_path_allowlist and permission_rules.list_rules() == []


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("front", [True, False], ids=["shown", "docked"])
def test_deleting_the_session_lets_its_card_go(confirmation_ui, kind, front):
    """删掉的会话在前台（卡显示着）或在后台（卡停靠着）：都放掉，worker 才退得出去。"""
    ui, new_session, _start, _pump = confirmation_ui
    a, b = new_session(), new_session()
    session.set_active(a if front else b)
    holder, done = show(ui, kind, a)
    assert (a.pending_confirm is None) is front
    a.last_worker = threading.Thread(target=done.wait, args=(10,), daemon=True)      # 停在卡上的 worker
    a.last_worker.start()
    ui._delete_session(a.current_session_id)
    assert_let_go(kind, holder, done)
    assert session.get(a.current_session_id) is not a


# ── 拒绝和意见 ──

@pytest.mark.parametrize("kind", ["command", "edit"])
def test_refusing_with_a_comment_goes_on(one, kind):
    """带着写了的话拒绝：不停这一轮。（意见框里数字是打字、Enter 和 Esc 都是带着意见拒绝，在 Cards.test.tsx。）"""
    ui, a = one
    holder, done = show(ui, kind, a)
    write(ui, kind, "try 1")
    assert not done.is_set() and ui._cards.open[kind].form.feedback == "try 1"
    press(ui, kind, "deny")
    assert done.is_set() and holder["allow"] is False and holder["feedback"] == "try 1" and not a.stop_flag


def test_half_written_comment_on_an_edit_card_comes_back(confirmation_ui):
    ui, new_session, _start, pump = confirmation_ui
    a, b = new_session(), new_session()
    session.set_active(a)
    holder, done = show(ui, "edit", a)
    write(ui, "edit", "别动第一行")
    session.set_active(b)
    assert not done.is_set() and a.pending_confirm is not None and drawn(ui, "edit") is None
    session.set_active(a)
    pump(lambda: ui._edit_confirm_done_event is not None)
    assert drawn(ui, "edit")["text"] == "别动第一行"
    ui._resolve_edit_confirm(True)
    assert holder["allow"] is True and holder["feedback"] == "别动第一行"


# ── 能不能记住、记到哪里 ──

@pytest.mark.parametrize("call", [
    pytest.param(lambda ui: ui.confirm_command("rm -rf build"), id="危险命令"),
    pytest.param(lambda ui: ui.confirm_command("python -", stdin="open('x','w').write('1')"), id="脚本改文件"),
    pytest.param(lambda ui: ui.confirm_command("git commit -m x", kind=pm.KIND_GIT_WRITE), id="Git 写"),
    pytest.param(lambda ui: ui.confirm_command("派出 2 个", kind=pm.KIND_SPAWN), id="派子 Agent"),
    pytest.param(lambda ui: ui.confirm_command("git status", kind=pm.KIND_HOOK_ASK, tool="run_command"), id="钩子要求问"),
    pytest.param(lambda ui: ui.confirm_command("提交", kind=pm.KIND_BROWSER, browser_origin="http://localhost:1",
                                               browser_consequential=True), id="网页上有后果的动作"),
    pytest.param(lambda ui: ui.confirm_command("if exist a.txt echo hi"), id="没有可记的"),
    pytest.param(lambda ui: ui.confirm_edit("(patch)", "-a\n+b"), id="多文件补丁"),
    pytest.param(lambda ui: ui.confirm_edit("a.py", "-a", "delete"), id="删除"),
    pytest.param(lambda ui: ui.confirm_edit("a.py", "-a", "move"), id="移动"),
    pytest.param(lambda ui: ui.confirm_edit("C:/x/a.docx", "+a", "outside"), id="项目外写入"),
])
def test_cards_that_must_not_be_remembered(confirmation_ui, isolated_memory, call):
    """从真正的判定走到卡上：没有「记住」，网页硬报一个也不算数，之后点「允许」只放行这一次。"""
    ui, new_session, _start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    t, out = ask_in_worker(ui, a, str(isolated_memory.parent), lambda: call(ui))
    pump(lambda: bool(ui._open_cards()))
    kind = ui._open_cards()[0][0]
    assert set(buttons(ui, kind)) == {"allow", "deny"}
    press(ui, kind, "remember")
    assert t.is_alive() and out == [] and drawn(ui, kind)
    press(ui, kind, "allow")
    t.join(5)
    assert out == [(True, "")] and permission_rules.list_rules() == []
    assert not (a.command_prefix_allowlist or a.edit_path_allowlist or a.browser_origin_allowlist or a.browser_open_allowlist)


@pytest.mark.parametrize("kind", ["command", "edit"])
def test_a_rule_belongs_to_the_project_of_the_session_that_asked(one, tmp_path, monkeypatch, kind):
    """持久规则记到发起会话的项目下，不是此刻界面上的那个项目。"""
    ui, a = one
    mine, other = tmp_path / "mine", tmp_path / "other"
    mine.mkdir(), other.mkdir()
    a.project = str(mine)
    monkeypatch.setattr(state, "current_project", str(other))
    target = "git status" if kind == "command" else str(mine / "a.py")
    holder, done = {"_session": a, "remember_key": "git"}, threading.Event()
    if kind == "command":
        ui._on_confirm_request(target, holder, done)
    else:
        ui._on_edit_confirm_request(target, "-a\n+b", holder, done)
    press(ui, kind, "remember")
    assert done.is_set() and holder["allow"] is True
    if kind == "command":
        assert permission_rules.allows_command("git", str(mine)) and not permission_rules.allows_command("git", str(other))
    else:
        assert permission_rules.allows_edit(target, str(mine)) and not permission_rules.allows_edit(target, str(other))


# ── 手机 ──

def test_a_tap_on_the_phone_after_the_computer_decided_changes_nothing(confirmation_ui, phone):
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    t, out = start(a, "command", "git status")
    pump(lambda: ui._command_confirm_done_event is not None and bool(phone["pushed"]))
    press(ui, "command", "deny")
    t.join(5)
    assert out == [(False, "")]
    phone["tap"]("git status", "r")
    assert out == [(False, "")] and not a.command_prefix_allowlist and permission_rules.list_rules() == []


def test_a_message_from_the_last_run_cannot_approve_a_new_command(confirmation_ui, phone):
    """重启前推到手机上的按钮：编号带进程前缀，对不上这次运行里的任何一条。"""
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    t, out = start(a, "command", "git status")
    pump(lambda: ui._command_confirm_done_event is not None and bool(phone["pushed"]))
    cid = phone["pushed"][0][0]
    number = cid[12:]
    assert number.isdigit()
    for stale in (number, "0" * 12 + number, ""):
        telegram_poll._handle_callback_query({"id": "cb", "from": {"id": 42}, "data": f"c:{stale}:a", "message": {}})
    assert t.is_alive() and out == []
    press(ui, "command", "deny")
    t.join(5)
