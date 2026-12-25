"""B10b：「后台任务」页在 Python 这边的一半（ui/web_background.py）配真实子进程，禁止调用模型/CLI。网页画成什么样在 test_web_background.py。"""
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from src import background as bg, session, state
from src.loop import Timer, loop


def wait(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        loop.spin_once()
        if predicate():
            return
        time.sleep(.01)
    assert predicate(), "未达到预期状态"


class Page:
    """网页那头：记着现在画着什么，输出照发来的一截截拼。"""

    def __init__(self):
        self.view, self.scrolled, self.drawn, self.output = SimpleNamespace(_send=self._send), {}, {}, ""

    def show(self, op, what):
        self.drawn[op] = what

    def _send(self, op, cut, text):
        assert op == "bgOutput"
        self.output = text if cut < 0 else self.output[cut:] + text


@pytest.fixture(autouse=True)
def manager_env(project_dir, isolated_memory, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("真实模型/CLI/网络不可用于面板测试")

    from src import models, mcp_client
    from unittest.mock import Mock
    fake_llm = Mock()
    fake_llm.bind_tools.return_value = fake_llm
    fake_llm.invoke.side_effect = forbidden
    fake_llm.stream.side_effect = forbidden
    import socket
    # 同时保留 Python 真子进程，用可执行文件身份阻断真实 CLI。
    real_popen = subprocess.Popen
    real_kill_tree = bg._kill_proc_tree

    def guarded_popen(args, *a, **k):
        exe = str(args[0] if isinstance(args, (list, tuple)) else args).lower()
        assert "claude" not in exe, "测试禁止启动 Claude CLI"
        return real_popen(args, *a, **k)

    def kill_test_process(proc, timeout=3.0):
        if isinstance(proc, Proc):
            # 模拟对象没有系统进程身份；不能把它的 pid=0 传给 taskkill。
            proc.kill()
            return {"request_sent": True, "tree_error": "", "error": ""}
        return real_kill_tree(proc, timeout=timeout)

    # 单独持有安全守卫：恢复用例自己的失败注入时，守卫仍覆盖清理阶段。
    with pytest.MonkeyPatch.context() as guard:
        guard.setattr(models, "_create_llm", lambda *a, **k: fake_llm)
        guard.setattr(mcp_client, "init_mcp", lambda: None)
        guard.setattr(socket.socket, "connect", forbidden)
        guard.setattr(socket, "create_connection", forbidden)
        guard.setattr(subprocess, "Popen", guarded_popen)
        guard.setattr(bg, "_kill_proc_tree", kill_test_process)
        try:
            yield
        finally:
            monkeypatch.undo()
            try:
                bg.stop_all(wait_timeout=3)
            finally:
                with bg._LOCK:
                    bg._tasks.clear()
                    bg._closing = False


@pytest.fixture
def panel():
    from src.ui.web_background import WebBackground
    page = Page()
    widget = WebBackground(page)
    widget.page = page
    widget.show()
    yield widget
    widget.hide()
    widget.deleteLater()
    loop.spin_once()


def detail(panel) -> dict:
    """网页上「详情」那一半此刻画着什么。"""
    return panel.page.drawn["bgDetail"]


def click_stop(panel):
    """点画着的那个停止按钮。灰着的在网页里点不动，这里照样报上来：后台自己也要拦得住。"""
    panel._got_bgStop(detail(panel)["key"])


class Proc:
    def __init__(self, code=None):
        self.code = code
        self.pid = 0

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("fixture", timeout)
        return self.code

    def kill(self):
        self.code = -9


def register(proc=None, sess=None, command="fixture"):
    sess = sess or session.get_active()
    return bg.start(command, proc or Proc(), cwd="frozen-cwd", project="frozen-project",
                    **bg.capture_session_identity(sess), spawn_reader=False)


def select(panel, bg_id):
    """在列表里点中这一条，返回它那一行画着什么。"""
    panel.refresh()
    [row] = [r for r in panel._desk.rows() if r["id"] == bg_id]
    panel._got_bgPick(panel._keys[bg_id])
    assert panel._desk.selected == bg_id and detail(panel)["key"] == panel._keys[bg_id]
    return row


def spawn(script, sess):
    proc = subprocess.Popen([sys.executable, "-u", "-c", script],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0, stdin=subprocess.DEVNULL)
    return bg.start(script, proc, cwd="real-cwd", project="real-project",
                    **bg.capture_session_identity(sess)), proc


@pytest.mark.parametrize("fields,label", [
    ({"running": True}, "运行中"),
    ({"running": None, "exit_code": None}, "状态未知"),
    ({"running": True, "stop_in_progress": True}, "停止中"),
    ({"running": True, "stop_dispatched": True}, "已请求停止"),
    ({"running": True, "stop_error": "denied"}, "停止未确认"),
    ({"running": False, "exit_code": 0}, "主进程正常退出"),
    ({"running": False, "exit_code": 5}, "主进程异常退出"),
    ({"running": False, "exit_code": None}, "退出码未知"),
    ({"running": False, "exit_code": -9, "end_kind": "stopped"}, "停止请求后"),
])
def test_states_never_claim_task_verified(fields, label):
    from src.control.background_view import process_status
    text, _ = process_status(fields)
    assert label in text
    assert "验证通过" not in text and "任务完成" not in text


def test_two_real_commands_stop_only_selected(panel):
    first = session.get_active()
    first.current_session_id = "session-A"
    first.active_run_id = "run-A"
    second = session.Session()
    second.current_session_id = "session-B"
    a, pa = spawn("import time; print('output-A', flush=True); time.sleep(30)", first)
    b, pb = spawn("import time; print('output-B', flush=True); time.sleep(30)", second)
    try:
        wait(lambda: "output-A" in "".join(bg.get_snapshot(a)["output_tail"]))
        wait(lambda: "output-B" in "".join(bg.get_snapshot(b)["output_tail"]))
        item = select(panel, a)
        assert "session-A" in item["source"]
        assert item["code"] == "—"
        assert "run-A" in detail(panel)["info"]
        assert panel.page.output.strip() == "output-A"
        session.set_active(second)
        click_stop(panel)
        wait(lambda: not panel._desk.busy)
        assert pa.poll() is not None and pb.poll() is None
        assert "已确认主进程退出" in detail(panel)["feedback"]
        select(panel, b)
        assert panel.page.output.strip() == "output-B"
        assert "session-B" in detail(panel)["info"]
    finally:
        bg.stop(a, wait_timeout=3)
        bg.stop(b, wait_timeout=3)
        pa.wait(timeout=5)
        pb.wait(timeout=5)


def test_real_nonzero_exit_and_timer_refresh(panel):
    bg_id, proc = spawn("import sys; print('failed-output'); sys.exit(7)", session.get_active())
    proc.wait(timeout=5)
    wait(lambda: bg_id in panel._desk.snapshots and panel._desk.snapshots[bg_id]["output_complete"])
    item = select(panel, bg_id)
    assert item["code"] == "7"
    assert "异常退出" in detail(panel)["title"]
    assert "failed-output" in panel.page.output
    assert not detail(panel)["can_stop"]


def test_stopping_is_async_duplicate_safe_and_late_reply_stays_with_id(panel, monkeypatch):
    a, b = register(), register(command="other")
    select(panel, a)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls, threads = [], []
    original_stop = bg.stop

    def delayed(bg_id, **kwargs):
        calls.append(bg_id)
        threads.append(threading.get_ident())
        entered.set()
        assert release.wait(5)
        result = original_stop(bg_id, **kwargs)
        finished.set()
        return result

    monkeypatch.setattr(bg, "stop", delayed)
    main_thread = threading.get_ident()
    try:
        click_stop(panel)
        assert entered.wait(2)
        assert not detail(panel)["can_stop"]
        click_stop(panel)  # 即使程序直接重复触发也不启动第二条线程。
        select(panel, b)
        responsive = []
        Timer.singleShot(0, panel, lambda: responsive.append(True))
        wait(lambda: responsive)
        assert calls == [a] and threads[0] != main_thread
        assert "已确认主进程退出" not in detail(panel)["feedback"]
        release.set()
        assert finished.wait(3)
        # 回执排队回到界面线程，不由工作线程直接改。
        assert a in panel._desk.busy
        wait(lambda: a not in panel._desk.busy)
        assert panel._desk.selected == b and detail(panel)["can_stop"]
        assert "已确认主进程退出" not in detail(panel)["feedback"]
        select(panel, a)
        assert "已确认主进程退出" in detail(panel)["feedback"]
    finally:
        release.set()
        wait(lambda: not panel._desk.busy)


def test_stop_failure_keeps_record_and_can_retry(panel, monkeypatch):
    bg_id = register()
    select(panel, bg_id)
    monkeypatch.setattr(bg, "_kill_proc_tree", lambda *a, **k:
                        {"request_sent": False, "error": "permission denied"})
    click_stop(panel)
    wait(lambda: not panel._desk.busy)
    assert bg.get_snapshot(bg_id)["running"] is True
    assert "尚未确认" in detail(panel)["feedback"]
    assert "permission denied" in detail(panel)["note"]
    assert detail(panel)["stop"] == "重试停止" and detail(panel)["can_stop"]

    def accepted(proc, **kwargs):
        proc.kill()
        return {"request_sent": True, "tree_error": "descendants not verified"}

    monkeypatch.setattr(bg, "_kill_proc_tree", accepted)
    click_stop(panel)
    wait(lambda: not panel._desk.busy)
    assert bg.get_snapshot(bg_id)["stop_attempts"] == 2
    assert "已确认主进程退出" in detail(panel)["feedback"]
    assert "descendants not verified" in detail(panel)["note"]
    assert not detail(panel)["can_stop"]


def test_exit_before_click_does_not_dispatch_stop(panel, monkeypatch):
    proc = Proc()
    bg_id = register(proc)
    select(panel, bg_id)
    proc.code = 0
    calls = []
    monkeypatch.setattr(bg, "stop", lambda *a, **k: calls.append(a))
    click_stop(panel)
    assert not calls and not panel._desk.busy
    assert "正常退出" in detail(panel)["title"]


def test_frozen_sources_and_current_scope_do_not_change_session_binding(panel):
    a = session.get_active()
    a.current_session_id, a.active_run_id = "A", "run-A"
    a_id = register(sess=a)
    b = session.Session()
    b.current_session_id, b.is_subagent = "child-B", True
    b_id = register(sess=b)
    select(panel, b_id)
    assert "子 Agent" in detail(panel)["info"]
    assert "frozen-cwd" in detail(panel)["info"]
    assert session.get_bound() is None
    session.set_active(b)
    state.current_project = "other-project"
    panel.refresh()
    assert "frozen-project" in detail(panel)["info"]
    assert session.get_active() is b and session.get_bound() is None
    panel._got_bgScope(True)
    assert set(panel._desk.snapshots) == {b_id}
    session.set_active(a)
    panel.refresh()
    assert set(panel._desk.snapshots) == {a_id}
    assert not detail(panel)["can_stop"]  # 原选择 B 不会自动指向 A。
    assert "不在当前列表" in detail(panel)["title"]
    panel._got_bgScope(False)
    assert set(panel._desk.snapshots) == {a_id, b_id}
    assert "child-B" in detail(panel)["info"]


def test_output_tail_plaintext_loss_and_read_error(panel, monkeypatch):
    monkeypatch.setattr(bg.limits, "BG_MAX_OUTPUT_CHARS", 80)
    bg_id = register()
    with bg._LOCK:
        task = bg._tasks[bg_id]
        bg._append_output_locked(task, "x" * 100)
        bg._append_output_locked(task, "<script>raw-output</script>\n")
        task.read_error = "broken pipe"
    select(panel, bg_id)
    assert panel.page.output == "<script>raw-output</script>\n"
    notes = detail(panel)["note"]
    assert "100" in notes and "无法补读" in notes and "broken pipe" in notes
    assert "读取失败" in notes and "未捕获到输出" not in notes


def test_output_incomplete_distinct_from_no_output(panel):
    bg_id = register()
    with bg._LOCK:
        bg._tasks[bg_id].reader_done.clear()
    select(panel, bg_id)
    assert "仍在读取" in detail(panel)["note"]
    with bg._LOCK:
        bg._tasks[bg_id].reader_done.set()
    panel.refresh()
    assert "未捕获到输出" in detail(panel)["note"]


def test_source_shows_session_title_and_exited_task_does_not_offer_retry(panel):
    a = session.get_active()
    a.current_session_id, a.current_session_title = "20261028_173054_014446", "跑一下构建"
    bg_id = register(Proc(0), sess=a)
    select(panel, bg_id)
    panel.refresh()
    [row] = panel._desk.rows()
    assert "跑一下构建" in row["source"] and "20261028" not in row["source"]
    assert "20261028_173054_014446" in detail(panel)["info"], "id 留在任务信息里方便排查"
    with bg._LOCK:
        bg._tasks[bg_id].stop_requested = True
    panel.refresh()
    assert bg.get_snapshot(bg_id)["running"] is False
    assert detail(panel)["stop"] == "停止此任务" and not detail(panel)["can_stop"]


def test_evicted_selection_never_controls_another_record(panel, monkeypatch):
    monkeypatch.setattr(bg.limits, "BG_MAX_RETAINED_EXITED", 1)
    a_id = register(Proc(0))
    select(panel, a_id)
    key = detail(panel)["key"]
    b_id = register(Proc(0), command="second")
    panel.refresh()
    assert set(panel._desk.snapshots) == {b_id}
    assert panel._desk.selected == a_id
    assert not detail(panel)["can_stop"]
    assert "不能据此判断" in detail(panel)["note"]
    calls = []
    monkeypatch.setattr(bg, "stop", lambda *a, **k: calls.append(a))
    click_stop(panel)
    panel._got_bgStop(key)                               # 记录清掉以前画的那个按钮，晚到的一下
    assert not calls


def test_refresh_failure_shows_stale_data_and_disables_control(panel, monkeypatch):
    bg_id = register()
    select(panel, bg_id)
    original = bg.list_snapshots

    def fail(**kwargs):
        raise OSError("cannot snapshot")

    monkeypatch.setattr(bg, "list_snapshots", fail)
    panel.refresh()
    assert panel.page.drawn["bgPage"]["stale"] and "旧数据" in panel.page.drawn["bgPage"]["note"]
    assert not detail(panel)["can_stop"]
    click_stop(panel)
    assert not panel._desk.busy
    monkeypatch.setattr(bg, "list_snapshots", original)
    panel.refresh()
    assert detail(panel)["can_stop"]


def test_click_snapshot_failure_dispatches_nothing(panel, monkeypatch):
    bg_id = register()
    select(panel, bg_id)
    calls = []

    def fail(*args, **kwargs):
        raise OSError("cannot poll")

    monkeypatch.setattr(bg, "get_snapshot", fail)
    monkeypatch.setattr(bg, "stop", lambda *a, **k: calls.append(a))
    click_stop(panel)
    assert not calls and not panel._desk.busy
    assert "未请求停止" in detail(panel)["feedback"]


def test_unknown_process_and_failed_stop_remain_unknown(panel, monkeypatch):
    class Unknown(Proc):
        def poll(self):
            raise OSError("lost process status")

    bg_id = register(Unknown())
    item = select(panel, bg_id)
    assert item["code"] == "—" and "状态未知" in item["status"]
    calls = []
    monkeypatch.setattr(bg, "_kill_proc_tree", lambda *a, **k: calls.append(a))
    click_stop(panel)
    wait(lambda: not panel._desk.busy)
    assert not calls
    assert "状态未知" in detail(panel)["title"]
    assert "尚未确认" in detail(panel)["feedback"]
    assert "lost process status" in detail(panel)["note"]


def test_stop_thread_start_failure_reported(panel, monkeypatch):
    bg_id = register()
    select(panel, bg_id)
    monkeypatch.setattr(threading.Thread, "start", lambda *a:
                        (_ for _ in ()).throw(RuntimeError("thread unavailable")))
    click_stop(panel)
    assert not panel._desk.busy
    assert "无法启动停止线程" in detail(panel)["feedback"]
    assert bg.get_snapshot(bg_id)["running"] is True and detail(panel)["can_stop"]


def test_hide_close_and_reopen_only_change_refresh(panel):
    bg_id = register()
    select(panel, bg_id)
    assert panel._timer.isActive()
    panel.hide()
    assert not panel._timer.isActive() and bg.get_snapshot(bg_id)["running"] is True
    panel.show()
    assert panel._timer.isActive() and panel._desk.selected == bg_id


def test_destroyed_panel_tolerates_late_stop_receipt(panel, monkeypatch):
    bg_id = register()
    select(panel, bg_id)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    original_stop = bg.stop
    errors = []
    monkeypatch.setattr(threading, "excepthook", lambda args: errors.append(args.exc_value))

    def delayed(bg_id, **kwargs):
        entered.set()
        assert release.wait(5)
        result = original_stop(bg_id, **kwargs)
        finished.set()
        return result

    monkeypatch.setattr(bg, "stop", delayed)
    try:
        click_stop(panel)
        assert entered.wait(2)
        panel.deleteLater()
        loop.spin_once()
        drawn = dict(panel.page.drawn)
        release.set()
        assert finished.wait(3)
        wait(lambda: not any(t.name == f"bg-stop-{bg_id}" for t in threading.enumerate()))
        loop.spin_once()
        assert not errors and panel.page.drawn == drawn, "回执没处可去：不报错，也不去画"
        assert bg.get_snapshot(bg_id)["running"] is False
    finally:
        release.set()


def test_sidebar_entry_reuses_the_page_and_stops_looking_with_the_window(monkeypatch):
    from fake_shell import one_window, post, ready
    from src.ui.file_panel import BACKGROUND_KEY
    with one_window() as ui:
        ready(ui)
        ui.resize(1400, 860)          # 停靠栏要放得下（窗口太窄时面板先收起，拉宽才显示）
        post(ui, t="openBackground")
        widget = ui._background_panel
        # 停靠在对话区右边的「后台」标签
        assert widget.isVisible() and widget._timer.isActive()
        assert ui.file_panel.is_tab_current(BACKGROUND_KEY)
        post(ui, t="openBackground")
        assert ui._background_panel is widget
        ui.hide()
        assert not widget.isVisible() and not widget._timer.isActive()
        ui.show()
        post(ui, t="openBackground")
        assert widget.isVisible() and widget._timer.isActive()


def test_new_process_has_no_old_pid_control(panel):
    bg_id = register()
    code = """
import sys
from src import background
assert background.list_snapshots() == []
assert background.stop(sys.argv[1])['found'] is False
"""
    result = subprocess.run([sys.executable, "-c", code, bg_id], capture_output=True,
                            text=True, encoding="utf-8", timeout=10, stdin=subprocess.DEVNULL)
    assert result.returncode == 0, result.stderr


# ── dev server 识别 + "在浏览器里打开"按钮（第 6 步，§7.3）─────────

class TestDevServerUrl:
    def test_latest_output_line_wins(self):
        snap = {"output_tail": ["listening http://localhost:3000\n",
                                "ready at http://127.0.0.1:5173/\n"],
                "command": "npm run dev"}
        assert bg.dev_server_url(snap) == "http://127.0.0.1:5173"

    def test_command_fallback(self):
        snap = {"output_tail": ["building...\n"], "command": "serve --open http://127.0.0.1:8080"}
        assert bg.dev_server_url(snap) == "http://127.0.0.1:8080"

    def test_no_match_returns_empty(self):
        assert bg.dev_server_url({"output_tail": ["done\n"], "command": "pytest -q"}) == ""
        assert bg.dev_server_url({}) == ""

    def test_public_url_not_trusted(self):
        snap = {"output_tail": ["deployed https://example.com\n"], "command": "deploy"}
        assert bg.dev_server_url(snap) == ""

    def test_default_port_normalized_and_ipv6(self):
        assert bg.dev_server_url({"output_tail": ["http://localhost:80/"]}) == "http://localhost"
        assert bg.dev_server_url({"output_tail": ["http://[::1]:9000/"]}) == "http://[::1]:9000"


def test_open_browser_button_disabled_without_url(panel):
    bg_id, proc = spawn("import time; print('plain output', flush=True); time.sleep(30)",
                        session.get_active())
    try:
        wait(lambda: "plain output" in "".join(bg.get_snapshot(bg_id)["output_tail"]))
        select(panel, bg_id)
        assert not detail(panel)["can_open"]
        assert "未从任务输出识别到" in detail(panel)["open_tip"]
    finally:
        proc.kill()
        proc.wait(timeout=5)


def test_open_browser_button_passes_url_and_task_session(panel):
    """真实任务输出里的 dev server 地址 → 按钮启用 → 点击把 (url, 任务所属会话) 交给宿主。"""
    sess = session.get_active()
    called = []
    panel.open_browser_fn = lambda url, s: called.append((url, s))
    bg_id, proc = spawn(
        "import time; print('dev server at http://localhost:5173/', flush=True); time.sleep(30)",
        sess)
    try:
        wait(lambda: "localhost:5173" in "".join(bg.get_snapshot(bg_id)["output_tail"]))
        select(panel, bg_id)
        assert detail(panel)["can_open"]
        assert "http://localhost:5173（" in detail(panel)["open_tip"]
        panel._got_bgOpen(detail(panel)["key"])
        assert called == [("http://localhost:5173", sess)]
    finally:
        proc.kill()
        proc.wait(timeout=5)


def test_open_browser_button_disabled_without_host_callback(panel):
    panel.open_browser_fn = None
    bg_id, proc = spawn(
        "import time; print('http://localhost:5173', flush=True); time.sleep(30)",
        session.get_active())
    try:
        wait(lambda: "localhost:5173" in "".join(bg.get_snapshot(bg_id)["output_tail"]))
        select(panel, bg_id)
        assert not detail(panel)["can_open"], "没有宿主入口时不该给点"
    finally:
        proc.kill()
        proc.wait(timeout=5)


# ── 复审 13：通配 bind 地址归一 + 子进程无缓冲 ──────────────────────────

@pytest.mark.parametrize("line,expect", [
    ("Serving HTTP on 0.0.0.0 port 8000 (http://0.0.0.0:8000/) ...", "http://127.0.0.1:8000"),
    ("running at http://[::]:8080/", "http://127.0.0.1:8080"),
    ("listen http://localhost:3000", "http://localhost:3000"),
    ("public https://example.com/x", ""),
])
def test_dev_server_url_wildcard_normalized(line, expect):
    assert bg.dev_server_url({"output_tail": [line], "command": ""}) == expect


# 主机名 / 端口后面要有边界：只吃前缀会把 localhost.attacker.com 截成 http://localhost，
# 按钮打开的就不是输出里写的那个地址。截出来的虽然总是本机来源（不涉及信任），但地址是错的。
@pytest.mark.parametrize("line", [
    "API ready at http://localhost.attacker.com:8080/",
    "proxy -> http://127.0.0.1.nip.io:3000/",
    "open http://127.0.0.1@evil.com/ to continue",
    "open http://localhost:3000@evil.com/ to continue",
    "see http://localhost-evil.com/",
])
def test_dev_server_url_requires_a_boundary_after_the_host(line):
    assert bg.dev_server_url({"output_tail": [line], "command": ""}) == ""


@pytest.mark.parametrize("line,expect", [
    ("Server running at http://localhost:3000.", "http://localhost:3000"),      # 句末句号
    ("url=http://127.0.0.1:8080, pid=12", "http://127.0.0.1:8080"),
    ("(http://0.0.0.0:8000/)", "http://127.0.0.1:8000"),
    ("http://[::1]:9000/", "http://[::1]:9000"),
    ("open http://localhost then log in", "http://localhost"),
    ('"url": "http://127.0.0.1:5173"', "http://127.0.0.1:5173"),
])
def test_dev_server_url_boundary_keeps_normal_endings(line, expect):
    assert bg.dev_server_url({"output_tail": [line], "command": ""}) == expect


def test_command_env_sets_pythonunbuffered(monkeypatch):
    from src import tools
    monkeypatch.delenv("PYTHONUNBUFFERED", raising=False)
    env = tools._command_env()
    assert env.get("PYTHONUNBUFFERED") == "1"
    monkeypatch.setenv("PYTHONUNBUFFERED", "0")
    assert tools._command_env().get("PYTHONUNBUFFERED") == "0", "用户自己设过就不覆盖"
