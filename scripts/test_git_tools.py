"""安全 Git 工作流工具测试：git_status / git_stage / git_unstage / git_commit。

同时保留 git_diff / git_log 已有测试。
需要 git 才有意义，没装则整文件跳过。
"""
import os
import subprocess
import shutil

import pytest

from src.tools import (
    git_diff, git_log, git_show, git_status, git_stage, git_unstage, git_commit,
    build_git_write_confirmation, ALL_TOOLS, TOOL_DISPLAY_NAMES,
)

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="git 未安装")


@pytest.fixture(autouse=True)
def project_dir(tmp_path, monkeypatch):
    """切换工作目录和 state.current_project 到临时目录，测试完还原。"""
    from src import state
    from src import session as _session

    old_project = state.current_project
    _sess = _session.get_active()
    old_sess_proj = _sess.project

    monkeypatch.chdir(tmp_path)
    state.current_project = str(tmp_path)
    _sess.project = str(tmp_path)

    yield tmp_path

    state.current_project = old_project
    _sess.project = old_sess_proj


# ── 工具注册测试 ──────────────────────────────────

class TestToolRegistration:
    """13. 工具注册完整：ALL_TOOLS / TOOL_MAP / TOOL_DISPLAY_NAMES。"""

    def test_new_git_tools_in_all_tools(self):
        names = {t.name for t in ALL_TOOLS}
        assert "git_status" in names
        assert "git_stage" in names
        assert "git_unstage" in names
        assert "git_commit" in names

    def test_new_git_tools_in_display_names(self):
        assert "git_status" in TOOL_DISPLAY_NAMES
        assert "git_stage" in TOOL_DISPLAY_NAMES
        assert "git_unstage" in TOOL_DISPLAY_NAMES
        assert "git_commit" in TOOL_DISPLAY_NAMES

    def test_plan_mode_whitelist(self):
        """14. git_status 在 PLAN_MODE_READONLY_TOOLS / PARALLEL_SAFE_TOOLS / NO_ARG_OK_TOOLS。"""
        from src.streaming import PLAN_MODE_READONLY_TOOLS, PARALLEL_SAFE_TOOLS, NO_ARG_OK_TOOLS
        assert "git_status" in PLAN_MODE_READONLY_TOOLS
        assert "git_status" in PARALLEL_SAFE_TOOLS
        assert "git_status" in NO_ARG_OK_TOOLS

    def test_write_tools_not_in_plan_readonly(self):
        """15. git_stage / git_unstage / git_commit 不在 Plan 只读白名单。"""
        from src.streaming import PLAN_MODE_READONLY_TOOLS
        assert "git_stage" not in PLAN_MODE_READONLY_TOOLS
        assert "git_unstage" not in PLAN_MODE_READONLY_TOOLS
        assert "git_commit" not in PLAN_MODE_READONLY_TOOLS


# ── git_diff / git_log 已有测试（保留）──────────────────────────────

class TestGitDiffLog:
    """原有测试：非 git 仓库降级 + 路径逃逸防护。"""

    def test_diff_not_a_repo(self, project_dir):
        assert "不是 git 仓库" in git_diff.func("")

    def test_log_not_a_repo(self, project_dir):
        assert "不是 git 仓库" in git_log.func("")

    def test_diff_path_escape_rejected(self, project_dir):
        assert "不允许" in git_diff.func("../")

    def test_log_path_escape_rejected(self, project_dir):
        assert "不允许" in git_log.func("../")


# ── 辅助：在临时目录里初始化 git 仓库 ──────────────────────

@pytest.fixture()
def git_repo(tmp_path):
    """创建一个已初始化的 git 仓库（含初始提交 + user.name/email），注入 state。"""
    from src import state
    from src import session as _session

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True,
                   capture_output=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "test@example.com"],
                   cwd=str(repo), check=True, capture_output=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.name", "Tester"],
                   cwd=str(repo), check=True, capture_output=True, stdin=subprocess.DEVNULL)
    # 创建初始提交，确保 HEAD 存在（git_status 依赖 git diff-index HEAD）
    (repo / "README.md").write_text("init", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True,
                   capture_output=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo), check=True,
                   capture_output=True, stdin=subprocess.DEVNULL)

    old_project = state.current_project
    old_ui = state.ui_ref
    state.current_project = str(repo)
    state.ui_ref = None
    _sess = _session.get_active()
    old_sess_proj = _sess.project
    _sess.project = str(repo)

    yield repo

    state.current_project = old_project
    state.ui_ref = old_ui
    _sess.project = old_sess_proj


# ── git_diff 与验证义务的接线（真实跑 git，不打桩）───────────────

@pytest.fixture()
def subdir_repo(tmp_path):
    """Git 仓库在上一层、项目打开的是其中一个子目录（monorepo 的常见布局）。

    这种布局下 `git diff` 默认给的路径相对**仓库根**，而项目根是 backend/，
    两者差一层——按项目根去拼就会拼出 backend/backend/… 这种不存在的路径。
    """
    from src import state
    from src import session as _session

    repo = tmp_path / "monorepo"
    backend = repo / "backend"
    (backend / "src").mkdir(parents=True)
    (repo / "frontend").mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True,
                   capture_output=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    for key, value in (("user.email", "test@example.com"), ("user.name", "Tester")):
        subprocess.run(["git", "config", key, value], cwd=str(repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
    (repo / "frontend" / "f.py").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True,
                   capture_output=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo), check=True,
                   capture_output=True, stdin=subprocess.DEVNULL)

    old_project, old_ui = state.current_project, state.ui_ref
    _sess = _session.get_active()
    old_sess_proj = _sess.project
    state.current_project = str(backend)
    state.ui_ref = None
    _sess.project = str(backend)

    yield backend

    state.current_project = old_project
    state.ui_ref = old_ui
    _sess.project = old_sess_proj


class TestGitDiffMarksReviewed:
    """`git_diff` 什么时候算"审阅过"。

    这条线以前只有"直接调 mark_diff_reviewed"的测试，把真实工具分支整个绕过去了：
    空 diff 会提前 return，压根走不到标记那一步。于是"跑完 git_diff、结果确实是干净的"
    反而结不了验证义务——在没有 dirty 文件却仍要求审阅 diff 的场景（verification 的盲区）
    里，闸门就死在这儿。下面一律走真实的 `git_diff.func`。
    """

    def _fresh(self):
        from src import session as _session
        from src.verification import new_verification
        sess = _session.get_active()
        sess.verification = new_verification()
        return sess.verification

    def test_truly_clean_worktree_counts_as_reviewed(self, git_repo):
        """第一组：真正干净——没有未暂存改动、没有暂存、没有未跟踪。"""
        v = self._fresh()
        out = git_diff.func("")
        assert "工作区干净" in out
        assert v["diff_reviewed"] is True, "命令跑成功、整个项目确实干净，这就是一次完整审阅"

    def test_staged_only_does_not_count(self, git_repo):
        """第二组：只有已暂存的修改。

        默认 `git diff` 看不见它们——输出为空，但那份改动从头到尾没在任何 diff 里露过面。
        """
        v = self._fresh()
        (git_repo / "README.md").write_text("changed and staged", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)

        out = git_diff.func("")
        assert v["diff_reviewed"] is False, "没看过的改动不能算审阅过"
        assert "工作区干净，没有未提交改动" not in out, "不能谎报整个项目干净"
        assert "已暂存的修改" in out and "README.md" in out
        assert "git_diff(staged=True)" in out, "要告诉模型去哪儿补看"

    def test_untracked_files_are_shown_and_count(self, git_repo):
        """第三组：只有未跟踪的新文件。默认 `git diff` 看不见，所以把它们整份附上——给模型看过了，才算审阅。"""
        v = self._fresh()
        (git_repo / "new_module.py").write_text("value = 1\n", encoding="utf-8")

        out = git_diff.func("")
        assert "工作区干净，没有未提交改动" not in out
        assert "new_module.py" in out and "+value = 1" in out
        assert v["diff_reviewed"] is True

    def test_new_file_by_path_is_shown_and_counts(self, git_repo):
        """按文件逐个审阅时查一个新文件：以前回"工作区干净"、也不算看过，新建文件的任务义务永远解不开。"""
        v = self._fresh()
        (git_repo / "pkg").mkdir()
        (git_repo / "pkg" / "fresh.py").write_text("x = 2\n", encoding="utf-8")

        out = git_diff.func("pkg/fresh.py")
        assert "工作区干净" not in out and "+x = 2" in out
        assert v["diff_reviewed"] is True

    def test_too_many_new_files_are_not_all_counted(self, git_repo, monkeypatch):
        """新文件太多只附上前几个：没附上的照旧算没看过，并说清去哪儿看。"""
        from src import tools_git
        monkeypatch.setattr(tools_git, "_NEW_FILES_MAX", 1)
        v = self._fresh()
        (git_repo / "a_new.py").write_text("a = 1\n", encoding="utf-8")
        (git_repo / "b_new.py").write_text("b = 1\n", encoding="utf-8")

        out = git_diff.func("")
        assert "+a = 1" in out and "b_new.py" in out and "+b = 1" not in out
        assert v["diff_reviewed"] is False

    def test_staged_and_new_files_still_ask_for_staged(self, git_repo):
        """新文件看过了，但暂存区的改动默认 diff 仍看不见：不能因为附上了新文件就整体放行。"""
        v = self._fresh()
        (git_repo / "README.md").write_text("changed and staged", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        (git_repo / "new_module.py").write_text("value = 1\n", encoding="utf-8")

        out = git_diff.func("")
        assert "+value = 1" in out and "git_diff(staged=True)" in out
        assert v["diff_reviewed"] is False

    def test_gitignored_files_do_not_block_discharge(self, git_repo):
        """被 ignore 的构建产物/缓存不算"没审阅的改动"，否则义务又解不开了。"""
        v = self._fresh()
        (git_repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "commit", "-m", "ignore build"], cwd=str(git_repo),
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        (git_repo / "build").mkdir()
        (git_repo / "build" / "out.o").write_text("junk", encoding="utf-8")

        out = git_diff.func("")
        assert "工作区干净" in out
        assert v["diff_reviewed"] is True

    def test_probe_failure_keeps_the_obligation(self, git_repo, monkeypatch):
        """核对不了 = 不知道干不干净。不知道就不放行。"""
        from src import tools_git
        v = self._fresh()
        monkeypatch.setattr(tools_git, "_uncovered_changes",
                            lambda cwd: ([], [], "模拟核对失败"))
        out = git_diff.func("")
        assert v["diff_reviewed"] is False
        assert "无法核对" in out and "模拟核对失败" in out
        assert "工作区没有未暂存的改动" in out, "diff 确实是空的，这句该照旧说"

    def test_non_empty_diff_counts_as_reviewed(self, git_repo):
        v = self._fresh()
        (git_repo / "README.md").write_text("changed", encoding="utf-8")
        out = git_diff.func("")
        assert "README.md" in out
        assert v["diff_reviewed"] is True

    def _four_big_changed_files(self, git_repo):
        """四个已跟踪文件各改大到全局 diff 超过 8000 字会被截断（前三个展示全、第四个被截掉）。"""
        big = "\n".join(f"line {i} " + "x" * 40 for i in range(50))
        names = ("a.py", "b.py", "c.py", "d.py")
        for name in names:
            (git_repo / name).write_text("init\n", encoding="utf-8")
        subprocess.run(["git", "add", *names], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "commit", "-m", "add four"], cwd=str(git_repo),
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        for name in names:
            (git_repo / name).write_text(big, encoding="utf-8")

    def test_clipped_diff_does_not_count_unshown_files(self, git_repo):
        """改动多到被长度截断：没展示全的文件不能算审阅过，整个范围都不记（与 _review_without_git 一致）。"""
        v = self._fresh()
        self._four_big_changed_files(git_repo)
        out = git_diff.func("")
        assert "没展示全" in out and "d.py" in out, out
        assert v["diff_reviewed"] is False, "被截断的 diff 不能把整个范围记成已审阅"

    def test_clipped_file_counts_after_viewing_it_alone(self, git_repo):
        """被截掉的文件，单独 git_diff(path=它) 完整看过之后才记为已审阅。"""
        v = self._fresh()
        self._four_big_changed_files(git_repo)
        git_diff.func("")
        assert v["diff_reviewed"] is False
        out = git_diff.func("d.py", max_chars=30000)
        assert "+line 0" in out and "没展示全" not in out
        assert v["diff_reviewed"] is True

    def test_blind_directory_discharges_after_viewing_each_file(self, git_repo):
        """盲区目录 + 改动合计超过 8000 字：逐个文件看全之后，这条义务必须能解开。

        盲区义务按**目录**记（need_diff 里是目录本身），而 git_diff() 和 git_diff(path=目录)
        都受 8000 字硬上限、max_chars 抬不动；按文件看只记到文件路径，covers(文件, 目录)
        永远是 False。改动一多就两头都够不着，完成闸门一直把模型打回去。
        """
        from src.verification import gaps_from_state
        v = self._fresh()
        self._four_big_changed_files(git_repo)
        v["unknown_changes"] = {str(git_repo): "模拟枚举失败"}
        v["tests_run"] = True
        v["tests_passed"] = True
        v["tests_roots"] = [str(git_repo)]

        git_diff.func("")
        for name in ("a.py", "b.py", "c.py", "d.py"):
            git_diff.func(name, max_chars=30000)
        assert gaps_from_state(v) == [], gaps_from_state(v)

    def test_clipped_diff_records_the_fully_shown_files(self, git_repo):
        """截断的全局 diff：整段展示出来的那几个文件要按文件记下来，别让人再看一遍。"""
        from src.verification import covers
        v = self._fresh()
        self._four_big_changed_files(git_repo)
        out = git_diff.func("")
        assert "没展示全" in out and "d.py" in out, out
        for name in ("a.py", "b.py", "c.py"):
            assert any(covers(r, str(git_repo / name)) for r in v["diff_roots"]), \
                f"{name} 整段展示了，却没记成看过：{v['diff_roots']}"
        assert not any(covers(r, str(git_repo / "d.py")) for r in v["diff_roots"]), \
            "被截掉的文件不能算看过"

    def test_clipped_overview_plus_the_left_out_file_is_enough(self, git_repo):
        """完整展示过的不用重看：补看被截掉的那一个，整个范围就该算审阅过。"""
        from src.verification import gaps_from_state, mark_dirty
        v = self._fresh()
        self._four_big_changed_files(git_repo)
        for name in ("a.py", "b.py", "c.py", "d.py"):
            mark_dirty(v, name, abs_path=str(git_repo / name))
        v["tests_run"] = True
        v["tests_passed"] = True
        v["tests_roots"] = [str(git_repo)]

        git_diff.func("")
        git_diff.func("d.py", max_chars=30000)
        assert gaps_from_state(v) == [], gaps_from_state(v)

    def test_first_file_too_long_records_nothing(self, git_repo):
        """第一个文件就超长、只展示了开头：它一个字都没看全，不能记。"""
        from src.verification import covers
        v = self._fresh()
        big = "\n".join(f"line {i} " + "x" * 40 for i in range(400))
        (git_repo / "huge.py").write_text("init\n", encoding="utf-8")
        subprocess.run(["git", "add", "huge.py"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "commit", "-m", "add huge"], cwd=str(git_repo),
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        (git_repo / "huge.py").write_text(big, encoding="utf-8")

        out = git_diff.func("")
        assert "第一个文件就超出了长度" in out, out
        assert not any(covers(r, str(git_repo / "huge.py")) for r in v["diff_roots"])
        assert v["diff_reviewed"] is False

    def test_oversized_new_file_is_not_counted_as_shown(self, git_repo):
        """未跟踪的新文件也是按 max_chars 读的：读不全就不能算"整份给出了"。"""
        from src.verification import covers
        v = self._fresh()
        big = "\n".join(f"line {i} " + "x" * 40 for i in range(400))
        (git_repo / "huge_new.py").write_text(big, encoding="utf-8")

        out = git_diff.func("")
        assert "huge_new.py" in out
        assert "未跟踪的新文件" in out, "没整份给出的新文件要点名让人单独看"
        assert not any(covers(r, str(git_repo / "huge_new.py")) for r in v["diff_roots"])
        assert v["diff_reviewed"] is False

    def test_directory_completion_stops_at_the_worktree_boundary(self, git_repo):
        """嵌套仓库是另一份文件现场：主项目这边全看过了，也不能替它了结盲区义务。"""
        from src.verification import covers, gaps_from_state
        v = self._fresh()
        sub = git_repo / "nested"
        sub.mkdir()
        subprocess.run(["git", "init"], cwd=str(sub), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        (sub / "inner.py").write_text("init\n", encoding="utf-8")
        subprocess.run(["git", "add", "inner.py"], cwd=str(sub), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "-c", "user.email=t@e.com", "-c", "user.name=T",
                        "commit", "-m", "inner"], cwd=str(sub), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        (sub / "inner.py").write_text("changed inside the nested repo\n", encoding="utf-8")
        # 忽略掉，主项目的 git 就一个字也看不见它——"范围内改动都看过了"必须仍然不算数
        (git_repo / ".gitignore").write_text("nested/\n", encoding="utf-8")
        (git_repo / "outer.py").write_text("init\n", encoding="utf-8")
        subprocess.run(["git", "add", "outer.py", ".gitignore"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "commit", "-m", "outer"], cwd=str(git_repo),
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        (git_repo / "outer.py").write_text("changed outside\n", encoding="utf-8")

        v["unknown_changes"] = {str(sub): "模拟枚举失败"}
        v["tests_run"] = True
        v["tests_passed"] = True
        v["tests_roots"] = [str(git_repo), str(sub)]

        git_diff.func("")
        git_diff.func("outer.py", max_chars=30000)
        assert not any(covers(r, str(sub)) for r in v["diff_roots"]), v["diff_roots"]
        assert gaps_from_state(v), "嵌套仓库里的改动没人看过，义务不能消失"

    def _big_backend_changes(self, backend):
        """backend/src 下四个已跟踪文件各改大到全局 diff 超过 8000 字会被截断。"""
        repo = backend.parent
        names = ("src/a.py", "src/b.py", "src/c.py", "src/d.py")
        for name in names:
            (backend / name).write_text("init\n", encoding="utf-8")
        subprocess.run(["git", "add", "backend"], cwd=str(repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "commit", "-m", "add backend"], cwd=str(repo),
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        big = "\n".join(f"line {i} " + "x" * 40 for i in range(50))
        for name in names:
            (backend / name).write_text(big, encoding="utf-8")
        return names

    def test_subdirectory_project_records_paths_that_exist(self, subdir_repo):
        """项目根是仓库子目录：记下来的路径必须真的存在，不能是 backend/backend/…。"""
        from src.verification import covers
        v = self._fresh()
        self._big_backend_changes(subdir_repo)
        out = git_diff.func("")
        assert "没展示全" in out, out
        assert v["diff_roots"], "整段展示出来的文件一个都没记"
        for root in v["diff_roots"]:
            assert os.path.exists(root), f"记下了不存在的路径: {root}"
        for name in ("src/a.py", "src/b.py", "src/c.py"):
            assert any(covers(r, str(subdir_repo / name)) for r in v["diff_roots"]), name

    def test_subdirectory_project_blind_directory_discharges(self, subdir_repo):
        """同上布局下的盲区死结：逐个文件看全之后，目录义务必须能解开。"""
        from src.verification import gaps_from_state
        v = self._fresh()
        names = self._big_backend_changes(subdir_repo)
        v["unknown_changes"] = {str(subdir_repo): "模拟枚举失败"}
        v["tests_run"] = True
        v["tests_passed"] = True
        v["tests_roots"] = [str(subdir_repo)]

        git_diff.func("")
        for name in names:
            git_diff.func(name, max_chars=30000)
        assert gaps_from_state(v) == [], gaps_from_state(v)

    def _staged_and_unstaged(self, git_repo):
        """a.py 改了并 add 了，b.py 改了没 add——暂存区的 diff 看不见 b.py。"""
        from src.verification import mark_dirty
        v = self._fresh()
        for name in ("a.py", "b.py"):
            (git_repo / name).write_text("init\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.py", "b.py"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "commit", "-m", "add ab"], cwd=str(git_repo),
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        (git_repo / "a.py").write_text("staged change\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.py"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        (git_repo / "b.py").write_text("unstaged change\n", encoding="utf-8")
        mark_dirty(v, "b.py", abs_path=str(git_repo / "b.py"))
        v["tests_run"] = True
        v["tests_passed"] = True
        v["tests_roots"] = [str(git_repo)]
        return v

    def test_staged_file_review_does_not_discharge_unstaged(self, git_repo):
        """逐个看完暂存文件，不能把整个项目根记成已审阅——未暂存的改动还没人看。"""
        from src.verification import covers, gaps_from_state
        v = self._staged_and_unstaged(git_repo)
        out = git_diff.func("a.py", staged=True)
        assert "+staged change" in out
        assert not any(covers(r, str(git_repo)) for r in v["diff_roots"]), v["diff_roots"]
        assert gaps_from_state(v), "b.py 的未暂存改动没人看过，义务不能消失"

    def test_staged_overview_does_not_discharge_unstaged(self, git_repo):
        """不带路径的 git_diff(staged=True) 同样不能替未暂存的改动背书。"""
        from src.verification import covers, gaps_from_state
        v = self._staged_and_unstaged(git_repo)
        out = git_diff.func("", staged=True)
        assert "+staged change" in out
        assert not any(covers(r, str(git_repo)) for r in v["diff_roots"]), v["diff_roots"]
        assert gaps_from_state(v), "b.py 的未暂存改动没人看过，义务不能消失"

    def test_probe_failure_with_changes_still_clips(self, git_repo, monkeypatch):
        """核对失败 + diff 非空：这条提前返回也要截断，且不能说"没有未暂存的改动"。"""
        from src import tools_git
        v = self._fresh()
        self._four_big_changed_files(git_repo)
        monkeypatch.setattr(tools_git, "_uncovered_changes",
                            lambda cwd: ([], [], "模拟核对失败"))

        out = git_diff.func("")
        assert "无法核对" in out and "模拟核对失败" in out
        assert "没展示全" in out and "d.py" in out, "四万字的改动不能原样交回"
        assert len(out) < 9000, len(out)
        assert "工作区没有未暂存的改动" not in out, "上面明明列着改动，这句自相矛盾"
        assert v["diff_reviewed"] is False

    def test_empty_scoped_diff_does_not_count(self, git_repo):
        """只看了一个文件、它没改动——说明不了别处，不能拿来结清整个工作区的义务。"""
        v = self._fresh()
        (git_repo / "other.py").write_text("value = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "other.py"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "commit", "-m", "add other"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        (git_repo / "README.md").write_text("changed but not looked at", encoding="utf-8")

        out = git_diff.func("other.py")
        assert "工作区干净" in out
        assert v["diff_reviewed"] is False

    def test_empty_staged_diff_does_not_count(self, git_repo):
        """暂存区空不代表工作区干净：改了没 add，这条命令根本看不见。"""
        v = self._fresh()
        (git_repo / "README.md").write_text("changed", encoding="utf-8")
        out = git_diff.func("", staged=True)
        assert "暂存区没有改动" in out
        assert v["diff_reviewed"] is False

    def test_failure_never_counts_as_reviewed(self, project_dir):
        """非 git 仓库 = 执行失败，不能放行。"""
        v = self._fresh()
        assert "不是 git 仓库" in git_diff.func("")
        assert v["diff_reviewed"] is False

    def test_path_escape_never_counts_as_reviewed(self, git_repo):
        v = self._fresh()
        assert "不允许" in git_diff.func("../")
        assert v["diff_reviewed"] is False

    # ── 部分暂存的文件：两侧各有改动，任一视图都只展示一半 ──

    def _run_git(self, repo, *args):
        subprocess.run(["git", *args], cwd=str(repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)

    def _commit_initial(self, git_repo, name="a.py"):
        (git_repo / name).write_text("init\n", encoding="utf-8")
        self._run_git(git_repo, "add", name)
        self._run_git(git_repo, "commit", "-m", f"add {name}")

    def _ready(self, git_repo, name="a.py"):
        from src.verification import mark_dirty
        v = self._fresh()
        mark_dirty(v, name, abs_path=str(git_repo / name))
        v["tests_run"] = True
        v["tests_passed"] = True
        v["tests_roots"] = [str(git_repo)]
        return v

    def _partially_staged(self, git_repo):
        """a.py 改一版并 add，再追加一行不 add——同一个文件两侧各有改动。

        提示词里的提交流程（暂存 → 测试失败再改同一个文件 → git_diff(staged=True) 审查）
        正好造出这种状态。
        """
        self._commit_initial(git_repo)
        (git_repo / "a.py").write_text("staged version\n", encoding="utf-8")
        self._run_git(git_repo, "add", "a.py")
        (git_repo / "a.py").write_text("staged version\nunstaged line\n", encoding="utf-8")
        return self._ready(git_repo)

    def test_partially_staged_staged_view_does_not_count(self, git_repo):
        """情形 A（带路径）：暂存视图只展示了第一版，追加的那行没露过面，不能按整个文件记。"""
        from src.verification import gaps_from_state
        v = self._partially_staged(git_repo)
        out = git_diff.func("a.py", staged=True)
        assert "+staged version" in out
        assert "+unstaged line" not in out, "暂存区的 diff 看不见后来追加的那行"
        assert gaps_from_state(v), "只看了暂存的一半，义务不能消失"
        assert 'git_diff(path="a.py")' in out, "要点名去哪儿看另一半"

    def test_partially_staged_staged_overview_does_not_count(self, git_repo):
        """情形 A（不带路径）：同一个口子，整个项目根也不能被记成已审阅。"""
        from src.verification import gaps_from_state
        v = self._partially_staged(git_repo)
        out = git_diff.func("", staged=True)
        assert "+staged version" in out and "+unstaged line" not in out
        assert gaps_from_state(v), "只看了暂存的一半，义务不能消失"
        assert "git_diff()" in out, "要告诉模型另一半在哪儿看"

    def test_partially_staged_unstaged_view_does_not_count(self, git_repo):
        """情形 B：未暂存视图只展示索引→工作区的差异，已暂存的那版不在输出里。"""
        from src.verification import gaps_from_state
        v = self._partially_staged(git_repo)
        out = git_diff.func("a.py")
        assert "+unstaged line" in out
        assert "+staged version" not in out, "已暂存的那版改动没在这次输出里露过面"
        assert gaps_from_state(v), "只看了未暂存的一半，义务不能消失"
        assert 'git_diff(path="a.py", staged=True)' in out

    def test_partially_staged_default_overview_does_not_count(self, git_repo):
        """默认全局视图同样只看到未暂存的一半：按文件记 + 目录反判会把暂存的那半放行。"""
        from src.verification import gaps_from_state
        v = self._partially_staged(git_repo)
        out = git_diff.func("")
        assert "+unstaged line" in out and "+staged version" not in out
        assert gaps_from_state(v)
        assert "已暂存的修改" in out and "a.py" in out
        assert "工作区没有**未暂存**的改动" not in out, "上面明明列着未暂存的改动，这句自相矛盾"

    @pytest.mark.parametrize("order", ["staged_first", "unstaged_first", "overview"])
    def test_partially_staged_both_sides_discharge(self, git_repo, order):
        """两侧都看过之后必须能放行——不能修成一个永远解不开的死结。"""
        from src.verification import gaps_from_state
        v = self._partially_staged(git_repo)
        calls = {
            "staged_first": [("a.py", True), ("a.py", False)],
            "unstaged_first": [("a.py", False), ("a.py", True)],
            "overview": [("", True), ("", False)],
        }[order]
        for path, staged in calls:
            git_diff.func(path, staged=staged)
        assert gaps_from_state(v) == [], gaps_from_state(v)

    @pytest.mark.parametrize("staged", [True, False])
    @pytest.mark.parametrize("path", ["a.py", ""])
    def test_single_sided_file_counts_after_one_view(self, git_repo, staged, path):
        """只有一侧有改动（绝大多数情况）：看一次就该算数，不能因为新判定变严而回归。"""
        from src.verification import gaps_from_state
        self._commit_initial(git_repo)
        (git_repo / "a.py").write_text("changed\n", encoding="utf-8")
        if staged:
            self._run_git(git_repo, "add", "a.py")
        v = self._ready(git_repo)
        git_diff.func(path, staged=staged)
        assert gaps_from_state(v) == [], gaps_from_state(v)

    # ── 带目录路径的未暂存视图：范围里只有暂存改动的文件完全不出现 ──

    def _one_side_each(self, git_repo, directory="", stage_second=True):
        """c.py 只有未暂存改动、d.py 只有暂存改动（stage_second=False 时两个都只有未暂存）。"""
        from src.verification import mark_dirty
        prefix = f"{directory}/" if directory else ""
        if directory:
            (git_repo / directory).mkdir()
        names = [f"{prefix}c.py", f"{prefix}d.py"]
        for name in names:
            (git_repo / name).write_text("init\n", encoding="utf-8")
        self._run_git(git_repo, "add", *names)
        self._run_git(git_repo, "commit", "-m", "add cd")
        for name in names:
            (git_repo / name).write_text("unstaged change\n", encoding="utf-8")
        if stage_second:
            (git_repo / names[1]).write_text("staged change\n", encoding="utf-8")
            self._run_git(git_repo, "add", names[1])
        v = self._fresh()
        for name in names:
            mark_dirty(v, name, abs_path=str(git_repo / name))
        v["tests_run"] = True
        v["tests_passed"] = True
        v["tests_roots"] = [str(git_repo)]
        return v, names

    @pytest.mark.parametrize("path,directory", [(".", ""), ("src", "src")])
    def test_scoped_unstaged_view_does_not_discharge_staged_only(self, git_repo, path, directory):
        """带目录路径看未暂存 diff：只有暂存改动的那个文件没露过面，范围和义务都不能清。"""
        from src.verification import covers, gaps_from_state
        v, names = self._one_side_each(git_repo, directory)
        out = git_diff.func(path)
        assert "+unstaged change" in out
        assert "+staged change" not in out, "只有暂存改动的文件在这个视图里根本不出现"
        assert names[1] in out, "要点名没看到的那个文件"
        assert f'git_diff(path="{path}", staged=True)' in out, "要给出补看的确切命令"
        assert not any(covers(r, str(git_repo)) for r in v["diff_roots"]), v["diff_roots"]
        if directory:
            assert not any(covers(r, str(git_repo / directory)) for r in v["diff_roots"]), \
                v["diff_roots"]
        assert gaps_from_state(v), "d.py 的暂存改动没人看过，义务不能消失"

    @pytest.mark.parametrize("path,directory", [(".", ""), ("src", "src")])
    def test_scoped_view_both_directions_discharge(self, git_repo, path, directory):
        """补看暂存那一侧之后必须能放行——不能修成死结。"""
        from src.verification import gaps_from_state
        v, _ = self._one_side_each(git_repo, directory)
        git_diff.func(path)
        assert gaps_from_state(v), "先看未暂存的一侧还不够"
        git_diff.func(path, staged=True)
        assert gaps_from_state(v) == [], gaps_from_state(v)

    @pytest.mark.parametrize("path,directory", [(".", ""), ("src", "src")])
    def test_scoped_view_without_staged_changes_still_counts(self, git_repo, path, directory):
        """范围里没有暂存改动：带路径的视图照旧一次就算数，不能因为新核对变严而回归。"""
        from src.verification import gaps_from_state
        v, _ = self._one_side_each(git_repo, directory, stage_second=False)
        git_diff.func(path)
        assert gaps_from_state(v) == [], gaps_from_state(v)

    def test_scoped_empty_view_does_not_claim_clean_when_staged_exists(self, git_repo):
        """范围里只有暂存改动：未暂存视图是空的，但"工作区干净"是谎报（与默认视图对称）。"""
        v, names = self._one_side_each(git_repo, "src")
        (git_repo / "src" / "c.py").write_text("init\n", encoding="utf-8")
        out = git_diff.func("src")
        assert "工作区干净" not in out, out
        assert names[1] in out and 'git_diff(path="src", staged=True)' in out
        assert v["diff_reviewed"] is False


# ── git_status 测试 ──────────────────────────────────

class TestGitStatus:
    """1-2. git_status 在非 Git 仓库 / Git 仓库。"""

    def test_not_a_repo(self, project_dir):
        """1. 非 Git 仓库返回友好提示。"""
        result = git_status.func()
        assert "不是 git 仓库" in result

    def test_clean_repo(self, git_repo):
        """2a. 干净仓库。"""
        result = git_status.func()
        assert "仓库干净" in result or "工作区干净" in result or "无任何改动" in result
        assert "git_diff" in result  # 提示建议

    def test_repo_with_changes(self, git_repo):
        """2b. 有改动文件时输出分支和文件状态。"""
        (git_repo / "new.txt").write_text("hello", encoding="utf-8")
        result = git_status.func()
        assert "new.txt" in result
        assert "未跟踪" in result

    def test_no_git(self, project_dir):
        """git 不存在时。"""
        result = git_status.func()
        # project_dir 不是 git 仓库，应该返回"不是 git 仓库"
        assert "不是 git 仓库" in result


# ── git_stage 测试 ──────────────────────────────────

class TestGitStage:
    """3-7. git_stage 各种场景。"""

    def test_reject_empty_list(self, git_repo):
        """3. git_stage([]) 拒绝。"""
        result = git_stage.func([])
        assert "不能为空" in result

    def test_reject_dot(self, git_repo):
        """4. git_stage(["."]) 拒绝。"""
        result = git_stage.func(["."])
        assert "不允许" in result

    def test_reject_escape(self, git_repo):
        """5. git_stage(["../x"]) 拒绝越界。"""
        result = git_stage.func(["../x"])
        assert "超出项目范围" in result

    def test_reject_glob(self, git_repo):
        """拒绝通配符 *。"""
        result = git_stage.func(["*"])
        assert "不允许" in result

    def test_reject_shell_chars(self, git_repo):
        """拒绝 shell 注入。"""
        result = git_stage.func(["src && rm -rf"])
        assert "非法字符" in result

    def test_stage_single_file(self, git_repo):
        """6. git_stage(["file.txt"]) 成功暂存指定文件。"""
        f = git_repo / "file.txt"
        f.write_text("content", encoding="utf-8")
        result = git_stage.func(["file.txt"])
        assert "✅" in result
        assert "file.txt" in result
        assert "暂存区" in result

    def test_stage_dir_shows_files(self, git_repo):
        """7. git_stage(["dir"]) 成功后输出实际暂存文件列表。"""
        d = git_repo / "dir"
        d.mkdir()
        (d / "a.py").write_text("a", encoding="utf-8")
        (d / "b.py").write_text("b", encoding="utf-8")
        result = git_stage.func(["dir"])
        assert "✅" in result
        assert "dir/a.py" in result
        assert "dir/b.py" in result

    def test_stage_absolute_path(self, git_repo):
        """绝对路径在项目根内也应通过。"""
        f = git_repo / "abs.txt"
        f.write_text("abs", encoding="utf-8")
        result = git_stage.func([str(f)])
        assert "✅" in result
        assert "abs.txt" in result


# ── git_unstage 测试 ──────────────────────────────────

class TestGitUnstage:
    """8. git_unstage 只取消暂存，不改工作区。"""

    def test_unstage_preserves_workdir(self, git_repo):
        """8. 取消暂存后工作区内容不变。"""
        f = git_repo / "keep.txt"
        f.write_text("original", encoding="utf-8")
        git_stage.func(["keep.txt"])
        # 修改工作区文件
        f.write_text("modified", encoding="utf-8")
        # 暂存修改
        git_stage.func(["keep.txt"])
        # 取消暂存
        result = git_unstage.func(["keep.txt"])
        assert "✅" in result
        assert "工作区文件内容未被修改" in result
        # 工作区应仍是 modified
        assert f.read_text(encoding="utf-8") == "modified"

    def test_unstage_reject_empty(self, git_repo):
        result = git_unstage.func([])
        assert "不能为空" in result

    def test_unstage_reject_escape(self, git_repo):
        result = git_unstage.func(["../foo"])
        assert "超出项目范围" in result


# ── git_commit 测试 ──────────────────────────────────

class TestGitCommit:
    """9-12. git_commit 各种场景。"""

    def test_reject_empty_message(self, git_repo):
        """9. git_commit("") 拒绝空 message。"""
        result = git_commit.func("")
        assert "不能为空" in result

    def test_reject_whitespace_message(self, git_repo):
        """空白 message 拒绝。"""
        result = git_commit.func("  ")
        assert "不能为空" in result

    def test_reject_empty_staging(self, git_repo):
        """10. git_commit("msg") 在暂存区为空时拒绝。"""
        result = git_commit.func("init commit")
        assert "暂存区为空" in result

    def test_commit_success(self, git_repo):
        """11. git_commit("msg") 成功创建本地提交。"""
        f = git_repo / "hello.py"
        f.write_text("print('hello')", encoding="utf-8")
        git_stage.func(["hello.py"])
        result = git_commit.func("add hello.py")
        assert "✅ 提交成功" in result
        assert "add hello.py" in result
        assert "hello.py" in result
        assert "未执行 push" in result

    def test_commit_with_unstaged_files(self, git_repo):
        """12. 有未暂存文件时仍只提交暂存区，并提示未暂存文件。"""
        # 创建并暂存一个文件
        (git_repo / "a.txt").write_text("a", encoding="utf-8")
        git_stage.func(["a.txt"])
        # 再创建一个未暂存的文件
        (git_repo / "b.txt").write_text("b", encoding="utf-8")
        result = git_commit.func("commit a only")
        assert "✅ 提交成功" in result
        assert "b.txt" in result  # 提示 b.txt 未进入提交
        assert "不会进入本次提交" in result

    def test_commit_hash_in_output(self, git_repo):
        """提交后输出 commit hash。"""
        (git_repo / "f.txt").write_text("f", encoding="utf-8")
        git_stage.func(["f.txt"])
        result = git_commit.func("add f")
        # hash 应该是 7 字符短 hash
        import re
        assert re.search(r"提交成功: [0-9a-f]{7,}", result)


class TestGitWriteConfirmation:
    """Git 写工具必须经过执行器确认，不能只靠 prompt 约束模型。"""

    def test_rejected_stage_does_not_touch_index(self, git_repo):
        from unittest.mock import MagicMock
        from src import state
        from src.streaming import _execute_tool

        (git_repo / "blocked.txt").write_text("blocked", encoding="utf-8")
        ui = MagicMock()
        ui.confirm_command.return_value = (False, "")
        state.chat_history = []

        _execute_tool({
            "name": "git_stage",
            "args": {"paths": ["blocked.txt"]},
            "id": "stage-rejected",
        }, ui)

        ui.confirm_command.assert_called_once()
        status = subprocess.run(
            ["git", "status", "--short"], cwd=str(git_repo),
            capture_output=True, text=True, encoding="utf-8", check=True,
            stdin=subprocess.DEVNULL,
        ).stdout
        assert "?? blocked.txt" in status
        assert "A  blocked.txt" not in status

    def test_allowed_stage_runs_after_confirmation(self, git_repo):
        from unittest.mock import MagicMock
        from src import state
        from src.streaming import _execute_tool

        (git_repo / "allowed.txt").write_text("allowed", encoding="utf-8")
        ui = MagicMock()
        ui.confirm_command.return_value = (True, "")
        state.chat_history = []

        _execute_tool({
            "name": "git_stage",
            "args": {"paths": ["allowed.txt"]},
            "id": "stage-allowed",
        }, ui)

        ui.confirm_command.assert_called_once()
        status = subprocess.run(
            ["git", "status", "--short"], cwd=str(git_repo),
            capture_output=True, text=True, encoding="utf-8", check=True,
            stdin=subprocess.DEVNULL,
        ).stdout
        assert "A  allowed.txt" in status

    def test_commit_confirmation_lists_all_staged_files(self, git_repo):
        (git_repo / "user.txt").write_text("user change", encoding="utf-8")
        subprocess.run(
            ["git", "add", "--", "user.txt"], cwd=str(git_repo),
            capture_output=True, text=True, encoding="utf-8", check=True,
            stdin=subprocess.DEVNULL,
        )

        text = build_git_write_confirmation(
            "git_commit", {"message": "reviewed commit"},
        )

        assert "reviewed commit" in text
        assert "user.txt" in text
        assert "当前暂存区的全部内容" in text


# ── 路径安全辅助测试 ──────────────────────────────────

class TestPathSafety:
    """额外的路径安全测试。"""

    def test_stage_rejects_nonexistent_path(self, git_repo):
        """不存在的路径也应拒绝（git add 本身会报错）。"""
        result = git_stage.func(["nonexistent.txt"])
        # git add 对不存在文件会返回错误
        assert "失败" in result or "出错" in result or "error" in result.lower() or "did not match" in result.lower()

    def test_validate_paths_rejects_non_list(self, git_repo):
        """paths 参数类型错误。"""
        result = git_stage.func("not_a_list")  # type: ignore
        assert "必须是字符串列表" in result


# ── 任务面板"改动的文件"用的只读查询 ─────────────────────────

class TestPanelDiffHelpers:
    """diff_numstat / file_diff_text：只读、不记"已审阅"，说不出的不硬说。"""

    def test_counts_modified_and_new_files(self, git_repo):
        from src.tools_git import diff_numstat
        (git_repo / "README.md").write_text("init\nsecond line\n", encoding="utf-8")
        (git_repo / "new.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
        stats = diff_numstat(str(git_repo), ["README.md", "new.py", "untouched.py"])
        assert stats["README.md"][2] is False and stats["README.md"][0] >= 1
        assert stats["new.py"] == (3, 0, True), "git 还没跟踪的新文件：按现有行数算增"
        assert "untouched.py" not in stats, "没有差异的不编数字"

    def test_dotfile_paths_are_not_mangled(self, git_repo):
        from src.tools_git import diff_numstat
        (git_repo / ".editorconfig").write_text("root = true\n", encoding="utf-8")
        assert diff_numstat(str(git_repo), [".editorconfig"]) == {".editorconfig": (1, 0, True)}

    def test_not_a_repo_says_nothing(self, tmp_path):
        from src.tools_git import diff_numstat, file_diff_text
        plain = tmp_path / "plain"
        plain.mkdir()
        assert diff_numstat(str(plain), ["a.py"]) is None
        assert "不是 git 仓库" in file_diff_text(str(plain), "a.py")

    def test_file_diff_text_cases(self, git_repo):
        from src.tools_git import file_diff_text
        (git_repo / "README.md").write_text("changed\n", encoding="utf-8")
        assert file_diff_text(str(git_repo), "README.md").startswith("diff --git")
        (git_repo / "new.py").write_text("print(1)\n", encoding="utf-8")
        assert file_diff_text(str(git_repo), "new.py").startswith("新文件")
        subprocess.run(["git", "checkout", "--", "README.md"], cwd=str(git_repo), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        assert "没有差异" in file_diff_text(str(git_repo), "README.md")

    def test_viewing_does_not_mark_the_diff_reviewed(self, git_repo):
        """用户在界面上看一眼，不能替模型解除"审阅 diff"的验证义务。"""
        from src import session as _session
        from src.tools_git import diff_numstat, file_diff_text
        v = _session.get_active().verification
        v["diff_reviewed"] = False
        (git_repo / "README.md").write_text("changed\n", encoding="utf-8")
        diff_numstat(str(git_repo), ["README.md"])
        file_diff_text(str(git_repo), "README.md")
        assert v["diff_reviewed"] is False


# ── git_show：看一个提交、两个版本之间、某个版本里的文件（只读）──────────────────

def _git(cwd, *args):
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def history(project_dir):
    """main 上两个提交，feature 分支上再多一个。"""
    _git(project_dir, "init", "-q", "-b", "main")
    _git(project_dir, "config", "user.email", "t@example.com")
    _git(project_dir, "config", "user.name", "测试")
    (project_dir / "a.py").write_text("x = 1\n", encoding="utf-8")
    (project_dir / "说明.md").write_text("第一版\n", encoding="utf-8")
    _git(project_dir, "add", "-A")
    _git(project_dir, "commit", "-q", "-m", "第一个提交")
    (project_dir / "a.py").write_text("x = 2\n", encoding="utf-8")
    _git(project_dir, "commit", "-q", "-am", "把 x 改成 2\n\n因为 1 不够")
    _git(project_dir, "switch", "-q", "-c", "feature")
    (project_dir / "b.py").write_text("y = 3\n", encoding="utf-8")
    (project_dir / "说明.md").write_text("第二版\n", encoding="utf-8")
    _git(project_dir, "add", "-A")
    _git(project_dir, "commit", "-q", "-m", "加上 b")
    return project_dir


class TestGitShow:
    def test_registered_as_read_only(self):
        from src.run_records import SIDE_EFFECT_FREE_TOOLS
        from src.streaming import PARALLEL_SAFE_TOOLS, PLAN_MODE_READONLY_TOOLS
        from src.tools_explore import EXPLORE_TOOL_NAMES
        assert "git_show" in {t.name for t in ALL_TOOLS} and "git_show" in TOOL_DISPLAY_NAMES
        assert all("git_show" in names for names in (SIDE_EFFECT_FREE_TOOLS, PARALLEL_SAFE_TOOLS, PLAN_MODE_READONLY_TOOLS, EXPLORE_TOOL_NAMES))

    def test_one_commit(self, history):
        out = git_show.func("main")
        assert "把 x 改成 2" in out and "因为 1 不够" in out and "测试" in out          # 说明、正文、作者
        assert "-x = 1" in out and "+x = 2" in out and "a.py | 2 +-" in out            # 改了什么、改动量
        assert "b.py" not in out
        assert "第一个提交" in git_show.func("main~1") and "+x = 1" in git_show.func("main~1")
        assert "-x = 1" in git_show.func(_git(history, "rev-parse", "--short", "main"))

    def test_between_two_versions(self, history):
        out = git_show.func("main...HEAD")
        assert "+y = 3" in out and "-第一版" in out and "+第二版" in out and "x = 2" not in out and "2 files changed" in out
        assert "+y = 3" in git_show.func("main..feature") and "-y = 3" in git_show.func("feature..main")
        assert git_show.func("main..main") == "这两个版本之间没有差别。"
        only = git_show.func("main..HEAD", path="b.py")
        assert "+y = 3" in only and "第二版" not in only

    def test_a_file_as_it_was(self, history):
        assert git_show.func("main~1:a.py").strip() == "x = 1" and git_show.func("HEAD:说明.md").strip() == "第二版"
        assert "path 留空" in git_show.func("HEAD:a.py", path="a.py")
        assert "那个版本里没有「没有这个.py」这个文件" in git_show.func("main:没有这个.py")

    def test_long_output_is_cut_and_says_so(self, history):
        (history / "big.txt").write_text("\n".join(f"第 {i} 行" for i in range(5000)), encoding="utf-8")
        _git(history, "add", "-A")
        _git(history, "commit", "-q", "-m", "大文件")
        out = git_show.func("HEAD", max_chars=1500)
        assert "只给了前 1500 字" in out and "big.txt" in out and len(out) < 1800
        assert "只给了前 60000 字" not in git_show.func("HEAD", max_chars=10**9)[:100] and len(git_show.func("HEAD", max_chars=10**9)) <= 60200

    @pytest.mark.parametrize("rev", ["", "   ", "--output=evil.txt", "-p", "HEAD --output=evil.txt", "HEAD\n--output=evil.txt", "a" * 300, "..", ".", "...", "--output=evil.txt:a.py"])
    def test_what_is_not_a_revision_never_reaches_git(self, history, rev, monkeypatch):
        """以 - 开头的会被 git 当成选项（--output 能写文件）：到不了 git，项目里也不会多出文件。"""
        from src import tools_git
        for start in ("git", "popen", "run"):                # 哪条起法都不行：换过一次起法，原来只拦一条的就空了
            monkeypatch.setattr(tools_git.win_rights, start, lambda *a, **k: pytest.fail("不该起 git"))
        before = sorted(os.listdir(history))
        assert git_show.func(rev).startswith("失败：")
        assert sorted(os.listdir(history)) == before

    def test_unknown_revision_and_outside_paths(self, history, tmp_path_factory):
        assert "找不到「没有这个分支」" in git_show.func("没有这个分支")
        assert "不允许" in git_show.func("HEAD", path="../")
        elsewhere = tmp_path_factory.mktemp("不是仓库")
        from src import session as _session, state
        state.current_project = _session.get_active().project = str(elsewhere)
        assert git_show.func("HEAD") == "当前项目不是 git 仓库。"

    def test_it_does_not_run_programs_named_in_the_repo_config(self, history):
        """仓库配置里的外部 diff 程序、textconv 不跑：这个工具不问就执行。靶子是临时目录里的一个记号文件。"""
        mark = history / "跑过了.txt"
        tool = history / "ext.cmd"
        tool.write_text(f'@echo ran> "{mark}"\r\n', encoding="gbk")
        _git(history, "config", "diff.external", str(tool).replace("\\", "/"))
        _git(history, "config", "diff.x.textconv", str(tool).replace("\\", "/"))
        (history / ".gitattributes").write_text("*.py diff=x\n", encoding="utf-8")
        assert "+y = 3" in git_show.func("main..HEAD") and "+y = 3" in git_show.func("HEAD")
        assert not mark.exists()


# ── git_show：独立评审（2026-12-27）真跑出来的几条 ──

@pytest.fixture
def nested(tmp_path, monkeypatch):
    """项目是仓库里的一个子目录；仓库根下有同名文件，项目外还有一个不该读到的。"""
    from src import session as _session, state
    repo, proj = tmp_path / "repo", tmp_path / "repo" / "proj"
    (proj / "src").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "secret").mkdir()
    (proj / "src" / "a.py").write_text("inside = 1\n", encoding="utf-8")
    (proj / "带 空格.md").write_text("有空格的也看得了\n", encoding="utf-8")
    (proj / "老文件.txt").write_bytes("中文老文件\r\n".encode("gbk"))
    (proj / "pic.bin").write_bytes(b"\x89PNG\x00\x01\x02" * 50)
    (repo / "src" / "a.py").write_text("REPO_ROOT_FILE = 1\n", encoding="utf-8")
    (repo / "secret" / "outside.txt").write_text("TOP-SECRET\n", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "测试")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c1")
    (repo / "secret" / "outside.txt").write_text("TOP-SECRET-2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "只动了项目外面")
    monkeypatch.setattr(state, "current_project", str(proj))
    _session.get_active().project = str(proj)
    return proj


class TestGitShowAfterReview:
    def test_a_file_in_a_version_is_looked_up_from_the_project_not_the_repository(self, nested):
        assert git_show.func("HEAD:src/a.py").strip() == "inside = 1", "不是仓库根下那个同名文件"
        assert git_show.func("HEAD~1:带 空格.md").strip() == "有空格的也看得了"
        assert "中文老文件" in git_show.func("HEAD:老文件.txt") and git_show.func("HEAD:pic.bin") == "「HEAD:pic.bin」是二进制文件，不显示内容。"
        for rev in ("HEAD:../secret/outside.txt", "HEAD:../src/a.py", "HEAD:..", f"HEAD:{nested.parent / 'secret' / 'outside.txt'}"):
            out = git_show.func(rev)
            assert "TOP-SECRET" not in out and "REPO_ROOT_FILE" not in out and ("不允许" in out or "找不到" in out), rev
        assert "TOP-SECRET" not in git_show.func("HEAD:secret/outside.txt") and "src/" in git_show.func("HEAD:") and "secret" not in git_show.func("HEAD:")

    def test_changes_outside_the_project_are_not_called_no_difference(self, nested):
        assert git_show.func("HEAD~1..HEAD") == "这两个版本之间没有差别（只看这个项目目录里的，仓库别处的改动不算）。"
        assert "TOP-SECRET" not in git_show.func("HEAD") and "只动了项目外面" in git_show.func("HEAD")
        assert git_show.func("HEAD", path="src/a.py") == "这个提交没有动「src/a.py」（只看这个项目目录里的，仓库别处的改动不算）。"

    def test_a_path_is_never_taken_for_a_revision(self, history):
        """rev 写成文件名：以前被当成「HEAD + 这个路径」，看到的是工作区里没提交的改动。"""
        (history / "a.py").write_text("x = 999  # 还没提交\n", encoding="utf-8")
        for rev in ("a.py", "./a.py", "sub/../a.py"):
            out = git_show.func(rev)
            assert "999" not in out and "找不到" in out, rev
        assert git_show.func("HEAD", path="a.py") == "这个提交没有动「a.py」。" and "+x = 2" in git_show.func("main", path="a.py")

    def test_what_git_is_told(self, history, monkeypatch):
        """不验签名、不跑外部 diff 和 textconv、子模块只给一行、不为缺的对象去连远端；rev 前面隔着 --end-of-options，后面总跟一个 --。"""
        from src import tools_git
        seen, real = [], tools_git.win_rights.popen
        monkeypatch.setattr(tools_git.win_rights, "popen", lambda cmd, **k: seen.append((list(cmd), dict(k.get("env") or {}))) or real(cmd, **k))
        head, main = _git(history, "rev-parse", "HEAD"), _git(history, "rev-parse", "main")
        for rev, path in (("HEAD", ""), ("main..HEAD", ""), ("HEAD:a.py", ""), ("HEAD", "a.py"), ("main...HEAD", "")):
            git_show.func(rev, path=path)
        # 除了「项目在仓库的哪个子目录」那一句查询（不读任何对象），别的都是带着全套防护起的
        plain = [cmd for cmd, _env in seen if "log.showSignature=false" not in cmd]
        assert all(cmd[-2:] == ["rev-parse", "--show-prefix"] for cmd in plain), plain
        seen = [(cmd, env) for cmd, env in seen if "log.showSignature=false" in cmd]
        assert all(env.get("GIT_NO_LAZY_FETCH") == "1" and env.get("GIT_TERMINAL_PROMPT") == "0" for _cmd, env in seen), "问版本号的那几条也不许去连远端"
        for cmd, _env in seen:                               # 每一条都不验签名、不问 fsmonitor
            assert cmd[cmd.index("log.showSignature=false") - 1] == "-c" and cmd[cmd.index("core.fsmonitor=false") - 1] == "-c", cmd
        import re
        last = [cmd for cmd, _env in seen if not {"rev-parse", "merge-base", "ls-tree"} & set(cmd)]
        assert len(last) == 5 and len(seen) > 5
        for cmd, _env in seen:                               # 中间那几条：剥到提交的只拿 hash；找文件的是「hash -- ./项目里的路径」，照字面
            if "ls-tree" in cmd:
                assert cmd[cmd.index("ls-tree") + 1:] == ["-z", head, "--", ":(literal)./a.py"], cmd
            # 路径是一个一个标成「照字面」的，不给整条命令加 --literal-pathspecs（那会变成环境变量传给钩子）
            assert "--literal-pathspecs" not in cmd and "--no-optional-locks" in cmd, cmd
            if "rev-parse" in cmd and "--verify" not in cmd:
                assert all(re.fullmatch(r"[0-9a-f]{40}\^\{commit\}", a) for a in cmd[cmd.index("rev-parse") + 1:]), cmd
        file_at_head = _git(history, "rev-parse", "HEAD:a.py")
        # 交给 show / diff 的一律是 hash（文件也是它那个对象的 hash），后面总跟一个 --：模型写的字一个都到不了这里
        for cmd, (revs, path) in zip(last, (([head], ""), ([main, head], ""), ([file_at_head], ""), ([head], "a.py"), ([main, head], ""))):
            at = cmd.index("--end-of-options")
            assert cmd[at + 1:at + 1 + len(revs)] == revs and cmd[at + 1 + len(revs)] == "--" and cmd[at + 2 + len(revs):] == ([tools_git._look(path)] if path else []), cmd      # 照字面；Windows 上不分大小写
            assert {"--no-ext-diff", "--no-textconv", "--submodule=short"} <= set(cmd[:at])
        for cmd, _env in seen:
            if "rev-parse" in cmd and "--verify" in cmd:
                assert cmd[cmd.index("--verify") + 1] == "--end-of-options", cmd

    def test_output_is_read_only_as_far_as_needed_and_the_program_is_ended(self, tmp_path):
        """提交里有个几百兆的文本文件时不能全读进内存再截：读够了就把那棵进程树结束掉。"""
        import sys
        import time

        from src import tools_git
        from src.win_job import alive
        note = tmp_path / "pid.txt"
        code = f"import os, sys; open({str(note)!r}, 'w').write(str(os.getpid()))\nwhile True: sys.stdout.write('x' * 65536)"
        start = time.monotonic()
        raw, whole, exit_code, _err, late = tools_git._git_capture([sys.executable, "-c", code], str(tmp_path), 100_000, 30)
        assert len(raw) == 100_000 and not whole and exit_code is None and not late and time.monotonic() - start < 15
        assert not alive(int(note.read_text()))

    def test_the_time_limit_holds_even_when_something_else_keeps_the_pipe(self, tmp_path):
        """git 起的别的程序占着输出管道时，以前要等它自己退（实测 40 秒），说好的是 15 秒。"""
        import sys
        import time

        from src import tools_git
        from src.win_job import alive
        note = tmp_path / "pids.txt"
        child = "import time; time.sleep(120)"
        code = (f"import os, subprocess, sys, time\np = subprocess.Popen([sys.executable, '-c', {child!r}])\n"
                f"open({str(note)!r}, 'w').write(f'{{os.getpid()}} {{p.pid}}')\ntime.sleep(120)")
        start = time.monotonic()
        raw, whole, exit_code, _err, late = tools_git._git_capture([sys.executable, "-c", code], str(tmp_path), 1000, 2.0)
        assert late and exit_code is None and time.monotonic() - start < 12
        time.sleep(0.5)
        assert not any(alive(int(pid)) for pid in note.read_text().split()), "那一棵都结束了"

    def test_output_cut_short_by_the_time_limit_says_so(self, history, monkeypatch):
        """到时间被结束时读到的只是前面一截：要说出来，不能当成全部。"""
        from src import tools_git
        real = tools_git._git_capture

        def slow(partial):
            return lambda cmd, cwd, most, seconds: real(cmd, cwd, most, seconds) if "rev-parse" in cmd else (partial, False, None, "", True)
        monkeypatch.setattr(tools_git, "_git_capture", slow(b"abc1234 t 2026-12-27\nfirst part only\ndiff --git a/a.py b/a.py\n"))
        out = git_show.func("HEAD")
        assert "first part only" in out and "15 秒到了，后面的没读完" in out
        monkeypatch.setattr(tools_git, "_git_capture", slow(b""))
        assert git_show.func("HEAD") == "git 执行超时（15s），范围可能太大，用 path 限定一下。"


class TestGitShowAfterSecondReview:
    """只审修复的那一轮（2026-12-27）真跑出来的：有四条是上一轮修复自己带出来的。"""

    def test_a_path_outside_the_repository_is_not_compared_as_a_file(self, tmp_path, monkeypatch):
        """rev 后面总跟的 `--`：rev 是仓库外的路径时，git 改成拿两个文件直接比（--no-index），把 `--` 当成另一个文件名——
        项目里正好有个叫 `--` 的文件，就读到项目外面了。现在交过去的是 hash，写成路径的认不出来。"""
        from src import session as _session, state
        proj, away = tmp_path / "proj", tmp_path / "elsewhere"
        proj.mkdir()
        away.mkdir()
        (away / "big.txt").write_text("".join(f"TOP-SECRET line {i}: password{i}=hunter{i}\n" for i in range(400)), encoding="utf-8")
        (proj / "--").write_text("x\n", encoding="utf-8")
        (proj / "a.py").write_text("x = 1\n", encoding="utf-8")
        _git(proj, "init", "-q", "-b", "main")
        _git(proj, "config", "user.email", "t@example.com")
        _git(proj, "config", "user.name", "测试")
        _git(proj, "add", "-A")
        _git(proj, "commit", "-q", "-m", "c1")
        monkeypatch.setattr(state, "current_project", str(proj))
        _session.get_active().project = str(proj)
        for rev in ("../elsewhere/big.txt", str(away / "big.txt").replace("\\", "/"), "../elsewhere/big.txt..HEAD", "HEAD..../elsewhere/big.txt"):
            out = git_show.func(rev, max_chars=1000)
            assert "TOP-SECRET" not in out and "hunter" not in out and ("找不到" in out or out.startswith("失败：")), (rev, out[:200])

    def test_a_flood_of_error_output_does_not_block(self, tmp_path):
        """错误输出只读一次 2 万字就不读了的话，写满管道 git 就卡在写上，一直卡到 15 秒。"""
        import sys
        import time

        from src import tools_git
        code = "import sys\nsys.stderr.write('warning: bad attribute\\n' * 20000)\nsys.stderr.flush()\nsys.stdout.write('real output')"
        start = time.monotonic()
        raw, whole, exit_code, err, late = tools_git._git_capture([sys.executable, "-c", code], str(tmp_path), 10_000, 30)
        assert (raw, whole, exit_code, late) == (b"real output", True, 0, False) and time.monotonic() - start < 10
        assert err.startswith("warning: bad attribute") and len(err) <= 20000

    def test_enough_was_read_so_the_program_is_ended_even_if_it_would_not_stop_by_itself(self, tmp_path):
        """读够了就结束它：这个替身管道关了也不退（上一轮的替身管道一关自己就退了，证明不了是我们结束的）。"""
        import sys
        import time

        from src import tools_git
        from src.win_job import alive
        note = tmp_path / "pid.txt"
        code = (f"import os, sys, time\nopen({str(note)!r}, 'w').write(str(os.getpid()))\n"
                "try:\n    while True: sys.stdout.write('x' * 65536)\nexcept Exception: pass\ntime.sleep(120)")
        raw, whole, exit_code, _err, late = tools_git._git_capture([sys.executable, "-c", code], str(tmp_path), 50_000, 30)
        assert len(raw) == 50_000 and not whole and exit_code is None and not late
        time.sleep(0.5)
        assert not alive(int(note.read_text()))

    def test_what_it_started_is_ended_too_when_it_left_first(self, tmp_path):
        """它自己先退了、它起的程序还占着输出管道：照父子关系找不到那个程序了，也要结束掉，不能一直等。"""
        import sys
        import time

        from src import tools_git
        from src.win_job import alive
        note = tmp_path / "pid.txt"
        child = f"import os, time; open({str(note)!r}, 'w').write(str(os.getpid())); time.sleep(120)"
        code = f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {child!r}])\ntime.sleep(1.5)\nprint('parent done')"
        start = time.monotonic()
        raw, whole, exit_code, _err, late = tools_git._git_capture([sys.executable, "-c", code], str(tmp_path), 1000, 4.0)
        assert late and not whole and exit_code is None and time.monotonic() - start < 12
        time.sleep(0.5)
        assert not alive(int(note.read_text()))

    def test_part_of_the_output_and_then_the_time_is_up(self, tmp_path):
        import sys

        from src import tools_git
        code = "import sys, time\nsys.stdout.write('first part'); sys.stdout.flush(); time.sleep(60)"
        raw, whole, exit_code, _err, late = tools_git._git_capture([sys.executable, "-c", code], str(tmp_path), 1000, 2.0)
        assert raw == b"" or raw == b"first part"            # 还卡在读上的那一下拿不到已经来的字；要紧的是不能说成全部
        assert late and not whole and exit_code is None

    def test_a_big_old_chinese_file_cut_in_the_middle_of_a_character(self, history):
        """GBK 的文件比读的上限大、截断点落在半个汉字上：以前整篇认不出来，全是 �。"""
        for lead in ("", "x"):
            (history / "old.txt").write_bytes((lead + "这是一个老的中文说明文件，没有用 UTF-8。\r\n" * 2000).encode("gbk"))
            _git(history, "add", "-A")
            _git(history, "commit", "-q", "-m", f"老文件{lead}")
            out = git_show.func("HEAD:old.txt", max_chars=1000)
            assert "这是一个老的中文说明文件" in out and "\ufffd" not in out and "只给了前 1000 字" in out, lead

    def test_other_ways_to_name_a_version_still_work(self, history):
        assert "加上 b" in git_show.func(":/加上")                          # 按提交说明找
        assert "+y = 3" in git_show.func("feature")
        # 一棵树不是版本（项目是仓库的子目录时，HEAD^{tree} 列的是仓库根）；列项目根写「HEAD:」
        assert git_show.func("HEAD^{tree}").startswith("失败：") and "b.py" in git_show.func("HEAD:")
        (history / "a.py").write_text("x = 5  # 暂存了\n", encoding="utf-8")
        _git(history, "add", "a.py")
        assert git_show.func(":a.py").strip() == "x = 5  # 暂存了"           # 暂存区里的那份
        assert "没有「没有.py」这个文件" in git_show.func("HEAD:没有.py") and "找不到「没有这个版本:a.py」" in git_show.func("没有这个版本:a.py")
        assert git_show.func("main...main") == "这两个版本之间没有差别。" and "+y = 3" in git_show.func("main...")

    def test_a_file_that_only_changed_its_case_is_found_under_its_old_name(self, history):
        (history / "Docs").mkdir()
        (history / "Docs" / "Guide.md").write_text("old name\n", encoding="utf-8")
        _git(history, "add", "-A")
        _git(history, "commit", "-q", "-m", "docs")
        _git(history, "mv", "Docs", "docs-tmp")
        _git(history, "mv", "docs-tmp", "docs")
        _git(history, "mv", "docs/Guide.md", "docs/guide.md")
        _git(history, "commit", "-q", "-m", "只改了大小写")
        assert git_show.func("HEAD~1:Docs/Guide.md").strip() == "old name" and git_show.func("HEAD:docs/guide.md").strip() == "old name"

    def test_a_partial_clone_says_what_it_is(self, history, tmp_path, monkeypatch):
        """部分克隆（--filter=blob:none）里要看的内容没取到本机，这个工具又不许自己联网：说清楚，别说成「没有这个文件」。"""
        from src import session as _session, state
        _git(history, "config", "uploadpack.allowfilter", "true")
        clone = tmp_path / "clone"
        done = subprocess.run(["git", "-c", "protocol.file.allow=always", "clone", "-q", "--filter=blob:none", "--no-checkout", history.as_uri(), str(clone)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        if done.returncode != 0 or "promisor" not in _git(clone, "config", "--list"):
            pytest.skip("这台机器上的 git 造不出部分克隆")
        monkeypatch.setattr(state, "current_project", str(clone))
        _session.get_active().project = str(clone)
        for rev in ("HEAD", "HEAD~1..HEAD", "HEAD~1:a.py"):
            out = git_show.func(rev)
            assert "部分克隆" in out and "run_command" in out and "没有「a.py」这个文件" not in out, (rev, out[:200])
        assert "加上 b" in git_log.func("")                                  # 提交本身在，历史照样看得了


class TestGitShowAfterThirdReview:
    """第三轮（只审第二轮的修复，2026-12-27）真跑出来的。最重的一条前两轮都没查到。"""

    @pytest.mark.parametrize("rev", ["HEAD:src/a.py..HEAD~1", "HEAD:..HEAD", "HEAD:src/a.py..", ":src/a.py..HEAD", "HEAD:src/a.py..:/c1", "HEAD:src/a.py...main", "HEAD~1:src/a.py..HEAD:src/a.py"])
    def test_a_range_hidden_in_the_file_part_shows_nothing_from_outside(self, nested, rev):
        """「版本:文件」的文件那半截里写范围：以前原样拼给 git show，被拆成「整段历史带补丁」，项目外的文件也在里面。"""
        out = git_show.func(rev, max_chars=60000)
        assert "TOP-SECRET" not in out and "REPO_ROOT_FILE" not in out and "secret/outside" not in out and "diff --git" not in out, out[:300]
        # 名字里带 .. 的文件是有的（[...slug]），所以先去认；认不出才告诉模型比两个版本该怎么写。
        # 「a.py..」在 Windows 上就是 a.py（系统自己去掉末尾的点），给的是项目里这个文件
        assert "path" in out or out.strip() == "inside = 1", out[:300]

    def test_what_show_gets_for_a_file_is_the_hash_of_that_file(self, nested, monkeypatch):
        from src import tools_git
        seen, real = [], tools_git.win_rights.popen
        monkeypatch.setattr(tools_git.win_rights, "popen", lambda cmd, **k: seen.append(list(cmd)) or real(cmd, **k))
        assert git_show.func("HEAD:src/a.py").strip() == "inside = 1"
        [show] = [cmd for cmd in seen if "show" in cmd]
        import re
        assert re.fullmatch(r"[0-9a-f]{40}", show[show.index("--end-of-options") + 1]) and show[-1] == "--"

    def test_a_file_name_in_another_case_is_still_found(self, nested):
        """Windows 上别的工具都不分大小写；照模型写的找不到，再照磁盘上的名字找一次。"""
        assert git_show.func("HEAD:SRC/A.PY").strip() == "inside = 1" and git_show.func("HEAD:Src\\a.py").strip() == "inside = 1"
        assert "没有「没有.py」这个文件" in git_show.func("HEAD:没有.py")

    def test_a_submodule_or_an_odd_file_name_is_not_called_a_partial_clone(self, history):
        """是不是部分克隆看仓库配置，不看报错里有没有 promisor 这个词；子模块在上层只是一个提交号。"""
        assert "没有「docs/promisor-remote.md」这个文件" in git_show.func("HEAD:docs/promisor-remote.md")
        _git(history, "update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",vendor/lib")
        _git(history, "commit", "-q", "-m", "加一个子模块的记号")
        out = git_show.func("HEAD:vendor/lib")
        assert "部分克隆" not in out and "子模块" in out

    def test_other_failures_are_not_called_no_such_version(self, history, monkeypatch):
        """仓库配置坏了、归属不对：以前一律说成「找不到这个版本」，git_log 却照实报错。"""
        from src import tools_git
        with open(history / ".git" / "config", "a", encoding="utf-8") as f:
            f.write("\n[这不是合法的一节\n")
        out = git_show.func("HEAD")
        assert out.startswith("git 执行出错") and "找不到" not in out
        real = tools_git._git_capture
        _git_fix = (history / ".git" / "config").read_text(encoding="utf-8").replace("\n[这不是合法的一节\n", "")
        (history / ".git" / "config").write_text(_git_fix, encoding="utf-8")
        monkeypatch.setattr(tools_git, "_git_capture", lambda cmd, *a, **k: (b"", True, 128, "fatal: bad object deadbeef", False) if "merge-base" in cmd else real(cmd, *a, **k))
        out = git_show.func("main...HEAD")
        assert out.startswith("git 执行出错") and "没有共同的祖先" not in out
        monkeypatch.setattr(tools_git, "_git_capture", lambda cmd, *a, **k: (b"", True, 1, "", False) if "merge-base" in cmd else real(cmd, *a, **k))
        assert "没有共同的祖先" in git_show.func("main...HEAD")

    def test_the_staged_copy_does_not_start_the_file_watcher_named_in_the_config(self, history):
        """`:文件` 看暂存区那份要读索引；索引里记过 fsmonitor 时 git 会去起 core.fsmonitor 配的程序。靶子是临时目录里的记号文件。"""
        mark, hook = history / "跑过了.txt", history / "fsm.cmd"
        hook.write_text(f'@echo ran>> "{mark}"\r\n', encoding="gbk")
        _git(history, "config", "core.fsmonitor", str(hook).replace("\\", "/"))
        subprocess.run(["git", "update-index", "--fsmonitor"], cwd=history, capture_output=True, stdin=subprocess.DEVNULL)
        subprocess.run(["git", "status"], cwd=history, capture_output=True, stdin=subprocess.DEVNULL)
        if not mark.exists():
            pytest.skip("这台机器上的 git 没去起 fsmonitor 配的程序，靶子不成立")
        before = mark.read_text(encoding="gbk", errors="replace").count("ran")
        assert git_show.func(":a.py").strip() == "x = 2" and "+x = 2" in git_show.func("main")
        assert mark.read_text(encoding="gbk", errors="replace").count("ran") == before

    def test_several_git_calls_share_one_time_limit(self, history, monkeypatch):
        from src import tools_git
        given, real = [], tools_git._git_capture
        monkeypatch.setattr(tools_git, "_git_capture", lambda cmd, cwd, most, seconds: given.append(seconds) or real(cmd, cwd, most, seconds))
        git_show.func("main...HEAD")
        assert len(given) >= 4 and all(s <= tools_git._SHOW_TIMEOUT_S for s in given) and given == sorted(given, reverse=True), given

    def test_what_a_program_starts_right_away_is_in_the_group_even_when_we_are_busy(self, tmp_path):
        """进程是挂起着起、放进作业以后才放行的：它一上来就起别的程序、自己马上退，那个程序也在作业里。
        先起再放的话，别的线程占着解释器时来不及放进去（实测 0/6），留下的程序占着管道，限时守不住。"""
        import sys
        import threading
        import time

        from src import tools_git
        from src.win_job import alive
        note = tmp_path / "pid.txt"
        child = f"import os, time; open({str(note)!r}, 'w').write(str(os.getpid())); time.sleep(120)"
        code = f"import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', {child!r}])"
        busy = threading.Event()
        spinners = [threading.Thread(target=lambda: [sum(range(2000)) for _ in iter(busy.is_set, True)], daemon=True) for _ in range(3)]
        for t in spinners:
            t.start()
        try:
            start = time.monotonic()
            raw, whole, exit_code, _err, late = tools_git._git_capture([sys.executable, "-c", code], str(tmp_path), 1000, 3.0)
            took = time.monotonic() - start
        finally:
            busy.set()
        assert late and not whole and took < 12, took
        for _ in range(40):
            if note.exists() and note.read_text().strip():
                break
            time.sleep(0.1)
        time.sleep(0.5)
        assert not alive(int(note.read_text())), "它起的那个也结束了"


# ── git_show：第四轮评审（只审第三轮的修复，2026-12-27）真跑出来的 ──

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


@pytest.fixture
def twin(nested):
    """仓库别处有个文件夹（legacy），里面也有一个和项目同名的子目录：legacy/proj/。"""
    repo = nested.parent
    (repo / "legacy" / "proj").mkdir(parents=True)
    (repo / "legacy" / "proj" / "credentials.env").write_text("TOP-SECRET-TWIN\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "legacy")
    return nested


class TestGitShowAfterFourthReview:
    """最重的一条是第三轮的修复自己带进来的：范围的两头从「必须是提交」放成了「认得出就行」。"""

    @pytest.mark.parametrize("rev", ["HEAD..HEAD:legacy", "HEAD~1..HEAD:legacy", "HEAD...HEAD:legacy", EMPTY_TREE + "..HEAD:legacy",
                                     "HEAD..HEAD^{tree}", "HEAD^{tree}..HEAD", "HEAD^{tree}", EMPTY_TREE + "..HEAD^{tree}"])
    def test_a_version_has_to_be_a_commit(self, twin, rev):
        """范围的一头写成一棵树：--relative 只按「proj/」这个名字筛，legacy 那棵树里 proj/ 下面的文件就当成项目里的给出来了。"""
        out = git_show.func(rev, max_chars=60000)
        assert "TOP-SECRET" not in out and "credentials" not in out and "outside.txt" not in out and "diff --git" not in out, out[:300]
        assert out.startswith(("失败：", "找不到")), out[:200]         # 写的就是一串 hash 的，只说找不到（见第六轮：不告诉它仓库里有没有这个对象）

    def test_an_object_that_is_not_a_commit_is_not_shown_by_its_hash(self, twin):
        """直接给一个文件、一棵树的 hash（别的输出里的 index abc..def 就有）：以前照样给内容，项目外的也给。"""
        repo = twin.parent
        blob, tree = _git(repo, "rev-parse", "HEAD:legacy/proj/credentials.env"), _git(repo, "rev-parse", "HEAD:legacy")
        for rev in (blob, blob[:8], tree, f"{EMPTY_TREE}..{tree}", f"{tree}:proj/credentials.env", f"{tree}:credentials.env"):
            out = git_show.func(rev, max_chars=60000)
            assert "TOP-SECRET" not in out and "credentials.env |" not in out and "diff --git" not in out, (rev, out[:300])
            assert out.startswith("找不到"), (rev, out[:200])
        assert "不是一个提交" in git_show.func("HEAD^{tree}"), "不是写的 hash 的，照样告诉它该怎么写"
        assert "inside = 1" in git_show.func("HEAD:src/a.py"), "正常的还看得了"

    def test_a_range_end_written_as_a_file_is_refused_without_asking_git(self, twin, monkeypatch):
        """「版本:路径」当范围的一头：路径是从仓库根算的，去认它就等于告诉模型项目外面有没有这个文件。"""
        from src import tools_git
        monkeypatch.setattr(tools_git, "_git_capture", lambda *a, **k: pytest.fail("不该去问 git"))
        for rev in ("HEAD~1..HEAD:secret/outside.txt", "HEAD~1..HEAD:secret/没有这个.txt", "main...HEAD:secret/outside.txt", "HEAD~1:src/a.py..HEAD:src/a.py"):
            assert git_show.func(rev).startswith("失败："), rev

    def test_a_tag_with_a_message_is_still_a_version(self, history):
        _git(history, "tag", "-a", "v1", "-m", "第一版", "main")
        out = git_show.func("v1")
        assert "把 x 改成 2" in out and "+x = 2" in out
        assert "+y = 3" in git_show.func("v1..HEAD") and "+y = 3" in git_show.func("v1...HEAD")
        assert git_show.func("v1:a.py").strip() == "x = 2"

    def test_a_submodule_entry_is_not_shown_as_the_commit_it_points_at(self, nested):
        """项目里一条子模块的记号，指着的提交正好在本仓库里：「版本:那个路径」换出来的是一个提交，交给 show 就是它的整个补丁，
        不分项目内外。指着别处的提交（平常的子模块）也说是子模块，不说「内容读不出来」。"""
        repo = nested.parent
        _git(repo, "update-index", "--add", "--cacheinfo", "160000," + _git(repo, "rev-parse", "HEAD") + ",proj/linked")
        _git(repo, "update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",proj/vendor")
        for rev in (":linked", ":vendor"):                    # 暂存区里的
            assert "子模块" in git_show.func(rev), rev
        _git(repo, "commit", "-q", "-m", "两条子模块的记号")
        for rev in ("HEAD:linked", "HEAD:vendor"):
            out = git_show.func(rev, max_chars=60000)
            assert "子模块" in out and "TOP-SECRET" not in out and "outside.txt" not in out and "diff --git" not in out, (rev, out[:300])

    def test_a_file_with_two_dots_in_its_name_can_be_read(self, history):
        """Next.js 的 [...slug]、「v1..v2 的区别.md」：文件那半截已经先换成 hash 了，名字里有 .. 不用拦。"""
        (history / "app" / "[...slug]").mkdir(parents=True)
        (history / "app" / "[...slug]" / "page.tsx").write_text("catch-all\n", encoding="utf-8")
        (history / "app" / "[[...all]]").mkdir()
        (history / "app" / "[[...all]]" / "page.tsx").write_text("optional\n", encoding="utf-8")
        (history / "v1..v2 的区别.md").write_text("两个版本\n", encoding="utf-8")
        _git(history, "add", "-A")
        _git(history, "commit", "-q", "-m", "名字里有两个点的")
        assert git_show.func("HEAD:app/[...slug]/page.tsx").strip() == "catch-all"
        assert git_show.func(":app/[[...all]]/page.tsx").strip() == "optional"
        assert git_show.func("HEAD:v1..v2 的区别.md").strip() == "两个版本"
        assert "没有" in git_show.func("HEAD~1:app/[...slug]/page.tsx")
        out = git_show.func("HEAD:a.py..HEAD~1")              # 没有这个文件的才提示怎么比两个版本
        assert "没有「a.py..HEAD~1」这个文件" in out and "path" in out and "diff --git" not in out
        (history / "a.py..HEAD~1").write_text("真叫这个名字\n", encoding="utf-8")      # 照字面找：真有这么个文件就给它，不当成范围
        _git(history, "add", "-A")
        _git(history, "commit", "-q", "-m", "名字像范围的")
        assert git_show.func("HEAD:a.py..HEAD~1").strip() == "真叫这个名字"

    def test_a_path_that_climbs_out_is_not_looked_up(self, twin):
        """找文件用的 ls-tree 对「./../别处」照找不误：往上走的写法到不了它手里，到了也不认。"""
        from src import tools_git
        at = _git(twin.parent, "rev-parse", "HEAD")
        assert tools_git._entry(str(twin), at, "src/a.py", 10)[1] == "blob" and tools_git._entry(str(twin), at, "src", 10)[1] == "tree"
        for spelling in ("../legacy/proj/credentials.env", "src/../../secret/outside.txt", "..", "*.md", ":(top)secret/outside.txt", str(twin.parent / "secret" / "outside.txt")):
            assert tools_git._entry(str(twin), at, spelling, 10) == ("", ""), spelling
            assert tools_git._entry(str(twin), "", spelling, 10) == ("", ""), spelling
        assert tools_git._entry(str(twin), "", "src/a.py", 10)[1] == "blob" and tools_git._entry(str(twin), "", "src", 10) == ("", "")

    def _empty(self, repo, rev):
        """把一个对象的文件截成空的（断电、磁盘坏了常见）。"""
        h = _git(repo, "rev-parse", rev)
        obj = repo / ".git" / "objects" / h[:2] / h[2:]
        os.chmod(obj, 0o666)
        obj.write_bytes(b"")

    def test_a_broken_object_is_an_error_not_a_missing_version(self, history):
        """rev-parse 不管为什么失败，最后一句几乎都是 Needed a single revision；前面的 error: 才是原因。"""
        self._empty(history, "HEAD^{tree}")
        for rev in ("HEAD:a.py", "HEAD:b.py", "HEAD"):
            out = git_show.func(rev)
            assert "git 执行出错" in out and "找不到" not in out and "那个版本里没有" not in out, (rev, out[:300])
        self._empty(history, "HEAD")
        for rev in ("HEAD~1", "HEAD~1..HEAD", "HEAD^", "HEAD:a.py"):
            out = git_show.func(rev)
            assert "git 执行出错" in out and "is empty" in out and "找不到" not in out, (rev, out[:300])

    def test_a_broken_branch_file_and_a_broken_file_object(self, history):
        (history / ".git" / "refs" / "heads" / "main").write_text("garbage\n", encoding="utf-8")
        out = git_show.func("main")
        assert "git 执行出错" in out and "broken ref" in out and "找不到" not in out
        self._empty(history, "HEAD:a.py")
        out = git_show.func("HEAD:a.py")
        assert "git 执行出错" in out and "is empty" in out and "子模块" not in out and "没有「a.py」" not in out, out[:300]

    def test_a_full_hash_that_does_not_exist_is_a_missing_version(self, history):
        """rev-parse 对一个写全了的 hash 不看它在不在；下一步才发现没有。说的得是「找不到」，不是一句 git 的 bad object。"""
        for rev in ("1234567890abcdef1234567890abcdef12345678", "1234567890abcdef1234567890abcdef12345678..HEAD", "1234567890abcdef1234567890abcdef12345678:a.py", "1234567"):
            assert git_show.func(rev).startswith("找不到"), rev

    @pytest.mark.parametrize("folder", ["blog for mom", "this repo only has docs", "plain"])
    def test_words_in_a_folder_name_do_not_turn_an_error_into_a_missing_version(self, tmp_path, monkeypatch, folder):
        """认不出版本的那几句按一行的开头认。按「里面有没有 log for / only has」认的话，报错里带着完整路径，文件夹叫这种名字
        时配置坏了也成了「找不到这个版本」。在 worktree 里报错才带完整路径（主仓库的配置）。"""
        from src import session as _session, state
        repo, wt = tmp_path / folder / "repo", tmp_path / folder / "wt"
        repo.mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "测试")
        (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "c1")
        _git(repo, "worktree", "add", "-q", str(wt))
        with open(repo / ".git" / "config", "a", encoding="utf-8") as f:
            f.write("\n[这不是合法的一节\n")
        monkeypatch.setattr(state, "current_project", str(wt))
        _session.get_active().project = str(wt)
        out = git_show.func("HEAD")
        assert out.startswith("git 执行出错") and folder in out and "找不到" not in out, out[:300]

    def test_a_path_far_too_long_is_refused_as_that(self, history):
        """四万字的路径：系统说「文件名太长」，以前被当成「git 未安装」。"""
        for args in ({"rev": "HEAD:" + "a/" * 20000 + "x.py"}, {"rev": "HEAD", "path": "b" * 5000}):
            out = git_show.func(**args)
            assert out.startswith("失败：路径太长") and "未安装" not in out, out[:100]


@pytest.fixture
def no_network(monkeypatch):
    """系统里真正去打开路径的那几个入口换成记录器：碰到网络路径只记下来、当作找不到，不往下走（所以这条测试不联网）。"""
    import ntpath
    seen = []

    def unc(path):
        try:
            text = os.fspath(path)
        except TypeError:
            return False
        text = (text.decode("utf-8", "replace") if isinstance(text, bytes) else text).replace("/", "\\")
        if not text.startswith("\\\\?\\"):                   # 系统打开之前会把 .. 折掉：\\.\C:\..\UNC\主机\共享 开的是 \\.\UNC\主机\共享
            try:
                import nt
                text = nt._getfullpathname(text)
            except (OSError, ValueError):
                pass
        return text.startswith("\\\\") and text[2:4] not in ("?\\", ".\\") or text[4:8].upper() == "UNC\\"

    def guard(owner, name, answer):
        real = getattr(owner, name, None)
        if real is None:
            return

        def wrapped(path, *a, **k):
            if unc(path):
                seen.append((name, os.fspath(path)))
                return answer()
            return real(path, *a, **k)
        monkeypatch.setattr(owner, name, wrapped)

    def missing():
        raise OSError(2, "网络路径，没有去连", None, 53)

    for owner, name, answer in ((ntpath, "_getfinalpathname", missing), (ntpath, "_nt_readlink", missing), (os, "stat", missing), (os, "lstat", missing),
                                (ntpath, "exists", lambda: False), (ntpath, "lexists", lambda: False), (ntpath, "isdir", lambda: False), (ntpath, "isfile", lambda: False)):
        guard(owner, name, answer)
    return seen


@pytest.mark.skipif(os.name != "nt", reason="网络路径（\\\\主机\\共享）是 Windows 的写法")
class TestPathsOnAnotherHost:
    """模型在路径里写 \\\\主机\\共享\\…：拒绝之前不能先让系统去连那台主机（一连就带着登录凭据去认证，对方不通还要等超时）。"""

    def test_the_git_tools_refuse_it_without_touching_it(self, history, no_network):
        for tool, args in ((git_show, {"rev": "HEAD://127.0.0.1/lingxi-test-nosuch/x.py"}), (git_show, {"rev": "HEAD", "path": "\\\\127.0.0.1\\lingxi-test-nosuch\\x.py"}),
                           (git_show, {"rev": "HEAD", "path": "\\\\?\\UNC\\127.0.0.1\\lingxi-test-nosuch\\x.py"}), (git_log, {"path": "//127.0.0.1/lingxi-test-nosuch/x.py"}),
                           (git_diff, {"path": "//127.0.0.1/lingxi-test-nosuch/x.py"}), (git_diff, {"path": "//127.0.0.1/lingxi-test-nosuch/中文 A/x.py"}),
                           # 设备路径里往上走一层再进 UNC：系统打开时折成 \\\\.\\UNC\\主机\\共享
                           (git_diff, {"path": "\\\\.\\C:\\..\\UNC\\127.0.0.1\\lingxi-test-nosuch\\x.py"}), (git_diff, {"path": "//./C:/../UNC/127.0.0.1/lingxi-test-nosuch/x.py"}),
                           (git_log, {"path": "\\\\.\\C:\\..\\UNC\\127.0.0.1\\lingxi-test-nosuch\\中文 A\\x.py"}),
                           (git_show, {"rev": "HEAD", "path": "\\\\.\\C:\\..\\GLOBALROOT\\Device\\Mup\\127.0.0.1\\lingxi-test-nosuch\\中文 A\\x.py"})):
            no_network.clear()
            out = tool.func(**args)
            assert "超出项目范围" in out, (args, out[:200])
            assert not no_network, (args, no_network[:3])
        assert git_show.func("HEAD:a.py").strip() == "x = 2", "项目里的照常"

    def test_with_files_changed_outside_the_project_it_still_is_not_touched(self, history, no_network, tmp_path_factory):
        """这一轮改过项目外的文件时，git_diff 要拿路径和它们比一比：比的时候也不去问系统那个网络路径实际在哪。"""
        from src import session as _session
        outside = tmp_path_factory.mktemp("else") / "note.txt"
        outside.write_text("改过\n", encoding="utf-8")
        _session.get_verification()["outside_files"] = [str(outside)]
        out = git_diff.func(path="//127.0.0.1/lingxi-test-nosuch/x.py")
        assert "超出项目范围" in out and not no_network, no_network[:3]

    def test_what_counts_as_another_host(self, tmp_path):
        from src.tools_common import _path_inside, _reaches_elsewhere
        here = str(tmp_path)
        for path in ("\\\\srv\\share\\a.py", "//srv/share/a.py", "\\\\?\\UNC\\srv\\share\\a.py", "\\\\.\\UNC\\srv\\share\\a.py", "\\\\?\\GLOBALROOT\\Device\\Mup\\srv\\share\\a.py", "\\\\.\\pipe\\x",
                     "\\\\.\\C:\\..\\UNC\\srv\\share\\a.py", "//./C:/../UNC/srv/share/a.py", "\\\\.\\C:\\a\\..\\..\\GLOBALROOT\\Device\\Mup\\srv\\share\\a.py"):
            assert _reaches_elsewhere(path, here), path
        for path in (here, os.path.join(here, "a.py"), "a.py", "C:\\x\\a.py", "\\\\?\\C:\\x\\a.py", "\\\\?\\Volume{1b3b1146-4076-11e1-84aa-806e6f6e6963}\\x", "",
                     "\\\\.\\C:\\x\\..\\y", "\\\\.\\D:\\..\\C:\\Windows"):
            assert not _reaches_elsewhere(path, here), path
        # 项目自己就在那个共享上的不算；别的共享、别的主机算
        assert not _reaches_elsewhere("\\\\srv\\share\\proj\\a.py", "\\\\SRV\\Share\\proj") and not _reaches_elsewhere("//srv/share/proj/a.py", "Z:\\proj", "\\\\srv\\share\\proj")
        assert _reaches_elsewhere("\\\\srv\\other\\a.py", "\\\\srv\\share\\proj") and _reaches_elsewhere("\\\\evil\\share\\proj\\a.py", "\\\\srv\\share\\proj")
        assert _path_inside(os.path.join(here, "sub", "a.py"), here) and not _path_inside(os.path.join(here, "..", "x"), here)


    def test_without_git_it_is_not_touched_either(self, history, no_network, monkeypatch):
        """PATH 里没有 git 时 git_diff 走另一条路（按写前备份比），那条路在看路径在不在项目里之前就去问它实际在哪了。"""
        from src import session as _session
        monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None)
        _session.get_verification()["dirty_files"] = ["a.py"]
        out = git_diff.func(path="//127.0.0.1/lingxi-test-nosuch/x.py")
        assert "没有记录到文件改动" in out and not no_network, (out[:200], no_network[:3])

    def test_a_project_opened_by_another_spelling_of_its_share(self, monkeypatch, no_network):
        """项目用一种写法打开（\\\\dfs\\ns\\proj），系统解析成另一台（\\\\srv\\share\\proj）：root_of 手里的根是解析后的，照打开时的写法
        写的路径也得认作自己人。上一轮只拿解析后的根去比，这种项目里的文件全成了项目外。"""
        from src import tools_common
        real = os.path.realpath
        monkeypatch.setattr(os.path, "realpath", lambda p, **k: "\\\\srv\\share" + str(p)[len("\\\\dfs\\ns"):] if str(p).casefold().startswith("\\\\dfs\\ns") else
                            str(p) if str(p).startswith("\\\\") else real(p, **k))
        monkeypatch.setattr(tools_common, "_own_places", lambda: ["\\\\dfs\\ns\\proj", "\\\\srv\\share\\proj"])
        assert tools_common._path_inside("\\\\dfs\\ns\\proj\\src\\a.py", "\\\\srv\\share\\proj")
        assert tools_common._path_inside("//DFS/NS/proj/a.py", "\\\\srv\\share\\proj") and tools_common._path_inside("\\\\srv\\share\\proj\\a.py", "\\\\srv\\share\\proj")
        assert not tools_common._path_inside("\\\\dfs\\ns\\other\\a.py", "\\\\srv\\share\\proj"), "同一个共享上、项目外面的"
        assert not tools_common._path_inside("\\\\evil\\ns\\proj\\a.py", "\\\\srv\\share\\proj") and not no_network
        monkeypatch.setattr(tools_common, "_own_places", lambda: [])          # 不知道项目是照哪种写法打开的：认不出
        assert not tools_common._path_inside("\\\\dfs\\ns\\proj\\src\\a.py", "\\\\srv\\share\\proj")

    def test_the_places_that_are_ours(self, history, tmp_path_factory, monkeypatch):
        from src import session as _session, tools_common
        extra = str(tmp_path_factory.mktemp("extra"))
        monkeypatch.setattr(_session, "extra_roots", lambda sess=None: [extra])
        places = tools_common._own_places()
        assert str(history) in places and os.path.realpath(str(history)) in places and extra in places

    def test_a_folder_on_a_share_that_is_ours_is_still_a_folder(self, history, monkeypatch):
        """附加目录在共享上、模型照工具结果里的写法把目录写成 UNC：git_diff 要认出它是目录（封顶 8000 字、按文件记看过），不当成单个文件。"""
        from src import tools_common, tools_git
        from src.limits import GIT_DIFF_OVERVIEW_MAX_CHARS
        ours = "\\\\srv\\share\\extra"
        real_isdir = os.path.isdir
        monkeypatch.setattr(os.path, "isdir", lambda p: True if str(p).replace("/", "\\").casefold().startswith(ours) else real_isdir(p))
        monkeypatch.setattr(tools_common, "_own_places", lambda: [str(history), ours])
        assert tools_git._diff_char_limit(ours, 30000) == (GIT_DIFF_OVERVIEW_MAX_CHARS, False)
        assert tools_git._diff_char_limit("//srv/share/extra/lib", 30000) == (GIT_DIFF_OVERVIEW_MAX_CHARS, False)
        assert tools_git._diff_char_limit("\\\\srv\\other\\extra", 30000) == (30000, True), "别的共享：不去看它是不是目录"


# ── 第五轮评审（只审第四轮的修复，2026-12-27）真跑出来的 ──

@pytest.fixture
def untracked_outside(nested):
    """项目外有一个没跟踪的文件，项目里也有一个。"""
    (nested.parent / "secret" / "notes.txt").write_text("UNTRACKED-SECRET\n", encoding="utf-8")
    (nested / "new.py").write_text("NEW_IN_PROJECT = 1\n", encoding="utf-8")
    return nested


class TestGitPathsAreLiteral:
    """交给 git 的路径照字面认（_GIT 里的 --literal-pathspecs）。最重的一条比这几轮都早：path 写成 `:(top)别处`，git 从仓库根算。"""

    @pytest.mark.parametrize("path", [":(top)secret", ":/secret", ":(top)", ":(top)secret/notes.txt", ":(literal)../secret", ":(icase)../SECRET", ":!src", ":^src"])
    def test_git_diff_does_not_read_untracked_files_outside_the_project(self, untracked_outside, path):
        """没跟踪的文件是照 ls-files 列的名字去读的：`:(top)secret` 列出 ../secret/notes.txt，整份读了出来。只读子 Agent 的
        read_file 读不到项目外，这样就读得到。"""
        out = git_diff.func(path=path, max_chars=30000)
        assert "UNTRACKED-SECRET" not in out and "TOP-SECRET" not in out and "notes.txt" not in out, out[:300]

    def test_the_project_s_own_untracked_files_are_still_shown(self, untracked_outside):
        out = git_diff.func(max_chars=30000)
        assert "NEW_IN_PROJECT" in out and "UNTRACKED-SECRET" not in out and "notes.txt" not in out
        assert "NEW_IN_PROJECT" in git_diff.func(path="new.py") and "NEW_IN_PROJECT" in git_diff.func(path=".", max_chars=30000)

    def test_names_that_climb_out_are_never_read(self, untracked_outside, monkeypatch):
        """就算 git 列出了往上走的名字（这道防线和上面那道各管各的），也不照着去读。"""
        from src import tools_git
        monkeypatch.setattr(tools_git, "_git_text", lambda cwd, args, timeout=5: "../secret/notes.txt\nnew.py\n" if "--others" in args else "")
        text, shown, files = tools_git._untracked_as_diff(str(untracked_outside), "", 30000)
        assert "UNTRACKED-SECRET" not in text and "NEW_IN_PROJECT" in text and all("secret" not in f for f in [*shown, *files])

    def test_git_show_and_git_log_tell_nothing_about_paths_outside(self, nested):
        """同一个提交，问项目外的两个路径（一个那次动过，一个根本没有）：回的一样，问不出来。git_log 列改动的文件也只列项目里的。"""
        touched, absent = git_show.func("HEAD", path=":(top)secret/outside.txt"), git_show.func("HEAD", path=":(top)secret/没有这个.txt")
        assert "TOP-SECRET" not in touched and touched.replace("outside.txt", "X") == absent.replace("没有这个.txt", "X")
        log = git_log.func()
        assert "只动了项目外面" in log and "src/a.py" in log and "outside.txt" not in log and "secret/" not in log
        assert "outside.txt" not in git_log.func(path=":(top)secret")

    @pytest.mark.parametrize("tool, args", [(git_diff, {"path": "*.py"}), (git_log, {"path": "src/*.py"}), (git_show, {"rev": "HEAD", "path": "?.py"}),
                                            (git_show, {"rev": "HEAD:src/*.py"}), (git_diff, {"path": ":(glob)../secret/*"})])
    def test_a_wildcard_is_refused_instead_of_matching_nothing(self, nested, tool, args):
        """照字面认以后通配符一个都配不上，回「没有改动」模型会当真：直说不认。"""
        assert "不认通配符" in tool.func(**args)

    def test_the_prefix_of_a_long_path_is_not_a_wildcard(self, history):
        assert "不认通配符" not in git_log.func(path="\\\\?\\" + str(history / "a.py")) and "不认通配符" not in git_show.func("HEAD", path="//?/" + str(history / "a.py"))

    def test_outside_a_repository_it_says_so(self, project_dir):
        (project_dir / "a.py").write_text("x = 1\n", encoding="utf-8")
        for rev in (":a.py", ":", "HEAD:a.py", "HEAD", "HEAD~1..HEAD"):
            assert git_show.func(rev) == "当前项目不是 git 仓库。", rev

    def test_a_dangling_origin_head_is_a_missing_version(self, history):
        """origin/HEAD 指着一个不存在的分支时问 origin：git 多说一句 warning，可这就是「找不到」，不是仓库坏了。"""
        there = history / ".git" / "refs" / "remotes" / "origin"
        there.mkdir(parents=True)
        (there / "HEAD").write_text("ref: refs/remotes/origin/main\n", encoding="utf-8")
        assert git_show.func("origin").startswith("找不到") and "+x = 2" in git_show.func("main")


# ── path 的大小写和仓库里记的不一样（2026-12-29）──

@pytest.fixture
def cased(history):
    """Src/Main.py 提交过、又改了没提交；Src/Fresh.py 是新的、没跟踪。"""
    (history / "Src").mkdir()
    (history / "Src" / "Main.py").write_text("v = 1\n", encoding="utf-8")
    _git(history, "add", "-A")
    _git(history, "commit", "-q", "-m", "加上 Src")
    (history / "Src" / "Main.py").write_text("v = 2\n", encoding="utf-8")
    (history / "Src" / "Fresh.py").write_text("NEW = 1\n", encoding="utf-8")
    return history


def _seen(call):
    """(工具回的话, 跑完以后的验证状态)。"""
    from src import session as _session
    from src.verification import new_verification
    sess = _session.get_active()
    sess.verification = new_verification()
    return call(), dict(sess.verification)


@pytest.mark.skipif(os.path.normcase("A") == "A", reason="文件名分大小写的系统上，大小写不一样就是另一个文件")
class TestAPathInAnotherCase:
    """磁盘上是 Src/Main.py，path 写成 src/main.py。Windows 上这是同一个文件，可交给 git 的路径照字面认、分大小写：
    一个都配不上，git_diff 回的是「没有改动」，模型会当真，按文件记的「看过了」也跟着记错。现在只读的几条不分大小写。"""

    @pytest.mark.parametrize("right, wrong, has", [("Src/Main.py", "src/main.py", "+v = 2"), ("Src/Main.py", "SRC/MAIN.PY", "+v = 2"), ("Src", "src", "+v = 2"),
                                                   ("Src/", "SRC/", "+NEW = 1"), ("Src/Fresh.py", "src/FRESH.py", "+NEW = 1")])
    def test_git_diff_says_the_same_whichever_way_it_is_written(self, cased, right, wrong, has):
        """改了的、没跟踪的新文件、整个目录：回的话和记下的「看过了哪些」，和大小写写对的时候一模一样。"""
        good, bad = _seen(lambda: git_diff.func(path=right, max_chars=30000)), _seen(lambda: git_diff.func(path=wrong, max_chars=30000))
        assert has in good[0] and "Src/" in good[0]
        assert bad == good

    def test_the_staged_side_and_what_is_left_outside_it(self, cased):
        """看暂存区时要数「暂存区之外还剩什么」：这一问也得不分大小写，不然剩下的被当成没有。"""
        _git(cased, "add", "Src/Main.py")
        (cased / "Src" / "Main.py").write_text("v = 3\n", encoding="utf-8")       # 暂存了 v = 2，之后又改成 3
        good, bad = _seen(lambda: git_diff.func(path="Src/Main.py", staged=True)), _seen(lambda: git_diff.func(path="src/main.py", staged=True))
        assert "+v = 2" in good[0] and "+v = 3" not in good[0] and "另一侧的改动还没看过" in good[0]
        assert bad[0].replace('path="src/main.py"', 'path="Src/Main.py"') == good[0] and bad[1] == good[1], "只有提示里照抄的那个 path 不一样"

    def _same(self, staged=False):
        """git_diff 看 Src 这个目录：大小写写对、写错，回的话和记下的验证状态一模一样（提示里照抄的 path 除外）。返回写对时的。"""
        good = _seen(lambda: git_diff.func(path="Src", staged=staged, max_chars=30000))
        bad = _seen(lambda: git_diff.func(path="src", staged=staged, max_chars=30000))
        assert bad[0].replace('path="src', 'path="Src') == good[0] and bad[1] == good[1]
        return good

    def test_a_folder_is_not_called_reviewed_because_its_name_matched_nothing(self, cased):
        """「这个目录看全了没有」是数目录里还有哪些改动来判的。名字的大小写对不上时一个都数不到——
        数不到就成了「没有没看过的」，整个目录被记成看过了。四种情形各数一种："""
        _git(cased, "add", "Src/Main.py")                # ① 看暂存区，目录里还有没跟踪的新文件（Fresh.py）
        assert "+v = 2" in self._same(staged=True)[0]
        (cased / "Src" / "Fresh.py").unlink()            # ② 看暂存区，目录里还有没暂存的改动
        (cased / "Src" / "Other.py").write_text("o = 1\n", encoding="utf-8")
        _git(cased, "add", "-A")
        _git(cased, "commit", "-q", "-m", "other")
        (cased / "Src" / "Main.py").write_text("v = 5\n", encoding="utf-8")
        _git(cased, "add", "Src/Main.py")
        (cased / "Src" / "Other.py").write_text("o = 2\n", encoding="utf-8")
        assert "+v = 5" in self._same(staged=True)[0]
        _git(cased, "add", "-A")                         # ③ 目录的改动太多，后面那个文件展示不全
        _git(cased, "commit", "-q", "-m", "clean")
        (cased / "Src" / "Main.py").write_text("v = 7\n", encoding="utf-8")
        (cased / "Src" / "Zbig.py").write_text("".join(f"line_{i} = {i}\n" for i in range(3000)), encoding="utf-8")
        _git(cased, "add", "-N", "Src/Zbig.py")
        shown, state = self._same()
        assert "+v = 7" in shown and "没展示全的：Src/Zbig.py" in shown and any(r.endswith("Main.py") for r in state["diff_roots"]) and not any(r.endswith("Src") for r in state["diff_roots"])

    def test_a_folder_with_more_new_files_than_are_shown(self, cased):
        """④ 目录里没跟踪的新文件太多，只附了前几个：剩下的没看过，目录不能算看全。"""
        for i in range(14):
            (cased / "Src" / f"new_{i:02d}.py").write_text(f"n = {i}\n", encoding="utf-8")
        shown, state = self._same()
        assert "还有 5 个未跟踪的新文件没附上" in shown and not any(r.endswith("Src") for r in state["diff_roots"])

    @pytest.mark.parametrize("right, wrong", [("Src/Main.py", "src/main.py"), ("Src", "SRC")])
    def test_git_log_and_git_show_find_it_too(self, cased, right, wrong):
        assert "加上 Src" in git_log.func(path=wrong) and git_log.func(path=wrong) == git_log.func(path=right)
        assert "+v = 1" in git_show.func("HEAD", path=wrong) and git_show.func("HEAD", path=wrong) == git_show.func("HEAD", path=right)

    def test_wildcards_and_git_s_own_spellings_are_still_not_taken(self, cased):
        assert "不认通配符" in git_diff.func(path="src/*.py") and "不认通配符" in git_diff.func(path=":(icase)src")
        (cased / "we[i]rd.py").write_text("W = 1\n", encoding="utf-8")
        assert "+W = 1" in git_diff.func(path="WE[i]RD.py") and "+W = 1" not in git_diff.func(path="we[x]rd.py"), "方括号照字面认，不当成「这几个字里的一个」"

    def test_only_the_looking_commands_ignore_case(self, monkeypatch):
        """暂存、取消暂存照旧分大小写：改东西的命令，路径要和写的一个样。文件名分大小写的系统上都不加。"""
        from src import tools_git
        assert tools_git._look("Src/a.py") == ":(literal,icase)Src/a.py" and tools_git._lit("Src/a.py") == ":(literal)Src/a.py"
        monkeypatch.setattr(tools_git, "_ANY_CASE", False)
        assert tools_git._look("Src/a.py") == ":(literal)Src/a.py"


# ── 第六轮评审（只审第五轮的修复，2026-12-27）真跑出来的 ──

class TestHooksSeeAnUntouchedEnvironment:
    """上一轮给所有 git 命令加了 --literal-pathspecs。git 把它写成环境变量 GIT_LITERAL_PATHSPECS=1 传给它起的所有程序：
    提交时跑的钩子里按通配符做的检查一个文件都配不上，悄悄不查了，提交照样成功。"""

    def _hook(self, repo, name, note):
        hook = repo / ".git" / "hooks" / name
        hook.write_text("#!/bin/sh\n"
                        f'echo "LIT=[$GIT_LITERAL_PATHSPECS]" >> "{note.as_posix()}"\n'
                        f"git diff --cached --name-only -- '*.py' >> \"{note.as_posix()}\"\n"
                        "if git diff --cached --name-only -- '*.py' | grep -q bad; then echo 'bad.py 不许提交' >&2; exit 1; fi\n", encoding="utf-8", newline="\n")

    def test_a_pre_commit_hook_that_uses_a_wildcard_still_stops_the_commit(self, history, tmp_path_factory):
        note = tmp_path_factory.mktemp("hook") / "seen.txt"
        self._hook(history, "pre-commit", note)
        (history / "bad.py").write_text("DO-NOT-COMMIT\n", encoding="utf-8")
        assert "bad.py" in git_stage.func(["bad.py"])
        out = git_commit.func("加上 bad")
        seen = note.read_text(encoding="utf-8")
        assert "LIT=[]" in seen and "bad.py" in seen, seen
        assert "成功" not in out and "bad.py 不许提交" in out, out[:300]
        assert "bad.py" not in _git(history, "show", "--stat", "--format=", "HEAD")

    def test_hooks_hear_git_in_the_user_s_language_and_the_looking_commands_in_english(self, history, tmp_path_factory, monkeypatch):
        """只看不改的几条固定让 git 说英文（LANGUAGE=en）：「不是仓库」「没有这个版本」「还没有提交」是照英文原话认的，
        装了中文语言包的 git 说中文就认不出来，仓库坏了会被说成「找不到这个版本」。会跑钩子的那几条不动：钩子的环境
        要和用户自己在终端里跑的一样。（这台机器的 git 没带中文语言包，这里只核对给 git 的环境。）"""
        from src import tools_git
        monkeypatch.setenv("LANGUAGE", "zh_CN")
        note = tmp_path_factory.mktemp("hook") / "lang.txt"
        (history / ".git" / "hooks" / "pre-commit").write_text(f'#!/bin/sh\necho "LANGUAGE=[$LANGUAGE]" >> "{note.as_posix()}"\n', encoding="utf-8", newline="\n")
        (history / "c.py").write_text("z = 1\n", encoding="utf-8")
        assert "c.py" in git_stage.func(["c.py"]) and "成功" in git_commit.func("加上 c")
        assert note.read_text(encoding="utf-8").strip() == "LANGUAGE=[zh_CN]", "钩子听到的还是用户的语言"
        seen, real = [], tools_git.win_rights.popen
        monkeypatch.setattr(tools_git.win_rights, "popen", lambda cmd, **k: seen.append(dict(k.get("env") or {})) or real(cmd, **k))
        (history / "a.py").write_text("x = 9\n", encoding="utf-8")
        assert "+x = 9" in git_diff.func() and "加上 c" in git_log.func() and "a.py" in git_status.func() and "加上 c" in git_show.func("HEAD")
        assert len(seen) >= 4 and all(env.get("LANGUAGE") == "en" for env in seen), "只看不改的几条：说英文"
        assert os.environ["LANGUAGE"] == "zh_CN", "只改给 git 的那一份，不动进程自己的环境"
        assert all([k for k in env if k.upper() == "LANGUAGE"] == ["LANGUAGE"] for env in seen), "没有留下另一个大小写的同名变量"

    @pytest.mark.skipif(os.name != "nt", reason="Windows 上环境变量的名字才不分大小写")
    def test_the_looking_commands_keep_the_names_of_environment_variables_as_they_are(self, history, monkeypatch):
        """给只看不改的那几条另拼环境时，名字的大小写照原样：从 os.environ 拼的话全成了大写，git 照仓库配置带起的 sh 脚本
        （过滤器、fsmonitor、textconv）里 $http_proxy 这样的小写名字就空了（评审 2026-12-29）。"""
        import ctypes

        from src import tools_git
        set_var = ctypes.windll.kernel32.SetEnvironmentVariableW
        set_var.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        monkeypatch.delenv("LANGUAGE", raising=False)
        # 直接设进进程的环境：os.environ 里的名字一律是大写，看不出原样。Language：另一种大小写的同名变量，不能和 LANGUAGE 并排留着
        assert set_var("lingxi_Case_Probe", "1") and set_var("Language", "zh_CN")
        try:
            seen, real = [], tools_git.win_rights.popen
            monkeypatch.setattr(tools_git.win_rights, "popen", lambda cmd, **k: seen.append(dict(k.get("env") or {})) or real(cmd, **k))
            (history / "a.py").write_text("x = 9\n", encoding="utf-8")
            assert "+x = 9" in git_diff.func() and git_log.func() and "a.py" in git_status.func() and git_show.func("HEAD")
            assert len(seen) >= 4, len(seen)             # 两条执行路径（_git_run、_git_capture）都走到了
            for env in seen:
                assert env.get("lingxi_Case_Probe") == "1" and "LINGXI_CASE_PROBE" not in env, sorted(k for k in env if "probe" in k.lower())
                assert [(k, v) for k, v in env.items() if k.upper() == "LANGUAGE"] == [("LANGUAGE", "en")]
        finally:
            set_var("lingxi_Case_Probe", None), set_var("Language", None)

    @pytest.mark.skipif(os.name != "nt", reason="Windows 上环境变量的名字才不分大小写")
    def test_a_name_written_in_another_case_is_the_same_variable(self, history, monkeypatch):
        """名字照原样以后，按大写名字去删、去定死的几处要不分大小写地认：环境里写的是 git_literal_pathspecs，照大写摘不掉，
        git show 里的 ls-tree 就报「不支持」；Git_No_Lazy_Fetch=0 和我们定死的 GIT_NO_LAZY_FETCH=1 并排留着，听谁的由系统挑
        （评审 2027-01-02）。"""
        import ctypes

        from src import tools_git
        kept = tools_git._plain_words({"git_literal_pathspecs": "1", "Git_No_Lazy_Fetch": "0", "language": "zh_CN", "Path": "C:\\x", "http_proxy": "p"},
                                      drop=("GIT_LITERAL_PATHSPECS",), GIT_NO_LAZY_FETCH="1")
        assert kept == {"Path": "C:\\x", "http_proxy": "p", "LANGUAGE": "en", "GIT_NO_LAZY_FETCH": "1"}
        set_var = ctypes.windll.kernel32.SetEnvironmentVariableW
        set_var.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        assert set_var("git_literal_pathspecs", "1") and set_var("Git_No_Lazy_Fetch", "0") and set_var("git_terminal_prompt", "1")
        try:
            seen, real = [], tools_git.win_rights.popen
            monkeypatch.setattr(tools_git.win_rights, "popen", lambda cmd, **k: seen.append(dict(k.get("env") or {})) or real(cmd, **k))
            whole, one = git_show.func("HEAD"), git_show.func("HEAD:b.py")
            assert "b.py" in whole and "不支持" not in one and "y = 3" in one, (whole, one)
            assert seen
            for env in seen:
                named = {k: v for k, v in env.items() if k.upper() in ("GIT_LITERAL_PATHSPECS", "GIT_NO_LAZY_FETCH", "GIT_TERMINAL_PROMPT")}
                assert named == {"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}, named
        finally:
            for name in ("git_literal_pathspecs", "Git_No_Lazy_Fetch", "git_terminal_prompt"):
                set_var(name, None)

    @pytest.mark.skipif(os.name != "nt", reason="Windows 上环境变量的名字才不分大小写")
    def test_trusting_a_repository_counts_on_from_the_name_that_is_there(self, monkeypatch, tmp_path):
        """给去掉管理员权限的 git 写明「信这个仓库」时，接着环境里已有的 GIT_CONFIG_COUNT 往下数。那个名字是另一种大小写
        （git_config_count）的话也得认出来、写回它：另添一个大写的，等于把原来那几条配置盖掉。"""
        from src import win_rights
        repo = tmp_path / "r"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.setattr(win_rights, "dropping", lambda: True)
        monkeypatch.setattr(win_rights, "_owner", lambda path: win_rights.ADMINS)
        out = win_rights.git_env({"git_config_count": "2", "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_VALUE_0": "1", "GIT_CONFIG_KEY_1": "c.d", "GIT_CONFIG_VALUE_1": "2"}, str(repo))
        assert [k for k in out if k.upper() == "GIT_CONFIG_COUNT"] == ["git_config_count"] and out["git_config_count"] == "3"
        assert out["GIT_CONFIG_KEY_2"] == "safe.directory" and out["GIT_CONFIG_VALUE_2"] == os.path.realpath(repo).replace("\\", "/") and out["GIT_CONFIG_KEY_0"] == "a.b"
        assert win_rights.git_env({"GIT_CONFIG_COUNT": "x"}, str(repo)) == {"GIT_CONFIG_COUNT": "x"}, "数不出来的照旧原样还回去"

    def test_no_command_carries_the_global_option(self):
        """源码里不再出现这个全局选项：要照字面的路径各自加 :(literal)。"""
        import pathlib
        for name in ("tools_git.py", "tools_git_remote.py"):
            text = (pathlib.Path(__file__).parent.parent / "src" / name).read_text(encoding="utf-8")
            assert '"--literal-pathspecs"' not in text, name

    @pytest.mark.parametrize("name", ["GIT_GLOB_PATHSPECS", "GIT_ICASE_PATHSPECS", "GIT_NOGLOB_PATHSPECS"])
    def test_other_pathspec_settings_in_the_environment_do_not_break_it(self, history, monkeypatch, name):
        """环境里设了 git 别的全局路径选项：和「整条命令照字面」不能一起用，上一轮带 path 的 git_diff 直接报错。"""
        monkeypatch.setenv(name, "1")
        (history / "a.py").write_text("x = 3\n", encoding="utf-8")
        assert "+x = 3" in git_diff.func(path="a.py") and git_show.func("HEAD:a.py").strip() == "x = 2"
        assert "把 x 改成 2" in git_log.func(path="a.py")


class TestReadOnlyGitToolsStayInTheProject:
    def test_git_status_lists_only_the_project(self, untracked_outside):
        """项目是仓库的子目录：git status 不带路径列的是整个仓库，项目外改过的、暂存的、没跟踪的文件名都出来。"""
        repo = untracked_outside.parent
        (repo / "secret" / "outside.txt").write_text("改了\n", encoding="utf-8")
        (repo / "plan.txt").write_text("暂存的\n", encoding="utf-8")
        _git(repo, "add", "plan.txt")
        out = git_status.func()
        assert "new.py" in out and "secret" not in out and "plan.txt" not in out and "notes.txt" not in out and "../" not in out, out

    @pytest.mark.parametrize("tool, args", [(git_diff, {"path": ":!package-lock.json"}), (git_diff, {"path": ":(exclude)a.py"}), (git_log, {"path": ":/"}),
                                            (git_show, {"rev": "HEAD", "path": ":(top)src"}), (git_diff, {"path": " :^src"})])
    def test_a_path_that_starts_with_a_colon_is_refused_as_that(self, history, tool, args):
        """git 的排除、从仓库根算这类写法（`:!x`、`:(top)x`）：照字面认以后一个都配不上，回「工作区干净」会被当真——直说不认。"""
        (history / "a.py").write_text("x = 3\n", encoding="utf-8")
        out = tool.func(**args)
        assert "不认" in out and "干净" not in out and "没有提交历史" not in out, out[:200]

    def test_git_log_says_when_a_commit_touched_only_other_places(self, nested):
        assert "只有标题的提交动的是仓库别处" in git_log.func()

    def test_git_log_in_a_project_that_is_the_repository_says_nothing_extra(self, history):
        assert "仓库别处" not in git_log.func()

    @pytest.mark.skipif(os.name != "nt", reason="目录联接是 Windows 的")
    def test_a_junction_that_leads_out_is_not_followed(self, nested, tmp_path_factory):
        """项目里有一个目录联接指到项目外：点名那个路径会被拒绝，可 git_diff() 把联接那头的文件当成没跟踪的新文件整份读出来。"""
        import _winapi
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        (elsewhere / "id_rsa.txt").write_text("ELSEWHERE-SECRET\n", encoding="utf-8")
        (nested / "new.py").write_text("NEW_IN_PROJECT = 1\n", encoding="utf-8")
        link = nested / "keys"
        _winapi.CreateJunction(str(elsewhere), str(link))
        try:
            for args in ({}, {"path": "."}, {"path": "keys"}, {"path": "keys/id_rsa.txt"}):
                out = git_diff.func(max_chars=30000, **args)
                assert "ELSEWHERE-SECRET" not in out and "id_rsa" not in out, (args, out[:400])
            assert "NEW_IN_PROJECT" in git_diff.func(max_chars=30000)
        finally:
            os.rmdir(link)

    def test_looking_does_not_rewrite_the_index(self, history):
        """git status 会顺手刷新暂存区：要拿 index.lock，和用户自己正在跑的 git 抢。只看不改的那几条带 --no-optional-locks。
        （git diff 发现「时间变了、内容没变」的文件时自己还是会刷新，那个选项管不到它；关掉 diff.autoRefreshIndex 的话这种
        文件会被当成有改动，所以不关——这里不拿它来量。）"""
        index = history / ".git" / "index"
        os.utime(history / "a.py", (1_000_000_000, 1_000_000_000))      # 文件的时间和暂存区里记的不一样了：git 会想刷新
        before = (index.read_bytes(), index.stat().st_mtime_ns)
        for tool, args in ((git_status, {}), (git_log, {}), (git_show, {"rev": "HEAD"}), (git_show, {"rev": ":a.py"}), (git_status, {})):
            tool.func(**args)
            assert (index.read_bytes(), index.stat().st_mtime_ns) == before, (tool.name, args)

    def test_guessing_an_object_hash_tells_nothing(self, twin):
        """猜一个文件的内容、自己算出对象的 hash 来问：答「是一个文件」就等于告诉它仓库里（项目外也算）有这份内容。"""
        import hashlib
        there = _git(twin.parent, "rev-parse", "HEAD:legacy/proj/credentials.env")
        absent = hashlib.sha1(b"blob 9\0NOT-THERE").hexdigest()
        assert git_show.func(there).replace(there, "H") == git_show.func(absent).replace(absent, "H")
        assert git_show.func(there[:10]).replace(there[:10], "H") == git_show.func(absent[:10]).replace(absent[:10], "H")

    def test_an_ambiguous_short_hash_does_not_list_the_candidates(self, history):
        """短 hash 撞上几个对象时，git 的报错后面跟着一张候选对象的单子（hint: 015e012 blob）。"""
        import hashlib
        seen, pair = {}, None
        for i in range(200000):
            body = f"n = {i}\n".encode()
            h = hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest()
            if h[:4] in seen:
                pair = (seen[h[:4]], body, h[:4])
                break
            seen[h[:4]] = body
        (history / "one.txt").write_bytes(pair[0])
        (history / "two.txt").write_bytes(pair[1])
        _git(history, "add", "-A")
        _git(history, "commit", "-q", "-m", "两个对象的 hash 开头四位一样")
        out = git_show.func(pair[2])
        assert "hint" not in out and " blob" not in out and "one.txt" not in out, out[:400]


# ── 只读的 git 命令超时：连它起的全部一起结束（2026-12-27 那次蓝屏以后加的）──

@pytest.mark.skipif(os.name != "nt", reason="作业对象是 Windows 的")
class TestATimeoutEndsEverythingItStarted:
    """git 照仓库的配置起别的程序（过滤器、fsmonitor、textconv）。以前超时只结束 git 自己，然后等输出管道关上：那些程序还占着
    管道，工具就永远不回；它们要是又起了 git（配置写得自己套自己），进程越起越多没有人停。

    这里的替身都是有数的：一个父进程、一个子进程，各自最多睡 60 秒就自己退；**不装任何会再带起自己的 git 配置**。"""

    def _spawner(self, tmp_path, parent_sleeps):
        """一段程序：起一个子进程（把自己的进程号写下来，睡 60 秒），自己说一句话，再睡 parent_sleeps 秒。"""
        note = tmp_path / "child.pid"
        child = f"import os, time; open({str(note)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
        code = (f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {child!r}])\n"
                f"print('main said this', flush=True)\ntime.sleep({parent_sleeps})\n")
        return note, code

    def _child(self, note):
        import time
        for _ in range(50):
            if note.exists() and note.read_text().strip():
                return int(note.read_text())
            time.sleep(0.1)
        raise AssertionError("子进程没起来")

    def test_the_time_limit_ends_the_program_and_what_it_started(self, tmp_path):
        import sys
        import time

        from src import tools_git
        from src.win_job import alive
        note, code = self._spawner(tmp_path, 60)
        start = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            tools_git._git_run([sys.executable, "-c", code], str(tmp_path), 3)
        assert time.monotonic() - start < 12, "到时间就回，不等被占着的管道"
        child = self._child(note)
        time.sleep(0.5)
        assert not alive(child), "它起的那个也结束了"

    def test_a_program_that_finished_is_not_waited_for_because_of_what_it_left(self, tmp_path):
        """git 自己按时跑完了、它留下的程序还占着输出管道：读到多少算多少，不等到超时，也不去动留下的那个。"""
        import sys
        import time

        from src import tools_git
        from src.win_job import alive
        note, code = self._spawner(tmp_path, 0)
        start = time.monotonic()
        done = tools_git._git_run([sys.executable, "-c", code], str(tmp_path), 30)
        assert time.monotonic() - start < 8 and done.returncode == 0 and done.stdout.strip() == "main said this"
        child = self._child(note)
        try:
            assert alive(child), "留下的那个没被动"
        finally:
            subprocess.run(["taskkill", "/F", "/PID", str(child)], capture_output=True, stdin=subprocess.DEVNULL)      # 刚问到的、自己起的那个

    def test_output_comes_back_the_way_it_did(self, tmp_path):
        """换了跑法，回来的东西不变：文本按 UTF-8、换行统一成 \\n；要字节就给字节；喂进去的输入收得到；退出码照给。"""
        import sys

        from src import tools_git
        text = tools_git._git_run([sys.executable, "-c", "import sys; sys.stdout.buffer.write('中文\\r\\n第二行\\r'.encode('utf-8')); sys.stderr.buffer.write('错了'.encode('utf-8')); sys.exit(3)"], str(tmp_path), 30)
        assert (text.returncode, text.stdout) == (3, "中文\n第二行\n") and "错了" in text.stderr
        raw = tools_git._git_run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()[::-1])"], str(tmp_path), 30, text=False, input=b"abc\0def")
        assert raw.stdout == b"fed\0cba" and raw.returncode == 0

    def test_git_status_comes_back_when_git_hangs_with_a_child(self, history, tmp_path, monkeypatch):
        """工具这一层：git 起了别的程序、自己不退。以前 git_status 永远不回；现在到时间说超时，起的那个也结束了。"""
        import sys
        import time

        from src import tools_git
        from src.win_job import alive
        note, code = self._spawner(tmp_path, 60)
        fake = tmp_path / "fake_git.py"
        fake.write_text(code, encoding="utf-8")
        real = tools_git._git_run
        monkeypatch.setattr(tools_git, "_GIT_LOOK", (sys.executable, str(fake)))
        monkeypatch.setattr(tools_git, "_git_run", lambda cmd, cwd, timeout, **k: real(cmd, cwd, min(timeout, 3), **k))
        start = time.monotonic()
        out = git_status.func()
        assert time.monotonic() - start < 15 and "超时" in out, out[:200]
        child = self._child(note)
        time.sleep(0.5)
        assert not alive(child)

    def test_the_read_only_tools_all_go_this_way(self):
        """只读的那几条不再直接用 subprocess.run 那一套（win_rights.git）：看源码里它们的函数体。"""
        import inspect

        from src import tools_git
        for fn in (tools_git._git_text, tools_git._git_diff, tools_git._git_status, tools_git._git_bytes, tools_git._ignored,
                   tools_git._uncovered_changes, tools_git._is_inside_git_repo, tools_git.git_log.func):
            body = inspect.getsource(fn)
            assert "win_rights.git(" not in body and "_git_run(" in body, fn.__name__
