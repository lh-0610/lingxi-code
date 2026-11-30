"""Responses 流里的思考原文（responses_reasoning）：

DeepSeek 把思考原文按 response.reasoning_text.delta 流出来，langchain-openai 不认这个事件，
流式拼出来的思考块是空的；灵犀尾部又总有一条运行态提醒（user 消息），DeepSeek 这时只用我们
回传的思考 → 空块 = 模型看不到上一轮想过什么，每轮重想。这里按 DeepSeek 真实的事件序列
（2026-11-30 抓的）走 ChatOpenAI 真正的流式循环，确认思考原文拼进了块里、会被存下来回传、
界面能显示、token 估算按字数算。
"""
import contextlib

from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI
from openai._models import construct_type
from openai.types.responses import ResponseStreamEvent

from src import responses_reasoning


_RID = "r-1"
_REASONING_ID = "rs-1"
_PARTS = ["We need ", "17*23=391", ", -5=386."]


def _events(parts=_PARTS, *, with_text=True):
    """DeepSeek /responses 流的事件序列（字段照实抓的写，只去掉无关的）。"""
    full = "".join(parts)
    resp = {"id": _RID, "created_at": 0.0, "model": "deepseek-flash", "object": "response",
            "output": [], "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "status": "in_progress"}
    evs = [
        {"type": "response.created", "sequence_number": 0, "response": resp},
        {"type": "response.output_item.added", "sequence_number": 1, "output_index": 0,
         "item": {"id": _REASONING_ID, "type": "reasoning", "summary": [], "content": [],
                  "encrypted_content": f"{_RID}-0", "status": "in_progress"}},
        {"type": "response.content_part.added", "sequence_number": 2, "output_index": 0,
         "item_id": _REASONING_ID, "content_index": 0, "part": {"type": "reasoning_text", "text": ""}},
    ]
    seq = 3
    for p in parts:
        evs.append({"type": "response.reasoning_text.delta", "sequence_number": seq, "output_index": 0,
                    "item_id": _REASONING_ID, "content_index": 0, "delta": p})
        seq += 1
    evs += [
        {"type": "response.reasoning_text.done", "sequence_number": seq, "output_index": 0,
         "item_id": _REASONING_ID, "content_index": 0, "text": full},
        {"type": "response.output_item.done", "sequence_number": seq + 1, "output_index": 0,
         "item": {"id": _REASONING_ID, "type": "reasoning", "summary": [],
                  "content": [{"type": "reasoning_text", "text": full}],
                  "encrypted_content": f"{_RID}-0", "status": "completed"}},
    ]
    seq += 2
    if with_text:
        evs += [
            {"type": "response.output_item.added", "sequence_number": seq, "output_index": 1,
             "item": {"id": "m-1", "type": "message", "role": "assistant", "content": [],
                      "status": "in_progress"}},
            {"type": "response.content_part.added", "sequence_number": seq + 1, "output_index": 1,
             "item_id": "m-1", "content_index": 0,
             "part": {"type": "output_text", "text": "", "annotations": []}},
            {"type": "response.output_text.delta", "sequence_number": seq + 2, "output_index": 1,
             "item_id": "m-1", "content_index": 0, "delta": "386", "logprobs": []},
        ]
        seq += 3
    done = dict(resp, status="completed", output=[],
                usage={"input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
                       "input_tokens_details": {"cached_tokens": 0},
                       "output_tokens_details": {"reasoning_tokens": 15}})
    evs.append({"type": "response.completed", "sequence_number": seq, "response": done})
    # SDK 解析流用的就是 construct_type（不做严格校验），这里照样构造
    return [construct_type(type_=ResponseStreamEvent, value=e) for e in evs]


def _llm(monkeypatch, events):
    llm = ChatOpenAI(model="deepseek-flash", api_key="sk-test", base_url="http://127.0.0.1:9",
                     output_version="responses/v1")

    class _Responses:
        def create(self, **kw):
            return contextlib.nullcontext(iter(events))

    monkeypatch.setattr(llm.root_client, "responses", _Responses())
    return llm


def _gather(llm):
    g = None
    for ch in llm.stream([HumanMessage("17*23-5")]):
        g = ch if g is None else g + ch
    return g


def _reasoning_blocks(msg):
    return [b for b in msg.content if isinstance(b, dict) and b.get("type") == "reasoning"]


def test_streamed_reasoning_block_carries_the_full_thinking_text(monkeypatch):
    responses_reasoning.install()
    g = _gather(_llm(monkeypatch, _events()))
    blocks = _reasoning_blocks(g)
    assert len(blocks) == 1
    b = blocks[0]
    # 原文拼全了，形状和非流式拿到的一样；id / 加密引用照旧
    assert b["content"] == [{"type": "reasoning_text", "text": "".join(_PARTS), "index": 0}]
    assert b["id"] == _REASONING_ID and b["encrypted_content"] == f"{_RID}-0"
    # 正文不受影响
    from src.content_blocks import content_text
    assert content_text(g.content) == "386"


def test_saved_message_keeps_the_thinking_for_the_next_round(monkeypatch):
    """存进历史的消息（下一轮原样回传的就是它）带着思考原文。"""
    from src import memory
    responses_reasoning.install()
    g = _gather(_llm(monkeypatch, _events()))
    ai = memory._build_ai_message(g, "386", g.tool_calls)
    saved = memory._dict_to_msg(memory._msg_to_dict(ai))   # 落盘再读回
    [b] = _reasoning_blocks(saved)
    assert b["content"][0]["text"] == "".join(_PARTS)


def test_thinking_only_stream_also_gets_its_text(monkeypatch):
    """只有思考、后面直接工具调用 / 没正文的流，思考也拼得上。"""
    responses_reasoning.install()
    g = _gather(_llm(monkeypatch, _events(["a", "b"], with_text=False)))
    [b] = _reasoning_blocks(g)
    assert b["content"][0]["text"] == "ab"


def test_install_is_idempotent_and_survives_a_missing_function(monkeypatch):
    from langchain_openai.chat_models import base
    responses_reasoning.install()
    wrapped = base._convert_responses_chunk_to_generation_chunk
    responses_reasoning._installed = False
    assert responses_reasoning.install() is True
    assert base._convert_responses_chunk_to_generation_chunk is wrapped   # 没包两层

    # langchain 改了结构：装不上就返回 False，不抛
    monkeypatch.setattr(responses_reasoning, "_installed", False)
    monkeypatch.setattr(responses_reasoning, "_FN", "_no_such_function")
    assert responses_reasoning.install() is False


def test_block_thinking_reads_the_raw_text_when_there_is_no_summary():
    from src.content_blocks import block_thinking
    raw = {"type": "reasoning", "summary": [], "content": [{"type": "reasoning_text", "text": "原文"}]}
    assert block_thinking(raw) == "原文"
    # 有摘要时仍取摘要（OpenAI 给的是摘要）
    both = dict(raw, summary=[{"type": "summary_text", "text": "摘要"}])
    assert block_thinking(both) == "摘要"
    assert block_thinking({"type": "reasoning", "summary": [], "content": []}) == ""


def test_token_estimate_counts_the_carried_thinking():
    """回传的思考服务端照算输入：估算按字数，不是一块 200。"""
    from src.streaming import _estimate_tokens
    long_text = "这一步先把各科目余额算出来再比对。" * 400
    msg = AIMessage(content=[{"type": "reasoning", "summary": [],
                              "content": [{"type": "reasoning_text", "text": long_text}]}])
    empty = AIMessage(content=[{"type": "reasoning", "summary": [], "content": []}])
    assert _estimate_tokens([msg]) > 2000
    assert _estimate_tokens([empty]) == 200


def test_wrapper_leaves_events_alone_that_langchain_already_handles_or_that_belong_elsewhere():
    """只补 langchain 丢掉的那一种；langchain 自己处理了（以后版本认了这个事件）就不再补一份，
    增量不属于正在流的那一项也不补（落到别的块上会把思考拼进正文）。"""
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk
    delta = [e for e in _events(["x"]) if e.type == "response.reasoning_text.delta"][0]

    handled = ChatGenerationChunk(message=AIMessageChunk(content="langchain 自己的"))
    conv = responses_reasoning._wrap(lambda ch, i, o, s, *a, **k: (i, o, s, handled))
    assert conv(delta, 0, 0, 0)[3] is handled

    conv = responses_reasoning._wrap(lambda ch, i, o, s, *a, **k: (i, o, s, None))
    assert conv(delta, 0, 1, 0)[3] is None            # 正在流的是第 1 项，增量说是第 0 项
    out = conv(delta, 2, 0, 0)
    assert out[3].message.content == [{"type": "reasoning", "index": 2,
                                       "content": [{"type": "reasoning_text", "text": "x", "index": 0}]}]
