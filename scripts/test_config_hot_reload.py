"""设置热更新：改 config.json（设置里保存 / 手改文件）不用重启就生效。

① config.reload 就地重算常量、报出变了哪些；文件坏了什么都不动
② 模型列表就地重建，各会话的模型对回新列表；删掉的退回默认模型
③ 新的密钥真的进了模型客户端（以前 models 在导入期抄走了 key，改了也用旧的）
④ 遥控轮询换线程时，还卡在长轮询里的旧线程不再处理它拿到的消息
⑤ 手改 config.json 也生效，界面跟着变、说一声（设置窗口保存的在 test_shell_settings.py）
"""
import json
import os

import pytest

from fake_shell import one_window, ready, spin
from src import agent, config, config_apply, models, session
from src.loop import loop


def _deepseek_index():
    return next(i for i, (_, t, m, _) in enumerate(models.MODEL_LIST)
                if (t, m) == ("deepseek", "deepseek-flash"))


# ── ① config.reload ─────────────────────────────────────────

def test_reload_updates_constants_in_place_and_reports_changes():
    changed = config.reload({"deepseek_api_key": "sk-one", "agent_max_rounds": 7})
    assert config.DEEPSEEK_API_KEY == "sk-one"
    assert config.AGENT_MAX_ROUNDS == 7
    # 派生项跟着重算（responses 没单独配 key 时复用 deepseek 的）
    assert config.RESPONSES_API_KEY == "sk-one"
    assert {"DEEPSEEK_API_KEY", "AGENT_MAX_ROUNDS", "RESPONSES_API_KEY"} <= changed
    # 同样的内容再来一次：什么都没变
    assert config.reload({"deepseek_api_key": "sk-one", "agent_max_rounds": 7}) == set()
    # 去掉的键回到默认值，而不是留着上一次的
    config.reload({})
    assert config.DEEPSEEK_API_KEY == "" and config.AGENT_MAX_ROUNDS != 7


def test_reload_uses_the_given_content_not_a_second_read(tmp_path, monkeypatch):
    """传进来的内容就是要用的：不再读一遍盘（两次读之间文件可能正被写一半）。"""
    monkeypatch.setattr(config, "CONFIG_PATH", str(tmp_path / "config.json"))
    (tmp_path / "config.json").write_text('{"deepseek_api_key": "sk-on-disk"', encoding="utf-8")
    config.reload({"deepseek_api_key": "sk-given"})
    assert config.DEEPSEEK_API_KEY == "sk-given"


def test_broken_file_keeps_current_config(tmp_path, monkeypatch):
    config.reload({"deepseek_api_key": "sk-keep"})
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_PATH", str(path))
    path.write_text('{"deepseek_api_key": "sk-half', encoding="utf-8")   # 写到一半
    assert config.reload() is None
    assert config_apply.reload_and_apply() is None
    assert config.DEEPSEEK_API_KEY == "sk-keep"   # 没被清成空配置
    path.write_text('["not", "an", "object"]', encoding="utf-8")
    assert config.reload() is None
    assert config.DEEPSEEK_API_KEY == "sk-keep"


# ── ② 模型列表 ───────────────────────────────────────────────

def test_model_list_is_rebuilt_in_place():
    """`from .models import MODEL_LIST` 抄走的是同一个 list：换对象的话 agent 那边还指着旧表。"""
    alias = models.MODEL_LIST
    assert agent.MODEL_LIST is alias
    config.reload({"custom_models": [{"name": "新模型", "model_id": "m-new", "protocol": "openai"}]})
    models.refresh_model_list()
    assert models.MODEL_LIST is alias and agent.MODEL_LIST is alias
    assert ("⚙ 新模型", "custom", "m-new", False) in alias


def test_sessions_follow_their_model_and_fall_back_when_it_is_removed(monkeypatch):
    # 回退走「打开时选哪个」：上次用的模型（别的测试可能记过）不算，只看 default_model_id
    monkeypatch.setattr(models, "last_model_index", lambda: None)
    config.reload({"deepseek_models": ["deepseek-flash", "deepseek-v4-pro"]})
    config_apply.apply({"DEEPSEEK_MODELS"})
    keep = _deepseek_index()
    gone = next(i for i, (_, t, m, _) in enumerate(models.MODEL_LIST) if m == "deepseek-v4-pro")
    active = session.get_active()
    other = session.Session()
    other_key = session.register(other)
    try:
        active.current_model_index = keep
        other.current_model_index = gone
        # 在前面加两个 mimo 模型：deepseek 的下标往后挪；v4-pro 删掉
        res = config_apply.reload_and_apply({
            "mimo_models": ["mimo-a", "mimo-b", "mimo-v2.5-pro"],
            "deepseek_models": ["deepseek-flash"],
        })
        assert res.models_changed
        assert models.MODEL_LIST[active.current_model_index][1:3] == ("deepseek", "deepseek-flash")
        assert active.current_model_index != keep    # 真的挪了位置，不是碰巧没动
        # v4-pro 没了：退回默认模型（default_model_id 默认 mimo-v2.5-pro），并报出来
        assert models.MODEL_LIST[other.current_model_index][2] == "mimo-v2.5-pro"
        # 注册表里可能还有别的测试留下的会话，只看这两个
        mine = [(s, old) for s, old, _ in res.model_fallbacks if s in (active, other)]
        assert mine == [(other, "deepseek-v4-pro")]
    finally:
        session.drop(other_key)


# ── ③ 新密钥进客户端 ─────────────────────────────────────────

def test_new_key_reaches_the_model_client():
    config_apply.reload_and_apply({"deepseek_api_key": "sk-old"})
    sess = session.get_active()
    sess.current_model_index = _deepseek_index()
    llm, _ = agent.resolve_bound_llm(sess)
    assert llm.openai_api_key.get_secret_value() == "sk-old"

    res = config_apply.reload_and_apply({"deepseek_api_key": "sk-new",
                                         "deepseek_base_url": "https://example.invalid/v1"})
    assert res.models_changed
    llm, _ = agent.resolve_bound_llm(sess)
    assert llm.openai_api_key.get_secret_value() == "sk-new"
    assert str(llm.openai_api_base).startswith("https://example.invalid")


def test_unrelated_change_does_not_touch_models(monkeypatch):
    called = []
    monkeypatch.setattr(config_apply, "_refresh_models", lambda: called.append(1) or [])
    res = config_apply.reload_and_apply({"web_search_api_key": "tvly-x", "agent_max_rounds": 9})
    assert res.changed and not res.models_changed and called == []


# ── ④ 遥控轮询换线程 ─────────────────────────────────────────

def test_stale_poll_thread_drops_updates_after_restart(monkeypatch):
    from src import telegram_poll as poll

    class _Resp:
        def __init__(self, status, data=None):
            self.status_code, self._data, self.text = status, data, ""

        def json(self):
            return self._data

    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append(params)
        if params.get("offset") == -1:
            return _Resp(200, {"ok": True, "result": []})     # 没有积压
        # 这一轮长轮询期间用户改了配置：shutdown 让代数 +1、新线程起来了
        poll._gen += 1
        return _Resp(200, {"ok": True, "result": [
            {"update_id": 7, "message": {"from": {"id": 42}, "text": "跑一下测试"}}]})

    dispatched = []
    monkeypatch.setattr(poll.httpx, "get", fake_get)
    monkeypatch.setattr(poll, "_dispatch", dispatched.append)
    monkeypatch.setattr(poll.config, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(poll.config, "REMOTE_CONTROL", True)
    monkeypatch.setattr(poll, "_running", True)
    monkeypatch.setattr(poll, "_gen", 3)
    poll._poll_loop(3, "https://api.telegram.org/botX")
    assert dispatched == []          # 留给新线程收，旧线程不执行
    assert len(calls) == 2           # 并且自己退出了


def test_telegram_restarts_only_when_its_settings_change(monkeypatch):
    from src import telegram_poll as poll
    events = []
    monkeypatch.setattr(poll, "shutdown", lambda: events.append("stop"))
    monkeypatch.setattr(poll, "start", lambda: events.append("start"))
    config_apply.reload_and_apply({"agent_max_rounds": 11})
    assert events == []
    config_apply.reload_and_apply({"agent_max_rounds": 11,
                                   "notify": {"telegram_bot_token": "1:abc", "telegram_chat_id": "9"},
                                   "remote_control": {"enabled": True}})
    assert events == ["stop", "start"]
    config_apply.reload_and_apply({"agent_max_rounds": 11,
                                   "notify": {"telegram_bot_token": "1:abc", "telegram_chat_id": "9"},
                                   "remote_control": {"enabled": True, "telegram_confirm": False}})
    assert events == ["stop", "start"] * 2, "「命令确认推送到手机」开关变了也要重起：只开它的时候轮询是为了收按钮"


def test_mcp_reconnects_when_servers_or_switch_change(monkeypatch):
    started = []
    monkeypatch.setattr(config_apply, "_restart_mcp_bg", lambda: started.append(1))
    res = config_apply.reload_and_apply({"mcp_servers": {"a": {"command": "x"}}})
    assert res.mcp_restarting and started == [1]
    res = config_apply.reload_and_apply({"mcp_servers": {"a": {"command": "x"}}, "mcp_enabled": False})
    assert res.mcp_restarting and started == [1, 1]
    res = config_apply.reload_and_apply({"mcp_servers": {"a": {"command": "x"}}, "mcp_enabled": False,
                                         "agent_max_rounds": 5})
    assert not res.mcp_restarting and started == [1, 1]


def test_mcp_restart_clears_previous_round(monkeypatch):
    from src import mcp_client
    mcp_client._server_tools["old"] = ["t"]
    mcp_client.MCP_DISPLAY_NAMES["mcp_old_t"] = "旧"
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: ["new-tool"])
    assert mcp_client.restart() == ["new-tool"]
    assert "old" not in mcp_client._server_tools and "mcp_old_t" not in mcp_client.MCP_DISPLAY_NAMES


def test_the_setting_of_the_old_window_is_ignored():
    """旧配置里可能还写着 native_title_bar（只管过旧界面的窗口）：不认，也不出错。"""
    res = config_apply.reload_and_apply({"native_title_bar": True, "tavily_x": 1})
    assert res.changed == set()


# ── ⑤ 界面跟着变 + 文件监视（真窗口）──────────────────────

@pytest.fixture()
def ui(monkeypatch, isolated_memory):
    import socket

    def _forbidden(*args, **kwargs):
        raise AssertionError("no network in hot reload tests")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    with one_window() as window:
        ready(window)
        window.toasts = []
        monkeypatch.setattr(window, "_show_toast", lambda text, duration=1500: window.toasts.append(text))
        yield window


def test_applied_changes_reach_the_buttons_and_are_said(ui):
    """加了一个自定义模型：当前会话的模型还是原来那个（下标对回去了），按钮写的也还是它。"""
    before = models.MODEL_LIST[session.get_active().current_model_index][0]
    res = config_apply.reload_and_apply({"custom_models": [
        {"name": "我的模型", "model_id": "mine", "protocol": "openai", "api_key": "sk-1", "base_url": "https://x.invalid/v1"}]})
    assert "⚙ 我的模型" in [m[0] for m in models.MODEL_LIST]
    assert models.MODEL_LIST[session.get_active().current_model_index][0] == before
    ui.wire.said.clear()
    ui._on_config_applied(res, from_settings=True)
    ui.chat_area._flush()
    assert ui.wire.ops("modelButton")[-1][1].startswith(before)
    assert ui.toasts[-1] == "设置已保存，已生效"


def test_the_setup_page_gives_way_once_a_key_is_saved(ui, monkeypatch):
    """第一次用：一个密钥都没填，空白页引导去设置。填好保存，这一页就该换掉，不用重启、不用另开对话。"""
    from src import agent
    usable = []
    monkeypatch.setattr(agent, "has_usable_model", lambda: bool(usable))
    page = lambda: (ui.chat_area._flush(), ui.wire.ops("welcome")[-1][1])[1]  # noqa: E731
    ui._show_empty_state()
    assert page()["setup"] is True and not any("重启" in line for line in page()["lines"])
    usable.append(1)
    ui._on_config_applied(config_apply.reload_and_apply({"deepseek_api_key": "sk-new"}), from_settings=True)
    assert page()["setup"] is False and page()["suggestions"]
    ui._clear_empty_state()
    before = len(ui.wire.ops("welcome"))
    ui._on_config_applied(config_apply.reload_and_apply({"deepseek_api_key": "sk-newer"}), from_settings=True)
    ui.chat_area._flush()
    assert len(ui.wire.ops("welcome")) == before, "正在聊着的时候改设置，不能把对话换成空白页"


def test_hand_edited_config_file_is_picked_up(ui):
    """手改 config.json：文件监视看到变化，等一会儿重读，改动生效并提示。"""
    import time
    from src import paths
    path = paths.CONFIG_PATH
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"deepseek_api_key": "sk-hand-edit"}, f)
        spin(lambda: config.DEEPSEEK_API_KEY == "sk-hand-edit", what="看见 config.json 变了")
        assert config.DEEPSEEK_API_KEY == "sk-hand-edit"
        assert ui.toasts[-1] == "config.json 的改动已生效"

        # 写坏了：保持原配置，告诉用户没生效
        time.sleep(0.05)   # mtime 分辨率
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"deepseek_api_key": ')
        spin(lambda: "格式不对" in ui.toasts[-1], what="说格式不对")
        assert "格式不对" in ui.toasts[-1]
        assert config.DEEPSEEK_API_KEY == "sk-hand-edit"
    finally:
        if os.path.exists(path):
            os.remove(path)
        loop.spin_once()
