"""/context（src/control/context_view.py）：这次对话的上下文被什么占着。估的，只读。"""
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from src import session, streaming
from src.control import context_view


@pytest.fixture
def sess(monkeypatch):
    s = session.Session()
    monkeypatch.setattr(streaming, "_tools_overhead_tokens", lambda: 12_000)
    monkeypatch.setattr(streaming, "_bound_tools", lambda: [object()] * 90)
    monkeypatch.setattr(streaming, "_context_trim_tokens", lambda: 200_000)
    monkeypatch.setattr(context_view, "context_window_of", lambda sess: 400_000)
    return s


def _call(name, call_id, **args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def test_each_part_is_counted_once_and_the_parts_add_up(sess):
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 50_000}}
    sess.chat_history = [
        SystemMessage(content="s" * 4000), HumanMessage(content="u" * 1000),
        _call("read_file", "c1", path="src/很长的文件.py"), ToolMessage(content="x" * 40_000, tool_call_id="c1"),
        _call("run_command", "c2", command="pytest -q"), ToolMessage(content="y" * 8_000, tool_call_id="c2"),
        HumanMessage(content=[{"type": "text", "text": "看这张图"}, picture]),
        HumanMessage(content="接着做", additional_kwargs={"lingxi_internal": True}), SystemMessage(content="[历史摘要] 之前做了登录"),
        AIMessage(content="做完了" * 100)]
    b = context_view.breakdown(sess)
    parts = {what.split("（")[0]: (n, many) for what, n, many in b["parts"]}
    assert b["total"] == sum(n for n, _many in parts.values()) and b["window"] == 400_000 and b["line"] == 200_000
    assert parts["工具说明"] == (12_000, 0) and parts["系统提示"] == (streaming._estimate_tokens(sess.chat_history[:1]), 0)
    assert parts["工具结果"] == (streaming._estimate_tokens([m for m in sess.chat_history if isinstance(m, ToolMessage)]), 2)
    assert parts["图片"] == (1000, 1) and parts["你说的"][1] == 2 and parts["摘要和内部提示"][1] == 2 and parts["灵犀说的"][1] == 3
    assert parts["你说的"][0] == streaming._estimate_tokens([HumanMessage(content="u" * 1000), HumanMessage(content="看这张图")]), "图不算进文字里，base64 更不算"
    assert [what for what, _n, _many in b["parts"]][0] == "工具结果" and b["parts"] == sorted(b["parts"], key=lambda p: -p[1]), "从大到小"
    assert [name for name, _n in b["biggest"]] == ["读取文件 src/很长的文件.py", "执行命令 pytest -q"] and b["biggest"][0][1] > b["biggest"][1][1]


def test_the_words_shown(sess):
    sess.chat_history = [SystemMessage(content="s" * 4000), HumanMessage(content="你好"), _call("read_file", "c1", path="a.py"), ToolMessage(content="x" * 400_000, tool_call_id="c1"),
                         AIMessage(content="好了")]
    said = context_view.text(sess)
    first, *rest = said.splitlines()
    assert first.startswith("上下文（估算）：约 ") and "是模型窗口 400K 的" in first and "涨过 200K 会自动" in first
    assert rest[0].lstrip().startswith("工具结果") and "（1 条）" in rest[0] and "最大的：读取文件 a.py" in rest[1]
    assert "占得最多的是工具结果" in said and "服务商报的数字在底栏" in rest[-1]
    sess.chat_history.append(ToolMessage(content="y" * 1_200_000, tool_call_id="c9"))
    assert "快满了：打 /compact" in context_view.text(sess)


def test_an_empty_conversation_and_an_unknown_window(sess, monkeypatch):
    monkeypatch.setattr(context_view, "context_window_of", lambda sess: 0)
    monkeypatch.setattr(streaming, "_context_trim_tokens", lambda: 0)
    sess.chat_history = []
    said = context_view.text(sess)
    assert said.splitlines()[0] == "上下文（估算）：约 12.0K。" and "工具说明（90 个工具）" in said and "快满了" not in said and "你说的" not in said


def test_it_does_not_touch_the_conversation(sess):
    sess.chat_history = [SystemMessage(content="s"), HumanMessage(content="u"), _call("read_file", "c1", path="a.py"), ToolMessage(content="x", tool_call_id="c1")]
    before = [(type(m), m.content) for m in sess.chat_history]
    context_view.text(sess)
    assert [(type(m), m.content) for m in sess.chat_history] == before


def test_many_messages_are_counted_quickly(sess):
    """几千条消息的长对话：在界面线程里算，不能慢。"""
    import time
    sess.chat_history = [SystemMessage(content="s" * 2000)] + [m for i in range(1500) for m in (HumanMessage(content=f"第 {i} 句"), _call("read_file", f"c{i}", path=f"f{i}.py"),
                                                                                              ToolMessage(content="代码 " * 300, tool_call_id=f"c{i}"))]
    start = time.monotonic()
    b = context_view.breakdown(sess)
    assert time.monotonic() - start < 3 and dict((w.split("（")[0], many) for w, _n, many in b["parts"])["工具结果"] == 1500
