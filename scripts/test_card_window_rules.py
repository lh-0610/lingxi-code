"""五种等用户点的卡（命令 / 改文件 / 提问 / 方案 / 钩子信任）在真窗口里的规矩：以前没有测试说明现状的那些。

规则从 src/ui/ 的 mixin 搬到 src/control/cards.py 之前先写下来（2026-12-23），搬完一条断言都没改。已有的不重复：
归属和手机见 test_confirmation_ownership.py、test_review_ui_flow.py，提问 / 方案 / 信任卡各见 test_ask_user.py、
test_plan_approve.py、test_hooks.py；不起窗口的在 test_card_rules.py，网页版的在 test_web_cards.py。
"""
import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from src import paths, permission_modes as pm, permission_rules, session, state, telegram_poll
from test_confirmation_ownership import confirmation_ui  # noqa: F401 - 夹具
from test_review_ui_flow import phone  # noqa: F401 - 夹具

QUESTIONS = [{"question": "用哪个库？", "header": "库", "options": [{"label": "甲", "recommended": True}, {"label": "乙"}]}]
PLAN = {"title": "限流", "plan": "1. 加中间件", "mode": "manual"}
HOOKS = {"path": "h.json", "hooks": [{"label": "改完文件后", "name": "x", "run": "ruff"}]}
BARS = {"command": "command_confirm_bar", "edit": "edit_confirm_bar", "ask": "ask_user_bar", "plan": "plan_bar",
        "hooks_trust": "hook_trust_bar"}
KINDS = tuple(BARS)


def show(ui, kind, sess, /, **extra):
    """弹一张卡，返回 (结果, 完成事件)。"""
    holder, done = {"_session": sess, **extra}, threading.Event()
    {"command": lambda: ui._on_confirm_request("git status", holder, done),
     "edit": lambda: ui._on_edit_confirm_request("a.py", "-old\n+new", holder, done),
     "ask": lambda: ui._on_ask_user_request(QUESTIONS, holder, done),
     "plan": lambda: ui._on_plan_request(PLAN, holder, done),
     "hooks_trust": lambda: ui._on_hooks_trust_request(HOOKS, holder, done)}[kind]()
    return holder, done


def bar(ui, kind):
    return getattr(ui, BARS[kind])


def assert_let_go(kind, holder, done):
    """没点就放掉：命令 / 改文件算拒绝，其余不写结果；谁都不许变成同意。"""
    assert done.is_set() and not holder.get("allow") and not {"answers", "decision"} & set(holder)
    if kind in ("command", "edit"):
        assert holder["allow"] is False


@pytest.fixture
def one(confirmation_ui):
    """一个在前台的会话。"""
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    yield ui, a
    a.stop_flag = False


def ask_in_worker(ui, sess, data_dir, call):
    """在绑着 sess 的工作线程里调 call()，返回 (线程, 结果列表)。"""
    out = []

    def work():
        paths.set_data_dir(data_dir)
        session.bind_thread(sess)
        try:
            out.append(call())
        finally:
            session.unbind_thread()
            paths.set_data_dir(None)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t, out


# ── 没点过的卡：停止、关窗、退出、删会话、被取代 ──

@pytest.mark.parametrize("kind", KINDS)
def test_a_new_request_from_the_same_session_lets_the_old_card_go(one, kind):
    ui, a = one
    old, old_done = show(ui, kind, a)
    new, new_done = show(ui, kind, a)
    assert_let_go(kind, old, old_done)
    assert not a.stop_flag, "被取代不是用户按了拒绝，这一轮不停"
    assert not new_done.is_set() and bar(ui, kind).isVisibleTo(ui)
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
    elif how == "close":
        ui.close()
    else:
        monkeypatch.setattr(ui, "_running_work_summary", lambda: "")
        monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *a: None)
        ui.request_quit()
    assert_let_go(kind, holder, done)
    assert not bar(ui, kind).isVisibleTo(ui)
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
def test_escape_in_the_comment_box_refuses_with_the_comment(one, kind):
    """意见框里：数字是打字，Esc 是带着写了的话拒绝（写了意见就不停这一轮）。"""
    ui, a = one
    holder, done = show(ui, kind, a)
    box = getattr(ui, f"{kind}_confirm_feedback")
    QTest.keyClicks(box, "try 1")
    assert not done.is_set() and box.text() == "try 1"
    QTest.keyClick(box, Qt.Key_Escape)
    assert done.is_set() and holder["allow"] is False and holder["feedback"] == "try 1" and not a.stop_flag


def test_half_written_comment_on_an_edit_card_comes_back(confirmation_ui):
    ui, new_session, _start, pump = confirmation_ui
    a, b = new_session(), new_session()
    session.set_active(a)
    holder, done = show(ui, "edit", a)
    ui.edit_confirm_feedback.setText("别动第一行")
    session.set_active(b)
    assert not done.is_set() and a.pending_confirm is not None and not ui.edit_confirm_bar.isVisibleTo(ui)
    session.set_active(a)
    pump(lambda: ui._edit_confirm_done_event is not None)
    assert ui.edit_confirm_feedback.text() == "别动第一行"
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
    """从真正的判定走到卡上：没有第 3 项，按 3 不算数，之后按 1 只放行这一次。"""
    ui, new_session, _start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    t, out = ask_in_worker(ui, a, str(isolated_memory.parent), lambda: call(ui))
    pump(lambda: bool(ui._open_cards()))
    kind = ui._open_cards()[0][0]
    button = ui._cmd_remember_btn if kind == "command" else ui._edit_trust_btn
    assert not button.isVisible()
    QTest.keyClick(bar(ui, kind), Qt.Key_3)
    assert t.is_alive() and out == [] and bar(ui, kind).isVisible()
    QTest.keyClick(bar(ui, kind), Qt.Key_1)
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
        ui._cmd_remember_btn.click()
    else:
        ui._on_edit_confirm_request(target, "-a\n+b", holder, done)
        ui._edit_trust_btn.click()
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
    ui._cmd_deny_btn.click()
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
    ui._cmd_deny_btn.click()
    t.join(5)


# ── 焦点 ──

@pytest.mark.parametrize("kind", KINDS)
def test_a_qt_card_takes_the_keyboard_even_while_you_are_typing(one, kind):
    """Qt 版的现状：不管你在不在打字，弹卡就把焦点抢过去——正打着的 1 会变成「允许」。
    网页版不这样做（见 web-ui.md「确认类卡片」）。"""
    ui, a = one
    ui.show()
    ui.entry.setFocus()
    ui.entry.setPlainText("half a sentence")
    holder, done = show(ui, kind, a)
    assert ui.focusWidget() is bar(ui, kind) and not done.is_set()
    if kind == "command":
        QTest.keyClick(ui.focusWidget(), Qt.Key_1)
        assert holder["allow"] is True
