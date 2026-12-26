"""模型标识解析：default_model_id / vision_model_id 可填显示名（显示名优先），其次才按 model_id。

现场：内置 deepseek-flash 与自定义「⚙ deepseek-v4.1-flash」共用同一个 model_id。
只按 model_id 匹配永远命中列表里靠前的内置那条，用户填多少都选不到自定义模型。
另外设置窗口的图片识别下拉如果把 model_id 当 itemData，同 id 的两条会回显串行、
保存后还会把配置改到另一个模型上，所以改成存显示名。
"""
import json

import pytest

from src import models, state

# 与真实列表同序：内置的 deepseek-flash 在自定义之前，两者 model_id 相同
ENTRIES = [
    ("Claude Code", "claude-code", "claude", False),
    ("mimo-v2.5-pro", "mimo", "mimo-v2.5-pro", False),
    ("deepseek-flash", "deepseek", "deepseek-flash", False),
    ("⚙ deepseek-v4.1-flash", "custom", "deepseek-flash", True),
    ("⚙ 看图模型", "custom", "my-vision", False),
]


@pytest.fixture()
def model_list(monkeypatch):
    monkeypatch.setattr(models, "MODEL_LIST", ENTRIES)
    return ENTRIES


class TestResolveModelRef:
    def test_display_name_wins_over_shared_model_id(self, model_list):
        assert models.resolve_model_ref("⚙ deepseek-v4.1-flash") == 3
        # 填 model_id 仍按列表顺序命中靠前的内置那条（向后兼容）
        assert models.resolve_model_ref("deepseek-flash") == 2

    def test_display_name_without_gear_prefix(self, model_list):
        """自定义模型带不带 ⚙ 前缀都能填。"""
        assert models.resolve_model_ref("deepseek-v4.1-flash") == 3

    def test_gear_prefixed_ref_matches_unprefixed_name(self, model_list):
        """反向也成立：给内置模型填带 ⚙ 的名字也能认出来。"""
        assert models.resolve_model_ref("⚙ mimo-v2.5-pro") == 1

    def test_exact_display_name_beats_model_id_even_if_later(self, model_list):
        """显示名完全一致的条目排在后面时，也要优先于靠前的同名 model_id。"""
        entries = [
            ("deepseek-flash", "deepseek", "deepseek-flash", False),
            ("deepseek-flash", "custom", "other-id", False),
        ]
        assert models.resolve_model_ref("deepseek-flash", model_list=entries) == 0
        entries = [
            ("ops", "custom", "deepseek-flash", False),
            ("deepseek-flash", "custom", "other-id", False),
        ]
        assert models.resolve_model_ref("deepseek-flash", model_list=entries) == 1

    def test_empty_or_unknown_returns_minus_one(self, model_list):
        assert models.resolve_model_ref("") == -1
        assert models.resolve_model_ref(None) == -1
        assert models.resolve_model_ref("   ") == -1
        assert models.resolve_model_ref("不存在的模型") == -1

    def test_exclude_types_skips_claude_code(self, model_list):
        assert models.resolve_model_ref("Claude Code") == 0
        assert models.resolve_model_ref(
            "Claude Code", exclude_types=("claude-code",)) == -1


class TestVisionModelRef:
    def test_picks_custom_entry_by_display_name(self, model_list, monkeypatch):
        from src import config
        monkeypatch.setattr(config, "VISION_MODEL_ID", "⚙ deepseek-v4.1-flash")
        assert models.get_vision_model_index() == 3

    def test_picks_custom_entry_without_gear(self, model_list, monkeypatch):
        from src import config
        monkeypatch.setattr(config, "VISION_MODEL_ID", "deepseek-v4.1-flash")
        assert models.get_vision_model_index() == 3

    def test_model_id_keeps_old_behaviour(self, model_list, monkeypatch):
        from src import config
        monkeypatch.setattr(config, "VISION_MODEL_ID", "deepseek-flash")
        assert models.get_vision_model_index() == 2

    def test_unset_or_removed_is_minus_one(self, model_list, monkeypatch):
        from src import config
        monkeypatch.setattr(config, "VISION_MODEL_ID", "")
        assert models.get_vision_model_index() == -1
        monkeypatch.setattr(config, "VISION_MODEL_ID", "已删除的模型")
        assert models.get_vision_model_index() == -1

    def test_claude_code_never_vision_model(self, model_list, monkeypatch):
        from src import config
        monkeypatch.setattr(config, "VISION_MODEL_ID", "Claude Code")
        assert models.get_vision_model_index() == -1

    def test_supports_vision_compares_entry_not_model_id(self, model_list, monkeypatch):
        """当前模型是内置 deepseek-flash、图片识别模型是自定义同 id 那个 → 不能算支持视觉。
        （内置这条指向别的网关，免得被「DeepSeek 官方 flash 能看图」那条规则算进来。）"""
        from src import config
        monkeypatch.setattr(config, "DEEPSEEK_BASE_URL", "https://gateway.example.com/v1")
        monkeypatch.setattr(config, "VISION_MODEL_ID", "⚙ deepseek-v4.1-flash")
        monkeypatch.setattr(state, "current_model_index", 3)
        assert models.current_model_supports_vision() is True
        monkeypatch.setattr(state, "current_model_index", 2)
        assert models.current_model_supports_vision() is False

    def test_supports_vision_false_when_unset(self, model_list, monkeypatch):
        from src import config
        monkeypatch.setattr(config, "VISION_MODEL_ID", "")
        monkeypatch.setattr(config, "CUSTOM_MODELS", [])
        monkeypatch.setattr(state, "current_model_index", 4)
        assert models.current_model_supports_vision() is False


def test_two_of_the_same_name_can_be_told_apart(monkeypatch):
    """自带的配置里就有两个 deepseek-flash（两条通道）：菜单里分不清，设置里按名字存总落到前一个。"""
    monkeypatch.setattr(models, "BUILTIN_MODEL_LIST", [("deepseek-flash", "deepseek", "deepseek-flash", False), ("deepseek-flash", "responses", "deepseek-flash", True)])
    monkeypatch.setattr(models.config, "CUSTOM_MODELS", [{"name": "甲", "model_id": "x"}, {"name": "甲", "model_id": "y"}])
    built = models._build_model_list()
    assert [m[0] for m in built] == ["deepseek-flash", "deepseek-flash（Responses）", "⚙ 甲", "⚙ 甲（y）"] and [m[2] for m in built] == ["deepseek-flash", "deepseek-flash", "x", "y"]
    assert models.resolve_model_ref("deepseek-flash（Responses）", model_list=built) == 1 and models.resolve_model_ref("deepseek-flash", model_list=built) == 0
    # 前面同名的删掉以后，存着的名字还找得到原来那个，不会指到别的上
    monkeypatch.setattr(models, "BUILTIN_MODEL_LIST", [("deepseek-flash", "responses", "deepseek-flash", True)])
    monkeypatch.setattr(models.config, "CUSTOM_MODELS", [{"name": "甲", "model_id": "z"}, {"name": "甲", "model_id": "y"}])
    built = models._build_model_list()
    assert built[models.resolve_model_ref("deepseek-flash（Responses）", model_list=built)][1] == "responses" and built[models.resolve_model_ref("⚙ 甲（y）", model_list=built)][2] == "y"
    monkeypatch.setattr(models.config, "CUSTOM_MODELS", [{"name": "甲", "model_id": "y"}, {"name": "乙", "model_id": "w"}])
    built = models._build_model_list()
    assert built[models.resolve_model_ref("⚙ 甲（y）", model_list=built)][2] == "y" and models.resolve_model_ref("⚙ 甲（x）", model_list=built) == -1, "删掉的那个就是没有了"


class TestModelSupportsImages:
    """哪些模型能直接收图：设置里选的识图模型 / 自定义勾了「支持图片输入」/ DeepSeek 官方 flash。"""

    LIST = [
        ("deepseek-flash", "deepseek", "deepseek-flash", False),
        ("deepseek-flash", "responses", "deepseek-flash", True),
        ("deepseek-pro", "responses", "deepseek-pro", True),
        ("⚙ 看图模型", "custom", "my-vision", False),
        ("⚙ 纯文本", "custom", "my-text", False),
        ("⚙ 官方 flash", "custom", "deepseek-flash-x", False),
        ("mimo-v2.5-pro", "mimo", "mimo-v2.5-pro", False),
    ]

    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        from src import config
        monkeypatch.setattr(models, "MODEL_LIST", self.LIST)
        monkeypatch.setattr(config, "VISION_MODEL_ID", "")
        monkeypatch.setattr(config, "DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        monkeypatch.setattr(config, "RESPONSES_BASE_URL", "https://api.deepseek.com")
        monkeypatch.setattr(config, "CUSTOM_MODELS", [
            {"model_id": "my-vision", "supports_vision": True, "base_url": "https://x.example.com"},
            {"model_id": "my-text", "base_url": "https://x.example.com"},
            {"model_id": "deepseek-flash-x", "base_url": "https://api.deepseek.com/v1"},
        ])
        self.config = config

    def test_deepseek_flash_on_official_endpoint_both_channels(self):
        """现场：没选识图模型时，用 Responses 通道的 deepseek-flash 发图被拦下。"""
        assert models.model_supports_images(0) is True
        assert models.model_supports_images(1) is True

    def test_other_deepseek_models_not_assumed(self):
        assert models.model_supports_images(2) is False

    def test_flash_behind_other_gateway_not_assumed(self, monkeypatch):
        monkeypatch.setattr(self.config, "RESPONSES_BASE_URL", "https://gateway.example.com/v1")
        assert models.model_supports_images(1) is False
        assert models.model_supports_images(0) is True

    def test_custom_model_checkbox_is_honoured(self):
        assert models.model_supports_images(3) is True
        assert models.model_supports_images(4) is False

    def test_custom_model_pointing_at_deepseek_flash(self):
        assert models.model_supports_images(5) is True

    def test_vision_pick_still_counts_and_others_stay_text_only(self, monkeypatch):
        assert models.model_supports_images(6) is False
        monkeypatch.setattr(self.config, "VISION_MODEL_ID", "mimo-v2.5-pro")
        assert models.model_supports_images(6) is True

    def test_bad_index(self):
        assert models.model_supports_images(99) is False
        assert models.model_supports_images(None) is False

    def test_current_model_follows_rules(self, monkeypatch):
        monkeypatch.setattr(state, "current_model_index", 1)
        assert models.current_model_supports_vision() is True
        monkeypatch.setattr(state, "current_model_index", 4)
        assert models.current_model_supports_vision() is False


class TestDefaultModelRef:
    def test_default_model_accepts_display_name(self, model_list, monkeypatch, isolated_memory):
        from src import agent, config
        monkeypatch.setattr(agent, "MODEL_LIST", model_list)
        monkeypatch.setattr(config, "DEFAULT_MODEL_ID", "⚙ deepseek-v4.1-flash")
        assert agent._resolve_default_model_index() == 3

    def test_default_model_without_gear(self, model_list, monkeypatch, isolated_memory):
        from src import agent, config
        monkeypatch.setattr(agent, "MODEL_LIST", model_list)
        monkeypatch.setattr(config, "DEFAULT_MODEL_ID", "deepseek-v4.1-flash")
        assert agent._resolve_default_model_index() == 3

    def test_unknown_default_does_not_fall_back_to_claude_code(self, model_list, monkeypatch,
                                                               isolated_memory):
        """backlog：默认模型名字一改错，打开就成了列表第一项 Claude Code（要本机装 CLI）。
        现在退到能直接用的云模型；都没填 key 就第一个云模型（启动时照常提示去填）；并说一声。"""
        from src import agent, config
        monkeypatch.setattr(agent, "MODEL_LIST", model_list)
        monkeypatch.setattr(agent, "default_model_note", "")
        monkeypatch.setattr(config, "DEFAULT_MODEL_ID", "不存在的模型")
        for key in ("MIMO_API_KEY", "DEEPSEEK_API_KEY", "CUSTOM_MODELS"):
            monkeypatch.setattr(config, key, [] if key == "CUSTOM_MODELS" else "")
        idx = agent._resolve_default_model_index()
        assert model_list[idx][1] != "claude-code"
        assert idx == 1, "都没填 key：第一个云模型（mimo），启动时提示去填"
        assert "不存在的模型" in agent.default_model_note and "mimo-v2.5-pro" in agent.default_model_note
        monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "sk-real-key-0123456789")
        assert agent._resolve_default_model_index() == 2, "填了 DeepSeek 的 key：退到能直接用的它"


# ── 设置：图片识别模型下拉回显 / 保存 ──

@pytest.fixture()
def settings(tmp_path, monkeypatch):
    """settings(配置, 模型列表) 打开设置：config.json 是临时文件。返回 (设置, 下拉里选着哪个, 那份文件)。"""
    from src.control.settings_view import SettingsSheet
    path = tmp_path / "config.json"

    def open_(cfg, entries=ENTRIES):
        monkeypatch.setattr(models, "MODEL_LIST", list(entries))
        path.write_text(json.dumps(cfg), encoding="utf-8")
        sheet = SettingsSheet(str(path))
        sheet.view()
        return sheet, next(f for f in sheet.fields if f["key"] == "vision_model_id")["value"], path
    return open_


class TestVisionPickerInSettings:
    @pytest.mark.parametrize("saved", [
        "⚙ deepseek-v4.1-flash",     # 本版本保存的（显示名）
        "deepseek-v4.1-flash",       # 手改去掉 ⚙
        "deepseek-flash",            # 旧配置：只有 model_id
    ])
    def test_echoes_the_configured_model(self, settings, saved):
        _sheet, picked, _path = settings({"vision_model_id": saved}, [
            ("deepseek-flash", "deepseek", "deepseek-flash", False),
            ("⚙ deepseek-v4.1-flash", "custom", "deepseek-flash", True),
        ])
        assert picked == ("deepseek-flash" if saved == "deepseek-flash" else "⚙ deepseek-v4.1-flash")

    @pytest.mark.parametrize("saved", ["", "已删除的模型"])
    def test_empty_or_removed_shows_disabled(self, settings, saved):
        assert settings({"vision_model_id": saved})[1] == ""

    def test_save_keeps_the_selected_entry(self, settings):
        """存自定义模型（与内置共 id）→ 保存后写的是它的显示名，重新打开仍选中它，不串到内置。"""
        sheet, _picked, path = settings({"vision_model_id": ""})
        sheet.save({"vision_model_id": "⚙ deepseek-v4.1-flash"})
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved["vision_model_id"] == "⚙ deepseek-v4.1-flash"
        assert settings(saved)[1] == "⚙ deepseek-v4.1-flash"

    def test_switching_to_disabled_persists_empty(self, settings):
        sheet, _picked, path = settings({"vision_model_id": "⚙ deepseek-v4.1-flash"})
        sheet.save({"vision_model_id": ""})
        assert json.loads(path.read_text(encoding="utf-8"))["vision_model_id"] == ""


def test_fallback_note_is_shown_once_at_startup(monkeypatch):
    from types import SimpleNamespace
    from src import agent
    from src.ui.window_theme import WindowThemeMixin
    monkeypatch.setattr(agent, "default_model_note", "设置里的默认模型「x」不在模型列表里，先用「y」。")
    monkeypatch.setattr(agent, "get_model_config_issues", lambda *a: [])
    shown, toasts = [], []
    fake = SimpleNamespace(show_message=lambda t, tag: shown.append(t),
                           _show_toast=lambda t, duration=0: toasts.append(t))
    WindowThemeMixin._show_current_model_config_warning(fake)
    WindowThemeMixin._show_current_model_config_warning(fake)
    assert len(toasts) == 1 and "先用「y」" in toasts[0], "说一次，不重复"
    assert any("不在模型列表里" in t for t in shown)
