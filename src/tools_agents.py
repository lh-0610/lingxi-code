"""并行子 Agent：spawn_agents（可后台运行）、agent_status、message_agent、stop_agent。
调度逻辑在 subagent.py。

从 tools.py 按领域拆出（2026-12-14）；tools.py 现在只做注册表，并转出这里的名字。
"""
import os
from langchain_core.tools import tool

from .tools_common import _no_ui_refusal
from . import state


@tool(parse_docstring=True)
def spawn_agents(tasks: list[str], wait: bool = True, agent: str = "") -> str:
    """把几个相互独立、改不同文件的子任务派给并行子 Agent，各自在隔离的 worktree 里改，完成的自动合并回项目。有依赖或会改同一文件的任务别用，按计划顺序做。

    Args:
        tasks: 子任务列表，每条写清楚要做什么、改哪些文件、怎么算做完。
        wait: True（默认）等全部跑完再返回汇总；False 派出就返回编号（a1、a2…），你接着做别的，之后用 agent_status 收回结果、message_agent 补充要求、stop_agent 停掉。这一轮结束前要收回。
        agent: 让哪个专门的子 Agent 去做（系统提示「专门的子 Agent」里的名字），这几个任务都归它；一般留空。
    """
    from . import session as _session
    cur = _session.current_session()
    if getattr(cur, "is_subagent", False):
        return "子 Agent 不能再派生子 Agent。"
    if getattr(cur, "worktree", None):
        return ("隔离模式下暂不支持并行子 Agent：子 Agent 基于主项目 HEAD 改动并合并回主项目，"
                "会绕过当前隔离。请先退出隔离模式，或顺序执行这些子任务。")
    if not isinstance(tasks, list) or not [t for t in tasks if str(t).strip()]:
        return "请提供非空 tasks 列表，每项是一个独立子任务。"

    project_root = _session.current_project() or getattr(state, "current_project", None)
    if not project_root or not os.path.isdir(project_root):
        return "无法确定主项目根目录，不能派生并行子 Agent。"

    who = None
    if agent.strip():
        from . import agent_defs
        from .tools import get_tool_map
        try:
            who = agent_defs.find(agent)
        except ValueError as e:
            return str(e)
        if not who.allowed(get_tool_map()):
            return f"「{who.name}」的定义里写的工具这里一个都没有，派不出去。"

    # 先问用户：子 Agent 改文件、跑命令都不再逐条确认，做完改动直接合并回项目。以前派之前
    # 也不问，"手动"模式下模型派个子 Agent 就绕开了全部确认。只有"跳过权限确认"模式放行
    # （判定在 control/cards.py 的 confirm_command，按危险操作对待、不给"记住"）。
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        refusal = _no_ui_refusal("派出子 Agent")
        if refusal:
            return refusal
    else:
        from .permission_modes import KIND_SPAWN, SPAWN_AGENTS_PREFIX
        listed = "\n".join(f"{i}. {str(t).strip()}" for i, t in enumerate(tasks, 1) if str(t).strip())
        allowed, feedback = ui.confirm_command(
            f"{SPAWN_AGENTS_PREFIX}（{len([t for t in tasks if str(t).strip()])} 个）：\n{listed}\n\n"
            + (f"都按子 Agent「{who.name}」（{who.where}）的定义来做。\n" if who else "") +
            "它们会在各自的隔离区里改文件、执行命令，不再逐条问你；做完后改动会自动合并回项目。",
            kind=KIND_SPAWN)
        if not allowed:
            msg = "已拒绝：用户不允许派出并行子 Agent。"
            if feedback:
                msg += f"\n用户补充说明：{feedback}"
            return msg

    from . import subagent
    results = subagent.spawn(tasks, project_root, ui, wait=bool(wait), who=who)
    if not wait:
        lines = ["已在后台派出子 Agent："]
        for r in results:
            lines.append(f"- {r.get('agent_id', '?')}：{r.get('status')}　{r.get('task', '')}"
                         + (f"（{r['reason']}）" if r.get("reason") else ""))
        lines.append("用 agent_status(wait_seconds=...) 等它们跑完并收回结果；这一轮结束前要收回。")
        return "\n".join(lines)
    return "并行子 Agent 汇总：" + "".join(_format_agent_result(r) for r in results)


def _format_agent_result(r: dict) -> str:
    """一个收回的子 Agent：编号、合并情况、改了哪些文件、它的总结；没合并的说能不能续跑。"""
    files = ", ".join(r.get("files_changed") or []) or "无"
    text = (f"\n\n[{r.get('agent_id', '?')}] 状态={r.get('status', '?')} merge={r.get('merge', '?')}\n"
            f"任务：{r.get('task', '')}\n"
            f"文件：{files}\n"
            f"摘要：{r.get('summary', '') or '（无）'}\n"
            f"详情：{r.get('detail', '') or '（无）'}")
    if r.get("resumable"):
        text += f"\n没有合并，隔离区还在：可以用 message_agent 让 {r.get('agent_id')} 带着原来的上下文接着做。"
    return text


def _agent_parent():
    """子 Agent 管理工具的调用方：子 Agent 自己不能管别的子 Agent。"""
    from . import session as _session
    cur = _session.current_session()
    if getattr(cur, "is_subagent", False):
        return None, "子 Agent 不能管理子 Agent。"
    return cur, ""


@tool(parse_docstring=True)
def agent_status(agent_ids: list[str] | None = None, wait_seconds: int = 0) -> str:
    """查看后台子 Agent 的进度；跑完的在这里收回结果，完成的合并回项目。

    Args:
        agent_ids: 要看的编号（如 ["a1"]），不给就是全部。
        wait_seconds: 最多等多少秒让它们跑完（0 = 只看一眼，最多 300）。
    """
    parent, refusal = _agent_parent()
    if refusal:
        return refusal
    from . import subagent
    try:
        wait = max(0, min(int(wait_seconds or 0), 300))
    except (TypeError, ValueError):
        wait = 0
    items = subagent.status(parent, agent_ids or None, wait)
    if not items:
        return "这个会话没有派出过子 Agent。"
    parts = []
    for item in items:
        st = item.get("status")
        if st in ("running", "queued"):
            left = item.get("seconds_left")
            parts.append(
                f"\n\n[{item['agent_id']}] {'运行中' if st == 'running' else '排队等名额'}："
                f"{item.get('task', '')}\n已跑 {item.get('rounds', 0)} 轮"
                + (f"，最近调用 {item['last_tool']}" if item.get("last_tool") else "")
                + (f"，离时限还有 {left} 秒" if isinstance(left, int) else "")
                + (f"，还有 {item['inbox']} 条消息没收到" if item.get("inbox") else ""))
        elif st == "collected":
            how = ("已合并回项目" if item.get("merged") else
                   "没合并，可以用 message_agent 续跑" if item.get("resumable") else "没合并")
            parts.append(f"\n\n[{item['agent_id']}] 之前已收回，{how}。")
        elif st == "unknown":
            parts.append(f"\n\n[{item['agent_id']}] 没有这个编号。")
        else:
            parts.append(_format_agent_result(item))
    return "子 Agent 状态：" + "".join(parts)


@tool(parse_docstring=True)
def message_agent(agent_id: str, message: str) -> str:
    """给子 Agent 发消息：在跑的下一步就收到；已结束、没合并的带着原来的上下文在原隔离区里接着做（后台运行）。

    Args:
        agent_id: 子 Agent 编号，如 "a1"。
        message: 要它做什么、改什么，写清楚。
    """
    parent, refusal = _agent_parent()
    if refusal:
        return refusal
    from . import subagent
    return subagent.send(parent, str(agent_id or "").strip(), message)


@tool(parse_docstring=True)
def stop_agent(agent_id: str) -> str:
    """停掉一个在跑的子 Agent，改动不合并、隔离区保留，之后还能用 message_agent 让它接着做。

    Args:
        agent_id: 子 Agent 编号，如 "a1"。
    """
    parent, refusal = _agent_parent()
    if refusal:
        return refusal
    from . import subagent
    return subagent.stop(parent, str(agent_id or "").strip())
