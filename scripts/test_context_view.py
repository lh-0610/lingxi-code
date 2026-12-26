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
    monkeypatch.setattr(streaming, "_current_history_budget", lambda: 180_000)
    monkeypatch.setattr(streaming, "_trim_watermarks", lambda budget: (188_000, 94_000))
    session.set_active(s)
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
    assert b["total"] == sum(n for n, _many in parts.values()) and b["window"] == 400_000 and b["line"] == 200_000 and b["record"] == b["total"]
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
    assert first.startswith("上下文（估算）：现在发给模型的约 ") and "是模型窗口 400K 的" in first and "涨过约 200.0K 会自动" in first
    assert rest[0].lstrip().startswith("工具结果") and "（1 条）" in rest[0] and "最大的：读取文件 a.py" in rest[1]
    assert "占得最多的是工具结果" in said and "服务商报的真实数字在底栏" in rest[-1] and "完整的对话记录" not in said
    sess.chat_history.append(ToolMessage(content="y" * 1_200_000, tool_call_id="c9"))
    assert "快满了：打 /compact" in context_view.text(sess)


def test_an_empty_conversation_and_an_unknown_window(sess, monkeypatch):
    monkeypatch.setattr(context_view, "context_window_of", lambda sess: 0)
    monkeypatch.setattr(streaming, "_trim_watermarks", lambda budget: 1 / 0)
    sess.chat_history = []
    said = context_view.text(sess)
    assert said.splitlines()[0] == "上下文（估算）：现在发给模型的约 12.0K。" and "工具说明（90 个工具）" in said and "快满了" not in said and "你说的" not in said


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


# ── 只审修复的那一轮（2026-12-27）真跑出来的 ──

def _long(turns):
    out = [SystemMessage(content="s" * 2000)]
    for i in range(turns):
        out += [HumanMessage(content=f"看第 {i} 个文件"), _call("read_file", f"c{i}", path=f"f{i}.py"), ToolMessage(content="代码 " * 4000, tool_call_id=f"c{i}"), AIMessage(content="看过了。")]
    return out


def test_after_a_compaction_it_counts_what_is_really_sent(monkeypatch):
    """压缩不改对话记录，摘要是发送时才换上去的：按完整记录算的话，压完还是那么大，接着劝「快满了，打 /compact」。"""
    monkeypatch.setattr(streaming, "_tools_overhead_tokens", lambda: 12_000)
    monkeypatch.setattr(streaming, "_bound_tools", lambda: [object()] * 90)
    monkeypatch.setattr(streaming, "_current_history_budget", lambda: 180_000)
    monkeypatch.setattr(context_view, "context_window_of", lambda sess: 200_000)
    s = session.Session()
    session.set_active(s)
    s.chat_history = _long(60)
    before = context_view.breakdown(s)
    assert before["total"] > 200_000 and "快满了：打 /compact" in context_view.text(s)
    s.compaction = {"summary": "之前读了 50 多个文件，都没问题。", "covered_upto": len(s.chat_history) - 20, "forced_upto": True}
    after = context_view.breakdown(s)
    assert after["compacted"] and after["total"] < before["total"] / 4 and abs(after["record"] - before["total"]) < 50      # 各部分分开取整，差几个 token
    said = context_view.text(s)
    assert "快满了" not in said and "前面那段已经换成了摘要" in said and f"完整的对话记录约 {context_view._short(after['record'])}" in said
    assert dict((w.split("（")[0], many) for w, _n, many in after["parts"])["工具结果"] == 5, "只算还要发的那几条"


def test_folded_tool_results_count_as_folded(monkeypatch):
    monkeypatch.setattr(streaming, "_tools_overhead_tokens", lambda: 12_000)
    monkeypatch.setattr(streaming, "_bound_tools", lambda: [object()] * 90)
    monkeypatch.setattr(streaming, "_current_history_budget", lambda: 180_000)
    monkeypatch.setattr(context_view, "context_window_of", lambda sess: 200_000)
    s = session.Session()
    session.set_active(s)
    s.chat_history = _long(30)
    whole = context_view.breakdown(s)["total"]
    s.evicted_tool_results = [f"c{i}" for i in range(20)]
    b = context_view.breakdown(s)
    assert b["folded"] == 20 and not b["compacted"] and b["total"] < whole * 0.6 and abs(b["record"] - whole) < 50
    assert "20 条较早的大工具结果折成了一行" in context_view.text(s)


def test_the_trim_line_is_the_real_one_for_this_model(monkeypatch):
    """窗口小的模型到不了设置里那条 20 万的线，早就开始折了：说的得是这个模型真正的那条。"""
    monkeypatch.setattr(streaming, "_tools_overhead_tokens", lambda: 12_000)
    monkeypatch.setattr(streaming, "_bound_tools", lambda: [object()] * 90)
    monkeypatch.setattr(streaming, "_current_history_budget", lambda: 37_000)
    monkeypatch.setattr(streaming, "_context_trim_tokens", lambda: 200_000)
    monkeypatch.setattr(context_view, "context_window_of", lambda sess: 65_536)
    s = session.Session()
    session.set_active(s)
    s.chat_history = [SystemMessage(content="s"), HumanMessage(content="你好")]
    b = context_view.breakdown(s)
    assert b["line"] == 37_000 + 12_000 and "涨过约 49.0K 会自动" in context_view.text(s) and "200" not in context_view.text(s).splitlines()[0].split("；")[1]


# ── 第三轮评审（2026-12-27）──

def _setup(monkeypatch, window=200_000, budget=180_000):
    monkeypatch.setattr(streaming, "_tools_overhead_tokens", lambda: 12_000)
    monkeypatch.setattr(streaming, "_bound_tools", lambda: [object()] * 90)
    monkeypatch.setattr(streaming, "_current_history_budget", lambda: budget)
    monkeypatch.setattr(context_view, "context_window_of", lambda sess: window)


def test_it_counts_the_conversation_it_was_given_not_the_one_in_front(monkeypatch):
    """摘要、折过的名单是按「这条线程现在绑着的会话」读的：前台是 A、看的是 B 时不能拿 A 的摘要算 B。"""
    _setup(monkeypatch)
    a, b = session.Session(), session.Session()
    a.chat_history, b.chat_history = _long(40), _long(40)
    a.compaction = {"summary": "A 压过了。", "covered_upto": len(a.chat_history) - 12, "forced_upto": True}
    session.set_active(a)
    seen_b, seen_a = context_view.breakdown(b), context_view.breakdown(a)
    assert not seen_b["compacted"] and seen_a["compacted"] and seen_b["total"] > seen_a["total"] * 3
    assert session.get_active() is a and session.get_bound() is None, "算完把线程放回原样"


def test_folded_results_hidden_behind_the_summary_are_not_counted(monkeypatch):
    _setup(monkeypatch)
    s = session.Session()
    session.set_active(s)
    s.chat_history = _long(40)
    s.evicted_tool_results = [f"c{i}" for i in range(10)]
    s.compaction = {"summary": "前面的压过了。", "covered_upto": len(s.chat_history) - 12, "forced_upto": True}
    b = context_view.breakdown(s)
    assert b["compacted"] and b["folded"] == 0 and "折成了一行" not in context_view.text(s)
    s.evicted_tool_results = [f"c{i}" for i in range(30, 40)]      # 摘要后面还在发的是最后 3 轮：c37、c38、c39
    assert context_view.breakdown(s)["folded"] == 3


def test_above_the_trim_line_it_does_not_say_this_is_what_will_be_sent(monkeypatch):
    """已经超过回收线：下一次发送前就会再折，这个数不会原样发出去，别再说「涨过…会自动折」。"""
    _setup(monkeypatch, window=400_000, budget=100_000)
    s = session.Session()
    session.set_active(s)
    s.chat_history = _long(60)
    first = context_view.text(s).splitlines()[0]
    assert "已经超过约" in first and "下一次发送前会再把" in first and "涨过约" not in first


# ── 第四轮评审（2026-12-27）──

def test_the_fold_it_promises_is_the_one_sending_would_do(monkeypatch):
    """说「下一次发送前会再折 N 条」，N 是照发送时的办法在副本上试出来的，和真发的时候折的一样多；试折不记进会话。"""
    _setup(monkeypatch, window=400_000, budget=100_000)
    s = session.Session()
    session.set_active(s)
    s.chat_history = _long(60)
    b = context_view.breakdown(s)
    high, low = streaming._trim_watermarks(100_000)
    real = streaming._trim_tool_results(list(s.chat_history), [], high=high, low=low, hard_limit=100_000)[1]
    assert real > 0 and b["more"] == real and f"下一次发送前会再把 {real} 条" in context_view.text(s).splitlines()[0]
    assert not s.evicted_tool_results, "只是试一遍"


def test_above_the_line_with_nothing_to_fold_it_does_not_promise_a_fold(monkeypatch):
    """过了回收线不等于折得动：占地方的是用户贴的字，真去折是 0 条。那就不能说「下一次发送前会再折一批」。"""
    _setup(monkeypatch, window=400_000, budget=100_000)
    s = session.Session()
    session.set_active(s)
    s.chat_history = [SystemMessage(content="s"), HumanMessage(content="贴进来的日志 " * 60_000), AIMessage(content="看过了。")]
    high, low = streaming._trim_watermarks(100_000)
    assert streaming._trim_tool_results(list(s.chat_history), [], high=high, low=low, hard_limit=100_000)[1] == 0
    b = context_view.breakdown(s)
    first = context_view.text(s).splitlines()[0]
    assert b["total"] > b["line"] > 0 and b["more"] == 0
    assert "已经超过约" in first and "没有能再折的" in first and "下一次发送前" not in first and "涨过约" not in first


def test_the_tools_counted_are_those_of_the_conversation_it_was_given(monkeypatch):
    """工具说明也按给它的那个会话算：前台是知识库会话（只带查资料的工具）时去看另一个会话，不能拿前台的工具表。
    这里不把算工具的两个函数换成常数——换了就看不出它们读的是哪个会话。"""
    from src import tools
    monkeypatch.setattr(streaming, "_current_history_budget", lambda: 180_000)
    monkeypatch.setattr(context_view, "context_window_of", lambda sess: 200_000)
    front, other = session.Session(), session.Session()
    front.rag_mode = True
    front.chat_history = [SystemMessage(content="s"), HumanMessage(content="你好")]
    other.chat_history = [SystemMessage(content="s"), HumanMessage(content="你好")]
    session.set_active(front)

    def tools_line(sess):
        return next((what, n) for what, n, _many in context_view.breakdown(sess)["parts"] if what.startswith("工具说明"))

    few, many = len(tools.build_rag_tools()), len(tools.build_all_tools())
    assert few < many
    assert tools_line(other)[0] == f"工具说明（{many} 个工具）" and tools_line(front)[0] == f"工具说明（{few} 个工具）"
    assert tools_line(other)[1] > tools_line(front)[1] * 3
    assert session.get_active() is front and session.get_bound() is None


# ── 第五轮评审（2026-12-27）──

def test_too_few_to_fold_this_time_is_not_nothing_to_fold(monkeypatch):
    """回收线设得比历史预算低、过了线没到预算、能折的不到两条水位线间距的一半：发送时先攒着不折。这不是「没有能折的」。"""
    _setup(monkeypatch, window=1_000_000, budget=300_000)
    monkeypatch.setattr(streaming, "_context_trim_tokens", lambda: 100_000)
    s = session.Session()
    session.set_active(s)
    s.chat_history = [SystemMessage(content="s"), HumanMessage(content="贴进来的日志 " * 10_000)]
    for i in range(8):                                   # 最近 6 条不折，能折的是最早的 2 条
        s.chat_history += [_call("read_file", f"c{i}", path=f"f{i}.py"), ToolMessage(content="代码 " * 4000, tool_call_id=f"c{i}")]
    high, low = streaming._trim_watermarks(300_000)
    assert streaming._trim_tool_results(list(s.chat_history), [], high=high, low=low, hard_limit=300_000)[1] == 0, "发送时这一次不折"
    b = context_view.breakdown(s)
    first = context_view.text(s).splitlines()[0]
    assert b["total"] > b["line"] > 0 and b["more"] == 0 and b["could"] == 2
    assert "能折的较早的大工具结果只有 2 条" in first and "这一次先不折" in first and "没有能再折的" not in first and "下一次发送前" not in first
    assert not s.evicted_tool_results
