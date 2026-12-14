"""钩子的主流写法（Claude Code / Codex 同名的九个时机）：PreToolUse、PostToolUse、UserPromptSubmit、
SessionStart、SessionEnd、PreCompact、SubagentStart、SubagentStop、Stop。

钩子一律是真的子进程（python -c），不打桩：要验证的正是「脚本真的跑了、拿到的 JSON 对、退出码和
标准输出 JSON 真的被认对了」。工具调用走真实的 streaming._execute_tool，主循环走真实的 agent.agent_loop
（只把调模型那一步换掉），子 Agent 走真实的 subagent.spawn（git worktree 照建，只换掉子 Agent 的模型循环）。
"""
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from src import config, hooks, session, state


def py(code: str) -> str:
    """一条 cmd 能跑的 python -c 命令。代码里别用双引号（cmd 会把引号状态搅乱），JSON 用 json.dumps 生成。"""
    return subprocess.list2cmdline([sys.executable, "-c", code])


def rec(out, *, code=0, obj=None, stdout="", stderr="", sleep=0, exit_if_exists=None):
    """记录型钩子：把标准输入的 JSON（加几个环境变量）追加到 out 一行，然后按参数输出 / 退出。
    obj 给了就把它 json.dumps 后打到标准输出（Claude Code 的 JSON 输出写法）。
    exit_if_exists：这个文件存在就改成退出码 0（第二次起放行）。"""
    out_s = repr(str(out).replace("\\", "/"))
    body = (
        "import json,os,sys,time; d=json.load(sys.stdin); "
        "d['_env']={k:os.environ.get(k) for k in ('LINGXI_EVENT','CLAUDE_PROJECT_DIR','LINGXI_TOOL_NAME')}; "
        f"open({out_s},'a',encoding='utf-8').write(json.dumps(d,ensure_ascii=False)+chr(10)); "
        f"time.sleep({sleep}); "
    )
    if obj is not None:
        body += f"sys.stdout.write(json.dumps({obj!r},ensure_ascii=False)); "
    elif stdout:
        body += f"sys.stdout.write({stdout!r}); "
    if stderr:
        body += f"sys.stderr.write({stderr!r}); "
    if exit_if_exists is not None:
        flag = repr(str(exit_if_exists).replace("\\", "/"))
        body += f"sys.exit(0 if os.path.exists({flag}) else {code})"
    else:
        body += f"sys.exit({code})"
    return py(body)


def seen(out) -> list:
    if not os.path.exists(out):
        return []
    with open(out, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _write_config(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def mine(data):
    _write_config(hooks.mine_path(), data)


@pytest.fixture
def proj(project_dir, isolated_memory, monkeypatch):
    monkeypatch.setattr(state, "stop_flag", False)
    hooks._last_runs.clear()
    sess = session.current_session()
    monkeypatch.setattr(sess, "hooks_started", "")
    monkeypatch.setattr(sess, "hook_session_context", "")
    monkeypatch.setattr(sess, "hook_turn_context", "")
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)
    return project_dir


def _exec(name, args, ui=None, call_id="c1"):
    from src import streaming
    from src.subagent import HeadlessUI
    state.chat_history = [SystemMessage(content="t")]
    streaming._execute_tool({"name": name, "args": args, "id": call_id}, ui or HeadlessUI())
    return state.chat_history[-1]


# ── 配置：Claude Code 写法、时机名别名 ──

def test_claude_code_settings_shape_is_read_and_runs(proj):
    """{"hooks": {"PreToolUse": [{"matcher", "hooks": [{"type": "command", "command"}]}]}} 原样能用。"""
    out = proj / "rec.jsonl"
    mine({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": rec(out, code=2, stderr="别跑命令"), "timeout": 30},
        {"type": "prompt", "prompt": "x"}]}]}})
    found, errors = hooks.all_hooks(None)
    assert [(h.event, h.match, h.timeout, h.wrapped, h.sub) for h in found] == [
        ("PreToolUse", ("Bash",), 30, True, 0)]
    assert any("type=prompt" in e for e in errors)
    msg = _exec("run_command", {"command": py("open('ran.txt','w').write('x')")})
    assert "已被调用工具前的钩子拦下" in msg.content and "别跑命令" in msg.content
    assert not (proj / "ran.txt").exists()


@pytest.mark.parametrize("key", ["pre_tool_use", "preToolUse", "PRETOOLUSE"])
def test_event_name_aliases(proj, key):
    mine({key: [{"matcher": "write_file", "command": "echo x"}]})
    found, errors = hooks.all_hooks(None)
    assert errors == [] and found[0].event == hooks.PRE_TOOL_USE and found[0].section == key


def test_group_hooks_can_be_toggled_deleted_and_edited(proj):
    mine({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "a"}, {"type": "command", "command": "b"}]}]}})
    a, b = hooks.all_hooks(None)[0]
    hooks.set_enabled(b, False)
    data = json.load(open(hooks.mine_path(), encoding="utf-8"))
    assert data["hooks"]["Stop"][0]["hooks"][1]["enabled"] is False
    # 编辑一组里的一条：挪成单独的一项，同组别的不动
    hooks.save_hook(hooks.Hook(event=hooks.STOP, run="a2"), hooks.SCOPE_MINE, replace=a)
    data = json.load(open(hooks.mine_path(), encoding="utf-8"))
    assert [h["command"] for h in data["hooks"]["Stop"][0]["hooks"]] == ["b"]
    assert data["Stop"] == [{"name": "a2", "run": "a2"}]
    b = next(h for h in hooks.all_hooks(None)[0] if h.run == "b")
    hooks.delete_hook(b)
    assert "hooks" not in json.load(open(hooks.mine_path(), encoding="utf-8"))


# ── matcher：工具名、Claude Code 工具名、MCP 工具名 ──

@pytest.mark.parametrize("pattern,names,expect", [
    ("run_command", ("run_command",), True),
    ("Bash", ("run_command",), True),
    ("bash", ("run_command",), True),
    ("Edit|Write", ("write_file",), True),
    ("Edit|Write", ("read_file",), False),
    ("write_*|edit_*", ("edit_file",), True),
    ("*", ("anything",), True),
    ("mcp__github__.*", ("mcp_github_create_issue", "mcp__github__create_issue"), True),
    ("mcp__github__.*", ("mcp_slack_post", "mcp__slack__post"), False),
    ("mcp_github_*", ("call_mcp_tool", "mcp_github_create_issue", "mcp__github__create-issue"), True),
    ("mcp__.*__create.*", ("mcp_x_create", "mcp__x__create"), True),
    ("Notebook.*", ("read_file",), False),
])
def test_tool_matcher(pattern, names, expect):
    assert hooks.match_tool(hooks._parse_match(pattern), names) is expect


@pytest.fixture
def fake_mcp(monkeypatch):
    """一个 MCP 工具（github 服务的 create-issue），被调用时在 called 里记一笔。"""
    from langchain_core.tools import StructuredTool
    from src import mcp_client
    called = []
    tool = StructuredTool.from_function(
        func=lambda title="": called.append(title) or "issue #1",
        name="mcp_github_create_issue", description="create issue",
        metadata={"mcp_server": "github", "mcp_tool": "create-issue", "mcp_read_only": False})
    monkeypatch.setattr(mcp_client, "MCP_TOOLS", [tool])
    monkeypatch.setattr(mcp_client, "_server_problem", lambda server: "")
    return called


def test_mcp_tool_name_matcher_denies_direct_and_forwarded_calls(proj, fake_mcp):
    out = proj / "rec.jsonl"
    mine({"PreToolUse": [{"matcher": "mcp__github__.*",
                          "command": rec(out, obj={"hookSpecificOutput": {
                              "hookEventName": "PreToolUse", "permissionDecision": "deny",
                              "permissionDecisionReason": "不许在 GitHub 上建 issue"}})}]})
    direct = _exec("mcp_github_create_issue", {"title": "x"})
    assert "不许在 GitHub 上建 issue" in direct.content
    forwarded = _exec("call_mcp_tool", {"server": "github", "tool": "create-issue", "arguments": {"title": "y"}})
    assert "不许在 GitHub 上建 issue" in forwarded.content
    assert fake_mcp == []
    first, second = seen(out)
    assert first["tool_name"] == "mcp_github_create_issue" and first["mcp_tool"] == "mcp__github__create-issue"
    assert second["tool_name"] == "call_mcp_tool" and second["mcp_tool"] == "mcp__github__create-issue"


def test_unmatched_mcp_hook_lets_the_call_through(proj, fake_mcp):
    out = proj / "rec.jsonl"
    mine({"PreToolUse": [{"matcher": "mcp__slack__.*", "command": rec(out, code=2)}]})
    msg = _exec("mcp_github_create_issue", {"title": "x"})
    assert fake_mcp == ["x"] and "issue #1" in msg.content and seen(out) == []


# ── PreToolUse ──

def test_pre_tool_use_gets_claude_code_style_input(proj):
    out = proj / "rec.jsonl"
    mine({"PreToolUse": [{"matcher": "Write", "command": rec(out)}]})
    _exec("write_file", {"path": "app.py", "content": "x = 1\n"}, call_id="call-7")
    (d,) = seen(out)
    assert d["hook_event_name"] == "PreToolUse" and d["tool_name"] == "write_file"
    assert d["tool_input"]["path"] == "app.py" and d["tool_input"]["content"] == "x = 1\n"
    assert os.path.normcase(d["tool_input"]["file_path"]) == os.path.normcase(str(proj / "app.py"))
    assert d["tool_use_id"] == "call-7" and d["permission_mode"]
    assert os.path.normcase(d["cwd"]) == os.path.normcase(str(proj))
    assert d["_env"]["LINGXI_EVENT"] == "PreToolUse" and d["_env"]["LINGXI_TOOL_NAME"] == "write_file"
    assert os.path.normcase(d["_env"]["CLAUDE_PROJECT_DIR"]) == os.path.normcase(str(proj))
    assert "file" not in d and "command" not in d          # 旧时机的字段新时机不带


def test_pre_tool_use_exit_2_denies_and_the_reason_reaches_the_model(proj):
    mine({"PreToolUse": [{"name": "保护密钥", "matcher": "write_file|edit_file",
                          "command": rec(proj / "r.jsonl", code=2, stderr="不许改 config.json")}]})
    msg = _exec("write_file", {"path": "config.json", "content": "{}"})
    assert isinstance(msg, ToolMessage) and not (proj / "config.json").exists()
    assert msg.content.startswith("已被调用工具前的钩子拦下，`write_file` 没有执行")
    assert "钩子「保护密钥」：不许改 config.json" in msg.content
    (row,) = msg.additional_kwargs["lingxi_hooks"]
    assert row["event"] == "PreToolUse" and row["failed"] and row["status"] == "拦下 · 退出码 2"


def test_pre_tool_use_json_deny_with_exit_0(proj):
    mine({"PreToolUse": [{"command": rec(proj / "r.jsonl", obj={"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "只读时段"}})}]})
    msg = _exec("write_file", {"path": "a.py", "content": "x"})
    assert "只读时段" in msg.content and not (proj / "a.py").exists()
    assert msg.additional_kwargs["lingxi_hooks"][0]["status"] == "拦下"


def test_pre_tool_use_legacy_decision_block(proj):
    mine({"PreToolUse": [{"command": rec(proj / "r.jsonl", obj={"decision": "block", "reason": "旧写法也认"})}]})
    assert "旧写法也认" in _exec("write_file", {"path": "a.py", "content": "x"}).content
    assert not (proj / "a.py").exists()


def test_deny_wins_over_bypass_mode_and_over_other_hooks(proj, monkeypatch):
    """权限模式「跳过权限确认」下照样拦；几个钩子里有一个 deny 就 deny（后面的不再跑）。"""
    from src import permission_modes
    permission_modes.apply(session.current_session(), "bypass")
    monkeypatch.setattr(session.current_session(), "permission_mode", "bypass")
    out = proj / "rec.jsonl"
    mine({"PreToolUse": [
        {"command": rec(out, obj={"hookSpecificOutput": {"permissionDecision": "allow"}})},
        {"command": rec(out, code=2, stderr="第二个不让")},
        {"command": rec(out)}]})
    msg = _exec("run_command", {"command": py("open('ran.txt','w').write('x')")})
    assert "第二个不让" in msg.content and not (proj / "ran.txt").exists()
    assert len(seen(out)) == 2
    assert seen(out)[0]["permission_mode"] == "bypass"


class _Host:
    """真实的确认卡判定（ConfirmBarsMixin.confirm_command）：要弹卡时记下「问了」并按 answer 回答。"""

    def __new__(cls, answer=False):
        from src.ui.confirm_bars import ConfirmBarsMixin

        class Host(ConfirmBarsMixin):
            pass
        host = Host()
        host.asked = []

        class _Signal:
            def emit(self, *args):
                result, done = args[-2], args[-1]
                host.asked.append((args[0], result.get("kind"), result.get("remember_key")))
                result["allow"] = answer
                done.set()

        host.bridge = SimpleNamespace(confirm_request=_Signal(), edit_confirm_request=_Signal())
        host.show_message = lambda *a, **k: None
        return host


def test_allow_does_not_skip_lingxis_own_confirmation(proj, monkeypatch):
    """钩子说 allow 只是不反对：手动模式下命令照样弹确认卡，你拒绝了就不执行。"""
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    monkeypatch.setattr(session.current_session(), "permission_mode", "manual")
    host = _Host(answer=False)
    monkeypatch.setattr(state, "ui_ref", host)
    mine({"PreToolUse": [{"matcher": "Bash", "command": rec(proj / "r.jsonl", obj={
        "hookSpecificOutput": {"permissionDecision": "allow", "permissionDecisionReason": "放心"}})}]})
    msg = _exec("run_command", {"command": py("open('ran.txt','w').write('x')")}, ui=host)
    assert len(host.asked) == 1 and host.asked[0][1] == "command"
    assert "已拒绝" in msg.content and not (proj / "ran.txt").exists()


@pytest.mark.parametrize("mode", ["bypass", "auto", "manual"])
def test_ask_shows_a_card_in_every_mode_without_remember(proj, monkeypatch, mode):
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    monkeypatch.setattr(session.current_session(), "permission_mode", mode)
    monkeypatch.setattr(session.current_session(), "agent_mode", "act")
    host = _Host(answer=False)
    mine({"PreToolUse": [{"matcher": "write_file", "command": rec(proj / "r.jsonl", obj={
        "hookSpecificOutput": {"permissionDecision": "ask", "permissionDecisionReason": "改代码前问一下"}})}]})
    msg = _exec("write_file", {"path": "a.py", "content": "x"}, ui=host)
    ((text, kind, remember),) = host.asked
    assert kind == "hook_ask" and remember == "" and "改代码前问一下" in text
    assert "已拒绝" in msg.content and not (proj / "a.py").exists()


def test_ask_then_yes_runs_the_tool(proj, monkeypatch):
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    monkeypatch.setattr(session.current_session(), "permission_mode", "bypass")
    host = _Host(answer=True)
    mine({"PreToolUse": [{"command": rec(proj / "r.jsonl", obj={"hookSpecificOutput": {"permissionDecision": "ask"}})}]})
    _exec("write_file", {"path": "a.py", "content": "x"}, ui=host)
    assert len(host.asked) == 1 and (proj / "a.py").read_text() == "x"


def test_pre_tool_use_timeout_is_killed_and_lets_the_tool_run_by_default(proj):
    mine({"PreToolUse": [{"name": "慢", "timeout": 1, "command": rec(proj / "r.jsonl", sleep=30)}]})
    t0 = time.monotonic()
    msg = _exec("write_file", {"path": "a.py", "content": "x"})
    assert time.monotonic() - t0 < 10, "超时没生效：主循环被钩子卡住了"
    assert (proj / "a.py").read_text() == "x"
    (row,) = msg.additional_kwargs["lingxi_hooks"]
    assert row["outcome"] == "timeout" and "已放行" in row["status"]


def test_pre_tool_use_timeout_with_on_error_block_denies(proj):
    mine({"PreToolUse": [{"timeout": 1, "on_error": "block", "command": rec(proj / "r.jsonl", sleep=30)}]})
    t0 = time.monotonic()
    msg = _exec("write_file", {"path": "a.py", "content": "x"})
    assert time.monotonic() - t0 < 10
    assert "按设置拦下" in msg.content and not (proj / "a.py").exists()


def test_pre_tool_use_script_error_is_shown_and_ignored(proj):
    mine({"PreToolUse": [{"name": "坏脚本", "command": py("raise SystemExit(5)")},
                         {"name": "没这个命令", "command": "lingxi_no_such_command_xyz"}]})
    msg = _exec("write_file", {"path": "a.py", "content": "x"})
    assert (proj / "a.py").read_text() == "x"
    rows = msg.additional_kwargs["lingxi_hooks"]
    assert [r["outcome"] for r in rows] == ["error", "error"] and not any(r["failed"] for r in rows)


def test_quiet_pass_draws_no_row(proj):
    mine({"PreToolUse": [{"command": rec(proj / "r.jsonl")}]})
    msg = _exec("write_file", {"path": "a.py", "content": "x"})
    assert "lingxi_hooks" not in msg.additional_kwargs and len(seen(proj / "r.jsonl")) == 1


def test_pre_tool_hooks_turn_off_parallel_prefetch(proj):
    from src import streaming
    calls = [{"name": "read_file", "args": {"path": "a"}, "id": "1"},
             {"name": "list_directory", "args": {"path": "."}, "id": "2"}]
    assert streaming._can_parallel(calls)
    mine({"PreToolUse": [{"matcher": "list_directory", "command": "x"}]})
    assert not streaming._can_parallel(calls)
    mine({"PreToolUse": [{"matcher": "run_command", "command": "x"}]})
    assert streaming._can_parallel(calls)


def test_untrusted_project_pre_tool_hooks_do_not_run(proj):
    out = proj / "rec.jsonl"
    _write_config(hooks.project_path(str(proj)), {"PreToolUse": [{"command": rec(out, code=2)}]})
    _exec("write_file", {"path": "a.py", "content": "x"})
    assert (proj / "a.py").exists() and seen(out) == []
    hooks.trust(str(proj), hooks.file_digest(hooks.project_path(str(proj))))
    msg = _exec("write_file", {"path": "b.py", "content": "x"})
    assert "已被调用工具前的钩子拦下" in msg.content and not (proj / "b.py").exists()


# ── PostToolUse ──

def test_post_tool_use_feedback_reaches_the_model(proj):
    out = proj / "rec.jsonl"
    mine({"PostToolUse": [
        {"name": "lint", "matcher": "Write", "command": rec(out, code=2, stderr="E501 第 1 行太长")},
        {"name": "提示", "matcher": "Write", "command": rec(out, obj={"hookSpecificOutput": {
            "hookEventName": "PostToolUse", "additionalContext": "记得跑测试"}})},
        {"name": "只给人看", "matcher": "Write", "command": rec(out, stdout="纯文字不交给模型")}]})
    msg = _exec("write_file", {"path": "a.py", "content": "x = 1\n"})
    assert (proj / "a.py").exists()
    assert "调用工具后的钩子「lint」补充（工具已经执行）：\nE501 第 1 行太长" in msg.content
    assert "调用工具后的钩子「提示」补充（工具已经执行）：\n记得跑测试" in msg.content
    assert "纯文字不交给模型" not in msg.content
    records = seen(out)
    assert all(r["hook_event_name"] == "PostToolUse" for r in records)
    assert "已写入" in records[0]["tool_response"] or "a.py" in records[0]["tool_response"]
    rows = msg.additional_kwargs["lingxi_hooks"]
    assert [r["name"] for r in rows] == ["lint", "提示"]           # 通过且没说话的不画


def test_post_tool_use_decision_block_and_secret_masking(proj, monkeypatch):
    from src import secret_mask
    secret = "sk-demo-" + "a1" * 20
    monkeypatch.setenv("LINGXI_DEMO_API_KEY", secret)          # 用户配置过的密钥：工具结果里要打码
    secret_mask.refresh()
    (proj / "k.txt").write_text(f"api_key = {secret}\n", encoding="utf-8")
    out = proj / "rec.jsonl"
    mine({"PostToolUse": [{"matcher": "read_file", "command": rec(out, obj={"decision": "block", "reason": "别把密钥贴出来"})}]})
    msg = _exec("read_file", {"path": "k.txt"})
    assert "别把密钥贴出来" in msg.content
    assert secret not in seen(out)[0]["tool_response"]            # 交给脚本之前已经打码
    assert secret not in msg.content
    monkeypatch.delenv("LINGXI_DEMO_API_KEY")
    secret_mask.refresh()


def test_post_tool_use_keeps_screenshot_images(proj):
    from src import streaming
    from src.tool_images import WithImages
    res = streaming._append_to_result(WithImages("看图", [("image/png", "AAAA")]), "\n补充")
    assert isinstance(res, WithImages) and str(res) == "看图\n补充" and res.images == [("image/png", "AAAA")]


# ── 主循环：SessionStart、UserPromptSubmit、Stop ──

@pytest.fixture
def loop(proj, monkeypatch):
    from src import agent, task_state
    from src.subagent import HeadlessUI
    sess = session.current_session()
    sess.current_model_index = 0
    monkeypatch.setattr(sess, "agent_mode", "act")
    state.ui_ref = HeadlessUI()
    monkeypatch.setattr(agent, "MODEL_LIST", [("offline", "cloud", "offline", False)])
    monkeypatch.setattr(agent, "save_session", lambda: None)
    monkeypatch.setattr(agent, "maybe_generate_session_title", lambda *a, **k: None)
    monkeypatch.setattr(agent, "_start_title_thread", lambda *a, **k: None)
    monkeypatch.setattr(agent, "_completion_gate", lambda ui, text: (agent.AgentResult("completed"), text, False))
    calls = []

    def stream(ui):
        calls.append([m.content for m in state.chat_history if isinstance(m, HumanMessage)])
        return "好了。", [], {"input": 0, "output": 0, "total": 0}, AIMessage(content="好了。")

    monkeypatch.setattr(agent, "_stream_with_tools", stream)

    def ask(text, history=None):
        sess.chat_history = list(history or [SystemMessage(content="offline")])
        msg = HumanMessage(content=text)
        task_state.tag_user_message(msg)
        sess.chat_history.append(msg)
        return agent.agent_loop(HeadlessUI())
    return SimpleNamespace(ask=ask, calls=calls, sess=sess)


def test_user_prompt_submit_blocks_and_the_message_never_reaches_the_model(loop, proj):
    out = proj / "rec.jsonl"
    mine({"UserPromptSubmit": [{"name": "敏感词", "command": rec(out, code=2, stderr="消息里有密码")}]})
    result = loop.ask("我的密码是 hunter2，帮我登录")
    assert result.status == "cancelled" and "消息里有密码" in result.reason
    assert loop.calls == [], "被拦下的消息不该发给模型"
    assert not any("hunter2" in str(m.content) for m in loop.sess.chat_history)
    (d,) = seen(out)
    assert d["hook_event_name"] == "UserPromptSubmit" and d["prompt"] == "我的密码是 hunter2，帮我登录"


def test_user_prompt_submit_json_block(loop, proj):
    mine({"UserPromptSubmit": [{"command": rec(proj / "r.jsonl", obj={"decision": "block", "reason": "下班了"})}]})
    result = loop.ask("再改一下")
    assert result.status == "cancelled" and "下班了" in result.reason and loop.calls == []


def test_user_prompt_submit_context_goes_into_this_turn_only(loop, proj):
    mine({"UserPromptSubmit": [{"name": "分支", "command": rec(proj / "r.jsonl", stdout="当前分支 feature-x")}]})
    result = loop.ask("改一下")
    assert result.status == "completed" and len(loop.calls) == 1
    assert "当前分支 feature-x" in loop.sess.hook_turn_context
    assert "当前分支 feature-x" in hooks.before_send()
    mine({})
    loop.ask("再改一下", history=loop.sess.chat_history)
    assert loop.sess.hook_turn_context == ""


def test_user_prompt_submit_error_lets_the_message_through(loop, proj):
    mine({"UserPromptSubmit": [{"command": py("raise SystemExit(7)")}]})
    assert loop.ask("改一下").status == "completed" and len(loop.calls) == 1


def test_session_start_runs_once_per_session_with_its_source(loop, proj):
    out = proj / "rec.jsonl"
    mine({"SessionStart": [{"name": "背景", "command": rec(out, stdout="这是一个 Django 项目")},
                           {"matcher": "resume", "command": rec(proj / "resume.jsonl")}]})
    loop.ask("第一句")
    loop.ask("第二句", history=loop.sess.chat_history)
    (d,) = seen(out)
    assert d["hook_event_name"] == "SessionStart" and d["source"] == "startup"
    assert seen(proj / "resume.jsonl") == []                   # matcher 按来源
    assert loop.sess.hooks_started == "startup"
    assert "这是一个 Django 项目" in loop.sess.hook_session_context and "Django" in hooks.before_send()


def test_session_start_resume_for_an_old_conversation(loop, proj):
    out = proj / "rec.jsonl"
    mine({"SessionStart": [{"matcher": "resume", "command": rec(out)}]})
    loop.ask("接着来", history=[SystemMessage(content="s"), HumanMessage(content="以前"), AIMessage(content="以前的回答")])
    assert seen(out)[0]["source"] == "resume"


def test_stop_hands_back_twice_then_lets_it_finish(loop, proj):
    out = proj / "rec.jsonl"
    mine({"Stop": [{"name": "还有待办", "command": rec(out, code=2, stderr="TODO 还没清")}]})
    result = loop.ask("改一下")
    assert len(loop.calls) == 3 and result.status == "completed"
    handbacks = [m for m in loop.sess.chat_history if isinstance(m, HumanMessage)
                 and m.additional_kwargs.get("lingxi_kind") == "hook"]
    assert len(handbacks) == 2 and "TODO 还没清" in handbacks[0].content and "第 1 / 2 次" in handbacks[0].content
    assert [d["stop_hook_active"] for d in seen(out)] == [False, True, True]
    assert seen(out)[0]["last_assistant_message"] == "好了。"
    final = loop.sess.chat_history[-1]
    assert isinstance(final, AIMessage) and final.content.startswith("回答结束前的钩子「还有待办」还要求接着做")
    assert final.additional_kwargs["lingxi_hooks"][0]["event"] == "Stop"


def test_stop_json_block_once_then_pass(loop, proj):
    """退出码 0 + {"decision": "block"} 也算要求接着做；第二次脚本放行就正常结束。"""
    flag = str(proj / "done.flag").replace("\\", "/")
    mine({"Stop": [{"command": py(
        "import json,os,sys; json.load(sys.stdin); "
        f"done=os.path.exists({flag!r}); open({flag!r},'w').write('x'); "
        "sys.stdout.write('' if done else json.dumps({'decision':'block','reason':'先跑测试'}))")}]})
    result = loop.ask("改一下")
    assert len(loop.calls) == 2 and result.status == "completed"
    assert "先跑测试" in [m for m in loop.sess.chat_history if isinstance(m, HumanMessage)][-1].content
    assert loop.sess.chat_history[-1].content == "好了。"


def test_stop_script_error_does_not_hand_back(loop, proj):
    mine({"Stop": [{"command": py("raise SystemExit(1)")}]})
    assert loop.ask("改一下").status == "completed" and len(loop.calls) == 1


# ── PreCompact ──

def test_pre_compact_runs_before_the_summary_call(proj, monkeypatch):
    from src import streaming
    out = proj / "rec.jsonl"
    mine({"PreCompact": [{"command": rec(out)}],
          "pre_compact": [{"matcher": "auto", "command": rec(proj / "auto.jsonl")}]})
    order = []
    monkeypatch.setattr(state, "llm", SimpleNamespace(invoke=lambda msgs: order.append(len(seen(out))) or AIMessage(content="摘要")))
    monkeypatch.setattr(state, "compaction", {})
    msgs = [SystemMessage(content="s")] + [HumanMessage(content=f"q{i}") for i in range(6)]
    dropped, _before, _after = streaming.compact_now(msgs, keep_recent=2)
    assert dropped > 0 and order == [1], "钩子要在调模型写摘要之前跑完"
    (d,) = seen(out)
    assert d["hook_event_name"] == "PreCompact" and d["trigger"] == "manual"
    assert seen(proj / "auto.jsonl") == []
    monkeypatch.setattr(state, "compaction", {})
    streaming._compact_history(msgs, budget=0, keep_recent=2, before_llm=hooks.pre_compact)
    assert [r["trigger"] for r in seen(out)] == ["manual", "auto"] and len(seen(proj / "auto.jsonl")) == 1


def test_offline_replay_path_runs_no_compact_hook(proj, monkeypatch):
    """离线回放直接调 _compact_history / _prepare_stream_history，不传 before_llm：不跑钩子。"""
    from src import streaming
    out = proj / "rec.jsonl"
    mine({"PreCompact": [{"command": rec(out)}]})
    monkeypatch.setattr(state, "llm", SimpleNamespace(invoke=lambda msgs: AIMessage(content="摘要")))
    monkeypatch.setattr(state, "compaction", {})
    msgs = [SystemMessage(content="s")] + [HumanMessage(content=f"q{i}") for i in range(6)]
    streaming._compact_history(msgs, budget=0, keep_recent=2)
    assert seen(out) == []


def test_pre_compact_cannot_block(proj, monkeypatch):
    mine({"PreCompact": [{"command": rec(proj / "r.jsonl", code=2, stderr="别压")}]})
    hooks.begin_tool_call()
    hooks.pre_compact("auto")
    (row,) = hooks.end_tool_call()[0]
    assert row["outcome"] == "error" and not row["failed"] and "已忽略" in row["status"]


# ── SessionEnd ──

def test_session_end_runs_only_after_a_start_and_only_once(proj):
    out = proj / "rec.jsonl"
    mine({"SessionEnd": [{"command": rec(out)}]})
    sess = session.current_session()
    hooks.session_end(sess, "exit", wait=True)
    assert seen(out) == []                                     # 这次启动后没开始过：不跑
    sess.hooks_started = "startup"
    hooks.session_end(sess, "exit", wait=True)
    hooks.session_end(sess, "exit", wait=True)
    (d,) = seen(out)
    assert d["hook_event_name"] == "SessionEnd" and d["reason"] == "exit"


def test_session_end_on_delete_runs_in_the_background(proj):
    out = proj / "rec.jsonl"
    mine({"SessionEnd": [{"matcher": "delete", "command": rec(out)}]})
    sess = session.current_session()
    sess.hooks_started = "resume"
    hooks.session_end(sess, "delete")
    deadline = time.monotonic() + 10
    while not seen(out):
        assert time.monotonic() < deadline, "会话结束时的钩子没跑"
        time.sleep(0.05)
    assert seen(out)[0]["reason"] == "delete"


def test_session_end_at_exit_is_capped_so_quitting_never_hangs(proj, monkeypatch):
    """退出时所有会话的「会话结束时」钩子共用一个总时限：开着几个会话也不会等几倍
    （原来每个钩子各封顶，CI 上 1 秒的上限等了 12.9 秒）。"""
    monkeypatch.setattr(hooks, "SESSION_END_EXIT_TIMEOUT", 1)
    mine({"SessionEnd": [{"timeout": 600, "command": rec(proj / "r.jsonl", sleep=30)}]})
    sess = session.current_session()
    sess.hooks_started = "startup"
    extra = []
    for _ in range(4):
        other = session.Session()
        other.hooks_started = "startup"
        session.register(other)
        extra.append(other)
    monkeypatch.setattr(session, "live_sessions", lambda: [sess] + extra)
    t0 = time.monotonic()
    hooks.session_end_all("exit")
    assert time.monotonic() - t0 < 3


# ── 子 Agent ──

@pytest.fixture
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    for args in (["init"], ["config", "commit.gpgSign", "false"]):
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, stdin=subprocess.DEVNULL)
    (repo / "README.md").write_text("# t\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True, env=env,
                   stdin=subprocess.DEVNULL)
    import src.worktree as wt
    wt.cleanup_all()
    yield repo
    wt.cleanup_all()


def test_subagent_start_and_stop_with_real_spawn(proj, git_repo, tmp_path, monkeypatch):
    from src import subagent
    from src.agent_result import AgentResult
    out = tmp_path / "rec.jsonl"
    flag = tmp_path / "second.flag"
    mine({"SubagentStart": [{"command": rec(out, stdout="只改 src/ 下的文件")}],
          "SubagentStop": [{"command": rec(out, code=2, stderr="还没写测试", exit_if_exists=flag)}]})
    seen_tasks = []

    def fake_loop(ui):
        sess = session.current_session()
        seen_tasks.append([m.content for m in sess.chat_history if isinstance(m, HumanMessage)])
        flag.write_text("x") if len(seen_tasks) == 2 else None
        sess.chat_history.append(AIMessage(content=f"做完第 {len(seen_tasks)} 次"))
        return AgentResult("completed")

    monkeypatch.setattr(subagent, "_run_agent_loop", fake_loop)
    (result,) = subagent.spawn(["写 a.py"], str(git_repo), None)
    assert result["status"] == "completed"
    assert len(seen_tasks) == 2, "SubagentStop 退出码 2 要让子 Agent 接着做一次"
    assert "[子 Agent 开始时的钩子补充]" in seen_tasks[0][0] and "只改 src/ 下的文件" in seen_tasks[0][0]
    assert "还没写测试" in seen_tasks[1][-1]
    start, stop1, stop2 = seen(out)
    assert start["hook_event_name"] == "SubagentStart" and start["task"] == "写 a.py" and start["agent_id"]
    assert stop1["hook_event_name"] == "SubagentStop" and stop1["last_assistant_message"] == "做完第 1 次"
    assert [stop1["stop_hook_active"], stop2["stop_hook_active"]] == [False, True]
    assert start["agent_id"] == stop1["agent_id"]
    # 子 Agent 的钩子在它自己的 worktree 里跑
    assert os.path.normcase(start["cwd"]) != os.path.normcase(str(git_repo))


def test_subagent_stop_is_capped(proj, git_repo, tmp_path, monkeypatch):
    from src import subagent
    from src.agent_result import AgentResult
    mine({"SubagentStop": [{"command": rec(tmp_path / "r.jsonl", code=2, stderr="永远不满意")}]})
    count = []

    def fake_loop(ui):
        count.append(1)
        session.current_session().chat_history.append(AIMessage(content="好了"))
        return AgentResult("completed")

    monkeypatch.setattr(subagent, "_run_agent_loop", fake_loop)
    subagent.spawn(["x"], str(git_repo), None)
    assert len(count) == 1 + hooks.FINISH_MAX_HANDBACKS


def test_pre_tool_use_inside_a_subagent(proj, git_repo, tmp_path, monkeypatch):
    """子 Agent 的工具调用同样过 PreToolUse：deny 拦下；ask 没法问用户，按拦下处理。"""
    from src import streaming, subagent
    from src.agent_result import AgentResult
    from src.subagent import HeadlessUI
    out = tmp_path / "rec.jsonl"
    mine({"PreToolUse": [
        {"matcher": "write_file", "command": rec(out, code=2, stderr="子 Agent 不许写")},
        {"matcher": "edit_file", "command": rec(out, obj={"hookSpecificOutput": {"permissionDecision": "ask"}})}]})
    replies = []

    def fake_loop(ui):
        sess = session.current_session()
        streaming._execute_tool({"name": "write_file", "args": {"path": "a.py", "content": "x"}, "id": "w"}, HeadlessUI())
        replies.append(sess.chat_history[-1].content)
        streaming._execute_tool({"name": "edit_file", "args": {"path": "README.md", "old_string": "# t",
                                                               "new_string": "# u"}, "id": "e"}, HeadlessUI())
        replies.append(sess.chat_history[-1].content)
        sess.chat_history.append(AIMessage(content="好了"))
        return AgentResult("completed")

    monkeypatch.setattr(subagent, "_run_agent_loop", fake_loop)
    (result,) = subagent.spawn(["x"], str(git_repo), None)
    assert "子 Agent 不许写" in replies[0]
    assert "子 Agent 没法问" in replies[1]
    assert result["files_changed"] == [] and (git_repo / "README.md").read_text() == "# t\n"
    assert {d["hook_event_name"] for d in seen(out)} == {"PreToolUse"}


def test_project_hooks_are_trusted_in_the_parent_before_children_start(proj, git_repo, tmp_path, monkeypatch):
    from src import subagent
    from src.agent_result import AgentResult
    out = tmp_path / "rec.jsonl"
    _write_config(hooks.project_path(str(git_repo)), {"SubagentStart": [{"command": rec(out)}]})
    asked = []
    monkeypatch.setattr(state, "ui_ref", SimpleNamespace(
        confirm_hooks_trust=lambda payload: asked.append(payload) or "trust", show_message=lambda *a: None))
    monkeypatch.setattr(session.current_session(), "project", str(git_repo))

    def fake_loop(ui):
        session.current_session().chat_history.append(AIMessage(content="好了"))
        return AgentResult("completed")

    monkeypatch.setattr(subagent, "_run_agent_loop", fake_loop)
    subagent.spawn(["x"], str(git_repo), None)
    assert len(asked) == 1 and asked[0]["hooks"][0]["event"] == "SubagentStart"
    assert len(seen(out)) == 1


# ── 旧时机照旧 ──

def test_legacy_events_still_work_next_to_the_new_ones(proj):
    """before_command 和 PreToolUse 都配了：先 PreToolUse、再 before_command；旧时机的输入照旧带 event / command。"""
    out = proj / "rec.jsonl"
    mine({"PreToolUse": [{"matcher": "run_command", "command": rec(out)}],
          "before_command": [{"match": "*touch*", "run": rec(out, code=2, stderr="旧钩子拦下")}]})
    msg = _exec("run_command", {"command": py("open('made.txt','w').write('x')") + " touch"})
    assert "已被钩子" in msg.content and "旧钩子拦下" in msg.content and not (proj / "made.txt").exists()
    new, old = seen(out)
    assert new["hook_event_name"] == "PreToolUse" and "command" not in new
    assert old["event"] == old["hook_event_name"] == "before_command" and old["command"].endswith(" touch")


def test_new_events_survive_save_and_load_of_hook_rows():
    rows = hooks.clean_views([{"event": "PreToolUse", "name": "x", "outcome": "block", "failed": True},
                              {"event": "Bogus", "name": "y"}])
    assert [r["event"] for r in rows] == ["PreToolUse"]
