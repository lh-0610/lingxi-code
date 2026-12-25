"""安装程序脚本和打包配置对得上：exe 名、产物目录、语言文件、版本号。

installer/lingxi.iss 按名字去 dist 里拿 PyInstaller 的产物，lingxi.spec 改了名字而这边没跟上的话，
编译安装程序时才报「找不到文件」，或者更糟：快捷方式指向一个不存在的 exe。
"""
import importlib.util
import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8-sig") as f:
        return f.read()


def _iss_define(text, name):
    return re.search(rf'^#define {name} "([^"]+)"', text, re.M).group(1)


def test_installer_takes_the_exe_and_folder_the_spec_produces():
    spec = _read("lingxi.spec")
    iss = _read("installer", "lingxi.iss")
    names = re.findall(r"^\s*name='([^']+)'", spec, re.M)
    assert len(names) == 2, "EXE 和 COLLECT 各一个 name"
    exe_name, folder = names
    assert _iss_define(iss, "AppExe") == exe_name + ".exe"
    assert _iss_define(iss, "AppName") == folder
    assert r'Source: "..\dist\{#AppName}\*"' in iss


def test_language_file_is_in_the_repo():
    iss = _read("installer", "lingxi.iss")
    for name in re.findall(r'MessagesFile: "([^"]+)"', iss):
        assert os.path.isfile(os.path.join(ROOT, "installer", name)), name


def test_build_script_reads_the_app_version():
    spec = importlib.util.spec_from_file_location("installer_build", os.path.join(ROOT, "installer", "build.py"))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    from src import __version__
    assert build.app_version() == __version__


# ── 角色卡：用户的东西，装新版不能丢，也不能把自己的发出去 ──

def test_only_the_template_card_ships():
    """在主目录打包时 roles/ 里有自己的卡（没进仓库）。整个目录打进去，它们就跟着公开的安装包出去了。"""
    spec = _read("lingxi.spec")
    assert "('roles/example.md', 'roles')" in spec and "('roles', 'roles')" not in spec


def _iscc():
    spec = importlib.util.spec_from_file_location("installer_build", os.path.join(ROOT, "installer", "build.py"))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    try:
        return build.find_iscc()
    except SystemExit:
        return ""


@pytest.fixture(scope="module")
def setup_exe(tmp_path_factory):
    """真的脚本编出来的小安装包：程序换成一个小文件，编号、数据目录换成临时的，不登记卸载、不建快捷方式。"""
    iscc = _iscc()
    if not iscc:
        pytest.skip("没装 Inno Setup")
    tmp = tmp_path_factory.mktemp("setup")
    new = tmp / "new" / "backend" / "_internal" / "roles"
    new.mkdir(parents=True)
    (new / "example.md").write_text("新模板", encoding="utf-8")
    (tmp / "new" / "灵犀Code.exe").write_text("新程序", encoding="utf-8")
    iss = _read("installer", "lingxi.iss")
    for old, now in ((r"{{7F15B274-7F42-420F-B524-1DDC64F14347}", "lingxi-test-roles"),
                     (r"{userappdata}\灵犀\roles", str(tmp / "data" / "roles")),
                     (r"..\dist\{#AppName}\*", str(tmp / "new" / "*")),
                     (r"OutputDir=..\dist", f"OutputDir={tmp}"),
                     (r"..\icon.ico", os.path.join(ROOT, "icon.ico")),
                     ('MessagesFile: "ChineseSimplified.isl"', f'MessagesFile: "{os.path.join(ROOT, "installer", "ChineseSimplified.isl")}"'),
                     ("Compression=lzma2/max", "Compression=none\nUninstallable=no\nCreateUninstallRegKey=no")):
        assert iss.count(old) == 1, old
        iss = iss.replace(old, now)
    iss = re.sub(r"\[Icons\].*?(?=\[Run\])", "", iss, flags=re.S)
    (tmp / "t.iss").write_text(iss, encoding="utf-8-sig")
    done = subprocess.run([iscc, "/Q", str(tmp / "t.iss")], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return str(tmp / "LingxiCode-Setup-0.0.0.exe"), tmp / "data" / "roles"


def _install(setup_exe, app):
    return subprocess.run([setup_exe, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={app}"], stdin=subprocess.DEVNULL, timeout=120).returncode


@pytest.fixture
def old_app(setup_exe, tmp_path):
    """装着的旧版。"""
    shutil.rmtree(setup_exe[1].parent, ignore_errors=True)

    def make(where):
        roles = tmp_path / "灵犀 Code" / where
        roles.mkdir(parents=True)
        (roles / "example.md").write_text("旧模板", encoding="utf-8")
        (roles / "小夏.md").write_text("我的卡", encoding="utf-8")
        return tmp_path / "灵犀 Code"
    return make


@pytest.mark.parametrize("where", ["backend/_internal/roles", "_internal/roles"])
def test_upgrading_keeps_my_cards(setup_exe, old_app, where):
    app, (exe, data) = old_app(where), setup_exe
    assert _install(exe, app) == 0
    assert (app / "灵犀Code.exe").read_text(encoding="utf-8") == "新程序"
    assert not (app / where / "小夏.md").exists(), "旧目录照样清掉"
    assert (data / "小夏.md").read_text(encoding="utf-8") == "我的卡"


def test_a_card_already_moved_is_not_overwritten(setup_exe, old_app):
    app, (exe, data) = old_app("backend/_internal/roles"), setup_exe
    data.mkdir(parents=True)
    (data / "小夏.md").write_text("后来改过的", encoding="utf-8")
    assert _install(exe, app) == 0
    assert (data / "小夏.md").read_text(encoding="utf-8") == "后来改过的"


def test_a_card_that_cannot_be_moved_stops_the_install(setup_exe, old_app):
    app, (exe, data) = old_app("backend/_internal/roles"), setup_exe
    data.parent.mkdir(parents=True)
    data.write_text("挡路的文件，建不出目录", encoding="utf-8")
    assert _install(exe, app) != 0
    assert (app / "backend/_internal/roles/小夏.md").read_text(encoding="utf-8") == "我的卡"


def test_a_fresh_install_has_nothing_to_move(setup_exe, tmp_path):
    exe, data = setup_exe
    shutil.rmtree(data.parent, ignore_errors=True)
    assert _install(exe, tmp_path / "新装") == 0
    assert (tmp_path / "新装" / "灵犀Code.exe").exists() and not data.exists()
