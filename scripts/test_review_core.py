"""2026-12-15 项目审查「对话核心」分区的回归：C1–C8、R7（压缩用量）、D7（标题线程）、R3（回退清队列）。

走真实的主循环 / 发送准备链 / 会话存盘，只替换模型；不联网。
"""
import json
import os

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage, ToolMessage

from src import agent, images, input_queue, memory, models, run_records, session, state, streaming
from src.cache_fingerprints import compare_prefix, fingerprint_history
from src.subagent import HeadlessUI


class UI:
    def __init__(self):
        self.msgs = []

    def show_message(self, text, tag="ai_msg"):
        self.msgs.append(text)

    def show_token_usage(self, *a, **k):
        pass


def _index_of(mtype):
    return next(i for i, m in enumerate(models.MODEL_LIST) if m[1] == mtype)


@pytest.fixture
def sess(isolated_memory, monkeypatch):
    """绑在当前线程上的一个新会话，模型是 DeepSeek。"""
    monkeypatch.setattr(state, "llm", None)
    s = session.Session()
    s.current_model_index = _index_of("deepseek")
    s.chat_history = [SystemMessage(content="sys"), HumanMessage(content="开始")]
    session.register(s)
    session.bind_thread(s)
    yield s
    session.unbind_thread()


# ── C1：输出被截断的工具调用不执行 ──────────────────────────────────────

class _CutThenDone:
    """第一轮流出写了一半的 write_file（结束原因是输出额度用完），之后正常回答。"""
    max_tokens = 8192

    def __init__(self, cut_rounds=1, meta=None):
        self.calls = 0
        self.cut_rounds = cut_rounds
        self.meta = meta or {"finish_reason": "length"}

    def stream(self, _messages):
        self.calls += 1
        if self.calls > self.cut_rounds:
            yield AIMessageChunk(content="写好了。", response_metadata={"finish_reason": "stop"})
            return
        args = json.dumps({"path": "big.py", "content": "".join(f"line{i} = {i}\n" for i in range(200))})
        yield AIMessageChunk(content="", tool_call_chunks=[
            {"name": "write_file", "args": args[:len(args) // 2], "id": f"call_{self.calls}", "index": 0}])
        yield AIMessageChunk(content="", response_metadata=self.meta)


def _run_loop(monkeypatch, sess, project_dir, model):
    sess.project = str(project_dir)
    sess.permission_mode = "accept_edits"
    monkeypatch.setattr(agent, "resolve_bound_llm", lambda _s: (model, model))
    monkeypatch.setattr("src.config.AUTO_TASK_MAP", False)
    return agent._agent_loop_body(HeadlessUI())


@pytest.mark.parametrize("meta", [
    {"finish_reason": "length"},                                                    # OpenAI 系
    {"stop_reason": "max_tokens"},                                                  # Anthropic / MiMo
    {"finish_reason": "MAX_TOKENS"},                                                # Gemini
    {"done_reason": "length"},                                                      # Ollama
    {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},  # Responses
])
def test_cut_tool_call_is_not_executed(monkeypatch, sess, project_dir, meta):
    """写了一半的 write_file 以前照常写盘并回「成功」：200 行的文件只剩前一半，模型还以为写完了。"""
    model = _CutThenDone(meta=meta)
    result, text = _run_loop(monkeypatch, sess, project_dir, model)
    assert not (project_dir / "big.py").exists(), "半截内容不能写盘"
    told = [m for m in sess.chat_history if isinstance(m, ToolMessage)]
    assert len(told) == 1 and told[0].tool_call_id == "call_1", "每个调用都要有配对的结果，不然下一轮 400"
    assert told[0].content.startswith("未执行") and "截断" in told[0].content
    assert model.calls == 2 and text == "写好了。", "退回之后模型能接着做"


def test_repeatedly_cut_tool_calls_stop_the_run(monkeypatch, sess, project_dir):
    """每次都写不完：停下来说清楚，不要一直重试到轮数上限。"""
    model = _CutThenDone(cut_rounds=99)
    result, _ = _run_loop(monkeypatch, sess, project_dir, model)
    assert result.status == "failed" and "截断" in result.reason
    assert model.calls == agent._MAX_CUT_TOOL_CALLS


def test_finished_tool_call_still_runs(monkeypatch, sess, project_dir):
    """正常写完的调用（结束原因 tool_calls）照常执行。"""
    class _Whole(_CutThenDone):
        def stream(self, _messages):
            self.calls += 1
            if self.calls > 1:
                yield AIMessageChunk(content="好了", response_metadata={"finish_reason": "stop"})
                return
            yield AIMessageChunk(content="", tool_call_chunks=[
                {"name": "write_file", "args": '{"path": "ok.txt", "content": "全文"}', "id": "c", "index": 0}])
            yield AIMessageChunk(content="", response_metadata={"finish_reason": "tool_calls"})

    _run_loop(monkeypatch, sess, project_dir, _Whole())
    assert (project_dir / "ok.txt").read_text(encoding="utf-8") == "全文"


# ── C2：图片按位置剥 ───────────────────────────────────────────────────

def _image_msg(name):
    return HumanMessage(content=[
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": name}},
        {"type": "text", "text": f"看 {name}"}])


def _has_image(msg):
    return isinstance(msg.content, list) and any(b.get("type") == "image" for b in msg.content)


def test_new_image_survives_earlier_tool_results(monkeypatch):
    """会话里早就用过工具，用户这时新发一张图：模型还没看过，第一轮必须带着图发出去。"""
    monkeypatch.setattr(images, "MODEL_LIST", [("m", "mimo", "mimo-v2-omni", True)])
    monkeypatch.setattr(state, "current_model_index", 0)
    call = AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": "a"}, "id": "1"}])
    hist = [_image_msg("旧图"), call, ToolMessage(content="r", tool_call_id="1"), AIMessage(content="好"),
            _image_msg("新图")]
    out = images._strip_images_in_followup_rounds(hist)
    assert not _has_image(out[0]), "之后已经有工具结果的图照旧剥掉（这个组合会 400）"
    assert _has_image(out[4]), "刚发的图不能剥"


# ── C3 / R7：压缩用会话自己的模型、记进账本、失败如实说 ──────────────────────

def _long_history():
    hist = [SystemMessage(content="sys")]
    for i in range(30):
        hist += [HumanMessage(content=f"第{i}问" + "汉" * 12000), AIMessage(content=f"第{i}答" + "字" * 12000)]
    return hist


class _Summarizer:
    def __init__(self):
        self.calls = 0

    def invoke(self, _messages):
        self.calls += 1
        return AIMessage(content="- 假摘要", usage_metadata={
            "input_tokens": 52000, "output_tokens": 800, "total_tokens": 52800})


def test_compaction_uses_the_session_model(monkeypatch, sess):
    """后台会话的历史不能发给前台选的另一家模型。"""
    from langchain_openai import ChatOpenAI
    foreground = ChatOpenAI(model="qwen-foreground", api_key="k-not-real")
    monkeypatch.setattr(ChatOpenAI, "invoke",
                        lambda self, *a, **k: pytest.fail("压缩请求发给了前台的模型"))
    monkeypatch.setattr(state, "llm", foreground)
    mine, asked = _Summarizer(), []
    monkeypatch.setattr(agent, "resolve_bound_llm", lambda s: (asked.append(s), (mine, mine))[1])
    sess.chat_history = _long_history()
    sent, _ = streaming._prepare_stream_history(UI())
    assert mine.calls == 1 and asked == [sess]
    assert str(sent[1].content).startswith("[历史摘要]")


def test_compaction_call_is_in_the_run_ledger(monkeypatch, sess):
    """写摘要把整段中段历史重发了一遍，是一轮里最贵的一次调用，以前一个 token 都没记。"""
    mine = _Summarizer()
    monkeypatch.setattr(agent, "resolve_bound_llm", lambda s: (mine, mine))
    run_records.begin_run(sess)
    streaming._compact_history(_long_history(), budget=0)
    total = sess.run_ledger.snapshot()["total"]
    assert (total["rounds"], total["input"], total["output"]) == (1, 52000, 800), total


def test_failed_compaction_does_not_claim_a_summary(monkeypatch, sess):
    """压缩没成功、退到直接裁剪：界面要说没有摘要，不能说「压缩为摘要」。"""
    def boom(_s):
        raise RuntimeError("没填 key")
    monkeypatch.setattr(agent, "resolve_bound_llm", boom)
    sess.chat_history = _long_history()
    ui = UI()
    sent, _ = streaming._prepare_stream_history(ui)
    assert not any("[历史摘要]" in str(m.content) for m in sent)
    note = next(t for t in ui.msgs if "对话历史过长" in t)
    assert "没有摘要" in note and "为摘要" not in note, note
    # 之后压缩成功的那次照旧说压缩成摘要，不受上一次失败影响
    mine = _Summarizer()
    monkeypatch.setattr(agent, "resolve_bound_llm", lambda s: (mine, mine))
    ui = UI()
    streaming._prepare_stream_history(ui)
    assert "为摘要" in next(t for t in ui.msgs if "对话历史过长" in t)


def test_claude_code_session_has_no_model_to_summarize_with(monkeypatch, sess):
    """Claude Code 走命令行：不能拿「model=claude + 千问端点」那个拼出来的客户端去压缩。"""
    sess.current_model_index = _index_of("claude-code")
    monkeypatch.setattr(agent, "resolve_bound_llm", lambda s: pytest.fail("不该去建客户端"))
    with pytest.raises(RuntimeError, match="Claude Code"):
        streaming._compaction_llm()


# ── C4：清单外的工具不预取 ──────────────────────────────────────────────

def test_tools_outside_the_allow_list_are_not_prefetched(sess):
    """探索子代理清单外的工具会先真的跑掉，再回「已拒绝执行」。"""
    inside = [{"name": "read_file", "args": {"path": "a"}}, {"name": "list_directory", "args": {}}]
    outside = [{"name": "read_file", "args": {"path": "a"}}, {"name": "fetch_url", "args": {"url": "http://x"}}]
    assert streaming._can_parallel(outside) is True, "没限制工具的会话照常并行"
    sess.allowed_tools = {"read_file", "list_directory"}
    assert streaming._can_parallel(inside) is True
    assert streaming._can_parallel(outside) is False


# ── C5：Claude 各代命名都认得 ────────────────────────────────────────────

@pytest.mark.parametrize("model_id", [
    "claude-3-5-haiku-20241022", "claude-3-5-sonnet-20241022", "claude-3-7-sonnet-20250219",
    "claude-sonnet-4-20250514", "claude-opus-4-1",
])
def test_claude_models_get_their_real_window(model_id):
    assert models.context_window_for("anthropic", model_id) == 200_000


# ── C6 / C7：前缀断裂的原因 ──────────────────────────────────────────────

def test_real_summary_is_reported_as_compaction():
    """真实的摘要是插在第 2 条的 SystemMessage，以前一律记成「system 变了」。"""
    before = [SystemMessage(content="sys"), HumanMessage(content="问"), AIMessage(content="答")]
    after = [before[0], SystemMessage(content="[历史摘要]:\n…"), before[2]]
    event = compare_prefix(fingerprint_history(before, []), fingerprint_history(after, []),
                           round_index=2, compacted=True, evicted=True)
    assert (event["message_index"], event["reason"]) == (2, "历史压缩")
    # 开头的系统提示词自己变了，就算同一轮也压缩了，仍然是 system 变了
    after[0] = SystemMessage(content="新 sys")
    event = compare_prefix(fingerprint_history(before, []), fingerprint_history(after, []),
                           round_index=2, compacted=True)
    assert (event["message_index"], event["reason"]) == (1, "system 变了")


def test_switching_model_is_a_local_reason(sess):
    """用户亲手换模型，命中率归零不是「服务端侧」的问题。"""
    ui = UI()
    run_records.begin_run(sess)
    usage = {"input": 10000, "output": 100, "total": 10100, "cache_read": 9000}
    streaming._prepare_stream_history(ui)
    agent._record_round_usage(ui, usage)
    sess.current_model_index = _index_of("cloud")
    sess.chat_history += [AIMessage(content="答"), HumanMessage(content="再问")]
    streaming._prepare_stream_history(ui)
    agent._record_round_usage(ui, dict(usage, cache_read=0))
    events = sess.run_ledger.snapshot()["cache_breaks"]
    assert [(e["source"], e["reason"], e["message_index"]) for e in events] == [("发送前", "换了模型", 0)], events
    old, new = (fingerprint_history([], [], model=m) for m in ("deepseek:a", "cloud:b"))
    assert compare_prefix(old, new, round_index=2)["reason"] == "换了模型"
    assert compare_prefix(old, old, round_index=2) is None


# ── C8：停止时不存空回复 ─────────────────────────────────────────────────

def test_stop_before_any_content_saves_nothing(sess):
    """content 是列表的协议：只收到 message_start / 半截 tool_use 就停了，不往历史里塞一条空回复。"""
    half = AIMessageChunk(content=[]) + AIMessageChunk(
        content=[{"type": "tool_use", "id": "t", "name": "read_file", "input": {}, "index": 0}])
    agent._save_interrupted_reply("", half)
    assert isinstance(sess.chat_history[-1], HumanMessage)
    # 已经有思考块的照旧留着（要回传给服务端）
    agent._save_interrupted_reply("", AIMessageChunk(content=[{"type": "thinking", "thinking": "想", "index": 0}]))
    assert isinstance(sess.chat_history[-1], AIMessage) and sess.chat_history[-1].content


# ── D7：标题线程 ────────────────────────────────────────────────────────

def _titled_session(sess, monkeypatch, during_call):
    sess.chat_history = [SystemMessage(content="sys"),
                         HumanMessage(content="帮我把登录接口的超时重试逻辑改成指数退避"),
                         AIMessage(content="好的，我来改。")]
    memory.save_session(session=sess)
    sid = sess.current_session_id

    class _Model:
        def invoke(self, _messages):
            during_call(sid)
            return AIMessage(content="登录重试退避")

    monkeypatch.setattr(models, "_create_llm", lambda **k: _Model())
    memory.maybe_generate_session_title(early=False)
    with open(os.path.join(str(memory.memory_dir()), "index.json"), encoding="utf-8") as f:
        return sid, {e["id"]: e["title"] for e in json.load(f)}


def test_auto_title_does_not_overwrite_a_rename(sess, monkeypatch):
    """标题模型还没回来，用户已经自己改了名：以用户的为准。"""
    sid, index = _titled_session(sess, monkeypatch, lambda s: memory.rename_session(s, "我起的名字"))
    assert index[sid] == sess.current_session_title == "我起的名字"


def test_auto_title_does_not_revive_a_deleted_session(sess, monkeypatch):
    """标题模型还没回来，会话被删了：不给它插回一条点不开的索引。"""
    sid, index = _titled_session(sess, monkeypatch, memory.delete_session)
    assert sid not in index


def test_auto_title_still_written_normally(sess, monkeypatch):
    sid, index = _titled_session(sess, monkeypatch, lambda s: None)
    assert index[sid] == sess.current_session_title == "登录重试退避"


# ── R3：回退不清输入队列 ─────────────────────────────────────────────────

def test_rewind_keeps_unsent_queued_messages(sess, isolated_memory):
    """排着队、还没发出去的消息是用户写的，回退 / 编辑重发不能把它们一起清掉（内存和磁盘）。"""
    sess.chat_history += [AIMessage(content="答一"), HumanMessage(content="问二"), AIMessage(content="答二")]
    input_queue.enqueue(sess.input_queue, input_queue.new_queue_item("还没发出去的", []))
    input_queue.set_paused(sess.input_queue, True, "上一轮未正常完成")
    memory.save_session(session=sess)
    memory.rewind_session(sess, 3)
    assert [i["text"] for i in sess.input_queue["items"]] == ["还没发出去的"]
    assert sess.input_queue["paused"], "暂停状态也留着，不会自己发出去"
    on_disk = json.loads((isolated_memory / f"{sess.current_session_id}.json").read_text(encoding="utf-8"))
    assert len(on_disk["progress"]["input_queue"]["items"]) == 1
    # 开新对话仍然不继承
    memory.reset_history(session=sess)
    assert sess.input_queue["items"] == []
