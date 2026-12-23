"""2026-12-15 审查的界面流程组：确认卡跟着会话走、手机确认只收那一张、删会话 / 换角色不串会话、
设置保存不盖掉别处的改动。真窗口（离屏）+ 真工作线程，模型和 Telegram 用假的。"""
import json
import os
import threading

import httpx
import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from src import config, memory, paths, session, state, telegram_poll
from test_confirmation_ownership import confirmation_ui  # noqa: F401 - 夹具


@pytest.fixture
def phone(monkeypatch):
    """假的 Telegram：记下推出去的确认和后来改的文案，不联网。"""
    from src.control import remote_confirm as confirm_bars
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", True)
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "42")
    box = {"pushed": [], "edited": []}

    def push(text, cid, is_destructive=False):
        box["pushed"].append((cid, text))
        return 1000 + len(box["pushed"])

    monkeypatch.setattr(confirm_bars.telegram_push, "push_confirm", push)
    monkeypatch.setattr(confirm_bars.telegram_push, "edit_message_text",
                        lambda mid, text: box["edited"].append((mid, text)) or True)
    monkeypatch.setattr(confirm_bars.telegram_push, "answer_callback", lambda *a, **k: True)

    def tap(text_part, action, message_id=None):
        """点手机上写着 text_part 的那条消息的按钮。"""
        i, cid = next((i, c) for i, (c, t) in enumerate(box["pushed"]) if text_part in t)
        telegram_poll._handle_callback_query({
            "id": "cb", "from": {"id": 42}, "data": f"c:{cid}:{action}",
            "message": {"message_id": message_id or 1001 + i}})

    box["tap"] = tap
    return box


# ── U1 卡片跟着会话走 ─────────────────────────────────────────────

def test_switching_session_docks_the_card_instead_of_denying_it(confirmation_ui):
    """切到另一个也在等确认的会话：前一张卡停靠回原会话，既不算拒绝也不算同意；切回来再弹。"""
    ui, new_session, start, pump = confirmation_ui
    a, b = new_session(), new_session()
    session.set_active(a)
    ta, ra = start(a, "command", "git status")
    pump(lambda: ui._command_confirm_done_event is not None)
    tb, rb = start(b, "command", "python --version")
    pump(lambda: b.pending_confirm is not None)
    ui.command_confirm_feedback.setText("写了一半的意见")

    ui._load_session(b.current_session_id)
    pump(lambda: ui.command_confirm_text.toPlainText() == "python --version")
    assert ra == [] and ta.is_alive(), "没点过的卡不能自己变成拒绝"
    assert a.pending_confirm is not None and not a.stop_flag
    assert ui._command_confirm_result_holder["_session"] is b
    assert ui.command_confirm_feedback.text() == "", "A 的意见不带到 B 的卡上"

    ui._load_session(a.current_session_id)
    pump(lambda: ui.command_confirm_text.toPlainText() == "git status")
    assert b.pending_confirm is not None and rb == []
    assert ui.command_confirm_feedback.text() == "写了一半的意见"
    ui._cmd_allow_btn.click()
    ta.join(5)
    assert ra == [(True, "写了一半的意见")]

    ui._load_session(b.current_session_id)
    pump(lambda: ui._command_confirm_done_event is not None)
    ui._cmd_allow_btn.click()
    tb.join(5)
    assert rb == [(True, "")]


def test_stopping_another_session_does_not_release_the_docked_card(confirmation_ui):
    """B 的卡在等，切到 C 点停止：只停 C。"""
    ui, new_session, start, pump = confirmation_ui
    b, c = new_session(), new_session()
    session.set_active(b)
    tb, rb = start(b, "edit", "a.py")
    pump(lambda: ui._edit_confirm_done_event is not None)
    ui._load_session(c.current_session_id)
    assert not ui.edit_confirm_bar.isVisibleTo(ui), "B 的卡不该留在 C 的界面上"
    gate = threading.Event()
    c.last_worker = threading.Thread(target=gate.wait, args=(10,), daemon=True)
    c.last_worker.start()
    ui._force_stop_generation()
    gate.set()
    assert c.stop_flag and not b.stop_flag and rb == [] and b.pending_confirm is not None
    ui._load_session(b.current_session_id)
    pump(lambda: ui._edit_confirm_done_event is not None)
    assert "+new" in ui.edit_confirm_diff.toPlainText()
    ui._edit_allow_btn.click()
    tb.join(5)
    assert rb == [(True, "")]


def test_workspace_switch_brings_the_card_back(confirmation_ui):
    """切工作区、新建对话不走 _load_session：停靠照样生效，回来照样弹。"""
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    ta, ra = start(a, "command", "git status")
    pump(lambda: ui._command_confirm_done_event is not None)
    ui._new_chat()
    assert a.pending_confirm is not None and not ui.command_confirm_bar.isVisibleTo(ui)
    ui._activate_session(a)
    pump(lambda: ui._command_confirm_done_event is not None)
    ui._cmd_deny_btn.click()
    ta.join(5)
    assert ra == [(False, "")] and a.stop_flag


def test_other_cards_dock_with_their_half_filled_answers(confirmation_ui):
    """选择卡、方案卡、钩子信任卡同样停靠；选了一半的答案和写了一半的意见都还在。"""
    ui, new_session, _start, pump = confirmation_ui
    a, b = new_session(), new_session()
    questions = [
        {"question": "用哪个库？", "header": "库", "options": [{"label": "甲"}, {"label": "乙"}]},
        {"question": "要测试吗？", "header": "测试", "options": [{"label": "要"}, {"label": "不要"}]}]
    payload = {"title": "限流", "plan": "1. 加中间件", "mode": "manual"}
    hooks = {"hooks": [{"label": "改完文件后", "name": "x", "run": "ruff"}], "path": "h.json"}
    cases = [("ask", ui._on_ask_user_request, questions), ("plan", ui._on_plan_request, payload),
             ("hooks_trust", ui._on_hooks_trust_request, hooks)]
    for kind, show, arg in cases:
        session.set_active(a)
        holder, done = {"_session": a}, threading.Event()
        show(arg, holder, done)
        if kind == "ask":
            ui._ask_pick(1)
            ui._ask_go(1)
            ui._ask_other_row.input.setText("只测核心")
            ui._ask_on_other_edited("只测核心")
        elif kind == "plan":
            ui._plan_feedback.setText("先别动配置")
        ui._load_session(b.current_session_id)
        assert a.pending_confirm[0] == kind and not done.is_set(), kind
        assert not any(c[3] for c in ui._open_cards()), kind
        ui._load_session(a.current_session_id)
        pump(lambda: bool(ui._open_cards()))
        if kind == "ask":
            assert ui._ask_idx == 1 and ui._ask_other_row.input.text() == "只测核心"
            ui._resolve_ask(skipped=False)
            assert [x["picked"] for x in holder["answers"]] == [["乙"], []]
        elif kind == "plan":
            assert "加中间件" in ui._plan_view.toPlainText()
            ui._resolve_plan("revise")
            assert holder["feedback"] == "先别动配置"
        else:
            ui._resolve_hook_trust("skip")
        assert done.is_set()


# ── U2 手机批准只收那一张 ─────────────────────────────────────────

def test_phone_approval_of_a_background_session_leaves_the_visible_card(confirmation_ui, phone):
    ui, new_session, start, pump = confirmation_ui
    a, b = new_session(), new_session()
    session.set_active(a)
    ta, ra = start(a, "command", "git status")
    pump(lambda: ui._command_confirm_done_event is not None)
    tb, rb = start(b, "command", "python --version")
    pump(lambda: b.pending_confirm is not None and len(phone["pushed"]) == 2)

    phone["tap"]("python --version", "a")
    tb.join(5)
    pump(lambda: b.pending_confirm is None)            # 决出的那张从 B 身上摘掉，切过去不再弹
    assert rb == [(True, "")]
    assert ui._command_confirm_done_event is not None and ra == [], "A 的卡还没决出，不能收"
    assert ui.command_confirm_text.toPlainText() == "git status"
    ui._cmd_allow_btn.click()
    ta.join(5)
    assert ra == [(True, "")]


def test_phone_approval_dismisses_the_visible_card(confirmation_ui, phone):
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    ta, ra = start(a, "edit", "a.py")
    pump(lambda: ui._edit_confirm_done_event is not None and bool(phone["pushed"]))
    phone["tap"]("a.py", "d")
    ta.join(5)
    pump(lambda: ui._edit_confirm_done_event is None)
    assert ra == [(False, "")] and a.stop_flag and not ui.edit_confirm_bar.isVisibleTo(ui)


# ── S5 编号不重复、核对消息 ────────────────────────────────────────

def test_confirm_ids_do_not_repeat_across_restarts():
    """重启后编号又从 1 数：手机上旧消息的「允许」会批准新的另一条命令。"""
    import importlib.util
    from src.control import remote_confirm as confirm_bars
    first_ids = []
    for i in range(2):                  # 各加载一份全新的模块，等于程序重启了一次
        spec = importlib.util.spec_from_file_location(f"src.ui._restart_{i}", confirm_bars.__file__)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        first_ids.append(mod._new_confirm_id())
    assert first_ids[0] != first_ids[1]
    assert len(f"c:{first_ids[0]}:a".encode()) <= 64, "Telegram 的按钮数据上限 64 字节"


def test_button_on_another_message_is_not_accepted(phone):
    from src.control import remote_confirm as confirm_bars
    result, done = {}, threading.Event()
    cid = confirm_bars._register_remote_confirm(result, done)
    confirm_bars._pending_remote_confirms[cid]["msg_id"] = 7
    assert not confirm_bars._resolve_remote_confirm(cid, True, msg_id=8)
    assert not done.is_set() and cid in confirm_bars._pending_remote_confirms
    assert confirm_bars._resolve_remote_confirm(cid, True, msg_id=7)
    assert done.is_set() and result["allow"] is True


# ── U7 推送不拖住弹卡 ─────────────────────────────────────────────

def test_card_shows_while_the_push_is_still_hanging(confirmation_ui, phone, monkeypatch):
    """Telegram 连不上时推送要等满超时：卡片先出来；推送途中电脑上点了，手机那条消息补上结果。"""
    from src.control import remote_confirm as confirm_bars
    ui, new_session, start, pump = confirmation_ui
    gate = threading.Event()
    monkeypatch.setattr(confirm_bars.telegram_push, "push_confirm",
                        lambda *a, **k: gate.wait(10) and 55)
    a = new_session()
    session.set_active(a)
    ta, ra = start(a, "command", "git status")
    pump(lambda: ui._command_confirm_done_event is not None)
    assert not gate.is_set()
    ui._cmd_allow_btn.click()
    ta.join(5)
    assert ra == [(True, "")], "推送还没回来也不挡住命令"
    gate.set()
    pump(lambda: bool(phone["edited"]))
    assert phone["edited"] == [(55, "已允许（PC 端操作）")]


# ── S4 积压没跳成就不开工 ──────────────────────────────────────────

def test_backlog_is_skipped_even_if_the_first_request_fails(monkeypatch):
    """开机时网络还没通：跳过积压要重试到成功，不能拿 offset=0 把离线期间的消息全执行一遍。"""
    received, calls = [], []
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(state, "ui_ref", type("UI", (), {
        "submit_from_remote": lambda self, text: received.append(text)})())
    old = [{"update_id": 100, "message": {"from": {"id": 42}, "text": "昨天的：删掉 build"}},
           {"update_id": 101, "message": {"from": {"id": 42}, "text": "昨天的：git push"}}]
    new = [{"update_id": 102, "message": {"from": {"id": 42}, "text": "现在的"}}]

    class Resp:
        text = ""

        def __init__(self, result, code=200):
            self.result, self.status_code = result, code

        def json(self):
            return {"ok": self.status_code == 200, "result": self.result}

    def fake_get(url, params=None, timeout=None):
        calls.append(params["offset"])
        if len(calls) == 1:
            raise httpx.ConnectError("getaddrinfo failed")
        if len(calls) == 2:
            return Resp([], 502)
        if params["offset"] == -1:
            return Resp(old[-1:])
        telegram_poll._running = False
        return Resp([u for u in old + new if u["update_id"] >= params["offset"]])

    monkeypatch.setattr(telegram_poll.httpx, "get", fake_get)
    monkeypatch.setattr(telegram_poll, "_RETRY_S", 0)
    monkeypatch.setattr(telegram_poll, "_running", True)
    monkeypatch.setattr(telegram_poll, "_offset", 0)
    telegram_poll._poll_loop(telegram_poll._gen, "https://stub.invalid/botX")
    assert calls == [-1, -1, -1, 102]
    assert received == ["现在的"]


# ── U3 U4 U5 工作目录和命令原文 ────────────────────────────────────

def test_switching_keeps_each_sessions_shell_directory(confirmation_ui, tmp_path):
    from src import projects
    ui, *_ = confirmation_ui
    roots = []
    for name in ("p1", "p2"):
        os.makedirs(tmp_path / name / "sub")
        assert projects.add_project(str(tmp_path / name))
        roots.append(os.path.normpath(str(tmp_path / name)).replace("\\", "/"))
    made = []
    for root in roots:
        projects.set_current(root)
        state.current_project = root
        sess = session.Session()
        sess.chat_history = [SystemMessage(content="s"), HumanMessage(content=root)]
        session.register(sess)
        memory.save_session(session=sess)
        made.append(sess)
    try:
        a, b = made
        session.set_active(b)
        b.shell_cwd = os.path.join(roots[1], "sub")
        ui._load_session(a.current_session_id)
        ui._load_session(b.current_session_id)
        assert session.get_active() is b and b.shell_cwd == os.path.join(roots[1], "sub")
        ui._switch_project(roots[0])
        assert b.shell_cwd == os.path.join(roots[1], "sub")
        assert session.get_active().shell_cwd is None, "新对话从项目根开始"
    finally:
        projects.set_current(None)
        state.current_project = None
        for sess in made:
            session.drop(sess.key)


def test_card_shows_the_directory_the_command_really_runs_in(confirmation_ui, tmp_path):
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    a.shell_cwd = str(tmp_path)
    ta, _ra = start(a, "command", "git status")
    pump(lambda: ui._command_confirm_done_event is not None)
    assert ui._cmd_confirm_cwd.text() == f"工作目录  {tmp_path}"
    ui._cmd_deny_btn.click()
    ta.join(5)


@pytest.mark.parametrize("command", [
    r'type C:\Users\me\notes\todo.txt && git commit -m "fix: a b"',
    "echo don't  |  findstr \"x y\" > out.txt",
    "python -c \"print('<b>hi</b>')\"\n  git   log --oneline & dir",
])
def test_card_shows_the_command_verbatim(confirmation_ui, command):
    ui, *_ = confirmation_ui
    ui._on_confirm_request(command, {"kind": "command", "destructive": False}, threading.Event())
    assert ui.command_confirm_text.toPlainText() == command


def test_script_reason_is_shown_as_plain_text(confirmation_ui):
    """「依据」那行是脚本原文：像 HTML 的内容不能被当标签吃掉。"""
    from PySide6.QtCore import Qt
    ui, *_ = confirmation_ui
    assert ui._cmd_confirm_desc.textFormat() == Qt.PlainText
    assert ui._cmd_confirm_cwd.textFormat() == Qt.PlainText


# ── P2 藏起来的第 3 个按钮 ─────────────────────────────────────────

@pytest.mark.parametrize("op", ["delete", "move", "outside"])
def test_key_3_does_nothing_when_the_card_has_no_third_option(confirmation_ui, op):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    ui, *_ = confirmation_ui
    result, done = {"_op": op}, threading.Event()
    ui._on_edit_confirm_request(r"C:\x\important.docx", "-全部内容\n", result, done)
    QTest.keyClick(ui.edit_confirm_bar, Qt.Key_3)
    assert not done.is_set() and "allow" not in result


# ── W1 配合：「允许并记住」说的和记的是同一个 ──────────────────────

def test_remember_button_names_what_will_really_be_remembered(confirmation_ui):
    """`cd web && npm test` 记的是 npm：提示不能写成「信任 cd」。走真实的 check_command。"""
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    session.set_active(a)
    ta, ra = start(a, "command", "cd web && npm test")
    pump(lambda: ui._command_confirm_done_event is not None)
    assert ui._cmd_remember_btn.isVisible()
    assert "`npm`" in ui._cmd_remember_btn.toolTip() and "cd" not in ui._cmd_remember_btn.toolTip()
    ui._cmd_remember_btn.click()
    ta.join(5)
    assert ra == [(True, "")] and a.command_prefix_allowlist == {"npm"}


def test_mcp_remember_button_names_the_tool(confirmation_ui):
    ui, *_ = confirmation_ui
    ui._on_confirm_request("调用 MCP 工具 x", {"kind": "mcp", "destructive": False, "remember_key": "mcp:mcp_a_b"},
                           threading.Event())
    assert "MCP 工具 `mcp_a_b`" in ui._cmd_remember_btn.toolTip()


def test_nothing_to_remember_hides_the_button_everywhere(confirmation_ui, phone, monkeypatch):
    """没有可记的（往文件里写输出）：电脑卡片不给按钮、按 3 没反应，手机上也不给「记住同类」。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from src.control import remote_confirm as confirm_bars
    hidden = []
    monkeypatch.setattr(confirm_bars.telegram_push, "push_confirm",
                        lambda text, cid, is_destructive=False: hidden.append(is_destructive) or 7)
    ui, new_session, start, pump = confirmation_ui
    a = new_session()
    a.command_prefix_allowlist.add("npm")        # npm 记住过了，这条还要问只因为它往文件里写
    session.set_active(a)
    ta, ra = start(a, "command", "npm ls > out.txt")
    pump(lambda: ui._command_confirm_done_event is not None and bool(hidden))
    assert ui._command_confirm_result_holder["remember_key"] == ""
    assert not ui._cmd_remember_btn.isVisible() and hidden == [True]
    QTest.keyClick(ui.command_confirm_bar, Qt.Key_3)
    assert ra == [] and ta.is_alive()
    ui._cmd_allow_btn.click()
    ta.join(5)
    assert ra == [(True, "")] and a.command_prefix_allowlist == {"npm"}


# ── R1 R2 R4 会话不串 ─────────────────────────────────────────────

def test_deleting_the_open_session_leaves_nothing_behind(confirmation_ui):
    from src import input_queue, task_state
    ui, new_session, *_ = confirmation_ui
    a = new_session()
    session.set_active(a)
    a.current_plan = [{"text": "把旧接口全部删掉", "status": "in_progress"}]
    task_state.create_or_attach_task(a, plan=a.current_plan)["pinned_constraints"] = ["只许改 legacy/"]
    assert input_queue.enqueue(a.input_queue, input_queue.new_queue_item("排着队的话", []))[0]
    a.last_run = {"id": "run-old", "phase": "ended"}
    memory.save_session(session=a)
    old_id = a.current_session_id

    ui._delete_session(old_id)
    now = session.get_active()
    assert now is not a and now.current_session_id is None and len(now.chat_history) == 1
    assert not now.current_plan and not now.current_task and now.last_run is None
    assert input_queue.pending_count(now.input_queue) == 0
    assert now.current_model_index == a.current_model_index and now.agent_mode == a.agent_mode
    # 迟到的存盘（收尾信号、队列改动）不能把删掉的会话写回来
    memory.save_session(session=a)
    assert not os.path.exists(os.path.join(paths.memory_dir(), f"{old_id}.json"))


def test_resetting_the_role_does_not_recycle_a_session_still_in_use(confirmation_ui, monkeypatch):
    """换角色时旧 worker 还在等一个慢工具：它的结果和运行记录回自己的会话，不进新对话。"""
    from langchain_core.messages import AIMessage, ToolMessage
    from PySide6.QtWidgets import QMenu
    from src import run_records
    from src.agent_result import AgentResult
    from src.ui import header
    ui, new_session, *_ = confirmation_ui
    a = new_session()
    session.set_active(a)
    in_tool, gate, root = threading.Event(), threading.Event(), paths.get_data_dir()

    def worker():
        paths.set_data_dir(root)
        session.bind_thread(a)
        run = run_records.begin_run(a)
        a.chat_history.append(AIMessage(content="", tool_calls=[
            {"name": "check_code", "args": {}, "id": "c1", "type": "tool_call"}]))
        op = run_records.begin_operation(a, tool="check_code", tool_call_id="c1", args={})
        in_tool.set()
        gate.wait(10)
        a.chat_history.append(ToolMessage(content="慢工具的结果", tool_call_id="c1"))
        run_records.commit_operation(a, op)
        run_records.finalize_run(a, run, AgentResult("cancelled", "停止"))
        session.unbind_thread()

    a.is_generating = True
    a.thread = a.last_worker = threading.Thread(target=worker, daemon=True)
    a.last_worker.start()
    assert in_tool.wait(5)

    class Pick(QMenu):
        def exec(self, *args, **kwargs):
            return next(x for x in self.actions() if x.text() == "恢复默认角色")

    monkeypatch.setattr(header, "QMenu", Pick)
    ui._load_role_card()
    now = session.get_active()
    gate.set()
    a.last_worker.join(5)
    assert now is not a and a.stop_flag
    assert len(now.chat_history) == 1 and now.last_run is None and now.current_session_id is None
    assert a.last_run["phase"] == "ended" and a.chat_history[-1].content == "慢工具的结果"
    with open(os.path.join(paths.memory_dir(), f"{a.current_session_id}.json"), encoding="utf-8") as f:
        assert json.load(f)["progress"]["last_run"]["phase"] == "ended", "旧会话不能永远停在运行中"


def test_cancelling_the_role_menu_does_not_stop_the_run(confirmation_ui, monkeypatch):
    from PySide6.QtWidgets import QMenu
    from src.ui import header
    ui, new_session, *_ = confirmation_ui
    a = new_session()
    session.set_active(a)
    a.is_generating = True
    monkeypatch.setattr(header, "QMenu", type("NoPick", (QMenu,), {"exec": lambda self, *x: None}))
    ui._load_role_card()
    assert a.is_generating and not a.stop_flag and session.get_active() is a
    a.is_generating = False


def test_stale_run_is_not_committed_into_a_reset_session(isolated_memory):
    """第二道：会话对象真被清成新对话时，旧一轮的工具提交和收尾都不认。"""
    from langchain_core.messages import ToolMessage
    from src import run_records
    from src.agent_result import AgentResult
    sess = session.Session()
    sess.chat_history = [SystemMessage(content="s"), HumanMessage(content="问")]
    memory.save_session(session=sess)
    run = run_records.begin_run(sess)
    op = run_records.begin_operation(sess, tool="check_code", tool_call_id="c1", args={})
    memory.reset_history(session=sess)
    sess.chat_history.append(ToolMessage(content="旧会话的结果", tool_call_id="c1"))
    assert run_records.commit_operation(sess, op).committed is False
    assert run_records.finalize_run(sess, run, AgentResult("cancelled", "停止")).stale is True
    assert sess.current_session_id is None and sess.last_run is None
    assert os.path.exists(run_records.inflight_path(op.session_id)), "执行前记录要留着"


def test_clicking_the_open_session_does_not_pause_its_queue(confirmation_ui):
    from src import input_queue
    ui, new_session, *_ = confirmation_ui
    a, b = new_session(), new_session()
    session.set_active(a)
    assert input_queue.enqueue(a.input_queue, input_queue.new_queue_item("接着做", []))[0]
    ui._load_session(a.current_session_id)
    assert not a.input_queue["paused"]
    ui._load_session(b.current_session_id)
    assert a.input_queue["paused"], "真切走了照旧暂停"


# ── U6 设置保存 ───────────────────────────────────────────────────

@pytest.fixture
def settings(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from src import config_apply
    from src.ui import dialogs, settings_dialog as sd
    QApplication.instance() or QApplication([])
    path = tmp_path / "config.json"
    monkeypatch.setattr(sd, "CONFIG_PATH", str(path))
    monkeypatch.setattr(config_apply, "reload_and_apply", lambda cfg: None)
    shown = []
    monkeypatch.setattr(dialogs, "warning", lambda *a, **k: shown.append((a[1], k.get("detail", ""))))

    def open_with(data):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(config, "CUSTOM_MODELS", data.get("custom_models") or [])
        return sd.SettingsDialog()

    yield open_with, path, shown, sd


def test_saving_settings_keeps_changes_made_elsewhere(settings):
    open_with, path, _shown, _sd = settings
    dlg = open_with({"context_trim_tokens": 120000})
    disk = json.loads(path.read_text(encoding="utf-8"))
    disk["mcp_servers"] = {"docs": {"command": "node"}}          # 对话框开着时手动加的
    path.write_text(json.dumps(disk), encoding="utf-8")
    dlg.fields["qwen_api_key"].setText("sk-new")
    dlg._save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["mcp_servers"] == {"docs": {"command": "node"}} and saved["qwen_api_key"] == "sk-new"
    dlg.deleteLater()


def test_editing_a_custom_model_keeps_fields_the_editor_does_not_show(settings):
    open_with, path, _shown, sd = settings
    dlg = open_with({"custom_models": [{"name": "私有", "model_id": "m", "protocol": "openai",
                                        "context_window": 400000}]})
    ed = sd._CustomModelEditor(dlg, dlg._custom_models[0])
    ed.f_name.setText("改了名")
    ed._on_save()
    dlg._custom_models[0] = ed.result_data
    dlg._save()
    saved = json.loads(path.read_text(encoding="utf-8"))["custom_models"][0]
    assert saved["context_window"] == 400000 and saved["name"] == "改了名"
    dlg.deleteLater()


def test_numbers_with_separators_are_read_and_bad_ones_stop_the_save(settings):
    open_with, path, shown, _sd = settings
    dlg = open_with({"context_trim_tokens": 120000, "agent_max_rounds": 0})
    assert dlg.fields["agent_max_rounds"].text() == "0", "0 = 不限，不能显示成默认值再被存回去"
    dlg.fields["context_trim_tokens"].setText("150,000")
    dlg._save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["context_trim_tokens"] == 150000 and saved["agent_max_rounds"] == 0

    dlg.fields["context_trim_tokens"].setText("15万")
    dlg.fields["qwen_api_key"].setText("sk-x")
    dlg._save()
    assert "上下文回收线：15万" in shown[-1][1]
    assert json.loads(path.read_text(encoding="utf-8")) == saved, "有填错的就什么都不写"
    dlg.deleteLater()
