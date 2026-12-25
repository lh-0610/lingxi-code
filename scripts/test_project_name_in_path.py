"""相对路径前面多写了一层项目文件夹自己的名字：认得出来（tools_common._resolve_path）。"""
import os

import pytest

import src.tools as tools
from src import session
from src.tools_common import _resolve_path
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
        assert os.path.samefile(_resolve_path(path), shop / "src" / "a.py"), path
    assert "x = 1" in tools.read_file.invoke({"path": f"{name}/src/a.py"}) and "a.py" in tools.list_directory.invoke({"path": f"{name}/src"})


def test_only_when_it_is_clear(shop):
    name = shop.name
    same = lambda p, q: os.path.normcase(_resolve_path(p)) == os.path.normcase(str(q))       # noqa: E731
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
    assert os.path.samefile(_resolve_path(f"{shop.name}/src/a.py"), copy / "src" / "a.py")
