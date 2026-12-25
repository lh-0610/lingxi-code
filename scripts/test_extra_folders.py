"""多目录工作区：项目之外、用户加进来也算「项目内」的文件夹（projects.extra_dirs → session.extra_roots → tools_common.project_roots）。

算「项目内」就少问很多次，所以分量在**绕不绕得过去**：旁边名字相近的文件夹、`..`、链接、加完以后被换成链接、隔离模式、子 Agent、别的项目的、
系统和灵犀自己的文件夹。写入走 `streaming._execute_tool`（真实入口），确认卡是假的，记下弹了几张、什么样的。
"""
import json
import os
import subprocess

import pytest

import src.roles as roles
from src import file_history as fh
from src import paths, projects, session, state, workspace_changes
from src import permission_modes as pm
from src import tools_common as tc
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
    (out / "old.txt").write_text("原来的")
    junction(tmp_path / where / "j", out)
    yes = _CardUI(approve=True)
    said = write(tmp_path / where / "j" / "a.txt", yes)
    assert "指到了当前项目" in said and "附加目录" in said, said
    for tool, args in (("delete_path", {"path": str(tmp_path / where / "j" / "old.txt")}), ("make_directory", {"path": str(tmp_path / where / "j" / "d")}),
                       ("move_path", {"source": str(tmp_path / where / "j" / "old.txt"), "destination": str(tmp_path / where / "o.txt")}),
                       ("copy_path", {"source": str(out / "old.txt"), "destination": str(tmp_path / where / "j" / "c.txt")}),
                       ("apply_patch", {"patch": f"*** Begin Patch\n*** Add File: {tmp_path / where}\\j\\p.py\n+x\n*** End Patch"})):
        _drive(tool, args, yes)
    assert os.listdir(out) == ["old.txt"] and (out / "old.txt").read_text() == "原来的"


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
