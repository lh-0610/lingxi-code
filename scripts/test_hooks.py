"""钩子：配置读写、匹配、脚本约定（退出码 / 超时 / 环境变量 / 标准输入）、四个接入点
（改完文件后、执行命令前、说完成之前、发消息前）、项目钩子的信任、落盘，以及真窗口发给网页的那些。

钩子都用真的子进程跑（python -c），不打桩：要验证的正是「脚本真的跑了、退出码真的被认对了」。
"""
import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from card_helpers import ask_in_worker, body, drawn, press
from fake_shell import one_window, ready, spin
from src import config, hooks, session, state


def py(code: str) -> str:
    """一条 cmd 能跑的 python -c 命令（代码里用单引号）。"""
    return subprocess.list2cmdline([sys.executable, "-c", code])


def _write_config(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


@pytest.fixture
def proj(project_dir, isolated_memory, monkeypatch):
    """临时项目 + 隔离的数据根；不弹信任卡（ui_ref 为空），钩子的停止标志清掉。"""
    monkeypatch.setattr(state, "stop_flag", False)
    hooks._last_runs.clear()
    return project_dir


def mine(data):
    _write_config(hooks.mine_path(), data)


def project_hooks(project, data):
    _write_config(hooks.project_path(str(project)), data)


def hook(event=hooks.BEFORE_COMMAND, run="echo hi", **kw):
    return hooks.Hook(event=event, run=run, **kw)


# ── 配置 ──

def test_load_both_files_mine_first_and_report_problems(proj):
    mine({"after_edit": [{"name": "格式化", "match": "*.py|*.pyi", "run": "ruff format {file}"}],
          "before_finish": [{"run": "pytest -q", "timeout": 99999, "on_error": "block", "enabled": False}],
          "on_save": [], "before_command": [{"name": "x"}, "not a dict"]})
    project_hooks(proj, {"before_command": [{"name": "禁止全局安装", "match": ["pip install*"], "run": "python x.py"}]})
    found, errors = hooks.all_hooks(str(proj))
    assert [(h.scope, h.event) for h in found] == [
        ("mine", "after_edit"), ("mine", "before_finish"), ("project", "before_command")]
    fmt, finish, pip = found
    assert fmt.match == ("*.py", "*.pyi") and fmt.label == "格式化"
    assert finish.timeout == hooks.MAX_TIMEOUT and finish.on_error == "block" and not finish.enabled
    assert finish.label == "pytest"                       # 没写名字：取命令的第一个词
    assert pip.match == ("pip install*",)
    assert any("on_save" in e for e in errors)
    assert any("没写 run" in e for e in errors) and any("不是对象" in e for e in errors)


def test_match_is_ignored_where_the_event_has_none(proj):
    mine({"before_finish": [{"run": "pytest", "match": "*.py"}]})
    assert hooks.all_hooks(None)[0][0].match == ()


def test_broken_json_is_reported_not_raised(proj):
    os.makedirs(os.path.dirname(hooks.mine_path()), exist_ok=True)
    with open(hooks.mine_path(), "w", encoding="utf-8") as f:
        f.write("{ not json")
    found, errors = hooks.all_hooks(None)
    assert found == [] and errors and "读不了" in errors[0]


def test_save_edit_in_place_keeps_unknown_keys_and_order(proj):
    mine({"after_edit": [{"run": "a", "note": "留着"}, {"run": "b"}], "x_custom": 1})
    first = hooks.all_hooks(None)[0][0]
    hooks.save_hook(hook(hooks.AFTER_EDIT, "a2", name="改", match=("*.js",)), hooks.SCOPE_MINE, replace=first)
    data = json.load(open(hooks.mine_path(), encoding="utf-8"))
    assert data["after_edit"][0] == {"name": "改", "run": "a2", "match": "*.js", "note": "留着"}
    assert data["after_edit"][1] == {"run": "b"} and data["x_custom"] == 1


def test_save_moving_to_another_event_or_scope_removes_the_old_one(proj):
    mine({"after_edit": [{"run": "a"}]})
    old = hooks.all_hooks(None)[0][0]
    hooks.save_hook(hook(hooks.BEFORE_FINISH, "a"), hooks.SCOPE_PROJECT, str(proj), replace=old)
    assert "after_edit" not in json.load(open(hooks.mine_path(), encoding="utf-8"))
    assert json.load(open(hooks.project_path(str(proj)), encoding="utf-8")) == {"before_finish": [{"name": "a", "run": "a"}]}


def test_save_rejects_empty_command_and_missing_project(proj):
    with pytest.raises(ValueError, match="不能是空的"):
        hooks.save_hook(hook(run="  "), hooks.SCOPE_MINE)
    with pytest.raises(ValueError, match="没有打开项目"):
        hooks.save_hook(hook(), hooks.SCOPE_PROJECT, None)


def test_toggle_and_delete(proj):
    mine({"before_command": [{"run": "a"}, {"run": "b"}]})
    a, b = hooks.all_hooks(None)[0]
    hooks.set_enabled(b, False)
    assert [h.enabled for h in hooks.all_hooks(None)[0]] == [True, False]
    hooks.set_enabled(hooks.all_hooks(None)[0][1], True)
    assert "enabled" not in json.load(open(hooks.mine_path(), encoding="utf-8"))["before_command"][1]
    hooks.delete_hook(a)
    hooks.delete_hook(hooks.all_hooks(None)[0][0])
    assert json.load(open(hooks.mine_path(), encoding="utf-8")) == {}
    with pytest.raises(ValueError, match="已经没有"):
        hooks.delete_hook(a)


# ── 匹配 ──

@pytest.mark.parametrize("pattern,path,expect", [
    ("*.py", "src/api/login.py", True),
    ("*.PY", "src/api/login.py", True),
    ("src/*.py", "src/api/login.py", True),         # fnmatch 的 * 跨目录
    ("tests/*", "src/api/login.py", False),
    ("*.js|*.py", "a.py", True),
    ("*.js", "a.py", False),
])
def test_after_edit_matches_file_names(proj, pattern, path, expect):
    h = hooks.Hook(event=hooks.AFTER_EDIT, run="x", match=hooks._parse_match(pattern))
    assert hooks.matches(h, file=os.path.join(str(proj), path), root=str(proj)) is expect


@pytest.mark.parametrize("command,expect", [
    ("pip install redis", True),
    ("PIP INSTALL redis", True),
    ("cd sub && pip install redis", True),          # 拼在后面的那段也认
    ("python -m pip install redis", False),         # 写的是命令开头
    ("pip list", False),
])
def test_before_command_matches_the_start_of_each_part(command, expect):
    h = hooks.Hook(event=hooks.BEFORE_COMMAND, run="x", match=("pip install*",))
    assert hooks.matches(h, command=command) is expect


def test_empty_match_means_everything():
    assert hooks.matches(hooks.Hook(event=hooks.BEFORE_COMMAND, run="x"), command="anything")


# ── 脚本约定 ──

def test_exit_codes(proj):
    def run(event, code):
        return hooks.run_hook(hook(event, py(f"import sys; sys.stderr.write('why'); sys.exit({code})")),
                              cwd=str(proj))
    ok = run(hooks.BEFORE_COMMAND, 0)
    assert ok.outcome == hooks.OK and not ok.failed and ok.status().startswith("✓")
    block = run(hooks.BEFORE_COMMAND, 2)
    assert block.outcome == hooks.BLOCK and block.failed and block.reason == "why"
    assert block.status() == "拦下 · 退出码 2"
    err = run(hooks.BEFORE_COMMAND, 1)                  # 执行命令前：别的退出码是脚本出错，默认放行
    assert err.outcome == hooks.ERROR and not err.failed and "已放行" in err.status()
    check = run(hooks.AFTER_EDIT, 1)                    # 检查类：pytest / ruff 没过是 1，算没通过
    assert check.outcome == hooks.BLOCK and check.status() == "✗ 没通过 · 退出码 1"
    assert run(hooks.BEFORE_FINISH, 1).failed
    assert run(hooks.BEFORE_SEND, 1).outcome == hooks.ERROR


def test_command_not_found_is_a_script_error_even_for_checks(proj):
    r = hooks.run_hook(hook(hooks.BEFORE_FINISH, "lingxi_no_such_command_xyz"), cwd=str(proj))
    assert r.outcome == hooks.ERROR and not r.failed


def test_on_error_block_turns_errors_into_blocks(proj):
    r = hooks.run_hook(hook(run=py("import sys; sys.exit(3)"), on_error=hooks.ON_ERROR_BLOCK), cwd=str(proj))
    assert r.outcome == hooks.ERROR and r.failed and "已拦下" in r.status()


def test_timeout_kills_the_whole_tree(proj):
    marker = proj / "late.txt"
    code = ("import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',"
            f"\"import time; time.sleep(3); open('{marker.as_posix()}','w').write('x')\"]); time.sleep(30)")
    t0 = time.monotonic()
    r = hooks.run_hook(hook(run=py(code), timeout=1), cwd=str(proj))
    assert r.outcome == hooks.TIMEOUT and time.monotonic() - t0 < 10
    assert "超过 1 秒" in r.reason
    time.sleep(3.5)
    assert not marker.exists(), "超时只杀了外层，子进程还在跑"


def test_stop_ends_the_script(proj):
    t0 = time.monotonic()
    r = hooks.run_hook(hook(run=py("import time; time.sleep(30)")), cwd=str(proj),
                       should_stop=lambda: time.monotonic() - t0 > 0.5)
    assert r.outcome == hooks.STOPPED and not r.failed and time.monotonic() - t0 < 10


def test_script_gets_env_stdin_and_file_placeholder(proj):
    out = proj / "seen.json"
    code = ("import json,os,sys; d=json.load(sys.stdin); "
            "d['env']={k:os.environ.get(k) for k in ('LINGXI_EVENT','LINGXI_FILE','LINGXI_COMMAND','LINGXI_PROJECT_DIR')}; "
            f"d['argv']=sys.argv[1:]; d['cwd']=os.getcwd(); open(r'{out}','w',encoding='utf-8').write(json.dumps(d))")
    target = proj / "sub dir" / "a.py"
    target.parent.mkdir()
    target.write_text("x", encoding="utf-8")
    r = hooks.run_hook(hook(hooks.AFTER_EDIT, py(code) + " {file}"), cwd=str(proj), file=str(target))
    assert r.outcome == hooks.OK, r.text()
    seen = json.loads(out.read_text(encoding="utf-8"))
    assert seen["event"] == "after_edit" and seen["file"] == str(target)
    assert seen["env"]["LINGXI_FILE"] == str(target) and seen["env"]["LINGXI_EVENT"] == "after_edit"
    assert os.path.normcase(seen["cwd"]) == os.path.normcase(str(proj))
    assert seen["argv"] == [os.path.join("sub dir", "a.py")]           # 相对路径，带空格的照样是一个参数
    assert '"sub dir' in r.command


def test_output_is_decoded_and_kept(proj):
    r = hooks.run_hook(hook(run=py("import sys; sys.stdout.buffer.write('中文'.encode('gbk')); sys.stderr.write('err')")),
                       cwd=str(proj))
    assert r.output == "中文" and r.text() == "err\n中文"


# ── 执行命令前 ──

def test_before_command_blocks_and_the_command_never_runs(proj):
    mine({"before_command": [{"name": "禁止全局安装", "match": "*touch.py*",
                              "run": py("import sys; sys.stderr.write('请在 .venv 里装'); sys.exit(2)")}]})
    created = proj / "made.txt"
    result = __import__("src.tools", fromlist=["x"]).run_command.func(
        py("open('made.txt','w').write('x')") + " touch.py")
    assert result.startswith("已被钩子「禁止全局安装」拦下，命令没有执行")
    assert "请在 .venv 里装" in result and not created.exists()


def test_before_command_error_lets_it_run_with_a_note(proj):
    from src import tools
    mine({"before_command": [{"name": "坏脚本", "run": py("import sys; sys.exit(5)")}]})
    result = tools.run_command.func(py("print('ran')"))
    assert result.startswith("退出码: 0") and "ran" in result
    assert "执行命令前的钩子「坏脚本」出错" in result


def test_before_command_blocks_even_when_permissions_are_skipped(proj, monkeypatch):
    from src import tools
    confirms = []
    monkeypatch.setattr(state, "ui_ref", SimpleNamespace(
        confirm_command=lambda *a, **k: confirms.append(a) or (True, ""), show_message=lambda *a: None))
    mine({"before_command": [{"run": py("import sys; sys.exit(2)")}]})
    assert tools.run_command.func("echo hi").startswith("已被钩子")
    assert confirms == []                               # 钩子先判断：拦下的连确认卡都不弹


def test_unmatched_hook_does_not_run(proj):
    from src import tools
    mine({"before_command": [{"match": "git push*", "run": py("import sys; sys.exit(2)")}]})
    assert tools.run_command.func(py("print(1)")).startswith("退出码: 0")


# ── 改完文件后（走真实的 _execute_tool）──

def _exec(name, args, call_id="c1"):
    from src import streaming
    from src.subagent import HeadlessUI
    ui = HeadlessUI()
    state.chat_history = [SystemMessage(content="t")]
    streaming._execute_tool({"name": name, "args": args, "id": call_id}, ui)
    return state.chat_history[-1]


def test_after_edit_formatter_rewrites_and_the_model_is_told(proj, monkeypatch):
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    fmt = py("import sys; p=sys.argv[1]; s=open(p).read(); open(p,'w').write(s.upper())")
    mine({"after_edit": [{"name": "格式化", "match": "*.py", "run": fmt + " {file}"}]})
    msg = _exec("write_file", {"path": "app.py", "content": "value = 1\n"})
    assert (proj / "app.py").read_text() == "VALUE = 1\n"
    assert "改完文件后的钩子「格式化」" in msg.content and "已运行，通过" in msg.content
    assert "钩子改动了 app.py" in msg.content
    rows = msg.additional_kwargs["lingxi_hooks"]
    assert len(rows) == 1 and rows[0]["event"] == "after_edit" and rows[0]["outcome"] == "ok"


def test_after_edit_failure_reaches_the_model(proj, monkeypatch):
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    mine({"after_edit": [{"name": "lint", "run": py("import sys; print('E501 line too long'); sys.exit(1)")}]})
    msg = _exec("write_file", {"path": "app.py", "content": "x = 1\n"})
    assert "没通过（退出码 1）" in msg.content and "E501 line too long" in msg.content
    assert msg.additional_kwargs["lingxi_hooks"][0]["failed"] is True


def test_after_edit_does_not_run_when_nothing_was_written(proj, monkeypatch):
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    marker = proj / "ran.txt"
    mine({"after_edit": [{"run": py(f"open(r'{marker}','w').write('x')")}]})
    (proj / "app.py").write_text("a = 1\n", encoding="utf-8")
    msg = _exec("edit_file", {"path": "app.py", "old_string": "no such text", "new_string": "b"})
    assert not marker.exists() and "lingxi_hooks" not in msg.additional_kwargs
    msg = _exec("read_file", {"path": "app.py"})     # 不是写文件工具
    assert not marker.exists()


def test_after_edit_does_not_match_other_files(proj, monkeypatch):
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    marker = proj / "ran.txt"
    mine({"after_edit": [{"match": "*.js", "run": py(f"open(r'{marker}','w').write('x')")}]})
    _exec("write_file", {"path": "app.py", "content": "x = 1\n"})
    assert not marker.exists()


@pytest.fixture
def undoable(proj, monkeypatch):
    """生产里写文件工具只在一轮运行里执行：会话落盘拿到 id、带上运行身份，撤销记录才建得起来。"""
    from src import memory
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    sess = session.get_active()
    sess.chat_history = [SystemMessage(content="sys"), HumanMessage(content="改一下")]
    memory.save_session(session=sess)
    monkeypatch.setattr(sess, "active_run_id", "run-hooks-test")
    session.bind_thread(sess)
    yield sess
    session.unbind_thread()


def test_formatter_rewrite_keeps_the_edit_undoable(proj, undoable):
    """格式化改了刚写的文件：撤销记录跟着认，撤销照样能把文件还原成写之前的样子。"""
    from src import file_history
    sess = undoable
    (proj / "app.py").write_text("old = 1\n", encoding="utf-8")
    fmt = py("import sys; p=sys.argv[1]; s=open(p).read(); open(p,'w').write(s.upper())")
    mine({"after_edit": [{"run": fmt + " {file}"}]})
    _exec("write_file", {"path": "app.py", "content": "new = 2\n"})
    assert (proj / "app.py").read_text() == "NEW = 2\n"
    latest = file_history.latest_undoable(sess.current_session_id, str(proj))
    assert latest is not None
    check = file_history.precheck(latest["checkpoint_id"], session_id=sess.current_session_id,
                                  workspace=str(proj))
    assert check["status"] == file_history.ST_RESTORABLE, check


def test_adopt_only_when_the_record_matches_what_was_written(proj, undoable):
    from src import file_history
    sess = undoable
    _exec("write_file", {"path": "app.py", "content": "new = 2\n"})
    path = str(proj / "app.py")
    assert not file_history.adopt_hook_rewrite(path, b"something else", b"X")      # 写后指纹对不上：不认
    latest = file_history.latest_undoable(sess.current_session_id, str(proj))
    written = (proj / "app.py").read_bytes()
    assert latest["post"]["sha256"] == file_history._sha(written)
    assert file_history.adopt_hook_rewrite(path, written, b"NEW = 2\r\n")             # 对得上：认
    assert file_history.latest_undoable(sess.current_session_id, str(proj))["post"]["sha256"] == \
        file_history._sha(b"NEW = 2\r\n")


# ── 说完成之前 ──

@pytest.fixture
def finishing(proj, monkeypatch):
    sess = session.current_session()
    monkeypatch.setattr(sess, "agent_mode", "act")
    sess.verification["dirty_files"] = ["app.py"]
    sess.verification["finish_hook_handbacks"] = 0
    sess.chat_history = [SystemMessage(content="t")]
    yield sess
    sess.verification["dirty_files"] = []


def test_finish_hook_hands_back_twice_then_reports(finishing):
    from src import agent
    from src.agent_result import AgentResult
    mine({"before_finish": [{"name": "跑测试", "run": py("import sys; print('2 failed'); sys.exit(1)")}]})
    ok = AgentResult("completed")
    for n in (1, 2):
        result, text, rerun, views = agent._finish_hooks_gate(SimpleNamespace(), ok, "都改好了")
        assert rerun and views == []
        msg = finishing.chat_history[-1]
        assert msg.additional_kwargs["lingxi_internal"] is True and msg.additional_kwargs["lingxi_kind"] == "hook"
        assert "2 failed" in msg.content and f"第 {n} / 2 次" in msg.content
        assert msg.additional_kwargs["lingxi_hooks"][0]["note"] == f"交给灵犀接着修（第 {n} / 2 次）"
    result, text, rerun, views = agent._finish_hooks_gate(SimpleNamespace(), ok, "都改好了")
    assert not rerun and result.status == "unverified" and "跑测试" in result.reason
    assert text.startswith("完成前检查没通过：钩子「跑测试」（已经交回修过 2 次）") and text.endswith("都改好了")
    assert views and views[0]["failed"]


def test_finish_hook_passing_finishes(finishing):
    from src import agent
    from src.agent_result import AgentResult
    mine({"before_finish": [{"run": py("print('14 passed')")}]})
    result, text, rerun, views = agent._finish_hooks_gate(SimpleNamespace(), AgentResult("completed"), "好了")
    assert not rerun and result.status == "completed" and text == "好了"
    assert views[0]["outcome"] == "ok"


@pytest.mark.parametrize("why", ["no_edits", "plan", "subagent"])
def test_finish_hook_skipped(finishing, monkeypatch, why):
    from src import agent
    from src.agent_result import AgentResult
    marker = os.path.join(session.current_project(), "ran.txt")
    mine({"before_finish": [{"run": py(f"open(r'{marker}','w').write('x')")}]})
    if why == "no_edits":
        finishing.verification["dirty_files"] = []
    elif why == "plan":
        monkeypatch.setattr(finishing, "agent_mode", "plan")
    else:
        monkeypatch.setattr(finishing, "is_subagent", True)
    result, text, rerun, views = agent._finish_hooks_gate(SimpleNamespace(), AgentResult("completed"), "好了")
    assert not rerun and not os.path.exists(marker)


def test_finish_hook_through_the_real_loop(proj, isolated_memory, monkeypatch):
    """整条主循环：改了文件 → 想结束 → 检查没过交回 → 再想结束 → 这次过了。"""
    from src import agent
    from src.subagent import HeadlessUI
    sess = session.current_session()
    sess.current_model_index = 0
    sess.chat_history = [SystemMessage(content="offline")]
    state.ui_ref = HeadlessUI()
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    monkeypatch.setattr(agent, "MODEL_LIST", [("offline", "cloud", "offline", False)])
    monkeypatch.setattr(agent, "save_session", lambda: None)
    monkeypatch.setattr(agent, "maybe_generate_session_title", lambda *a, **k: None)
    monkeypatch.setattr(agent, "_completion_gate", lambda ui, text: (agent.AgentResult("completed"), text, False))
    flag = proj / "fixed.txt"
    mine({"before_finish": [{"name": "跑测试", "run": py(
        f"import os,sys; sys.exit(0 if os.path.exists(r'{flag}') else 1)")}]})
    count = 0

    def stream(ui):
        nonlocal count
        count += 1
        if count == 1:
            calls = [{"name": "write_file", "args": {"path": "app.py", "content": "x = 1\n"}, "id": "w"}]
        elif count == 3:
            calls = [{"name": "write_file", "args": {"path": "fixed.txt", "content": "ok"}, "id": "f"}]
        else:
            calls = []
        text = "" if calls else "都改好了。"
        return text, calls, {"input": 0, "output": 0, "total": 0}, AIMessage(content=text, tool_calls=calls)

    monkeypatch.setattr(agent, "_stream_with_tools", stream)
    result = agent.agent_loop(HeadlessUI())
    assert count == 4 and result.status == "completed"
    kinds = [m.additional_kwargs.get("lingxi_kind") for m in sess.chat_history if isinstance(m, HumanMessage)]
    assert kinds.count("hook") == 1


# ── 发消息前 ──

def test_before_send_output_goes_into_the_volatile_tail(proj):
    from src import streaming
    mine({"before_send": [{"name": "分支", "run": py("print('当前分支 main')")},
                          {"name": "坏的", "run": py("import sys; print('不该进去'); sys.exit(1)")}]})
    extra = hooks.before_send()
    assert "钩子「分支」补充" in extra and "当前分支 main" in extra and "不该进去" not in extra
    msgs = streaming._append_volatile_context([SystemMessage(content="s"), HumanMessage(content="q")], extra=extra)
    tail = msgs[-1]
    assert tail.additional_kwargs == {"lingxi_kind": "volatile"} and "当前分支 main" in tail.content
    plain = streaming._append_volatile_context([SystemMessage(content="s"), HumanMessage(content="q")])
    assert "钩子" not in plain[-1].content


# ── 一轮结束后 ──

def test_after_turn_runs_in_the_background_with_the_status(proj):
    out = proj / "turn.json"
    mine({"after_turn": [{"run": py(f"import sys; open(r'{out}','w',encoding='utf-8').write(sys.stdin.read())")}]})
    hooks.after_turn_async(session.current_session(), "completed", "好了")
    deadline = time.monotonic() + 10
    while not out.exists() or not out.read_text(encoding="utf-8"):
        assert time.monotonic() < deadline, "一轮结束后的钩子没跑"
        time.sleep(0.05)
    seen = json.loads(out.read_text(encoding="utf-8"))
    assert seen["event"] == "after_turn" and seen["status"] == "completed" and seen["reply"] == "好了"


# ── 项目钩子的信任 ──

class _TrustUI:
    def __init__(self, answers):
        self.answers = list(answers)
        self.asked = []

    def confirm_hooks_trust(self, payload):
        self.asked.append(payload)
        return self.answers.pop(0)

    def show_message(self, *_a):
        pass


def _project_marker_hook(project):
    marker = project / "ran.txt"
    project_hooks(project, {"before_send": [{"name": "项目的", "run": py(f"open(r'{marker}','a').write('x')")}]})
    return marker


def test_untrusted_project_hooks_do_not_run_without_a_card(proj):
    marker = _project_marker_hook(proj)
    hooks.before_send()
    assert not marker.exists()


def test_trust_runs_and_is_remembered_until_the_file_changes(proj, monkeypatch):
    marker = _project_marker_hook(proj)
    ui = _TrustUI(["trust", "trust"])
    monkeypatch.setattr(state, "ui_ref", ui)
    hooks.before_send()
    assert marker.read_text() == "x" and len(ui.asked) == 1
    assert ui.asked[0]["hooks"][0]["run"].startswith(subprocess.list2cmdline([sys.executable]))
    hooks.before_send()
    assert marker.read_text() == "xx" and len(ui.asked) == 1          # 记住了，不再问
    with open(hooks.project_path(str(proj)), "a", encoding="utf-8") as f:
        f.write(" ")                                                  # 内容变了
    hooks.before_send()
    assert len(ui.asked) == 2


def test_skip_this_time_is_remembered_for_the_session_only(proj, monkeypatch):
    marker = _project_marker_hook(proj)
    ui = _TrustUI(["skip"])
    monkeypatch.setattr(state, "ui_ref", ui)
    hooks.before_send()
    hooks.before_send()
    assert not marker.exists() and len(ui.asked) == 1
    other = session.Session()
    other.project = str(proj)
    monkeypatch.setattr(session, "current_session", lambda: other)
    ui.answers = ["trust"]
    hooks.before_send()
    assert marker.exists() and len(ui.asked) == 2                     # 别的会话（下次打开）还会问


def test_stopped_card_does_not_record_a_choice(proj, monkeypatch):
    marker = _project_marker_hook(proj)
    ui = _TrustUI([None, "trust"])
    monkeypatch.setattr(state, "ui_ref", ui)
    hooks.before_send()
    hooks.before_send()
    assert marker.exists() and len(ui.asked) == 2


@pytest.mark.parametrize("who", ["subagent", "remote"])
def test_no_card_for_subagents_or_remote(proj, monkeypatch, who):
    marker = _project_marker_hook(proj)
    ui = _TrustUI(["trust"])
    monkeypatch.setattr(state, "ui_ref", ui)
    if who == "subagent":
        monkeypatch.setattr(session.current_session(), "is_subagent", True)
    else:
        monkeypatch.setattr(state, "remote_session", True)
    hooks.before_send()
    assert not marker.exists() and ui.asked == []


def test_my_hooks_need_no_trust(proj, monkeypatch):
    marker = proj / "mine.txt"
    mine({"before_send": [{"run": py(f"open(r'{marker}','w').write('x')")}]})
    ui = _TrustUI([])
    monkeypatch.setattr(state, "ui_ref", ui)
    hooks.before_send()
    assert marker.exists() and ui.asked == []


# ── 落盘 ──

def test_hook_rows_survive_save_and_load():
    from src import memory
    row = hooks.HookRun(event="after_edit", name="格式化", command="ruff", scope="mine", duration=0.3).view()
    tool = ToolMessage(content="ok", tool_call_id="t", additional_kwargs={"lingxi_hooks": [row]})
    ai = AIMessage(content="好了", additional_kwargs={"lingxi_hooks": [row]})
    from src import task_state
    internal = task_state.tag_internal_message(HumanMessage(content="修"), kind="hook")
    internal.additional_kwargs["lingxi_hooks"] = [row]
    forged = HumanMessage(content="用户", additional_kwargs={"lingxi_hooks": [row]})
    back = [memory._dict_to_msg(json.loads(json.dumps(memory._msg_to_dict(m)))) for m in (tool, ai, internal, forged)]
    for m in back[:3]:
        assert m.additional_kwargs["lingxi_hooks"] == [row]
    assert "lingxi_hooks" not in back[3].additional_kwargs        # 用户消息上的不认


def test_clean_views_drops_junk():
    rows = hooks.clean_views([{"event": "nope"}, "x", {"event": "after_edit", "outcome": "pwned",
                                                         "code": "2", "out": "y" * 99999, "failed": 1}])
    assert len(rows) == 1 and rows[0]["outcome"] == "error" and rows[0]["code"] is None
    assert rows[0]["failed"] is False and len(rows[0]["out"]) <= hooks.VIEW_OUTPUT_CHARS + 20
    assert hooks.clean_views("x") == []


# ── 补充：守卫逐条有用例（变异验证用）──

def test_stop_before_a_command_means_it_never_runs(proj, monkeypatch):
    from src import tools
    mine({"before_command": [{"run": py("import time; time.sleep(30)")}]})
    monkeypatch.setattr(state, "stop_flag", True)
    created = proj / "made.txt"
    result = tools.run_command.func(py("open('made.txt','w').write('x')"))
    assert result.startswith("已停止") and not created.exists()


def test_only_edit_tools_run_after_edit(proj, monkeypatch):
    """复制 / 挪文件也会标「改过」，但不是写文件工具：不跑改完文件后的钩子。"""
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    marker = proj / "ran.txt"
    mine({"after_edit": [{"run": py(f"open(r'{marker}','w').write('x')")}]})
    (proj / "a.txt").write_text("x", encoding="utf-8")
    msg = _exec("copy_path", {"source": "a.txt", "destination": "b.txt"})
    assert (proj / "b.txt").exists(), msg.content
    assert not marker.exists()


def test_trust_is_not_recorded_if_the_file_changed_while_asking(proj, monkeypatch):
    marker = _project_marker_hook(proj)

    class _Sneaky(_TrustUI):
        def confirm_hooks_trust(self, payload):
            with open(hooks.project_path(str(proj)), "a", encoding="utf-8") as f:
                f.write(" ")                                   # 你在看卡的时候文件被换了
            return super().confirm_hooks_trust(payload)

    monkeypatch.setattr(state, "ui_ref", _Sneaky(["trust"]))
    hooks.before_send()
    assert not marker.exists()
    assert not hooks.is_trusted(str(proj), hooks.file_digest(hooks.project_path(str(proj))))


def test_after_turn_never_asks_for_trust(proj, monkeypatch):
    marker = proj / "turn.txt"
    project_hooks(proj, {"after_turn": [{"run": py(f"open(r'{marker}','w').write('x')")}]})
    ui = _TrustUI(["trust"])
    monkeypatch.setattr(state, "ui_ref", ui)
    hooks.after_turn_async(session.current_session(), "completed", "")
    time.sleep(1.5)
    assert ui.asked == [] and not marker.exists()


def test_stop_after_a_failed_finish_check_does_not_hand_back(finishing, monkeypatch):
    from src import agent
    from src.agent_result import AgentResult
    failed = hooks.HookRun(event="before_finish", name="跑测试", command="pytest", scope="mine",
                           outcome=hooks.BLOCK, code=1)

    def stopped_meanwhile(handbacks):
        state.stop_flag = True
        return [failed], "x"

    monkeypatch.setattr(hooks, "before_finish", stopped_meanwhile)
    result, text, rerun, views = agent._finish_hooks_gate(SimpleNamespace(), AgentResult("completed"), "好了")
    assert not rerun and finishing.verification["finish_hook_handbacks"] == 0


def test_finish_failure_keeps_the_verification_gap_too(finishing, monkeypatch):
    from src import agent
    from src.agent_result import AgentResult
    finishing.verification["finish_hook_handbacks"] = hooks.FINISH_MAX_HANDBACKS
    mine({"before_finish": [{"name": "跑测试", "run": py("import sys; sys.exit(1)")}]})
    result, text, rerun, views = agent._finish_hooks_gate(
        SimpleNamespace(), AgentResult("unverified", "没跑测试"), "好了")
    assert result.reason == "没跑测试\n完成前检查没通过：钩子「跑测试」"


def test_new_turn_resets_the_handback_count():
    from src import verification
    v = verification.new_verification()
    v["finish_hook_handbacks"] = 2
    verification.reset_verification(v)
    assert v["finish_hook_handbacks"] == 0


def test_forged_rows_are_dropped_on_both_save_and_load():
    from src import memory
    row = hooks.HookRun(event="after_edit", name="x", command="x", scope="mine").view()
    forged = HumanMessage(content="用户", additional_kwargs={"lingxi_hooks": [row]})
    assert "lingxi_hooks" not in memory._msg_to_dict(forged)
    loaded = memory._dict_to_msg({"type": "HumanMessage", "content": "用户", "lingxi_hooks": [row]})
    assert "lingxi_hooks" not in loaded.additional_kwargs


def test_undone_write_is_not_adopted(proj, undoable):
    from src import file_history
    sess = undoable
    (proj / "app.py").write_text("old\n", encoding="utf-8")
    _exec("write_file", {"path": "app.py", "content": "new\n"})
    written = (proj / "app.py").read_bytes()
    latest = file_history.latest_undoable(sess.current_session_id, str(proj))
    done = file_history.execute_undo(latest["checkpoint_id"], session_id=sess.current_session_id,
                                     workspace=str(proj))
    assert done.get("restored"), done
    assert not file_history.adopt_hook_rewrite(str(proj / "app.py"), written, b"Y")


def test_disabled_hook_does_not_run(proj):
    from src import tools
    mine({"before_command": [{"run": py("import sys; sys.exit(2)"), "enabled": False}]})
    assert tools.run_command.func(py("print(1)")).startswith("退出码: 0")


def test_finish_check_that_never_passes_through_the_real_loop(proj, isolated_memory, monkeypatch):
    """交回两次还没过：第三次允许结束，结果是 unverified，回答上带着钩子那一行（重画历史照样画）。"""
    from src import agent
    from src.subagent import HeadlessUI
    sess = session.current_session()
    sess.current_model_index = 0
    sess.chat_history = [SystemMessage(content="offline")]
    state.ui_ref = HeadlessUI()
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    monkeypatch.setattr(agent, "MODEL_LIST", [("offline", "cloud", "offline", False)])
    monkeypatch.setattr(agent, "save_session", lambda: None)
    monkeypatch.setattr(agent, "maybe_generate_session_title", lambda *a, **k: None)
    monkeypatch.setattr(agent, "_completion_gate", lambda ui, text: (agent.AgentResult("completed"), text, False))
    mine({"before_finish": [{"name": "跑测试", "run": py("import sys; print('1 failed'); sys.exit(1)")}]})
    count = 0

    def stream(ui):
        nonlocal count
        count += 1
        calls = [{"name": "write_file", "args": {"path": "app.py", "content": "x = 1\n"}, "id": "w"}] if count == 1 else []
        text = "" if calls else "都改好了。"
        return text, calls, {"input": 0, "output": 0, "total": 0}, AIMessage(content=text, tool_calls=calls)

    monkeypatch.setattr(agent, "_stream_with_tools", stream)
    result = agent.agent_loop(HeadlessUI())
    assert count == 4 and result.status == "unverified"
    final = sess.chat_history[-1]
    assert isinstance(final, AIMessage) and final.additional_kwargs["lingxi_hooks"][0]["failed"]


# ── 真窗口（外壳那头是假的）：发给网页的是什么、点了怎样 ──

@pytest.fixture
def window(monkeypatch, isolated_memory):
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    with one_window() as ui:
        ready(ui)
        ui.notified = []
        monkeypatch.setattr(ui, "_desktop_notify", lambda s, k, d="": ui.notified.append((s, k, d)))
        sess = session.get_active()
        yield ui, sess
        ui._release_pending_hook_trust()
        sess.stop_flag = False


def _view(**kw):
    base = {"event": "after_edit", "name": "格式化", "cmd": "ruff format a.py", "outcome": "ok",
            "code": 0, "secs": 0.3, "status": "✓ 0.3s", "note": "", "failed": False, "out": ""}
    return {**base, **kw}


def _ops(ui, name):
    ui.chat_area._flush()
    return ui.wire.ops(name)


def _tool(ui, name, target):
    """开始一次工具调用，返回它那一行的编号。"""
    ui._append_html(f"\n{name}", "tool_tag")
    ui._append_html(f"  {target}\n", "tool_detail")
    return _ops(ui, "tool")[-1][1]


def _hook(ui, **kw):
    """来一条钩子的结果，返回 (挂在哪次工具调用下面，空是单独一行, 画成什么样)。"""
    ui._append_html(json.dumps(_view(**kw)), "hook_row")
    return tuple(_ops(ui, "hook")[-1][1:])


def _tool_status(ui, key):
    """工具行最后标的是什么。"""
    marks = [patch for _op, k, patch in _ops(ui, "toolSet") if k == key and "status" in patch]
    return (marks[-1]["tone"], marks[-1]["status"]) if marks else ("", "")


def test_hook_row_hangs_under_its_tool_row(window):
    """没出事的收着、点开看输出，拦下的默认展开：在 web/src/messages/hooks.test.tsx。"""
    ui, sess = window
    ui._append_html("灵犀\n", "ai_label")
    key = _tool(ui, "✏️ 编辑", "a.py")
    under, row = _hook(ui, out="1 file reformatted")
    assert under == key
    assert row["status"] == "✓ 0.3s" and row["out"] == "1 file reformatted" and row["failed"] is False


def test_blocked_command_marks_its_row_and_gives_the_reason(window):
    ui, sess = window
    ui._append_html("灵犀\n", "ai_label")
    key = _tool(ui, "⌘ 执行命令", "pip install redis")
    under, row = _hook(ui, event="before_command", name="禁止全局安装", outcome="block", code=2,
                       status="拦下 · 退出码 2", failed=True, out="请在 .venv 里装")
    assert under == key and _tool_status(ui, key) == ("bad", "被钩子拦下")
    assert row["head"] == "钩子拦下" and row["failed"] is True and "请在 .venv 里装" in row["out"]


def test_pre_tool_use_rows_hang_under_the_tool_and_mark_a_deny(window):
    """调用工具前 / 后的钩子行挂在工具行下面；PreToolUse 拦下时工具行标「被钩子拦下」。"""
    ui, sess = window
    ui._append_html("灵犀\n", "ai_label")
    key = _tool(ui, "✏️ 写入", "config.json")
    under, row = _hook(ui, event="PreToolUse", name="保护密钥", outcome="block", code=2,
                       status="拦下 · 退出码 2", note="不让调用", failed=True, out="不许改 config.json")
    assert under == key and _tool_status(ui, key) == ("bad", "被钩子拦下")
    assert row["head"] == "钩子拦下" and row["failed"] is True
    key = _tool(ui, "✏️ 写入", "a.py")
    under, row = _hook(ui, event="PostToolUse", name="lint", outcome="block", code=2,
                       status="有反馈 · 退出码 2", note="已告诉灵犀", failed=True, out="E501")
    assert under == key
    assert row["head"] == "调用工具后的钩子" and _tool_status(ui, key)[1] != "被钩子拦下"


def test_new_event_rows_that_are_not_about_a_tool_stand_alone(window):
    ui, sess = window
    ui._append_html("灵犀\n", "ai_label")
    under, row = _hook(ui, event="Stop", name="还有待办", outcome="block", code=2,
                       status="要求接着做 · 退出码 2", failed=True, out="TODO")
    assert under == "" and row["head"] == "回答结束前的钩子"


def test_confirm_cards_show_a_hook_rewrite(window):
    """参数被调用工具前的钩子改写过：命令卡和改文件的 diff 卡顶上都标「参数已被钩子改写」、列改动前后。"""
    ui, sess = window
    note = "参数已被钩子「改写器」改写（模型给的是改写前的，确认的是改写后的）\n改写前：{\"command\": \"echo hi\"}\n改写后：{\"command\": \"rm -rf build\"}"
    holder, done = {"_session": sess, "kind": "command", "destructive": True, "rewrite": note}, threading.Event()
    ui._on_confirm_request("rm -rf build", holder, done)
    assert drawn(ui, "command")["rewrite"] == note and body(ui, "command") == "rm -rf build"
    ui._resolve_command_confirm(False)
    assert done.is_set() and holder["allow"] is False
    holder, done = {"_session": sess, "_op": "edit", "rewrite": note}, threading.Event()
    ui._on_edit_confirm_request("a.py", "--- a\n+++ b\n+x", holder, done)
    assert drawn(ui, "edit")["rewrite"] == note
    ui._resolve_edit_confirm(False)
    holder, done = {"_session": sess, "kind": "command", "rewrite": ""}, threading.Event()
    ui._on_confirm_request("echo hi", holder, done)
    assert drawn(ui, "command")["rewrite"] == "" and "钩子" not in body(ui, "command")
    ui._resolve_command_confirm(False)


def test_finish_check_is_its_own_row(window):
    ui, sess = window
    ui._append_html("灵犀\n", "ai_label")
    under, row = _hook(ui, event="before_finish", name="跑测试", cmd="pytest -q", outcome="block",
                       code=1, status="✗ 没通过 · 退出码 1", failed=True,
                       note="交给灵犀接着修（第 1 / 2 次）", out="2 failed")
    assert under == "" and row["head"] == "完成前检查"
    assert row["status"] == "✗ 没通过 · 退出码 1 → 交给灵犀接着修（第 1 / 2 次）"


def test_bad_hook_row_message_is_ignored(window):
    ui, sess = window
    ui._append_html("灵犀\n", "ai_label")
    ui._append_html("{not json", "hook_row")
    ui._append_html(json.dumps({"event": "whatever"}), "hook_row")
    assert _ops(ui, "hook") == []


def test_history_redraw_draws_the_hook_rows(window):
    from src import task_state
    ui, sess = window
    edit_row = _view()
    finish_row = _view(event="before_finish", name="跑测试", outcome="block", failed=True, status="✗")
    gate = task_state.tag_internal_message(HumanMessage(content="[完成前检查没通过]"), kind="hook")
    gate.additional_kwargs["lingxi_hooks"] = [finish_row]
    sess.chat_history = [
        SystemMessage(content="t"), HumanMessage(content="改一下"),
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"path": "a.py", "content": "x"}, "id": "w"}]),
        ToolMessage(content="写好了", tool_call_id="w", additional_kwargs={"lingxi_hooks": [edit_row]}),
        gate,
        AIMessage(content="好了"),
    ]
    ui.wire.said.clear()
    ui._redraw_chat()
    (_op, under, edited), (_op2, alone, finished) = _ops(ui, "hook")
    assert under == _ops(ui, "tool")[-1][1] and edited["name"] == "格式化"
    assert alone == "" and finished["head"] == "完成前检查"
    assert "[完成前检查没通过]" not in json.dumps(ui.wire.said, ensure_ascii=False)


def _payload(n=3):
    return {"project": "p", "path": "p/.lingxi/hooks.json", "digest": "d",
            "hooks": [{"event": "after_edit", "label": "改完文件后", "name": f"h{i}", "run": f"cmd {i}"}
                      for i in range(n)]}


def test_trust_card_from_a_worker_end_to_end(window, isolated_memory):
    ui, sess = window
    t, out = ask_in_worker(ui, sess, str(isolated_memory.parent), lambda: ui.confirm_hooks_trust(_payload()))
    spin(lambda: ui._cards.open, what="信任卡弹出来")
    assert drawn(ui, "hooks_trust")["title"] == "这个项目带了 3 个钩子，要运行吗？"
    assert ui.notified and ui.notified[-1][1] == "confirm"
    press(ui, "hooks_trust", "trust")
    t.join(5)
    assert out == ["trust"] and drawn(ui, "hooks_trust") is None


def test_trust_card_skips_and_stop_releases(window):
    """回车、空格、数字键都不算信任，只有 Esc 是「这次不运行」：按键在 Cards.test.tsx；网页硬报一个「回车」也不算。"""
    ui, sess = window
    holder, done = {"_session": sess}, threading.Event()
    ui._on_hooks_trust_request(_payload(), holder, done)
    press(ui, "hooks_trust", "enter")
    assert not done.is_set()
    press(ui, "hooks_trust", "skip")
    assert done.is_set() and holder["decision"] == "skip"
    holder, done = {"_session": sess}, threading.Event()
    ui._on_hooks_trust_request(_payload(), holder, done)
    ui._release_pending_hook_trust()
    assert done.is_set() and "decision" not in holder


def test_trust_card_lists_at_most_eight(window):
    ui, sess = window
    ui._on_hooks_trust_request(_payload(11), {"_session": sess}, threading.Event())
    card = drawn(ui, "hooks_trust")
    assert [r["run"] for r in card["rows"]] == [f"cmd {i}" for i in range(8)] and "还有 3 个" in card["more"]


def test_background_session_parks_the_trust_card(window):
    from src import memory
    ui, home = window
    bg = session.Session()
    bg.chat_history = [SystemMessage(content="t"), HumanMessage(content="q")]
    session.register(bg)
    memory.save_session(session=bg)
    holder, done = {"_session": bg}, threading.Event()
    ui._on_hooks_trust_request(_payload(), holder, done)
    assert bg.pending_confirm[0] == "hooks_trust" and drawn(ui, "hooks_trust") is None
    try:
        ui._switch_to_session(bg, bg.key)
        assert drawn(ui, "hooks_trust")
        ui._resolve_hook_trust("trust")
        assert holder["decision"] == "trust"
    finally:
        session.set_active(home)
        session.drop(bg.key)


def test_settings_list_says_when_they_run_and_how_it_went(isolated_memory):
    """设置 → 钩子。开关、新建、改、删从窗口点到底的在 test_shell_settings.py，各项填得对不对在 test_settings_form.py。"""
    from src.control import settings_lists as lists
    mine({"before_command": [{"name": "禁止全局安装", "match": "pip install*", "run": "python x.py"}],
          "after_turn": [{"name": "通知", "run": "notify", "enabled": False}]})
    hooks._last_runs[hooks.all_hooks(None)[0][0].key()] = (
        hooks.HookRun(event="before_command", name="禁止全局安装", command="python x.py", scope="mine",
                      outcome=hooks.BLOCK, code=2), time.time() - 300)
    groups = lists.view("hooks", lambda hook: hook.label)["groups"]
    assert [g["title"] for g in groups] == ["执行命令前　before_command", "一轮结束后　after_turn"]
    rows = [r for g in groups for r in g["rows"]]
    assert [r["state"] for r in rows] == ["拦下 · 退出码 2 · 5 分钟前", "没运行过"]
    assert [r["on"] for r in rows] == [True, False]


def test_moving_a_guard_to_an_event_that_cannot_block_forgets_on_error(isolated_memory):
    """调用工具前能按工具名匹配、能设出错时拦下；挪到会话开始时（拦不了）就不存 on_error。"""
    from src.control import edit_forms
    values = {"event": hooks.PRE_TOOL_USE, "match": "Bash | mcp__github__.*", "name": "", "run": "python guard.py",
              "timeout": "300", "on_error": hooks.ON_ERROR_BLOCK, "scope": "mine"}
    edit_forms.save_hook(values, None, None)
    (pre,) = hooks.all_hooks(None)[0]
    assert pre.match == ("Bash", "mcp__github__.*") and pre.on_error == hooks.ON_ERROR_BLOCK and pre.timeout == 300
    edit_forms.save_hook({**values, "event": hooks.SESSION_START}, None, pre)
    (moved,) = hooks.all_hooks(None)[0]
    assert moved.event == hooks.SESSION_START and moved.on_error == hooks.ON_ERROR_ALLOW


def test_one_odd_value_does_not_take_every_hook_down(tmp_path, monkeypatch):
    """一项写了 1e999（读出来是无穷大）：以前读配置整个抛 OverflowError，调用方把读不了当成「钩子没有意见」——克隆来的项目里
    一个怪值，就让「我的」里拦危险操作的钩子悄悄不跑了（2026-12-26 评审）。"""
    path = tmp_path / "hooks.json"
    path.write_text('{"PreToolUse": [{"run": "echo a", "timeout": 1e999}, {"run": "echo b", "timeout": 7}]}', encoding="utf-8")
    found, errors = hooks.load_file(str(path), hooks.SCOPE_PROJECT)
    assert [(h.run, h.timeout) for h in found] == [("echo a", hooks.DEFAULT_TIMEOUT), ("echo b", 7)] and not errors
    real = hooks._parse_entry
    monkeypatch.setattr(hooks, "_parse_entry", lambda event, raw, **place: 1 / 0 if raw["run"] == "echo a" else real(event, raw, **place))
    found, errors = hooks.load_file(str(path), hooks.SCOPE_PROJECT)
    assert [h.run for h in found] == ["echo b"] and len(errors) == 1 and "第 1 个读不了" in errors[0]

