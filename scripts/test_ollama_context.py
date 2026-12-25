"""本地模型一次能看多少 token：要跟 Ollama 说，不然它按 4096 载入，前面的提示和工具说明全被截掉，也不报错。"""
import pytest

from src import config, models


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setattr(models, "MODEL_LIST", [("本地", "ollama", "qwen3.5:latest", True)])
    monkeypatch.setattr(config, "MODEL_CONTEXT_WINDOWS", {})
    yield
    config.reload({})


def created():
    models._LLM_CACHE.clear()                    # 设置里改了会清掉（config_apply），这里直接改的配置
    return models._create_llm(0).num_ctx


def test_it_is_told_and_the_budget_knows(local):
    config.reload({})
    assert created() == 65536 == models.context_window_for("ollama", "qwen3.5:latest"), "两边是同一个数，不然历史涨过了头还以为装得下"
    config.reload({"ollama_num_ctx": 40000})
    assert created() == 40000


@pytest.mark.parametrize("wrong", [4096, 0, -1, "乱写", True])
def test_too_small_or_wrong_is_not_taken(local, wrong):
    config.reload({"ollama_num_ctx": wrong})
    assert config.OLLAMA_NUM_CTX >= 32768


def test_one_model_can_have_its_own(local, monkeypatch):
    monkeypatch.setattr(config, "MODEL_CONTEXT_WINDOWS", {"qwen3.5:latest": 100_000})
    assert created() == 100_000


def test_there_is_room_for_the_conversation(local, monkeypatch):
    from src import state, streaming
    config.reload({})
    monkeypatch.setattr(state, "current_model_index", 0)
    monkeypatch.setattr(streaming, "MODEL_LIST", models.MODEL_LIST)
    assert streaming._current_history_budget() > 15_000


def test_changing_it_in_settings_takes_effect_at_once(local):
    from src import config_apply
    config.reload({})
    models._LLM_CACHE.clear()
    assert models._create_llm(0).num_ctx == 65536
    config_apply.apply(config.reload({"ollama_num_ctx": 40000}))
    index = next(i for i, m in enumerate(models.MODEL_LIST) if m[1] == "ollama")
    assert models._create_llm(index).num_ctx == 40000, "建好的连接也要跟着换"
