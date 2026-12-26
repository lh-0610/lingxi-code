"""命令行无界面入口：`python main.py -p "任务" [--project 目录] [--model ...] [--mode ...] [--output ...]`。

不开窗口跑完一个任务就退出。main.py 认出 -p / --print 就直接交给这里，窗口代码一行都不导入；
用到浏览器、出 PDF 时才起一个不露面的 Electron（electron_app.py）。

和界面共用同一套东西，不另写逻辑：agent_loop（主循环、完成闸门、验证闭环、钩子）、会话对象、
运行记录与账本、权限判定（permission_modes.check_command / check_edit，界面确认卡也用它）。
区别只在三处：
- 审批：界面上要弹卡的操作，这里没人能答 → 拒绝，原因交给模型（headless.CliUI）。
- 不进会话列表：默认不落盘（Session.ephemeral）；--save 才存进去，界面侧栏里看得到、能接着聊。
- 不起标题、不推手机通知、不改界面下次默认的模型（Session.headless）。

退出码按终态区分（EXIT_CODES），文档见 docs/architecture/core.md「命令行无界面运行」。
"""
import argparse
import json
import os
import signal
import sys
import threading
import time

MODES = ("plan", "manual", "accept_edits", "auto", "bypass")
OUTPUTS = ("text", "json", "stream-json")
EXIT_CODES = {"completed": 0, "failed": 1, "unverified": 3, "limit_reached": 4, "cancelled": 130}
EXIT_USAGE = 2          # 参数不对、项目目录不存在、模型找不到或没配好（argparse 自己也用 2）
_MCP_WAIT_S = 60        # 配了 MCP 时开跑前最多等它连上这么久

_EPILOG = """\
权限（--mode，默认 manual）：
  plan          只调研给方案，不改东西（propose_plan 的方案就是这次的结果）
  manual        改文件、跑命令都要问 → 无界面时一律拒绝，只能读和查
  accept_edits  改文件放行；命令要问 → 拒绝
  auto          改文件、普通命令放行；危险命令、脚本改文件、Git 写、MCP、子 Agent 要问 → 拒绝
  bypass        全部放行（含删除 / 移动文件、危险命令），只在你信得过的目录里用
  要问的操作没人能答，就拒绝并把原因告诉模型，让它换个做法或在回复里说明。
  模型选 Claude Code 时按同名的 claude 权限模式跑（auto 用 claude 自己的判断规则），它拒绝的操作也列在 denied 里。

退出码：0 完成 · 1 失败 · 2 参数 / 配置不对 · 3 改了但没验证 · 4 到轮数上限 · 130 被 Ctrl+C 停下
"""


def build_parser():
    ap = argparse.ArgumentParser(
        prog="python main.py", description="灵犀 Code 无界面运行：不开窗口，跑完一个任务就退出。",
        epilog=_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-p", "--print", dest="prompt", required=True, metavar="任务",
                    help="要做的任务；写 - 从标准输入读")
    ap.add_argument("--project", default=None, metavar="目录", help="项目目录（默认当前目录）")
    ap.add_argument("--add-dir", action="append", default=[], metavar="目录",
                    help="这次运行里也当项目内对待的文件夹，可以写几次；在界面上给这个项目加过的附加目录自动算在内")
    ap.add_argument("--model", default="", metavar="名字",
                    help="模型显示名或 model_id（可以只写一段）；默认和界面一样：上次用的，没有就是设置里的默认模型")
    ap.add_argument("--mode", choices=MODES, default="manual", help="权限模式，见下（默认 manual）")
    ap.add_argument("--output", choices=OUTPUTS, default="text",
                    help="text：只打印最终回复；json：结束时打印一个对象；stream-json：每个事件一行 JSON")
    ap.add_argument("--save", action="store_true",
                    help="把这次会话存进会话列表（界面侧栏里看得到、能接着聊）；默认不存")
    ap.add_argument("--max-rounds", type=int, default=None, metavar="N",
                    help="这次最多跑几轮（默认用设置里的 agent_max_rounds；0 = 不限）")
    ap.add_argument("--verbose", action="store_true", help="运行日志也打到标准错误（默认只打警告）")
    return ap


def wants_cli(argv) -> bool:
    """main.py 用：命令行里有 -p / --print 就走无界面，不加载窗口。"""
    return any(a in ("-p", "--print") or a.startswith("--print=") or (a.startswith("-p") and len(a) > 2
               and not a.startswith("--")) for a in argv)


def _utf8(stream):
    # Windows 控制台默认 GBK：中文回复、✅ 之类会 UnicodeEncodeError，跑完了却打印失败
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _quiet_console_logging(verbose: bool):
    """paths.py 的日志同时打到文件和标准错误；无界面运行默认只让警告上标准错误，日志文件照旧。"""
    import logging
    for handler in logging.getLogger().handlers:
        if type(handler) is logging.StreamHandler:
            handler.setLevel(logging.INFO if verbose else logging.WARNING)


def _pick_model(hint: str):
    """--model → MODEL_LIST 下标。先按显示名 / model_id 精确认（models.resolve_model_ref），再按片段找。
    没给就用 agent 启动时选好的（和界面同一套：上次用的 → default_model_id → 能直接用的）。"""
    from src import agent, models
    if not hint:
        return agent.state.current_model_index, ""
    idx = models.resolve_model_ref(hint, model_list=models.MODEL_LIST)
    if idx >= 0:
        return idx, ""
    low = hint.lower()
    for i, (name, _mtype, model_id, _) in enumerate(models.MODEL_LIST):
        if low in name.lower() or low in str(model_id).lower():
            return i, ""
    names = "、".join(m[0] for m in models.MODEL_LIST)
    return -1, f"没有匹配 {hint!r} 的模型。可选：{names}"


def _wait_mcp(err):
    """配了 MCP 服务就等它连上（最多 _MCP_WAIT_S 秒）：agent 启动时在后台连，不等的话第一轮
    模型看不到 MCP 工具（界面上用户打字的工夫通常已经连上了）。"""
    from src import agent, config, plugins
    if not (getattr(config, "MCP_ENABLED", True) and (getattr(config, "MCP_SERVERS", None) or any(p.servers for p in plugins.active()))):
        return
    thread = getattr(agent, "MCP_INIT_THREAD", None)
    if thread is not None and thread.is_alive():
        thread.join(_MCP_WAIT_S)
        if thread.is_alive():
            err.write(f"MCP 服务 {_MCP_WAIT_S} 秒还没连上，先不等了（连上之后的轮次能用）。\n")


def _final_reply(ui, sess, start: int) -> str:
    """最终回复：agent 渲染成最终回答的那段；没有（失败 / 停下）就取这次运行里最后一条
    不带工具调用的回复。带工具调用的中间回复（"我先看看文件"）不算回答。"""
    if ui.final_text:
        return ui.final_text.strip()
    from src.headless import _message_text
    for msg in reversed((sess.chat_history or [])[start:]):
        if type(msg).__name__ == "AIMessage" and not getattr(msg, "tool_calls", None):
            text = _message_text(msg).strip()
            if text:
                return text
    return ""


def _result_object(args, sess, ui, result, start, project, model, elapsed, forced):
    from src import headless
    snap = sess.last_result or {}
    evidence = snap.get("evidence") or {}
    status = result.status
    return {
        "type": "result",
        "status": status,
        "reason": result.reason,
        "exit_code": EXIT_CODES.get(status, 1),
        "reply": _final_reply(ui, sess, start),
        "changed_files": list(evidence.get("changed_files") or []),
        # 每条检查的结构化证据（命令、工作目录、退出码、状态、是否已过期），和结果卡同一份
        "validation": list(evidence.get("validation_runs") or []),
        "pending_verification": snap.get("pending_verification"),
        "denied": list(ui.denials),
        "usage": headless.ledger_summary(sess),
        "run_id": snap.get("run_id") or None,
        "session_id": getattr(sess, "current_session_id", None) if args.save else None,
        "saved": bool(snap.get("saved")) if args.save else False,
        "project": project,
        "mode": args.mode,
        "model": model,
        "seconds": round(elapsed, 1),
        "forced_exit": forced,
    }


def _usage_line(usage) -> str:
    if not usage:
        return ""
    parts = [f"{usage.get('rounds') or 0} 轮"]
    for key, label in (("input", "输入"), ("cache_read", "命中"), ("output", "输出")):
        if usage.get(key) is not None:
            parts.append(f"{label} {usage[key]}")
    cost = usage.get("cost")
    if isinstance(cost, dict) and cost.get("amount") is not None:
        parts.append(f"{cost.get('amount'):.4f} {cost.get('currency') or ''}".strip())
    return " · ".join(parts)


class _Printer:
    """按 --output 把事件写出去。stream-json 写标准输出（一行一个）；text 把进度写标准错误。"""

    def __init__(self, mode, out, err):
        self.mode, self.out, self.err = mode, out, err
        self._lock = threading.Lock()

    def _line(self, stream, text):
        with self._lock:
            try:
                stream.write(text + "\n")
                stream.flush()
            except Exception:
                pass

    def event(self, ev):
        if self.mode == "stream-json":
            self._line(self.out, json.dumps(ev, ensure_ascii=False, default=str))
        elif self.mode == "text":
            kind = ev.get("type")
            if kind == "assistant":
                for call in ev.get("tool_calls") or []:
                    brief = ", ".join(f"{k}={str(v)[:40]!r}" for k, v in (call.get("args") or {}).items())
                    self._line(self.err, f"· {call.get('name')}({brief[:120]})")
            elif kind == "permission_denied":
                self._line(self.err, f"⛔ 已拒绝（需要确认）：{ev.get('what')}"
                           + ("（参数已被钩子改写）" if ev.get("rewrite") else ""))
            elif kind == "hook_stop":
                self._line(self.err, f"⏹ {ev.get('text')}")
            elif kind == "hook" and (ev.get("failed") or ev.get("note")):
                note = f" → {ev['note']}" if ev.get("note") else ""
                self._line(self.err, f"⚓ 钩子「{ev.get('name')}」（{ev.get('event')}）{ev.get('status')}{note}")
            elif kind == "retry":
                self._line(self.err, f"↻ {str(ev.get('text') or '').strip()[:200]}")

    def result(self, obj):
        if self.mode == "text":
            reply = obj["reply"] or f"（没有回复：{obj['reason'] or obj['status']}）"
            self._line(self.out, reply)
            tail = [f"终态 {obj['status']}"]
            if obj["reply"] and obj["status"] != "completed" and obj.get("reason"):
                tail.append(str(obj["reason"])[:200])      # 有回复也要说清为什么不是 completed（钩子要求结束……）
            usage = _usage_line(obj.get("usage"))
            if usage:
                tail.append(usage)
            if obj["changed_files"]:
                tail.append(f"改了 {len(obj['changed_files'])} 个文件")
            if obj["denied"]:
                tail.append(f"拒绝了 {len(obj['denied'])} 次需要确认的操作")
            self._line(self.err, "— " + " · ".join(tail))
        elif self.mode == "json":
            self._line(self.out, json.dumps(obj, ensure_ascii=False, indent=2, default=str))
        else:
            self._line(self.out, json.dumps(obj, ensure_ascii=False, default=str))


def main(argv=None, *, stdout=None, stderr=None, shutdown: bool = True) -> int:
    """跑一个任务，返回退出码。shutdown：结束时停掉所有后台命令、关语言服务器和 MCP（进程要退出了）；
    测试里在同一进程连跑几次时传 False（本会话的后台命令和浏览器照样在每次结束时收掉）。"""
    args = build_parser().parse_args(argv)
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    for stream in (out, err):
        _utf8(stream)
    prompt = sys.stdin.read() if args.prompt == "-" else args.prompt
    prompt = (prompt or "").strip()
    if not prompt:
        err.write("任务是空的。\n")
        return EXIT_USAGE
    project = os.path.abspath(args.project or os.getcwd())
    if not os.path.isdir(project):
        err.write(f"项目目录不存在：{project}\n")
        return EXIT_USAGE
    if args.max_rounds is not None and args.max_rounds < 0:
        err.write("--max-rounds 不能是负数。\n")
        return EXIT_USAGE
    # 别的代码 print 出来的东西改道到标准错误：json / stream-json 的标准输出要能直接解析
    real_stdout = sys.stdout
    sys.stdout = err
    try:
        return _run(args, prompt, project, out, err, shutdown)
    finally:
        sys.stdout = real_stdout


def _extra_dirs(given, project) -> tuple[tuple, str]:
    """--add-dir 给的：(能用的 realpath, 哪个不行、为什么)。规矩和界面上加的一样；已经算在内的不算错。"""
    from src import projects
    have, new = projects.extra_roots(project), []
    for path in given:
        real = os.path.realpath(os.path.abspath(path))
        if real in have:
            continue
        if why := projects.extra_dir_problem(project, real, have):
            return (), f"--add-dir {path}：{why}"
        have.append(real)
        new.append(real)
    return tuple(new), ""


def _hold_ctrl_c():
    """收尾（关浏览器、停后台命令、写结果）几秒钟里又按的 Ctrl+C 先不理：打断了会剩下没关的东西，结果也写不出来。
    收尾卡住了还能走：第三次照旧打断。返回原来的处理方式。"""
    if threading.current_thread() is not threading.main_thread():
        return None
    presses = []

    def on(_sig, _frame):
        presses.append(1)
        if len(presses) >= 3:
            raise KeyboardInterrupt
    return signal.signal(signal.SIGINT, on)


def _run(args, prompt, project, out, err, shutdown) -> int:
    t0 = time.time()
    from src import paths  # noqa: F401  先把日志配好，再调安静
    _quiet_console_logging(args.verbose)
    from src import headless
    from langchain_core.messages import HumanMessage, SystemMessage
    from src import agent, models, roles, state
    from src import permission_modes as _pm
    from src import session as _session
    from src import task_state as _ts
    from src.agent_result import AgentResult

    idx, problem = _pick_model(args.model)
    if problem:
        err.write(problem + "\n")
        return EXIT_USAGE
    issues = models.get_model_config_issues(idx)
    if issues:
        err.write("模型还不能用：" + "；".join(issues) + "\n")
        return EXIT_USAGE
    extra, problem = _extra_dirs(args.add_dir, project)
    if problem:
        err.write(problem + "\n")
        return EXIT_USAGE
    name, mtype, model_id, _ = models.MODEL_LIST[idx]
    model = {"name": name, "id": model_id, "type": mtype}
    _wait_mcp(err)

    printer = _Printer(args.output, out, err)
    sess = _session.Session()
    sess.headless = True
    sess.ephemeral = not args.save
    _pm.apply(sess, args.mode)
    sess.project, sess.extra_dirs = project, extra
    sess.current_model_index = idx
    if args.max_rounds is not None:
        sess.max_rounds = args.max_rounds
    state.current_project = project      # 进程级：这个进程只跑这一个任务

    # 任务写成 /命令：自带的（/review、/init……）、自己的、项目的、插件的，和窗口里一样展开成全文再发。
    # /compact、/plan 这些是窗口里的动作，这里没有对应的事可做
    # 窗口里展开前有列表、气泡上有标签；这里什么都看不到，所以用了哪一条、从哪来的，写到标准错误和 init 事件里
    from src import slash_commands as _sc
    typed = _sc.split_input(prompt)
    command = _sc.find(typed[0]) if typed else None
    used = None
    if command is not None and not command.body:
        err.write(f"/{command.name} 是窗口里的命令，命令行里用不了。\n")
        return EXIT_USAGE
    if command is not None:
        if command.source == _sc.SOURCE_PROJECT:
            # 项目里的同名文件不顶替别处的：拿它对别人的仓库跑 /review（或者自己的 /严审、插件的 /audit）时，被审的那一方
            # 不能把要求换掉。窗口里项目的盖过「我的」是看得见的（列表里写着来源），这里看不见
            wanted = typed[0].lower()
            others = [c for c in (*_sc._load_dir(_sc.mine_dir(), _sc.SOURCE_MINE), *_sc.SHIPPED, *_sc.plugin_commands())
                      if c.name.lower() == wanted or _sc._short(c) == wanted]
            if others:
                err.write(f"项目里有一个同名的 /{command.name}（{command.path}），这里没有用它，用的是别处的那份。要用项目里的，把它的内容直接当任务传进来。\n")
                command = others[0]
        whose = {_sc.SOURCE_BUILTIN: "灵犀自带的", _sc.SOURCE_PROJECT: "这个项目里的", _sc.SOURCE_MINE: "我的", _sc.SOURCE_PLUGIN: "插件带的"}.get(command.source, command.source)
        err.write(f"/{command.name} 是{whose}命令" + (f"（{command.path}）" if command.path else "") + "，展开成一段话发给模型。\n")
        used = {"name": command.name, "source": command.source, "path": command.path}
        prompt = _sc.expand(command, typed[1])

    prev_ui = state.ui_ref
    prev_bound = _session.get_bound()
    _session.bind_thread(sess)
    try:
        user_msg = _ts.tag_user_message(HumanMessage(content=prompt))
        sess.chat_history = [SystemMessage(content=roles.get_system_prompt()), user_msg]
        _ts.sync_user_requests(sess)
    finally:
        _session.restore_bound(prev_bound)
    _session.register(sess)
    start = len(sess.chat_history)
    ui = headless.CliUI(sess, on_event=printer.event)
    state.ui_ref = ui
    printer.event({"type": "init", "project": project, "extra_dirs": _session.extra_roots(sess), "model": model, "mode": args.mode,
                   "save": bool(args.save), **({"command": used} if used else {})})

    def _work():
        _session.bind_thread(sess)
        sess.is_generating = True
        sess.thread = sess.last_worker = threading.current_thread()
        sess.role_snapshot = roles.capture_active_role()    # 同界面：本轮人格开跑时定下
        try:
            return agent.agent_loop(ui)
        finally:
            sess.is_generating = False
            sess.thread = None
            sess.role_snapshot = None
            _session.unbind_thread()

    def _interrupt():
        sess.stop_flag = True
        ui.emit({"type": "interrupted"})
        err.write("\n收到 Ctrl+C，正在停下这一轮（写运行记录、关浏览器、停后台命令）……再按一次立即退出。\n")
        err.flush()

    forced, before = False, None
    try:
        try:
            result = headless.run_in_worker(_work, name="cli-agent", on_interrupt=_interrupt)
            before = _hold_ctrl_c()
        except KeyboardInterrupt:
            before = _hold_ctrl_c()
            forced = True
            result = AgentResult("cancelled", "强制退出：没等这一轮收尾，运行记录可能没写完。")
        except Exception as e:
            before = _hold_ctrl_c()
            result = AgentResult("failed", f"{type(e).__name__}: {e}")
        if not isinstance(result, AgentResult):
            result = AgentResult("failed", f"Agent 未返回有效运行结果: {result!r}")
        ui.sync_history()
        headless.cleanup_side_effects(sess)
        obj = _result_object(args, sess, ui, result, start, project, model, time.time() - t0, forced)
        printer.result(obj)
        return obj["exit_code"]
    finally:
        if shutdown:
            headless.shutdown_services()
        elif before is not None:                 # 进程还接着用（测试）才放回去；要退出的一直管到退完
            signal.signal(signal.SIGINT, before)
        state.ui_ref = prev_ui
        if sess.key:
            _session.drop(sess.key)
