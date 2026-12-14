"""补齐工具层的高频边界回归测试。"""
from types import SimpleNamespace

from src import state
from src.tools import (
    append_file,
    forget,
    read_file,
    read_files,
    remember,
    search_files,
    write_file,
)


class TestReadFile:
    def test_relative_path_uses_project_root_and_paginates(self, project_dir):
        (project_dir / "notes.txt").write_text("a\nb\nc\n", encoding="utf-8")

        result = read_file.func("notes.txt", offset=2, limit=1)

        assert "2: b" in result
        assert "1 行未读" in result
        assert "offset=3" in result

    def test_clamps_invalid_offset_and_limit(self, project_dir):
        (project_dir / "notes.txt").write_text("a\nb\n", encoding="utf-8")

        result = read_file.func("notes.txt", offset=0, limit=0)

        assert "1: a" in result
        assert "2: b" not in result

    def test_empty_file(self, project_dir):
        (project_dir / "empty.txt").write_text("", encoding="utf-8")

        assert read_file.func("empty.txt") == "（空文件）"

    def test_paths_reads_several_files_in_one_call(self, project_dir):
        (project_dir / "a.py").write_text("x = 1\n", encoding="utf-8")
        (project_dir / "b.py").write_text("y = 2\n", encoding="utf-8")

        result = read_files.func(["a.py", "b.py", "missing.py", "a.py"])

        assert "### a.py" in result and "1: x = 1" in result
        assert "### b.py" in result and "1: y = 2" in result
        assert "### missing.py" in result and "读取失败" in result    # 读不到的照样报出来
        assert result.count("### a.py") == 1                            # 重复的只读一次

    def test_paths_caps_file_count_and_says_what_was_skipped(self, project_dir):
        from src import tools
        for i in range(tools._READ_MANY_MAX_FILES + 2):
            (project_dir / f"f{i}.txt").write_text("z\n", encoding="utf-8")

        result = read_files.func([f"f{i}.txt" for i in range(tools._READ_MANY_MAX_FILES + 2)])

        assert result.count("### ") == tools._READ_MANY_MAX_FILES
        assert f"f{tools._READ_MANY_MAX_FILES}.txt" in result and "没读" in result

    def test_paths_stops_reading_at_char_budget(self, project_dir, monkeypatch):
        from src import tools
        monkeypatch.setattr("src.tools_read._READ_MANY_MAX_CHARS", 50)
        (project_dir / "big.txt").write_text("line\n" * 40, encoding="utf-8")
        (project_dir / "next.txt").write_text("tail\n", encoding="utf-8")

        result = read_files.func(["big.txt", "next.txt"])

        assert "### next.txt" in result and "没读" in result and "tail" not in result

    def test_one_read_is_capped_by_size_and_says_where_to_continue(self, project_dir, monkeypatch):
        """读进来的内容之后每轮都要重发：一次读太多就按行截，告诉模型从哪行接着读。"""
        from src import tools
        monkeypatch.setattr("src.tools_read.READ_FILE_MAX_CHARS", 100)
        monkeypatch.setattr(tools._read_one, "__defaults__", (100,))
        (project_dir / "big.py").write_text("".join(f"value_{i} = {i}\n" for i in range(50)), encoding="utf-8")

        result = read_file.func("big.py")

        assert "value_0 = 0" in result and "value_49" not in result
        assert "一次最多读约 100 字" in result and "继续读用 offset=" in result
        shown = [ln for ln in result.splitlines() if ": value_" in ln]
        assert f"offset={len(shown) + 1}" in result, "从第一行没给的地方接着读"

    def test_read_files_caps_the_first_file_too(self, project_dir, monkeypatch):
        """以前只在读下一个文件之前查总字数，第一个文件再大也整个读进来。"""
        from src import tools
        monkeypatch.setattr("src.tools_read._READ_MANY_MAX_CHARS", 120)
        (project_dir / "big.py").write_text("".join(f"value_{i} = {i}\n" for i in range(50)), encoding="utf-8")
        (project_dir / "small.py").write_text("x = 1\n", encoding="utf-8")

        result = read_files.func(["big.py", "small.py"])

        assert "value_49" not in result and "继续读用 offset=" in result
        assert "### small.py" in result and "没读" in result

    def test_run_command_description_names_the_shell(self):
        """模型调用 run_command 时看的是工具说明：shell 和工作目录要写在这里。"""
        import os
        from src.tools import run_command
        assert ("cmd.exe" if os.name == "nt" else "/bin/sh") in run_command.description
        assert "不用每条都先 cd" in run_command.description
        if os.name == "nt":
            assert 'set "X=1"' in run_command.description      # cmd 的 set 会把 && 前的空格算进值里

    def test_run_tests_runs_qt_offscreen(self, project_dir, monkeypatch):
        """测试子进程默认离屏：别在用户桌面上弹窗口或 Qt 错误框（用户已经设了就不覆盖）。"""
        import subprocess
        from src import tools
        seen = {}

        def fake_run(cmd, **kwargs):
            seen.update(kwargs.get("env") or {})
            return subprocess.CompletedProcess(cmd, 0, stdout="1 passed in 0.01s", stderr="")

        monkeypatch.setattr("src.tools_check._run_test_process", fake_run)
        monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
        tools.run_tests.func()
        assert seen.get("QT_QPA_PLATFORM") == "offscreen"

        monkeypatch.setenv("QT_QPA_PLATFORM", "windows")
        tools.run_tests.func()
        assert seen.get("QT_QPA_PLATFORM") == "windows"

    def test_run_tests_takes_several_paths(self, project_dir, monkeypatch):
        """模型常写 path="a.py b.py"：整串当一个路径 pytest 会找不到（退出码 4），要拆开传。"""
        import subprocess
        from src import tools
        (project_dir / "a_test.py").write_text("", encoding="utf-8")
        (project_dir / "b_test.py").write_text("", encoding="utf-8")
        seen = []

        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="2 passed in 0.01s", stderr="")

        monkeypatch.setattr("src.tools_check._run_test_process", fake_run)
        tools.run_tests.func("a_test.py b_test.py")
        assert [p for p in seen[-1] if p.endswith("_test.py")] == [
            str(project_dir / "a_test.py"), str(project_dir / "b_test.py")]

        assert "超出项目范围" in tools.run_tests.func("a_test.py ../outside_test.py")

    def test_pytest_usage_error_is_not_a_test_failure(self, project_dir, monkeypatch):
        """退出码 4（参数或路径不对）一个测试都没跑：记"未执行"，不能记成测试失败。"""
        import subprocess
        from src import session, tools
        monkeypatch.setattr("src.tools_check._run_test_process", lambda cmd, **k: subprocess.CompletedProcess(
            cmd, 4, stdout="ERROR: file or directory not found: nope.py", stderr=""))
        out = tools.run_tests.func("nope.py")
        assert "用法错误" in out
        record = session.get_verification()["evidence"][-1]
        assert record["status"] == "not_run" and record["exit_code"] == 4

    @staticmethod
    def _clean_registry():
        from src import background as bg
        bg.stop_all(wait_timeout=3)
        with bg._LOCK:
            bg._tasks.clear()

    def test_stop_kills_a_long_test_run(self, project_dir):
        """全量测试一跑好几分钟：期间点停止要马上停（以前 subprocess.run 一直阻塞到跑完）。"""
        import sys
        import threading
        import time
        import pytest
        from src import tools
        threading.Timer(0.5, lambda: setattr(state, "stop_flag", True)).start()
        t0 = time.monotonic()
        try:
            with pytest.raises(tools._TestsStopped):
                tools._run_test_process([sys.executable, "-c", "import time; time.sleep(30)"],
                                        cwd=str(project_dir), env=None, timeout=60)
            assert time.monotonic() - t0 < 10, "停止后要很快返回，不等进程跑完"
        finally:
            self._clean_registry()

    def test_test_run_still_times_out(self, project_dir):
        """超时也是经后台管理器停的进程，但要报超时，不能当成用户停止。"""
        import subprocess
        import sys
        import time
        import pytest
        from src import tools
        t0 = time.monotonic()
        try:
            with pytest.raises(subprocess.TimeoutExpired):
                tools._run_test_process([sys.executable, "-c", "import time; time.sleep(30)"],
                                        cwd=str(project_dir), env=None, timeout=1)
            assert time.monotonic() - t0 < 10
        finally:
            self._clean_registry()

    def test_test_run_shows_in_the_background_panel_with_its_output(self, project_dir):
        """跑着的测试原来在后台任务面板里找不到：要登记进去，带命令、实时输出和退出码。"""
        import os
        import sys
        from src import background as bg
        from src import session, tools
        script ="print('collected 2 items'); print('.. [100%]'); import sys; print('warn', file=sys.stderr)"
        try:
            done = tools._run_test_process([sys.executable, "-c", script],
                                           cwd=str(project_dir), env=None, timeout=60)
            assert done.returncode == 0 and "collected 2 items" in done.stdout
            assert "warn" in done.stderr, "摘要要的完整 stdout / stderr 照旧分开拿到"
            [snap] = bg.list_snapshots()
            assert snap["command"].startswith(os.path.basename(sys.executable) + " -c")
            assert snap["running"] is False
            assert snap["exit_code"] == 0 and snap["output_complete"]
            assert "collected 2 items\n" in snap["output_tail"] and "warn\n" in snap["output_tail"]
            assert snap["owner_id"] == session.current_session().background_owner_id
        finally:
            self._clean_registry()

    def test_stopping_it_in_the_panel_stops_only_the_tests(self, project_dir):
        """面板里点「停止此任务」：这次测试算用户停止，但不停整轮对话（停止标志不动）。"""
        import sys
        import threading
        import time
        import pytest
        from src import background as bg
        from src import tools

        def _stop_when_listed():
            for _ in range(100):
                snaps = bg.list_snapshots()
                if snaps:
                    bg.stop(snaps[0]["bg_id"])
                    return
                time.sleep(0.05)

        threading.Thread(target=_stop_when_listed, daemon=True).start()
        try:
            with pytest.raises(tools._TestsStopped):
                tools._run_test_process([sys.executable, "-c", "import time; time.sleep(30)"],
                                        cwd=str(project_dir), env=None, timeout=60)
            assert not state.stop_flag
        finally:
            self._clean_registry()

    def test_stopped_run_is_recorded_as_not_finished(self, project_dir, monkeypatch):
        """停下来的测试既不算通过也不算失败：如实记"没跑完"。"""
        from src import session, tools

        def _stopped(cmd, **k):
            raise tools._TestsStopped()

        monkeypatch.setattr("src.tools_check._run_test_process", _stopped)
        out = tools.run_tests.func()
        assert "用户停止了测试" in out
        v = session.get_verification()
        assert v["tests_passed"] is None
        assert v["evidence"][-1]["status"] == "cancelled"

    def test_card_summary_says_what_is_tested(self):
        """只给了 timeout 时卡片头部原本只剩一个「900」。"""
        from src.streaming import describe_tool_call
        assert describe_tool_call("run_tests", {"timeout": 900})[1] == "全部"
        assert describe_tool_call("run_tests", {"path": "scripts/test_a.py", "k": "login"})[1] == \
            "scripts/test_a.py，筛选 login"


class TestWriteTools:
    def test_write_file_creates_parent_directories(self, project_dir, monkeypatch):
        result = write_file.func("nested/new.txt", "hello")

        assert "成功写入" in result
        assert (project_dir / "nested" / "new.txt").read_text(encoding="utf-8") == "hello"

    def test_append_file_appends_content(self, project_dir, monkeypatch):
        path = project_dir / "notes.txt"
        path.write_text("first\n", encoding="utf-8")

        result = append_file.func("notes.txt", "second\n")

        assert "成功追加" in result
        assert path.read_text(encoding="utf-8") == "first\nsecond\n"

    def test_write_file_rejection_keeps_original_content(self, project_dir):
        path = project_dir / "notes.txt"
        path.write_text("before", encoding="utf-8")
        old_ui = state.ui_ref
        state.ui_ref = SimpleNamespace(confirm_edit=lambda *_: (False, "先别改"))
        try:
            result = write_file.func("notes.txt", "after")
        finally:
            state.ui_ref = old_ui

        assert "已拒绝" in result
        assert "先别改" in result
        assert path.read_text(encoding="utf-8") == "before"


class TestSearchFiles:
    def test_a_file_path_searches_just_that_file(self, project_dir):
        """grep / rg 都能直接给文件，模型也常这么传；以前一律报"目录不存在"（文件明明在）。"""
        (project_dir / "src").mkdir()
        (project_dir / "src" / "tools.py").write_text("x = 1\ndef run():\n    pass\n", encoding="utf-8")
        (project_dir / "src" / "other.py").write_text("def run():\n    pass\n", encoding="utf-8")

        result = search_files.func(r"def run", path="src/tools.py", file_pattern="*.ts")

        assert "tools.py（1 处）" in result and "2: def run():" in result
        assert "other.py" not in result, "只搜点名的那个文件"
        assert "file_pattern" not in result, "点名一个文件时不按 file_pattern 筛，也就不提它"

    def test_a_missing_path_says_it_does_not_exist(self, project_dir):
        assert "路径不存在" in search_files.func("x", path="src/nope.py")

    def test_filters_patterns_and_ignored_directories(self, project_dir):
        (project_dir / "src").mkdir()
        (project_dir / "src" / "main.py").write_text("TODO: python\n", encoding="utf-8")
        (project_dir / "src" / "main.ts").write_text("TODO: typescript\n", encoding="utf-8")
        (project_dir / "node_modules").mkdir()
        (project_dir / "node_modules" / "ignored.py").write_text("TODO: ignore\n", encoding="utf-8")

        result = search_files.func("TODO", path=".", file_pattern="*.py")

        assert "src/main.py（1 处）" in result and "1: TODO: python" in result
        assert "main.ts" not in result
        assert "ignored.py" not in result

    def test_supports_brace_expansion_and_truncation(self, project_dir):
        (project_dir / "a.ts").write_text("hit\nhit\n", encoding="utf-8")
        (project_dir / "b.tsx").write_text("hit\n", encoding="utf-8")

        result = search_files.func("hit", file_pattern="*.{ts,tsx}", max_results=2)

        assert "找到 3 处匹配" in result
        assert "仅显示前 2 处" in result
        assert "还有 1 处未列出" in result

    def test_rejects_invalid_regex(self, project_dir):
        assert "正则不合法" in search_files.func("[", path=".")

    def test_groups_by_file_with_context_lines(self, project_dir):
        """每处匹配带前后几行（上下文行用 `-`、匹配行用 `:`），相邻的合成一段——多数时候不用再 read_file。"""
        (project_dir / "a.py").write_text("one\ntwo\nhit\nfour\nfive\nsix\nseven\nhit\nnine\n", encoding="utf-8")

        result = search_files.func("hit", path=".", file_pattern="*.py")

        assert "a.py（2 处）" in result and "分布在 1 个文件" in result
        for line in ("    1- one", "    3: hit", "    5- five", "    6- six", "    8: hit", "    9- nine"):
            assert line in result
        assert "    4- four" in result and result.count("four") == 1     # 两段上下文不重复列

    def test_many_hits_drop_context(self, project_dir):
        from src.limits import SEARCH_FILES_CONTEXT_MAX_HITS
        (project_dir / "many.py").write_text("ctx\nhit\n" * (SEARCH_FILES_CONTEXT_MAX_HITS + 1), encoding="utf-8")

        result = search_files.func("hit", path=".", file_pattern="*.py")

        assert "只列匹配行" in result and "- ctx" not in result

    def test_context_zero_lists_only_matching_lines(self, project_dir):
        (project_dir / "a.py").write_text("before\nhit\nafter\n", encoding="utf-8")

        result = search_files.func("hit", path=".", file_pattern="*.py", context=0)

        assert "2: hit" in result and "before" not in result and "只列匹配行" not in result


class TestMemoryToolWrappers:
    def test_remember_and_forget_roundtrip(self, isolated_memory):
        assert "已记住" in remember.func("用户偏好 pytest")
        assert "无需重复保存" in remember.func("用户偏好 pytest")

        result = forget.func("pytest")

        assert "已删除 1 条记忆" in result
        assert "用户偏好 pytest" in result

    def test_forget_reports_no_matches(self, isolated_memory):
        assert "未找到" in forget.func("不存在")
