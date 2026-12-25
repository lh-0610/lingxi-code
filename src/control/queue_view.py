"""排队面板上画什么：头上写什么、每条在什么状态、能点哪些按钮。"""

from .. import input_queue
from ..limits import QUEUE_EXCERPT_CHARS
from .message_text import split_quotes

_STATE_LABELS = {
    input_queue.QUEUED: "待处理",
    input_queue.HELD: "已暂停",
    input_queue.DISPATCHING: "等待上一轮结束",
    input_queue.ADMITTED: "运行中",
    input_queue.DONE: "已完成",
    input_queue.NEEDS_CHECK: "待核对",
}
_STATE_COLORS = {   # 主题色键名；网页按当前主题取值
    input_queue.QUEUED: "mv_indigo",
    input_queue.HELD: "mv_orange",
    input_queue.DISPATCHING: "mv_muted",
    input_queue.ADMITTED: "mv_ok",
    input_queue.DONE: "mv_muted",
    input_queue.NEEDS_CHECK: "mv_bad",
}
# 每种状态能做什么：(动作, 按钮文字, 是不是主要动作, 悬停说明)
_ACTIONS = {
    input_queue.QUEUED: (("process_now", "立即发送", True, "停下当前这一轮，马上发这一条"),
                         ("edit", "编辑", False, ""), ("delete", "删除", False, "")),
    input_queue.HELD: (("retry", "重试", True, ""), ("delete", "删除", False, "")),
    input_queue.NEEDS_CHECK: (("retry", "重新入队", True, ""), ("discard", "丢弃", False, "")),
}


def split_text(text, n_img):
    """一条排队消息分成（引用, 正文摘录）；各段自己的回复接在正文前面。都没有时正文写「仅附件」。"""
    quotes, body = split_quotes(text or "")
    body = input_queue.excerpt(" · ".join([q.reply for q in quotes if q.reply] + [body] * bool(body)), QUEUE_EXCERPT_CHARS)
    if not quotes and not body:
        body = "（仅附件）"
    if n_img:
        body = (body + f"　图片 ×{n_img}").strip()
    return quotes, body


def describe(queue) -> dict | None:
    """面板上画什么：头上写什么、每条在什么状态、能点哪些按钮。
    没有条目返回 None（面板藏起来）。"""
    items = (queue or {}).get("items") or []
    if not items:
        return None
    paused = bool(queue.get("paused"))
    pending = sum(1 for it in items if it.get("state") in (input_queue.QUEUED, input_queue.HELD))
    if paused:
        title, state = "已暂停", queue.get("pause_reason") or "排队的内容不会自动发出"
    else:
        title = f"排队 {pending} 条" if pending else "输入队列"
        state = "这一轮结束后按顺序发送" if pending else ""

    def row(it):
        st = it.get("state") or input_queue.QUEUED
        # 待发的不标状态（编号就是顺序）；其余状态如实标出
        label, tone = ("", "") if st == input_queue.QUEUED else (
            _STATE_LABELS.get(st, st), _STATE_COLORS.get(st, "mv_muted"))
        if st == input_queue.DONE:
            status = it.get("outcome_status") or ""
            result = "已发送" if status == "completed" else f"已发送，结果：{status}"
        else:
            result = ""
        return {"id": it["queue_item_id"], "text": it.get("text") or "", "images": len(it.get("images") or []),
                "label": label, "tone": tone, "result": result, "actions": _ACTIONS.get(st, ()),
                "note": it.get("hold_reason") or it.get("error") or ""}
    done = [it for it in items if it.get("state") == input_queue.DONE]
    return {"paused": paused, "title": title, "state": state,
            "rows": [row(it) for it in items if it.get("state") != input_queue.DONE], "done": [row(it) for it in done]}
