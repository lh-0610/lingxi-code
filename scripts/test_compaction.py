"""_compact_history 的单元测试（无网络依赖）。
patch 目标是 src.state.llm，因为 _compact_history 通过 state.llm.invoke 调用 LLM。
"""
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from src import state


class _FakeLLM:
    """可配置返回值的假 LLM，用于测试压缩调用。"""
    def __init__(self, content="这是一段压缩摘要"):
        self._content = content
        self.call_count = 0

    def invoke(self, messages):
        self.call_count += 1
        return SimpleNamespace(content=self._content)


def _make_history(n=50):
    """生成 n 轮对话（System + n*(Human + AI)），每条 300 字确保超 budget。"""
    msgs = [SystemMessage(content="You are a helpful assistant.")]
    for i in range(n):
        msgs.append(HumanMessage(content=f"问题 {i}：" + "x" * 300))
        msgs.append(AIMessage(content=f"回答 {i}：" + "y" * 300))
    return msgs


def _set_llm(fake):
    """把假 LLM 挂到 state.llm 上，返回旧值供恢复。"""
    old = getattr(state, "llm", None)
    state.llm = fake
    return old


def _extract_summary(new_msgs):
    """从压缩后的 messages 列表中提取 [历史摘要] 内容。"""
    for m in new_msgs:
        c = getattr(m, "content", "") or ""
        if isinstance(c, str) and c.startswith("[历史摘要]:\n"):
            return c[len("[历史摘要]:\n"):]
    return ""


# ── 小 budget 保证必触发压缩 ──
_SMALL_BUDGET = 200


class TestCompactionSummaryClipping:
    """测试 1&2：summary ≤ max_chars → 原样；> max_chars → 裁剪。"""

    def teardown_method(self):
        state.compaction["summary"] = ""
        state.compaction["covered_upto"] = 0

    def test_short_summary_returned_as_is(self):
        import src.streaming as streaming
        history = _make_history(30)
        short = "短摘要"
        fake = _FakeLLM(content=short)
        old = _set_llm(fake)
        try:
            new_msgs, dropped = streaming._compact_history(history, budget=_SMALL_BUDGET)
        finally:
            state.llm = old
        summary = _extract_summary(new_msgs)
        assert summary == short

    def test_long_summary_clipped_to_max_chars(self):
        import src.streaming as streaming
        from src.limits import COMPACTION_SUMMARY_MAX_CHARS
        history = _make_history(30)
        long_summary = "A" * (COMPACTION_SUMMARY_MAX_CHARS + 500)
        fake = _FakeLLM(content=long_summary)
        old = _set_llm(fake)
        try:
            new_msgs, dropped = streaming._compact_history(history, budget=_SMALL_BUDGET)
        finally:
            state.llm = old
        summary = _extract_summary(new_msgs)
        assert len(summary) <= COMPACTION_SUMMARY_MAX_CHARS
        assert summary.endswith("…")


class TestCompactionFallback:
    """测试 3：LLM 抛异常 → 降级到直接裁剪。"""

    def test_llm_exception_falls_back_to_plain_text(self):
        import src.streaming as streaming
        history = _make_history(30)
        # 清缓存，确保必走 LLM 路径（触发 BrokenLLM 异常）
        state.compaction["summary"] = ""
        state.compaction["covered_upto"] = 0

        class BrokenLLM:
            def invoke(self, messages):
                raise RuntimeError("API down")

        old = _set_llm(BrokenLLM())
        try:
            new_msgs, dropped = streaming._compact_history(history, budget=_SMALL_BUDGET)
        finally:
            state.llm = old

        # 降级到 _maybe_trim_history：应有占位符 [历史已自动裁剪]
        assert dropped > 0
        contents = [getattr(m, "content", "") or "" for m in new_msgs]
        assert any("[历史已自动裁剪" in c for c in contents)


class TestCompactionCache:
    """测试 4：已缓存且未过期 → 跳过 LLM，直接返回缓存。"""

    def test_cache_hit_skips_llm(self):
        import src.streaming as streaming
        history = _make_history(30)  # len=61 (1 system + 30*2)
        # 模拟缓存：covered_upto 覆盖了中段（cut = 61 - 10 = 51）
        state.compaction["summary"] = "已缓存的摘要"
        state.compaction["covered_upto"] = 60  # >= cut(51)
        fake = _FakeLLM()
        old = _set_llm(fake)
        try:
            new_msgs, dropped = streaming._compact_history(history, budget=_SMALL_BUDGET)
        finally:
            state.llm = old
        summary = _extract_summary(new_msgs)
        assert summary == "已缓存的摘要"
        assert fake.call_count == 0  # LLM 不应被调用

    def teardown_method(self):
        state.compaction["summary"] = ""
        state.compaction["covered_upto"] = 0


class TestCompactionFullCoverage:
    """测试 5：covered_upto 已覆盖全对话 → 缓存命中，直接用旧摘要。"""

    def test_all_messages_covered_returns_cached(self):
        import src.streaming as streaming
        history = _make_history(20)  # len = 41
        # covered_upto >= cut(41 - 10 = 31)，让缓存命中
        state.compaction["summary"] = "旧摘要"
        state.compaction["covered_upto"] = 100  # 覆盖全部

        fake = _FakeLLM()
        old = _set_llm(fake)
        try:
            new_msgs, dropped = streaming._compact_history(history, budget=_SMALL_BUDGET)
        finally:
            state.llm = old

        summary = _extract_summary(new_msgs)
        assert summary == "旧摘要"
        assert fake.call_count == 0

    def teardown_method(self):
        state.compaction["summary"] = ""
        state.compaction["covered_upto"] = 0


class TestCompactionRolling:
    """回归：二次（滚动）压缩只发『上次覆盖点之后的新增段』+ 旧摘要，
    不把已压进旧摘要的消息当原文重发一遍（否则二次压缩比不压更费 token）。"""

    def teardown_method(self):
        state.compaction["summary"] = ""
        state.compaction["covered_upto"] = 0

    def test_rolling_compaction_no_double_count(self):
        import src.streaming as streaming

        captured = {}

        class _SpyLLM:
            def invoke(self, messages):
                captured["full_text"] = messages[-1].content
                return SimpleNamespace(content="S2")

        history = _make_history(40)  # len=81, cut = 81 - 20 = 61
        # 模拟第一次已压缩到 covered_upto=41（messages[1:41] 已进 S1 摘要）
        state.compaction["summary"] = "S1-旧摘要"
        state.compaction["covered_upto"] = 41

        old = _set_llm(_SpyLLM())
        try:
            streaming._compact_history(history, budget=_SMALL_BUDGET)
        finally:
            state.llm = old

        ft = captured["full_text"]
        assert "S1-旧摘要" in ft       # 旧摘要拼入
        assert "问题 20：" in ft        # 新增段 messages[41:61] 应有
        assert "问题 0：" not in ft     # 已在旧摘要里，不该作为原文重发
        assert "问题 19：" not in ft    # 同上（index 39 < 41，属旧区间）


class TestSummaryIsKept:
    """压过一次就沿用，到「摘要 + 后面的消息」又超预算才再压（2026-12-16 实测：一段长会话连着
    106 轮每轮都重写摘要，光等摘要 8 分半，前缀缓存每轮从头断）。走完整的发送准备流程。"""

    def _run(self, monkeypatch, rounds, *, budget=3000, chars=400, forced=False):
        import src.streaming as streaming
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
        from src import roles, session

        class UI:
            def __init__(self):
                self.said = []

            def show_message(self, text, tag=""):
                self.said.append(text)

        sess = session.Session()
        fake, ui, sent, live = _FakeLLM(content="摘要"), UI(), [], {"budget": budget}
        monkeypatch.setattr(roles, "get_system_prompt", lambda *a, **k: "系统提示")
        monkeypatch.setattr(streaming, "_current_history_budget", lambda: live["budget"])
        monkeypatch.setattr(streaming, "_tools_overhead_tokens", lambda: 0)
        monkeypatch.setattr(state, "llm", fake)
        session.bind_thread(sess)
        try:
            sess.chat_history = [SystemMessage(content="系统提示"), HumanMessage(content="开始")]
            for i in range(rounds):
                history, _ = streaming._prepare_stream_history(ui)
                sent.append([m.content if isinstance(m.content, str) else str(m.content) for m in history])
                if forced and i == 12:
                    assert streaming.compact_now(list(sess.chat_history), keep_recent=6)[0] > 0
                sess.chat_history += [
                    AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": str(i)},
                                                       "id": f"c{i}", "type": "tool_call"}]),
                    ToolMessage(content=f"第 {i} 轮的结果 " + "x" * chars, tool_call_id=f"c{i}")]
            yield_ = (fake, ui, sent, sess, live, streaming)
        finally:
            session.unbind_thread()
        return yield_

    @staticmethod
    def _breaks(sent):
        """有几轮的前缀（不算末尾那条易变消息）不是上一轮的延续。"""
        return sum(1 for a, b in zip(sent, sent[1:]) if b[:len(a) - 1] != a[:len(a) - 1])

    def test_summary_is_not_rewritten_every_round(self, monkeypatch):
        fake, ui, sent, *_ = self._run(monkeypatch, 120)
        assert 1 <= fake.call_count <= 120 // 8, f"120 轮重写了 {fake.call_count} 次摘要"
        assert self._breaks(sent) <= 2 * fake.call_count + 2, "没重压的轮次前缀不能断"
        assert sum("自动压缩" in s for s in ui.said) == fake.call_count, "只有真压的那轮才提示"

    def test_messages_after_the_summary_stay_until_the_next_compaction(self, monkeypatch):
        """沿用摘要期间，后面的消息一条不少地发：不是每轮只剩最近 20 条。"""
        _fake, _ui, sent, *_ = self._run(monkeypatch, 120)
        sizes = [len(s) for s in sent if any(c.startswith("[历史摘要]") for c in s)]
        assert max(sizes) > 30, max(sizes)

    def test_compact_command_then_long_session_is_not_rewritten_every_round(self, monkeypatch):
        fake, *_ = self._run(monkeypatch, 120, forced=True)
        assert fake.call_count <= 120 // 8, fake.call_count

    def test_bigger_window_brings_the_full_history_back(self, monkeypatch):
        """换到窗口大得多的模型、装得下了：放回完整历史；预算只是小幅变动时不来回切。"""
        _fake, _ui, _sent, sess, _live, streaming = self._run(monkeypatch, 60)
        from src import session
        session.bind_thread(sess)
        try:
            full = list(sess.chat_history)
            assert streaming._summary_in_use(full, 3100) > 0
            assert streaming._summary_in_use(full, 10 ** 6) == 0
        finally:
            session.unbind_thread()

    def test_empty_summary_is_a_failure(self, monkeypatch):
        import src.streaming as streaming
        monkeypatch.setattr(state, "compaction", {"summary": "", "covered_upto": 0})
        monkeypatch.setattr(state, "llm", _FakeLLM(content="  "))
        out, dropped = streaming._compact_history(_make_history(30), budget=_SMALL_BUDGET)
        assert dropped > 0 and not _extract_summary(out)
        assert state.compaction.get("trimmed_only") is True
