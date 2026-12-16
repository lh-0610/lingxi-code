"""2026-12-15 项目审查的回归：钩子 / MCP / 子 Agent / Git 工具 / 恢复锚点 / 项目文件清单。

编号对应审查记录里的条目（S1、S2、S6、S7、S8、S9、S10、V6、R5、R6、D6）；S3 在 test_claude_code_plan.py。
"""
import asyncio
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from src import code_graph, hooks, mcp_client, state, subagent, tools_git, workspace_anchor, worktree
from src import session as _session
from src.agent_result import AgentResult

ON_WINDOWS = pytest.mark.skipif(os.name != "nt", reason="cmd 的引号规则")


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=str(cwd),
                          check=True, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL).stdout


def _write(root, rel, text):
    path = os.path.join(str(root), *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path


@pytest.fixture
def repo(project_dir, monkeypatch):
    monkeypatch.setattr(worktree, "_WORKTREES", {})      # 故意留下没清掉的隔离区：别漏进别的测试
    _git(project_dir, "init", "-q")
    # 用户机器上可能全局改过；这里要的是 git 的默认值
    _git(project_dir, "config", "core.quotepath", "true")
    _write(project_dir, "app.py", "x = 1\n")
    _git(project_dir, "add", ".")
    _git(project_dir, "commit", "-qm", "init")
    return project_dir


# ── S1 钩子命令里的文件名 ──────────────────────────────────

@pytest.fixture
def argv_hook(project_dir, isolated_memory, monkeypatch):
    """一个把收到的参数原样记下来的「改完文件后」钩子；返回 跑一次(模板, 文件名) → (结果, 参数列表)。"""
    monkeypatch.setattr(state, "stop_flag", False)
    script = _write(project_dir, "show_args.py",
                    "import json,sys\nopen('args.json','w',encoding='utf-8').write(json.dumps(sys.argv[1:]))\n")
    exe = subprocess.list2cmdline([sys.executable, script])

    def run(template, name):
        out = os.path.join(str(project_dir), "args.json")
        if os.path.exists(out):
            os.remove(out)
        r = hooks.run_hook(hooks.Hook(event=hooks.AFTER_EDIT, run=template.replace("SHOW", exe)),
                           cwd=str(project_dir), file=os.path.join(str(project_dir), *name.split("/")))
        return r, json.load(open(out, encoding="utf-8")) if os.path.exists(out) else None
    return run


@ON_WINDOWS
@pytest.mark.parametrize("name", ["a&b.txt", "a&sub/pwn&.txt", "a^b.txt", "a!b!.txt", "a(b).txt", "a b&c.txt",
                                  "x&calc&.txt", "a;b,c=d.txt", "说明 (1).txt"])
@pytest.mark.parametrize("template", ["SHOW {file}", 'SHOW "{file}"', "SHOW '{file}'"])
def test_hook_file_name_reaches_the_script_as_one_argument(argv_hook, template, name):
    """真 cmd 跑一遍：文件名里的符号不拼出第二条命令，脚本拿到的就是这个文件名。"""
    r, argv = argv_hook(template, name)
    assert r.outcome == hooks.OK, r.text()
    assert argv == [name.replace("/", os.sep)]


@ON_WINDOWS
def test_hook_file_name_cannot_run_a_bat_in_the_project(argv_hook, project_dir):
    """审查里的实际攻击：目录 a&sub + 文件 pwn&.txt，钩子里拼成 a&sub\\pwn&.txt，cmd 就去跑 pwn.bat。"""
    _write(project_dir, "sub/pwn.bat", "@echo pwned> PWNED.txt\n")
    argv_hook("echo formatted {file}", "a&sub/pwn&.txt")
    assert not os.path.exists(os.path.join(str(project_dir), "PWNED.txt"))


@ON_WINDOWS
@pytest.mark.parametrize("template, name", [
    ("SHOW {file}", "100%PATH%.txt"),                         # 引号里 % 照样展开
    ("SHOW -c \"fmt '{file}'\"", "a'; evil; '.txt"),           # 写在一段引号里面：里层程序还要再解析一遍
    ("SHOW -c \"fmt '{file}'\"", "a&b.txt"),
])
def test_hook_is_not_run_when_the_name_cannot_be_quoted(argv_hook, template, name):
    r, argv = argv_hook(template, name)
    assert r.outcome == hooks.ERROR and "没有运行这个钩子" in r.reason and argv is None


@ON_WINDOWS
def test_hook_plain_names_still_work_inside_a_quoted_string(argv_hook):
    r, argv = argv_hook("SHOW -c \"fmt '{file}'\"", "src/a-1.py")
    assert r.outcome == hooks.OK and argv == ["-c", f"fmt '{os.path.join('src', 'a-1.py')}'"]


@ON_WINDOWS
def test_hook_file_name_is_not_taken_as_an_option(argv_hook):
    _r, argv = argv_hook("SHOW {file}", "--config=x.py")
    assert argv == [os.path.join(".", "--config=x.py")]


# ── S2 信任卡 ──────────────────────────────────────────────

@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


def test_trust_card_shows_names_and_commands_as_they_are(qapp):
    """命令写成 <title>…</title> 开头时不能按富文本画：卡上要看得到真正会执行的那段。"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    from src.ui.hook_trust_card import HookTrustCardMixin
    run = r"<title>nul sub\pwn.bat & rem </title>pytest -q"
    host = type("Host", (HookTrustCardMixin,), {})()
    box = QWidget()
    host._hook_trust_list_lay = QVBoxLayout(box)
    host._fill_hook_trust_rows([{"label": "说完成之前", "name": "<b>test</b>", "run": run}])
    labels = box.findChildren(QLabel)
    assert len(labels) == 3
    assert all(w.textFormat() == Qt.TextFormat.PlainText for w in labels)
    assert [w.text() for w in labels if w.objectName() == "hookTrustRun"] == [run]


# ── S6 / S9 MCP ────────────────────────────────────────────

def _remote_tool(name, props=None, required=()):
    return SimpleNamespace(name=name, description=name, annotations=None,
                           input_schema={"type": "object", "properties": props or {}, "required": list(required)})


@pytest.fixture
def mcp_state(monkeypatch):
    for name, value in {"_server_tools": {}, "MCP_DISPLAY_NAMES": {}, "_sessions": {}, "_server_errors": {},
                        "MCP_TOOLS": [], "_tools_built": True,
                        "_configured": {"fast": {}, "slow": {}, "docs": {"load": "always"}}}.items():
        monkeypatch.setattr(mcp_client, name, value)
    return mcp_client


def test_server_connecting_late_gets_its_tools(mcp_state, monkeypatch):
    """15 秒之后才连上的 server（npx 首次下载包）：工具要补进来，不能一直说「没有提供工具」。"""
    mcp = mcp_state
    mcp._server_tools["fast"] = [_remote_tool("add")]
    mcp._sessions["fast"] = object()
    monkeypatch.setattr(mcp, "MCP_TOOLS", mcp._build_mcp_tools())
    mcp._server_tools["slow"] = [_remote_tool("search")]
    mcp._sessions["slow"] = object()
    mcp._add_late_tools("slow")
    assert [t.name for t in mcp.MCP_TOOLS] == ["mcp_fast_add", "mcp_slow_search"]
    assert "## search" in mcp.describe("slow")
    mcp._add_late_tools("slow")
    assert len(mcp.MCP_TOOLS) == 2, "补过的不重复补"


def test_late_tools_wait_for_the_first_table(mcp_state, monkeypatch):
    """第一批工具表还没建：不抢先补（init_mcp 看到表非空就返回了），这时问说明答「还在启动」。"""
    mcp = mcp_state
    monkeypatch.setattr(mcp, "_tools_built", False)
    mcp._server_tools["fast"] = [_remote_tool("add")]
    mcp._sessions["fast"] = object()
    mcp._add_late_tools("fast")
    assert mcp.MCP_TOOLS == [] and "还没连上" in mcp.describe("fast")


def test_late_always_loaded_server_rebinds_the_models(mcp_state, monkeypatch):
    """常驻 server 的工具要进模型的工具表：晚连上时重新绑定；按需加载的不用（表不变，缓存不断）。"""
    mcp, rebound = mcp_state, []
    monkeypatch.setattr(mcp, "_rebind_models", lambda: rebound.append(1))
    monkeypatch.setattr(mcp.threading, "Thread", lambda target, **kw: SimpleNamespace(start=target))
    mcp._server_tools.update(slow=[_remote_tool("a")], docs=[_remote_tool("b")])
    mcp._add_late_tools("slow")
    assert rebound == []
    mcp._add_late_tools("docs")
    assert rebound == [1]


def test_background_thread_registers_a_server_that_connects_after_the_wait(mcp_state, monkeypatch):
    """走真的守护线程：就绪等待超时之后才连上的 server，工具也进表。"""
    mcp = mcp_state
    real_wait_for = asyncio.wait_for
    monkeypatch.setattr(mcp.asyncio, "wait_for", lambda aw, timeout: real_wait_for(aw, 0.2))

    async def server(name, cfg):
        await asyncio.sleep(0 if name == "fast" else 0.6)
        mcp._server_tools[name] = [_remote_tool("t")]
        mcp._sessions[name] = object()
        mcp._server_ready_events[name].set()
        mcp._add_late_tools(name)
        if name == "slow":
            mcp._shutdown_event.set()

    monkeypatch.setattr(mcp, "_server_loop", server)
    monkeypatch.setattr(mcp, "_server_ready_events", {})
    monkeypatch.setattr(mcp, "_mcp_loop", None)
    monkeypatch.setattr(mcp, "_shutdown_event", None)
    mcp._background_thread({"fast": {}, "slow": {}})
    assert [t.name for t in mcp.MCP_TOOLS] == ["mcp_fast_t", "mcp_slow_t"]


def test_optional_parameters_accept_their_declared_type():
    """Python 写的 MCP 服务里可选整数是 anyOf: [integer, null]：传 5 要过，别当成字符串。"""
    model = mcp_client._schema_to_model("Args", {"properties": {
        "n": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "mixed": {"type": ["string", "integer"]},
        "ref": {"$ref": "#/$defs/X"}, "any": {"description": "没写类型"}, "yes": True,
        "name": {"type": "string"}}, "required": ["name"]})
    got = model(name="x", n=5, mixed=7, ref={"a": 1}, any=[1], yes=3)
    assert (got.n, got.mixed, got.ref, got.any, got.yes) == (5, 7, {"a": 1}, [1], 3)
    assert model(name="x", n=None).n is None
    with pytest.raises(ValueError):
        model(name="x", n="不是数")               # 写明了类型的照旧校验
    with pytest.raises(ValueError):
        model(n=5)                                # 必填照旧


# ── S7 中文文件名 ──────────────────────────────────────────

def test_git_diff_reads_a_new_file_with_a_chinese_name(repo):
    _write(repo, "说明.md", "# 标题\nhello\n")
    for args in ({}, {"path": "说明.md"}):
        out = tools_git.git_diff.invoke(args)
        assert "+hello" in out and "读取失败" not in out, out


def test_git_status_shows_chinese_names(repo):
    _write(repo, "说明.md", "x\n")
    out = tools_git.git_status.invoke({})
    assert "说明.md" in out and "\\350" not in out
    assert "说明.md" in tools_git.git_stage.invoke({"paths": ["说明.md"]}).split("当前暂存区")[1]
    assert "说明.md" in tools_git.build_git_write_confirmation("git_commit", {"message": "m"})


# ── S10 git_stage 的范围 ───────────────────────────────────

@pytest.mark.parametrize("path", [".", "./", "sub/..", "sub/../", "*.env", "su?", "*"])
def test_git_stage_refuses_the_whole_project_and_globs(repo, path):
    _write(repo, ".env", "KEY=1\n")
    _write(repo, "sub/a.py", "x\n")
    out = tools_git.git_stage.invoke({"paths": [path]})
    assert out.startswith("失败") and not _git(repo, "diff", "--cached", "--name-only").strip()


def test_git_stage_takes_bracket_names_literally(repo):
    """[id].tsx 是合法文件名：只暂存它自己，不当通配把 i.tsx 也带上。"""
    _write(repo, "[id].tsx", "a\n")
    _write(repo, "i.tsx", "b\n")
    assert "已暂存" in tools_git.git_stage.invoke({"paths": ["[id].tsx"]})
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["[id].tsx"]
    assert "已取消暂存" in tools_git.git_unstage.invoke({"paths": ["[id].tsx"]})


# ── V6 文件面板 ────────────────────────────────────────────

def test_new_file_is_shown_in_full_or_says_it_is_cut(repo, monkeypatch):
    lines = [f"value_{i:05d} = {i}" for i in range(1, 3001)]       # 约 5.4 万字，超过差异的 2 万字上限
    _write(repo, "new_module.py", "\n".join(lines) + "\n")
    rows = tools_git.file_diff_lines(str(repo), "new_module.py")
    assert [r[2] for r in rows if r[1] == "add"] == lines
    monkeypatch.setattr(tools_git, "_FULL_TEXT_MAX_CHARS", 1000)
    rows = tools_git.file_diff_lines(str(repo), "new_module.py", max_chars=1000)
    shown = [r[2] for r in rows if r[1] == "add"]
    assert shown == lines[:len(shown)] and len(shown) < 60, "截在行尾，不留半行"
    assert rows[-1][1] == "note" and "文件太长" in rows[-1][2]


def test_new_binary_file_is_not_shown_as_text(repo):
    with open(os.path.join(str(repo), "logo.bin"), "wb") as f:
        f.write(bytes(range(256)) * 8)
    rows = tools_git.file_diff_lines(str(repo), "logo.bin")
    assert [r[1] for r in rows] == ["note"] and "二进制" in rows[0][2]


def test_content_lines_that_look_like_file_headers(repo):
    """删掉的「-- 注释」是「--- 注释」、新增的「++i;」是「+++i;」：是正文，不是文件头，后面行号不能偏。"""
    _write(repo, "schema.sql", "-- 用户表\nCREATE TABLE u (id INT);\n---\nSELECT 1;\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "sql")
    _write(repo, "schema.sql", "CREATE TABLE u (id INT);\n++counter;\nSELECT 1;\n")
    rows = {r[2]: r[:2] for r in tools_git.file_diff_lines(str(repo), "schema.sql")}
    assert rows["--- 用户表"] == (None, "del") and rows["----"] == (None, "del")
    assert rows["+++counter;"] == (2, "add") and rows[" SELECT 1;"] == (3, "ctx")
    assert rows["--- a/schema.sql"] == (None, "meta") and rows["+++ b/schema.sql"] == (None, "meta")


def test_leading_blank_lines_keep_their_numbers(repo):
    _write(repo, "blank.py", "\n\nx = 1\n")
    rows = tools_git.file_diff_lines(str(repo), "blank.py")
    assert (3, "add", "x = 1") in rows


# ── S8 子 Agent 收回 ───────────────────────────────────────

def _child_writes_a_file(_ui):
    from langchain_core.messages import AIMessage
    sess = _session.current_session()
    with open(os.path.join(sess.worktree, "new.txt"), "w", encoding="utf-8") as f:
        f.write("from child\n")
    sess.chat_history.append(AIMessage(content="写好了"))
    return AgentResult("completed")


@pytest.fixture
def parent(repo, isolated_memory, monkeypatch):
    sess = _session.Session()
    sess.project = str(repo)
    prev = _session.get_bound()
    _session.bind_thread(sess)
    monkeypatch.setattr(state, "stop_flag", False)
    monkeypatch.setattr(subagent, "_run_agent_loop", _child_writes_a_file)
    yield sess
    _session.restore_bound(prev)


def _child_sessions():
    return [s for s in _session.live_sessions() if getattr(s, "is_subagent", False)]


def test_merged_child_is_not_reported_as_conflict_when_cleanup_fails(repo, parent, monkeypatch):
    """改动已经进了项目、只是隔离区目录删不掉：不能报「没有合并，可续跑」，那样会再应用一遍。"""
    def locked(*_a):
        raise subprocess.CalledProcessError(1, "git worktree remove")

    monkeypatch.setattr(worktree, "_remove_worktree", locked)
    (res,) = subagent.spawn(["新建 new.txt"], str(repo), None, wait=True)
    assert os.path.exists(os.path.join(str(repo), "new.txt"))
    assert res["merge"] == "ok" and not res["resumable"]
    assert "没能删掉" in res["detail"] and "已应用回主项目" in res["detail"]


def test_discarding_still_fails_when_the_worktree_cannot_be_removed(repo, isolated_memory, monkeypatch):
    sess = _session.Session()
    path = worktree.create(sess, str(repo), "keep-1")
    monkeypatch.setattr(worktree, "_remove_worktree", lambda *_a: (_ for _ in ()).throw(OSError("占用")))
    ok, msg = worktree.finish(sess, apply_changes=False)
    assert not ok and "清理隔离区失败" in msg and sess.worktree == path


def test_collected_child_leaves_the_session_table(repo, parent, monkeypatch):
    before = len(_child_sessions())
    subagent.spawn(["新建 new.txt"], str(repo), None, wait=True)
    assert len(_child_sessions()) == before
    # 没合并、还能续跑的要留着：换模型、热更新按会话表逐个对
    monkeypatch.setattr(subagent, "_run_agent_loop", lambda _ui: AgentResult("failed", "没做完"))
    (res,) = subagent.spawn(["再来"], str(repo), None, wait=True)
    assert res["resumable"] and len(_child_sessions()) == before + 1
    for s in _child_sessions():
        worktree.finish(s)
        _session.drop(s.key)


# ── R5 / R6 恢复锚点 ───────────────────────────────────────

def test_git_not_available_is_not_called_a_replaced_directory(repo, monkeypatch):
    """git 调不起来（不在 PATH、超时）不等于「目录被换成了另一个项目」，不能挡住继续任务。"""
    anchor = workspace_anchor.capture(str(repo), ["app.py"])
    monkeypatch.setattr(workspace_anchor, "_git", lambda *_a: (None, "git 不可用"))
    report = workspace_anchor.compare(anchor)
    assert report["blocking"] == []
    assert any("不能确认仍是同一个仓库" in e for e in report["incomplete"])


def test_directory_that_stopped_being_a_repo_still_blocks(repo, tmp_path):
    anchor = workspace_anchor.capture(str(repo), ["app.py"])
    plain = tmp_path / "plain"
    plain.mkdir()
    env_stop = {"GIT_CEILING_DIRECTORIES": str(tmp_path)}
    old = {k: os.environ.get(k) for k in env_stop}
    os.environ.update(env_stop)
    try:
        report = workspace_anchor.compare(anchor, str(plain))
    finally:
        for k, v in old.items():
            os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
    assert any("现在不是" in e for e in report["blocking"])


def test_a_directory_is_not_counted_as_compared(repo):
    """只知道目录还在：里面的文件改没改说不出来，要写进「没核对全」。"""
    _write(repo, "pkg/a.py", "a = 1\n")
    anchor = workspace_anchor.capture(str(repo), ["pkg", "app.py"])
    _write(repo, "pkg/a.py", "a = 2\n")
    report = workspace_anchor.compare(anchor)
    assert report["checked"] == 1 and any("pkg 是目录" in e for e in report["incomplete"])


# ── D6 子模块 ──────────────────────────────────────────────

def _listed(root, **kw):
    return [rel for _abs, rel in code_graph.project_files(str(root), {".py"}, **kw)]


def test_files_inside_submodules_are_listed(repo, tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    _git(lib, "init", "-q")
    _write(lib, "core/util.py", "def helper(): pass\n")
    _write(lib, ".gitignore", "secret.py\n")
    _git(lib, "add", ".")
    _git(lib, "commit", "-qm", "lib")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "vendor_lib")
    _write(repo, "vendor_lib/secret.py", "KEY = 1\n")
    _write(repo, "vendor_lib/新文件.py", "y = 1\n")
    assert _listed(repo) == ["app.py", "vendor_lib/core/util.py", "vendor_lib/新文件.py"], \
        "子模块按它自己的 .gitignore 列；没跟踪的新文件也在"
    from src.tools_read import search_files
    assert "util.py" in search_files.invoke({"regex": "def helper"})


def test_uninitialised_submodule_is_skipped(repo):
    sha = _git(repo, "rev-parse", "HEAD").strip()
    os.makedirs(os.path.join(str(repo), "sub"))
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},sub")
    assert _listed(repo) == ["app.py"]
