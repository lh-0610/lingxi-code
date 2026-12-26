"""Parallel writable sub-agents backed by per-agent git worktrees."""
import threading
import time
from dataclasses import dataclass, field

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from . import agent_watch, session as _session, worktree
from .paths import logger
from .roles import get_system_prompt
from .agent_result import AgentResult
from .verification import mark_dirty

_MAX_CONCURRENT = 4
_TIMEOUT_SECONDS = 300
_STUCK_GRACE = 15        # 时限到了请求停止后再等多久；还不结束（卡在工具里不理停止）就按超时收回


def _run_agent_loop(ui):
    from . import agent
    return agent.agent_loop(ui)


def _run_child(r: "_ChildRun", parent_sess) -> AgentResult:
    """子 Agent 的一次完整运行：开始时的钩子补进任务 → 跑 → 结束前的钩子要求接着做就再跑（封顶 2 次）。"""
    from . import hooks, task_state
    try:
        extra, halt = hooks.subagent_start(r.child_id, r.task)
    except Exception as e:
        logger.warning(f"子 Agent 开始时的钩子没跑完（已忽略）: {e}")
        extra, halt = "", None
    if halt:
        # continue:false：子 Agent 不开跑
        r.session.hook_stop = halt
        return AgentResult("cancelled", hooks.stop_text(halt))
    if extra and r.session.chat_history and isinstance(r.session.chat_history[-1], HumanMessage):
        task_msg = r.session.chat_history[-1]
        task_msg.content = f"{task_msg.content}\n\n[子 Agent 开始时的钩子补充]\n{extra}"
    result = _run_agent_loop(r.ui)
    for n in range(hooks.FINISH_MAX_HANDBACKS + 1):
        if parent_sess.stop_flag or r.session.stop_flag:
            break
        try:
            detail, halt = hooks.subagent_stop(r.child_id, n, _last_ai_text(r.session))
        except Exception as e:
            logger.warning(f"子 Agent 结束前的钩子没跑完（按放行处理）: {e}")
            detail, halt = "", None
        if halt:
            # continue:false（优先于要求接着做）：子 Agent 到此结束，终态 cancelled，改动不合并回项目
            r.session.hook_stop = halt
            return AgentResult("cancelled", hooks.stop_text(halt))
        if not detail:
            break
        r.session.chat_history.append(task_state.tag_internal_message(HumanMessage(content=(
            "[子 Agent 结束前的钩子要求接着做]\n" + detail
            + f"\n\n请按上面的要求接着做（第 {n + 1} / {hooks.FINISH_MAX_HANDBACKS} 次交回）。"
              "确实做不了的话，说明原因后再结束。")), kind="hook"))
        result = _run_agent_loop(r.ui)
    return result


class HeadlessUI:
    """Minimal UI surface used by agent_loop/streaming/tools in worker threads."""

    def __init__(self, *, parent_ui=None, label: str = ""):
        self.parent_ui = parent_ui
        self.label = label
        self._lock = threading.Lock()
        self.buffer: list[tuple[str, str]] = []
        self.bridge = None

    def _append(self, text, tag: str) -> None:
        text = "" if text is None else str(text)
        with self._lock:
            self.buffer.append((tag, text))

    def text(self) -> str:
        with self._lock:
            return "".join(text for _tag, text in self.buffer)

    def show_message(self, text, tag: str = "ai_msg"):
        if tag == "tool_image":
            return              # 截图的本地路径是给主界面画缩略图的，不进子代理的文字记录
        self._append(text, tag)
        if self.parent_ui is not None and tag in {"tool_tag", "tool_result"}:
            try:
                prefix = f"[{self.label}] " if self.label else ""
                self.parent_ui.show_message(prefix + str(text), tag)
            except Exception:
                pass

    def render_final_markdown(self, markdown_text, speak: bool = True):
        self._append(markdown_text, "markdown")

    def show_retry(self, error_text):
        self._append(error_text, "retry")

    def show_token_usage(self, total_usage, round_usage=None):
        self._append(str(round_usage or total_usage or ""), "token_usage")

    def remove_thinking_indicator(self):
        self._append("", "remove_thinking_indicator")

    def update_thinking_indicator(self, text):
        self._append(text, "thinking_indicator")

    def show_plan(self, items):
        self._append(str(items), "plan")

    def confirm_command(self, command: str, kind: str = "command", tool: str = "") -> tuple[bool, str]:
        self._append(command, "confirm_command")
        return True, ""

    def confirm_edit(self, path: str, diff_text: str, op: str = "edit") -> tuple[bool, str]:
        self._append(f"{path}\n{diff_text}", "confirm_edit")
        return True, ""


@dataclass
class _ChildRun:
    task: str
    index: int
    session: _session.Session
    child_id: str
    ui: HeadlessUI
    agent_id: str = ""
    worktree_path: str | None = None
    thread: threading.Thread | None = None
    started: bool = False
    finished: bool = False
    timed_out: bool = False
    error: str = ""
    result: AgentResult | None = None
    files_changed: list[str] = field(default_factory=list)
    deadline: float = 0.0          # time.monotonic()；开跑时定，超了由监视线程请求停止
    collected: bool = False        # 结果交给主 Agent 了没有（交了才算收回）
    merged: bool = False           # 改动已合并回项目、隔离区已清掉：不能再续跑
    runs: int = 0                  # 跑过几次（派出 1 次 + 续跑次数）


def _last_ai_text(sess: _session.Session, fallback: str = "") -> str:
    for msg in reversed(sess.chat_history):
        if isinstance(msg, AIMessage):
            content = msg.content
            if isinstance(content, str):
                return content.strip()
            if isinstance(content, list):
                parts = []
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        parts.append(str(item.get("text", "")))
                    elif isinstance(item, str):
                        parts.append(item)
                return "\n".join(parts).strip()
    return fallback.strip()


# ══════════════════════════════════════════════════════════════
# 派出、后台运行、收回
# ══════════════════════════════════════════════════════════════

_SEMAPHORE = threading.Semaphore(_MAX_CONCURRENT)   # 整个进程同时最多跑这么多个子 Agent
_LOCK = threading.RLock()                            # 保护各父会话的 child_agents 注册表
_monitors: dict[int, threading.Thread] = {}          # 父会话 id → 监视线程（父停止 / 子超时）


def _registry(parent_sess) -> dict:
    reg = getattr(parent_sess, "child_agents", None)
    if reg is None:
        reg = {}
        parent_sess.child_agents = reg
    return reg


def _new_child(parent_sess, task: str, index: int, project_root: str, parent_ui, who=None) -> _ChildRun:
    """建子会话 + 隔离区，登记到父会话的注册表（还没开跑）。"""
    child = _session.Session()
    child.is_subagent = True
    child.agent_mode = "act"
    child.current_model_index = parent_sess.current_model_index
    # 用量并入父运行（账本里单独列 subagent 一行）：worktree 隔离的是文件，不是成本。
    child.parent_run_ledger = getattr(parent_sess, "run_ledger", None)
    # 继承思考档位（不是布尔的 开/关）：子代理和父会话保持同一强度
    child.reasoning_effort = parent_sess.reasoning_effort
    child.project = project_root
    if who is not None:                      # 按定义文件来的（agent_defs.py）：只在原本能用的里面收窄
        from . import agent_defs
        from .tools import get_tool_map
        if (model := agent_defs.model_index(who)) is not None:
            child.current_model_index = model
        child.agent_prompt = who.prompt()
        if who.tools is not None or who.denied:
            child.allowed_tools = set(who.allowed(get_tool_map()))
    _session.bind_thread(child)
    try:
        system_prompt = get_system_prompt()
    finally:
        _session.bind_thread(parent_sess)
    child.chat_history = [SystemMessage(content=system_prompt), HumanMessage(content=task)]
    _session.register(child)
    with _LOCK:
        reg = _registry(parent_sess)
        n = len(reg) + 1
        while f"a{n}" in reg:
            n += 1
        agent_id = f"a{n}"
        child_id = f"subagent-{int(time.time() * 1000)}-{n}"
        ui = HeadlessUI(parent_ui=parent_ui, label=f"子 Agent {agent_id}")
        run = _ChildRun(task=task, index=index, session=child, child_id=child_id, ui=ui,
                        agent_id=agent_id)
        reg[agent_id] = run
    wt_path = worktree.create(child, project_root, child_id)
    if not wt_path:
        run.error = "无法创建 worktree。"
        run.finished = True
    else:
        run.worktree_path = wt_path
    return run


def _start(run: _ChildRun, parent_sess) -> None:
    """开一个线程跑（或续跑）这个子 Agent。并发由进程级信号量封顶，排不上的先等着。"""
    from . import paths as _paths
    data_dir = getattr(_paths._data_ctx, "dir", None)  # 数据根是线程本地的，带进子线程
    run.started = False
    run.finished = False
    run.timed_out = False
    run.collected = False
    run.result = None
    run.runs += 1
    run.deadline = 0.0
    watched = agent_watch.started(run.session, f"子 Agent {run.agent_id}", run.task, parent_sess)

    def _runner(r=run):
        with _SEMAPHORE:
            r.started = True
            agent_watch.running(watched)
            r.deadline = time.monotonic() + _TIMEOUT_SECONDS
            if data_dir:
                _paths.set_data_dir(data_dir)
            _session.bind_thread(r.session)
            try:
                r.session.is_generating = True
                if parent_sess.stop_flag or r.session.stop_flag:
                    r.result = AgentResult("cancelled", "父任务或子任务已停止。")
                else:
                    r.result = _run_child(r, parent_sess)
            except Exception as e:
                r.result = AgentResult("failed", str(e))
                logger.error(f"子 Agent {r.agent_id} 失败: {e}", exc_info=True)
            finally:
                r.session.is_generating = False
                r.finished = True
                agent_watch.finished(watched, AgentResult("limit_reached", "超过时限") if r.timed_out else r.result)
                _session.unbind_thread()
                if data_dir:
                    _paths.set_data_dir(None)

    t = threading.Thread(target=_runner, name=f"subagent-{run.agent_id}", daemon=True)
    run.thread = t
    try:
        t.start()
    except RuntimeError as e:                            # 线程开不出来了
        run.thread, run.finished, run.error = None, True, f"没能开始：{e}"
        run.result = AgentResult("failed", run.error)
        agent_watch.finished(watched, run.result)
        return
    _ensure_monitor(parent_sess)


def _running(parent_sess) -> list[_ChildRun]:
    with _LOCK:
        return [r for r in _registry(parent_sess).values()
                if r.thread is not None and not r.finished]


def _ensure_monitor(parent_sess) -> None:
    """父任务停止 → 子 Agent 跟着停；子 Agent 超过时限 → 请求停止并记超时。没有在跑的就退出。"""
    key = id(parent_sess)
    with _LOCK:
        alive = _monitors.get(key)
        if alive is not None and alive.is_alive():
            return

        def _watch():
            while True:
                runs = _running(parent_sess)
                if not runs:
                    with _LOCK:
                        if _monitors.get(key) is threading.current_thread():
                            _monitors.pop(key, None)
                    return
                now = time.monotonic()
                for r in runs:
                    if getattr(parent_sess, "stop_flag", False):
                        r.session.stop_flag = True
                    elif r.started and r.deadline and now > r.deadline and not r.timed_out:
                        r.timed_out = True
                        r.session.stop_flag = True
                time.sleep(0.2)

        t = threading.Thread(target=_watch, name="subagent-monitor", daemon=True)
        _monitors[key] = t
        t.start()


def _wait(runs: list[_ChildRun], seconds: float) -> None:
    """最多等 seconds 秒，直到这些子 Agent 都结束。"""
    deadline = time.monotonic() + max(0.0, seconds)
    for run in runs:
        while run.thread is not None and run.thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            run.thread.join(min(0.2, remaining))


def _collect(parent_sess, run: _ChildRun) -> dict:
    """收回一个已结束的子 Agent：定终态；明确 completed 才合并回项目，其余保留隔离区可续跑。"""
    from . import hooks
    summary = _last_ai_text(run.session, run.ui.text())
    outcome = run.result
    if not isinstance(outcome, AgentResult):
        outcome = AgentResult("failed", f"子 Agent 未返回有效运行结果: {outcome!r}")
    if run.error:
        outcome = AgentResult("failed", run.error)
    if run.timed_out:
        outcome = AgentResult("limit_reached", f"超过 {_TIMEOUT_SECONDS}s，已请求停止。")
    elif getattr(run.session, "hook_stop", None):
        outcome = AgentResult("cancelled", hooks.stop_text(run.session.hook_stop))
    elif parent_sess.stop_flag or run.session.stop_flag:
        outcome = AgentResult("cancelled", "父任务或子任务已停止。")

    merge = "timeout" if run.timed_out else "skipped"
    detail = f"任务状态 {outcome.status}: {outcome.reason}"
    if run.worktree_path and run.finished:
        try:
            run.files_changed = worktree.changed_files(run.worktree_path)
        except Exception as e:
            run.error = f"读取 worktree 改动失败: {e}"
            detail += f"\n{run.error}"
    if (outcome.status == "completed" and not run.error
            and run.finished and run.worktree_path
            and not parent_sess.stop_flag and not run.session.stop_flag):
        try:
            ok, merge_detail = worktree.finish(run.session, apply_changes=True)
        except Exception as e:
            ok, merge_detail = False, f"git 合并失败: {e}"
        merge = "ok" if ok else "conflict"
        detail = merge_detail
        run.merged = ok
        # finish 可能已应用补丁，却在清理隔离区时失败；失败也不能沿用父任务的旧验证。
        for path in run.files_changed:
            mark_dirty(parent_sess.verification, path)
        if run.files_changed:
            parent_sess.verification["tests_run"] = False
            parent_sess.verification["tests_passed"] = None
            parent_sess.verification["tests_reason"] = ""
    if merge != "ok" and run.worktree_path:
        detail += f"\n保留 worktree: {run.worktree_path}"
    run.collected = True
    if not can_resume(run) and run.session.key:
        # 不会再跑了：从全局会话表里摘掉，不然每派一个就多留一份完整历史。能续跑的还要留着
        # （换模型、热更新按会话表逐个对）
        _session.drop(run.session.key)
    return {
        "agent_id": run.agent_id,
        "task": run.task,
        "summary": summary,
        "status": outcome.status,
        "reason": outcome.reason,
        "files_changed": run.files_changed,
        "merge": merge,
        "detail": detail,
        "resumable": can_resume(run),
    }


def can_resume(run: _ChildRun) -> bool:
    """结束了、没合并、隔离区还在：可以带着原来的上下文接着做。"""
    import os
    return (run.finished and not run.merged and not run.error
            and bool(run.worktree_path) and os.path.isdir(run.worktree_path or ""))


def spawn(tasks: list[str], project_root: str, parent_ui=None, *, wait: bool = True, who=None) -> list[dict]:
    """把独立的任务派给并行子 Agent。wait=True 等全部结束并收回（合并）；
    wait=False 派出就返回编号，之后用 status / send / stop 管它们。"""
    tasks = [str(t).strip() for t in (tasks or []) if str(t).strip()]
    if not tasks:
        return [{"task": "", "summary": "没有可派发的子任务。", "files_changed": [], "merge": "skipped", "detail": ""}]
    if not worktree.is_git_repo(project_root):
        return [{
            "task": "",
            "summary": "需 git 仓库才能并行隔离写。",
            "files_changed": [],
            "merge": "skipped",
            "detail": f"非 git 项目：{project_root}",
        }]

    parent_sess = _session.current_session()
    # 子 Agent 自己不弹钩子信任卡：本项目有它们会碰到的钩子又没信任过，先在主会话里问
    try:
        from . import hooks
        hooks.ask_trust_for_children()
    except Exception as e:
        logger.warning(f"派子 Agent 前问钩子信任失败（项目钩子在子 Agent 里不跑）: {e}")

    try:
        if parent_ui is not None:
            how = "" if wait else "，后台运行"
            parent_ui.show_message(
                f"\n🤖 派生 {len(tasks)} 个子 Agent（并发上限 {_MAX_CONCURRENT}{how}）...\n", "tool_result")
    except Exception:
        pass

    runs = []
    for i, task in enumerate(tasks, 1):
        run = _new_child(parent_sess, task, i, project_root, parent_ui, who)
        runs.append(run)
        if not run.error:
            _start(run, parent_sess)

    if not wait:
        return [{"agent_id": r.agent_id, "task": r.task,
                 "status": "failed" if r.error else "running",
                 "reason": r.error, "files_changed": [], "merge": "skipped",
                 "detail": r.error or "后台运行中", "summary": ""} for r in runs]
    # 每个子 Agent 从拿到并发名额起算时限（监视线程负责请求停止）；超过上限还没结束的
    # （卡在某个工具里不理停止）按超时收回、不合并——等不来的不能一直等
    batches = -(-len(runs) // _MAX_CONCURRENT)
    _wait(runs, _TIMEOUT_SECONDS * batches + _STUCK_GRACE)
    for run in runs:
        if run.thread is not None and not run.finished:
            run.timed_out = True
            run.session.stop_flag = True
    return [_collect(parent_sess, r) for r in runs]


def status(parent_sess, agent_ids=None, wait_seconds: float = 0) -> list[dict]:
    """看子 Agent 的进度：最多等 wait_seconds 秒；已结束、还没收回的就地收回（合并）。

    返回每个子 Agent 一条：running / queued 只报进度；收回的带完整结果；之前收回过的报一句现状。"""
    with _LOCK:
        reg = dict(_registry(parent_sess))
    wanted = [reg[a] for a in (agent_ids or reg.keys()) if a in reg]
    unknown = [a for a in (agent_ids or []) if a not in reg]
    pending = [r for r in wanted if not r.collected]
    if wait_seconds and pending:
        _wait(pending, min(float(wait_seconds), _TIMEOUT_SECONDS + 5))
    out = []
    for run in wanted:
        if not run.collected and run.finished:
            out.append(_collect(parent_sess, run))
        elif not run.collected:
            out.append(_progress(run))
        else:
            out.append({"agent_id": run.agent_id, "task": run.task, "status": "collected",
                        "merged": run.merged, "resumable": can_resume(run),
                        "worktree": run.worktree_path or ""})
    out.extend({"agent_id": a, "status": "unknown"} for a in unknown)
    return out


def _progress(run: _ChildRun) -> dict:
    """还在跑的子 Agent：跑了几轮、最近一次调的工具、多久了、信箱里还有几条没收。"""
    last_tool = ""
    for msg in reversed(run.session.chat_history or []):
        calls = getattr(msg, "tool_calls", None)
        if isinstance(msg, AIMessage) and calls:
            last_tool = calls[-1].get("name", "")
            break
    left = int(run.deadline - time.monotonic()) if run.deadline else None
    return {"agent_id": run.agent_id, "task": run.task,
            "status": "running" if run.started else "queued",
            "rounds": int(getattr(run.session, "run_round_index", 0) or 0),
            "last_tool": last_tool, "seconds_left": left,
            "inbox": len(getattr(run.session, "parent_inbox", ()) or ())}


def send(parent_sess, agent_id: str, message: str) -> str:
    """给子 Agent 发消息。在跑：放进信箱，它下一次调用模型前收到。已结束、没合并、隔离区还在：
    带着原来的上下文续跑（后台），之后用 status 收回。"""
    from . import task_state
    message = str(message or "").strip()
    if not message:
        return "消息不能为空。"
    with _LOCK:
        run = _registry(parent_sess).get(agent_id)
    if run is None:
        return f"没有编号为 {agent_id} 的子 Agent。"
    if run.thread is not None and not run.finished:
        run.session.parent_inbox.append(message)
        return f"已发给 {agent_id}，它会在下一次调用模型前收到。"
    if run.merged:
        return f"{agent_id} 的改动已经合并回项目、隔离区已清理，不能续跑；有新要求请另派子 Agent。"
    if not can_resume(run):
        return f"{agent_id} 不能续跑：" + (run.error or "隔离区已不在了。")
    run.session.stop_flag = False
    run.session.hook_stop = None
    run.session.chat_history.append(task_state.tag_internal_message(
        HumanMessage(content=f"[主 Agent 发来的消息]\n{message}"), kind="parent"))
    _start(run, parent_sess)
    return (f"{agent_id} 已在原来的隔离区里接着做（第 {run.runs} 次），后台运行；"
            "用 agent_status 等它结束并收回结果。")


def stop(parent_sess, agent_id: str) -> str:
    with _LOCK:
        run = _registry(parent_sess).get(agent_id)
    if run is None:
        return f"没有编号为 {agent_id} 的子 Agent。"
    if run.thread is None or run.finished:
        return f"{agent_id} 已经结束了。"
    run.session.stop_flag = True
    return f"已请求 {agent_id} 停止；隔离区保留，之后可以用 message_agent 让它接着做。"


def uncollected(parent_sess) -> list[_ChildRun]:
    """还没收回的子 Agent（在跑的、跑完没交给主 Agent 的）。"""
    with _LOCK:
        return [r for r in _registry(parent_sess).values()
                if r.thread is not None and not r.collected]


def abandon_uncollected(parent_sess, grace: float = 5.0) -> list[str]:
    """主 Agent 坚持结束这一轮：在跑的请求停止、等一小会儿；都**不合并**，隔离区保留。
    返回给用户看的说明行。改动没经主 Agent 过目就合进项目，比留在隔离区里更糟。"""
    runs = uncollected(parent_sess)
    for run in runs:
        if not run.finished:
            run.session.stop_flag = True
    _wait(runs, grace)
    lines = []
    for run in runs:
        run.collected = True
        where = f"，隔离区保留：{run.worktree_path}" if run.worktree_path else ""
        state = "已停止" if run.session.stop_flag else "已结束、结果没收回"
        lines.append(f"子 Agent {run.agent_id}（{run.task[:40]}）{state}，改动没有合并{where}")
    return lines
