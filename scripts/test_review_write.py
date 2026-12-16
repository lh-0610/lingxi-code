"""2026-12-15 项目审查「写盘 / 命令执行 / 权限 / 验证闭环」那一组的回归测试（W1–W10、P3）。

每条守的都是真实复现过的问题：放行判定只看第一个词、没跑用例当成通过、LF 文件被整个改成 CRLF……
"""
import os
import subprocess
import time

import pytest

from src import (file_history as fh, permission_modes as pm, permission_rules as rules, secret_mask,
                 session, state, test_runners as tr, tools, tools_check, tools_exec, verification as V)
from src.tools_edit import _shift_indent


@pytest.fixture
def sess(isolated_memory):                     # 落盘规则写到这个用例自己的目录，不留给别的用例
    s = session.Session()
    pm.apply(s, "manual")
    session.bind_thread(s)
    yield s
    session.unbind_thread()


class CardUI:
    """记下确认卡上看到的东西；问不问走真实的 check_edit。"""

    def __init__(self, approve=True):
        self.approve, self.asked, self.diff = approve, [], ""

    def show_message(self, *a, **k):
        pass

    def confirm_edit(self, full, diff_text, op="edit"):
        self.diff = diff_text
        if pm.check_edit(session.current_session(), full, op):
            return True, ""
        self.asked.append((full, op))
        return self.approve, ""


@pytest.fixture
def card(monkeypatch):
    ui = CardUI()
    monkeypatch.setattr(session.current_session(), "permission_mode", "manual")
    monkeypatch.setattr(state, "ui_ref", ui)
    return ui


# ── W1 「记住」逐段判；危险命令换个写法也认得出 ─────────────────────

@pytest.mark.parametrize("command", [
    "git status --short && echo overwritten> victim.txt",
    "git status && del victim.txt",
    "git status & tool.exe",
    "git status | python x.py",
    "git status; npm run deploy",
    "git status\ndel victim.txt",                     # 换行也是分隔
    "git log --format='%h & del victim.txt'",         # 单引号在 cmd 里不是引号
    'git log ^" & del victim.txt ^"',                 # 转义过的双引号也不是
    'cmd /c "git status && del victim.txt"',
    'start "git" tool.exe',
    "if exist a.txt git status",
    "git log > out.txt",
    "git status && type \\\\host\\share\\a.txt",     # 网络路径一碰就连出去
])
def test_remembering_git_does_not_cover_the_rest_of_the_chain(sess, command):
    sess.command_prefix_allowlist.add("git")
    rules.add_rule(rules.KIND_COMMAND, "git", None)
    assert not pm.check_command(sess, command, cwd="C:/").allowed


@pytest.mark.parametrize("command", [
    "git status --short",
    "cd /d web && git status",
    "git diff | head -20",
    "git diff | findstr TODO",
    "git log --oneline -5 2>nul",
    "git log -5 2>&1 | tail -3",
    'git log --grep "a & b > c"',
    'cmd /c "git status"',
    "git show HEAD^",
])
def test_remembered_command_with_read_only_segments_is_not_asked_again(sess, command):
    sess.command_prefix_allowlist.add("git")
    assert pm.check_command(sess, command, cwd="C:/").allowed


def test_remember_records_the_segment_that_still_needs_it(sess):
    """`cd web && npm test` 记 cd 的话，下次照样问——记的是第一个还没记住的。"""
    check = pm.check_command(sess, "cd web && npm test", cwd="C:/")
    assert not check.allowed and check.remember_key == "npm"
    sess.command_prefix_allowlist.add("npm")
    assert pm.check_command(sess, "cd web && npm test", cwd="C:/").allowed
    check = pm.check_command(sess, "npm ci && cargo build", cwd="C:/")
    assert not check.allowed and check.remember_key == "cargo"
    # 只读命令也得记住过才不问；重定向和拆不清的不给记
    assert pm.check_command(sess, "dir", cwd="C:/").remember_key == "dir"
    assert pm.check_command(sess, "npm ls > a.txt", cwd="C:/").remember_key == ""
    assert pm.check_command(sess, "for %i in (*) do npm run %i", cwd="C:/").remember_key == ""


@pytest.mark.parametrize("command", [
    "rmdir build /s /q", "rd/s/q dist", "del *.pyc /s /q", "erase *.log /f",
    "git -C . reset --hard HEAD~3", "git -C . clean -fdx", "git --no-pager checkout -- .",
    "git -c core.editor=true clean -fdx", 'cmd /c "rmdir build /s /q"', "format /q d:",
])
def test_destructive_commands_are_caught_wherever_the_switches_are(sess, command):
    assert pm.is_destructive_command(command)
    pm.apply(sess, "auto")
    assert not pm.check_command(sess, command, cwd="C:/").allowed


@pytest.mark.parametrize("command", [
    "git -C . status", "git -C sub checkout main", "git --no-pager log -5", "rmdir build", "dir /s",
    "del a.txt", 'git commit -m "del /x 说明"', "echo a/s",
])
def test_ordinary_commands_are_not_called_destructive(command):
    assert not pm.is_destructive_command(command)


# ── W2 / W3 一个用例都没执行，不算测试通过 ─────────────────────────

@pytest.mark.parametrize("command", [
    "python -m pytest --collect-only -q", "pytest --co", "pytest --version", "pytest --fixtures",
    "pytest -V", "go test -list .", "go test -c", "cargo test --no-run", "cargo test -- --list",
    "mvn test -DskipTests", 'mvn verify "-Dmaven.test.skip=true"', "gradle build -x test",
    "gradlew.bat test --dry-run", "dotnet test --list-tests", "npx jest --listTests", "ctest -N",
])
def test_commands_that_run_no_test_are_not_test_runs(command):
    assert tr.recognize(command, "D:/p") is None


@pytest.mark.parametrize("command", [
    "pytest -v", "pytest -k collect", "mvn test -DskipTests=false", "go test -run TestAdd ./...",
    "gradle test", "cargo test", 'dotnet test --filter "Name=a"',
])
def test_real_test_runs_are_still_recognised(command):
    assert tr.recognize(command, "D:/p") is not None


_CARGO = "test result: ok. {} passed; 0 failed; {} ignored; 0 measured; {} filtered out; finished in 0.00s\n"


@pytest.mark.parametrize("name, output, reason", [
    ("pytest", "3 skipped in 0.01s", tr.ALL_SKIPPED),
    ("pytest", "test_a.py::test_a\n\n1 test collected in 0.01s", "没法确认"),
    ("go", "?   \texample.invalid/calc\t[no test files]\n", tr.NO_TESTS),
    ("go", "testing: warning: no tests to run\nPASS\nok  \tcalc\t0.2s [no tests to run]\n", tr.NO_TESTS),
    ("cargo", "running 0 tests\n\n" + _CARGO.format(0, 0, 4), tr.NO_TESTS),
    ("cargo", "running 2 tests\n\n" + _CARGO.format(0, 2, 0), tr.ALL_SKIPPED),
    ("npm", "No tests found, exiting with code 0\n", tr.NO_TESTS),
    ("npm", "No test files found, exiting with code 0\n", tr.NO_TESTS),
    ("npm", "  0 passing (1ms)\n", tr.NO_TESTS),
    ("npm", "Tests:       3 skipped, 3 total\n", tr.ALL_SKIPPED),
    ("maven", "[INFO] No tests to run.\n[INFO] BUILD SUCCESS\n", tr.NO_TESTS),
    ("maven", "Tests run: 2, Failures: 0, Errors: 0, Skipped: 2\nBUILD SUCCESS\n", tr.ALL_SKIPPED),
    ("gradle", "> Task :compileJava\n> Task :test NO-SOURCE\nBUILD SUCCESSFUL in 1s\n", tr.NO_TESTS),
    ("dotnet", "No test is available in C:\\x\\a.dll. Make sure that…\n", tr.NO_TESTS),
])
def test_zero_executed_tests_are_reported_as_not_run(name, output, reason):
    assert reason in tr.nothing_ran(name, output) and tr.nothing_ran(name, output)


@pytest.mark.parametrize("name, output", [
    ("pytest", "2 passed, 1 skipped in 0.1s"), ("pytest", "1 xfailed in 0.1s"),
    ("go", "?   \ta\t[no test files]\nok  \tb\t0.2s\n"), ("go", "ok  \tb\t(cached)\n"),
    ("cargo", _CARGO.format(3, 0, 0) + _CARGO.format(0, 0, 0)),          # 单元测试 + 空的文档测试
    ("npm", "Tests  3 passed (3)\n"), ("npm", "Tests:       1 skipped, 2 passed, 3 total\n"),
    ("npm", "  12 passing (30ms)\n"), ("npm", ""),                        # 认不出的输出不反过来当没跑
    ("maven", "Tests run: 2, Failures: 0, Errors: 0, Skipped: 0\n"), ("maven", "BUILD SUCCESS\n"),
    ("gradle", "> Task :a:test NO-SOURCE\n> Task :b:test\nBUILD SUCCESSFUL\n"),
    ("gradle", "> Task :test UP-TO-DATE\n"),
    ("dotnet", "Passed!  - Failed:     0, Passed:     3, Skipped:     0, Total:     3\n"),
])
def test_runs_with_executed_tests_still_count(name, output):
    assert tr.nothing_ran(name, output) == ""


def _fake_tests(monkeypatch, stdout, code=0):
    monkeypatch.setattr(tools_check, "_run_test_process", lambda argv, **k: subprocess.CompletedProcess(
        argv, code, stdout=stdout, stderr=""))


def test_go_project_without_tests_does_not_settle_the_obligation(project_dir, monkeypatch):
    monkeypatch.setattr(tr.shutil, "which", lambda name: f"C:/bin/{name}.exe")
    (project_dir / "go.mod").write_text("module x", encoding="utf-8")
    v = session.get_verification()
    V.mark_dirty(v, "calc.go")
    _fake_tests(monkeypatch, "?   \tx\t[no test files]\n")
    out = tools.run_tests.func("")
    assert "测试通过" not in out and tr.NO_TESTS in out
    ev = v["evidence"][-1]
    assert v["tests_passed"] is None and ev["status"] == "not_run" and ev["no_tests"] is True
    # 带了筛选：只说明没选中，不等于项目没有测试
    tools.run_tests.func("", k="TestNope")
    assert v["tests_passed"] is None and "no_tests" not in v["evidence"][-1]


def test_collect_only_through_run_command_leaves_tests_pending(project_dir):
    v = session.get_verification()
    V.mark_dirty(v, "app.py")
    tools._record_command_test_result("pytest --collect-only -q", str(project_dir), 0, "1 test collected", 0.0)
    assert v["tests_passed"] is None and not v.get("evidence")
    # addopts 里藏着 --collect-only：命令上看不出来，从输出认
    tools._record_command_test_result("pytest -q", str(project_dir), 0, "1 test collected in 0.01s", 0.0)
    assert v["tests_passed"] is None and v["evidence"][-1]["status"] == "not_run"
    tools._record_command_test_result("pytest -q", str(project_dir), 0, "1 passed in 0.01s", 0.0)
    assert v["tests_passed"] is True


# ── W4 改一行就只改一行：换行照原文件 ────────────────────────────

_LF = b"#!/bin/sh\nset -e\necho one\necho two\n"


@pytest.mark.parametrize("raw", [_LF, _LF.replace(b"\n", b"\r\n")], ids=["LF", "CRLF"])
def test_editing_keeps_the_files_own_line_endings(project_dir, raw):
    f = project_dir / "run.sh"
    f.write_bytes(raw)
    eol = b"\r\n" if b"\r\n" in raw else b"\n"
    assert "成功编辑" in tools.edit_file.func("run.sh", "echo two", "echo TWO\necho three")
    want = raw.replace(b"echo two", b"echo TWO" + eol + b"echo three")
    assert f.read_bytes() == want
    patch = "*** Begin Patch\n*** Update File: run.sh\n@@\n-echo one\n+echo ONE\n echo TWO\n*** End Patch"
    assert "Patch 已应用" in tools.apply_patch.func(patch)
    want = want.replace(b"echo one", b"echo ONE")
    assert f.read_bytes() == want
    tools.append_file.func("run.sh", "echo four\n")
    want += b"echo four" + eol
    assert f.read_bytes() == want
    tools.write_file.func("run.sh", "a\nb\n")
    assert f.read_bytes() == b"a" + eol + b"b" + eol


def test_mixed_line_endings_only_change_on_the_edited_line(project_dir):
    f = project_dir / "a.txt"
    f.write_bytes(b"a\nb\r\nc\nd\r\ne\n")
    tools.edit_file.func("a.txt", "c", "C")
    assert f.read_bytes() == b"a\nb\r\nC\nd\r\ne\n"


def test_new_files_still_use_the_platform_line_ending(project_dir):
    tools.write_file.func("new.txt", "a\nb\n")
    assert (project_dir / "new.txt").read_bytes() == f"a{os.linesep}b{os.linesep}".encode()
    assert fh.encode_text_bytes("a\n") == f"a{os.linesep}".encode()


# ── W5 补丁里删文件也每次必问 ────────────────────────────────────

def test_patch_with_a_delete_asks_like_delete_path(project_dir, card):
    (project_dir / "b.txt").write_text("keep me\n", encoding="utf-8")
    pm.apply(session.current_session(), "accept_edits")
    card.approve = False
    patch = "*** Begin Patch\n*** Delete File: b.txt\n*** End Patch"
    assert "已拒绝" in tools.apply_patch.func(patch)
    assert card.asked == [("(patch)", "delete")] and (project_dir / "b.txt").exists()
    assert "-keep me" in card.diff
    card.approve = True
    assert "不可撤销" in tools.apply_patch.func(patch) and not (project_dir / "b.txt").exists()


def test_patch_without_a_delete_still_follows_the_edit_mode(project_dir, card):
    pm.apply(session.current_session(), "accept_edits")
    out = tools.apply_patch.func("*** Begin Patch\n*** Add File: n.txt\n+hi\n*** End Patch")
    assert "已应用" in out and not card.asked


# ── W6 缩进重对齐按差值平移，算不准就不改 ──────────────────────────

def test_snippet_missing_outer_indent_lands_at_the_right_depth(project_dir):
    src = ("services:\n  web:\n    deploy:\n        resources:\n            limits: small\n    image: nginx\n")
    f = project_dir / "compose.yaml"
    f.write_text(src, encoding="utf-8", newline="\n")
    out = tools.edit_file.func("compose.yaml", "resources:\n    limits: small",
                               "resources:\n    limits: large\n    cpus: 2")
    assert "成功编辑" in out
    assert f.read_text(encoding="utf-8") == src.replace("limits: small", "limits: large\n            cpus: 2")


@pytest.mark.parametrize("new, pairs, want", [
    ("if x:\n\ty = 2", [("", " " * 8), ("\t", " " * 12)], "        if x:\n            y = 2"),   # tab → 空格，且多两级
    ("if x:\n  y\n    z", [("", ""), ("  ", "    ")], "if x:\n    y\n        z"),                  # 2 → 4 空格
    ("    a\n        b", [("    ", ""), ("        ", "    ")], "a\n    b"),                         # 整体多带了一级
    ("if x:\n            y = 2", [("", "        "), (" " * 12, " " * 12)], "        if x:\n            y = 2"),
])
def test_indent_shift_rules(new, pairs, want):
    assert _shift_indent(new, pairs) == want


@pytest.mark.parametrize("new, pairs", [
    ("a\nb", [("", "    "), ("", "        ")]),                     # 片段全被拉平，层级没了
    ("if x:\n    y", [("", "\t")]),                                 # 只有一行顶格，看不出空格对几个 tab
    ("a\n      b", [("  ", "  "), ("    ", "      "), ("      ", "        ")]),   # 差得没有规律
])
def test_indent_shift_refuses_to_guess(new, pairs):
    assert _shift_indent(new, pairs) is None


def test_unclear_indent_is_refused_with_the_real_lines(project_dir):
    src = "a:\n    b:\n        c: 1\n"
    f = project_dir / "x.yaml"
    f.write_text(src, encoding="utf-8", newline="\n")
    out = tools.edit_file.func("x.yaml", "b:\nc: 1", "b:\nc: 2")
    assert out.startswith("失败") and "        c: 1" in out and f.read_text(encoding="utf-8") == src


# ── W7 没跑成不等于失败，不催着去修 ──────────────────────────────

@pytest.mark.parametrize("stdout, code", [
    ("no tests ran in 0.01s", 5), ("3 skipped in 0.01s", 0), ("ERROR: file or directory not found: x", 4),
])
def test_tests_that_did_not_run_do_not_trigger_repair(project_dir, monkeypatch, stdout, code):
    v = session.get_verification()
    V.mark_dirty(v, "app.py")
    v["failure_diagnosis"]["attempt"] = 1
    _fake_tests(monkeypatch, stdout, code)
    out = tools.run_tests.func("")
    assert V.check_repair_allowed(v, "run_tests", out) == (False, None)
    assert v["failure_diagnosis"]["attempt"] == 1, "没跑成也不算修好了，次数不清零"


def test_real_failure_still_triggers_repair_and_a_pass_clears_it(project_dir, monkeypatch):
    v = session.get_verification()
    V.mark_dirty(v, "app.py")
    _fake_tests(monkeypatch, "FAILED test_a.py::test_a - assert 1 == 2\n1 failed in 0.1s", 1)
    assert V.check_repair_allowed(v, "run_tests", tools.run_tests.func(""))[0] is True
    # 通过的运行里出现「失败」二字、名字含 FAILED 的用例都不算失败
    _fake_tests(monkeypatch, "test_登录失败 PASSED\n1 passed in 0.1s")
    assert V.check_repair_allowed(v, "run_tests", tools.run_tests.func("") + "\n登录失败")[0] is False
    assert v["failure_diagnosis"]["attempt"] == 0


# ── W8 命令留下的后台进程占着输出管道，也要按时返回 ─────────────────

@pytest.mark.skipif(os.name != "nt", reason="start /b 是 cmd 的写法")
def test_detached_child_does_not_hold_up_the_result(project_dir):
    t0 = time.monotonic()
    out = tools_exec._run_command('start /b python -c "import time; time.sleep(9)"', 60, False)
    assert time.monotonic() - t0 < 6
    assert out.startswith("退出码: 0") and "background=True" in out


# ── W9 覆盖 / 追加非 UTF-8 文件 ──────────────────────────────────

_GBK = "@echo off\r\nrem 部署脚本：先备份\r\n".encode("gbk")


def test_overwriting_a_gbk_file_shows_what_is_lost(project_dir, card):
    (project_dir / "deploy.bat").write_bytes(_GBK)
    out = tools.write_file.func("deploy.bat", "@echo off\necho hi\n")
    assert "不是 UTF-8" in card.diff.splitlines()[0] and "-rem 部署脚本：先备份" in card.diff
    assert "成功写入" in out and "整份换成了 UTF-8" in out
    (project_dir / "x.bin").write_bytes(b"\x00\xff\xfe\x01")
    tools.write_file.func("x.bin", "hi\n")
    assert "不是文本" in card.diff.splitlines()[0]


def test_appending_utf8_to_a_gbk_file_is_refused(project_dir, card):
    f = project_dir / "notes.txt"
    f.write_bytes(_GBK)
    out = tools.append_file.func("notes.txt", "追加一行\n")
    assert out.startswith("没追加") and f.read_bytes() == _GBK and not card.asked


# ── W10 厂商固定的开头不算露出了密钥 ─────────────────────────────

def test_vendor_prefix_alone_is_not_masked(monkeypatch):
    pat = "github_pat_11FAKEFAKE0aaaaaaaaaaa_bbbbbbbbbbbbbbbbbbbb"
    proj = "sk-proj-Ab3dEf6hIj9kLmNoPqRsTuVw"
    monkeypatch.setattr(secret_mask, "_secrets", {pat: ("GITHUB_TOKEN", True), proj: ("OPENAI_API_KEY", True)})
    monkeypatch.setattr(secret_mask, "_loaded", True)
    text = "def deploy(github_pages_url, github_project): pass  # sk-proj-example"
    assert secret_mask.mask(text) == text
    for leaked in (pat, pat[:16], proj, proj[:13]):
        assert leaked not in secret_mask.mask(f"key={leaked} end"), leaked


# ── P3 项目外的写入不让项目里的测试证据过期 ──────────────────────

def test_outside_write_keeps_project_test_evidence_fresh():
    v = V.new_verification()
    V.mark_dirty(v, "src/app.py", abs_path="C:/proj/src/app.py")
    V.mark_tests(v, True, root="C:/proj")
    ev = V.record_evidence(v, kind="tests", checker="pytest", cwd="C:/proj", argv=["pytest"],
                           exit_code=0, status="passed")
    V.mark_dirty(v, "C:/Users/me/Desktop/简历.docx", abs_path="C:/Users/me/Desktop/简历.docx", outside=True)
    assert not V.evidence_is_stale(ev, v)
    V.mark_dirty(v, "data.docx", abs_path="C:/proj/data.docx")
    assert V.evidence_is_stale(ev, v), "项目里的数据文件照旧会让证据过期"
