"""两个会话各有一个工作线程在等确认：卡归谁、记住记给谁、拒绝停谁。真窗口、假外壳，模型和网络都是假的。"""
import socket
import threading
from unittest.mock import Mock

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from card_helpers import body, buttons, drawn, press, write
from fake_shell import one_window, ready, spin
from src import agent, config, memory, models, paths, session, state
from src.loop import loop as thread_loop


def _forbidden(*args, **kwargs):
    raise AssertionError("Model/network access is prohibited in confirmation tests")


@pytest.fixture
def confirmation_ui(monkeypatch, isolated_memory):
    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    monkeypatch.setattr(state, "llm", state.llm)
    monkeypatch.setattr(state, "llm_with_tools", state.llm_with_tools)
    with one_window() as ui:
        ready(ui)
        # 自己一份 MonkeyPatch：要比窗口先还原，不然窗口换上的那个会留在模块里
        with pytest.MonkeyPatch.context() as mp:
            fake_llm = Mock()
            fake_llm.bind_tools.return_value = fake_llm
            fake_llm.invoke.side_effect = _forbidden
            fake_llm.stream.side_effect = _forbidden
            for where in (models, agent):
                mp.setattr(where, "_create_llm", lambda *args: fake_llm)
            yield from _with_workers(ui, str(isolated_memory.parent))


def _with_workers(ui, data_dir):
    workers, sessions, errors = [], [], []

    def new_session():
        sess = session.Session()
        sess.chat_history = [SystemMessage(content="test"), HumanMessage(content="question")]
        session.register(sess)
        memory.save_session(session=sess)
        sessions.append(sess)
        return sess

    def start(sess, kind, target, stdin=""):
        output = []

        def worker():
            paths.set_data_dir(data_dir)
            session.bind_thread(sess)
            try:
                output.append(ui.confirm_command(target, stdin=stdin) if kind == "command"
                              else ui.confirm_edit(target, "-old\n+new"))
            except BaseException as exc:
                errors.append(exc)
            finally:
                session.unbind_thread()
                paths.set_data_dir(None)

        thread = threading.Thread(target=worker, daemon=True)
        workers.append(thread)
        thread.start()
        return thread, output

    def pump_until(check):
        spin(check, what="确认卡")
        thread_loop.spin_once()

    try:
        yield ui, new_session, start, pump_until
    finally:
        ui._release_pending_confirm()
        ui._release_pending_edit()
        for sess in sessions:
            if sess.pending_confirm:
                _release_background(sess)
        for thread in workers:
            thread.join(5)
        for sess in sessions:
            session.drop(sess.key)
        assert not any(thread.is_alive() for thread in workers)
        assert not errors, errors


def _holder(ui, kind):
    return getattr(ui, f"_{kind}_confirm_result_holder")


def _trust(sess, kind):
    return sess.command_prefix_allowlist if kind == "command" else sess.edit_path_allowlist


def _release_background(sess):
    pending = sess.pending_confirm
    sess.pending_confirm = None
    pending[-2]["allow"] = False
    pending[-1].set()


@pytest.mark.parametrize("kind,target,next_target", [
    ("command", "git status", "git log"),
    ("edit", "same.py", "same.py"),
])
@pytest.mark.parametrize("background_kind", ["command", "edit"])
def test_remember_belongs_to_visible_card(confirmation_ui, kind, target, next_target, background_kind):
    ui, new_session, start, pump = confirmation_ui
    a, b = new_session(), new_session()
    session.set_active(a)
    ta, ra = start(a, kind, target)
    pump(lambda: _holder(ui, kind) is not None)
    tb, rb = start(b, background_kind, "python --version" if background_kind == "command" else "other.py")
    pump(lambda: b.pending_confirm is not None)
    assert _holder(ui, kind)["_session"] is a
    assert session.get_active() is a
    press(ui, kind, "remember")
    ta.join(5)
    assert not ta.is_alive()
    assert ra == [(True, "")]
    assert _trust(a, kind) == ({"git"} if kind == "command" else {target})
    assert not _trust(b, kind)
    _release_background(b)
    tb.join(5)
    assert rb == [(False, "")]
    # 授权归属仍不能串：B 自己的会话白名单是空的。但「记住」现在落盘（permission_rules），
    # 所以 B 的同类操作也免问——这正是"信任活不过一次重启"要修的行为，代价是跨会话共享。
    # 共享的边界是项目范围 + 设置 → 权限 可撤销；撤销后必须立刻恢复询问。
    tb2, rb2 = start(b, kind, next_target)
    tb2.join(5)
    assert not tb2.is_alive()
    assert rb2 == [(True, "")], "落盘规则对别的会话同样生效"
    assert not _trust(b, kind), "B 的会话白名单没被偷偷写入"

    from src import permission_rules as rules
    for rule in rules.list_rules():
        assert rules.remove_rule(rule["id"]) is not None
    tb3, rb3 = start(b, kind, next_target)
    pump(lambda: b.pending_confirm is not None or bool(rb3))
    assert b.pending_confirm is not None, "撤销规则后立刻恢复询问"
    assert rb3 == []
    _release_background(b)
    tb3.join(5)
    assert rb3 == [(False, "")]


@pytest.mark.parametrize("kind,target", [("command", "git status"), ("edit", "same.py")])
@pytest.mark.parametrize("feedback", ["", "try another approach"])
def test_reject_stops_card_owner_not_active(confirmation_ui, kind, target, feedback):
    ui, new_session, start, pump = confirmation_ui
    a, b = new_session(), new_session()
    session.set_active(a)
    ta, result = start(a, kind, target)
    pump(lambda: _holder(ui, kind) is not None)
    session.set_active(b)
    assert _holder(ui, kind) is None and a.pending_confirm is not None, "换前台：卡停靠回 A，不留在 B 的界面上"
    session.set_active(a)
    pump(lambda: _holder(ui, kind) is not None)
    write(ui, kind, feedback)
    press(ui, kind, "deny")
    ta.join(5)
    assert result == [(False, feedback)]
    assert a.stop_flag is (not bool(feedback))
    assert not b.stop_flag


@pytest.mark.parametrize("kind,target", [("command", "git status"), ("edit", "same.py")])
@pytest.mark.parametrize("allow", [False, True])
def test_missing_owner_never_falls_back_to_active(confirmation_ui, kind, target, allow):
    ui, new_session, _, _ = confirmation_ui
    active = new_session()
    session.set_active(active)
    result, done = {}, threading.Event()
    if kind == "command":
        ui._on_confirm_request(target, result, done)
        ui._resolve_command_confirm(allow, remember=True)
    else:
        ui._on_edit_confirm_request(target, "-old\n+new", result, done)
        ui._resolve_edit_confirm(allow, remember=True)
    assert done.is_set()
    assert not active.stop_flag
    assert not _trust(active, kind)


@pytest.mark.parametrize("kind,target", [("command", "git status"), ("edit", "same.py")])
@pytest.mark.parametrize("allow", [False, True])
def test_phone_confirmation_retains_request_owner(confirmation_ui, monkeypatch, kind, target, allow):
    from src.control import remote_confirm as confirm_bars
    ui, new_session, start, pump = confirmation_ui
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", True)
    monkeypatch.setattr(confirm_bars.telegram_push, "push_confirm", lambda *args, **kwargs: None)
    monkeypatch.setattr(confirm_bars.telegram_push, "edit_message_text", _forbidden)
    a, b = new_session(), new_session()
    session.set_active(a)
    thread, result = start(a, kind, target)
    pump(lambda: _holder(ui, kind) is not None)
    session.set_active(b)
    with confirm_bars._pending_lock:
        ids = [cid for cid, entry in confirm_bars._pending_remote_confirms.items()
               if entry["result"].get("_session") is a]
    assert len(ids) == 1
    assert confirm_bars._resolve_remote_confirm(ids[0], allow, remember=allow)
    thread.join(5)
    assert result == [(allow, "")]
    assert a.stop_flag is (not allow)
    assert not b.stop_flag
    assert bool(_trust(a, kind)) is allow
    assert not _trust(b, kind)
    pump(lambda: _holder(ui, kind) is None)


def test_the_script_handed_to_a_command_is_on_the_card(confirmation_ui):
    """python - 加一段脚本：卡片上要看得到这段代码——用户同意的是它，不只是 "python -"。"""
    ui, *_ = confirmation_ui
    script = "for i in range(3):\n    print('从 stdin 来的', i)\n"
    result, done = {"kind": "command", "destructive": False, "remember_key": "python",
                    "stdin": script}, threading.Event()
    ui._on_confirm_request("python -", result, done)
    assert body(ui, "command") == "python -" and drawn(ui, "command")["stdin"] == script
    ui._resolve_command_confirm(False)
    assert done.is_set()


def test_script_write_card_marks_it_and_hides_remember(confirmation_ui):
    """脚本改文件的卡：标"会改文件"、不给"允许并记住"——记住一条 python 等于放行以后所有脚本。"""
    ui, new_session, *_ = confirmation_ui
    sess = new_session()
    session.set_active(sess)
    script = "open('x.txt', 'w').write('hi')"
    # remember_key 故意给值：验证卡片侧的防御保险（不只靠闸门给空 key）
    result, done = {"_session": sess, "kind": "command", "destructive": False,
                    "script_write": True, "remember_key": "python", "stdin": script}, threading.Event()
    ui._on_confirm_request("python -", result, done)
    card = drawn(ui, "command")
    assert "会改文件" in card["title"] and card["badge"] == "脚本改文件"
    assert set(buttons(ui, "command")) == {"allow", "deny"}
    ui._resolve_command_confirm(True, remember=True)
    assert done.is_set() and result["allow"] is True
    assert not sess.command_prefix_allowlist


def test_script_write_card_says_which_line_writes(confirmation_ui):
    """卡片说出判定依据（脚本第几行写文件）：写文件那行在长脚本后半截时，只写「会改文件」
    像误判——用户和模型都这么以为过（实测）。端到端：闸门算依据、交给卡片显示。"""
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    script = "import json\nd = json.load(open('a.json'))\nprint(d)\nopen(p, 'wb').write(b'x')\n"
    ta, ra = start(a, "command", "python -", stdin=script)
    pump(lambda: _holder(ui, "command") is not None)
    assert _holder(ui, "command")["script_write_reason"] == "脚本第 4 行：open(p, 'wb').write(b'x')"
    assert "依据：脚本第 4 行：open(p, 'wb').write(b'x')" in drawn(ui, "command")["desc"]
    ui._resolve_command_confirm(False)
    ta.join(5)

    # 普通命令卡不带依据（上一张卡的依据不残留）
    tb, rb = start(a, "command", "git status")
    pump(lambda: _holder(ui, "command") is not None and _holder(ui, "command").get("script_write") is False)
    assert "依据" not in drawn(ui, "command")["desc"]
    ui._resolve_command_confirm(False)
    tb.join(5)


def test_auto_mode_still_pops_card_for_stdin_script(confirmation_ui):
    """端到端回归：自动模式下 python - 带写文件脚本，必须弹卡，不能悄悄放行。"""
    from src import permission_modes as pm
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    pm.apply(a, "auto")
    session.set_active(a)
    ta, ra = start(a, "command", "python -", stdin="open('x.txt', 'w').write('hi')")
    pump(lambda: _holder(ui, "command") is not None)
    assert ra == []
    assert _holder(ui, "command")["script_write"] is True
    ui._resolve_command_confirm(False)
    ta.join(5)
    assert ra == [(False, "")]
