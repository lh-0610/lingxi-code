"""只读探索子代理：explore 工具。

主 Agent 把"X 是怎么工作的 / Y 在哪里处理"这类要翻好几个文件才弄得清的问题派出去，子代理在
**自己的上下文**里读代码，只交回一份带 `路径:行号` 的报告。大仓库里主循环原本要花几十轮挨个读文件
（评测 011：灵犀修自己的启动崩溃要 60 轮），读过的内容还一直占着主上下文。七家主流 coding agent
（DeepSeek Harness / ZCode / Kimi Code / Qwen Code / Codex / OpenCode / Claude Code）都是这个做法。

和 spawn_agents（写代码的子 Agent）的区别：不建 worktree，直接在项目里读；只绑定读/搜工具
（session.allowed_tools，streaming._execute_tool 再硬拦一道）；按 quick / medium / thorough 设轮次上限；
跑满上限也要交回已查到的内容，而不是一句"已达上限"。
"""
import threading
import time

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool

from . import session as _session
from . import state
from .agent_result import AgentResult
from .paths import logger
from .tools_common import _project_cwd

# 子代理能用的工具：只读、不跑命令（run_command / run_tests 会执行项目代码，不算只读）
EXPLORE_TOOL_NAMES = frozenset({
    "read_file", "read_files", "search_files", "search_in_file", "list_directory",
    "find_definition", "find_references", "code_map", "related_files", "find_tests",
    "git_log", "git_diff", "git_show", "get_project_instructions", "run_code",
})

# 彻底程度 → (轮次上限, 超时秒数)
_DEPTHS = {"quick": (8, 180), "medium": (20, 420), "thorough": (40, 900)}
_REPORT_MAX_CHARS = 6000
_LIMIT_NOTE = "（探索达到轮次上限，下面是到目前为止查到的内容）"


def _ai_text(msg) -> str:
    content = msg.content
    if isinstance(content, str):
        return content.strip()
    parts = [str(p.get("text", "")) for p in content or [] if isinstance(p, dict) and p.get("type") == "text"]
    return "\n".join(parts).strip()


def _final_report(child) -> str:
    """跑满上限时让子代理不调工具、直接把已查到的写成报告（多一次模型调用，换回前面几十轮的结果）。"""
    from .agent import resolve_bound_llm
    history = list(child.chat_history)
    if history and isinstance(history[-1], AIMessage) and "轮次上限" in _ai_text(history[-1]):
        history.pop()       # 那条"已达上限"是写给用户看的，别让模型当成自己的结论
    history.append(HumanMessage(content="轮次用完了。不要再调用工具，根据你到目前为止查到的内容，按报告格式写最终报告。"))
    try:
        llm = resolve_bound_llm(child)[0]
        response = llm.invoke(history)
    except Exception as e:
        logger.warning(f"explore 收尾报告失败: {e}")
        return ""
    # 这次调用不在 agent_loop 里，用量得自己记：跑满上限时它恰恰是最贵的一次
    # （整段探索历史重发一遍），漏掉就等于账本少算一轮。
    ledger = getattr(child, "run_ledger", None)
    if ledger is not None:
        from .streaming import _extract_usage
        ledger.record_usage(_extract_usage(response))
    return _ai_text(response)


def _last_report(child) -> str:
    for msg in reversed(child.chat_history):
        if isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            text = _ai_text(msg)
            if text and "轮次上限" not in text:
                return text
    return ""


def _cheaper() -> int | None:
    """用户在设置里给「查代码」单独选的模型；没选、已经没有了、还没配好的，跟主 Agent 用一个。"""
    from . import config, models
    i = models.resolve_model_ref(config.EXPLORE_MODEL_ID, exclude_types=("claude-code",))
    if i >= 0 and not (issues := models.get_model_config_issues(i)):
        return i
    if config.EXPLORE_MODEL_ID:
        logger.warning(f"设置里给「查代码」选的模型 {config.EXPLORE_MODEL_ID} 用不了，跟主 Agent 用一个：{'；'.join(issues) if i >= 0 else '不在模型列表里了'}")
    return None


@tool(parse_docstring=True)
def explore(question: str, thoroughness: str = "medium", agent: str = "") -> str:
    """派一个只读子代理去弄清代码库里的一个问题（「X 怎么工作」「Y 在哪处理」「改 Z 影响哪些地方」），它在自己的上下文里搜、读，只交回带 `路径:行号` 的报告。
    要读 3 个以上文件才弄得清的问题先派它；几个互不相关的问题同一轮各派一个，会并行跑。它看不到你的对话。

    Args:
        question: 要查清的问题：查什么、已经知道什么、拿来干嘛，写完整。
        thoroughness: "quick" 几轮内给出最可能的位置；"medium"（默认）把主要调用链走通；"thorough" 入口、分支、测试都找全（慢）。
        agent: 让哪个专门的子 Agent 去（系统提示「专门的子 Agent」里的名字）；一般留空。
    """
    from . import models
    from .agent import agent_loop
    from .roles import get_explore_system_prompt
    from .subagent import HeadlessUI

    question = (question or "").strip()
    if not question:
        return "没给问题：question 里写清要查什么"
    depth = thoroughness if thoroughness in _DEPTHS else "medium"
    max_rounds, timeout_s = _DEPTHS[depth]
    parent = _session.current_session()
    project_root = _project_cwd()

    who, tools, model = None, EXPLORE_TOOL_NAMES, None
    if agent.strip():
        from . import agent_defs
        try:
            who = agent_defs.find(agent)
        except ValueError as e:
            return str(e)
        tools = who.allowed(EXPLORE_TOOL_NAMES)
        try:
            model = agent_defs.model_index(who)
        except ValueError as e:
            return str(e)
        if not tools:
            return f"「{who.name}」的定义里没有一个只读的工具，不能用 explore 派；要它改文件就用 spawn_agents。"
        if model is not None and models.MODEL_LIST[model][1] == "claude-code":
            return f"「{who.name}」指定的模型是 Claude Code：它用自己的一套工具，管不住「只读」，不能用 explore 派。换一个，或者不写 agent。"

    if model is None:
        model = _cheaper()
    child = _session.Session()
    child.is_subagent = True
    child.agent_mode = "act"
    child.current_model_index = parent.current_model_index if model is None else model
    # 用量并入父运行（账本里单独列 subagent 一行）：子代理花的钱是这次任务的成本，
    # 只记在它自己那个用完就丢的会话上，等于没记。
    child.parent_run_ledger = getattr(parent, "run_ledger", None)
    # quick 只是定位，不值得开思考；其余档位原样继承父会话
    child.reasoning_effort = "off" if depth == "quick" else parent.reasoning_effort
    child.project = project_root
    child.worktree = project_root       # 子代理沙箱以它为界：只能读项目里的文件
    child.also_reads = tuple(_session.extra_roots(parent))      # 和附加目录里的
    child.allowed_tools = set(tools)
    child.max_rounds = max_rounds
    child.system_prompt_override = get_explore_system_prompt(project_root, child.also_reads) + (who.prompt() if who else "")
    child.chat_history = [
        SystemMessage(content=child.system_prompt_override),
        HumanMessage(content=f"{question}\n\n（彻底程度：{depth}）"),
    ]
    _session.register(child)

    from . import agent_watch
    watched = agent_watch.started(child, f"查代码{f'：{who.name}' if who else ''}", question, parent)
    ui = HeadlessUI(parent_ui=getattr(state, "ui_ref", None), label="探索")
    outcome = {}

    def _run():
        _session.bind_thread(child)
        try:
            child.is_generating = True
            agent_watch.running(watched)
            outcome["result"] = agent_loop(ui)
        except Exception as e:
            logger.error(f"explore 子代理失败: {e}", exc_info=True)
            outcome["result"] = AgentResult("failed", str(e))
        finally:
            child.is_generating = False
            agent_watch.finished(watched, outcome.get("result"))
            _session.unbind_thread()

    started = time.monotonic()
    worker = threading.Thread(target=_run, name="explore", daemon=True)
    try:
        worker.start()
    except RuntimeError as e:                            # 线程开不出来了
        agent_watch.finished(watched, AgentResult("failed", str(e)))
        _session.drop(child.key)
        return f"探索没能开始：{e}"
    timed_out = False
    while worker.is_alive():
        if getattr(parent, "stop_flag", False):
            child.stop_flag = True
        if time.monotonic() - started > timeout_s:
            timed_out = True
            child.stop_flag = True
            break
        worker.join(0.2)
    if timed_out:
        worker.join(10)

    result = outcome.get("result")
    status = getattr(result, "status", "failed")
    try:
        if getattr(parent, "stop_flag", False):
            return "探索已停止（主任务被停止）。"
        report = _last_report(child)
        if status == "limit_reached" or timed_out:
            report = _final_report(child) or report
            report = f"{_LIMIT_NOTE}\n{report}" if report else ""
        if not report:
            reason = getattr(result, "reason", "") or ("超时" if timed_out else "没有给出报告")
            return f"探索没有得到结果（{status}：{str(reason)[:200]}）。可以换个问法再派，或自己查。"
        if len(report) > _REPORT_MAX_CHARS:
            report = report[:_REPORT_MAX_CHARS] + "\n…（报告过长已截断）"
        rounds = sum(1 for m in child.chat_history if isinstance(m, AIMessage))
        usage = getattr(child, "session_token_usage", {}) or {}
        logger.info(f"explore（{depth}）：{rounds} 轮，输入 {usage.get('input', 0)} token，"
                    f"{time.monotonic() - started:.0f}s，问题 {question[:60]!r}")
        by = f"子 Agent「{who.name}」，用的 {models.MODEL_LIST[child.current_model_index][0]}" if who else "探索子代理"
        same = "\n**注意：这个模型和你现在用的是同一个，算不上另一双眼睛**，告诉用户可以到 设置 → 模型 → 分工 换一家。" if who and who.second and models.MODEL_LIST[child.current_model_index][2] == models.MODEL_LIST[parent.current_model_index][2] else ""
        return f"{report}\n\n（{by}：{depth}，{rounds} 轮）{same}"
    finally:
        if child.key:
            _session.drop(child.key)
