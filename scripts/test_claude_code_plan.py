"""claude_code._build_claude_cmd 权限映射 + 命令行长度规避 smoke test。

只测纯函数的 flag 构造（不起 subprocess、不调 claude）：
  计划 → plan（只读，且永不带 dangerous）；手动 → default；接受编辑 → acceptEdits；自动 → auto
  跳过权限确认 → --dangerously-skip-permissions；配置 claude_code_skip_permissions 只放开「自动」
system prompt 走 --append-system-prompt-file（文件路径，不内联）；用户 prompt 不进命令行
（一律走 stdin）——避开 Windows ~32K 命令行长度限制。
"""
import pytest

from src.claude_code import _build_claude_cmd, _mode_unsupported, _report_denials


def _cmd(**kw):
    base = dict(mode="accept_edits", skip_permissions=False, model="",
                system_prompt_file=None)
    base.update(kw)
    return _build_claude_cmd(**base)


class TestBuildClaudeCmd:
    def test_plan_mode_readonly(self):
        cmd = _cmd(mode="plan")
        assert cmd[cmd.index("--permission-mode") + 1] == "plan"
        assert "--dangerously-skip-permissions" not in cmd

    @pytest.mark.parametrize("mode, flag", [("manual", "default"), ("accept_edits", "acceptEdits"), ("auto", "auto")])
    def test_each_mode_maps_to_its_own_flag(self, mode, flag):
        """2026-12-15 审查 S3：四种执行模式以前都给 acceptEdits，手动模式下 claude 直接改文件。"""
        cmd = _cmd(mode=mode)
        assert cmd[cmd.index("--permission-mode") + 1] == flag
        assert "--dangerously-skip-permissions" not in cmd

    def test_bypass_skips_all_checks(self):
        cmd = _cmd(mode="bypass")
        assert "--dangerously-skip-permissions" in cmd and "--permission-mode" not in cmd

    @pytest.mark.parametrize("mode, skips", [("auto", True), ("manual", False), ("accept_edits", False)])
    def test_global_skip_setting_only_opens_auto(self, mode, skips):
        """全局配置不能把手动 / 接受编辑的会话也放开。"""
        assert ("--dangerously-skip-permissions" in _cmd(mode=mode, skip_permissions=True)) is skips

    def test_unknown_mode_is_treated_as_manual(self):
        cmd = _cmd(mode="???")
        assert cmd[cmd.index("--permission-mode") + 1] == "default"

    def test_plan_overrides_skip(self):
        # Plan 即使 skip 配置开，也必须只读：plan 优先、且永不带 dangerous
        cmd = _cmd(mode="plan", skip_permissions=True)
        assert cmd[cmd.index("--permission-mode") + 1] == "plan"
        assert "--dangerously-skip-permissions" not in cmd

    def test_system_prompt_via_file_not_inline(self):
        # system prompt 走文件，绝不内联进命令行（防 32K 超限）
        cmd = _cmd(system_prompt_file="/tmp/sys.txt")
        assert cmd[cmd.index("--append-system-prompt-file") + 1] == "/tmp/sys.txt"
        assert "--append-system-prompt" not in cmd   # 不是内联版
        assert "--system-prompt" not in cmd          # 也不是替换版

    def test_no_system_prompt_file_omitted(self):
        cmd = _cmd(system_prompt_file=None)
        assert "--append-system-prompt-file" not in cmd

    def test_model_flag(self):
        cmd = _cmd(model="claude-x")
        assert cmd[cmd.index("--model") + 1] == "claude-x"

    def test_prompt_never_on_cmdline(self):
        # 命令行里只应有已知 flag/值，没有任何"用户 prompt"位置参数（prompt 走 stdin）
        cmd = _cmd(model="claude-x", system_prompt_file="/tmp/s.txt")
        allowed = {
            "claude", "-p", "--output-format", "stream-json", "--verbose",
            "--permission-mode", "acceptEdits", "--model", "claude-x",
            "--append-system-prompt-file", "/tmp/s.txt",
        }
        assert set(cmd) <= allowed


class TestDenials:
    def test_denials_are_shown_and_recorded(self):
        """claude 因为没人确认拒绝了操作：界面上说清是权限模式拦的，-p 的 denied 里也有。"""
        shown, noted = [], []

        class UI:
            def show_message(self, text, tag="ai_msg"):
                shown.append(text)

            def note_denial(self, what, target, mode):
                noted.append((what, target, mode))

        _report_denials(UI(), [{"tool_name": "Write", "tool_input": {"file_path": "a.py"}}], "manual")
        assert noted == [("Claude Code 的 Write", "a.py", "manual")]
        assert "手动模式" in shown[0] and "Write a.py" in shown[0]
        _report_denials(UI(), None, "manual")
        _report_denials(UI(), [], "manual")
        assert len(shown) == 1, "没有拒绝就不说话"

    def test_old_cli_without_the_mode_gets_a_clear_message(self):
        text = "error: option '--permission-mode <mode>' argument 'auto' is invalid. Allowed choices are acceptEdits."
        assert "升级 claude" in _mode_unsupported(text, "auto")
        assert _mode_unsupported("API Error: 400 invalid request", "auto") == ""


class _UI:
    def __init__(self):
        self.shown, self.noted = [], []

    def show_message(self, text, tag="ai_msg"):
        self.shown.append(text)

    def note_denial(self, *args):
        self.noted.append(args)

    def __getattr__(self, name):
        return lambda *a, **kw: None


@pytest.fixture
def run_fake_cli(project_dir, isolated_memory, monkeypatch):
    """跑完整的 claude_code_loop，只把 claude 换成一段 python；返回 (模式, 脚本) → (结果, ui, 收到的模式)。"""
    import sys

    from langchain_core.messages import HumanMessage

    from src import claude_code, permission_modes, session, state

    def run(mode, code):
        sess = session.current_session()
        permission_modes.apply(sess, mode)
        monkeypatch.setattr(state, "stop_flag", False)
        sess.chat_history = [HumanMessage(content="改一下 a.py")]
        seen = []
        monkeypatch.setattr(claude_code, "_build_claude_cmd",
                            lambda **kw: seen.append(kw["mode"]) or [sys.executable, "-c", code])
        ui = _UI()
        return claude_code.claude_code_loop(ui), ui, seen[0]
    return run


def test_loop_uses_the_sessions_mode_and_reports_denials(run_fake_cli):
    code = ("import json,sys; sys.stdin.read(); print(json.dumps({'type':'result','subtype':'success','is_error':False,"
            "'permission_denials':[{'tool_name':'Edit','tool_input':{'file_path':'a.py'}}]}))")
    result, ui, mode = run_fake_cli("manual", code)
    assert mode == "manual" and result.status == "unverified"
    assert ui.noted == [("Claude Code 的 Edit", "a.py", "manual")]


def test_loop_explains_a_cli_too_old_for_the_mode(run_fake_cli):
    """旧版 claude 不认这个模式就直接退出：要说清是版本问题，不是「管道关闭」之类的错。"""
    code = ("import sys; sys.stdin.close(); sys.stderr.write(\"error: option '--permission-mode <mode>' argument 'auto' "
            "is invalid.\"); sys.exit(1)")
    result, ui, _mode = run_fake_cli("auto", code)
    assert result.status == "failed" and "升级 claude" in result.reason
    assert any("升级 claude" in t for t in ui.shown)
