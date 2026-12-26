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


# ── 独立评审（2026-12-27）真跑出来的几条 ──

def test_a_program_that_never_answers_does_not_hold_the_check(workspace, monkeypatch, tmp_path):  # noqa: F811
    """git 是个 .cmd 外壳、里面那层卡住：以前 10 秒的时限守不住（实测等了 45 秒），还报成「没找到 git」。"""
    import sys
    import time

    from src.win_job import alive
    note = tmp_path / "pid.txt"
    inner = tmp_path / "inner.py"
    inner.write_text(f"import os, time\nopen({str(note)!r}, 'w').write(str(os.getpid()))\ntime.sleep(120)\n", encoding="utf-8")
    shell = tmp_path / "git.cmd"
    shell.write_text(f'@"{sys.executable}" "{inner}" %*\r\n', encoding="gbk")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: str(shell) if name == "git" else None)
    monkeypatch.setattr(doctor, "VERSION_TIMEOUT_S", 2)
    start = time.monotonic()
    found = {c.what: c for c in doctor._programs()}
    assert time.monotonic() - start < 15
    assert "git 没答上来" in found and str(shell) in found["git 没答上来"].note and "没找到 git" not in found and found["git 没答上来"].level == doctor.BAD
    time.sleep(0.5)
    assert not alive(int(note.read_text())), "里面那层也结束了"


def test_a_program_that_answers_with_an_error_is_not_called_missing(workspace, monkeypatch, tmp_path):  # noqa: F811
    shell = tmp_path / "gh.cmd"
    shell.write_text("@echo broken install& exit /b 3\r\n", encoding="gbk")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: str(shell) if name == "gh" else None)
    found = {c.what: c for c in doctor._programs()}
    assert "gh 没答上来" in found and "没找到 gh（GitHub 命令行）" not in found


def test_a_key_in_a_server_address_is_not_shown(workspace, monkeypatch):  # noqa: F811
    """MCP 服务的网址里常带着密钥（…/sse?api_key=…），连不上时报错原文里就有它。"""
    said = "连接失败：Client error '401 Unauthorized' for url 'http://alice:pw-SECRET@127.0.0.1:51811/sse?api_key=sk-THIS-MUST-NOT-APPEAR-1234567890&x=1'"
    assert mcp_client.no_url_secrets(said) == "连接失败：Client error '401 Unauthorized' for url 'http://127.0.0.1:51811/sse?…'"
    assert mcp_client.no_url_secrets("https://a.example/mcp 连不上") == "https://a.example/mcp 连不上" and mcp_client.no_url_secrets(ValueError("没有网址")) == "没有网址"
    monkeypatch.setattr(mcp_client, "_configured", {"账本": {}})
    monkeypatch.setattr(mcp_client, "_sessions", {})
    monkeypatch.setattr(mcp_client, "_server_errors", {"账本": said})
    text = doctor.report(None)
    assert "MCP 服务 账本 没连上" in text and "sk-THIS-MUST-NOT-APPEAR" not in text and "pw-SECRET" not in text and "127.0.0.1:51811/sse?…" in text


def test_the_address_cleaner_is_quick_on_long_input(workspace):  # noqa: F811
    import time
    start = time.monotonic()
    for text in ("http://" + "a" * 60_000, "http://" * 20_000, "http://a/" + "?" * 60_000, "x" * 60_000 + "http://a@b@c@" * 5000):
        mcp_client.no_url_secrets(text)
    assert time.monotonic() - start < 3


def test_a_model_that_needs_a_local_program_is_not_ready_without_it(workspace, monkeypatch):  # noqa: F811
    """Claude Code、Ollama 不要密钥，「没有配置问题」对它们永远成立：程序都没装的不能算能用。"""
    names = [("Claude Code", "claude-code", "x", None), ("本地", "ollama", "q", None), ("云", "deepseek", "d", None)]
    monkeypatch.setattr(models, "MODEL_LIST", names)
    monkeypatch.setattr(models, "get_model_config_issues", lambda index=None: [])
    monkeypatch.setattr(state, "current_model_index", 0)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    part = doctor._models()
    assert part[0].level == doctor.BAD and "没找到 claude" in part[0].note and part[1].what == "1 个模型能直接用" and "另有 2 个" in part[1].note
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "C:/x/" + name)
    part = doctor._models()
    assert part[0].level == doctor.OK and part[1].what == "3 个模型能直接用" and part[1].note == ""


# ── 只审修复的那一轮（2026-12-27）真跑出来的 ──

@pytest.mark.parametrize("text, want", [
    ("wss://u:p@host.example/ws?token=abc", "wss://host.example/ws?…"), ("http://h/a#access_token=abc", "http://h/a#…"),
    ("连 http://[::1]:8080/sse?k=v 失败", "连 http://[::1]:8080/sse?… 失败"), ("https://h", "https://h"), ("没有网址 a?b=c", "没有网址 a?b=c")])
def test_other_shapes_of_addresses(text, want):
    assert mcp_client.no_url_secrets(text) == want


def test_ollama_on_another_machine_needs_no_local_program(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "MODEL_LIST", [("本地", "ollama", "q", None)])
    monkeypatch.setattr(models, "get_model_config_issues", lambda index=None: [])
    monkeypatch.setattr(state, "current_model_index", 0)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    monkeypatch.setattr(config, "OLLAMA_BASE_URL", "http://192.168.1.20:11434", raising=False)
    assert doctor._models()[0].level == doctor.OK
    for remote in ("192.168.1.5:11434", "myserver:11434", "192.168.1.5", "https://ollama.example.com"):      # 没写 http:// 的 Ollama 自己会补
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", remote, raising=False)
        assert doctor._models()[0].level == doctor.OK, remote
    for local in ("http://127.0.0.1:11434", "localhost:11434", "http://[::1]:11434", "", "http://[::1"):      # 最后一个写坏了：当本机，不抛
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", local, raising=False)
        assert doctor._models()[0].level == doctor.BAD, local


def test_the_version_is_kept_when_only_the_wrapper_left(workspace, monkeypatch, tmp_path):  # noqa: F811
    """外壳答完版本号就退了，它起的程序还占着输出管道：读到的版本号照样算数，别报成「没答上来」。"""
    import sys
    inner = tmp_path / "inner.py"
    inner.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    shell = tmp_path / "git.cmd"
    shell.write_text(f'@echo git version 9.9.9\r\n@start /b "" "{sys.executable}" "{inner}"\r\n', encoding="gbk")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: str(shell) if name == "git" else None)
    monkeypatch.setattr(doctor, "VERSION_TIMEOUT_S", 3)
    assert doctor._version("git", "--version") == (str(shell), "git version 9.9.9")

