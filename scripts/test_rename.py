"""改名（rename_symbol）、谁调用了它（find_references 的 depth）、改完以后语言服务器新报的错。"""
import importlib.util
import json
import os
import sys
import time

import pytest

import src.tools as tools
from src import hooks, lsp_client, run_records, session, state, streaming
from src import tools_rename as R
from test_tools_fs import _CardUI, _drive, bound, workspace  # noqa: F401

FAKE = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_lsp.py")]


@pytest.fixture(autouse=True)
def servers(monkeypatch):
    """默认哪种语言都没有服务器：和这台机器装没装无关。"""
    monkeypatch.setattr(lsp_client, "_find_server", lambda: None)
    monkeypatch.setattr(lsp_client, "_find_server_for", lambda group: None)
    yield
    lsp_client.shutdown()


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(lsp_client, "_find_server_for", lambda group: "fake-server" if group != "rust" else "heavy")
    monkeypatch.setattr(lsp_client, "_make_args", lambda cmd, group, root: FAKE)


def write(root, **files):
    for name, text in files.items():
        path = root / name.replace("__", "/").replace("_dot_", ".")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


def rename(name, new_name, path, ui=None, **more):
    return _drive("rename_symbol", {"name": name, "new_name": new_name, "path": path, **more}, ui)


# ── Python（jedi）──

@pytest.fixture
def shop(workspace):  # noqa: F811
    write(workspace, store_dot_py="class Store:\r\n    def save(self, x):\r\n        return x\r\n\r\n\r\ndef commit():\r\n    # 调 save 存起来\r\n    return Store().save(1)\r\n",
          app_dot_py="from store import Store, commit\n\n\ndef main():\n    s = Store()\n    s.save('save')\n    return commit()\n\n\nmain()\n",
          other_dot_py="def save():\n    return 'not me'\n\n\nsave()\n", 说明_dot_md="先 save 再走\n")
    return workspace


def test_only_the_same_thing_is_renamed(shop):
    out, ui = rename("save", "put", "store.py", line=2)
    assert (shop / "app.py").read_text(encoding="utf-8").count("s.put('save')") == 1 and "Store().put(1)" in (shop / "store.py").read_text(encoding="utf-8")
    assert "def save" in (shop / "other.py").read_text(encoding="utf-8"), "同名的别的函数不动"
    assert out.startswith("成功改名 save → put：2 个文件，3 处（jedi算的）") and (shop / "store.py").read_bytes().count(b"\r\n") == 8, "换行照原来的"
    ((path, diff, op),) = ui.cards
    assert path == "(改名 save → put)" and op == "edit" and "+    s.put('save')" in diff and "-        return x" not in diff


def test_what_was_left_alone_is_listed(shop):
    out, _ui = rename("save", "put", "store.py", line=2)
    left = out.split("还有 ")[1]
    assert left.startswith("5 行写着 save") and "store.py:7  # 调 save 存起来" in left and "说明.md:1" in left and "other.py:1" in left and "app.py:6" in left


def test_from_where_it_is_used(shop):
    rename("commit", "finish", "app.py")
    assert "def finish():" in (shop / "store.py").read_text(encoding="utf-8") and "import Store, finish" in (shop / "app.py").read_text(encoding="utf-8")


def test_refused_means_untouched(shop):
    before = {p.name: p.read_bytes() for p in shop.iterdir() if p.is_file()}
    out, _ui = rename("save", "put", "store.py", _CardUI(approve=False), line=2)
    assert "拒绝" in out and {p.name: p.read_bytes() for p in shop.iterdir() if p.is_file()} == before


@pytest.mark.parametrize("args, words", [
    (("save", "class", "store.py"), "不能当名字"), (("save", "a b", "store.py"), "不能当名字"), (("save", "1a", "store.py"), "不能当名字"), (("save", "a$", "store.py"), "不能当名字"), (("save", "save", "store.py"), "一样"), (("nothing", "x", "store.py"), "没有 nothing"),
    (("save", "x", "没有.py"), "不存在"), (("说", "x", "说明.md"), "没有 说")])
def test_what_cannot_be_renamed(shop, args, words):
    out, ui = rename(*args)
    assert out.startswith("没有改名") and words in out and not ui.cards


def test_a_wrong_line_is_not_guessed(shop):
    """行号过时的话，照第一处改会改到别的东西。"""
    out, ui = rename("save", "put", "store.py", line=5)
    assert "第 5 行没有 save，离得最近的在第 2 行" in out and not ui.cards


def test_every_file_is_changed_not_just_the_first_thirty(workspace):  # noqa: F811
    """jedi 只解析前 30 个写着它的文件，后面的不看也不说：以前改了一半还报成功，没改到的 import 直接坏掉。"""
    write(workspace, core_dot_py="def shared():\n    return 1\n")
    for i in range(45):
        write(workspace, **{f"use{i:02}_dot_py": "from core import shared\n\nprint(shared())\n"})
    found = tools.find_references.invoke({"name": "shared", "path": "core.py", "line": 1})
    assert "91" in found.split("\n")[0] and "只看了" not in found
    out, _ui = rename("shared", "common", "core.py")
    left = [p.name for p in workspace.glob("*.py") if "shared" in p.read_text(encoding="utf-8")]
    assert left == [] and "46 个文件，91 处" in out


def test_when_it_cannot_see_everything_it_does_nothing(shop, monkeypatch):
    from src import tools_nav
    monkeypatch.setattr(R, "JEDI_FILES", 1)
    monkeypatch.setattr(tools_nav, "JEDI_FILES", 1)
    before = (shop / "store.py").read_bytes()
    out, ui = rename("commit", "finish", "store.py")
    assert "2 个文件里写着 commit，太多" in out and not ui.cards and (shop / "store.py").read_bytes() == before
    assert "只看了前 1 个写着它的文件，一共 2 个" in tools.find_references.invoke({"name": "commit", "path": "store.py"})


def test_very_short_names_are_not_looked_up_elsewhere(workspace):  # noqa: F811
    """两个字以内的名字 jedi 根本不去别的文件找。"""
    write(workspace, a_dot_py="def go():\n    return 1\n\n\ndef me():\n    x = 1\n    return x\n", b_dot_py="from a import go\n\ngo()\n")
    out, ui = rename("go", "run_it", "a.py")
    assert "名字太短" in out and not ui.cards and "名字太短只看了这个文件" in tools.find_references.invoke({"name": "go", "path": "a.py"})
    assert rename("me", "you", "a.py")[0].startswith("成功改名"), "只在这一个文件里的照样能改"


def test_a_variable_inside_one_function_is_its_own(workspace, monkeypatch):  # noqa: F811
    """函数里的局部变量：别的文件里有多少同名的都不相干，不能因为「太多」就不改。"""
    monkeypatch.setattr(R, "JEDI_FILES", 1)
    write(workspace, a_dot_py="def f():\n    df = 1\n    return df + 1\n\n\nclass C:\n    def g(self):\n        self.total = 1\n\n\ndef h():\n    global shared\n    shared = 2\n",
          b_dot_py="df = 5\ntotal = df\nshared = 1\n")
    assert rename("df", "frame", "a.py", line=2)[0].startswith("成功改名") and "df = 5" in (workspace / "b.py").read_text(encoding="utf-8")
    for name, line in (("total", 8), ("shared", 13)):
        assert "太多" in rename(name, "other", "a.py", line=line)[0], f"{name} 外面用得到"


def test_built_ins_written_in_c_are_not_ours(workspace):  # noqa: F811
    write(workspace, a_dot_py="import math\n\nprint(math.sqrt(4))\n")
    out, ui = rename("sqrt", "root", "a.py")
    assert "标准库里的" in out and not ui.cards and "math.sqrt(4)" in (workspace / "a.py").read_text(encoding="utf-8")


def test_a_server_pointing_at_the_wrong_place(workspace, monkeypatch):  # noqa: F811
    """服务器手里的文件是旧的，给的位置差了一行：照着改就把别的字换掉了，还报成功。"""
    from types import SimpleNamespace
    write(workspace, a_dot_ts="const other = 1;\nconst name = 2;\n")
    path = str(workspace / "a.ts")
    spot = {"range": {"start": {"line": 0, "character": 6}, "end": {"line": 0, "character": 10}}, "newText": "fresh"}
    monkeypatch.setattr(lsp_client, "get_server", lambda group: SimpleNamespace(rename=lambda *a: ({"changes": {lsp_client._path_to_uri(path): [spot]}}, "")))
    out, ui = rename("name", "fresh", "a.ts")
    assert "位置对不上现在的文件" in out and not ui.cards and "other" in (workspace / "a.ts").read_text(encoding="utf-8")


def test_modules_are_files(shop):
    assert "move_path" in rename("store", "shop", "app.py")[0]


def test_other_peoples_code_is_left_alone(shop, tmp_path, monkeypatch):
    """「装的包」是临时目录里造的，别拿真的标准库当靶子：2026-12-26 去掉保护试测试抓不抓得到，真把
    Python 自带的 json.dumps 改了名，整台机器的 Python 都坏了。"""
    import jedi
    package = tmp_path / "装的包" / "thirdparty.py"
    package.parent.mkdir()
    package.write_text("def helper():\n    return 1\n", encoding="utf-8")
    real = jedi.Project
    monkeypatch.setattr(jedi, "Project", lambda root: real(root, added_sys_path=[str(package.parent)]))
    write(shop, lib_dot_py="import thirdparty\n\nthirdparty.helper()\n")
    out, ui = rename("helper", "aid", "lib.py")
    assert "标准库里的" in out and "thirdparty.py" in out and not ui.cards and "def helper" in package.read_text(encoding="utf-8")


def test_a_name_already_in_use_is_pointed_out(shop):
    write(shop, app2_dot_py="from store import commit\n\n\ndef finish():\n    return commit()\n")
    out, ui = rename("commit", "finish", "store.py")
    assert "原来就有 finish" in ui.cards[0][1] and "app2.py" in ui.cards[0][1] and "原来就有 finish" in out


def test_half_done_is_undone(shop, monkeypatch):
    from src import tools_edit
    real, before, n = tools_edit._locked_write, {p.name: p.read_bytes() for p in shop.iterdir() if p.is_file()}, []

    def second_fails(*a, **k):
        n.append(1)
        return (False, "别的程序占着") if len(n) == 2 else real(*a, **k)
    monkeypatch.setattr(tools_edit, "_locked_write", second_fails)
    out, _ui = rename("save", "put", "store.py", line=2)
    assert "别的程序占着" in out and "还原了" in out and "除了" not in out and {p.name: p.read_bytes() for p in shop.iterdir() if p.is_file()} == before


def test_the_code_check_runs_afterwards(shop, monkeypatch):
    from src import tools_check
    monkeypatch.setattr(tools_check, "_run_code_check", lambda full, record=True: ("app.py:1: 坏了", "ruff", []) if full.endswith("app.py") else ("", "ruff", []))
    assert "app.py:1: 坏了" in rename("save", "put", "store.py", line=2)[0]


# ── 语言服务器 ──

def test_other_languages_need_a_server(workspace):  # noqa: F811
    write(workspace, a_dot_ts="const a = 1\n")
    out, _ui = rename("a", "b", "a.ts")
    assert "typescript-language-server" in out and "search_files" in out


def test_positions_count_the_way_the_protocol_does(workspace, fake):  # noqa: F811
    """LSP 按 UTF-16 数，表情占两个；直接拿 Python 的列号会改错地方。"""
    write(workspace, a_dot_ts='const x = "😀😀", foo = 1; use("😀", foo)\r\nfoo + 1\r\n')
    out, _ui = rename("foo", "bär", "a.ts")
    assert (workspace / "a.ts").read_bytes().decode() == 'const x = "😀😀", bär = 1; use("😀", bär)\r\nbär + 1\r\n' and "语言服务器算的" in out


def plan(root, **what):
    (root / "plan.json").write_text(json.dumps(what), encoding="utf-8")


def span(line, a, b, text):
    return {"range": {"start": {"line": line, "character": a}, "end": {"line": line, "character": b}}, "newText": text}


def test_edits_in_several_files(workspace, fake):  # noqa: F811
    write(workspace, a_dot_ts="let foo = 1\n", sub__b_dot_ts="import {foo} from '../a'\nfoo\n")
    a, b = ((workspace / p).as_uri() for p in ("a.ts", "sub/b.ts"))
    plan(workspace, result={"documentChanges": [{"textDocument": {"uri": a, "version": None}, "edits": [span(0, 4, 7, "bar")]}, {"textDocument": {"uri": b, "version": None}, "edits": [span(0, 8, 11, "foo as bar"), span(1, 0, 3, "bar")]}]})
    out, _ui = rename("foo", "bar", "a.ts")
    assert (workspace / "sub/b.ts").read_text() == "import {foo as bar} from '../a'\nbar\n" and "2 个文件" in out


def test_what_the_server_refuses(workspace, fake, tmp_path):  # noqa: F811
    write(workspace, a_dot_ts="let foo = 1\n")
    plan(workspace, error={"code": 1, "message": "You cannot rename this element."})
    assert "You cannot rename this element." in rename("foo", "bar", "a.ts")[0]
    plan(workspace, result={"documentChanges": [{"kind": "rename", "oldUri": "file:///a", "newUri": "file:///b"}]})
    assert "只改文件内容" in rename("foo", "bar", "a.ts")[0]
    (tmp_path / "lib.ts").write_text("let foo\n")
    plan(workspace, result={"changes": {(tmp_path / "lib.ts").as_uri(): [span(0, 4, 7, "bar")]}})
    out, ui = rename("foo", "bar", "a.ts")
    assert "不能改" in out and not ui.cards and (tmp_path / "lib.ts").read_text() == "let foo\n"


@pytest.mark.skipif(importlib.util.find_spec("pylsp") is None, reason="没装 pylsp")
def test_with_a_real_server(shop, monkeypatch):
    monkeypatch.setattr(lsp_client, "_find_server", lambda: "pylsp")
    monkeypatch.setattr(lsp_client, "_make_args", lambda cmd, group, root: [sys.executable, "-m", "pylsp"])
    out, _ui = rename("save", "put", "store.py", line=2)
    assert "语言服务器算的" in out and "s.put('save')" in (shop / "app.py").read_text(encoding="utf-8") and "def save" in (shop / "other.py").read_text(encoding="utf-8")
    srv = lsp_client.get_server("python")
    old = (shop / "app.py").read_text(encoding="utf-8")
    got = srv.fresh_errors(str(shop / "app.py"), old, old + "\ndef broken(:\n    pass\n", wait=20)
    assert got is not None, "真服务器推来的诊断认得（查不查得出错要看它装没装 pyflakes 这些）"
    if importlib.util.find_spec("pyflakes"):
        assert got and all(line >= 11 for line, _message in got)


# ── 改完以后新报的错 ──

def edit(root, old, new, path="a.ts"):
    return _drive("edit_file", {"path": path, "old_string": old, "new_string": new})[0]


def ready(path):
    """后台起服务器，等它好。"""
    end = time.monotonic() + 15
    while time.monotonic() < end and not lsp_client._servers:
        time.sleep(.05)
    assert lsp_client._servers


def test_only_new_errors_are_mentioned(workspace, fake):  # noqa: F811
    """工程没配好时本来就有一堆错，不能算到这次头上。"""
    write(workspace, a_dot_ts="let a = 1 // BAD:旧的\nlet b = 2\n")
    assert "新报了" not in edit(workspace, "b = 2", "b = 3"), "服务器还没起来：不等它"
    ready(workspace)
    assert "新报了" not in edit(workspace, "let a = 1", "\nlet a = 9"), "旧的错挪了行号"
    out = edit(workspace, "b = 3", "b = 4 // BAD:新的 WARN:警告")
    assert "fake-server 新报了 1 处错误" in out and "第 3 行：新的" in out and "旧的" not in out.split("新报了")[1] and "警告" not in out.split("新报了")[1]
    assert "新报了" not in edit(workspace, "b = 4", "b = 5"), "说过的不再说"
    out = edit(workspace, "BAD:新的", "BAD:新的 BAD:新的")
    assert "1 处错误" in out, "同样的话多出来一条也算新的"


def test_a_file_the_server_never_saw(workspace, fake):  # noqa: F811
    write(workspace, a_dot_ts="1\n", b_dot_ts="let a = 1 // BAD:旧的\n")
    edit(workspace, "1", "2")
    ready(workspace)
    out = edit(workspace, "let a = 1", "let a = 2 // BAD:新的\n", "b.ts")
    assert "1 处错误" in out and "新的" in out


def test_a_slow_server_is_not_waited_for(workspace, fake, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAKE_LSP_SLOW", "9")
    write(workspace, a_dot_ts="let a = 1\n")
    edit(workspace, "1", "2")
    ready(workspace)
    begin = time.monotonic()
    out = edit(workspace, "2", "3 // BAD:新的")
    assert time.monotonic() - begin < 7 and out.startswith("成功")


def _listener():
    """只有收诊断那一半的服务器，不起进程。"""
    import threading
    srv = lsp_client._LspServer.__new__(lsp_client._LspServer)
    srv._diags, srv._news = {}, threading.Condition()
    return srv


def test_news_about_an_older_text_is_ignored():
    """上一版正文的诊断晚到了：当成这一版的，会把改好的说成还是坏的。"""
    srv, uri, key = _listener(), "file:///C:/x/a.ts", lsp_client._doc_key("C:/x/a.ts")
    began = time.monotonic()
    srv._took({"uri": uri, "version": 1, "diagnostics": [{"message": "旧"}]})
    assert srv._wait_diags(key, 2, began, time.monotonic() + .3) is None
    srv._took({"uri": uri, "version": 2, "diagnostics": [{"message": "新"}]})
    assert srv._wait_diags(key, 2, began, time.monotonic() + 3) == [{"message": "新"}]
    assert srv._wait_diags(key, 2, time.monotonic(), time.monotonic() + .2) is None, "问之前就有的不算回答"
    srv._took({"uri": uri, "diagnostics": []})
    assert srv._wait_diags(key, 3, began, time.monotonic() + 3) == [], "不写版本的服务器也认"


@pytest.mark.skipif(sys.platform != "win32", reason="盘符只有 Windows 有")
@pytest.mark.parametrize("uri", ["file:///c%3A/x/a%20b.ts", "file:///C:/x/a%20b.ts", "file:///c:/X/A%20b.ts"])
def test_the_same_file_written_differently(uri):
    srv = _listener()
    srv._took({"uri": uri, "version": 1, "diagnostics": [1]})
    assert srv._diags[lsp_client._doc_key(r"C:\x\a b.ts")][1] == [1]


def test_hints_do_not_count_as_a_failed_check(workspace, fake):  # noqa: F811
    from src import verification
    write(workspace, a_dot_ts="let a = 1\n")
    edit(workspace, "1", "2")
    ready(workspace)
    assert "新报了" in edit(workspace, "2", "3 // BAD:新的")
    assert not [c for c in (session.get_verification().get("checks") or {}).values() if isinstance(c, dict) and c.get("ok") is False or c is False], verification


def test_heavy_servers_are_not_started_for_this(workspace, fake, monkeypatch):  # noqa: F811
    started = []
    monkeypatch.setattr(lsp_client, "_warm_up", lambda path, group: started.append(group))
    write(workspace, a_dot_rs="let a = 1;\n", a_dot_ts="let a = 1\n")
    edit(workspace, "1", "2", "a.rs")
    edit(workspace, "1", "2")
    assert started == ["typescript"]


# ── 谁调用了它 ──

@pytest.fixture
def chain(workspace):  # noqa: F811
    write(workspace, a_dot_py="def low():\n    return 1\n\n\ndef mid():\n    return low()\n\n\ndef again(n):\n    low()\n    return again(n - 1)\n",
          b_dot_py="from a import mid, again\n\n\nclass K:\n    def top(self):\n        return mid()\n\n\ndef end():\n    return K().top() + again(2)\n\n\nend()\n")
    return workspace


def refs(name, path, **more):
    return tools.find_references.invoke({"name": name, "path": path, **more})


def test_references_say_which_function_they_are_in(chain):
    out = refs("low", "a.py")
    assert "a.py:1（定义）" in out and "a.py:6（在 mid 里）" in out and "a.py:10（在 again 里）" in out and "3 处" in out


def test_callers_of_callers(chain):
    lines = refs("low", "a.py", depth=4).splitlines()
    assert lines[0].startswith("🔗 low 的调用者") and "  • a.py:6（在 mid 里）" in lines and "    • b.py:6（在 top 里）" in lines and "      • b.py:10（在 end 里）" in lines and "        • b.py:13（最外层）" in lines
    assert "    • a.py:11（在 again 里，上面列过）" in lines and "a.py:1（" not in "\n".join(lines), "自己调自己不会转圈，定义那行不算调用"
    two = refs("low", "a.py", depth=2)
    assert "b.py:6" in two and "b.py:13" not in two


def test_the_line_decides_which_one(workspace):  # noqa: F811
    """文件里有两个同名的：说了第几行就查那一个。"""
    write(workspace, a_dot_py="class A:\n    def go(self):\n        return 1\n\n\nclass B:\n    def go(self):\n        return 2\n\n\nB().go()\n")
    assert "a.py:11" in refs("go", "a.py", line=7) and "a.py:11" not in refs("go", "a.py", line=2)


def test_use_in_a_class_body_stops_there(workspace):  # noqa: F811
    """写在类里、方法外的：不把「谁用了这个类」当成谁调用了它。"""
    write(workspace, a_dot_py="def low():\n    return 1\n\n\nclass K:\n    x = low()\n\n\ndef far():\n    return K()\n")
    out = refs("low", "a.py", depth=3)
    assert "a.py:6（在 K 里）" in out and "a.py:10" not in out


def test_it_is_known_as_a_writing_tool():
    assert "rename_symbol" in hooks.EDIT_TOOLS and "rename_symbol" in run_records._FILE_ONLY_TOOLS and "rename_symbol" not in streaming.PLAN_MODE_READONLY_TOOLS and "rename_symbol" in tools.TOOL_DISPLAY_NAMES
    ledger = {}
    state.record_tool_in_ledger(ledger, "rename_symbol", {"path": "a.py", "name": "a", "new_name": "b"}, "成功改名 a → b")
    assert ledger["files"] == {"a.py": "已改名"} and "a → b（a.py）" in str(streaming.describe_tool_call("rename_symbol", {"path": "a.py", "name": "a", "new_name": "b"})) and R.MAX_FILES
