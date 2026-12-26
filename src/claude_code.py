"""Claude Code 模式：通过 subprocess 调用本地 `claude` CLI。

跟其它模型走 langchain stream 不一样——Claude Code 不能多轮，要手动把
之前的对话拼成大 prompt，再让 CLI 一次性吐 stream-json 事件回来解析。
"""
import json as _json
import os
import signal
import subprocess
import tempfile
import threading as _threading
import time

from langchain_core.messages import HumanMessage, AIMessage, SystemMessage

from . import state, win_rights
from .paths import logger
from . import config
# 两个名字现在由 agent_loop 的统一收尾调用；这里保留导入是因为既有测试按模块属性
# patch 它们（monkeypatch.setattr(claude_code, "save_session", ...)）。
from .memory import save_session, maybe_generate_session_title  # noqa: F401
from .roles import get_external_agent_context, get_current_role_name
from .agent_result import AgentResult


def _kill_proc_tree(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            return
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        return
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


# 灵犀的权限模式 → claude 的 --permission-mode。claude -p 没有人可问，「要问」的操作它一律拒绝。
# 手动用 default 不用新版改的名字 manual：新旧 CLI 都认 default（2.1.273 实测两个都收）
_CLI_MODES = {"plan": "plan", "manual": "default", "accept_edits": "acceptEdits", "auto": "auto"}


def _build_claude_cmd(*, mode, skip_permissions, model, system_prompt_file, extra_dirs=()):
    """构造 claude CLI 参数列表（纯函数，便于测权限映射）。

    mode 是会话现在的权限模式（permission_modes.current）。以前除了计划一律给 acceptEdits：手动模式
    写着「改文件前先问你」，claude 却直接改了；跳过权限确认也没真的放开命令。
      计划         → plan：只读探索、不改源文件（内核级强制）
      手动         → default：改文件、跑命令都要问 → 没人能答，claude 自己拒绝
      接受编辑     → acceptEdits：自动批准编辑和常见文件命令，其它命令拒绝
      自动         → auto：由 claude 自己的规则判断；配置开了 claude_code_skip_permissions 就全部放行
      跳过权限确认 → --dangerously-skip-permissions
    那个配置只管「自动」：它是全局的，不能把手动 / 接受编辑的会话也悄悄放开。

    **prompt 一律走 stdin、system prompt 走 --append-system-prompt-file**，命令行只留 flag +
    文件路径——避开 Windows CreateProcess ~32K 命令行长度限制（项目规则可达 40K + 记忆 +
    角色卡，内联到命令行必然可能超限、导致 Claude Code 启动失败）。--append-system-prompt-file
    是【追加】（保留 claude 自带编码提示），不像 --system-prompt 整个替换。
    """
    cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose"]
    if mode == "bypass" or (mode == "auto" and skip_permissions):
        cmd += ["--dangerously-skip-permissions"]
    else:
        cmd += ["--permission-mode", _CLI_MODES.get(mode, "default")]
    if model:
        cmd += ["--model", model]
    if system_prompt_file:
        cmd += ["--append-system-prompt-file", system_prompt_file]
    if extra_dirs:
        cmd += ["--add-dir", *extra_dirs]
    # 用户 prompt 不作位置参数，由调用方写进 stdin（claude -p 默认从 stdin 读文本 prompt）。
    return cmd


def _report_denials(ui, denials, mode) -> None:
    """claude 因为没人确认而拒绝的操作（result 事件的 permission_denials）：如实告诉用户。

    灵犀的确认卡管不到 claude 里面的工具，不说的话用户只看到「没改成」，不知道是权限模式拦的。"""
    items = [d for d in denials if isinstance(d, dict)] if isinstance(denials, list) else []
    if not items:
        return
    from . import permission_modes as _pm
    shown = []
    for d in items:
        args = d.get("tool_input") if isinstance(d.get("tool_input"), dict) else {}
        target = str(args.get("file_path") or args.get("command") or args.get("path") or "")
        tool = str(d.get("tool_name") or "?")
        shown.append(f"{tool} {target[:80]}".strip())
        if hasattr(ui, "note_denial"):            # 命令行 -p：记进结果的 denied
            ui.note_denial(f"Claude Code 的 {tool}", target, mode)
    more = f" 等 {len(shown)} 个" if len(shown) > 3 else ""
    ui.show_message(
        f"\n（{_pm.label(mode)}下 Claude Code 没法停下来问你，需要确认的操作被它直接拒绝了："
        f"{'；'.join(shown[:3])}{more}。要放行，把权限模式换成「接受编辑」或「自动」再发一次。）\n", "ai_msg")


def _mode_unsupported(text: str, mode: str) -> str:
    """装的 claude 太旧、不认这个权限模式：说清楚怎么办。不是这种错返回空串。"""
    if "--permission-mode" not in text or "invalid" not in text.lower():
        return ""
    from . import permission_modes as _pm
    return (f"装的 Claude Code CLI 不支持{_pm.label(mode)}（--permission-mode {_CLI_MODES.get(mode, 'default')}），"
            "这次没有运行。升级 claude，或换一个权限模式。")


def claude_code_loop(ui) -> AgentResult:
    """通过 Claude Code CLI 处理消息；外部工具验证不可观测，不自动认定完成。"""
    if state.stop_flag:
        return AgentResult("cancelled", "用户停止生成。")

    # 构造带历史的 prompt（claude -p 不支持多轮，要手动拼）
    def _msg_text(msg):
        c = msg.content
        if isinstance(c, list):
            texts = [p["text"] for p in c if isinstance(p, dict) and p.get("type") == "text"]
            return texts[0] if texts else ""
        return c

    def _msg_has_images(msg):
        c = msg.content
        if isinstance(c, list):
            return any(isinstance(p, dict) and p.get("type") in ("image_url", "image") for p in c)
        return False

    history_parts = []
    last_user_msg = ""
    for msg in state.chat_history:
        if isinstance(msg, SystemMessage):
            continue
        if isinstance(msg, HumanMessage):
            text = _msg_text(msg)
            history_parts.append(f"[用户]: {text}")
            last_user_msg = text
        elif isinstance(msg, AIMessage) and msg.content:
            history_parts.append(f"[你之前的回复]: {msg.content}")

    if not last_user_msg:
        return AgentResult("failed", "Claude Code 没有可处理的用户文本。")

    # 检查最新用户消息是否包含图片
    has_images = False
    for msg in reversed(state.chat_history):
        if isinstance(msg, HumanMessage):
            has_images = _msg_has_images(msg)
            break

    # 如果有多轮历史，把之前的对话作为上下文拼进去
    if len(history_parts) > 1:
        context = "\n\n".join(history_parts[:-1])
        full_prompt = f"以下是我们之前的对话：\n\n{context}\n\n现在请继续回复用户的最新消息：\n\n{last_user_msg}"
    else:
        full_prompt = last_user_msg

    display_name = get_current_role_name() or "Claude Code"
    ui.show_message("\n", "spacer")
    ui.show_message(f"{display_name}\n", "ai_label")
    # Claude Code 的 -p 模式没有受支持的图片传入方式，明确告知而非静默丢弃图片。
    if has_images:
        ui.show_message("（注：Claude Code 模式暂不支持图片输入，本条仅按文本处理）\n", "ai_msg")
    ui.show_message(f"等待{display_name}回复...\n", "thinking_indicator")

    logger.info(f"Claude Code 调用: {last_user_msg[:100]}")

    # 心跳计时（提前定义，避免 Popen 异常时 NameError）
    heartbeat_stop = _threading.Event()
    heartbeat_started = False
    proc = None
    sys_prompt_file = None
    try:
        # 精简上下文：只给角色/项目规则/记忆，不注入灵犀自己的工具说明（claude 有自己的
        # 工具，注入会让它调用不存在的工具）。Plan/Act 的只读约束交给 --permission-mode 强制。
        # 写进临时文件用 --append-system-prompt-file 传，prompt 走 stdin —— 避开 32K 命令行限制。
        system_prompt = get_external_agent_context()
        if system_prompt:
            _tf = tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", prefix="lingxi_cc_sys_",
                delete=False, encoding="utf-8")
            _tf.write(system_prompt)
            _tf.close()
            sys_prompt_file = _tf.name
        from . import permission_modes as _pm
        from . import session as _session
        mode = _pm.current(_session.current_session())
        cmd = _build_claude_cmd(
            mode=mode,
            skip_permissions=config.CLAUDE_CODE_SKIP_PERMISSIONS,
            model=config.CLAUDE_CODE_MODEL,
            system_prompt_file=sys_prompt_file,
            extra_dirs=_session.extra_roots(),
        )
        stdin_data = full_prompt   # 用户 prompt 一律走 stdin，绝不进命令行

        # 在项目根/worktree 里跑 claude CLI，和其它工具的 cwd 语义一致；
        # 否则它会落到灵犀进程的启动目录（可能是 exe 所在处），无视当前项目。
        from .tools_common import _project_cwd
        run_cwd = _project_cwd() or None

        proc = win_rights.popen(
            cmd, env=win_rights.env_for(None, run_cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            cwd=run_cwd,
            start_new_session=(os.name != "nt"),
        )
        try:
            if stdin_data:
                proc.stdin.write(stdin_data)
            proc.stdin.close()
        except OSError:
            pass        # 它一起来就退出了（比如不认某个参数）：原因在它的输出里，往下照常读

        stream_start = time.time()

        def _heartbeat():
            while not heartbeat_stop.is_set():
                elapsed = int(time.time() - stream_start)
                ui.update_thinking_indicator(f"{display_name}思考中... ({elapsed}s)\n")
                heartbeat_stop.wait(1)

        hb = _threading.Thread(target=_heartbeat, daemon=True)
        hb.start()
        heartbeat_started = True

        # 解析 stream-json 事件
        full_text = ""
        thinking_tokens = 0   # CLI 只上报思考 token 估算，不返回思维链原文
        diagnostic_lines = []
        outcome = AgentResult("failed", "Claude Code 未返回最终 result 事件。")
        indicator_removed = False
        # 运行账本：CLI 自己拼提示词、自己跑工具，这里只能从事件流里如实记账。
        _ledger = getattr(_session.current_session(), "run_ledger", None)
        _cli_tools = {}      # tool_use_id → 工具名：结果事件只带 id，不带名字
        for line in proc.stdout:
            if state.stop_flag:
                _kill_proc_tree(proc)
                break
            line = line.strip()
            if not line:
                continue
            try:
                event = _json.loads(line)
            except _json.JSONDecodeError:
                diagnostic_lines.append(line)
                continue

            etype = event.get("type")

            # 思考阶段：CLI 持续上报思考 token 估算（但不返回思维链原文）
            if etype == "system" and event.get("subtype") == "thinking_tokens":
                thinking_tokens = max(thinking_tokens, event.get("estimated_tokens", 0) or 0)
                continue

            # 首个"内容"事件才撤掉等待指示——思考阶段保留心跳，让用户看到在思考
            if not indicator_removed and etype in ("assistant", "user", "result"):
                indicator_removed = True
                heartbeat_stop.set()
                ui.remove_thinking_indicator()

            if etype == "assistant":
                # 助手消息（包含文本/工具调用）
                msg = event.get("message", {})
                for block in msg.get("content", []):
                    btype = block.get("type")
                    if btype == "text":
                        text = block.get("text", "")
                        full_text += text
                        ui.show_message(text, "ai_msg")
                    elif btype == "thinking":
                        # 思考内容。注意：claude CLI 默认不返回思维链原文，
                        # 只给一个带 signature 的空 thinking 块 + thinking_tokens 计数。
                        # 此时 thinking == ""，显示"已思考"活动而非静默留白。
                        thinking = block.get("thinking", "")
                        if thinking:
                            ui.show_message(f"{thinking}\n", "think_msg")
                        elif block.get("signature") or thinking_tokens:
                            n = f"约 {thinking_tokens} tokens" if thinking_tokens else "思维链未公开"
                            ui.show_message(
                                f"💭 已思考（{n}）—— Claude CLI 未返回思维链原文\n",
                                "think_msg",
                            )
                    elif btype == "redacted_thinking":
                        # 加密脱敏的思考块（安全原因），同样给可见标记而非留白
                        ui.show_message("💭 已思考（内容已脱敏）\n", "think_msg")
                    elif btype == "tool_use":
                        # 工具调用
                        tool_name = block.get("name", "?")
                        tool_input = block.get("input", {})
                        input_preview = _json.dumps(tool_input, ensure_ascii=False)[:80]
                        ui.show_message(f"\n🔧 {tool_name}  {input_preview}\n", "tool_tag")
                        if _ledger is not None:
                            _ledger.record_tool(tool_name, 0)
                            _cli_tools[block.get("id")] = tool_name
            elif etype == "user":
                # 工具结果
                msg = event.get("message", {})
                for block in msg.get("content", []):
                    if block.get("type") == "tool_result":
                        result = block.get("content", "")
                        if isinstance(result, list):
                            result = " ".join(r.get("text", "") for r in result if isinstance(r, dict))
                        preview = str(result)[:200]
                        ui.show_message(f"{preview}\n", "tool_result")
                        _name = _cli_tools.get(block.get("tool_use_id"))
                        if _ledger is not None and _name:
                            # 次数在 tool_use 时已记，这里只补字数
                            _ledger.record_tool(_name, len(str(result)), calls=0)
            elif etype == "result":
                subtype = event.get("subtype", "")
                _report_denials(ui, event.get("permission_denials"), mode)
                if subtype == "success" and event.get("is_error") is False:
                    outcome = AgentResult("unverified", "Claude Code 已结束，但外部工具的验证结果无法核实。")
                elif subtype in {"error_max_turns", "error_max_budget_usd"}:
                    outcome = AgentResult("limit_reached", f"Claude Code 达到运行上限: {subtype}")
                else:
                    reason = event.get("errors") or event.get("result") or subtype or "未知结果"
                    outcome = AgentResult("failed", f"Claude Code 失败: {reason}")
                # 提取 Claude Code 返回的 token 用量
                usage_data = event.get('usage')
                usage_data = usage_data if isinstance(usage_data, dict) else {}
                input_t = usage_data.get('input_tokens', 0) or 0
                output_t = usage_data.get('output_tokens', 0) or 0
                total_t = input_t + output_t
                if _ledger is not None:
                    # CLI 不上报缓存命中和思考分项：如实记未知，**不填 0**——填 0 会被
                    # 读成"一次都没命中"，把这条路径的缓存表现彻底藏起来。
                    # 轮数用 num_turns：一次 CLI 调用里面是好几轮往返。
                    _ledger.record_usage(
                        {"input": usage_data.get('input_tokens'),
                         "output": usage_data.get('output_tokens')},
                        rounds=event.get('num_turns'))
                if total_t > 0:
                    round_usage = {'input': input_t, 'output': output_t, 'total': total_t}
                    state.session_token_usage['input'] += input_t
                    state.session_token_usage['output'] += output_t
                    state.session_token_usage['total'] += total_t
                    ui.show_token_usage(state.session_token_usage.copy(), round_usage)
                    logger.info(f"Token 用量 - 输入: {input_t}, 输出: {output_t}, 总计: {total_t}")

        heartbeat_stop.set()
        if not indicator_removed:
            ui.remove_thinking_indicator()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _kill_proc_tree(proc)
            proc.wait(timeout=5)

        if proc.returncode != 0 and not state.stop_flag:
            err = "\n".join(diagnostic_lines).strip()
            if not err:
                err = f"Claude Code exited with code {proc.returncode}"
            err = _mode_unsupported(err, mode) or err
            logger.error(f"Claude Code 错误: {err}")
            ui.show_message(f"\n{err}\n", "ai_msg")
            outcome = AgentResult("failed", err)

        clean_text = full_text.strip()
        if clean_text:
            state.chat_history.append(AIMessage(content=clean_text))
            logger.info(f"Claude Code 回复完成: {clean_text[:100]}...")

        # 保存与标题生成由 agent_loop 的统一收尾负责（本函数只从那里被调用）。
        # 各自再做一遍的话，一次 Claude Code 运行会起两个标题生成线程、白花一次模型调用；
        # 而且那次保存发生在结束记录写入之前，等于先存一份"还在跑"的快照。
        if state.stop_flag:
            return AgentResult("cancelled", "用户停止生成。")
        return outcome

    except FileNotFoundError:
        heartbeat_stop.set()
        ui.remove_thinking_indicator()
        ui.show_message("\n未找到 claude 命令，请确认 Claude Code CLI 已安装\n", "ai_msg")
        logger.error("claude 命令未找到")
        return AgentResult("failed", "未找到 claude 命令。")
    except Exception as e:
        if heartbeat_started:
            heartbeat_stop.set()
        ui.remove_thinking_indicator()
        logger.error(f"Claude Code 异常: {e}", exc_info=True)
        ui.show_retry(str(e)[:100])
        return AgentResult("cancelled" if state.stop_flag else "failed", str(e))
    finally:
        _kill_proc_tree(proc)
        if sys_prompt_file:
            try:
                os.remove(sys_prompt_file)   # 清理 system prompt 临时文件
            except OSError:
                pass
