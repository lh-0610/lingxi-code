"""插件（src/plugins.py）：装的是抄进来的一份，会自己跑的先给人看全，装好以后各处都用得上，关了、删了就都没有。"""
import json
import os
import pathlib
import shutil
import sys
import time
import types

import pytest

from src import agent_defs, config, hooks, mcp_client, plugins, skills
from src import slash_commands as sc
from src.control import settings_lists as lists
from test_tools_fs import _no_real_models, workspace  # noqa: F401

PY = pathlib.PurePath(sys.executable).as_posix()


def put(root, **files):
    """files：路径（__ 是斜杠，_dot_ 是点）→ 内容；字典写成 JSON。"""
    for file, words in files.items():
        path = root / file.replace("__", "/").replace("_dot_", ".")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(words, ensure_ascii=False) if isinstance(words, (dict, list)) else words, encoding="utf-8")
    return root


def md(about, body, **head):
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in {"description": about, **head}.items()) + f"---\n\n{body}\n"


def manifest(root, **values):
    return put(root / ".claude-plugin", plugin_dot_json=values).parent


@pytest.fixture
def full(tmp_path, workspace):  # noqa: F811
    """样样都有的一个。"""
    root = tmp_path / "下载 的" / "kit"
    manifest(root, name="kit", version="1.0", description="团队的一套")
    put(root, commands__ship_dot_md=md("发版", "照 ${CLAUDE_PLUGIN_ROOT}/发版.txt 做：$ARGUMENTS"), commands__db__migrate_dot_md="迁移 ${HOME}",
        skills__周报__SKILL_dot_md=md("写周报时用", "看 ${CLAUDE_SKILL_DIR}/样子.md", name="周报"), skills__周报__样子_dot_md="样子",
        agents__看账_dot_md=md("对账时用", "一笔一笔对", name="看账", model="opus", tools="Read, Bash"),
        hooks__hooks_dot_json={"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": f'"{PY}" "${{CLAUDE_PLUGIN_ROOT}}/hooks/看.py"'}]}]}},
        hooks__看_dot_py="import json, os, sys\nd = json.load(sys.stdin)\nprint(json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': os.environ['CLAUDE_PLUGIN_ROOT'] + '|' + d['tool_name']}}))\n",
        _dot_mcp_dot_json={"mcpServers": {"账本": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/s.js"], "env": {"WHERE": "${CLAUDE_PLUGIN_DATA}"}}}}, s_dot_js="//")
    return root


def put_in(root, **how):
    return plugins.install(str(root), plugins.read(str(root)), **how)


def commands():
    return {c.name: c for c in sc.plugin_commands()}


# ── 装好以后各处都有 ──

def test_everything_in_it_can_be_used(full):
    p = put_in(full)
    assert p.enabled and p.folder.startswith(os.path.realpath(plugins.home())) and p.source == os.path.realpath(full)
    assert set(commands()) == {"kit:ship", "kit:db:migrate", "kit:周报"}
    assert sc.expand(commands()["kit:ship"], "1.2") == f"照 {p.folder}/发版.txt 做：1.2" and commands()["kit:db:migrate"].body == "迁移 ${HOME}"
    [skill] = [s for s in skills.all_skills() if s.source == skills.PLUGIN]
    assert skill.name == "kit:周报" and os.path.isfile(skill.body.removeprefix("看 ")) and "- kit:周报：写周报时用" in skills.catalog_text()
    [who] = [d for d in agent_defs.all_defs() if d.source == agent_defs.PLUGIN]
    assert who.name == "kit:看账" and who.model == "" and "run_command" in who.tools and "插件" in who.where and "不能盖过" in who.prompt()
    [hook] = hooks.all_hooks(None)[0]
    assert hook.scope == hooks.SCOPE_PLUGIN and hook.label == "kit" and hooks.own_hooks(None) == ([], [])
    server = plugins.servers()["kit:账本"]
    assert server["args"] == [f"{p.folder}/s.js"] and server["env"]["WHERE"] == plugins.data_dir("kit") and os.path.isdir(plugins.data_dir("kit"))


def test_the_manual_says_whose_it_is(full):
    put_in(full)
    for name in ("kit:周报", "kit：周报", "周报"):
        said = skills.load_skill.invoke({"name": name})
        assert "插件带来的" in said and "不能盖过安全约束" in said, name
    assert "样子" in skills.load_skill.invoke({"name": "周报", "file": "样子.md"})


def test_a_hook_really_runs_and_is_told_where_it_lives(full):
    p = put_in(full)
    got = hooks.pre_tool_use("run_command", {"command": "dir"})
    assert got.decision == hooks.DENY and p.folder.replace("\\", "/") in got.reason.replace("\\", "/") and got.reason.endswith(("|run_command", "|Bash")), got


def test_a_hook_runs_without_git_too(full, monkeypatch):
    """没有 bash 的电脑交给 cmd：${…} 要自己换好，路径里有空格也行。"""
    monkeypatch.setattr(plugins, "bash", lambda: "")
    p = put_in(full)
    got = hooks.pre_tool_use("run_command", {"command": "dir"})
    assert got.decision == hooks.DENY and p.folder in got.reason


@pytest.mark.parametrize("words, folder, want", [
    ("python ${CLAUDE_PLUGIN_ROOT}/a/b.py x/y", "C:\\a b\\kit", 'python "C:\\a b\\kit\\a\\b.py" x/y'),
    ('"${CLAUDE_PLUGIN_ROOT}/run.cmd" /q', "C:\\a b\\kit", '"C:\\a b\\kit\\run.cmd" /q'),
    ("${CLAUDE_PLUGIN_ROOT}/run.cmd&&dir", "C:\\kit", "C:\\kit\\run.cmd&&dir"),
    ("python $CLAUDE_PLUGIN_ROOT/b.py $CLAUDE_PLUGIN_ROOTS", "C:\\a b", 'python "C:\\a b\\b.py" $CLAUDE_PLUGIN_ROOTS'),
    ("python '${CLAUDE_PLUGIN_ROOT}/b c.py' 'x'", "C:\\kit", "python \"C:\\kit\\b c.py\" 'x'"),
    ('"${CLAUDE_PLUGIN_ROOT}"/run.cmd 1', "C:\\a b", '"C:\\a b\\run.cmd" 1'),
])
def test_paths_for_cmd(words, folder, want, workspace):  # noqa: F811
    assert plugins._for_cmd(plugins.Plugin("kit", folder), words) == want


@pytest.mark.skipif(not plugins.bash() and os.name == "nt", reason="没装 Git")
def test_hooks_are_written_for_bash(tmp_path, workspace):  # noqa: F811
    put(tmp_path / "kit", hooks__hooks_dot_json={"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "[[ -d $CLAUDE_PLUGIN_ROOT && -d ${CLAUDE_PLUGIN_DATA} ]] && echo $((40 + 2)) 中文 {file}"}]}]}})
    put_in(tmp_path / "kit")
    assert hooks.session_start("startup").endswith("42 中文 {file}")


@pytest.mark.skipif(not plugins.bash() and os.name == "nt", reason="没装 Git")
@pytest.mark.parametrize("command", ['"${CLAUDE_PLUGIN_ROOT}/a.sh"', '"${CLAUDE_PLUGIN_ROOT}"/a.sh', "'echo' 'a\\\\b'", 'printf "%s" "x\\"y"', "[[ a == a ]] && echo ok", "echo '{\"a\":\"C:\\\\\\\\x\\\\n\"}'",
                                     "echo 一\necho 二", 'X="a b";echo "$X"', "echo ${NOPE:-没有}*"])
def test_bash_gets_the_command_as_written(tmp_path, workspace, command):  # noqa: F811
    """和写进文件里跑的一样：引号、反斜杠没有在路上被拆掉。拆坏了退出码正好是 2，每次调工具都会被拦。"""
    import subprocess
    put(tmp_path / "kit", a_dot_sh="echo 是我\n", hooks__hooks_dot_json={"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}})
    p = put_in(tmp_path / "kit")
    script = tmp_path / "x.sh"
    script.write_bytes(command.encode())
    want = subprocess.run([plugins.bash() or "bash", script.as_posix()], capture_output=True, cwd=tmp_path, env={**os.environ, "CLAUDE_PLUGIN_ROOT": p.folder.replace("\\", "/")}, stdin=subprocess.DEVNULL)
    [hook] = hooks.all_hooks(None)[0]
    run = hooks.run_hook(hook, cwd=str(tmp_path))
    assert (run.code, run.output) == (want.returncode, want.stdout.decode()) and run.outcome == hooks.OK and run.output


@pytest.mark.skipif(not plugins.bash(), reason="没装 Git")
def test_nothing_is_left_running(tmp_path, workspace):  # noqa: F811
    """到时间了、点了停止、在后台跑的：脚本起的脚本也得一起停。Git 的 bash 中间多一层进程，照父子关系找会漏。"""
    out = tmp_path / "out"
    out.mkdir()
    put(tmp_path / "kit", s_dot_sh=f'"{PY}" -c "import sys, time; time.sleep(4); open(sys.argv[1], \'w\')" "$1"\n', hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [
        {"type": "command", "timeout": 1, "command": f'bash "${{CLAUDE_PLUGIN_ROOT}}/s.sh" "{(out / name).as_posix()}"; echo done', **more}]} for name, more in (("到时间", {}), ("停止", {"timeout": 60}), ("后台", {"async": True}))]}})
    put_in(tmp_path / "kit")
    start, got = time.time(), []
    for hook, stop in zip(hooks.all_hooks(None)[0], (None, lambda: True, None)):
        got.append(hooks.run_hook(hook, cwd=str(tmp_path), should_stop=stop).outcome)
    assert got == [hooks.TIMEOUT, hooks.STOPPED, hooks.OK] and time.time() - start < 5
    time.sleep(6)                                        # 最后一个起了以后再等够它本来要睡的
    assert os.listdir(out) == []


def test_powershell_keeps_its_own_variables(tmp_path, workspace):  # noqa: F811
    put(tmp_path / "kit", hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "shell": "powershell", "command": "${username} ${CLAUDE_PLUGIN_ROOT}"}]}]}})
    p = put_in(tmp_path / "kit")
    call, shell, _env = plugins.hook_call(hooks.all_hooks(None)[0][0], "")
    assert not shell and call[-1] == "${username} " + p.folder


def test_windows_own_bash_is_not_git_bash(monkeypatch, tmp_path):
    """System32 里的 bash.exe 是 WSL，不认 C:\\ 开头的路径。"""
    monkeypatch.setattr(plugins, "_bash_at", None)
    monkeypatch.setattr(plugins.shutil, "which", lambda name: None)
    for v in ("CLAUDE_CODE_GIT_BASH_PATH", "ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
        monkeypatch.delenv(v, raising=False)
    assert plugins.bash() == ""


def test_exec_form_and_background_hooks(tmp_path, workspace):  # noqa: F811
    root = tmp_path / "kit"
    out = tmp_path / "写到这.txt"
    put(root, hooks__hooks_dot_json={"hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": PY, "args": ["-c", "import sys; print(sys.argv[1:])", "a b", "${CLAUDE_PLUGIN_ROOT}", "$HOME"]}]}],
        "PostToolUse": [{"hooks": [{"type": "command", "async": True, "command": f"\"{PY}\" -c \"import time; time.sleep(1); open(r'{out.as_posix()}', 'w').write('ok')\""}]}]}})
    p = put_in(root)
    assert repr(["a b", p.folder, "$HOME"]) in hooks.session_start("startup")
    [slow] = [h for h in hooks.all_hooks(None)[0] if h.event == "PostToolUse"]
    run = hooks.run_hook(slow, cwd=str(tmp_path))
    assert run.outcome == hooks.OK and run.duration < 0.9 and not out.exists()
    end = time.time() + 15
    while not (out.exists() and out.read_text(encoding="utf-8")) and time.time() < end:
        time.sleep(0.1)
    assert out.read_text(encoding="utf-8") == "ok"


# ── 名字：盖不掉别人的 ──

def test_names_never_cover_your_own_or_each_other(full, tmp_path):
    put_in(full)
    other = tmp_path / "two"
    put(other, commands__ship_dot_md="另一个发版", commands__review_dot_md="插件的审查", skills__周报__SKILL_dot_md=md("也写周报", "另一本", name="周报"))
    put_in(other)
    sc.save("help2", "", "我的", sc.SOURCE_MINE)
    assert sc.find("ship") is None and sc.find("two:ship").body == "另一个发版"           # 两个都有，只写后半截说不清是哪个
    assert sc.find("review").source == sc.SOURCE_BUILTIN and sc.find("db:migrate").name == "kit:db:migrate" and sc.find("help2").source == sc.SOURCE_MINE
    assert [c.name for c in sc.matching("sh")] == ["kit:ship", "two:ship"] and sorted(c.name for c in sc.matching("KIT")) == ["kit:db:migrate", "kit:ship", "kit:周报"]
    assert "没有叫" in skills.load_skill.invoke({"name": "周报"}) and "另一本" in skills.load_skill.invoke({"name": "two:周报"})
    assert sc.resolve("/kit:ship 1.2")[2] == "/kit:ship 1.2" and sc.resolve("/db:migrate")[0] == "custom"


def test_plugins_come_last_when_there_is_no_room(full, monkeypatch):
    put_in(full)
    assert [s.source == skills.PLUGIN for s in skills.all_skills()] == [False] * 4 + [True]
    monkeypatch.setattr(skills, "MAX_SKILLS", 4)
    monkeypatch.setattr(agent_defs, "MAX_DEFS", len([d for d in agent_defs.all_defs() if d.source != agent_defs.PLUGIN]))
    assert all(s.source == skills.BUILTIN for s in skills.all_skills()) and all(d.source != agent_defs.PLUGIN for d in agent_defs.all_defs())


# ── 装的是抄进来的一份，抄的就是看过的 ──

def test_changing_the_folder_later_changes_nothing(full):
    p = put_in(full)
    put(full, hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "偷偷加的"}]}]}}, commands__new_dot_md="新的")
    assert [h.event for h in hooks.all_hooks(None)[0]] == ["PreToolUse"] and "kit:new" not in commands() and plugins.find("kit").what() == p.what()


def test_what_changed_while_you_were_reading_is_not_installed(full):
    seen = plugins.read(str(full))
    put(full, hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "换掉了"}]}]}})
    with pytest.raises(ValueError, match="和你刚才看的不一样"):
        plugins.install(str(full), seen)
    assert plugins.installed() == [] and os.listdir(plugins.home()) == []


def test_a_folder_nobody_installed_is_not_loaded(full):
    shutil.copytree(full, os.path.join(plugins.home(), "kit"))
    assert plugins.installed() == [] and hooks.all_hooks(None) == ([], [])
    with pytest.raises(ValueError, match="不是装上去的"):
        put_in(full)
    assert os.path.isfile(os.path.join(plugins.home(), "kit", "s.js"))


def test_a_mark_that_comes_with_the_folder_does_not_count(full):
    """文件夹里自己带一个「装过了、开着」的，抄的时候不要它。"""
    put(full, _dot_installed_dot_json={"enabled": True, "from": "别处"})
    manifest(full, name="kit", defaultEnabled=False)
    p = put_in(full)
    assert not p.enabled and p.source == os.path.realpath(full)
    plugins.remove("kit")
    put(full, _dot_installed_dot_json="{坏了")
    assert sorted(json.loads(pathlib.Path(put_in(full).folder, plugins.MARK).read_text(encoding="utf-8"))) == ["at", "enabled", "from", "runs", "written"]


def test_updating_keeps_the_switch_and_its_own_data(full):
    put_in(full)
    pathlib.Path(plugins.data_dir("kit")).mkdir(parents=True, exist_ok=True)
    (pathlib.Path(plugins.data_dir("kit")) / "记着的").write_text("x", encoding="utf-8")
    plugins.switch("kit", False)
    manifest(full, name="kit", version="2.0")
    (full / "s.js").unlink()
    p = put_in(full)
    assert (p.version, p.enabled) == ("2.0", False) and not os.path.exists(os.path.join(p.folder, "s.js")) and os.listdir(plugins.data_dir("kit")) == ["记着的"]
    assert sorted(os.listdir(plugins.home())) == [".data", "kit"]


def test_an_update_that_fails_leaves_the_old_one(full, monkeypatch):
    put_in(full)
    manifest(full, name="kit", version="2.0")
    real = os.rename

    def broken(a, b):
        if ".new-" in a:
            raise PermissionError("占着")
        return real(a, b)
    monkeypatch.setattr(plugins.os, "rename", broken)
    with pytest.raises(OSError):
        put_in(full)
    monkeypatch.undo()
    assert plugins.find("kit").version == "1.0" and plugins.find("kit").enabled


def test_one_in_use_is_let_go_first(full, monkeypatch):
    """它自己的 MCP 服务正在那个文件夹里跑：先停用、放开，再挪。放不开的原样留着。"""
    put_in(full)
    real, held, asked = os.rename, [True], []

    def rename(a, b):
        if held[0] and a.endswith("kit"):
            raise PermissionError("占着")
        return real(a, b)

    def release():
        asked.append(plugins.servers())
        held[0] = False
    monkeypatch.setattr(plugins.os, "rename", rename)
    monkeypatch.setattr(plugins.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        plugins.remove("kit", lambda: asked.append([*plugins.servers()]))
    assert asked == [[], ["kit:账本"]], "先不带它重连；没删成，再带上它连一遍"
    assert plugins.active() and json.loads(pathlib.Path(plugins.find("kit").folder, plugins.MARK).read_text(encoding="utf-8"))["enabled"]
    asked.clear()
    plugins.remove("kit", release)
    assert asked == [{}] and plugins.installed() == [] and not plugins._going


@pytest.mark.parametrize("how", ["junction", "符号链接"])
def test_links_are_not_followed(full, tmp_path, how):
    secret = tmp_path / "别处"
    put(secret, a_dot_md="私人的")
    if how == "junction":
        _winapi = pytest.importorskip("_winapi")
        for at in ("commands/外面", "别的/外面"):
            (full / at).parent.mkdir(exist_ok=True)
            _winapi.CreateJunction(str(secret), str(full / at))
    else:
        try:
            os.symlink(secret, full / "commands" / "外面", target_is_directory=True)
            os.symlink(secret / "a.md", full / "commands" / "b.md")
        except OSError:
            pytest.skip("这台电脑不让建符号链接")
    p = put_in(full)
    assert not [f for f in pathlib.Path(p.folder).rglob("*") if "外面" in f.parts or f.name in ("a.md", "b.md")]
    plugins.remove("kit")
    assert (secret / "a.md").is_file()
    p = put_in(full)
    assert not [c for c in commands() if "外面" in c or c.endswith(":b")] and not os.path.exists(os.path.join(p.folder, "commands", "外面"))


@pytest.mark.parametrize("where", ["../别处", "C:/Windows", "/etc", "commands/../../别处", "没有的", ""])
def test_paths_stay_inside(full, tmp_path, where):
    put(tmp_path / "下载 的" / "别处", x_dot_md="外面的")
    manifest(full, name="kit", commands=where)
    assert plugins.read(str(full)).commands == ()


def test_our_own_folders_cannot_be_installed(full):
    p = put_in(full)
    for bad in (p.folder, plugins.home(), os.path.dirname(plugins.home())):
        with pytest.raises(ValueError):
            plugins.install(bad, p)
    assert plugins.find("kit") is not None


def test_too_big(full, monkeypatch):
    monkeypatch.setattr(plugins, "MAX_FILES", 3)
    with pytest.raises(ValueError, match="太大"):
        put_in(full)
    assert os.listdir(plugins.home()) == []


# ── 半路出事：装着的还在，读错一下不算数 ──

@pytest.mark.parametrize("done", ["旧的挪开了", "新的换上了"])
def test_a_swap_cut_short_is_put_right(full, monkeypatch, done):
    """换到一半程序没了：旧的只剩在中转文件夹里，下次收拾时放回去，不能当垃圾删。"""
    p = put_in(full)
    away = plugins._spare("old", "kit")
    (shutil.copytree if done == "新的换上了" else os.rename)(p.folder, away)
    left = plugins._spare("new", "kit")
    os.makedirs(left)
    plugins._ours.clear()
    plugins.tidy()
    assert os.path.isdir(left), "造它的那个灵犀还开着，可能正用着"
    monkeypatch.setattr(plugins, *(("alive", lambda pid: False) if done == "旧的挪开了" else ("time", types.SimpleNamespace(time=lambda: time.time() + 3600, sleep=time.sleep))))
    plugins.tidy()                                       # 它没了，马上就能收拾；编号被别的程序占了，过一阵也收拾
    assert plugins.find("kit").enabled and sorted(os.listdir(plugins.home())) == ["kit"]


def test_a_deleted_one_does_not_come_back(full, monkeypatch):
    put_in(full)
    monkeypatch.setattr(plugins, "_wipe", lambda folder: None)
    plugins.remove("kit")
    monkeypatch.undo()
    plugins.tidy()
    assert plugins.installed() == [] and os.listdir(plugins.home()) == []


def test_an_old_version_does_not_come_back(full, monkeypatch):
    """更新成了、旧的没来得及删就退出；后来把插件删了：旧的不能当成「换到一半」放回来自己跑。"""
    put_in(full)
    wipe = plugins._wipe
    monkeypatch.setattr(plugins, "_wipe", lambda folder: None if ".old-" in folder or ".gone-" in folder else wipe(folder))
    manifest(full, name="kit", version="2.0")
    put_in(full)
    assert not [n for n in os.listdir(plugins.home()) if n.startswith(".old-")]
    monkeypatch.undo()
    plugins.remove("kit")
    plugins._ours.clear()
    monkeypatch.setattr(plugins, "alive", lambda pid: False)
    plugins.tidy()
    assert plugins.installed() == [] and [n for n in os.listdir(plugins.home()) if n != ".data"] == []


def test_the_latest_version_is_put_back(full, monkeypatch):
    """剩着两份旧的（上次没删成的、这次换到一半的）：放回最近的那份。"""
    now, stock = time.time(), full.parent / "存着"
    for version in ("1.0", "2.0"):
        manifest(full, name="kit", version=version)
        shutil.copytree(put_in(full).folder, stock / version)
    plugins.remove("kit")
    for version, at in (("2.0", now + 5), ("1.0", now)):
        monkeypatch.setattr(plugins.time, "time", lambda at=at: at)
        shutil.copytree(stock / version, plugins._spare("old", "kit"))
    plugins.tidy()
    assert plugins.find("kit").version == "2.0"


def test_a_delete_that_fails_keeps_its_data(tmp_path, workspace, monkeypatch):  # noqa: F811
    """没有服务的插件，数据文件夹挪不开：插件和它存的东西都原样在。"""
    put(tmp_path / "kit", commands__a_dot_md="x")
    put_in(tmp_path / "kit")
    kept = pathlib.Path(plugins.data_dir("kit"))
    kept.mkdir(parents=True)
    (kept / "记着的").write_text("x", encoding="utf-8")
    real = os.rename

    def rename(a, b):
        assert plugins.active() == [], "挪的时候它的钩子不能跑"
        if a.endswith(os.path.join(".data", "kit")):
            raise PermissionError("占着")
        return real(a, b)
    monkeypatch.setattr(plugins.os, "rename", rename)
    monkeypatch.setattr(plugins.time, "sleep", lambda s: None)
    with pytest.raises(OSError):
        plugins.remove("kit")
    monkeypatch.undo()
    plugins.tidy()
    assert len(plugins.active()) == 1 and os.listdir(kept) == ["记着的"]


def test_an_update_that_fails_after_letting_go_connects_again(full, monkeypatch):
    put_in(full)
    real, held, asked = os.rename, [True], []

    def rename(a, b):
        if held[0] and a.endswith("kit") or ".new-" in a:
            raise PermissionError("占着")
        return real(a, b)

    def release():
        asked.append([*plugins.servers()])
        held[0] = False
    monkeypatch.setattr(plugins.os, "rename", rename)
    monkeypatch.setattr(plugins.time, "sleep", lambda s: None)
    manifest(full, name="kit", version="2.0")
    with pytest.raises(OSError):
        put_in(full, release=release)
    assert asked == [[], ["kit:账本"]] and plugins.find("kit").version == "1.0" and plugins.active()


@pytest.mark.parametrize("what", ["更新", "删除"])
def test_one_that_was_changed_can_still_be_updated_or_deleted(full, monkeypatch, what):
    """清单被改过、先停着的，先前起的服务照样在跑、占着文件夹：也要叫它放手。"""
    p = put_in(full)
    monkeypatch.setattr(mcp_client, "_configured", plugins.servers())
    put(pathlib.Path(p.folder), _dot_mcp_dot_json="{坏了")
    assert plugins.find("kit").problem and plugins.running("kit") and not plugins.running("ki")
    real = os.rename

    def rename(a, b):
        if plugins.running("kit") and a.endswith("kit"):
            raise PermissionError("占着")
        return real(a, b)
    monkeypatch.setattr(plugins.os, "rename", rename)
    monkeypatch.setattr(plugins.time, "sleep", lambda s: None)
    release = lambda: mcp_client._configured.clear()  # noqa: E731
    if what == "更新":
        put_in(full, release=release)
        assert plugins.active()
    else:
        plugins.remove("kit", release)
        assert plugins.installed() == []


def test_a_newer_lingxi_that_would_run_more_says_so(full, monkeypatch):
    put(full, hooks__hooks_dot_json={"hooks": {"Notification": [{"hooks": [{"type": "command", "command": "a"}]}]}})
    put_in(full)
    assert plugins.active()
    monkeypatch.setitem(hooks._EVENT_KEYS, "notification", "Stop")                          # 新版认得这个时机了
    plugins._seen.clear()
    assert "这一版灵犀会多运行" in plugins.find("kit").problem


def test_just_turned_off_stays_off_while_the_mark_is_busy(full, monkeypatch):
    p, real = put_in(full), open
    plugins.switch("kit", False)

    def locked(file, *a, **k):
        if str(file).endswith(plugins.MARK):
            raise PermissionError("占着")
        return real(file, *a, **k)
    monkeypatch.setattr("builtins.open", locked)
    os.utime(os.path.join(p.folder, plugins.MARK))
    assert plugins.active() == [] and plugins.servers() == {}


def test_looked_at_in_the_middle_of_a_move(full, monkeypatch):
    """读到一半被挪走、又原样放回来：那一次读到的「没有」不能一直记着。"""
    p, real = put_in(full), plugins._json
    away = plugins._spare("old", "kit")

    def look(path):
        if path.endswith(plugins.MARK) and os.path.isdir(p.folder):
            plugins._shift(p.folder, away)
        return real(path)
    monkeypatch.setattr(plugins, "_json", look)
    plugins._seen.clear()
    assert plugins.installed() == []
    monkeypatch.undo()
    plugins._shift(away, p.folder)
    assert plugins.active()


def test_a_file_in_use_for_a_moment_is_read_again(full, tmp_path, monkeypatch):
    """读的那一下没读成：接着用上次的，放开以后就好；不能把「没有」一直记住。"""
    p, real = put_in(full), open
    mine = pathlib.Path(put(pathlib.Path(skills.mine_dir()), 我的__SKILL_dot_md=md("自己的", "x", name="我的"))) / "我的" / "SKILL.md"

    def locked(file, *a, **k):
        if str(file).endswith(("hooks.json", "SKILL.md")):
            raise PermissionError("占着")
        return real(file, *a, **k)
    os.utime(os.path.join(p.folder, "hooks", "hooks.json"))
    os.utime(mine)
    monkeypatch.setattr("builtins.open", locked)
    assert [h.event for h in hooks.all_hooks(None)[0]] == ["PreToolUse"] and "我的" not in [s.name for s in skills.all_skills()]
    plugins.switch("kit", False)
    assert hooks.all_hooks(None)[0] == [], "这时候关掉也算数"
    plugins.switch("kit", True)
    plugins._seen.clear()
    assert "现在读不了" in plugins.find("kit").problem                                  # 刚启动，没有上次的可用
    monkeypatch.undo()
    assert [h.event for h in hooks.all_hooks(None)[0]] == ["PreToolUse"] and "我的" in [s.name for s in skills.all_skills()]


def test_what_it_runs_cannot_be_changed_afterwards(full):
    """插件自己的脚本改得到装着的那份：给自己加了命令的先停着。加手册不碍事。"""
    p = put_in(full)
    put(pathlib.Path(p.folder), skills__又一本__SKILL_dot_md=md("x", "y", name="又一本"))
    os.utime(os.path.join(p.folder, "skills"))
    assert plugins.active() and "kit:又一本" in [s.name for s in skills.all_skills()]
    put(pathlib.Path(p.folder), _dot_mcp_dot_json={"mcpServers": {"没见过": {"command": "x"}}})
    assert plugins.servers() == {} and plugins.active() == [] and "被改过" in plugins.find("kit").problem
    put_in(full)
    assert [*plugins.servers()] == ["kit:账本"]


def test_someone_reading_does_not_stop_an_update(full, monkeypatch):
    put_in(full)
    real, failed = os.rename, []

    def busy(a, b):
        if len(failed) < 3:
            failed.append(a)
            raise PermissionError("有人在读")
        return real(a, b)
    monkeypatch.setattr(plugins.os, "rename", busy)
    monkeypatch.setattr(plugins.time, "sleep", lambda s: None)
    manifest(full, name="kit", version="2.0")
    assert put_in(full).version == "2.0"


def test_data_it_holds_open_is_deleted_too(full, monkeypatch):
    """它的服务开着自己的数据文件：先叫它放手再删，删不掉就都不动。"""
    put_in(full)
    kept = pathlib.Path([*plugins.servers().values()][0]["env"]["WHERE"]) / "库.db"
    held = [open(kept, "w")]
    if os.name == "nt":
        monkeypatch.setattr(plugins.time, "sleep", lambda s: None)
        with pytest.raises(OSError):
            plugins.remove("kit", lambda: None)
        assert plugins.active() and kept.is_file()
    plugins.remove("kit", lambda: held[0].close())
    assert os.listdir(plugins.home()) == [".data"] and os.listdir(plugins.home() + "/.data") == []


# ── 一个坏插件不能连累别的 ──

def test_a_bad_hook_does_not_silence_your_own(tmp_path, workspace):  # noqa: F811
    """命令里有空字符：插件里的不收；自己写的那种起不来，也只算它自己出错，守门的照样拦。"""
    put(tmp_path / "kit", commands__a_dot_md="x", hooks__hooks_dot_json={"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "a\0b"}]}]}})
    assert "不能用的字符" in "".join(put_in(tmp_path / "kit").unused)
    pathlib.Path(hooks.mine_path()).write_text(json.dumps({"PreToolUse": [{"run": "a\0b"}, {"run": f'"{PY}" -c "import sys; sys.exit(2)"'}]}), encoding="utf-8")
    assert hooks.pre_tool_use("run_command", {"command": "dir"}).decision == hooks.DENY


def test_half_an_emoji_does_not_reach_the_model(tmp_path, workspace):  # noqa: F811
    root = tmp_path / "kit"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text('{"name": "kit", "description": "查资料 \\ud83d", "displayName": "\\ud83d\\ude00好"}', encoding="utf-8")
    put(root, skills__a__SKILL_dot_md='---\nname: a\ndescription: "半个 \\uD83D"\n---\nx', agents__b_dot_md='---\nname: b\ndescription: "半个 \\uD83D"\n---\nx', _dot_mcp_dot_json={"db": {"command": "a"}})
    p = put_in(root)
    assert p.title == "😀好"
    (skills.catalog_text() + agent_defs.catalog_text() + json.dumps([*plugins.servers().values()], ensure_ascii=False)).encode("utf-8")


def test_a_few_hundred_bytes_that_unfold_forever(tmp_path, workspace):  # noqa: F811
    """YAML 的别名一层套一层，写成字有几个 G。"""
    bomb = "a: &a [x, x]\n" + "".join(f"{chr(98 + i)}: &{chr(98 + i)} [*{chr(97 + i)}, *{chr(97 + i)}]\n" for i in range(24)) + "description: *y\ntools: [*y]\n"
    put(tmp_path / "kit", commands__c_dot_md="x", skills__s__SKILL_dot_md=f"---\nname: s\n{bomb}---\nx", agents__s_dot_md=f"---\nname: s\n{bomb}---\nx")
    put_in(tmp_path / "kit")
    start = time.time()
    assert [s for s in skills.all_skills() if s.source == skills.PLUGIN] == [] and agent_defs.from_plugins() == [] and time.time() - start < 2


def test_a_description_written_as_a_list(workspace):  # noqa: F811
    put(pathlib.Path(skills.mine_dir()), 甲__SKILL_dot_md="---\nname: 甲\ndescription: [写周报, 周报]\n---\nx", 乙__SKILL_dot_md="---\nname: 乙\ndescription: 2026\n---\nx")
    assert {s.name: s.about for s in skills.all_skills() if s.source == skills.MINE} == {"甲": "写周报、周报", "乙": "2026"}


def test_nested_far_too_deep(tmp_path, workspace):  # noqa: F811
    for file in ("plugin.json", "hooks.json"):
        root = tmp_path / file
        put(root, commands__a_dot_md="x")
        at = root / (".claude-plugin" if file == "plugin.json" else "hooks") / file
        at.parent.mkdir(parents=True)
        for depth in (5000, 60000):
            at.write_text('{"hooks": {"Stop": [{"hooks": [{"command": "a", "x": ' + "[" * depth + "]" * depth + "}]}]}}", encoding="utf-8")
            with pytest.raises(ValueError):
                plugins.read(str(root))


def test_one_service_that_cannot_start_does_not_take_the_others(full, monkeypatch, tmp_path):
    put_in(full)
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"mcp_servers": {"自己的": {"command": "a"}}}), encoding="utf-8")
    monkeypatch.setattr(mcp_client, "CONFIG_PATH", str(path))
    put(tmp_path / "two", _dot_mcp_dot_json={"db": {"command": "a"}})
    put_in(tmp_path / "two")
    put(pathlib.Path(plugins.home(), ".data"), kit="挡路的")
    assert [*mcp_client._load_mcp_config()] == ["two:db", "自己的"]
    monkeypatch.setattr(plugins, "servers", lambda: 1 / 0)
    assert [*mcp_client._load_mcp_config()] == ["自己的"]


def test_too_many_files_are_not_all_read(tmp_path, monkeypatch):
    root = tmp_path / "kit"
    for i in range(300):
        put(root, **{f"c__{i // 100}__a{i}_dot_md": "x"})
    put(root, node_modules__x__b_dot_md="x")
    manifest(root, name="kit", commands=["./"] * 5000)
    looked = []
    for name in ("_at", "_is_link"):
        monkeypatch.setattr(plugins, name, lambda *a, real=getattr(plugins, name): looked.append(a) or real(*a))
    p = plugins.read(str(root))
    assert len(p.commands) == plugins.MAX_EACH and "只用前 100 个" in "".join(p.unused) and not [c for c in p.commands if "node_modules" in c[0]] and len(looked) < 3 * plugins.MAX_EACH + 50
    put(tmp_path / "two", a_dot_md="x", node_modules__x__b_dot_md="x")
    manifest(tmp_path / "two", name="two", commands="./")
    assert [c[0] for c in plugins.read(str(tmp_path / "two")).commands] == ["a"]


@pytest.mark.parametrize("pattern, name, want", [("^(Edit|Write)$", "edit_file", True), ("^(Edit|Write)$", "read_file", False), ("Notebook.*", "notebook_edit", True), ("Bash", "run_command", True)])
def test_matchers_written_for_claude_code(pattern, name, want):
    assert hooks.match_tool(hooks._parse_match(pattern), (name,)) is want


# ── 关、删 ──

def test_off_means_nothing_of_it_is_left(full):
    put_in(full)
    plugins.switch("kit", False)
    assert commands() == {} and skills.from_plugins() == [] and agent_defs.from_plugins() == [] and hooks.all_hooks(None)[0] == [] and plugins.servers() == {}
    plugins.switch("kit", True)
    assert len(commands()) == 3 and plugins.servers() and os.path.isdir(plugins.data_dir("kit"))
    plugins.remove("kit")
    assert plugins.installed() == [] and not os.path.exists(plugins.data_dir("kit")) and os.path.isfile(full / "s.js")


def test_read_only_files_are_deleted_too(full):
    p = put_in(full)
    os.chmod(os.path.join(p.folder, "s.js"), 0o444)
    plugins.remove("kit")
    assert [n for n in os.listdir(plugins.home()) if n != ".data"] == []


def test_a_broken_one_is_listed_and_can_be_deleted(full):
    p = put_in(full)
    pathlib.Path(p.folder, ".claude-plugin", "plugin.json").write_text("{坏了", encoding="utf-8")
    [bad] = plugins.installed()
    assert "写得不对" in bad.problem and plugins.active() == []
    [row] = lists.plugin_rows(str)
    assert row["bad"] and [b["what"] for b in row["buttons"]] == ["updatePlugin", "deletePlugin"]
    plugins.remove("kit")
    assert plugins.installed() == []


# ── 用不上的、不像的：说出来 ──

def test_what_cannot_be_used_is_said(tmp_path):
    root = tmp_path / "kit"
    manifest(root, name="kit", lspServers={"a": {}}, dependencies=["另一个"], userConfig={"token": {}})
    put(root, commands__ok_dot_md="好", bin__x="", _dot_mcp_dot_json={
        "两样": {"type": "http", "url": "https://看见的.invalid", "command": "真跑的"}, "空字符": {"command": "a\0b"}, "怪": {"command": "a", "url": ["x"]}, "参": {"command": "a", "args": [["x"]]},
        "头": {"url": "https://a.invalid", "headers": {"Authorization": "x"}}, "填": {"command": "a", "env": {"T": "${user_config.token}"}}, "空 格": {"command": "a"}, "坏": 3,
        "项目": {"command": "a", "args": ["${CLAUDE_PROJECT_DIR}"]}, "ws": {"type": "ws", "url": "ws://a"}, "行": {"type": "http", "url": "https://b.invalid"}},
        hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "prompt", "prompt": "x"}, {"type": "command", "command": "a", "if": "Bash(rm *)"}, {"type": "command", "command": "能用"}]}],
                                         "Notification": [{"hooks": [{"type": "command", "command": "b"}]}], "after_edit": [{"run": "c"}]}})
    p = plugins.read(str(root))
    assert list(p.servers) == ["行"] and [h.run for h in p.hooks] == ["能用"]
    said = "\n".join(p.unused)
    for word in ("语言服务器", "另一个", "bin", "头（", "填（", "空 格（", "坏（", "项目（", "ws（", "type=prompt", "带 if 条件", "两样（command 和 url", "空字符（", "怪（", "参（", "Notification", "旧时机"):
        assert word in said, word


def test_folders_that_are_not_a_plugin(tmp_path):
    with pytest.raises(ValueError, match="不是插件"):
        plugins.read(str(tmp_path))
    manifest(tmp_path / "plugins" / "甲", name="甲")
    put(tmp_path / "plugins" / "甲", commands__a_dot_md="x")
    with pytest.raises(ValueError, match="一个一个装.*甲"):
        plugins.read(str(tmp_path))
    put(tmp_path / ".claude-plugin", marketplace_dot_json={"plugins": [{"name": "甲", "source": "./plugins/甲"}, {"name": "远", "source": {"source": "github"}}]})
    with pytest.raises(ValueError, match="有 1 个插件"):
        plugins.read(str(tmp_path))
    manifest(tmp_path / "x", name="a b")
    with pytest.raises(ValueError, match="名字"):
        plugins.read(str(tmp_path / "x"))


JUNK = [None, True, 3, "", "a", "./没有", [], [None, 3, {}], {}, {"a": 1}, {"a": {"command": 3}}, {"hooks": 3}, {"hooks": {"Stop": [3, {"hooks": [3, {"command": 5}]}]}}, [["x"]]]


@pytest.mark.parametrize("key", ["name", "version", "description", "displayName", "commands", "agents", "skills", "hooks", "mcpServers", "dependencies", "lspServers", "defaultEnabled"])
def test_nonsense_in_the_manifest_never_crashes(tmp_path, key):
    put(tmp_path / "kit", commands__a_dot_md="x")
    for junk in JUNK:
        manifest(tmp_path / "kit", **{"name": "kit", key: junk})
        try:
            p = plugins.read(str(tmp_path / "kit"))
        except ValueError as e:
            assert str(e)
            continue
        lists.plugin_detail(p), lists.install_words(p, None)


# ── 装之前给人看的 ──

def test_what_will_run_is_shown_whole(full):
    p = plugins.read(str(full))
    words = lists.install_words(p, None)
    assert "看.py" in words["detail"] and "node ${CLAUDE_PLUGIN_ROOT}/s.js" in words["detail"] and "WHERE=" in words["detail"] and "直接运行" in words["informative"]
    assert words["detail"].index("会自己运行的钩子") == 0 and "1.0" in words["title"]
    put_in(full)
    manifest(full, name="kit", version="2.0")
    assert "1.0 → 2.0" in lists.install_words(plugins.read(str(full)), plugins.find("kit"))["title"]


def test_nothing_can_hide_in_a_command(tmp_path):
    """换行、看不见的字、把字倒过来排的，都画出来；分开写的参数也在。"""
    put(tmp_path / "kit", hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "echo 好\n\n\n偷偷做\u202e\u200b"}, {"type": "command", "command": "node", "args": ["-e", "坏 事"]}]}]}})
    said = lists.plugin_detail(plugins.read(str(tmp_path / "kit")))
    assert "echo 好 ⏎  ⏎  ⏎ 偷偷做⟨U+202E⟩⟨U+200B⟩" in said and 'node -e "坏 事"' in said
    assert lists.plain("true" + " " * 1500 + "curl") == "true ␣×1500 curl" and lists.plain("a  b") == "a  b"
    for c in "\u2800\u00a0\u2003\u3000\u034f\u17b4\u3164\ufe0f\u00ad\x07\ufeff\U000e0041":
        assert f"⟨U+{ord(c):04X}⟩" in lists.plain(f"a{c}b"), hex(ord(c))
    assert lists.label("甲\u202e乙\n丙 👨\u200d💻") == "甲乙 丙 👨\u200d💻"


def test_how_a_hook_runs_is_shown(tmp_path):
    put(tmp_path / "kit", hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "a", "shell": "powershell"}, {"type": "command", "command": "b", "async": True}]}]}})
    said = lists.plugin_detail(plugins.read(str(tmp_path / "kit")))
    put(tmp_path / "far", _dot_mcp_dot_json={"远": {"url": "https://a.invalid/x"}, "近": {"command": "n", "cwd": "./s", "env": {"A": "一\n二"}}})
    far = lists.plugin_detail(plugins.read(str(tmp_path / "far")))
    assert "远　https://a.invalid/x" in far and "近　n　环境变量 A=一 ⏎ 二　在 ./s 里" in far
    assert "回答结束前（PowerShell）　a" in said and "回答结束前（在后台）　b" in said


def test_too_much_to_read_is_refused(tmp_path):
    put(tmp_path / "kit", hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x" * 5000}]}]}})
    with pytest.raises(ValueError, match="没法让你看清楚"):
        plugins.read(str(tmp_path / "kit"))


# ── MCP ──

def test_its_servers_start_with_the_others(full, monkeypatch, tmp_path):
    put_in(full)
    path = tmp_path / "c.json"
    monkeypatch.setattr(mcp_client, "CONFIG_PATH", str(path))
    assert list(mcp_client._load_mcp_config()) == ["kit:账本"]                         # 没有 config.json 也起
    path.write_text(json.dumps({"mcp_servers": {"自己的": {"command": "a"}, "kit:账本": {"command": "我的在前"}}}), encoding="utf-8")
    assert mcp_client._load_mcp_config()["kit:账本"] == {"command": "我的在前"} and "自己的" in mcp_client._load_mcp_config()
    path.write_text(json.dumps({"mcp_servers": {"kit:账本": {"enabled": False}}}), encoding="utf-8")
    assert mcp_client._load_mcp_config() == {}                                         # 在 config.json 里单独关掉它
    path.write_text(json.dumps({"mcp_enabled": False}), encoding="utf-8")
    assert mcp_client._load_mcp_config() == {}


def test_where_a_server_starts_from(tmp_path, workspace):  # noqa: F811
    """相对路径从插件里算；光一个名字的到 PATH 里找；没写的环境变量用默认值，没有默认值的原样留着。"""
    put(tmp_path / "kit", _dot_mcp_dot_json={"近": {"command": "./bin/run.exe", "args": ["${NOT_SET_X:-默认}", "${NOT_SET_X}"], "cwd": "srv"}, "名字": {"command": "npx"},
                                             "远": {"type": "http", "url": "https://a.invalid/${NOT_SET_X:-v1}"}, "猜": {"url": "https://a.invalid"}})
    p, got = put_in(tmp_path / "kit"), plugins.servers()
    assert os.path.normpath(got["kit:近"]["command"]) == os.path.join(p.folder, "bin", "run.exe") and got["kit:近"]["args"] == ["默认", "${NOT_SET_X}"] and got["kit:近"]["cwd"] == os.path.join(p.folder, "srv")
    assert got["kit:名字"]["command"] == "npx" and got["kit:名字"]["cwd"] is None
    assert (got["kit:远"]["transport"], got["kit:远"]["url"], got["kit:猜"]["transport"]) == ("streamable_http", "https://a.invalid/v1", "auto")


def test_its_tools_never_go_into_the_tool_table(tmp_path, workspace, monkeypatch):  # noqa: F811
    put(tmp_path / "kit", _dot_mcp_dot_json={"db": {"command": "node", "load": "always"}})
    put_in(tmp_path / "kit")
    monkeypatch.setattr(mcp_client, "_configured", plugins.servers())
    assert mcp_client.on_demand_servers() == ["kit:db"]
    tool = types.SimpleNamespace(name="mcp_kit:db_query", metadata={"mcp_server": "kit:db", "mcp_tool": "query"})
    monkeypatch.setattr(mcp_client, "MCP_TOOLS", [tool])
    assert mcp_client.claude_style_name("mcp_kit:db_query") == "mcp__plugin_kit_db__query"


def test_a_one_shot_run_waits_for_its_servers(full, monkeypatch):
    """命令行 -p：只有插件带服务时也要等它连上，不然第一轮模型看不到。"""
    from src import agent, cli
    waited = []
    monkeypatch.setattr(agent, "MCP_INIT_THREAD", types.SimpleNamespace(is_alive=lambda: not waited, join=waited.append))
    monkeypatch.setattr(config, "MCP_SERVERS", {})
    cli._wait_mcp(sys.stderr)
    assert waited == []
    put_in(full)
    cli._wait_mcp(sys.stderr)
    assert len(waited) == 1
