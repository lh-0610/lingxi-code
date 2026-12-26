"""设置里的「插件」页（src/ui/web_settings.py）：选文件夹 → 看里面有什么 → 点了才装。真窗口、假的外壳那头，不起 Electron。

装、开关、删除的规则在 test_plugins.py；这里要紧的是**没点安装就什么都没抄**，做的时候界面不卡，做完列表和 MCP 跟着变。
"""
import os
import pathlib
import tempfile
import threading
import zipfile

import pytest

from src import config_apply, plugins
from src.loop import Timer
from src.ui import web_settings
from test_plugins import manifest, put
from test_shell_popups import answer, click, close  # noqa: F401
from test_shell_settings import back, cfg, do, no_waiting, then  # noqa: F401
from test_shell_view import post, spin, ui, window  # noqa: F401


@pytest.fixture
def kit(tmp_path, cfg, monkeypatch):  # noqa: F811
    root = tmp_path / "下载的" / "kit"
    manifest(root, name="kit", version="1.0", description="团队的一套")
    put(root, commands__ship_dot_md="发版", _dot_mcp_dot_json={"db": {"command": "node", "args": ["s.js"]}},
        hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "跑测试"}]}]}})
    monkeypatch.setattr(web_settings.QFileDialog, "getExistingDirectory", lambda *a: str(root))
    return root


@pytest.fixture
def again(monkeypatch):
    """MCP 重连：不真做，只数。"""
    did = []
    monkeypatch.setattr(config_apply, "restart_mcp", lambda: did.append([*plugins.servers()]))
    return did


def table(w):
    return [op[2] for op in w.wire.ops("settingsList") if op[2]["name"] == "plugins"][-1]


def rows(w):
    return [r for g in table(w)["groups"] for r in g["rows"]]


def settled(w, listed, check=lambda: True):
    """等后台那件做完、列表重发过，再把设置关了。"""
    def go(p):
        spin(lambda: not w.web_popups.settings.plugin_busy and len(w.wire.ops("settingsList")) > listed and check(), what="做完")
        close(w)(p)
    return go


@pytest.fixture
def opened(ui, answer):  # noqa: F811
    """打开设置的插件页，照 steps 一个个答，直到设置关了。一个用例里能开好几次。"""
    answers = answer()

    def go(*steps):
        del ui.wire.said[:]                              # 上一次发的列表，编号都作废了
        answers.steps += steps
        ui._open_settings_menu("plugins")
    return go


def test_install_look_switch_and_delete(ui, opened, kit, again):  # noqa: F811
    seen = []

    opened(do(ui, "installPlugin"), then(lambda p: seen.append(p.view), click(ui, "安装"), back(ui, settled(ui, 0, lambda: again))))
    assert seen[0]["title"] == "安装插件「kit」（1.0）？" and "跑测试" in seen[0]["detail"] and "node s.js" in seen[0]["detail"] and "直接运行" in seen[0]["info"]
    [row] = rows(ui)
    assert (row["name"], row["where"], row["on"]) == ("kit", "1.0", True) and row["text"] == "1 条命令、1 个钩子、1 个 MCP 服务 · 团队的一套" and again == [["kit:db"]]

    opened(then(do(ui, "rowOff", "plugins"), settled(ui, 0, lambda: len(again) == 2)))
    assert plugins.active() == [] and again[-1] == [] and rows(ui)[0]["on"] is False

    opened(do(ui, "deletePlugin", "plugins"), then(click(ui, "删除"), back(ui, settled(ui, 0))))
    assert plugins.installed() == [] and table(ui)["empty"] and (kit / ".mcp.json").is_file()


def test_not_agreeing_copies_nothing(ui, opened, kit, again):  # noqa: F811
    for no in (click(ui, "取消"), close(ui)):
        opened(do(ui, "installPlugin"), then(no, back(ui, close(ui))))
    assert not os.path.exists(plugins.home()) and again == [] and not ui.web_popups.settings.plugin_busy


def test_closing_settings_while_it_looks(ui, opened, kit, again, monkeypatch):  # noqa: F811
    """看文件夹的时候把设置关了：不再弹出来问，也不装。"""
    real, go = plugins.read, threading.Event()
    monkeypatch.setattr(plugins, "read", lambda *a: go.wait(10) and real(*a))
    opened(then(do(ui, "installPlugin"), lambda p: Timer.singleShot(60, ui, lambda: close(ui)(p))))
    assert ui.web_popups.settings.plugin_busy
    go.set()
    spin(lambda: not ui.web_popups.settings.plugin_busy, what="看完")
    assert ui.web_popups.desk.top is None and not os.path.exists(plugins.home())


def test_choosing_nothing_or_something_else(ui, opened, kit, again, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(web_settings.QFileDialog, "getExistingDirectory", lambda *a: "")
    opened(then(do(ui, "installPlugin"), lambda p: Timer.singleShot(30, ui, lambda: close(ui)(p))))
    monkeypatch.setattr(web_settings.QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path / "下载的"))
    said = []
    opened(do(ui, "installPlugin"), then(lambda p: said.append(p.view["text"]), close(ui), back(ui, close(ui))))
    assert "一个一个装" in said[0] and "kit" in said[0]


def test_update_shows_it_again(ui, opened, kit, again):  # noqa: F811
    plugins.install(str(kit), plugins.read(str(kit)))
    manifest(kit, name="kit", version="2.0")
    put(kit, hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "新加的"}]}]}})
    seen = []
    opened(do(ui, "updatePlugin", "plugins"), then(lambda p: seen.append(p.view), click(ui, "更新"), back(ui, settled(ui, 0, lambda: again))))
    assert "1.0 → 2.0" in seen[0]["title"] and "新加的" in seen[0]["detail"] and plugins.find("kit").version == "2.0"
    manifest(kit, name="别的")
    said = []
    opened(do(ui, "updatePlugin", "plugins"), then(lambda p: said.append(p.view["text"]), close(ui), back(ui, close(ui))))
    assert "另一个插件「别的」" in said[0]


def test_a_failure_is_said_and_the_page_is_not_stuck(ui, opened, kit, again, monkeypatch):  # noqa: F811
    def broken(*a):
        raise RuntimeError("想不到的")
    monkeypatch.setattr(plugins, "install", broken)
    said = []
    opened(do(ui, "installPlugin"), click(ui, "安装"), then(lambda p: said.append(p.view["text"]), click(ui, "知道了"), back(ui, close(ui))))
    assert "想不到的" in said[0] and not ui.web_popups.settings.plugin_busy


def test_words_from_the_plugin_are_only_words(ui, opened, kit, again):  # noqa: F811
    manifest(kit, name="kit", displayName="甲\u202e乙", description="第一行\n第二行 <b>粗</b>")
    seen = []
    opened(do(ui, "installPlugin"), then(lambda p: seen.append(p.view), close(ui), back(ui, close(ui))))
    assert "甲乙" in seen[0]["title"] and seen[0]["text"] == "第一行 第二行 <b>粗</b>"


def test_the_composer_lists_them(ui, kit):  # noqa: F811
    plugins.install(str(kit), plugins.read(str(kit)))
    post(ui, t="askCommands", prefix="shi")
    ui.chat_area._flush()
    [op] = ui.wire.ops("commands")
    assert op[2] == [{"name": "kit:ship", "desc": "", "source": "plugin"}]
    assert pathlib.Path(plugins.home()).is_dir()


# ── 从 .zip 装：和从文件夹装同一张确认卡、点了才装 ──

def _unpacked_left():
    return {n for n in os.listdir(tempfile.gettempdir()) if n.startswith("lingxi-plugin-")}


@pytest.fixture(autouse=True)
def own_temp(tmp_path_factory, monkeypatch):
    """每条用例自己的临时目录：并行的测试、开着的灵犀也在系统临时目录里解。"""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path_factory.mktemp("temp")))


def _pack(kit, at):
    """把 kit 文件夹打进 zip（包一层顶层文件夹，像从 GitHub 下载的）。"""
    with zipfile.ZipFile(at, "w", zipfile.ZIP_DEFLATED) as f:
        for p in sorted(kit.rglob("*")):
            if p.is_file():
                f.write(p, f"kit/{p.relative_to(kit).as_posix()}")


@pytest.fixture
def zip_kit(tmp_path, cfg, kit, monkeypatch):  # noqa: F811
    z = tmp_path / "下载的" / "kit.zip"
    _pack(kit, z)
    monkeypatch.setattr(web_settings.QFileDialog, "getOpenFileName", lambda *a: (str(z), ""))
    return z


def test_install_from_zip_lists_what_runs_first(ui, opened, zip_kit, again):  # noqa: F811
    before = _unpacked_left()
    seen = []
    opened(do(ui, "installPluginZip"), then(lambda p: seen.append(p.view), click(ui, "安装"), back(ui, settled(ui, 0, lambda: again))))
    assert seen[0]["title"] == "安装插件「kit」（1.0）？" and "跑测试" in seen[0]["detail"] and "node s.js" in seen[0]["detail"] and "直接运行" in seen[0]["info"]
    [row] = rows(ui)
    assert (row["name"], row["where"], row["on"]) == ("kit", "1.0", True) and again == [["kit:db"]]
    p = plugins.find("kit")
    assert p.via == "zip" and p.source == os.path.realpath(zip_kit)
    assert _unpacked_left() == before


def test_zip_not_agreeing_copies_nothing(ui, opened, zip_kit, again):  # noqa: F811
    before = _unpacked_left()
    for no in (click(ui, "取消"), close(ui)):
        opened(do(ui, "installPluginZip"), then(no, back(ui, close(ui))))
    assert not os.path.exists(plugins.home()) and again == [] and not ui.web_popups.settings.plugin_busy
    spin(lambda: _unpacked_left() == before, what="删掉解出来的")


def test_a_zip_that_does_not_go_in_leaves_nothing(ui, opened, zip_kit, again, monkeypatch):  # noqa: F811
    def full(*_a, **_k):
        raise OSError("磁盘满了")
    monkeypatch.setattr(plugins, "install", full)
    said = []
    opened(do(ui, "installPluginZip"), click(ui, "安装"), then(lambda p: said.append((p.view["title"], p.view["detail"], _unpacked_left())), click(ui, "知道了"), back(ui, close(ui))))
    assert said == [("没装上", "磁盘满了", set())]


def test_the_window_does_not_wait_for_the_unpacked_files_to_go(ui, opened, zip_kit, again, monkeypatch):  # noqa: F811
    """上万个文件要删好几秒：点了取消、看的时候关了设置，都不能在界面线程里删（2026-12-26 验收）。"""
    where, real, look, go = [], plugins.Unpacked.close, plugins.unpack, threading.Event()
    monkeypatch.setattr(plugins.Unpacked, "close", lambda self: (where.append(threading.current_thread() is threading.main_thread()), real(self)))
    opened(do(ui, "installPluginZip"), then(click(ui, "取消"), back(ui, close(ui))))
    spin(lambda: where and not _unpacked_left(), what="取消以后删掉")
    monkeypatch.setattr(plugins, "unpack", lambda *a: go.wait(10) and look(*a))
    opened(then(do(ui, "installPluginZip"), lambda p: Timer.singleShot(60, ui, lambda: close(ui)(p))))
    go.set()
    spin(lambda: len(where) == 2 and not _unpacked_left(), what="关了设置以后删掉")
    assert where == [False, False]


def test_closing_settings_while_a_zip_is_looked_at(ui, opened, zip_kit, again, monkeypatch):  # noqa: F811
    real, go = plugins.unpack, threading.Event()
    monkeypatch.setattr(plugins, "unpack", lambda *a: go.wait(10) and real(*a))
    before = _unpacked_left()
    opened(then(do(ui, "installPluginZip"), lambda p: Timer.singleShot(60, ui, lambda: close(ui)(p))))
    assert ui.web_popups.settings.plugin_busy
    go.set()
    spin(lambda: not ui.web_popups.settings.plugin_busy, what="看完")
    assert ui.web_popups.desk.top is None and not os.path.exists(plugins.home())
    spin(lambda: _unpacked_left() == before, what="删掉解出来的")


def test_choosing_no_zip_does_nothing(ui, opened, zip_kit, again, monkeypatch):  # noqa: F811
    monkeypatch.setattr(web_settings.QFileDialog, "getOpenFileName", lambda *a: ("", ""))
    opened(then(do(ui, "installPluginZip"), lambda p: Timer.singleShot(30, ui, lambda: close(ui)(p))))
    assert not os.path.exists(plugins.home()) and again == [] and not ui.web_popups.settings.plugin_busy


def test_a_zip_that_is_not_one_is_said(ui, opened, zip_kit, again, tmp_path, monkeypatch):  # noqa: F811
    bad = tmp_path / "坏的.zip"
    bad.write_text("不是压缩包", encoding="utf-8")
    monkeypatch.setattr(web_settings.QFileDialog, "getOpenFileName", lambda *a: (str(bad), ""))
    said = []
    opened(do(ui, "installPluginZip"), then(lambda p: said.append(p.view), close(ui), back(ui, close(ui))))
    assert "不是 zip" in said[0]["text"] and "坏的.zip" in said[0]["detail"] and said[0]["detailLabel"] == "选择的压缩包"
    assert not os.path.exists(plugins.home()) and not ui.web_popups.settings.plugin_busy


def test_update_from_zip_looks_again(ui, opened, zip_kit, again):  # noqa: F811
    before = _unpacked_left()
    with plugins.unpack(str(zip_kit)) as u:
        plugins.install(u.folder, u.read(), archive=u.archive)
    kit = zip_kit.parent / "kit"
    manifest(kit, name="kit", version="2.0")
    put(kit, hooks__hooks_dot_json={"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "新加的"}]}]}})
    _pack(kit, zip_kit)
    seen = []
    opened(do(ui, "updatePlugin", "plugins"), then(lambda p: seen.append(p.view), click(ui, "更新"), back(ui, settled(ui, 0, lambda: again))))
    assert "1.0 → 2.0" in seen[0]["title"] and "新加的" in seen[0]["detail"]
    p = plugins.find("kit")
    assert p.version == "2.0" and p.via == "zip" and p.source == os.path.realpath(zip_kit)
    assert _unpacked_left() == before
