"""派出去的子 Agent 现在各在干什么：给「后台」那一页看（control/background_view.py），也从这里单独停一个。

explore 和 spawn_agents 开跑、跑完时各说一声；这里只记着，不管怎么跑。样子和后台命令的快照一样（background.get_snapshot），
那一页不用另画一套。跑完的把过程留成文字、放掉会话：不然每派一个就多占一份完整历史。
"""
import itertools
import threading
import time
from collections import OrderedDict
from datetime import datetime

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from .paths import logger

KEEP, MOST_CHARS = 40, 120_000
_lock = threading.Lock()
_all = OrderedDict()                     # 编号 → _One，先派的在前
_n = itertools.count(1)
_ENDS = {"completed": "跑完了", "unverified": "跑完了，没核对过", "cancelled": "停下了", "limit_reached": "到上限停下了"}


class _One:
    def __init__(self, sess, label, task, parent):
        self.id, self.sess, self.label, self.task = f"agent-{next(_n)}", sess, label, " ".join(str(task).split())
        self.owner, self.parent_id, self.project = parent.background_owner_id, parent.current_session_id or parent.key or "", parent.project
        self.cwd, self.model = sess.worktree or "", sess.current_model_index
        self.at, self.began, self.ended = time.time(), None, None
        self.end, self.said, self.asked_to_stop = "", "", False


def started(sess, label, task, parent) -> str:
    """派出去了（可能还在排队）。返回编号。"""
    one = _One(sess, label, task, parent)
    with _lock:
        _all[one.id] = one
        for key in [k for k, o in _all.items() if o.ended is not None][:max(0, len(_all) - KEEP)]:
            del _all[key]
    return one.id


def running(agent_id) -> None:
    """排到了，真开跑了。"""
    if one := _all.get(agent_id):
        one.began = time.time()


def finished(agent_id, result) -> None:
    one = _all.get(agent_id)
    if one is None or one.ended is not None:
        return
    status, reason = getattr(result, "status", "failed"), " ".join(str(getattr(result, "reason", "") or "").split())[:200]
    one.end = _ENDS.get(status, "没跑成") + (f"：{reason}" if reason and status != "completed" else "")
    try:
        one.said = _written(one.sess)
    except Exception:                                    # 写不出来也算跑完了，不能一直「在跑」
        logger.exception("子 Agent 的过程没能写成文字")
        one.said = "（过程没能写出来）\n"
    one.ended, one.sess = time.time(), None


def stop(agent_id) -> bool:
    """请它停。返回它是不是还在跑：手上这一步做完才停得下来。"""
    one = _all.get(agent_id)
    sess = one.sess if one else None
    if sess is None:
        return False
    one.asked_to_stop = sess.stop_flag = True
    return True


def transcript(agent_id) -> str:
    """它一路做了什么，只往后加（那一页只发新增的那截）。"""
    one = _all.get(agent_id)
    sess = one.sess if one else None                     # 只取一次：正看着的时候它可能跑完，把会话放掉
    return _written(sess) if sess is not None else one.said if one else ""


def _written(sess) -> str:
    from .streaming import describe_tool_call
    out, size = [], 0
    for m in list(sess.chat_history or [])[2:]:
        text = m.content if isinstance(m.content, str) else "\n".join(str(p.get("text", "")) for p in m.content or [] if isinstance(p, dict))
        if isinstance(m, AIMessage):
            lines = [text.strip()[:4000]] if text.strip() else []
            for c in getattr(m, "tool_calls", None) or []:
                name, detail = describe_tool_call(c.get("name"), c.get("args") or {})[:2]
                lines.append(f"→ {name} {' '.join(str(detail).split())[:200]}".rstrip())
        elif isinstance(m, ToolMessage):
            lines = [f"   {' '.join(text.split())[:200]}"]
        else:
            lines = [f"[{'收到' if isinstance(m, HumanMessage) else '系统'}] {' '.join(text.split())[:400]}"]
        for line in lines:
            size += len(line) + 1
            if size > MOST_CHARS:
                return "".join(out) + "……（后面的太长，没有列出来）\n"
            out.append(line + "\n")
    return "".join(out)


def _doing(one, sess) -> str:
    if one.began is None:
        return "排队中"
    said = list(sess.chat_history or [])
    last = next((c for m in reversed(said) for c in reversed(getattr(m, "tool_calls", None) or [])), None)
    rounds = sum(isinstance(m, AIMessage) for m in said)
    return f"第 {rounds + 1} 轮" + (f" · {last.get('name')}" if last else "")


def snapshots(owner_id=None) -> list[dict]:
    with _lock:
        mine = [o for o in _all.values() if owner_id is None or o.owner == owner_id]
    out = []
    for o in mine:
        sess = o.sess
        alive = sess is not None
        out.append({
            "bg_id": o.id, "kind": "agent", "command": f"[{o.label}] {o.task}", "running": alive, "doing": _doing(o, sess) if alive else o.end, "end": o.end,
            "exit_code": None, "started_at": o.at, "started_iso": datetime.fromtimestamp(o.at).isoformat(timespec="seconds"), "elapsed_s": int((o.ended or time.time()) - (o.began or o.at)),
            "cwd": o.cwd, "project": o.project if isinstance(o.project, str) else "", "owner_id": o.owner, "session_id": o.parent_id, "is_subagent": False, "model": o.model,
            "stop_requested": o.asked_to_stop, "output_dropped_chars": 0})
    return out
