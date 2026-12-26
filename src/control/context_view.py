"""/context：这次对话的上下文被什么占着。

底栏那行「上下文 12K/200K」只有一个总数。对话长了想知道是谁占的——系统提示、工具说明、读过的文件、贴的图——好决定要不要
/compact、要不要开新对话，就打 /context。

数字是估的（`streaming._estimate_tokens`，和决定什么时候回收用的是同一把尺），按**现在真正要发给模型的那一份**算：压缩过的，
前面那段已经换成摘要；以前折过的大工具结果还折着（`_as_sent`，和发送前走的是同样几步）。按完整的对话记录算的话，压缩完
还是原来那么大，接着劝人「快满了，打 /compact」。服务商报的真实数字在底栏。只读，不动对话。
"""
from __future__ import annotations

from .message_text import strip_leading_emoji
from .usage_text import _short, _short_window, context_window_of

BIGGEST = 3              # 工具结果里点名最大的几个


def _is_internal(msg) -> bool:
    return (getattr(msg, "additional_kwargs", None) or {}).get("lingxi_internal") is True


def _images(msg) -> int:
    content = getattr(msg, "content", None)
    return sum(1 for b in content if isinstance(b, dict) and b.get("type") in ("image", "image_url")) if isinstance(content, list) else 0


def _called(history) -> dict:
    """tool_call_id → 「显示名 第一个参数」：说得出哪个工具结果最大。"""
    from ..tools import TOOL_DISPLAY_NAMES
    out = {}
    for msg in history:
        for call in getattr(msg, "tool_calls", None) or []:
            if isinstance(call, dict) and call.get("id"):
                name = strip_leading_emoji(TOOL_DISPLAY_NAMES.get(call.get("name"), call.get("name") or "工具")).strip()
                args = call.get("args") if isinstance(call.get("args"), dict) else {}
                first = next((" ".join(str(v).split()) for v in args.values() if isinstance(v, (str, int, float)) and str(v).strip()), "")
                out[call["id"]] = f"{name} {first[:40]}".strip()
    return out


def _as_sent(sess, history) -> dict:
    """现在真正要发的那一份，和算它时顺带知道的几样：
    sent 要发的消息；compacted 是不是压缩过；folded 还在发的里面折着几条工具结果；line 涨过多少会再折一批（只算消息，算不出是 0）；
    more 现在就发的话还会再折几条；could 不设「攒够一批再折」那道槛的话折得动几条；tools / count 工具说明占多少、有几个工具。

    发送那几步读的是「这条线程现在绑着的会话」的摘要、折过的名单、模型和工具表：先把线程绑到 sess 上再算，算完放回去——
    不然前台是另一个会话时，算出来的是那一个的。工具说明也在这里面算：知识库会话只带一个工具，和普通会话差两万多。"""
    from .. import session as _session
    from .. import state, streaming
    out = {"sent": list(history), "compacted": False, "folded": 0, "line": 0, "more": 0, "could": 0, "tools": 0, "count": 0}
    before = _session.get_bound()
    _session.bind_thread(sess)
    try:
        out["tools"] = streaming._tools_overhead_tokens()
        try:
            out["count"] = len(streaming._bound_tools())
        except Exception:
            pass
        budget = streaming._current_history_budget()
        covered = streaming._summary_in_use(history, budget)
        unfolded = streaming._with_summary(history, covered) if covered else list(history)
        going = {getattr(m, "tool_call_id", None) for m in unfolded}
        folded = [i for i in (getattr(state, "evicted_tool_results", None) or []) if i in going]      # 被摘要盖住的那些不再发，不算
        sent = streaming._trim_tool_results(unfolded, list(folded), high=float("inf"), low=0)[0] if folded else unfolded
        high, low = streaming._trim_watermarks(budget)
        # 过了线不等于折得动：占地方的是用户贴的字、最近几条结果时一条都折不了。拿一份副本照发送时的办法试一遍，折得动才说会折
        more = streaming._trim_tool_results(unfolded, list(folded), high=high, low=low, hard_limit=budget)[1]
        # 一条没折也分两种：真没有能折的；有，可折出来的不到两条水位线间距的一半，发送时先攒着（hard_limit=0 就是不设这道槛）
        could = more or streaming._trim_tool_results(unfolded, list(folded), high=high, low=low, hard_limit=0)[1]
        out.update(sent=list(sent), compacted=bool(covered), folded=len(folded), line=int(high), more=int(more), could=int(could))
    except Exception:                                    # 算不出来就按完整的记录给，总比报错强
        pass
    finally:
        _session.restore_bound(before)
    return out


def breakdown(sess) -> dict:
    """各部分估了多少 token。parts：[(叫什么, token, 几条)]，从大到小；biggest：[(哪个工具结果, token)]。"""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

    from .. import streaming
    whole = list(getattr(sess, "chat_history", None) or [])
    seen = _as_sent(sess, whole)
    history, compacted, folded, line, tools, count = (seen[k] for k in ("sent", "compacted", "folded", "line", "tools", "count"))
    est = lambda msgs: streaming._estimate_tokens(msgs)                                                                    # noqa: E731
    lead = history[:1] if history and isinstance(history[0], SystemMessage) else []
    rest = history[len(lead):]
    mine = [m for m in rest if isinstance(m, HumanMessage) and not _is_internal(m)]
    said = [m for m in rest if isinstance(m, AIMessage)]
    results = [m for m in rest if isinstance(m, ToolMessage)]
    known = {id(m) for m in mine}
    other = [m for m in rest if id(m) not in known and not isinstance(m, (AIMessage, ToolMessage))]
    pictures = sum(_images(m) for m in rest)
    names = _called(whole)
    each = sorted(((est([m]) - 1000 * _images(m), names.get(getattr(m, "tool_call_id", ""), "工具结果")) for m in results), reverse=True)
    parts = [("系统提示（含项目说明、记忆、手册目录）", est(lead), 0), (f"工具说明（{count} 个工具）" if count else "工具说明", tools, 0),
             ("你说的", est(mine) - 1000 * sum(_images(m) for m in mine), len(mine)), ("灵犀说的（含思考和调用工具的参数）", est(said), len(said)),
             ("工具结果", sum(t for t, _name in each), len(results)), ("图片", 1000 * pictures, pictures),
             ("摘要和内部提示", est(other) - 1000 * sum(_images(m) for m in other), len(other))]
    parts = [(what, max(0, int(n)), many) for what, n, many in parts]
    total = sum(n for _what, n, _many in parts)
    return {"total": total, "window": context_window_of(sess), "line": line + tools if line else 0, "more": seen["more"], "could": seen["could"], "compacted": compacted, "folded": folded,
            "record": tools + est(whole) if compacted or folded else total,      # 完整的对话记录有多大（没压、没折过时就是 total）
            "parts": [p for p in sorted(parts, key=lambda p: -p[1]) if p[1] or p[2]], "biggest": [(name, n) for n, name in each[:BIGGEST] if n > 0]}


def text(sess) -> str:
    """给用户看的那一段。"""
    b = breakdown(sess)
    total, window = b["total"], b["window"]
    head = f"上下文（估算）：现在发给模型的约 {_short(total)}"
    if window:
        head += f"，是模型窗口 {_short_window(window)} 的 {max(1, round(total * 100 / window)) if total else 0}%"
    if b["line"] and total > b["line"] and b["more"]:    # 已经过线了：这个数不会原样发出去，下一次发送前就会再折
        head += f"；已经超过约 {_short(b['line'])} 的回收线，下一次发送前会再把 {b['more']} 条较早的大工具结果折成一行"
    elif b["line"] and total > b["line"] and b["could"]:   # 有能折的，只是太少：折不动多少还要重建一次缓存，发送时先攒着
        head += f"；已经超过约 {_short(b['line'])} 的回收线，能折的较早的大工具结果只有 {b['could']} 条，攒多一些才折，这一次先不折"
    elif b["line"] and total > b["line"]:                # 过了线，可没有折得动的（占地方的是你说的话、最近几条结果）：别说会折
        head += f"；已经超过约 {_short(b['line'])} 的回收线，可是没有能再折的较早的大工具结果了"
    elif b["line"]:
        head += f"；涨过约 {_short(b['line'])} 会自动把较早的大工具结果折成一行"
    lines = [head + "。"]
    if b["compacted"] or b["folded"]:
        done = [w for w in ("前面那段已经换成了摘要" if b["compacted"] else "", f"{b['folded']} 条较早的大工具结果折成了一行" if b["folded"] else "") if w]
        lines.append(f"（完整的对话记录约 {_short(b['record'])}：{'，'.join(done)}，所以发出去的小得多。界面上的记录没有变。）")
    width = max((len(what) for what, _n, _many in b["parts"]), default=0)
    for what, n, many in b["parts"]:
        lines.append(f"  {what}{'　' * (width - len(what))}　{_short(n):>7}" + (f"（{many} {'张' if what == '图片' else '条'}）" if many else ""))
        if what == "工具结果" and b["biggest"]:
            lines.append("    最大的：" + "；".join(f"{name} {_short(n)}" for name, n in b["biggest"]))
    most = b["parts"][0][0] if b["parts"] else ""
    if window and total > window * 0.8:
        lines.append("快满了：已经压缩过一次，开一个新对话更好。" if b["compacted"] else "快满了：打 /compact 把早先的对话换成摘要，或者开一个新对话。")
    elif total and most == "工具结果" and b["parts"][0][1] > total / 2 and not b["compacted"]:
        lines.append("占得最多的是工具结果（读过的文件、命令输出）。对话还要接着做很久的话，可以 /compact。")
    lines.append("数字是估的，按现在真正要发的那一份算。服务商报的真实数字在底栏。")
    return "\n".join(lines)
