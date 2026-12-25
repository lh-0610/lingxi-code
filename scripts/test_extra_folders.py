"""多目录工作区：项目之外、用户加进来也算「项目内」的文件夹（projects.extra_dirs → session.extra_roots → tools_common.project_roots）。

算「项目内」就少问很多次，所以分量在**绕不绕得过去**：旁边名字相近的文件夹、`..`、链接、加完以后被换成链接、隔离模式、子 Agent、别的项目的、
系统和灵犀自己的文件夹。写入走 `streaming._execute_tool`（真实入口），确认卡是假的，记下弹了几张、什么样的。
"""
import contextlib
import json
import os
import subprocess

import pytest

import src.roles as roles
from src import file_history as fh
from src import paths, projects, session, state, workspace_changes
from src import permission_modes as pm
from src import tools_common as tc
from src.claude_code import claude_code_loop as REAL_LOOP
from test_tools_fs import _CardUI, _drive, _no_real_models, bound, workspace  # noqa: F401


@pytest.fixture
def api(workspace, tmp_path):  # noqa: F811
    """项目 ws 加了一个附加目录 api。"""
    folder = tmp_path / "api"
    folder.mkdir()
    projects.add_project(str(workspace))
    sess = session.get_active()
    sess.project = state.current_project = projects.list_projects()[0]["path"]
    assert projects.add_extra_dir(sess.project, str(folder)) == ""
    return folder


@pytest.fixture
def accept(bound, monkeypatch):  # noqa: F811
    """「接受编辑」模式下真的问过权限的界面：不用问的不弹，要问的弹卡（一律不许）。"""
    class UI(_CardUI):
        def confirm_edit(self, path, diff_text, op="edit"):
            if pm.check_edit(bound, path, op):
                return True, ""
            return super().confirm_edit(path, diff_text, op)
    bound.permission_mode = "accept_edits"
    monkeypatch.setattr(pm, "current", lambda sess: "accept_edits")
    return UI(approve=False)


def junction(link, to):
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(to)], capture_output=True, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stdout


def write(path, ui, text="x"):
    return _drive("write_file", {"path": str(path), "content": text}, ui)[0]


# ── 哪些能加 ──

def test_added_ones_are_kept_with_the_project(api, workspace, tmp_path):  # noqa: F811
    project = session.get_active().project
    assert projects.extra_dirs(project) == [str(api).replace("\\", "/")]
    raw = json.loads(open(paths.projects_file(), encoding="utf-8").read())
    assert raw["projects"][0] == {"path": project, "name": "ws", "extra": projects.extra_dirs(project)}
    assert projects.remove_extra_dir(project, projects.extra_dirs(project)[0]) is True
    assert projects.extra_dirs(project) == [] and api.is_dir(), "只从名单里拿掉"
    assert projects.remove_extra_dir(project, "没有这个") is False


def test_an_older_list_and_a_broken_one_mean_none(workspace, isolated_memory):  # noqa: F811
    for extra in (None, "D:/x", {"a": 1}, [1, None, ""]):
        entry = {"path": "D:/p", "name": "p"} | ({} if extra is None else {"extra": extra})
        with open(paths.projects_file(), "w", encoding="utf-8") as f:
            json.dump({"current": None, "projects": [entry]}, f)
        assert projects.extra_dirs("D:/p") == [] and projects.extra_roots("D:/p") == []
    assert projects.extra_dirs(None) == []


def test_a_list_edited_by_hand_goes_through_the_same_rules(workspace, isolated_memory, tmp_path):  # noqa: F811
    fine = [tmp_path / f"d{i}" for i in range(7)]
    for d in fine:
        d.mkdir()
    entry = {"path": "D:/p", "name": "p", "extra": [os.environ["SystemRoot"], "C:\\", os.path.expanduser("~"), "..", *map(str, fine)]}
    with open(paths.projects_file(), "w", encoding="utf-8") as f:
        json.dump({"current": None, "projects": [entry]}, f)
    got = projects.extra_roots("D:/p")
    assert got == [os.path.realpath(d) for d in fine[:projects.EXTRA_MAX]], "不能加的写进去也没用，也不会超过上限"


def test_what_cannot_be_added(api, workspace, tmp_path):  # noqa: F811
    project = session.get_active().project
    (api / "里面").mkdir()
    (workspace / "sub").mkdir()
    file = tmp_path / "f.txt"
    file.write_text("x")
    home, env = os.path.expanduser("~"), os.environ
    for path, why in ((tmp_path / "没有", "不存在"), (file, "不存在"), ("", "不存在"), (workspace, "已经在项目里"), (workspace / "sub", "已经在项目里"),
                      (api, "已经加过"), (api / "里面", "里面"), (os.path.splitdrive(str(tmp_path))[0] + "\\", "整个盘"),
                      (home, "你的用户文件夹"), (os.path.dirname(home), "你的用户文件夹"), (env["APPDATA"], "范围太大"), (env["LOCALAPPDATA"], "范围太大"),
                      (env["SystemRoot"], "系统"), (os.path.join(env["SystemRoot"], "System32"), "系统"), (env["ProgramFiles"], "系统"),
                      (paths.memory_dir(), "灵犀自己"), (tmp_path, "灵犀自己")):
        assert why in projects.add_extra_dir(project, str(path)), path
    assert len(projects.extra_dirs(project)) == 1
    (tmp_path / "上层" / "项目").mkdir(parents=True)
    (tmp_path / "上层" / "项目 2").mkdir()
    assert "当前项目整个包在里面" in projects.extra_dir_problem(str(tmp_path / "上层" / "项目"), str(tmp_path / "上层"))
    assert "先移除那个" in projects.extra_dir_problem(project, str(tmp_path / "上层"), [str(tmp_path / "上层" / "项目")])
    assert projects.extra_dir_problem(str(tmp_path / "上层" / "项目"), str(tmp_path / "上层" / "项目 2")) == "", "名字开头一样不算在里面"


def test_lingxis_own_folder_is_refused_from_both_sides(api, tmp_path, monkeypatch):
    """能改权限规则、钩子，就能给自己放行。"""
    project, home = session.get_active().project, tmp_path / "灵犀数据"
    (home / "chat_memory" / "commands").mkdir(parents=True)
    monkeypatch.setattr(projects, "memory_dir", lambda: str(home / "chat_memory"))
    for path in (home, home / "chat_memory", home / "chat_memory" / "commands"):
        assert "灵犀自己" in projects.extra_dir_problem(project, str(path))


def test_at_most_five(api, tmp_path):
    project = session.get_active().project
    for i in range(5):
        (tmp_path / f"d{i}").mkdir()
        assert (projects.add_extra_dir(project, str(tmp_path / f"d{i}")) == "") is (i < 4)
    assert len(projects.extra_roots(project)) == 5


def test_adding_through_a_link_keeps_where_it_really_is(api, workspace, tmp_path):  # noqa: F811
    real = tmp_path / "真的"
    real.mkdir()
    junction(tmp_path / "链接", real)
    project = session.get_active().project
    assert projects.add_extra_dir(project, str(tmp_path / "链接")) == ""
    assert projects.extra_dirs(project)[-1] == str(real).replace("\\", "/")
    junction(tmp_path / "回到项目", workspace)
    assert "已经在项目里" in projects.add_extra_dir(project, str(tmp_path / "回到项目"))


# ── 算「项目内」 ──

def test_files_there_are_treated_like_the_projects(api, bound, accept):  # noqa: F811
    assert "成功" in write(api / "a.py", accept, "one\n") and "成功" in _drive("edit_file", {"path": str(api / "a.py"), "old_string": "one", "new_string": "two"}, accept)[0]
    patch = f"*** Begin Patch\n*** Add File: {api}\\b.py\n+x = 1\n*** End Patch"
    assert (api / "b.py").exists() is False
    _drive("apply_patch", {"patch": patch}, accept)
    assert (api / "b.py").read_text(encoding="utf-8").strip() == "x = 1"
    assert "成功" in _drive("make_directory", {"path": str(api / "新目录")}, accept)[0]
    assert accept.cards == [], "一张都没弹"
    asked = _CardUI(approve=False)
    assert "已拒绝" in _drive("delete_path", {"path": str(api / "a.py")}, asked)[0]
    assert [op for _p, _d, op in asked.cards] == ["delete"], "删除照旧每次问"


def test_what_is_next_to_it_still_asks(api, bound, accept, tmp_path):  # noqa: F811
    """旁边的、名字开头一样的、用 .. 走出去的、别的写法。"""
    (tmp_path / "api2").mkdir()
    (tmp_path / "别处").mkdir()
    for path in (tmp_path / "api2" / "x.txt", tmp_path / "x.txt", f"{api}\\..\\别处\\x.txt", f"{api}/../api2/x.txt", f"\\\\?\\{tmp_path}\\api2\\x.txt"):
        accept.cards.clear()
        out = write(path, accept)
        assert "已拒绝" in out and [c[2] for c in accept.cards] == ["outside"], (path, out)
    for tool, args in (("delete_path", {"path": str(tmp_path / "api2")}), ("make_directory", {"path": str(tmp_path / "api2" / "n")}),
                       ("move_path", {"source": str(api / "a"), "destination": str(tmp_path / "api2" / "a")})):
        (api / "a").write_text("x")
        before = sorted(os.listdir(tmp_path / "api2"))
        _drive(tool, args, accept)
        assert (tmp_path / "api2").is_dir() and sorted(os.listdir(tmp_path / "api2")) == before, tool
    out = _drive("apply_patch", {"patch": f"*** Begin Patch\n*** Add File: {tmp_path}\\api2\\p.py\n+x\n*** End Patch"}, accept)[0]
    assert "超出项目范围" in out and not (tmp_path / "api2" / "p.py").exists()


def test_other_ways_to_write_the_same_place(api, bound, accept):  # noqa: F811
    for path in (str(api).upper() + "\\A.TXT", str(api).replace("\\", "/") + "/./b.txt", f"{api}\\x\\..\\c.txt"):
        assert "成功" in write(path, accept), path
    assert accept.cards == [] and {p.lower() for p in os.listdir(api)} >= {"a.txt", "b.txt", "c.txt"}


@pytest.mark.parametrize("where", ["ws", "api"])
def test_a_link_that_leads_out_is_never_followed(api, bound, workspace, tmp_path, where):  # noqa: F811
    """用户点了允许也不写：卡上看到的是里面的路径，落下去却在外面。"""
    out = tmp_path / "外面"
    out.mkdir()
    (out / "old.txt").write_text("原来的", encoding="utf-8")
    junction(tmp_path / where / "j", out)
    yes = _CardUI(approve=True)
    said = write(tmp_path / where / "j" / "a.txt", yes)
    assert "指到了当前项目" in said and "附加目录" in said, said
    for tool, args in (("delete_path", {"path": str(tmp_path / where / "j" / "old.txt")}), ("make_directory", {"path": str(tmp_path / where / "j" / "d")}),
                       ("move_path", {"source": str(tmp_path / where / "j" / "old.txt"), "destination": str(tmp_path / where / "o.txt")}),
                       ("copy_path", {"source": str(out / "old.txt"), "destination": str(tmp_path / where / "j" / "c.txt")}),
                       ("apply_patch", {"patch": f"*** Begin Patch\n*** Add File: {tmp_path / where}\\j\\p.py\n+x\n*** End Patch"})):
        _drive(tool, args, yes)
    assert os.listdir(out) == ["old.txt"] and (out / "old.txt").read_text(encoding="utf-8") == "原来的"


def test_the_write_itself_checks_again(api, bound, workspace, tmp_path):  # noqa: F811
    """确认的时候还是普通文件夹，点允许之前被换成了指到外面的链接。"""
    out = tmp_path / "外面"
    out.mkdir()
    (api / "d").mkdir()

    def swap():
        (api / "d").rmdir()
        junction(api / "d", out)
    ui = _CardUI(approve=True)
    ui.on_confirm = swap
    said = write(api / "d" / "a.txt", ui)
    assert "符号链接" in said and "拒绝写入" in said and os.listdir(out) == [], said


def test_a_link_from_the_project_into_it_is_inside(api, bound, accept, workspace):  # noqa: F811
    junction(workspace / "shared", api)
    assert "成功" in write(workspace / "shared" / "a.txt", accept) and accept.cards == [] and (api / "a.txt").exists()


@pytest.mark.parametrize("which", ["它自己", "它上面那层"])
def test_swapping_it_for_a_link_later_drops_it(api, bound, accept, tmp_path, which):  # noqa: F811
    """加的时候是普通文件夹，之后它（或上层）被换成链接指到别处：不能跟着把那边也放开。"""
    project, target = bound.project, tmp_path / "别人的"
    (target / "code").mkdir(parents=True)
    if which == "它自己":
        api.rmdir()
        junction(api, target)
        probe = api / "a.txt"
    else:
        (tmp_path / "上层" / "code").mkdir(parents=True)
        assert projects.add_extra_dir(project, str(tmp_path / "上层" / "code")) == ""
        (tmp_path / "上层" / "code").rmdir()
        (tmp_path / "上层").rmdir()
        junction(tmp_path / "上层", target)
        probe = tmp_path / "上层" / "code" / "a.txt"
    assert str(target) not in " ".join(session.extra_roots())
    assert "已拒绝" in write(probe, accept) and [c[2] for c in accept.cards] == ["outside"] and not list(target.rglob("a.txt"))


def test_one_that_is_gone_is_simply_not_there(api, bound, accept):  # noqa: F811
    api.rmdir()
    assert session.extra_roots() == [] and tc.project_roots() == [fh.session_workspace()]
    assert projects.extra_dirs(bound.project), "名单里还在，回来了接着用"
    api.mkdir()
    assert session.extra_roots() == [os.path.realpath(api)]


def test_isolation_and_helpers_do_not_get_them(api, bound, accept, tmp_path):  # noqa: F811
    """隔离区只复制了主项目，附加目录是真的那份。"""
    wt = tmp_path / "隔离区"
    wt.mkdir()
    bound.worktree = str(wt)
    assert session.extra_roots() == [] and "已拒绝" in write(api / "a.txt", accept) and accept.cards[0][2] == "outside"
    bound.is_subagent = True
    try:
        assert session.extra_roots() == [] and "只能访问自己的 worktree" in write(api / "a.txt", accept)
        bound.worktree = None
        assert session.extra_roots() == [], "没有自己那份的子 Agent 更不该有"
    finally:
        bound.is_subagent, bound.worktree = False, None
    assert list(api.iterdir()) == []


def test_they_belong_to_one_project(api, bound, accept, tmp_path):  # noqa: F811
    other = tmp_path / "另一个"
    other.mkdir()
    projects.add_project(str(other))
    bound.project = state.current_project = projects.list_projects()[1]["path"]
    assert session.extra_roots() == [] and "已拒绝" in write(api / "a.txt", accept)
    bound.project = state.current_project = None
    assert session.extra_roots() == []


def test_only_the_user_can_add_one():
    """模型的工具、项目自带的文件都碰不到这份名单。"""
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    users = set()
    for base, _dirs, names in os.walk(src):
        for name in names:
            if name.endswith(".py"):
                with open(os.path.join(base, name), encoding="utf-8") as f:
                    if "add_extra_dir" in f.read():
                        users.add(os.path.relpath(os.path.join(base, name), src).replace("\\", "/"))
    assert users <= {"projects.py", "control/sessions.py"}, users


# ── 撤销 ──

def undo(sess):
    rec = fh.latest_undoable(sess.current_session_id, fh.session_workspace())
    return fh.execute_undo(rec["checkpoint_id"], session_id=sess.current_session_id, workspace=fh.session_workspace())


def test_changes_there_can_be_undone(api, bound, workspace):  # noqa: F811
    yes = _CardUI()
    (api / "a.txt").write_text("原来的", encoding="utf-8")
    write(api / "a.txt", yes, "改过的")
    _drive("move_path", {"source": str(api / "a.txt"), "destination": str(workspace / "搬来的.txt")}, yes)
    assert (workspace / "搬来的.txt").read_text(encoding="utf-8") == "改过的" and not (api / "a.txt").exists()
    _drive("delete_path", {"path": str(workspace / "搬来的.txt")}, yes)
    for want in ((False, True), (True, False), (True, False)):
        got = undo(bound)
        assert got["status"] == "ok", got
        assert ((api / "a.txt").exists(), (workspace / "搬来的.txt").exists()) == want
    assert (api / "a.txt").read_text(encoding="utf-8") == "原来的"


def test_moving_something_into_it_can_be_undone(api, bound, workspace):  # noqa: F811
    (workspace / "a.txt").write_text("x")
    _drive("move_path", {"source": str(workspace / "a.txt"), "destination": str(api / "a.txt")}, _CardUI())
    assert (api / "a.txt").exists() and undo(bound)["status"] == "ok" and (workspace / "a.txt").exists() and not (api / "a.txt").exists()


def test_undo_still_works_after_it_is_taken_off_the_list(api, bound):  # noqa: F811
    write(api / "a.txt", _CardUI())
    projects.remove_extra_dir(bound.project, projects.extra_dirs(bound.project)[0])
    assert undo(bound)["status"] == "ok" and not (api / "a.txt").exists()


def test_undo_will_not_follow_a_link_put_there_later(api, bound, tmp_path):  # noqa: F811
    (api / "d").mkdir()
    write(api / "d" / "a.txt", _CardUI(), "新的")
    out = tmp_path / "外面"
    out.mkdir()
    (out / "a.txt").write_text("新的", encoding="utf-8")
    (api / "d" / "a.txt").unlink()
    (api / "d").rmdir()
    junction(api / "d", out)
    assert undo(bound)["status"] != "ok" and (out / "a.txt").exists()


# ── 改了哪些、要不要检查 ──

def test_same_name_in_both_places_are_two_changes(api, bound, workspace):  # noqa: F811
    """一条命令把两边的 app.py 都改了。只按相对路径记的话会互相顶掉，漏掉一个的检查。"""
    for folder in (workspace, api):
        (folder / "app.py").write_text("x = 1\n")
    with workspace_changes.track_workspace_changes(str(workspace)) as changed:
        for folder in (workspace, api):
            (folder / "app.py").write_text("x = 2\n")
    there = os.path.realpath(api / "app.py")
    assert sorted(changed) == sorted([os.path.realpath(workspace / "app.py"), there])
    v = bound.verification
    assert sorted(v["code_dirty_files"]) == sorted(["app.py", there.replace("\\", "/")]) and not v["outside_files"]
    assert v["dirty_abs"]["app.py"] == os.path.realpath(workspace / "app.py")
    write(str(api).upper() + "/APP.PY", _CardUI(), "x = 3\n")
    assert len(v["code_dirty_files"]) == 2, "写文件的工具和命令记成同一个名字"


def test_checking_one_place_does_not_cover_the_other(api, bound, workspace):  # noqa: F811
    from src import verification
    write(api / "app.py", _CardUI(), "x = 1\n")
    v = bound.verification
    verification.mark_tests(v, True, root=str(workspace))
    verification.mark_diff_reviewed(v, root=str(workspace))
    assert verification.gaps_from_state(v), "测试只在主项目跑过"
    verification.mark_tests(v, True, root=str(api))
    verification.mark_diff_reviewed(v, root=str(api))
    assert not verification.gaps_from_state(v)


# ── 告诉模型 ──

def test_the_model_is_told(api, bound):  # noqa: F811
    (api / "CLAUDE.md").write_text("接口都要写日志", encoding="utf-8")
    text = roles.get_system_prompt()
    assert text.count(f"- `{os.path.realpath(api)}`") == 1 and "接口都要写日志" in text and "以项目规则为准" in text
    assert "接口都要写日志" in _drive("get_project_instructions", {"path": str(api)}, _CardUI())[0]
    projects.remove_extra_dir(bound.project, projects.extra_dirs(bound.project)[0])
    assert "附加目录" not in roles.get_system_prompt()


def test_long_rules_there_do_not_push_out_everything(api, bound):  # noqa: F811
    (api / "CLAUDE.md").write_text("开头\n\n" + "很长的规则\n\n" * 9000, encoding="utf-8")
    plain = len(roles.get_system_prompt())
    projects.remove_extra_dir(bound.project, projects.extra_dirs(bound.project)[0])
    assert plain - len(roles.get_system_prompt()) < roles._EXTRA_RULES_MAX + 600


def test_its_hooks_do_not_run(api, bound):  # noqa: F811
    from src import hooks
    (api / ".lingxi").mkdir()
    (api / ".lingxi" / "hooks.json").write_text(json.dumps({"PreToolUse": [{"match": "*", "run": "echo x"}]}), encoding="utf-8")
    assert hooks.project_path(bound.project) != hooks.project_path(str(api))
    out = write(api / "a.txt", _CardUI())
    assert "成功" in out and "钩子" not in out


# ── 工具：路径落在哪个目录，就在哪个目录里干活 ──

def git(at, *args):
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", *args], cwd=at, capture_output=True, text=True,
                          encoding="utf-8", stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture
def repos(api, bound, workspace):  # noqa: F811
    """项目和附加目录各是一个仓库，里面都有 app.py。"""
    for at in (workspace, api):
        (at / "app.py").write_text(f"where = '{at.name}'\n", encoding="utf-8")
        git(at, "init", "-q")
        git(at, "config", "user.name", "t")
        git(at, "config", "user.email", "t@t")
        git(at, "add", ".")
        git(at, "commit", "-q", "-m", f"{at.name} 的第一次提交")
    return workspace, api


def call(tool, **args):
    return _drive(tool, args, _CardUI())[0]


def test_diff_and_log_run_in_the_folder_the_path_is_in(repos, bound):  # noqa: F811
    ws, api = repos
    (api / "app.py").write_text("changed = 1\n", encoding="utf-8")
    (api / "new.py").write_text("n = 1\n", encoding="utf-8")
    for path in (str(api), str(api / "app.py"), str(api).upper()):
        out = call("git_diff", path=path)
        assert "+changed = 1" in out and out.startswith("（下面的路径从附加目录"), out
    both = call("git_diff")
    assert both.startswith("工作区干净") and f"`{os.path.realpath(api)}`（2 个文件）" in both, "项目这边干净，但不能让模型以为都看过了"
    assert "api 的第一次提交" in call("git_log", path=str(api)) and "ws 的第一次提交" in call("git_log")
    assert "超出项目范围" in call("git_diff", path=str(api.parent)) and "超出项目范围" in call("git_log", path=str(api) + "/..")


def test_reading_the_diff_there_settles_only_there(repos, bound):  # noqa: F811
    from src import verification
    ws, api = repos
    v = bound.verification
    for at in (ws, api):
        write(at / "app.py", _CardUI(), "x = 2\n")
    call("git_diff")
    waiting = lambda: [p for p in ("app.py", str(os.path.realpath(api / "app.py")).replace("\\", "/"))  # noqa: E731
                       if not any(verification.covers(r, v["dirty_abs"][p]) for r in v["diff_roots"])]
    assert waiting() == [str(os.path.realpath(api / "app.py")).replace("\\", "/")]
    call("git_diff", path=str(api / "app.py"))
    assert waiting() == []


def test_hints_name_the_file_there_not_the_projects(repos, bound):  # noqa: F811
    ws, api = repos
    (api / "big.py").write_text("x = 1\n" * 5000, encoding="utf-8")
    out = call("git_diff", path=str(api))
    want = os.path.realpath(api / "big.py").replace("\\", "/")
    assert f'git_diff(path="{want}"' in out and call("git_diff", path=want, max_chars=60000).count("+x = 1") == 5000


def test_status_lists_every_one(repos, bound, tmp_path):  # noqa: F811
    ws, api = repos
    (api / "new.py").write_text("n")
    plain = tmp_path / "不是仓库"
    plain.mkdir()
    projects.add_extra_dir(bound.project, str(plain))
    out = call("git_status")
    assert out.count("## ") >= 2 and "?? new.py" in out.split("══")[2] and "?? new.py" not in out.split("══")[0] and out.rstrip().endswith("不是 git 仓库。")


def test_staging_and_committing_there(repos, bound, monkeypatch):  # noqa: F811
    from src.tools_git import build_git_write_confirmation as card
    from src.tools_git import git_commit, git_stage, git_unstage
    ws, api = repos
    for at in (ws, api):
        (at / "app.py").write_text("x = 9\n")
    both = git_stage.invoke({"paths": [str(api / "app.py"), "app.py"]})
    assert "分开来做" in both and git(api, "diff", "--cached", "--name-only") == git(ws, "diff", "--cached", "--name-only") == ""
    there = {"paths": [str(api / "app.py")]}
    assert f"仓库：{os.path.realpath(api)}（附加目录）" in card("git_stage", there) and "仓库：" not in card("git_stage", {"paths": ["app.py"]})
    git_stage.invoke(there)
    git_unstage.invoke(there)
    assert git(api, "diff", "--cached", "--name-only") == ""
    git_stage.invoke(there)
    asked = card("git_commit", {"message": "改接口", "repo": str(api)})
    assert f"仓库：{os.path.realpath(api)}（附加目录）" in asked and "app.py" in asked
    assert "暂存区为空" in git_commit.invoke({"message": "改接口"}), "没说在哪提交就是项目"
    git_commit.invoke({"message": "改接口", "repo": str(api)})
    assert "改接口" in git(api, "log", "--oneline") and "改接口" not in git(ws, "log", "--oneline") and git(ws, "status", "--short").strip() == "M app.py"
    for repo in (str(api.parent), str(api) + "/..", "C:\\"):
        assert "只能在项目或附加目录里提交" in git_commit.invoke({"message": "别处", "repo": repo}) and "暂存区为空" in card("git_commit", {"message": "别处", "repo": repo})


def test_code_map_and_friends(repos, bound):  # noqa: F811
    ws, api = repos
    (api / "svc").mkdir()
    (api / "svc" / "pay.py").write_text("def charge():\n    return 1\n", encoding="utf-8")
    (api / "tests").mkdir()
    (api / "tests" / "test_pay.py").write_text("from svc.pay import charge\n\n\ndef test_charge():\n    assert charge() == 1\n", encoding="utf-8")
    out = call("code_map", path=str(api))
    assert "svc/pay.py" in out and "charge" in out and "附加目录" in out and "svc/pay.py" not in call("code_map")
    found = call("find_tests", path=str(api / "svc" / "pay.py"))
    assert f'run_tests("{os.path.realpath(api)}/tests/test_pay.py")'.replace("\\", "/") in found
    assert "test_pay.py" in call("related_files", path=str(api / "svc" / "pay.py"))
    for tool in ("code_map", "find_tests", "related_files", "check_code"):
        assert "超出项目范围" in call(tool, path=str(api) + "2") and "超出项目范围" in call(tool, path=str(api.parent)), tool


def test_tests_run_over_there(repos, bound):  # noqa: F811
    """在那边跑：导入、配置都是那边的；义务也记在那边。"""
    ws, api = repos
    for at, ok in ((ws, True), (api, True)):
        (at / "pytest.ini").write_text("[pytest]\n")
        (at / "test_app.py").write_text(f"import os, app\n\n\ndef test_where():\n    assert app.where == '{at.name}' == os.path.basename(os.getcwd())\n")
    v = bound.verification
    assert "1 " in call("run_tests", path=str(api / "test_app.py")) and v["tests_roots"] == [os.path.realpath(api)] and v["tests_passed"] is True
    assert "1 " in call("run_tests", path="test_app.py") and os.path.realpath(ws) in v["tests_roots"] and v["tests_passed"] is True
    assert "分开跑" in call("run_tests", path=f"test_app.py {api / 'test_app.py'}")
    assert "超出项目范围" in call("run_tests", path=str(api.parent))
    state.shell_cwd = str(api)                        # cd 过去以后不带路径
    try:
        call("run_tests")
        assert v["evidence"][-1]["cwd"] == os.path.realpath(api) or os.path.samefile(v["evidence"][-1]["cwd"], api)
        call("run_tests", path="test_app.py")          # 指到项目里的，回项目跑
        assert os.path.samefile(v["evidence"][-1]["cwd"], ws) and v["tests_passed"] is True
    finally:
        state.shell_cwd = None


def test_the_record_before_a_tool_runs_says_where(repos, bound):  # noqa: F811
    ws, api = repos
    there, here = os.path.realpath(api), str(tc._project_cwd())
    for tool, args, want in (("write_file", {"path": str(api / "a")}, there), ("write_file", {"path": "a"}, here), ("run_tests", {"path": str(api)}, there),
                             ("git_stage", {"paths": [str(api / "a")]}, there), ("git_commit", {"message": "x", "repo": str(api)}, there),
                             ("git_commit", {"message": "x"}, here), ("run_command", {"command": f"echo {api}"}, here), ("write_file", {"path": None}, here),
                             ("git_stage", {"paths": [None]}, here), ("x", None, here)):
        assert tc.tool_work_root(tool, args) == want, (tool, args)


def test_definitions_there_use_its_own_server(repos, bound, monkeypatch):  # noqa: F811
    """附加目录里的文件交给以那边为根的语言服务器；项目那台不重启。"""
    from src import lsp_client as lsp
    ws, api = repos
    made = []

    class Server:
        running = _initialized = True

        def __init__(self, cmd, group):
            self.root, self._proc = str(lsp._get_project_root()), type("P", (), {"pid": 1})
            made.append(self.root)

        def definition(self, full, line, col, timeout):
            return [{"uri": "file:///" + full.replace("\\", "/"), "range": {"start": {"line": 0, "character": 0}}}]

        def shutdown(self):
            made.append("关了")
    monkeypatch.setattr(lsp, "_servers", {})
    monkeypatch.setattr(lsp, "_LspServer", Server)
    monkeypatch.setattr(lsp, "_find_server", lambda: "x")
    for _ in range(2):
        assert lsp.definition("where", str(ws / "app.py"), 1)[0]["file"] == "app.py"
        assert os.path.samefile(lsp.definition("where", str(api / "app.py"), 1)[0]["file"], api / "app.py")
    assert [os.path.normcase(m) for m in made] == [os.path.normcase(str(ws)), os.path.normcase(os.path.realpath(api))]


def test_explorers_can_read_there_but_nobody_can_write(repos, bound, tmp_path):  # noqa: F811
    ws, api = repos
    child = session.Session()
    child.is_subagent, child.project, child.worktree = True, str(ws), str(ws)
    child.also_reads = tuple(session.extra_roots(bound))
    session.bind_thread(child)
    try:
        assert tc._subagent_path_rejection(str(api / "app.py")) == "" and tc._subagent_path_rejection(str(tmp_path / "x")) and session.extra_roots() == []
        child.also_reads = ()
        assert tc._subagent_path_rejection(str(api / "app.py"))
    finally:
        session.bind_thread(bound)
    from src.tools_explore import EXPLORE_TOOL_NAMES
    assert not {"write_file", "edit_file", "apply_patch", "run_command", "delete_path", "move_path", "copy_path", "make_directory"} & set(EXPLORE_TOOL_NAMES)
    assert str(api) in roles.get_explore_system_prompt(str(ws), (str(api),))


def test_claude_code_gets_them(repos, bound):  # noqa: F811
    from src import claude_code
    ws, api = repos
    base = {"mode": "manual", "skip_permissions": False, "model": "", "system_prompt_file": ""}
    assert claude_code._build_claude_cmd(**base, extra_dirs=session.extra_roots())[-2:] == ["--add-dir", os.path.realpath(api)]
    assert "--add-dir" not in claude_code._build_claude_cmd(**base) and str(os.path.realpath(api)) in roles.get_external_agent_context()


def test_a_path_written_from_the_project_still_lands_there(repos, bound):  # noqa: F811
    """../api/app.py：从项目根算是对的，原样交给那边的 git 就错了。"""
    ws, api = repos
    (api / "app.py").write_text("changed = 1\n", encoding="utf-8")
    assert "+changed = 1" in call("git_diff", path="../api/app.py") and "api 的第一次提交" in call("git_log", path="../api/app.py")


def test_definitions_without_a_server(repos, bound, monkeypatch):  # noqa: F811
    pytest.importorskip("jedi")
    from src import lsp_client as lsp
    ws, api = repos
    monkeypatch.setattr(lsp, "_servers", {})
    monkeypatch.setattr(lsp, "_find_server", lambda: None)
    (api / "svc").mkdir()
    (api / "svc" / "pay.py").write_text("def charge():\n    return 1\n", encoding="utf-8")
    (api / "deep" / "er").mkdir(parents=True)
    (api / "deep" / "er" / "use.py").write_text("from svc.pay import charge\n\ncharge()\n", encoding="utf-8")
    assert "pay.py" in call("find_definition", name="charge", path=str(api / "deep" / "er" / "use.py"))


def test_the_record_on_disk_says_where(repos, bound):  # noqa: F811
    from src import run_records
    ws, api = repos
    bound.active_run_id = "run-x"
    run_records.begin_operation(bound, tool="write_file", tool_call_id="c1", args={"path": str(api / "a.txt")})
    files = [os.path.join(base, n) for base, _d, names in os.walk(paths.memory_dir()) for n in names if "inflight" in os.path.join(base, n)]
    ops = [op for f in files for op in json.loads(open(f, encoding="utf-8").read())["operations"]]
    assert [op["work_root"] for op in ops if op["tool_call_id"] == "c1"] == [os.path.realpath(api)]


def test_the_ones_started_from_here_are_told(repos, bound, monkeypatch):  # noqa: F811
    from src import agent, claude_code
    from src.agent_result import AgentResult
    from src.tools_explore import explore
    seen, there = {}, os.path.realpath(repos[1])

    def loop(ui):
        child = session.current_session()
        seen["explore"] = (tuple(child.also_reads), there in child.system_prompt_override)
        return AgentResult("completed")
    monkeypatch.setattr(agent, "agent_loop", loop)
    explore.invoke({"question": "后端在哪收款"})
    assert seen["explore"] == ((there,), True)

    def build(**given):
        seen["claude"] = given["extra_dirs"]
        raise RuntimeError("到这里就够了")
    monkeypatch.setattr(claude_code, "_build_claude_cmd", build)
    with contextlib.suppress(Exception):
        REAL_LOOP(_CardUI())
    assert seen["claude"] == [there]
