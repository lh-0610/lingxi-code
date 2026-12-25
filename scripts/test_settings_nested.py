"""config.json 里嵌套着的设置怎么读写（control/settings_form 的 get_nested / set_nested）：中间那层坏了，存的时候要能自己好起来。

每一项写到哪、存了当场生效在 test_settings_form.py 里逐项测。
"""
import json

from src.control import settings_form as sf
from src.control.settings_view import SettingsSheet
from src.limits import CONTEXT_TRIM_TOKENS_DEFAULT


def test_set_nested_creates_intermediate_dict():
    config = {}
    sf.set_nested(config, "rag.embed_model", "m")
    assert config == {"rag": {"embed_model": "m"}}


def test_set_nested_preserves_sibling_keys():
    config = {"rag": {"kb_dir": "/kb"}}
    sf.set_nested(config, "rag.embed_model", "m")
    assert config["rag"] == {"kb_dir": "/kb", "embed_model": "m"}


def test_set_nested_heals_corrupt_non_dict_node():
    """P2#3：中间节点是字符串（损坏配置）→ 替换成 {} 而非抛 TypeError。"""
    config = {"rag": "oops"}
    sf.set_nested(config, "rag.embed_model", "m")   # 不应抛异常
    assert config["rag"] == {"embed_model": "m"}


def test_get_nested_safe_on_corrupt_node():
    """读取端对损坏节点回退默认值（启动/加载不崩）。"""
    assert sf.get_nested({"rag": "oops"}, "rag.embed_model", "def") == "def"


def test_a_corrupt_file_can_be_repaired_from_the_settings(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"rag": "oops"}', encoding="utf-8")
    sheet = SettingsSheet(str(path))
    sheet.view()
    sheet.save({"rag.embed_model": "m"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"rag": {"embed_model": "m"}}


def test_context_trim_line_is_a_setting(tmp_path):
    """设置 → 高级 → 上下文长度：没填过显示默认值；0 是合法值（不提前回收），再打开还是 0；填的不是数字就不保存。"""
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")

    def shown():
        sheet = SettingsSheet(str(path))
        sheet.view()
        return sheet, next(f["value"] for f in sheet.fields if f["key"] == "context_trim_tokens")
    for text, kept in ((None, CONTEXT_TRIM_TOKENS_DEFAULT), ("400000", 400000), ("0", 0), ("", CONTEXT_TRIM_TOKENS_DEFAULT)):
        if text is not None:
            shown()[0].save({"context_trim_tokens": text})
            assert json.loads(path.read_text(encoding="utf-8"))["context_trim_tokens"] == kept
        assert shown()[1] == str(kept)
    _config, bad = shown()[0].save({"context_trim_tokens": "很多"})
    assert [key for key, _why in bad] == ["context_trim_tokens"] and "很多" in bad[0][1]
    assert shown()[1] == str(CONTEXT_TRIM_TOKENS_DEFAULT), "填错不写，原来的值还在"
