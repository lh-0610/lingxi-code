"""/doctor（src/doctor.py）：环境自检。只看不改；缺什么、少了哪块功能、怎么补，一次说完。"""
import json
import os
import pathlib

import pytest

from src import config, doctor, hooks, mcp_client, models, paths, plugins, state, win_rights
from test_tools_fs import _no_real_models, workspace  # noqa: F401


def _by(found, level):
    return [c for _title, part in found for c in part if c.level == level]


def test_the_report_puts_what_needs_doing_first(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)                       # 没有 git、gh
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: None if name == "pptx" else object())
    text = doctor.report(None)
    head, _, rest = text.partition("\n\n正常的：")
    assert text.startswith("环境自检：") and "要处理的：" in head and "✗ 没找到 git" in head and "git-scm.com" in head
    assert head.index("要处理的：") < head.index("没装，用到再装就行：")
    assert "· 没装 python-pptx\n     少了：生成和修改 PPT。装：pip install python-pptx" in head and "没找到 gh" in head
    assert "openpyxl" in rest and "python-pptx" not in rest and "只看不改" in rest


def test_the_packed_program_does_not_say_pip(workspace, monkeypatch):  # noqa: F811
    """安装包里的 Python 是打进去的，没有 pip。"""
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: None if name == "pptx" else object())
    monkeypatch.setattr(doctor.sys, "frozen", True, raising=False)
    [missing] = [c for c in doctor._libraries() if c.level == doctor.MISSING]
    assert "pip" not in missing.note and "安装包里没带" in missing.note and "生成和修改 PPT" in missing.note


def test_everything_fine_is_one_short_line(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(doctor, "checks", lambda project=None: [("基本", [doctor.Check(doctor.OK, "灵犀", "1.0")])])
    assert doctor.report(None).splitlines()[0] == "环境自检：1 项都正常。" and "要处理的" not in doctor.report(None)


def test_a_key_is_never_shown(workspace, monkeypatch):  # noqa: F811
    secret = "sk-THIS-MUST-NOT-APPEAR-1234567890"
    for name in ("CLOUD_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "GOOGLE_API_KEY", "MIMO_API_KEY", "RESPONSES_API_KEY"):
        monkeypatch.setattr(config, name, secret, raising=False)
    cfg = pathlib.Path(paths.CONFIG_PATH)
    assert secret not in doctor.report(None) and (not cfg.exists() or secret not in cfg.read_text(encoding="utf-8", errors="replace"))


def test_the_model_in_use_and_how_many_work(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "partition_models", lambda: ([], [0, 1]))
    monkeypatch.setattr(models, "get_model_config_issues", lambda index=None: ["X 需要先在设置里填 x_api_key。"])
    bad = {c.what: c.note for c in _by(doctor.checks(None), doctor.BAD)}
    assert "没有一个模型能直接用" in bad and any("还用不了" in what and "x_api_key" in note for what, note in bad.items())


def test_one_part_failing_leaves_the_rest(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(doctor, "_models", lambda: 1 / 0)
    found = dict(doctor.checks(None))
    assert found["模型"] == [doctor.Check(doctor.BAD, "模型没查成", "ZeroDivisionError：division by zero")] and "基本" in found and "可选的库" in found


def test_stopped_plugins_bad_hooks_and_dead_mcp_servers_are_listed(workspace, monkeypatch):  # noqa: F811
    broken = pathlib.Path(plugins.home()) / "坏的"
    (broken / "commands").mkdir(parents=True)
    (broken / "commands" / "a.md").write_text("x", encoding="utf-8")
    (broken / plugins.MARK).write_text("{not json", encoding="utf-8")
    pathlib.Path(hooks.mine_path()).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(hooks.mine_path()).write_text(json.dumps({"不是时机": []}), encoding="utf-8")
    monkeypatch.setattr(mcp_client, "_configured", {"账本": {}, "好的": {}})
    monkeypatch.setattr(mcp_client, "_sessions", {"好的": object()})
    monkeypatch.setattr(mcp_client, "_server_errors", {"账本": "node 没找到"})
    found = doctor.checks(None)
    bad = {c.what: c.note for c in _by(found, doctor.BAD)}
    assert "写得不对" in bad["插件「坏的」停着"] and "不认识的时机" in bad["钩子配置有问题"] and bad["MCP 服务 账本 没连上"] == "node 没找到"
    assert "MCP 服务 好的" in [c.what for c in _by(found, doctor.OK)]


@pytest.mark.parametrize("elevated, dropping, level, words", [(False, False, None, ""), (True, True, doctor.OK, "会去掉它再跑"), (True, False, doctor.BAD, "也带着")])
def test_administrator_rights_are_said(workspace, monkeypatch, elevated, dropping, level, words):  # noqa: F811
    monkeypatch.setattr(win_rights, "elevated", lambda: elevated)
    monkeypatch.setattr(win_rights, "dropping", lambda: dropping)
    part = dict(doctor.checks(None)).get("权限", [])
    assert ([c.level for c in part] == [level] and words in part[0].what + part[0].note) if level else part == []


def test_a_full_disk_and_a_spoiled_config_need_doing(workspace, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda path: type("U", (), {"free": 5 * 1024 ** 2})())
    cfg = tmp_path / "config.json"
    cfg.write_text("{坏的", encoding="utf-8")
    monkeypatch.setattr(paths, "CONFIG_PATH", str(cfg))
    monkeypatch.setattr(config, "CONFIG_PATH", str(cfg), raising=False)
    bad = {c.what: c.note for c in _by(doctor.checks(None), doctor.BAD)}
    assert "只剩 5 MB" in bad["数据目录所在的盘快满了"] and str(cfg) in bad["配置文件读不了或者格式不对"]


def test_it_changes_nothing(workspace, monkeypatch):  # noqa: F811
    """只看不改：数据目录里不多不少，没留下试写的文件。"""
    def listing():
        return sorted(os.path.join(base, n) for base, _dirs, names in os.walk(paths.get_data_dir()) for n in names)
    os.makedirs(paths.memory_dir(), exist_ok=True)
    before = listing()
    doctor.report(None)
    assert listing() == before
