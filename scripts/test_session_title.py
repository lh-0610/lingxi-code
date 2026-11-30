"""自动标题（memory.maybe_generate_session_title）：首句看不出在做什么时参考助手的回复，
标题模型回「无法确定」这类没内容的话不当标题用。

实测：首句只有网址 +「答一下」（簿记模试），标题模型只看首句，回了「无法确定」，侧栏就叫这个。
"""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from src import memory, models, session

FIRST = "https://inuboki.com/3qboki-moshi1/\n答一下"
REPLY = "这份是「いぬぼき」日商簿記3級 模擬試験 第1回，下面是完整答案。"


class _FakeLLM:
    def __init__(self, answer):
        self.answer = answer
        self.prompts = []

    def invoke(self, messages):
        self.prompts.append(messages[-1].content)
        return AIMessage(content=self.answer)


@pytest.fixture()
def sess(isolated_memory):
    s = session.Session()
    s.chat_history = [
        SystemMessage(content="sys"),
        HumanMessage(content=FIRST),
        AIMessage(content="我先打开这个页面看看。",
                  tool_calls=[{"name": "browser_open", "args": {"url": "x"}, "id": "t1"}]),
        ToolMessage(content="已打开", tool_call_id="t1"),
        AIMessage(content=REPLY),
        HumanMessage(content="第二轮"),
        AIMessage(content="第二轮的回复不该进标题提示"),
    ]
    s.current_session_title = None
    session.register(s)
    session.bind_thread(s)
    memory.save_session(session=s)
    yield s
    session.unbind_thread()


def _title_on_disk(isolated_memory, sid):
    return json.loads((isolated_memory / f"{sid}.json").read_text(encoding="utf-8"))["title"]


def _run(monkeypatch, answer, early=False):
    # 测试配置的默认模型是 Claude Code（CLI，不调模型直接截断首句），换成一个 API 模型
    from src import state
    idx = next(i for i, m in enumerate(models.MODEL_LIST) if m[1] != "claude-code")
    monkeypatch.setattr(state, "current_model_index", idx)
    llm = _FakeLLM(answer)
    monkeypatch.setattr(models, "_create_llm", lambda **k: llm)
    memory.maybe_generate_session_title(early=early)
    return llm


def test_the_title_prompt_includes_the_first_reply(sess, monkeypatch, isolated_memory):
    llm = _run(monkeypatch, "簿记三级模试答案")
    prompt = llm.prompts[0]
    assert FIRST[:30] in prompt
    assert "日商簿記3級 模擬試験" in prompt, "首句只有网址时，要靠回复知道在做什么"
    assert "第二轮" not in prompt, "只看第一轮"
    assert sess.current_session_title == "簿记三级模试答案"
    assert _title_on_disk(isolated_memory, sess.current_session_id) == "簿记三级模试答案"


@pytest.mark.parametrize("answer", ["无法确定", "无法确定。", "「无法判断」", "不确定", "抱歉，我无法生成标题"])
def test_a_vague_answer_falls_back_to_the_first_sentence(sess, monkeypatch, isolated_memory, answer):
    _run(monkeypatch, answer)
    assert sess.current_session_title == memory._sanitize_title(FIRST)
    assert sess.current_session_title.startswith("https://inuboki")


def _fresh(first):
    """刚发出第一句、还没有任何回复的会话（一轮开头的样子）。"""
    s = session.Session()
    s.chat_history = [SystemMessage(content="sys"), HumanMessage(content=first)]
    s.current_session_title = None
    session.register(s)
    session.bind_thread(s)
    memory.save_session(session=s)
    return s


EXAM = ("https://inuboki.com/3qboki-moshi1/\n这是一份日商簿记3级模拟试卷，请你自己做题，"
        "用浏览器把答案填进页面的作答栏。")


def test_early_title_from_a_first_message_that_says_enough(isolated_memory, monkeypatch):
    """长任务开头就起标题（实测做半小时，侧栏一直挂着首句截断的一串网址）。"""
    s = _fresh(EXAM)
    try:
        llm = _run(monkeypatch, "簿记三级模试作答", early=True)
        assert llm.prompts and "日商簿记3级模拟试卷" in llm.prompts[0]
        assert s.current_session_title == "簿记三级模试作答"
    finally:
        session.unbind_thread()


@pytest.mark.parametrize("first", [FIRST, "https://example.com/a/b\nhi"])
def test_early_title_waits_when_the_first_message_is_only_a_url(isolated_memory, monkeypatch, first):
    """首句只是网址 + 两三个字：开头不起（起出来也是「无法确定」），也不拿首句截断占位，
    收尾时参考回复再起。"""
    s = _fresh(first)
    try:
        llm = _run(monkeypatch, "随便", early=True)
        assert llm.prompts == [] and s.current_session_title is None
    finally:
        session.unbind_thread()


def test_a_vague_early_answer_leaves_the_title_for_the_end(isolated_memory, monkeypatch):
    s = _fresh(EXAM)
    try:
        _run(monkeypatch, "无法确定", early=True)
        assert s.current_session_title is None, "开头没起出来不占位"
        _run(monkeypatch, "簿记模试")
        assert s.current_session_title == "簿记模试"
    finally:
        session.unbind_thread()


def test_the_end_of_run_title_waits_for_the_early_one(monkeypatch):
    """开头那次还在跑时，收尾那次先等它，不让两个线程同时给一个会话写标题。"""
    import threading
    import time

    from src import agent
    order = []

    def fake(early=False):
        order.append(("start", early))
        if early:
            time.sleep(0.4)
        order.append(("end", early))

    monkeypatch.setattr(agent, "maybe_generate_session_title", fake)
    s = object()

    class _UI:
        bridge = None

    t1 = agent._start_title_thread(_UI(), s, early=True)
    time.sleep(0.05)
    t2 = agent._start_title_thread(_UI(), s, early=False)
    t1.join(3)
    t2.join(3)
    assert order == [("start", True), ("end", True), ("start", False), ("end", False)], order
    assert not threading.current_thread() in agent._title_threads.values()


@pytest.mark.parametrize("answer", ["不能启动排查", "无法连接数据库", "未知错误定位"])
def test_real_titles_that_start_like_a_refusal_are_kept(sess, monkeypatch, answer):
    _run(monkeypatch, answer)
    assert sess.current_session_title == answer
