"""设置窗口的规则（src/control/settings_form.py、settings_view.py、settings_lists.py、edit_forms.py、form_view.py）：不碰 Qt。

要紧的：**改哪项才变哪项**、存不进去原文件完好、别处刚改过的不盖掉、密钥不跟着表单发出去、网页交上来的对不上就整份不收。
窗口那半在 test_shell_settings.py，Qt 版在 test_settings_nested.py、test_config_hot_reload.py 等。
"""
import json
import os

import pytest

from src import config, hooks, models, permission_rules, secret_mask, session
from src import slash_commands as sc
from src.control import edit_forms as ef
from src.control import form_view as fv
from src.control import settings_form as sf
from src.control import settings_lists as lists
from src.control.settings_view import SettingsSheet

KEY = "sk-fake-abcdefgh-1234"        # 假的
FULL = {
    "_说明": "不认识的项", "mcp_servers": {"docs": {"command": "node", "env": {"TOKEN": "x"}}}, "check_command": "npm test", "model_pricing": {"a": {"b": None}},
    "qwen_api_key": KEY, "deepseek_api_key": KEY[::-1], "agent_max_rounds": 0, "rag": {"kb_dir": "D:/kb", "top_k": 7, "min_score": 0.32, "rerank_url": "u"},
    "notify": {"levels": ["error"], "telegram_bot_token": "123456:fake-telegram-token"}, "remote_control": {"allow_web_search": True, "mode": "safe_readonly"},
    "custom_models": [{"name": "甲", "model_id": "a", "protocol": "openai", "api_key": "sk-fake-custom-7777", "context_window": 400000},
                      {"name": "乙", "model_id": "b", "protocol": "anthropic", "headers": {"x-secret": "deep-inside-1234"}}],
}


@pytest.fixture
def path(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(FULL, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def disk(p):
    return json.loads(p.read_text(encoding="utf-8"))


def opened(p):
    sheet = SettingsSheet(str(p))
    sheet.view()
    return sheet


# ── 每一项 ──

# 项 → (框里改成什么, 写进去是什么, 热更新以后哪个常量变成什么)
EACH = {
    "qwen_api_key": ("sk-fake-new", "sk-fake-new", ("CLOUD_API_KEY", "sk-fake-new")),
    "qwen_base_url": ("https://q.invalid", "https://q.invalid", ("CLOUD_BASE_URL", "https://q.invalid")),
    "qwen_cloud_models": (" q1 \n\nq2", ["q1", "q2"], ("QWEN_CLOUD_MODELS", ["q1", "q2"])),
    "anthropic_api_key": ("sk-fake-ant", "sk-fake-ant", ("ANTHROPIC_API_KEY", "sk-fake-ant")),
    "anthropic_models": ("c1", ["c1"], ("ANTHROPIC_MODELS", ["c1"])),
    "mimo_api_key": ("tp-fake", "tp-fake", ("MIMO_API_KEY", "tp-fake")),
    "mimo_base_url": ("https://m.invalid", "https://m.invalid", ("MIMO_BASE_URL", "https://m.invalid")),
    "mimo_models": ("m1", ["m1"], ("MIMO_MODELS", ["m1"])),
    "deepseek_api_key": ("sk-fake-ds", "sk-fake-ds", ("DEEPSEEK_API_KEY", "sk-fake-ds")),
    "deepseek_base_url": ("https://d.invalid", "https://d.invalid", ("DEEPSEEK_BASE_URL", "https://d.invalid")),
    "deepseek_models": ("d1", ["d1"], ("DEEPSEEK_MODELS", ["d1"])),
    "responses_api_key": ("sk-fake-r", "sk-fake-r", ("RESPONSES_API_KEY", "sk-fake-r")),
    "responses_base_url": ("https://r.invalid", "https://r.invalid", ("RESPONSES_BASE_URL", "https://r.invalid")),
    "responses_models": ("", [], ("RESPONSES_MODELS", [])),
    "google_api_key": ("AIza-fake", "AIza-fake", ("GOOGLE_API_KEY", "AIza-fake")),
    "gemini_models": ("g1", ["g1"], ("GEMINI_MODELS", ["g1"])),
    "ollama_base_url": ("http://o.invalid", "http://o.invalid", ("OLLAMA_BASE_URL", "http://o.invalid")),
    "ollama_models": ("o1", ["o1"], ("OLLAMA_MODELS", ["o1"])),
    "ollama_num_ctx": ("40000", 40000, ("OLLAMA_NUM_CTX", 40000)),
    "claude_code_model": ("cc", "cc", ("CLAUDE_CODE_MODEL", "cc")),
    "default_model_id": ("dm", "dm", ("DEFAULT_MODEL_ID", "dm")),
    "vision_model_id": ("⚙ 甲", "⚙ 甲", ("VISION_MODEL_ID", "⚙ 甲")),
    "explore_model_id": ("⚙ 甲", "⚙ 甲", ("EXPLORE_MODEL_ID", "⚙ 甲")),
    "second_model_id": ("⚙ 甲", "⚙ 甲", ("SECOND_MODEL_ID", "⚙ 甲")),
    "notify.enabled": (True, True, ("NOTIFY_ENABLED", True)),
    "remote_control.telegram_confirm": (False, False, ("REMOTE_TELEGRAM_CONFIRM", False)),
    "notify.telegram_bot_token": ("1:fake", "1:fake", ("TELEGRAM_BOT_TOKEN", "1:fake")),
    "notify.telegram_chat_id": ("42", "42", ("TELEGRAM_CHAT_ID", "42")),
    "remote_control.enabled": (True, True, ("REMOTE_CONTROL", True)),
    "remote_control.mode": ("chat_only", "chat_only", ("REMOTE_MODE", "chat_only")),
    "remote_control.readonly_blocklist": ("a.key\nb", ["a.key", "b"], ("REMOTE_BLOCKLIST", ["a.key", "b"])),
    "rag.embed_model": ("em", "em", ("RAG_EMBED_MODEL", "em")),
    "rag.embed_base_url": ("https://e.invalid", "https://e.invalid", ("RAG_EMBED_BASE_URL", "https://e.invalid")),
    "rag.embed_api_key": ("sk-fake-e", "sk-fake-e", ("RAG_EMBED_API_KEY", "sk-fake-e")),
    "rag.top_k": ("9", 9, ("RAG_TOP_K", 9)),
    "rag.chunk_size": ("1,000", 1000, ("RAG_CHUNK_SIZE", 1000)),
    "rag.chunk_overlap": ("0", 0, ("RAG_CHUNK_OVERLAP", 0)),
    "rag.min_score": ("0.5", 0.5, ("RAG_MIN_SCORE", 0.5)),
    "rag.rerank": (True, True, ("RAG_RERANK", True)),
    "rag.rerank_model": ("rm", "rm", ("RAG_RERANK_MODEL", "rm")),
    "rag.rerank_top_n": ("30", 30, ("RAG_RERANK_TOP_N", 30)),
    "agent_max_rounds": ("12", 12, ("AGENT_MAX_ROUNDS", 12)),
    "context_trim_tokens": ("150，000", 150000, ("CONTEXT_TRIM_TOKENS", 150000)),
    "agent_cursor": (False, False, ("AGENT_CURSOR", False)),
    "link_open_mode": ("panel", "panel", ("LINK_OPEN_MODE", "panel")),
    "external_editor": ("D:/e/Code.exe", "D:/e/Code.exe", ("EXTERNAL_EDITOR", "D:/e/Code.exe")),
    "web_search_provider": ("bocha", "bocha", ("WEB_SEARCH_PROVIDER", "bocha")),
    "web_search_api_key": ("tvly-fake", "tvly-fake", ("WEB_SEARCH_API_KEY", "tvly-fake")),
    "bocha_api_key": ("sk-fake-b", "sk-fake-b", ("BOCHA_API_KEY", "sk-fake-b")),
    "web_search_deep": (True, True, ("WEB_SEARCH_DEEP", True)),
    "default_workspace": ("D:/w", "D:/w", ("DEFAULT_WORKSPACE", "D:/w")),
    "desktop_notify_confirm": (False, False, ("DESKTOP_NOTIFY_CONFIRM", False)),
    "desktop_notify_done": (False, False, ("DESKTOP_NOTIFY_DONE", False)),
    "desktop_notify_content": (True, True, ("DESKTOP_NOTIFY_CONTENT", True)),
    "auto_memory": (False, False, ("AUTO_MEMORY", False)),
    "mcp_enabled": (False, False, ("MCP_ENABLED", False)),
    "commands_drop_admin": (False, False, ("COMMANDS_DROP_ADMIN", False)),
}


def test_every_item_is_listed():
    assert set(EACH) == set(sf.ITEMS), "加了设置项要在这里补上它怎么存、管哪个常量"
    assert [p.title for p in sf.PAGES] == ["模型", "远程", "知识库", "记忆", "权限", "命令", "钩子", "插件", "定时", "用量", "高级"]
    assert [b.name for p in sf.PAGES for b in p.blocks if isinstance(b, sf.Part)] == ["models", "memories", "rules", "commands", "hooks", "plugins", "schedules"]


@pytest.fixture
def quiet_apply(monkeypatch):
    """热更新里要起线程、连外面的那几样不真做。"""
    from src import config_apply
    did = []
    for name in ("_restart_telegram", "_restart_mcp_bg", "_restart_lsp"):
        monkeypatch.setattr(config_apply, name, lambda name=name: did.append(name))
    return did


@pytest.mark.parametrize("key", EACH)
def test_changing_one_item_changes_that_one_and_nothing_else(path, quiet_apply, monkeypatch, key):
    typed, stored, (constant, now) = EACH[key]
    config.reload(disk(path))
    models.refresh_model_list()                              # 「看图用的模型」要从现在的列表里选
    before = path.read_text(encoding="utf-8").splitlines()
    sheet = opened(path)
    written, bad = sheet.save({key: typed})
    assert bad == []
    want = disk(path)
    assert written == want
    expected = json.loads(json.dumps(FULL))
    section, _dot, name = key.rpartition(".")                # 自己算，不借用被测的那几个函数
    (expected.setdefault(section, {}) if section else expected)[name] = stored
    assert json.dumps(want, sort_keys=True) == json.dumps(expected, sort_keys=True), "别的项变了，或者存的不是这个值（1 和 True 也要分清）"
    after, leaf = path.read_text(encoding="utf-8").splitlines(), key.rpartition(".")[2]
    lost = [line for line in before if line not in after and line + "," not in after]
    assert all(leaf in line for line in lost), f"别的行也动了：{lost}"
    assert getattr(config, constant) != now, "要真能看出变没变"
    result = sf.apply_now(written)
    assert getattr(config, constant) == now and constant in result.changed
    # telegram_confirm：只开它（不开遥控）时轮询也要起着收确认按钮，所以它变了也重起
    assert ("_restart_telegram" in quiet_apply) is (key in ("notify.telegram_bot_token", "notify.telegram_chat_id", "remote_control.enabled", "remote_control.telegram_confirm"))
    assert ("_restart_mcp_bg" in quiet_apply) is (key == "mcp_enabled")


def test_what_is_shown_is_what_is_there_now(path):
    pages = SettingsSheet(str(path)).view()
    shown = {f["key"]: f for p in pages for b in p["blocks"] for f in b.get("fields", ())}
    assert set(shown) == set(sf.ITEMS)
    assert shown["agent_max_rounds"]["value"] == "0", "0 = 不限，不能显示成默认值"
    assert shown["rag.top_k"]["value"] == "7" and shown["rag.min_score"]["value"] == "0.32" and shown["rag.chunk_size"]["value"] == "800"
    assert shown["remote_control.mode"]["value"] == "safe_readonly" and shown["web_search_provider"]["value"] == "auto"
    assert shown["desktop_notify_done"]["on"] is True and shown["web_search_deep"]["on"] is False
    assert shown["deepseek_models"]["value"].splitlines() == config.DEEPSEEK_MODELS, "没写进文件的显示程序里的默认值"


def test_a_string_false_is_shown_as_off(path):
    path.write_text(json.dumps({"rag": {"rerank": "false"}, "link_open_mode": "乱写", "default_workspace": None}), encoding="utf-8")
    shown = {f["key"]: f for f in opened(path).fields}
    assert shown["rag.rerank"]["on"] is False and shown["link_open_mode"]["value"] == "system" and shown["default_workspace"]["value"] == ""


# ── 密钥 ──

def secrets_in(data):
    return [KEY, KEY[::-1], "123456:fake-telegram-token", "sk-fake-custom-7777", "deep-inside-1234"]


def test_no_key_goes_out_with_the_form(path):
    sheet = SettingsSheet(str(path))
    out = json.dumps(sheet.view(), ensure_ascii=False)
    for name in ("models", "rules", "commands", "hooks"):
        out += json.dumps(sheet.table(name), ensure_ascii=False)
    fields = ef.model_fields(FULL["custom_models"][0])
    out += json.dumps(fields, ensure_ascii=False)
    assert not [s for s in secrets_in(FULL) if s in out]
    f = next(f for f in sheet.fields if f["key"] == "qwen_api_key")
    assert f["filled"] is True and f["tail"] == KEY[-4:] and f["value"] == ""
    assert next(f for f in sheet.fields if f["key"] == "google_api_key") | {"filled": False, "tail": ""} == next(f for f in sheet.fields if f["key"] == "google_api_key")
    assert sheet.secrets["qwen_api_key"] == KEY


def test_every_password_box_is_a_secret():
    assert {k for k, i in sf.ITEMS.items() if i.kind == "secret"} == {
        "qwen_api_key", "anthropic_api_key", "mimo_api_key", "deepseek_api_key", "responses_api_key", "google_api_key", "rag.embed_api_key", "web_search_api_key",
        "bocha_api_key", "notify.telegram_bot_token"}
    assert all(i.kind == "secret" for k, i in sf.ITEMS.items() if any(p in k for p in ("key", "token")) and k != "context_trim_tokens")


@pytest.mark.parametrize("key, tail", [("", ""), ("short", ""), ("elevenchars", ""), ("twelve-chars", "hars"), ("x" * 40 + "wxyz", "wxyz")])
def test_a_short_key_shows_no_tail(key, tail):
    f = fv.secret("k", "K", key)
    assert (f["filled"], f["tail"]) == (bool(key), tail)


def test_untouched_keys_stay_and_emptied_ones_go(path):
    opened(path).save({"claude_code_model": "x"})
    assert disk(path)["qwen_api_key"] == KEY
    opened(path).save({"qwen_api_key": ""})
    assert disk(path)["qwen_api_key"] == "" and disk(path)["deepseek_api_key"] == KEY[::-1]


def test_a_failed_reload_does_not_log_the_key(path, monkeypatch, caplog):
    from src import config_apply
    monkeypatch.setattr(config_apply, "reload_and_apply", lambda data: (_ for _ in ()).throw(ValueError(f"bad key {data['qwen_api_key']}")))
    monkeypatch.setattr(secret_mask, "_secrets", dict(secret_mask._get()))
    with caplog.at_level("DEBUG"):
        assert sf.apply_now({"qwen_api_key": "sk-fake-justtyped-55"}) is None
    assert "ValueError" in caplog.text and "sk-fake-justtyped-55" not in caplog.text and "已隐藏" in caplog.text


# ── 存 ──

def test_nothing_changed_means_nothing_written(path, monkeypatch):
    monkeypatch.setattr(sf.os, "replace", lambda *a: pytest.fail("没变化也写了"))
    raw = path.read_bytes()
    sheet = opened(path)
    assert sheet.save({}) == (FULL, []) and sheet.save({"rag.top_k": "7"})[1] == []
    assert path.read_bytes() == raw


def test_what_others_changed_meanwhile_is_kept(path):
    """开着设置时别处改了别的项、也改了这里没动的项：都留着。"""
    sheet = opened(path)
    now = disk(path)
    now["mcp_servers"]["more"] = {"command": "x"}
    now["qwen_api_key"] = "sk-fake-typed-by-hand"
    now["rag"]["kb_dir"] = "D:/new"
    path.write_text(json.dumps(now), encoding="utf-8")
    sheet.save({"rag.top_k": "3"})
    now["rag"]["top_k"] = 3
    assert disk(path) == now


def test_someone_writes_in_the_very_moment_we_do(path, monkeypatch):
    """读完、写好临时文件、正要替换时别人存了一份：在他那份上重来，两边的都在。"""
    real, hits = sf._bytes, []

    def look(p):
        got = real(p)
        hits.append(1)
        if len(hits) == 1:                                   # 头一次读：读完别人就改了
            other = json.loads(got)
            other["check_command"] = "别人改的"
            path.write_text(json.dumps(other), encoding="utf-8")
        return got
    monkeypatch.setattr(sf, "_bytes", look)
    opened(path)
    hits.clear()
    sf.update(str(path), lambda data: data.update(claude_code_model="我改的"))
    assert disk(path)["check_command"] == "别人改的" and disk(path)["claude_code_model"] == "我改的"


def test_it_does_not_try_forever(path, monkeypatch):
    n = iter(range(10 ** 6))
    monkeypatch.setattr(sf, "_steady", lambda p, expected: (b"old", {"n": next(n)}))
    raw = path.read_bytes()
    with pytest.raises(OSError, match="一直在被别的程序改"):
        sf.update(str(path), lambda data: data.update(x=1))
    assert path.read_bytes() == raw and os.listdir(path.parent) == ["config.json"]


@pytest.mark.parametrize("how", ["写不进去", "换不过去", "写到一半"])
def test_when_it_cannot_be_written_the_file_is_as_it_was(path, monkeypatch, how):
    raw = path.read_bytes()
    monkeypatch.setattr(sf.time, "sleep", lambda s: None)
    if how == "写不进去":
        real = open
        monkeypatch.setattr("builtins.open", lambda p, mode="r", *a, **k: (_ for _ in ()).throw(PermissionError(13, "不让写", p)) if "w" in mode else real(p, mode, *a, **k))
    elif how == "换不过去":
        monkeypatch.setattr(sf.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError(13, "正被占着")))
    else:
        monkeypatch.setattr(sf.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(28, "磁盘满了")))
    with pytest.raises(OSError):
        opened(path).save({"claude_code_model": "x"})
    monkeypatch.undo()
    assert path.read_bytes() == raw and os.listdir(path.parent) == ["config.json"], "临时文件也要收掉"


def test_a_file_that_is_held_for_a_moment_is_tried_again(path, monkeypatch):
    real, tried = os.replace, []

    def replace(a, b):
        tried.append(1)
        if len(tried) < 3:
            raise PermissionError(13, "杀毒软件看着呢")
        real(a, b)
    monkeypatch.setattr(sf.os, "replace", replace)
    opened(path).save({"claude_code_model": "x"})
    assert disk(path)["claude_code_model"] == "x" and len(tried) == 3


@pytest.mark.parametrize("broken", [b'{"qwen_api_key": ', b"[1, 2]", b"\xff\xfe\x00", b""])
def test_a_file_that_cannot_be_read_is_not_overwritten(path, monkeypatch, broken):
    monkeypatch.setattr(sf.time, "sleep", lambda s: None)
    sheet = opened(path)
    path.write_bytes(broken)
    with pytest.raises(fv.Refused, match="读不出来"):
        sheet.save({"claude_code_model": "x"})
    assert path.read_bytes() == broken
    assert SettingsSheet(str(path)).broken and not sheet.broken


def test_a_file_caught_half_written_is_waited_for(path, monkeypatch):
    sheet, good, half = opened(path), path.read_bytes(), path.read_bytes()[:40]
    path.write_bytes(half)
    monkeypatch.setattr(sf.time, "sleep", lambda s: path.write_bytes(good))
    sheet.save({"claude_code_model": "x"})
    assert disk(path) == FULL | {"claude_code_model": "x"}


def test_a_file_that_vanished_is_rebuilt_from_what_was_read(path, monkeypatch):
    monkeypatch.setattr(sf.time, "sleep", lambda s: None)
    sheet = opened(path)
    path.unlink()
    sheet.save({"claude_code_model": "x"})
    assert disk(path) == FULL | {"claude_code_model": "x"}


def test_the_first_save_ever_makes_the_file(path):
    path.unlink()
    opened(path).save({"claude_code_model": "x"})
    assert disk(path) == {"claude_code_model": "x"}


def test_the_mark_at_the_start_of_the_file_is_no_trouble(path):
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    opened(path).save({"claude_code_model": "x"})
    assert disk(path) == FULL | {"claude_code_model": "x"}


# ── 交上来的不可信 ──

@pytest.mark.parametrize("values", [
    None, [], "x", {"custom_models": "[]"}, {"mcp_servers": "x"}, {"rag": "x"}, {"rag.kb_dir": "C:/"}, {"rag.top_k.x": "1"}, {"__proto__": "x"}, {"": "x"}, {"notify.levels": "x"},
    {"agent_max_rounds": 12}, {"agent_max_rounds": True}, {"agent_max_rounds": None}, {"claude_code_model": ["x"]}, {"claude_code_model": {"a": 1}}, {"web_search_deep": "true"},
    {"web_search_deep": 1}, {"web_search_provider": "别的"}, {"web_search_provider": True}, {"vision_model_id": "没有这个"}, {"remote_control.mode": "UNRESTRICTED"},
    {"claude_code_model": "a\nb"}, {"claude_code_model": "a\0"}, {"qwen_api_key": "a\r\n"}, {"claude_code_model": "\ud800"}, {"claude_code_model": "x" * 4001},
    {"qwen_cloud_models": "x\0"}, {"qwen_cloud_models": "x" * 100_001}])
def test_what_does_not_fit_the_form_is_refused_whole(path, values):
    raw, sheet = path.read_bytes(), opened(path)
    if isinstance(values, dict):
        values = {"deepseek_base_url": "https://好的.invalid", **values}
    with pytest.raises(fv.Refused) as e:
        sheet.save(values)
    assert path.read_bytes() == raw and "没有保存" in str(e.value)


@pytest.mark.parametrize("key, text, why", [
    ("agent_max_rounds", "很多", "很多"), ("agent_max_rounds", "-1", "负数"), ("agent_max_rounds", "1.5", "1.5"), ("context_trim_tokens", "15万", "15万"),
    ("context_trim_tokens", "19999", "至少 20000"), ("rag.top_k", "0", "1 到 1000"), ("rag.chunk_size", "99", "至少 100"), ("rag.min_score", "nan", "0 到 1"),
    ("rag.min_score", "inf", "0 到 1"), ("rag.min_score", "32", "0 到 1"), ("rag.rerank_top_n", "9" * 400, "1 到 1000"), ("rag.chunk_overlap", "-5", "负数")])
def test_a_wrong_number_stops_the_save(path, key, text, why):
    raw = path.read_bytes()
    written, bad = opened(path).save({key: text, "claude_code_model": "x"})
    assert written is None and path.read_bytes() == raw
    assert len(bad) == 1 and bad[0][0] == key and why in bad[0][1] and sf.NUMBERS[key].label in bad[0][1]


@pytest.mark.parametrize("key", sf.NUMBERS)
def test_an_empty_number_is_the_default(path, key):
    opened(path).save({key: "  "})
    assert sf.raw_of(disk(path), key) == sf.NUMBERS[key].default


def test_overlap_has_to_fit_in_the_chunk(path):
    with pytest.raises(fv.Refused, match="小"):
        opened(path).save({"rag.chunk_size": "100"})         # 重叠没填，是默认的 120
    assert "chunk_size" not in disk(path)["rag"]
    opened(path).save({"rag.chunk_size": "100", "rag.chunk_overlap": "99"})
    assert disk(path)["rag"]["chunk_size"] == 100


# ── 自定义模型 ──

def test_custom_models_added_changed_and_removed(path):
    sheet = opened(path)
    one, two = sheet.models.rows
    one[1] = ef.save_model({"name": " 改了 ", "model_id": "a", "protocol": "openai", "base_url": "", "supports_vision": True, "supports_thinking": False}, one[1])
    sheet.models.drop(two)
    sheet.models.add(ef.save_model({"name": "新", "model_id": "n", "protocol": "responses", "api_key": " sk-fake-n ", "base_url": "", "supports_vision": False,
                                    "supports_thinking": False}, {}))
    assert disk(path) == FULL, "点「保存」以前不写"
    sheet.save({})
    assert disk(path)["custom_models"] == [
        {"name": "改了", "model_id": "a", "protocol": "openai", "api_key": "sk-fake-custom-7777", "context_window": 400000, "supports_vision": True, "supports_thinking": False},
        {"name": "新", "model_id": "n", "protocol": "responses", "api_key": "sk-fake-n", "supports_vision": False, "supports_thinking": False}]
    assert {k: v for k, v in disk(path).items() if k != "custom_models"} == {k: v for k, v in FULL.items() if k != "custom_models"}


def test_a_models_key_is_cleared_only_when_it_is_sent_empty():
    cm = {"name": "a", "model_id": "b", "api_key": KEY, "其他": 1}
    same = {"name": "a", "model_id": "b", "protocol": "openai", "base_url": "", "supports_vision": False, "supports_thinking": False}
    assert ef.save_model(same, cm)["api_key"] == KEY and ef.save_model(same, cm)["其他"] == 1
    assert "api_key" not in sf.clean_model(ef.save_model({**same, "api_key": ""}, cm))
    for missing in ("name", "model_id"):
        with pytest.raises(fv.Refused, match="请填"):
            ef.save_model({**same, missing: "  "}, cm)


def _others(p, change):
    now = disk(p)
    change(now["custom_models"])
    p.write_text(json.dumps(now), encoding="utf-8")


def test_models_changed_elsewhere_are_not_overwritten(path):
    sheet = opened(path)
    sheet.models.rows[0][1] = {**FULL["custom_models"][0], "name": "这里改的"}
    _others(path, lambda all: all.insert(0, {"name": "丙", "model_id": "c"}))
    sheet.save({})
    assert [m["name"] for m in disk(path)["custom_models"]] == ["丙", "这里改的", "乙"]


@pytest.mark.parametrize("mine", ["改", "删"])
def test_the_same_model_changed_on_both_sides_is_refused(path, mine):
    sheet = opened(path)
    if mine == "改":
        sheet.models.rows[0][1] = {**FULL["custom_models"][0], "base_url": "https://x"}
    else:
        sheet.models.drop(sheet.models.rows[0])
    _others(path, lambda all: all[0].update(model_id="别处改的"))
    raw = path.read_bytes()
    with pytest.raises(fv.Refused, match="甲"):
        sheet.save({"claude_code_model": "x"})
    assert path.read_bytes() == raw


def test_a_model_removed_on_both_sides_is_just_gone(path):
    sheet = opened(path)
    sheet.models.drop(sheet.models.rows[0])
    _others(path, lambda all: all.pop(0))
    sheet.save({})
    assert [m["name"] for m in disk(path)["custom_models"]] == ["乙"]


def test_strange_entries_in_the_list_are_left_alone(path):
    path.write_text(json.dumps({"custom_models": ["不是对象", {"model_id": "x"}]}), encoding="utf-8")
    sheet = opened(path)
    assert len(sheet.models.rows) == 1
    sheet.models.drop(sheet.models.rows[0])
    sheet.save({})
    assert disk(path)["custom_models"] == ["不是对象"]


# ── 列表 ──

def test_a_row_number_is_good_until_the_list_is_drawn_again(path):
    sheet = opened(path)
    first = sheet.table("models")["groups"][0]["rows"]
    assert sheet.thing("models", first[0]["key"])[1]["name"] == "甲" and sheet.thing("rules", first[0]["key"]) is None
    again = sheet.table("models")["groups"][0]["rows"]
    assert sheet.thing("models", first[0]["key"]) is None, "旧编号落不到别的行上"
    assert {r["key"] for r in first}.isdisjoint(r["key"] for r in again) and sheet.thing("models", "没有") is None


def test_rules_are_listed_and_taken_back(isolated_memory):
    sess = session.Session()
    session.set_active(sess)
    permission_rules.add_rule("command", "git", None)
    permission_rules.add_rule("edit_path", "C:/proj/a.py", "C:/proj")
    sess.command_prefix_allowlist.add("git")
    sess.edit_path_allowlist.add("C:/proj/a.py")
    rows = {r["badge"]: r for r in lists.view("rules", lambda rule: rule["id"])["groups"][0]["rows"]}
    assert rows["命令"]["name"] == "git" and rows["命令"]["where"] == "全局" and rows["文件"]["where"] == "proj" and [b["what"] for b in rows["文件"]["buttons"]] == ["revoke"]
    assert lists.revoke(rows["命令"]["key"]) and lists.revoke(rows["文件"]["key"]) and not lists.revoke("没有")
    assert not sess.command_prefix_allowlist and not sess.edit_path_allowlist and permission_rules.list_rules() == []
    assert lists.view("rules", str)["empty"] == lists.EMPTY["rules"]


def test_a_hook_switched_off_stays_off_after_an_edit(isolated_memory):
    """关掉以后接着点「编辑」保存：不能又照打开时的样子开回去。"""
    hooks.save_hook(hooks.Hook("Stop", "pytest -q"), hooks.SCOPE_MINE)
    hook = hooks.all_hooks(None)[0][0]
    lists.switch_hook(hook, False)
    ef.save_hook({"event": "Stop", "match": "", "name": "测试", "run": "pytest", "timeout": "5", "on_error": "allow", "scope": "mine"}, None, hook)
    got = hooks.all_hooks(None)[0]
    assert len(got) == 1 and got[0].enabled is False and got[0].run == "pytest"


@pytest.mark.parametrize("event", hooks.EVENTS)
def test_the_hook_form_follows_the_event(event):
    fields, swaps = ef.hook_fields(None, hooks.Hook(event, "x"))
    now, swap = {f["key"]: f for f in fields}, swaps["event"][event]
    assert set(swaps["event"]) == set(hooks.EVENTS)
    assert now["match"]["off"] is (event not in hooks.MATCH_EVENTS) and now["on_error"]["off"] is (event not in hooks.ON_ERROR_EVENTS)
    for key, patch in swap.items():
        assert {k: now[key][k] for k in patch} == patch, "打开时的样子和选到它时一样"
    assert now["scope"]["options"][1]["enabled"] is False and now["scope"]["value"] == "mine" and now["scope"]["note"] == ef.ONLY_MINE


@pytest.mark.parametrize("timeout", ["", "0", "1801", "1.5", "-1", "²", "٣", "x", "9" * 5000])
def test_a_hook_needs_a_sane_timeout(timeout):
    with pytest.raises(ValueError, match="1 到 1800"):
        ef.build_hook(event="Stop", run="x", name="", match="", timeout=timeout, on_error="allow", scope="mine", enabled=True)


def test_a_project_scope_needs_a_project():
    for fields in (ef.hook_fields(None, None)[0], ef.command_fields()):
        key = "scope" if fields[0]["key"] == "event" else "source"
        with pytest.raises(fv.Refused):
            fv.take(fields, {key: "project"})
    assert ef.command_fields(source=sc.SOURCE_PROJECT, project="C:/p")[-1]["value"] == "project"


def test_the_project_is_the_one_it_was_opened_with(path, monkeypatch):
    monkeypatch.setattr(lists, "current_project", lambda: "C:/甲")
    sheet = opened(path)
    monkeypatch.setattr(lists, "current_project", lambda: "C:/乙")
    assert sheet.project == "C:/甲"
