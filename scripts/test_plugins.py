"""插件（src/plugins.py）：装的是抄进来的一份，会自己跑的先给人看全，装好以后各处都用得上，关了、删了就都没有。"""
import json
import os
import pathlib
import sys
import time
import types

import pytest

from src import agent_defs, config, config_apply, hooks, mcp_client, plugins, session, skills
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
    server = plugins.servers()["kit-账本"]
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
])
def test_paths_for_cmd(words, folder, want, workspace):  # noqa: F811
    assert plugins._for_cmd(plugins.Plugin("kit", folder), words) == want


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
    put(other, commands__ship_dot_md="另一个发版", commands__review_dot_md="插件的审查")
    put_in(other)
    sc.save("help2", "", "我的", sc.SOURCE_MINE)
    assert sc.find("ship") is None and sc.find("two:ship").body == "另一个发版"           # 两个都有，只写后半截说不清是哪个
    assert sc.find("review").source == sc.SOURCE_BUILTIN and sc.find("db:migrate").name == "kit:db:migrate" and sc.find("help2").source == sc.SOURCE_MINE
    assert [c.name for c in sc.matching("sh")] == ["kit:ship", "two:ship"] and sorted(c.name for c in sc.matching("KIT")) == ["kit:db:migrate", "kit:ship", "kit:周报"]
    assert sc.resolve("/kit:ship 1.2")[2] == "/kit:ship 1.2" and sc.resolve("/db:migrate")[0] == "custom"


def test_plugins_come_last_when_there_is_no_room(full, monkeypatch):
    put_in(full)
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
    import shutil
    shutil.copytree(full, os.path.join(plugins.home(), "kit"))
    assert plugins.installed() == [] and hooks.all_hooks(None) == ([], [])
    with pytest.raises(ValueError, match="不是装上去的"):
        put_in(full)
    assert os.path.isfile(os.path.join(plugins.home(), "kit", "s.js"))


def test_a_mark_that_comes_with_the_folder_does_not_count(full):
    """文件夹里自己带一个「装过了、开着」的，抄的时候不要它。"""
    put(full, _dot_installed_dot_json={"enabled": True, "from": "别处"})
    manifest(full, name="kit", defaultEnabled=False)
    assert not put_in(full).enabled and plugins.find("kit").source == os.path.realpath(full)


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
        plugins.remove("kit", lambda: asked.append("没放开"))
    assert plugins.find("kit").enabled
    plugins.remove("kit", release)
    assert asked == ["没放开", {}] and plugins.installed() == []


def test_links_are_not_followed(full, tmp_path):
    secret = tmp_path / "别处"
    put(secret, a_dot_md="私人的")
    try:
        os.symlink(secret, full / "commands" / "外面", target_is_directory=True)
        os.symlink(secret / "a.md", full / "commands" / "b.md")
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(secret), str(full / "commands" / "外面"))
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


# ── 关、删 ──

def test_off_means_nothing_of_it_is_left(full):
    put_in(full)
    plugins.switch("kit", False)
    assert commands() == {} and skills.from_plugins() == [] and agent_defs.from_plugins() == [] and hooks.all_hooks(None)[0] == [] and plugins.servers() == {}
    plugins.switch("kit", True)
    assert len(commands()) == 3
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
    assert "读不了" in bad.problem and plugins.active() == []
    [row] = lists.plugin_rows(str)
    assert row["bad"] and [b["what"] for b in row["buttons"]] == ["updatePlugin", "deletePlugin"]
    plugins.remove("kit")
    assert plugins.installed() == []


# ── 用不上的、不像的：说出来 ──

def test_what_cannot_be_used_is_said(tmp_path):
    root = tmp_path / "kit"
    manifest(root, name="kit", lspServers={"a": {}}, dependencies=["另一个"], userConfig={"token": {}})
    put(root, commands__ok_dot_md="好", bin__x="", _dot_mcp_dot_json={
        "头": {"url": "https://a.invalid", "headers": {"Authorization": "x"}}, "填": {"command": "a", "env": {"T": "${user_config.token}"}}, "空 格": {"command": "a"}, "坏": 3,
        "项目": {"command": "a", "args": ["${CLAUDE_PROJECT_DIR}"]}, "ws": {"type": "ws", "url": "ws://a"}, "行": {"type": "http", "url": "https://b.invalid"}},
        hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "prompt", "prompt": "x"}, {"type": "command", "command": "a", "if": "Bash(rm *)"}, {"type": "command", "command": "能用"}]}],
                                         "Notification": [{"hooks": [{"type": "command", "command": "b"}]}], "after_edit": [{"run": "c"}]}})
    p = plugins.read(str(root))
    assert list(p.servers) == ["行"] and [h.run for h in p.hooks] == ["能用"]
    said = "\n".join(p.unused)
    for word in ("语言服务器", "另一个", "bin", "头（", "填（", "空 格（", "坏（", "项目（", "ws（", "type=prompt", "带 if 条件", "Notification", "旧时机"):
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


def test_too_much_to_read_is_refused(tmp_path):
    put(tmp_path / "kit", hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x" * 5000}]}]}})
    with pytest.raises(ValueError, match="没法让你看清楚"):
        plugins.read(str(tmp_path / "kit"))


# ── MCP ──

def test_its_servers_start_with_the_others(full, monkeypatch, tmp_path):
    put_in(full)
    path = tmp_path / "c.json"
    monkeypatch.setattr(mcp_client, "CONFIG_PATH", str(path))
    assert list(mcp_client._load_mcp_config()) == ["kit-账本"]                         # 没有 config.json 也起
    path.write_text(json.dumps({"mcp_servers": {"自己的": {"command": "a"}, "kit-账本": {"command": "我的在前"}}}), encoding="utf-8")
    assert mcp_client._load_mcp_config()["kit-账本"] == {"command": "我的在前"} and "自己的" in mcp_client._load_mcp_config()
    path.write_text(json.dumps({"mcp_enabled": False}), encoding="utf-8")
    assert mcp_client._load_mcp_config() == {}


def test_its_tools_never_go_into_the_tool_table(tmp_path, workspace, monkeypatch):  # noqa: F811
    put(tmp_path / "kit", _dot_mcp_dot_json={"db": {"command": "node", "load": "always"}})
    put_in(tmp_path / "kit")
    monkeypatch.setattr(mcp_client, "_configured", plugins.servers())
    assert mcp_client.on_demand_servers() == ["kit-db"]
    tool = types.SimpleNamespace(name="mcp_kit-db_query", metadata={"mcp_server": "kit-db", "mcp_tool": "query"})
    monkeypatch.setattr(mcp_client, "MCP_TOOLS", [tool])
    assert mcp_client.claude_style_name("mcp_kit-db_query") == "mcp__plugin_kit_db__query"
