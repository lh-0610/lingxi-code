"""扫描类工具不顺着目录联接、符号链接把被限定了范围的会话带到范围外面（tools_common.stays_in_reach）。

子 Agent 只能碰自己的 worktree：点名一个路径时按它实际在哪判，指到外面的联接会被拒绝。可从项目根一扫——搜索、代码地图、
找定义、找引用——是先列出一批文件再去读，顺着联接就读出去了（2026-12-27 第六轮评审留下的，2026-12-29 做）。
主会话读哪儿都行，照旧；联接指的是范围里面的（pnpm 的 node_modules 那种），照旧跟。
"""
import os
import subprocess

import pytest

from src.tools import code_map, find_definition, find_references, search_files
from test_tools_fs import _no_real_models, bound, workspace  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != "nt", reason="目录联接是 Windows 的")


@pytest.fixture(params=[True, False], ids=["git 仓库", "不是仓库"])
def linked(request, bound, workspace, tmp_path_factory):  # noqa: F811
    """项目里：mine.py（自己的）、keys → 项目外的一个文件夹（里面有密钥和一份代码）、again → 项目里的 pkg 文件夹。"""
    import _winapi
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (elsewhere / "id_rsa.txt").write_text("ELSEWHERE-SECRET\n", encoding="utf-8")
    (elsewhere / "hidden.py").write_text("def elsewhere_fn():\n    return 'ELSEWHERE-SECRET'\n\n\ndef uses_mine():\n    from mine import mine\n    return mine()\n", encoding="utf-8")
    (workspace / "mine.py").write_text("MINE_MARK = 1\n\n\ndef mine():\n    return MINE_MARK\n", encoding="utf-8")
    (workspace / "pkg").mkdir()
    (workspace / "pkg" / "inner.py").write_text("INNER_MARK = 2\n\n\ndef inner_fn():\n    return INNER_MARK\n", encoding="utf-8")
    if request.param:
        for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
            subprocess.run(["git", *args], cwd=str(workspace), check=True, capture_output=True, stdin=subprocess.DEVNULL)
    links = [workspace / "keys", workspace / "again"]
    _winapi.CreateJunction(str(elsewhere), str(links[0]))
    _winapi.CreateJunction(str(workspace / "pkg"), str(links[1]))
    yield workspace
    for link in links:
        os.rmdir(link)                                   # 只拆联接，那头的文件夹不动


def as_sub_agent(sess, root):
    sess.is_subagent, sess.worktree = True, str(root)


def test_a_sub_agent_sweeping_the_project_does_not_read_through_a_link_that_leads_out(linked, bound):  # noqa: F811
    as_sub_agent(bound, linked)
    found = search_files.func("SECRET|MARK")
    assert "ELSEWHERE" not in found and "id_rsa" not in found and "hidden.py" not in found, found
    assert "mine.py" in found and "MINE_MARK" in found, "自己的照样搜得到"
    shown = code_map.func()
    assert "elsewhere_fn" not in shown and "hidden.py" not in shown and "function mine" in shown, shown
    assert find_definition.func("elsewhere_fn") == "没找到 `elsewhere_fn` 的定义。"
    refs = find_references.func("mine")
    assert "hidden.py" not in refs and "uses_mine" not in refs, refs
    assert "只能访问自己的 worktree" in search_files.func("SECRET", path="keys"), "点名那个联接：照旧直接拒绝"
    from src import tools_codemap
    walked = sorted(rel for _full, rel in tools_codemap._iter_project_files(str(linked), None))
    assert walked == ["again/inner.py", "mine.py", "pkg/inner.py"], "不靠 git 清单、自己遍历的那条路也一样"


def test_what_the_language_tools_report_is_filtered_too(linked, bound, monkeypatch):  # noqa: F811
    """找引用的结果来自 jedi 或语言服务器，它们自己扫项目、不走我们列文件的那条路；找引用还要打开每个文件看在哪个函数里。
    写在 worktree 里、实际落在外面的那几处不给。这里用假的 jedi 和假的语言服务器，各报一处里面的、一处顺着联接出去的。"""
    import contextlib
    import sys
    import types

    from src import lsp_client, tools_nav
    hidden, mine, started_from = str(linked / "keys" / "hidden.py"), str(linked / "mine.py"), []

    class Found:
        def __init__(self, path, line):
            self.module_path, self.line, self.column = path, line, 4

    class Script:
        def __init__(self, *a, path=None, **k):
            started_from.append(path)

        def get_references(self, *a, **k):
            return [Found(mine, 4), Found(hidden, 6)]

    class Project:
        def __init__(self, root):
            pass

        def search(self, name):
            return [Found(hidden, 1), Found(mine, 4)]
    fake = types.ModuleType("jedi")
    fake.Project, fake.Script = Project, Script
    monkeypatch.setitem(sys.modules, "jedi", fake)
    monkeypatch.setattr(tools_nav, "jedi_sees_all", contextlib.nullcontext)
    monkeypatch.setattr(tools_nav, "_jedi_note", lambda root, name: "jedi")
    monkeypatch.setattr(lsp_client, "references", lambda name, file, line, col: [{"file": mine, "line": 4}, {"file": "keys/hidden.py", "line": 6}])
    monkeypatch.setattr(lsp_client, "definition", lambda name, file, line, col: [{"file": mine, "line": 4}, {"file": "keys/hidden.py", "line": 1}, {"file": hidden, "line": 1}])

    def names(found):
        return [os.path.basename(file) for file, _line in found[0]]
    assert names(tools_nav._references("mine", "", 0)) == ["mine.py", "hidden.py"] and started_from == [hidden], "主会话：照旧都给"
    assert find_definition.func("mine", "mine.py", 4).count("hidden.py") == 2
    assert names(tools_nav._references("mine", "mine.py", 4)) == ["mine.py", "hidden.py"]
    as_sub_agent(bound, linked)
    started_from.clear()
    assert names(tools_nav._references("mine", "", 0)) == ["mine.py"] and started_from == [mine], "从哪个定义查起也不能是外面的那个"
    assert names(tools_nav._references("mine", "mine.py", 4)) == ["mine.py"], "语言服务器报的也筛"
    said = find_definition.func("mine", "mine.py", 4)
    assert "（LSP）" in said and "mine.py:4" in said and "hidden.py" not in said, said
    # 语言服务器答了、只是都不给看：说「没找到」，不说「装对应语言的 LSP 服务器」——装了，也答了（评审 2027-01-02）
    (linked / "a.ts").write_text("export const mine = 1\n", encoding="utf-8")
    monkeypatch.setattr(lsp_client, "definition", lambda name, file, line, col: [{"file": "keys/hidden.py", "line": 1}, {"file": hidden, "line": 1}])
    assert find_definition.func("mine", "a.ts", 1) == "没找到 `mine` 的定义。"
    monkeypatch.setattr(lsp_client, "definition", lambda name, file, line, col: [])
    assert "LSP 服务器" in find_definition.func("mine", "a.ts", 1), "真没答的时候，那句提示照旧"
    outside_everything = os.path.join(os.path.dirname(os.__file__), "os.py")
    assert tools_nav._reach()(outside_everything), "本来就在 worktree 外面的（标准库、装的包）照给：只是一个位置"


def test_a_link_that_stays_inside_is_still_followed(linked, bound):  # noqa: F811
    """联接指的还是范围里面的（pnpm 的 node_modules 就是这样）：照旧跟，不然那里面的东西都搜不到了。"""
    as_sub_agent(bound, linked)
    found = search_files.func("INNER_MARK")
    assert "pkg/inner.py" in found and "again/inner.py" in found, found
    assert "inner_fn" in code_map.func()


def test_a_place_it_was_allowed_to_read_counts_as_inside(linked, bound, tmp_path_factory):  # noqa: F811
    """准它读的地方（also_reads）也算够得着：联接指到那儿的照样跟。"""
    import _winapi
    shared = tmp_path_factory.mktemp("shared")
    (shared / "notes.py").write_text("SHARED_MARK = 3\n", encoding="utf-8")
    link = linked / "shared"
    _winapi.CreateJunction(str(shared), str(link))
    try:
        as_sub_agent(bound, linked)
        assert search_files.func("SHARED_MARK").startswith("未在 "), "还没准它读那儿：搜不到"
        bound.also_reads = (str(shared),)
        assert "shared/notes.py" in search_files.func("SHARED_MARK")
    finally:
        os.rmdir(link)


def test_the_main_session_reads_wherever_as_before(linked, bound):  # noqa: F811
    """主会话读哪儿都行（read_file 本来就能读那个文件）：扫的时候照旧跟着联接走。"""
    assert not bound.is_subagent
    found = search_files.func("SECRET")
    assert "ELSEWHERE-SECRET" in found and "keys/id_rsa.txt" in found


def test_a_file_that_is_itself_a_link_out(bound, workspace, tmp_path_factory):  # noqa: F811
    """不是目录，是一个指到外面的文件链接：一样不读。建不了符号链接的机器上跳过。"""
    outside = tmp_path_factory.mktemp("elsewhere") / "secret.txt"
    outside.write_text("LINKED-FILE-SECRET\n", encoding="utf-8")
    (workspace / "mine.txt").write_text("MINE-FILE\n", encoding="utf-8")
    try:
        os.symlink(str(outside), str(workspace / "notes.txt"))
    except OSError:
        pytest.skip("这台机器上建不了符号链接")
    as_sub_agent(bound, workspace)
    found = search_files.func("SECRET|MINE-FILE")
    assert "LINKED-FILE-SECRET" not in found and "notes.txt" not in found and "MINE-FILE" in found, found


def test_without_a_valid_worktree_nothing_is_listed(bound, workspace):  # noqa: F811
    from src import tools_common
    (workspace / "mine.py").write_text("MINE_MARK = 1\n", encoding="utf-8")
    bound.is_subagent, bound.worktree = True, str(workspace / "没有这个目录")
    stays = tools_common.stays_in_reach()
    assert stays is not None and not stays(str(workspace / "mine.py"))
    bound.is_subagent = False
    assert tools_common.stays_in_reach() is None, "不是子 Agent：不筛"


def test_a_worktree_spelled_through_a_link_is_judged_in_the_spelling_the_tools_report(linked, bound, tmp_path_factory):  # noqa: F811
    """worktree 的路径里本身有联接（用户目录被联接到别的盘）：语言服务器报回来的是系统解析出来的那种写法。「写在 worktree
    里」只认配置里那一种写法的话，这些全算「本来就在外面」照给，顺着联接出去的那几处也给了（评审 2026-12-29）。"""
    import _winapi

    from src import tools_nav
    via = tmp_path_factory.mktemp("via") / "wt"
    _winapi.CreateJunction(str(linked), str(via))
    try:
        as_sub_agent(bound, via)
        real = os.path.realpath(str(linked))
        mine, hidden = os.path.join(real, "mine.py"), os.path.join(real, "keys", "hidden.py")
        ok = tools_nav._reach()
        assert ok(mine) and not ok(hidden), "照解析出来的写法报的：里面的给，顺着联接出去的不给"
        assert ok(str(via / "mine.py")) and not ok(str(via / "keys" / "hidden.py")), "照配置里的写法报的：一样"
        assert ok("\\\\?\\" + mine) and not ok("\\\\?\\" + hidden), "带超长路径前缀的：一样"
    finally:
        os.rmdir(via)


def test_the_long_path_prefix_is_not_part_of_the_path():
    """超长路径的前缀两种都去掉再比：盘符的那种，和网络共享的那种（去掉以后还得是 \\\\主机\\共享 开头，不能成了相对路径——
    那样和谁都比不到一起，算「本来就在外面」照给）。只是改写字，不去连那台主机。"""
    from src import tools_nav
    assert tools_nav._plain("\\\\?\\C:\\Work\\A.py") == tools_nav._plain("C:\\Work\\A.py") == "c:\\work\\a.py"
    assert tools_nav._plain("\\\\?\\UNC\\Host\\Share\\wt\\A.py") == tools_nav._plain("\\\\Host\\Share\\wt\\A.py") == "\\\\host\\share\\wt\\a.py"
    assert os.path.commonpath([tools_nav._plain("\\\\?\\UNC\\Host\\Share\\wt\\A.py"), tools_nav._plain("\\\\host\\share\\wt")]) == "\\\\host\\share\\wt"


def test_a_file_outside_is_only_a_location_and_is_not_opened(linked, bound, tmp_path_factory, monkeypatch):  # noqa: F811
    """本来就在 worktree 外面的文件（标准库、装的包）照给位置，但找引用时不替子 Agent 打开它去看在哪个函数里。
    没打开看的不说成「最外层」——那是看过以后才能说的话；也不当成定义那一行跳过（评审 2027-01-02）。"""
    from src import tools_nav
    outside = tmp_path_factory.mktemp("lib") / "lib.py"
    outside.write_text("def secret_helper():\n    return mine()\n", encoding="utf-8")
    mine = str(linked / "mine.py")
    monkeypatch.setattr(tools_nav, "_references", lambda *a: "不往上查")
    refs = [(str(outside), 2), (str(outside), 1), (mine, 5), (mine, 1)]
    assert tools_nav._Enclosing(str(linked)).of(str(outside), 2)["name"] == "secret_helper", "主会话：照旧"
    seen = tools_nav._callers(refs, tools_nav._Enclosing(str(linked)), str(linked), 2)
    assert [line.split("（", 1)[1] for line in seen] == ["在 secret_helper 里）", "在 mine 里）", "最外层）"], seen      # 定义那一行（lib.py:1）不列
    as_sub_agent(bound, linked)
    where = tools_nav._Enclosing(str(linked))
    assert where.of(str(outside), 2) is None and where.of(mine, 5)["name"] == "mine"
    seen = tools_nav._callers(refs, where, str(linked), 2)
    assert [line.split("（", 1)[1] for line in seen] == ["这个文件在外面，没有打开看它在哪个函数里）"] * 2 + ["在 mine 里）", "最外层）"], seen
    assert where.said(str(outside), 2) == "", "只列一层的时候照旧什么都不说"
