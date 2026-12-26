"""主入口 + 启动初始化 + agent_loop 主循环。

这个模块既是 src/ 的"facade"，也持有 agent_loop 主体。

设计要点：
- 全局可变状态（current_model_index / chat_history / stop_flag 等）真身在 state.py
- 通过模块级 `__getattr__` 把读取代理到 state，让 ui.py 继续用 `agent.X` 不报错
- 写入 state 必须用 `state.X = ...`（不要 `agent.X = ...`，那只会污染 agent 模块本身）
"""
import re
import threading as _threading

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from . import state as _state
from . import state  # 公开给 ui.py 直接用：ui 里所有"写入"改成 src.state.X = ...
from .paths import logger
# ⚠️ 本模块是 facade(门面):下面很多名字在 agent.py 内部"未使用",但它们是**出口**——
# UI 层(chat_window/sidebar/header)统一经 `agent.X` 访问(见 docs/architecture/core.md「模块级 facade」节)。
# 用 noqa: F401 标记,**任何 linter / AI 清理"未使用 import"都不许删**,删了 UI 运行时直接
# AttributeError(发图视觉桥接/角色卡切换/会话侧栏全炸,且单测覆盖不到这些 UI 路径)。
from .models import (
    MODEL_LIST,
    check_ollama,
    _create_llm,
    _effort_action,                 # noqa: F401  内部：缓存键按实际档位动作区分
    supported_efforts_for,          # noqa: F401  facade 出口 → 思考档位菜单（下个任务）
    get_model_config_issues,        # noqa: F401  facade 出口 → chat_window
    has_usable_model,               # noqa: F401  facade 出口 → chat_window 首次上手引导
    current_model_supports_vision,  # noqa: F401  facade 出口 → chat_window 视觉桥接
    get_vision_model_index,         # noqa: F401  facade 出口 → chat_window 视觉桥接
    describe_images_with_vision,    # noqa: F401  facade 出口 → chat_window 视觉桥接
)
from .roles import (
    SYSTEM_PROMPT,
    get_system_prompt as _get_system_prompt,  # 内部用
    get_current_role_name,
    get_current_role_path,          # noqa: F401  facade 出口 → header 角色卡
    set_role_card,                  # noqa: F401  facade 出口 → header 角色卡
    clear_role_card,                # noqa: F401  facade 出口 → header 角色卡
    load_saved_role_card,
)
from .memory import (
    save_session,                   # noqa: F401  facade 出口 → chat_window 发送前立即存盘
    load_session,                   # noqa: F401  facade 出口 → sidebar
    list_sessions,                  # noqa: F401  facade 出口 → sidebar
    delete_session,                 # noqa: F401  facade 出口 → sidebar
    reset_history,                  # noqa: F401  facade 出口 → header/sidebar
    truncate_history,               # noqa: F401  facade 出口 → 时间轴回退/编辑
    rewind_session,                 # noqa: F401  facade 出口 → 时间轴回退
    fork_session,                   # noqa: F401  facade 出口 → 时间轴分叉
    rename_session,                 # noqa: F401  facade 出口 → sidebar 重命名
    search_sessions,                # noqa: F401  facade 出口 → sidebar 跨会话搜索
    maybe_generate_session_title,
    move_sessions_to_no_project,    # noqa: F401  facade 出口 → sidebar 删项目
    _build_ai_message,
)
from .tools import ALL_TOOLS, build_all_tools, build_rag_tools  # noqa: F401  ALL_TOOLS 为 facade 出口
from .streaming import _stream_with_tools, _execute_tool, _extract_thinking, _output_cut_short
from .claude_code import claude_code_loop as _claude_code_loop
from . import session as _session_mod
from .llm_errors import ContextOverflowError as _ContextOverflowError
from .llm_errors import ModelConfigError
from . import projects as _projects
from .agent_result import AgentResult

# 上下文溢出后"收紧预算再发"的最大次数。每次收紧折半，4 次已经砍到 1/16，
# 还溢出说明不是历史长度的问题（例如单条消息本身就超窗），继续试只是烧钱。
_MAX_OVERFLOW_RETRIES = 3

_BOUND_LLM_CACHE = {}


# ══════════════════════════════════════
# 模块级读代理：保持 `agent.stop_flag` 等读取兼容
# ══════════════════════════════════════
# ui.py 里大量 `agent.current_model_index` / `agent.chat_history` / `agent.stop_flag`
# 通过这个 __getattr__ 自动从 state 模块取最新值，无需到处改 ui.py。
# 但**写入**仍然要写 `state.X = ...`（agent.X = ... 不会影响 state）。
def __getattr__(name):
    if hasattr(_state, name):
        return getattr(_state, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ══════════════════════════════════════
# 模型切换
# ══════════════════════════════════════

def resolve_bound_llm(session):
    """按 session 的 model_index + reasoning 取 / 建 (llm, llm_with_tools)，按 model 缓存。

    多会话并发时各 worker 用各自会话 model 的实例，互不串台——streaming 的并发路径走
    这个，不读全局 state.llm_with_tools（那是单值，会被别的会话的切换覆盖）。
    """
    mi = session.current_model_index
    _, mtype, model_id, supports_think = MODEL_LIST[mi]
    # 实际生效的思考动作（off/on/low/high/max/None）。档位不同 → 缓存条目不同，
    # 切档位后下一条消息自动换上按新档位建的 llm。
    action = _effort_action(mtype, model_id, supports_think,
                            effort=getattr(session, "reasoning_effort", None))
    # 知识库(RAG)模式绑不同工具集（只有 search_knowledge），故进缓存键。
    # 读【目标会话】的 rag_mode（会话级）——前台切知识库不影响后台编码会话的绑定；
    # streaming 每轮都调这里，切模式后下一条消息自动换绑定。
    rag = bool(getattr(session, "rag_mode", False))
    # 只读探索子代理只绑它能用的读/搜工具（模型看不到写工具就不会去调），同样进缓存键
    allowed = getattr(session, "allowed_tools", None)
    allowed_key = tuple(sorted(allowed)) if allowed else None
    key = (mi, mtype, model_id, action, rag, allowed_key)
    if key not in _BOUND_LLM_CACHE:
        try:
            llm = _create_llm(mi, effort=getattr(session, "reasoning_effort", None))
        except Exception as e:
            # 建不出来基本就是配置没填全（典型：key 空 → OpenAIError('Missing credentials')）。
            # 启动期那次创建已由 _activate_llm 吞掉、只记日志；真正发消息走到这里才该告诉
            # 用户怎么办——直接把"去设置里填哪个 key"说出来，别把 SDK 的英文原文糊到脸上。
            # 不进缓存：在设置里填好 key 保存（热更新会清缓存）/ 再切一次模型就能立刻建出来。
            issues = get_model_config_issues(mi)
            if issues:
                raise ModelConfigError("".join(issues)) from e   # 每条已以"。"结尾
            raise
        if rag:
            tools = build_rag_tools()
        elif allowed:
            tools = [t for t in build_all_tools() if t.name in allowed]
        else:
            tools = build_all_tools()
        _BOUND_LLM_CACHE[key] = (llm, llm.bind_tools(tools))
    return _BOUND_LLM_CACHE[key]


def _activate_llm():
    """把全局 state.llm / llm_with_tools 设为【当前会话】model 对应实例（主线程 / 调试用）。

    **建不出来不许抛**：启动期（模块末尾）、切模型、切思考、MCP 初始化都会走到这里，
    而 key 没填时 ChatOpenAI / ChatAnthropic 构造即抛 OpenAIError('Missing credentials')。
    那会让 import src.agent 直接炸、连窗口都开不出来——用户清空 key 后就再也进不去设置。
    配置问题由界面在启动 / 切模型时提示（_show_current_model_config_warning），真正发消息时
    resolve_bound_llm 再抛 ModelConfigError 说清缺哪个 key；这里只把 llm 置空并记一条日志。

    失败不写缓存：用户填好 key 保存后（热更新）/ 再切一次模型，应当能立刻建出来。
    """
    from . import session as _session
    try:
        state.llm, state.llm_with_tools = resolve_bound_llm(_session.current_session())
    except Exception as e:
        state.llm = None
        state.llm_with_tools = None
        logger.warning(f"当前模型暂时不可用（配置可能没填全）：{e}")


def switch_model(index):
    """切换模型"""
    state.current_model_index = index
    _activate_llm()
    name = MODEL_LIST[index][0]
    logger.info(f"切换模型: {name}")


def set_reasoning(enabled):
    """切换思考开关（旧的布尔接口，保留兼容）。

    开 → 档位升到默认档 high（原本已是某档位的保持不动，不清掉用户的选择）；
    关 → off。界面下一版改用 set_reasoning_effort 直接选档。
    """
    from .reasoning import normalize as _normalize_effort
    if enabled:
        current = _normalize_effort(getattr(state, "reasoning_effort", None))
        state.reasoning_effort = current if current != "off" else "high"
    else:
        state.reasoning_effort = "off"
    _activate_llm()
    logger.info(f"思考: {state.reasoning_effort}")


def set_reasoning_effort(effort):
    """按档位切换思考强度（off / low / high / max）。"""
    from .reasoning import normalize as _normalize_effort
    state.reasoning_effort = _normalize_effort(effort)
    _activate_llm()
    logger.info(f"思考: {state.reasoning_effort}")


# ══════════════════════════════════════
# 启动初始化
# ══════════════════════════════════════

# 1. 默认模型 + LLM
#    打开时先选上次实际调用的模型（models.last_model_index）；没记过或它已从列表里删掉，
#    再按 config 的 default_model_id（默认 mimo-v2.5-pro）。
#    按名字匹配而非写死 index——BUILTIN 顺序随 config 变，写死 index 不稳；
#    名字可以是 model_id 也可以是显示名（显示名优先，见 models.resolve_model_ref）。
#    都找不到时退到能直接用的模型（models.fallback_model_index），并记一句说明给界面提示。
default_model_note = ""


def _resolve_default_model_index():
    global default_model_note
    from .config import DEFAULT_MODEL_ID
    from .models import fallback_model_index, last_model_index, resolve_model_ref
    last = last_model_index()
    if last is not None:
        return last
    idx = resolve_model_ref(DEFAULT_MODEL_ID, model_list=MODEL_LIST)
    if idx >= 0:
        return idx
    idx = fallback_model_index()
    default_model_note = (f"设置里的默认模型「{DEFAULT_MODEL_ID}」不在模型列表里，"
                          f"先用「{MODEL_LIST[idx][0]}」。可以在 设置 → 模型 里改。")
    logger.warning(default_model_note)
    return idx


state.current_model_index = _resolve_default_model_index()
_activate_llm()

# 1.5 MCP 守护线程（后台启动，不影响 UI 等待）
def _init_mcp_bg():
    try:
        from . import plugins
        plugins.tidy()                   # 上次装、删插件做到一半的，先收拾好再连它们的服务
        from .mcp_client import init_mcp
        mcp_tools = init_mcp()
        # 清掉旧的（启动时绑的、不含 MCP 的）bound 缓存，并**立即重新绑定**当前模型。
        # 注意：agent_loop 直接用 state.llm_with_tools、不会自己调 _activate_llm，
        # 所以光 clear 缓存不够——必须主动 _activate_llm() 把 state.llm_with_tools
        # 换成带 MCP 工具的版本，否则模型一直看不到 MCP 工具（除非用户手动切一次模型）。
        _BOUND_LLM_CACHE.clear()
        _activate_llm()
        # 写实际数：原来不管注册成没成功都写"已就绪"，工具全没加载上也看不出来
        logger.info(f"MCP 初始化结束：可用 {len(mcp_tools)} 个工具")
    except Exception as e:
        logger.warning(f"MCP 初始化失败: {e}", exc_info=True)


# 起名字：命令行无界面运行（cli.py）开跑前要等它连上，不然第一轮模型看不到 MCP 工具
MCP_INIT_THREAD = _threading.Thread(target=_init_mcp_bg, name="mcp-init", daemon=True)
MCP_INIT_THREAD.start()

# 2. 对话历史（先用纯 SYSTEM_PROMPT 占位）
state.chat_history = [SystemMessage(content=SYSTEM_PROMPT)]
state.current_session_id = None
state.current_session_title = None

# 3. 启动时恢复角色卡 + 当前项目，合并到系统提示词
load_saved_role_card()
state.current_project = _projects.get_current()
if isinstance(state.chat_history[0], SystemMessage):
    # 不管有没有角色卡和项目，统一让 get_system_prompt 拼好返回
    state.chat_history[0] = SystemMessage(content=_get_system_prompt())


# ══════════════════════════════════════
# Agent 循环（全流式）
# ══════════════════════════════════════

def agent_loop(ui, *, resume=None) -> AgentResult:
    """一轮运行的统一入口：begin / finalize 都在这里，主体在 `_agent_loop_body`。

    普通聊天、重试、视觉桥接（它自己做完识别后调本函数）、Claude Code CLI 分支、
    结果卡上的「继续任务」，以及主体里所有提前返回和异常，全都经过这一层——
    begin/finalize 写在主体内部的话，每加一条 `return` 就多一个漏网路径，
    而漏网的恰恰是异常和取消这些最需要记录的情形。

    `resume` 是「继续任务」的请求（`{"expected_run_id", "notes"}`），None = 普通一轮。

    收尾在 worker 解绑之前完成（`_run_agent` 的 finally 才解绑），
    并且**持久化成功之后**才发结果通知。
    """
    from . import recovery, run_records
    sess = _session_mod.current_session()
    # 会话开始时 / 提交消息时的钩子：排在一切之前。提交消息时的钩子拦下了，这条消息从历史里撤掉、
    # 不开这一轮（没有调用模型、没有写运行记录）
    sess.hook_stop = None               # 钩子 {"continue": false}：这一轮里谁要求结束（_hook_stop_result）
    if resume is None and not getattr(sess, "is_subagent", False):
        blocked = _session_and_prompt_hooks(ui, sess)
        if blocked is not None:
            return blocked
    # 恢复处置排在 begin_run **之前**：它把现场变化和结果未知的操作并入
    # pending_verification，由 begin_run 在 reset_verification 之后填回。
    # 排在后面，这些义务就被本轮的重置清掉了。
    # 被拦下（继续前发现目录没了 / 换了仓库 / 已有更新的运行）就不开这一轮：
    # 没有调用模型、没有写运行记录，磁盘上仍是上一轮的事实。
    if not recovery.before_run(sess, ui=ui, resume=resume):
        return AgentResult("failed", "恢复检查未通过，没有启动新的一轮。")
    run = run_records.begin_run(sess, ui=ui)
    # 命令行无界面运行（cli.py）不改界面下次默认选哪个模型、不花一次调用起标题（标题取首句）
    if not getattr(sess, "is_subagent", False) and not getattr(sess, "headless", False):
        # 真开跑了才记：下次打开默认选这次用的模型（子 Agent 用的模型不算用户的选择）
        from .models import remember_last_model
        if not sess.unattended:         # 定时任务的模型是它自己定的，不是「用户上次选的」
            remember_last_model(sess.current_model_index)
        # 新会话开头就起标题（首句说得清时）：长任务不用等半小时才有标题
        if not getattr(sess, "current_session_title", None):
            try:
                _start_title_thread(ui, sess, early=True)
            except Exception as e:
                logger.debug(f"开头起标题失败（已忽略，收尾时再起）: {e}")
    result = AgentResult("failed", "Agent 未正常完成。")
    clean_text = ""
    try:
        result, clean_text = _agent_loop_body(ui)
        if getattr(sess, "hook_stop", None):
            result = _hook_stop_result(ui, sess)
        return result
    finally:
        # finally 而不是 except：KeyboardInterrupt / SystemExit 同样要留下结束记录。
        # finalize_run 自己幂等、自己拒绝旧 run，这里不必再判。
        try:
            _report = run_records.finalize_run(sess, run, result, ui=ui)
            # B09b：本轮 finalize 的正文保存结果留给队列的收尾评估——正文保存失败
            # 时即便随后有补存成功，"保存失败后暂停"的约定也要求先停下来。
            sess.last_run_save_failed = bool(
                _report is None or not getattr(_report, "saved", False))
            # 结果卡在**解绑之前**推出去，且带着本函数手上的 run_id——
            # 迟到的回调里再去读 sess.last_run 猜"我是哪一轮"是不行的，那时它可能
            # 已经是下一轮的记录了。stale / duplicate 不出卡（snapshot 为 None）。
            if _report.snapshot is not None:
                _deliver_result(ui, sess, _report.snapshot)
        except Exception as _fin_err:
            logger.error(f"写结束记录失败: {_fin_err}", exc_info=True)
        try:
            _post_run_notify(ui, result, clean_text)
        except Exception as _post_err:
            logger.debug(f"收尾通知失败（已忽略）: {_post_err}")
        try:
            from . import hooks as _hooks
            _hooks.after_turn_async(sess, result.status, clean_text)   # 一轮结束后的钩子：后台跑，不挡下一轮
        except Exception as _hook_err:
            logger.debug(f"一轮结束后的钩子没起来（已忽略）: {_hook_err}")


def _prompt_text(content) -> str:
    """用户消息的文字（带图的消息只取文字块）。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content
                         if isinstance(b, dict) and b.get("type") == "text")
    return str(content or "")


def _session_and_prompt_hooks(ui, sess):
    """一轮开头：会话开始时（这次启动后第一次）、提交消息时的钩子。拦下返回 AgentResult，放行返回 None。"""
    from . import hooks, task_state
    sess.hook_turn_context = ""
    if not getattr(sess, "hooks_started", ""):
        source = "resume" if any(isinstance(m, AIMessage) for m in sess.chat_history) else "startup"
        sess.hooks_started = source
        try:
            sess.hook_session_context = hooks.session_start(source)
        except Exception as e:
            logger.warning(f"会话开始时的钩子没跑完（已忽略）: {e}")
        if getattr(sess, "hook_stop", None):
            # 会话开始时的钩子 continue:false：这一轮不调模型（你的消息留在历史里，没被拒）
            return _hook_stop_result(ui, sess)
    last = sess.chat_history[-1] if sess.chat_history else None
    if last is None or not task_state.is_verified_user_input(last):
        return None
    hooks.begin_tool_call()
    try:
        reason, context = hooks.user_prompt_submit(_prompt_text(last.content))
    except Exception as e:
        logger.warning(f"提交消息时的钩子没跑完（照常发送）: {e}")
        reason, context = "", ""
    finally:
        hooks.end_tool_call()
    if not reason:
        sess.hook_turn_context = context
        return None
    _withdraw_user_message(sess, last)
    try:
        ui.show_message(f"\n这条消息没有发给模型：{reason}\n", "tool_result")
    except Exception:
        pass
    try:
        save_session()
    except Exception as e:
        logger.warning(f"撤掉被拦下的消息后存盘失败: {e}")
    logger.info(f"提交消息时的钩子拦下了用户消息: {reason[:80]}")
    return AgentResult("cancelled", reason)


def _hook_stop_result(ui, sess) -> AgentResult:
    """钩子要求结束这一轮（{"continue": false}，Claude Code 的语义）：终态 cancelled，reason 写明是哪个
    钩子、哪个时机、stopReason。界面上画一行，-p 发一条 hook_stop 事件；停止本身已经走了和你点「停止」
    一样的流程（hooks.request_stop 设停止标志）。"""
    from . import hooks
    info = dict(getattr(sess, "hook_stop", None) or {})
    text = hooks.stop_text(info)
    try:
        ui.show_message(f"\n⏹ {text}\n", "tool_result")
    except Exception:
        pass
    emit = getattr(ui, "emit", None)
    if callable(emit):
        try:
            emit({"type": "hook_stop", "hook": info.get("hook", ""), "event": info.get("event", ""),
                  "reason": info.get("reason", ""), "text": text})
        except Exception:
            pass
    logger.info(text)
    return AgentResult("cancelled", text)


def _withdraw_user_message(sess, msg) -> None:
    """把被拦下的用户消息从历史里撤掉，连同任务要求里记的引用（发送失败时同样这么撤，见 ui/send.py）。"""
    with sess.snapshot_lock:
        if sess.chat_history and sess.chat_history[-1] is msg:
            sess.chat_history.pop()
        mid = getattr(msg, "id", None)
        task = getattr(sess, "current_task", None)
        if mid and isinstance(task, dict):
            ids = task.get("request_message_ids")
            if isinstance(ids, list) and mid in ids:
                ids.remove(mid)
            sources = task.get("request_sources")
            if isinstance(sources, dict):
                sources.pop(mid, None)


def _deliver_result(ui, sess, snapshot):
    """把结果快照交给 UI。没有这个接口的 UI（子 Agent 的 HeadlessUI / 测试桩）直接跳过。

    快照本身已经由 `finalize_run` 挂在会话上（它是会话状态，不取决于有没有 UI），
    这里只负责推送。
    """
    deliver = getattr(ui, "deliver_run_result", None)
    if deliver is None:
        return
    try:
        deliver(sess, snapshot.get("run_id") or "", snapshot)
    except Exception as e:
        logger.warning(f"推送运行结果卡失败: {e}")


def _post_run_notify(ui, result, clean_text):
    """持久化之后的收尾：手机通知 + 后台生成标题。

    子 Agent 是临时会话：不推通知、不起标题生成，也不落历史（见 save_session 守卫）。
    统一 finalize 不能顺手改变这条边界。
    """
    from . import session as _session
    _title_sess = _session.current_session()
    if getattr(_title_sess, "is_subagent", False):
        return
    # 命令行无界面运行：结果直接打印在终端上，不推手机通知；进程马上退出，不起标题线程
    if getattr(_title_sess, "headless", False):
        return

    # Telegram 通知：任务完成——不分端都把【完整】回复发回手机（长则分段不截断）。
    # 走 notify_long（尊重 NOTIFY 开关 / 分级 / 节流，用户可在设置里关 done 通知）。
    try:
        from .notify import notify_long as _notify_long
        if alone := _title_sess.unattended:         # 定时任务：没跑成也说一声；每个任务各算各的节流
            ok = result.status == "completed"
            _notify_long("done" if ok else "error", f"定时任务：{alone['name']}" + ("" if ok else "（要看一眼）"),
                         clean_text or result.reason or "(无文本回复)", f"schedule_{alone['id']}")
        elif result.status == "completed" and not state.stop_flag:
            _notify_long("done", "灵犀回复", clean_text or "(无文本回复)", "agent_done")
    except Exception:
        pass

    _start_title_thread(ui, _title_sess, early=False)
    try:
        from . import auto_memory
        auto_memory.after_run(ui, _title_sess, result.status in ("completed", "unverified") and not state.stop_flag)
    except Exception as e:
        logger.debug(f"没去看有什么值得记的: {e}")


# 一轮开头起的标题线程（按会话对象记）：收尾那次先等它结束再决定要不要生成，
# 两个线程不会同时给同一个会话写标题
_title_threads: dict = {}
_EARLY_TITLE_WAIT_S = 90


def _start_title_thread(ui, sess, *, early):
    """后台生成标题。标题生成是一次 LLM 调用（可能几十秒），**绝不能**同步跑——否则收尾时
    它会拖在 finished 信号之前，让 is_generating 一直为 True、UI 卡在"生成中"点不动。
    新线程必须 bind 到这个会话，否则 maybe_generate_session_title 读
    state.current_session_id/title/model 会落到当时的 active（用户可能已切走），
    把标题/项目 tag 写错会话。"""
    from . import session as _session
    prev = _title_threads.get(id(sess))

    def _gen_title_bg():
        if not early and prev is not None and prev.is_alive():
            prev.join(_EARLY_TITLE_WAIT_S)
        _session.bind_thread(sess)
        try:
            maybe_generate_session_title(early=early)
            bridge = getattr(ui, "bridge", None)
            if bridge is not None:
                bridge.sessions_refresh.emit()  # 标题出来后刷新侧栏（线程安全）
        except Exception as e:
            logger.error(f"自动生成标题失败: {e}", exc_info=True)
        finally:
            _session.unbind_thread()
            if _title_threads.get(id(sess)) is _threading.current_thread():
                _title_threads.pop(id(sess), None)

    t = _threading.Thread(target=_gen_title_bg, daemon=True)
    _title_threads[id(sess)] = t
    t.start()
    return t


# 已有地图时，对话超过这么多 token 就不再换地图：地图在系统提示词里，换一次整段历史的缓存都作废
# （未命中比命中贵 50 倍，10 万 token 的历史在高峰约 ¥0.2），比一张更贴切的地图省下的几轮贵
_TASK_MAP_SWAP_MAX_TOKENS = 8000


def _prepare_task_map(ui):
    """每次运行开跑前按最新那条消息算代码地图（repo_map.py），放进系统提示词。

    不靠模型自觉：DeepSeek 在大仓库里一轮只读一个文件，给了 read_files / explore 也不用，
    地图让它一开始就知道该看哪几个文件。项目小时地图是空的，等于没开。
    探索子代理（带自己的提示词）和知识库模式不用。

    同一个会话里尽量不换地图：地图变了，系统提示词就变了，DeepSeek 前缀缓存从头断，整段历史按
    未命中计费。所以新消息算不出地图（"继续""好的"）就留着旧的；算出了不同的地图，只在对话还短时
    换。以前每条消息都重算，点一下"继续任务"就把地图清空、整段历史的缓存跟着作废。"""
    from . import config as _cfg
    from . import session as _session
    sess = _session.current_session()
    if (not getattr(_cfg, "AUTO_TASK_MAP", True) or getattr(sess, "rag_mode", False)
            or getattr(sess, "system_prompt_override", None)):
        sess.task_map = ""
        return
    last_human = next((m for m in reversed(state.chat_history) if isinstance(m, HumanMessage)), None)
    if last_human is None:
        return
    content = last_human.content
    text = content if isinstance(content, str) else " ".join(
        str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    try:
        from . import repo_map
        import time as _time
        t0 = _time.monotonic()
        new_map = repo_map.build_task_map(_session.current_project(), text)
    except Exception as e:
        logger.warning(f"生成代码地图失败（不影响这次运行）: {e}")
        return
    old_map = sess.task_map
    if not new_map or new_map == old_map:
        return
    if old_map:
        from .streaming import _estimate_tokens
        history_tokens = _estimate_tokens(
            [m for m in state.chat_history if not isinstance(m, SystemMessage)])
        if history_tokens > _TASK_MAP_SWAP_MAX_TOKENS:
            logger.info(f"代码地图：对话已约 {history_tokens} token，沿用原来的地图（换了会断缓存）")
            return
    sess.task_map = new_map
    files = repo_map.listed_files(new_map)
    logger.info(f"代码地图：{files} 个文件，{len(new_map)} 字，{_time.monotonic() - t0:.1f}s")
    if repo_map.is_overview(new_map):
        ui.show_message(f"\n任务里的词在代码里没对上，给模型一份项目概览（目录结构和 {files} 个核心文件）\n",
                        "tool_result")
    else:
        ui.show_message(f"\n按任务挑出 {files} 个相关文件给模型参考\n", "tool_result")


def _agent_loop_body(ui):
    """主循环本体。返回 (AgentResult, 最终正文)——收尾由 `agent_loop` 统一负责。

    注意：验证状态的重置已挪到 `run_records.begin_run`，因为恢复未了的验证义务
    必须紧跟在重置之后；留在这里的话，两者中间任何一次提前返回都会让义务蒸发。

    每一轮按 取样（_stream_round）→ 解析 → 执行（_run_tool_calls / _maybe_inject_repair）
    → 闸门（_completion_gate）走，各步骤的细节与取舍写在对应函数里。
    """
    result = AgentResult("failed", "Agent 未正常完成。")
    clean_text = ""
    try:
        if state.stop_flag:
            return AgentResult("cancelled", "用户停止生成。"), clean_text

        mtype = MODEL_LIST[state.current_model_index][1]
        model_name = MODEL_LIST[state.current_model_index][0]

        # Claude Code 模式：直接调 CLI
        if mtype == "claude-code":
            return _run_claude_code(ui), clean_text

        # 本地模型需要检测 Ollama 服务
        if mtype == "ollama" and not check_ollama():
            ui.show_message("\n无法连接 Ollama 服务，请先运行 ollama serve\n", "ai_msg")
            from .config import OLLAMA_BASE_URL
            logger.error(f"Ollama 服务不可用: {OLLAMA_BASE_URL}")
            return AgentResult("failed", "无法连接 Ollama 服务。"), clean_text

        _prepare_task_map(ui)

        round_i = -1
        lost_tool_call_retried = False   # 声明要调工具却没给出可执行的调用：每轮运行只让重来一次
        cut_calls = 0                    # 连续几轮的工具调用写到一半被截断（没执行）
        # 角色卡存在时用角色名替代模型名
        display_name = get_current_role_name() or model_name

        # 完成闸门：外层循环（验证间隙时重跑一轮）
        while True:
            round_i += 1

            if state.stop_flag:
                logger.info("用户停止生成")
                result = AgentResult("cancelled", "用户停止生成。")
                break

            limit_result = _check_round_limit(ui, round_i)
            if limit_result is not None:
                result = limit_result
                break

            # 只在第一轮显示标签
            if round_i == 0:
                ui.show_message("\n", "spacer")
                ui.show_message(f"{display_name}\n", "ai_label")

            logger.info(f"第 {round_i+1} 轮流式调用...")

            # 子 Agent：主 Agent 发来的消息在调用模型前交给它
            _deliver_parent_messages(ui)

            # ── 取样 ──
            streamed, fatal = _stream_round(ui)
            if fatal is not None:
                # 压到地板仍装不下：本轮没有任何结果变量可用，直接结束整个 agent_loop。
                result = fatal
                break
            raw_text, tool_calls, round_usage, gathered = streamed
            _record_round_usage(ui, round_usage)

            if state.stop_flag:
                _save_interrupted_reply(raw_text, gathered)
                result = AgentResult("cancelled", "用户停止生成。")
                break

            # ── 解析 ──
            clean_text = _strip_thinking_tags(raw_text)

            # ── 执行 ──
            if tool_calls and _output_cut_short(gathered):
                cut_calls += 1
                _refuse_cut_tool_calls(ui, tool_calls, gathered, clean_text)
                if cut_calls >= _MAX_CUT_TOOL_CALLS:
                    result = _cut_tool_calls_result(ui, cut_calls)
                    break
                continue
            if tool_calls:
                cut_calls = 0
                _run_tool_calls(ui, tool_calls, gathered, clean_text)
                _maybe_inject_repair(ui, tool_calls)
                continue

            # ── 闸门：纯文本回复，先过完成闸门，再渲染 Markdown 并结束 ──
            if not clean_text:
                if not lost_tool_call_retried and _announced_tool_call(gathered):
                    lost_tool_call_retried = True
                    _ask_to_redo_tool_call(ui, gathered)
                    continue
                result = _empty_reply_result(ui, gathered, round_i)
                break
            # 子 Agent 正要结束时主 Agent 又发来消息：这段回答留进历史，接着处理消息
            if _deliver_parent_messages(ui, gathered, clean_text):
                continue
            # 主 Agent：还有没收回的后台子 Agent 时先提醒一次（合并会改项目文件，要排在验证闸门前）
            clean_text, rerun, children_result = _child_agents_gate(ui, clean_text)
            if rerun:
                continue
            missed, rerun = _goal_gate(ui, gathered, clean_text)
            if rerun:
                continue
            result, clean_text, rerun = _completion_gate(ui, clean_text)
            if rerun:
                continue
            if children_result is not None and result.status == "completed":
                result = children_result
            result, clean_text, rerun, finish_views = _finish_hooks_gate(ui, result, clean_text)
            if rerun:
                continue
            result, clean_text, rerun, stop_views = _stop_hooks_gate(ui, result, clean_text)
            if rerun:
                continue
            finish_views = finish_views + stop_views
            result, clean_text = _settle_goal(result, clean_text, missed)
            final_msg = _build_ai_message(gathered, clean_text, [])
            if finish_views:
                # 最后一次没通过、不再交回：钩子那几行随回答落盘，重画历史照样画
                final_msg.additional_kwargs["lingxi_hooks"] = finish_views
            state.chat_history.append(final_msg)
            if clean_text:
                ui.render_final_markdown(clean_text)
            # 最终回答已进历史 → 清 render_log（同中间轮）。不清的话收尾（存盘、写运行记录）
            # 期间切回来，历史画一遍、重放 render_log 又画一遍，回答显示两次
            from . import session as _session
            _session.seal_render_log()
            logger.info(f"回复完成: {clean_text[:100]}...")
            break

        # 保存不再在这里做：`agent_loop` 的 finalize 会连同结束记录一次存盘，
        # 正常/取消/异常/提前返回四条路径共用同一次保存。留在这里的话，
        # 只有成功路径会存，而异常路径恰恰是最需要留下记录的。

    except Exception as e:
        result = _report_loop_error(ui, e)

    if state.stop_flag:
        return AgentResult("cancelled", "用户停止生成。"), clean_text
    return result, clean_text


def _run_claude_code(ui):
    """Claude Code 模式：直接调 CLI，返回本轮结果。"""
    # 知识库(RAG)模式不支持 Claude Code：CLI 没有 search_knowledge、也不吃 RAG
    # 提示词——放行等于变回完整编码 agent，静默绕过知识库约束。明确拦下。
    if getattr(state, "rag_mode", False):
        ui.show_message(
            "\n知识库模式不支持 Claude Code 模型（它走本地 CLI、无法使用知识库检索）。"
            "请在顶栏换一个 API 模型，或切回「编码」模式再用 Claude Code。\n",
            "ai_msg")
        return AgentResult("failed", "知识库模式不支持 Claude Code。")
    result = _claude_code_loop(ui)
    if state.stop_flag:
        return AgentResult("cancelled", "用户停止生成。")
    if not isinstance(result, AgentResult):
        return AgentResult("failed", "Claude Code 未返回有效运行结果。")
    return result


_READ_ONLY_TOOLS = {"read_file", "read_files", "explore", "run_code", "search_files", "search_in_file", "list_directory", "find_definition",
                    "find_references", "code_map", "git_diff", "git_status", "git_log", "git_show", "related_files", "search_chats",
                    "find_tests", "query_table", "fetch_url", "web_search"}


def _repeating_tool_call(history, window=15):
    """最近 window 次工具调用里，有没有同一个调用（工具名 + 参数完全一样）反复出现。

    只读的查看类调用重复 3 次、其它（跑命令、跑测试……改完再跑一遍是正常的）重复 4 次才算。
    返回 (工具名, 次数)，没有返回 None。"""
    import json as _json
    calls = [tc for m in history for tc in (getattr(m, "tool_calls", None) or []) if isinstance(tc, dict)]
    counts = {}
    for tc in calls[-window:]:
        try:
            args = _json.dumps(tc.get("args") or {}, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            args = str(tc.get("args"))
        key = (tc.get("name") or "", args)
        counts[key] = counts.get(key, 0) + 1
    worst = None
    for (name, _args), n in counts.items():
        if n >= (3 if name in _READ_ONLY_TOOLS else 4) and (worst is None or n > worst[1]):
            worst = (name, n)
    return worst


def _check_round_limit(ui, round_i):
    """轮次上限：模型持续返回 tool_calls 时主循环没有自然终点，触顶就停下来说明情况。

    触顶返回 limit_reached 结果，否则 None。
    每轮重读 config（而不是 import 时定长），设置里改完保存即生效（热更新）、测试也好 patch。
    **0 = 不限**（用户在设置里显式关掉了刹车）。
    """
    from . import config as _cfg_mod
    from . import session as _session
    # 会话自己的上限优先（只读探索子代理按快 / 中 / 彻底三档设），没有才用设置里的
    _max_rounds = getattr(_session.current_session(), "max_rounds", None)
    if _max_rounds is None:
        _max_rounds = getattr(_cfg_mod, "AGENT_MAX_ROUNDS", 100)
    if not (_max_rounds > 0 and round_i >= _max_rounds):
        return None
    # 把结论写进 chat_history（而不是只弹 UI 提示）——否则用户接着发消息时，模型看不到
    # 上一轮"被截断"这件事，会以为自己顺利做完了。
    # 跑满不等于打转：大仓库里的正常任务也会跑满。只有真在重复同一个调用时才说"卡住了"，
    # 否则一律说"在接着干、可以继续"——以前一律说"可能陷入了循环"，把做到九成的活说成了失败。
    _repeat = _repeating_tool_call(state.chat_history)
    if _repeat:
        _name, _times = _repeat
        _msg = (f"⚠️ 已达单次交互轮次上限（{_max_rounds} 轮），自动停下。"
                f"最近几轮在重复同样的操作（{_name} 用一模一样的参数调了 {_times} 次），像是卡住了："
                "建议换个说法、补充线索或把任务拆小再提。")
    else:
        _msg = (f"⚠️ 已达单次交互轮次上限（{_max_rounds} 轮），自动停下，任务还没做完。"
                f"点结果卡上的「继续任务」可以接着做（再给 {_max_rounds} 轮）；"
                "上限在设置 → 高级里改，0 = 不限。")
    logger.warning(f"agent_loop 触顶 {_max_rounds} 轮，强制停止（{'重复调用' if _repeat else '未见重复'}）")
    state.chat_history.append(AIMessage(content=_msg))
    ui.show_message(f"\n{_msg}\n", "tool_result")
    from . import session as _session
    _session.seal_render_log()          # 已进历史：切回时只由历史画一次
    return AgentResult("limit_reached", _msg)


def _stream_round(ui):
    """取样：一次全流式调用，实时显示思考过程 + 收集 tool_calls。

    返回 ((raw_text, tool_calls, round_usage, gathered), None)；
    上下文压缩到底仍然溢出时返回 (None, 失败结果)。
    Ollama 解析错误自动重试两次，其余异常照常抛给调用方。
    """
    retries = 0
    overflow_retries = 0
    while True:
        try:
            raw_text, tool_calls, round_usage, gathered = _stream_with_tools(ui)
            return (raw_text, tool_calls, round_usage, gathered), None
        except _ContextOverflowError as of_err:
            # provider 明确说超窗了。原样重试必然再溢出——收紧预算档位，让下一次
            # _prepare_stream_history 压得更狠，然后重发。封顶 _MAX_OVERFLOW_RETRIES：
            # 收紧到地板还溢出说明不是历史长度的问题（比如单条消息本身就超窗），
            # 再试下去只是烧钱，把原始错误交给用户。
            overflow_retries += 1
            if overflow_retries > _MAX_OVERFLOW_RETRIES:
                logger.error(f"上下文溢出，收紧 {_MAX_OVERFLOW_RETRIES} 次后仍失败: {of_err}")
                ui.show_retry(
                    "对话超出模型上下文窗口，自动压缩后仍然放不下。"
                    "请新建对话，或换一个上下文窗口更大的模型。"
                )
                return None, AgentResult("failed", f"上下文压缩后仍然溢出: {of_err}")
            state.overflow_squeeze = int(getattr(state, "overflow_squeeze", 0) or 0) + 1
            logger.warning(
                f"上下文溢出，收紧档位 → {state.overflow_squeeze}，压缩后重试"
                f"（{overflow_retries}/{_MAX_OVERFLOW_RETRIES}）"
            )
            ui.show_message("\n⚠️ 超出上下文窗口，正在压缩历史后重试…\n", "tool_result")
        except Exception as stream_err:
            retries += 1
            err_msg = str(stream_err)
            if retries <= 2 and ("XML syntax error" in err_msg or "ResponseError" in err_msg):
                logger.warning(f"Ollama 解析错误，第 {retries} 次重试: {err_msg[:100]}")
                ui.show_message(f"\n⚠️ 模型输出格式异常，正在重试({retries}/2)...\n", "tool_result")
            else:
                raise


_USAGE_KEYS = ("input", "output", "total", "cache_read", "cache_write", "reasoning")


def _record_round_usage(ui, round_usage):
    """本轮用量进运行账本 + 会话累计，并通知 UI。

    两处口径不同：账本**保留未知**（没上报的缓存字段记 None，不能当成零命中），
    会话累计和底栏只加已知数（显示要整数）。轮数无论用量是否可得都要记——
    花费主要由轮数驱动，一次没拿到 usage 的往返照样花了钱。
    """
    from . import run_records as _rr
    from . import session as _session
    sess = _session.current_session()
    usage = round_usage if isinstance(round_usage, dict) else {}
    ledger = getattr(sess, "run_ledger", None)
    if ledger is not None:
        ledger.record_usage(usage, model=_rr._model_of(sess))
    sess.run_round_index = int(getattr(sess, "run_round_index", 0) or 0) + 1
    _record_cache_drop(sess, usage)

    known = {key: value for key, value in usage.items()
             if key in _USAGE_KEYS and type(value) is int and value >= 0}
    if not known.get("total"):
        return
    for key, value in known.items():
        state.session_token_usage[key] = state.session_token_usage.get(key, 0) + value
    display = dict.fromkeys(_USAGE_KEYS, 0)
    display.update(known)
    ui.show_token_usage(state.session_token_usage.copy(), display)
    # 缓存命中率进日志：prompt caching 省的是钱不是 token（命中部分照样计进
    # input，只是按约 10% 计费），不单独打出来就完全看不见有没有生效。
    _cr, _inp = known.get("cache_read"), known.get("input")
    _hit = f"，缓存命中 {_cr}（{_cr * 100 // _inp}%）" if _cr and _inp else ""
    _reason = known.get("reasoning")
    _think = f"，思考 {_reason}" if _reason else ""
    logger.info(f"Token 用量 - 输入: {known.get('input', '未知')}, 输出: {known.get('output', '未知')}, "
                f"总计: {known.get('total', '未知')}{_hit}{_think}")


def _record_cache_drop(sess, usage):
    """命中率骤降、但发送前比对没发现前缀变化 → 记一条"服务端侧"的疑似失效。"""
    from .cache_fingerprints import cache_drop
    from .run_ledger import record_cache_event
    previous = getattr(sess, "cache_last_usage", None)
    sess.cache_last_usage = dict(usage)
    record_cache_event(sess, cache_drop(
        previous, usage, round_index=int(getattr(sess, "run_round_index", 0) or 0),
        prefix_changed=bool(getattr(sess, "cache_prefix_changed", False))))


def _strip_thinking_tags(raw_text):
    """去掉正文里内联的 <think>/<thought> 段。"""
    return re.sub(r"<think>.*?</think>|<thought>.*?</thought>", "", raw_text, flags=re.DOTALL).strip()


def _save_interrupted_reply(raw_text, gathered):
    """被中断，保存已有内容（保留 thinking blocks 以便回传）。"""
    msg = _build_ai_message(gathered, _strip_thinking_tags(raw_text), [])
    if msg.content:          # 正文、思考块都还没出来就停了：不存一条空回复
        state.chat_history.append(msg)


_MAX_CUT_TOOL_CALLS = 3


def _refuse_cut_tool_calls(ui, tool_calls, gathered, clean_text):
    """输出额度用完、工具调用写到一半：一个都不执行，逐个回「没执行」，请模型分段重来。

    LangChain 用宽松的部分 JSON 解析，半截参数也是合法调用：write_file 会把前半个文件写盘并回「成功」。
    同一轮里靠前的调用可能是完整的，但分不清断在哪一个，一起退回最稳。"""
    from langchain_core.messages import ToolMessage
    names = [tc["name"] for tc in tool_calls]
    logger.warning(f"工具调用写到一半被截断（输出额度用完），没有执行: {names}")
    state.chat_history.append(_build_ai_message(gathered, clean_text, tool_calls))
    if clean_text:
        ui.render_final_markdown(clean_text, speak=False)
    from . import session as _session
    _session.seal_render_log()
    for tc in tool_calls:
        state.chat_history.append(ToolMessage(
            content=(f"未执行 `{tc['name']}`：上一条回复到了输出长度上限，工具调用的参数被截断，内容不完整，"
                     "所以这一轮的调用都没有执行。请重新调用，把内容拆小：写长文件先用 write_file 写第一段，"
                     "再用 append_file 一段一段接着写；改文件一次只改一处。"),
            tool_call_id=tc["id"]))
    try:
        ui.show_message(f"\n⚠️ 工具调用（{'、'.join(dict.fromkeys(names))}）写到一半就到了输出长度上限，"
                        "没有执行，已请模型拆小重来\n", "tool_result")
    except Exception:
        pass


def _cut_tool_calls_result(ui, times):
    """连着几次都写不完：停下来告诉用户，别一直重试到轮数上限。"""
    ui.show_retry(f"模型连续 {times} 次把工具调用写到一半就用尽了输出额度（max_tokens），都没有执行。"
                  "可关掉「思考」开关、把任务拆小后重试，或换更高额度的模型。")
    return AgentResult("failed", f"工具调用连续 {times} 次被输出长度上限截断，没有执行。")


def _run_tool_calls(ui, tool_calls, gathered, clean_text):
    """执行：把带工具调用的这一轮 AI 消息固化进历史，再依次执行工具。"""
    logger.info(f"工具调用: {[tc['name'] for tc in tool_calls]}")
    # 用 _build_ai_message 构造 AIMessage，保留 thinking blocks 供下轮回传
    ai_msg = _build_ai_message(gathered, clean_text, tool_calls)
    state.chat_history.append(ai_msg)
    if clean_text:
        # 中间轮：只渲染 markdown，不朗读（朗读留给最终回复）
        ui.render_final_markdown(clean_text, speak=False)
    # 该轮 AI 已固化到 chat_history → 清 render_log（切回靠 _redraw_chat 画它）
    from . import session as _session
    _session.seal_render_log()

    # 同一轮有多个【只读无副作用】工具 → 先并行 invoke 取结果（IO 并行提速），
    # 再按 tool_calls 原顺序串行渲染 + append（保证不交错、ToolMessage 顺序对）。
    # 混入写类 / 需确认 / 改状态的工具，或 Plan / 遥控模式，一律走串行（现状）。
    # 判定逻辑抽到 streaming._can_parallel（与 PARALLEL_SAFE_TOOLS/_parallel_invoke
    # 集中一处、可单元测）。注意它不要求 args 非空——带默认参数的只读工具用 {} 调也合法。
    from .streaming import _parallel_invoke, _can_parallel
    _pre = _parallel_invoke(tool_calls) if _can_parallel(tool_calls) else {}
    for i, tc in enumerate(tool_calls):
        if state.stop_flag:
            break
        _execute_tool(tc, ui, _preinvoked=_pre.get(i))
    if tool_calls and all(tc.get("name") in _BOOKKEEPING_TOOLS for tc in tool_calls):
        _nudge_bookkeeping_round()


# 只记进度、不干活的工具。整轮只调了它们，就白跑了一次往返：密钥打码那次 68 轮里有 7 轮是这样。
# 系统提示词早就说了"同一轮里发多个调用"，DeepSeek 照样单发；对刚收到的工具结果它更上心
_BOOKKEEPING_TOOLS = frozenset({"set_step_status", "update_plan"})
_BOOKKEEPING_HINT = ("\n\n（这一轮只更新了进度。之后把进度更新和这一步的第一个动作放在同一轮一起发——"
                     "先 set_step_status，再读 / 改 / 跑，不用单独占一轮。）")


def _nudge_bookkeeping_round():
    """在这一轮最后那条工具结果后面补一句提醒（只给模型看：界面上的结果已经显示过了）。"""
    from langchain_core.messages import ToolMessage
    last = state.chat_history[-1] if state.chat_history else None
    if isinstance(last, ToolMessage) and isinstance(last.content, str):
        state.chat_history[-1] = last.model_copy(update={"content": last.content + _BOOKKEEPING_HINT})
    elif isinstance(last, ToolMessage) and isinstance(last.content, list):
        # 带图的结果（截图直接给了模型）：提醒接在文字块后面
        state.chat_history[-1] = last.model_copy(update={
            "content": list(last.content) + [{"type": "text", "text": _BOOKKEEPING_HINT}]})


def _maybe_inject_repair(ui, tool_calls):
    """自动修复循环：工具失败后注入诊断 + 重试提示。

    当 run_tests / check_code 等返回失败时，自动注入一条 HumanMessage
    提示模型诊断原因并重新调用工具，最多修复 _MAX_REPAIR_ROUNDS 轮。
    """
    if state.stop_flag or state.agent_mode == "plan":
        return
    try:
        from .verification import check_repair_allowed, inject_repair_prompt
        _verification = _session_mod.current_session().verification
        for tc in reversed(tool_calls):
            tool_name = tc.get("name", "")
            tool_id = tc.get("id", "")
            # 从 chat_history 找刚执行的 ToolMessage
            tool_output = ""
            for msg in reversed(state.chat_history):
                if (hasattr(msg, "tool_call_id")
                        and msg.tool_call_id == tool_id):
                    tool_output = msg.content or ""
                    break
            allowed, _reason = check_repair_allowed(
                _verification, tool_name, tool_output,
            )
            if allowed:
                prompt = inject_repair_prompt(_verification)
                from . import task_state as _ts
                repair_msg = _ts.tag_internal_message(
                    HumanMessage(content=prompt), kind="repair"
                )
                state.chat_history.append(repair_msg)
                try:
                    ui.show_message(
                        "\n⚠️ 验证失败，正在自动诊断并尝试修复…\n",
                        "tool_result",
                    )
                except Exception:
                    pass
                break  # 每轮最多注入一条修复提示
    except Exception as _re_err:
        logger.debug(f"修复循环检查异常（已忽略）: {_re_err}")


def _announced_tool_call(gathered) -> bool:
    """这一轮的结束原因是"要调用工具"，却没解析出任何可执行的调用（工具名缺失或不存在）。"""
    meta = getattr(gathered, "response_metadata", None) or {}
    reason = meta.get("finish_reason") or meta.get("stop_reason") or ""
    return reason in ("tool_calls", "tool_use", "function_call")


def _ask_to_redo_tool_call(ui, gathered):
    """请模型把工具调用重发一次。原来这种情况被当成"连接被中断"、整轮失败——
    编码任务做到一半莫名其妙地挂掉，提示还是错的（评测里约 3% 的运行这样结束）。
    这条失败的回复不进历史，所以补一条提示再重来不会留下没配对结果的工具调用。"""
    from . import task_state as _ts
    names = [tc.get("name") or "（空）"
             for tc in list(getattr(gathered, "tool_calls", None) or [])
             + list(getattr(gathered, "invalid_tool_calls", None) or [])]
    logger.warning(f"模型声明要调用工具但没有可执行的调用（给出的工具名: {names or '无'}），请它重来一次")
    hint = ("上一条回复表示要调用工具，但没有收到可识别的工具调用"
            + (f"（工具名 {'、'.join(names)} 不存在）" if names else "（工具名缺失）")
            + "。请按工具列表里的名字重新调用，或者直接给出回答。")
    state.chat_history.append(_ts.tag_internal_message(HumanMessage(content=hint), kind="repair"))
    try:
        ui.show_message("\n⚠️ 没收到可识别的工具调用，已请模型重来一次\n", "tool_result")
    except Exception:
        pass


def _empty_reply_result(ui, gathered, round_i):
    """这一轮没收到正文：提示用户并返回失败结果。

    两种成因要分开报，否则全甩锅"连接被中断"会误导：
     ① 输出额度耗尽(stop_reason=max_tokens / finish_reason=length)：reasoning
        模型思考太长把 max_tokens 吃光，根本没轮到吐正文。raw_text 只装正文不装
        思考，于是为空。F12 表现：output 顶在 max_tokens、状态却是"成功"。
     ② 真·空流：服务端 / 代理 idle 超时切断，一个 chunk 都没来。
    """
    stop_reason = ""
    try:
        _meta = getattr(gathered, "response_metadata", {}) or {}
        stop_reason = _meta.get("stop_reason") or _meta.get("finish_reason") or ""
    except Exception:
        stop_reason = ""
    if _output_cut_short(gathered):
        _had_think = bool(_extract_thinking(gathered))
        ui.show_retry(
            "模型把本轮输出额度（max_tokens）用尽了"
            + ("（深度思考占满，没轮到输出正文）" if _had_think else "")
            + "。可关掉「思考」开关、把问题拆细后重试，或换更高额度的模型。"
        )
        logger.warning(
            f"第 {round_i+1} 轮 output 到达 max_tokens（stop_reason={stop_reason}），"
            f"无正文，疑似思考耗尽额度"
        )
    else:
        ui.show_retry(
            "连接被中断（服务端或代理在思考期间关闭了连接）。"
            "请重试，或换一个模型。"
        )
        logger.warning(
            f"第 {round_i+1} 轮流结束但未收到任何内容（stop_reason={stop_reason or '空'}），"
            f"疑似服务端 idle timeout 中断"
        )
    return AgentResult("failed", f"模型未返回正文（结束原因: {stop_reason or '空流'}）。")


def _goal_gate(ui, gathered, clean_text) -> tuple:
    """/goal：模型想收工时，程序自己跑一遍用户给的那条检查命令。返回 (没达到、也不再继续的原因, 要不要接着跑)。

    排在验证闸门前面：目标命令就是测试的话，跑过就算验证过了。"""
    sess = _session_mod.current_session()
    goal = sess.goal
    if not goal or state.stop_flag or getattr(state, "agent_mode", "act") == "plan" or getattr(state, "rag_mode", False):
        return "", False
    from . import goals, hooks
    if goals.still_passed(goal, state.chat_history):
        return "", False
    if not goal["over"] and goal["runs"] >= goals.LIMIT:           # 最后一次通过了，又被别的检查交回去改过：次数用完了，不再跑
        goal["over"], goal["passed_at"] = "达到过，之后又改过，核对的次数用完了没再核对", None
    if goal["over"]:
        return goal["over"], False
    hooks.begin_tool_call()
    try:
        run = goals.check(goal, state.chat_history)
    finally:
        views = hooks.end_tool_call()[0]
    if run.outcome in (hooks.OK, hooks.STOPPED) or state.stop_flag:
        return "", False
    if goal["over"]:
        return goal["over"], False
    from . import task_state as _ts
    state.chat_history.append(_build_ai_message(gathered, clean_text, []))           # 它这次说的话留着：下一次才知道自己试过什么
    msg = _ts.tag_internal_message(HumanMessage(content=(
        f"[目标还没达到]\n程序跑了 `{goal['command']}`，{run.status()}：\n\n{hooks._mask(hooks._tail(run.text(), hooks.MODEL_OUTPUT_CHARS)) or '（没有输出）'}\n\n"
        f"接着修（第 {goal['runs']} / {goals.LIMIT} 次）。上一次的改法没解决的话，先弄清原因再动手，不要换着花样重试同一个办法。确实过不了就说清楚卡在哪。")), kind="hook")
    msg.additional_kwargs["lingxi_hooks"] = views
    state.chat_history.append(msg)
    return "", True


def _settle_goal(result, clean_text, missed) -> tuple:
    """这一轮真要结束了：目标达到了没有，写在回答最前面。"""
    sess = _session_mod.current_session()
    goal = sess.goal
    if not goal or state.stop_flag:                      # 核对到一半点了停止：目标留着，点「继续任务」接着算
        return result, clean_text
    sess.goal = None
    if not goal["runs"]:
        return result, clean_text
    if goal["passed_at"] is not None:
        return result, f"目标达到了：`{goal['command']}` 通过（核对了 {goal['runs']} 次）。\n\n{clean_text or ''}"
    why = missed or "没达到"
    return AgentResult("unverified", f"目标没达到：{goal['command']} 没通过，{why}"), f"目标没达到：`{goal['command']}` 还没通过，{why}。\n\n{clean_text or ''}"


def _stop_hooks_gate(ui, result, clean_text):
    """回答结束前的钩子（Stop）：排在完成前检查之后，主会话每次想结束都跑（子 Agent 跑 SubagentStop）。

    退出码 2 / JSON {"decision": "block"} = 要求接着做：带原因插一条内部消息交回模型，封顶 2 次；
    还要求就允许结束、回复前面写一句（结果状态不变：这不是验证）。返回同 `_finish_hooks_gate`。"""
    sess = _session_mod.current_session()
    if state.stop_flag or getattr(sess, "is_subagent", False):
        return result, clean_text, False, []
    from . import hooks
    v = sess.verification
    handbacks = int(v.get("stop_hook_handbacks") or 0)
    hooks.begin_tool_call()
    try:
        blocked, detail = hooks.stop(handbacks, clean_text)
    except Exception as e:
        logger.warning(f"回答结束前的钩子没跑完（按放行处理）: {e}")
        blocked, detail = [], ""
    views = hooks.end_tool_call()[0]
    if not blocked or state.stop_flag:
        return result, clean_text, False, views
    if handbacks < hooks.FINISH_MAX_HANDBACKS:
        v["stop_hook_handbacks"] = handbacks + 1
        from . import task_state as _ts
        msg = _ts.tag_internal_message(HumanMessage(content=(
            "[回答结束前的钩子要求接着做]\n"
            "你刚才想结束这一轮，但项目设置的钩子要求接着做：\n\n"
            + detail
            + f"\n\n请按上面的要求接着做（第 {handbacks + 1} / {hooks.FINISH_MAX_HANDBACKS} 次交回）。"
              "确实做不了的话，说明原因后再结束。"
        )), kind="hook")
        msg.additional_kwargs["lingxi_hooks"] = views
        state.chat_history.append(msg)
        return result, clean_text, True, []
    names = "、".join(f"「{r.name}」" for r in blocked)
    clean_text = (f"回答结束前的钩子{names}还要求接着做（已经交回 {handbacks} 次，不再交回）。\n\n"
                  + (clean_text or ""))
    return result, clean_text, False, views


def _deliver_parent_messages(ui, gathered=None, clean_text=None) -> bool:
    """子 Agent 的信箱里有主 Agent 发来的消息就取出来，作为一条内部消息放进历史。返回取到没有。

    gathered 给了表示子 Agent 本来要结束：先把这段回答留进历史，消息接在后面再跑一轮。"""
    sess = _session_mod.current_session()
    inbox = getattr(sess, "parent_inbox", None)
    if not getattr(sess, "is_subagent", False) or not inbox:
        return False
    messages = []
    while inbox:
        try:
            messages.append(inbox.popleft())
        except IndexError:
            break
    if not messages:
        return False
    if gathered is not None:
        state.chat_history.append(_build_ai_message(gathered, clean_text or "", []))
    from . import task_state as _ts
    text = "[主 Agent 发来的消息]\n" + "\n\n".join(messages)
    state.chat_history.append(_ts.tag_internal_message(HumanMessage(content=text), kind="parent"))
    ui.show_message(f"\n📨 收到主 Agent 的消息（{len(messages)} 条）\n", "tool_result")
    return True


def _child_agents_gate(ui, clean_text):
    """主 Agent 想结束这一轮、还有后台子 Agent 没收回。返回 (clean_text, rerun, 结果或 None)。

    第一次：提醒去 agent_status 等结果收回，或 stop_agent 停掉，再跑一轮。
    再结束：在跑的停掉、都不合并、隔离区保留，这一轮记为 unverified 并在回答最前面写明——
    没经主 Agent 过目的改动不在它结束之后悄悄合进项目。"""
    sess = _session_mod.current_session()
    if getattr(sess, "is_subagent", False) or not getattr(sess, "child_agents", None) \
            or state.stop_flag:
        return clean_text, False, None
    from . import subagent
    pending = subagent.uncollected(sess)
    if not pending:
        return clean_text, False, None
    verification = sess.verification
    if not verification.get("children_prompted"):
        verification["children_prompted"] = True
        listed = "\n".join(
            f"- {r.agent_id}：{'在跑' if not r.finished else '已结束、结果没收回'}（{r.task[:60]}）"
            for r in pending)
        from . import task_state as _ts
        state.chat_history.append(_ts.tag_internal_message(HumanMessage(content=(
            "[内部提醒]\n你还有子 Agent 没收回：\n" + listed
            + "\n\n结束前用 agent_status(wait_seconds=...) 等它们跑完并收回结果"
              "（完成的会合并回项目），或用 stop_agent 停掉不要的。"
              "直接结束的话它们会被停掉，改动不合并。")), kind="gate"))
        ui.show_message("\n⚠️ 还有子 Agent 没收回，正在提醒…\n", "tool_result")
        return clean_text, True, None
    lines = subagent.abandon_uncollected(sess)
    reason = "有子 Agent 没收回，改动没有合并：\n" + "\n".join(f"- {line}" for line in lines)
    return f"{reason}\n\n{clean_text or ''}", False, AgentResult("unverified", reason)


def _completion_gate(ui, clean_text):
    """闸门：模型给出纯文本、想结束时核对验证义务。返回 (result, clean_text, rerun)。

    有未验证的改动且还没催过：注入一条内部验证要求，rerun=True 让主循环再跑一轮。
    已经催过仍有缺口（或 Plan 模式 / 已停止）：允许结束，结果记为 unverified，
    缺口写在回复最前面。闸门自身出错同样记为 unverified，不当作已验证。
    """
    result = AgentResult("completed")
    try:
        from .verification import get_verification_gaps as _v_gaps
        _cur_sess = _session_mod.current_session()
        _verification = _cur_sess.verification
        _gaps = _v_gaps(_verification)
        if _gaps:
            result = AgentResult("unverified", "\n".join(_gaps))
        if _gaps and not state.stop_flag and getattr(state, "agent_mode", "act") != "plan":
            if not _verification.get("gate_prompted"):
                _verification["gate_prompted"] = True
                _gap_msg = (
                    "[内部验证要求]\n"
                    "你刚才试图结束任务，但本轮改动尚未完成验证：\n"
                    + "\n".join(f"- {g}" for g in _gaps)
                    + "\n\n请继续调用合适的工具验证。若验证不可用或失败，"
                      "允许最终结束，但必须明确说明原因和风险。"
                )
                ui.show_message("\n⚠️ 检测到改动尚未完成验证，正在继续检查…\n", "tool_result")
                from . import task_state as _ts
                gate_msg = _ts.tag_internal_message(
                    HumanMessage(content=_gap_msg), kind="gate"
                )
                state.chat_history.append(gate_msg)
                return result, clean_text, True
            clean_text = (
                "验证仍未完整完成：\n"
                + "\n".join(f"- {g}" for g in _gaps)
                + "\n\n"
                + (clean_text or "")
            )
    except Exception as _ge:
        result = AgentResult("unverified", f"验证闸门检查失败: {_ge}")
        logger.warning(result.reason)
        clean_text = f"{result.reason}\n\n{clean_text}"
    return result, clean_text, False


def _finish_hooks_gate(ui, result, clean_text):
    """「说完成之前」的钩子：模型想结束、而这一轮改过文件时跑。返回 (result, clean_text, rerun, 钩子行)。

    没通过且还没交回满 2 次：把脚本输出作为内部要求交给模型，rerun=True 再跑一轮。
    交回满了仍没通过：允许结束，结果记为 unverified，回复最前面照实写「完成前检查没通过」。
    子 Agent 不跑（改动合并回主项目后由主会话跑）；Plan / 知识库模式、已停止、这一轮没改文件也不跑。
    钩子行只在不再交回时返回（交回时随内部要求那条消息落盘）。"""
    sess = _session_mod.current_session()
    if (state.stop_flag or getattr(sess, "is_subagent", False)
            or getattr(state, "agent_mode", "act") == "plan" or getattr(state, "rag_mode", False)):
        return result, clean_text, False, []
    v = sess.verification
    if not v.get("dirty_files"):
        return result, clean_text, False, []
    from . import hooks
    handbacks = int(v.get("finish_hook_handbacks") or 0)
    hooks.begin_tool_call()
    try:
        failed, detail = hooks.before_finish(handbacks)
    except Exception as e:
        logger.warning(f"完成前检查的钩子没跑完（按通过处理）: {e}")
        failed, detail = [], ""
    views = hooks.end_tool_call()[0]
    if not failed or state.stop_flag:
        return result, clean_text, False, views
    if handbacks < hooks.FINISH_MAX_HANDBACKS:
        v["finish_hook_handbacks"] = handbacks + 1
        from . import task_state as _ts
        msg = _ts.tag_internal_message(HumanMessage(content=(
            "[完成前检查没通过]\n"
            "你刚才想结束这一轮，但项目设置的完成前检查（钩子）没通过：\n\n"
            + detail
            + f"\n\n请先修好再结束（第 {handbacks + 1} / {hooks.FINISH_MAX_HANDBACKS} 次交回）。"
              "确实修不了的话，说明原因后再结束。"
        )), kind="hook")
        msg.additional_kwargs["lingxi_hooks"] = views
        state.chat_history.append(msg)
        return result, clean_text, True, []
    names = "、".join(f"「{r.name}」" for r in failed)
    reason = f"完成前检查没通过：钩子{names}"
    if result.status == "unverified" and result.reason:
        reason = f"{result.reason}\n{reason}"           # 验证缺口也还在：两条都留着
    result = AgentResult("unverified", reason)
    clean_text = (f"完成前检查没通过：钩子{names}（已经交回修过 {handbacks} 次）。\n\n"
                  + (clean_text or ""))
    return result, clean_text, False, views


def _report_loop_error(ui, e):
    """主循环里未处理的异常：清掉思考指示、记日志、发通知、给用户一条简化错误，返回失败结果。"""
    ui.remove_thinking_indicator()
    logger.error(f"agent_loop 异常: {e}", exc_info=True)
    # Telegram 通知：agent 异常
    try:
        from .notify import notify as _notify
        _notify("error", "Agent 异常", str(e)[:300], "agent_error")
    except Exception:
        pass
    # 简化错误信息显示：说中文白话，英文原文只进上面的日志
    err_msg = str(e)
    from .llm_errors import describe
    try:
        is_ollama = MODEL_LIST[state.current_model_index][1] == "ollama"
    except Exception:
        is_ollama = False
    plain = describe(e)
    if is_ollama and ("XML syntax error" in err_msg or "ResponseError" in err_msg):
        display_err = "Ollama 模型输出格式异常"
    elif is_ollama and ("Connection" in err_msg or "refused" in err_msg):
        display_err = "无法连接 Ollama 服务"
    elif isinstance(e, ModelConfigError):
        display_err = plain              # 本身就是"去设置里填哪个 key"的完整一句，请求没发出去，没有英文原文
    elif plain:
        display_err = f"{plain}。英文原文记在日志里。"
    else:
        display_err = err_msg[:100]
    ui.show_retry(display_err)
    return AgentResult("failed", err_msg)
