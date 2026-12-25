"""相对路径前面多写了一层项目文件夹自己的名字：认得出来（tools_common._resolve_path）。"""
import os

import pytest

import src.tools as tools
from src import session
from src.tools_common import _find_path, _resolve_path
from test_tools_fs import _no_real_models, bound, workspace  # noqa: F401

# ruff: noqa: F811


@pytest.fixture
def shop(workspace):
    (workspace / "src").mkdir()
    (workspace / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    return workspace


def test_the_extra_name_is_dropped(shop):
    name = shop.name
    for path in (f"{name}/src/a.py", f"./{name}\\src\\a.py", f"{name.upper()}/src/a.py"):
        assert os.path.samefile(_find_path(path), shop / "src" / "a.py"), path
    assert "x = 1" in tools.read_file.invoke({"path": f"{name}/src/a.py"}) and "a.py" in tools.list_directory.invoke({"path": f"{name}/src"})


def test_only_when_it_is_clear(shop):
    name = shop.name
    same = lambda p, q: os.path.normcase(_find_path(p)) == os.path.normcase(str(q))       # noqa: E731
    assert same(f"{name}/新的.py", shop / name / "新的.py"), "两边都没有：照写的来，新项目里建同名的包很常见"
    assert same(name, shop / name), "只写了名字：不能当成整个项目，删除、移动会出大事"
    assert same(f"别的/{name}/src/a.py", shop / "别的" / name / "src" / "a.py") and same("src/a.py", shop / "src" / "a.py")
    assert same(f"../{name}/src/a.py", shop / "src" / "a.py")
    (shop / name / "src").mkdir(parents=True)
    assert same(f"{name}/src/a.py", shop / name / "src" / "a.py"), "真有同名的子文件夹：就是它"


def test_in_an_isolated_copy_the_project_keeps_its_name(shop, tmp_path, monkeypatch):
    copy = tmp_path / "隔离区-1"
    (copy / "src").mkdir(parents=True)
    (copy / "src" / "a.py").write_text("y", encoding="utf-8")
    sess = session.current_session()
    sess.project = str(shop)
    monkeypatch.setattr(sess, "worktree", str(copy))
    assert os.path.samefile(_find_path(f"{shop.name}/src/a.py"), copy / "src" / "a.py")


def test_a_space_between_chinese_and_latin(shop, tmp_path):
    """qwen 把「拼PDF」写成「拼 PDF」：整条路径撞三次墙。"""
    (shop / "拼PDF" / "2026年").mkdir(parents=True)
    (shop / "拼PDF" / "2026年" / "a.txt").write_text("1", encoding="utf-8")
    right = shop / "拼PDF" / "2026年" / "a.txt"
    for path in ("拼 PDF/2026年/a.txt", "拼 PDF/2026 年/a.txt", str(shop / "拼 PDF" / "2026年" / "a.txt")):
        assert os.path.samefile(_resolve_path(path), right), path
    assert _resolve_path("拼 PDF/新的.txt") == str(shop / "拼PDF" / "新的.txt"), "新文件放进那个文件夹"


def test_spaces_that_mean_something_stay(shop):
    same = lambda p, *q: os.path.normcase(_resolve_path(p)) == os.path.normcase(str(shop.joinpath(*q)))       # noqa: E731
    (shop / "报告V2.docx").write_text("1", encoding="utf-8")
    assert same("报告 V2.docx", "报告 V2.docx"), "新建的文件不能变成盖掉另一个"
    (shop / "资料 A").mkdir()
    (shop / "资料A").mkdir()
    assert same("资料 A/x.txt", "资料 A", "x.txt"), "真有带空格的就是它"
    assert same("没有 X/x.txt", "没有 X", "x.txt") and same("my dir/x.txt", "my dir", "x.txt")


def test_new_files_go_where_it_was_written(shop):
    """项目 shop 根下有 main.py，要新建包 shop/main.py：去掉一层就把根下的盖掉了。"""
    (shop / "main.py").write_text("根下的\n", encoding="utf-8")
    tools.write_file.invoke({"path": f"{shop.name}/main.py", "content": "包里的\n"})
    assert (shop / "main.py").read_text(encoding="utf-8") == "根下的\n" and (shop / shop.name / "main.py").read_text(encoding="utf-8") == "包里的\n"


def test_git_tools_understand_it_too(shop):
    import subprocess
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm", "first"]):
        subprocess.run(["git", *args], cwd=shop, check=True, capture_output=True, stdin=subprocess.DEVNULL)
    (shop / "src" / "a.py").write_text("x = 2\n", encoding="utf-8")
    assert "+x = 2" in tools.git_diff.invoke({"path": f"{shop.name}/src/a.py"}), "以前有改动也回「工作区干净」"
    assert "first" in tools.git_log.invoke({"path": f"{shop.name}/src/a.py"})


def test_the_project_name_alone_is_the_whole_project(shop):
    """git_diff("shop") 以前回「工作区干净」：没有叫这个的文件夹，自然没有改动。真模型的定时任务里就这么写的。"""
    import subprocess
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm", "first"]):
        subprocess.run(["git", *args], cwd=shop, check=True, capture_output=True, stdin=subprocess.DEVNULL)
    (shop / "src" / "a.py").write_text("x = 2\n", encoding="utf-8")
    assert "+x = 2" in tools.git_diff.invoke({"path": shop.name}) and "first" in tools.git_log.invoke({"path": shop.name})
    from src.tools_common import _find_path, confined
    assert confined(shop.name)[0] == str(shop) and _find_path(shop.name) != str(shop), "删除、移动用的那个不认：不能删掉整个项目"
    (shop / shop.name).mkdir()
    assert confined(shop.name)[0] == str(shop / shop.name), "真有叫这个的子文件夹，就是它"
