"""调试面板写什么：列表里的一行、选中那次调用的详情。数据是 debug_log 记下来的，全是模型、工具、网页来的字，只当文字给。不碰 Qt。"""
import json

from ..content_blocks import block_text, block_thinking, is_text_block, is_think_block
from ..debug_log import record_summary
from ..limits import DEBUG_MESSAGE_PREVIEW_CHARS, DEBUG_RESPONSE_PREVIEW_CHARS, DEBUG_SYSTEM_PROMPT_PREVIEW_CHARS

COLOR = {"user": "mv_indigo", "assistant": "mv_orange", "system": "mv_muted", "tool": "mv_ok"}


def row(record) -> dict:
    return {"key": record["id"], "text": record_summary(record), "bad": bool(record.get("error"))}


def _cut(text, limit) -> str:
    text = str(text or "")
    return text[:limit] + ("..." if len(text) > limit else "")


def _call(call, limit) -> str:
    return f"{call.get('name', '')}({json.dumps(call.get('args', {}), ensure_ascii=False, default=str)[:limit]})"


def _content(content) -> str:
    if not isinstance(content, list):
        return _cut(content, DEBUG_MESSAGE_PREVIEW_CHARS)
    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if is_text_block(block):
            parts.append(f"text: {block_text(block)[:300]}")
        elif is_think_block(block):
            parts.append(f"thinking: {block_thinking(block)[:200]}")
        else:
            parts.append(f"[{block.get('type', '?')}]")
    return "\n".join(parts)


def _count(usage, key) -> str:
    """没上报的写「未知」，不写 0。"""
    return str(usage[key]) if isinstance(usage.get(key), int) else "未知"


def detail(record) -> dict:
    asked, got = record.get("request") or {}, record.get("response") or {}
    usage, messages, tools = got.get("usage") or {}, asked.get("messages") or [], asked.get("tools") or []
    text, thinking = str(got.get("text") or ""), str(got.get("thinking") or "")
    return {
        "key": record["id"], "bad": bool(record.get("error")), "error": str(record.get("error") or ""),
        "facts": [
            ("模型", f"{record.get('model', '')} ({record.get('provider', '')})"), ("端点", str(record.get("endpoint") or "（未识别）")),
            ("耗时", f"{record.get('elapsed_ms', 0)} ms"),
            ("Usage", f"input {_count(usage, 'input')} · output {_count(usage, 'output')} · 总 {_count(usage, 'total')}")],
        "asked": f"请求（{len(messages)} 条 messages · {len(tools)} 个工具）",
        "system_note": f"system prompt（前 {DEBUG_SYSTEM_PROMPT_PREVIEW_CHARS} 字）", "system": _cut(asked.get("system_prompt"), DEBUG_SYSTEM_PROMPT_PREVIEW_CHARS),
        "messages": [{
            "head": f"[{i}] {m.get('role', '?')}", "color": COLOR.get(m.get("role"), "mv_text"), "text": _content(m.get("content", "")),
            "calls": ", ".join(_call(c, 120) for c in m.get("tool_calls") or [])} for i, m in enumerate(messages)],
        "tools": ", ".join(map(str, tools)), "tools_note": f"tools enabled ({len(tools)})",
        "text_note": f"text（{len(text)} 字）", "text": _cut(text, DEBUG_RESPONSE_PREVIEW_CHARS),
        "thinking_note": f"thinking / reasoning（{len(thinking)} 字）" if thinking else "", "thinking": _cut(thinking, DEBUG_RESPONSE_PREVIEW_CHARS),
        "calls": [_call(c, 300) for c in got.get("tool_calls") or []],
    }
