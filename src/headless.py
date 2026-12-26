"""无界面跑 agent_loop 的公共部分：命令行 `main.py -p`（cli.py）和评测（scripts/evals/runner.py）共用。

- **线程与事件泵**（`run_in_worker`）：agent_loop 在 worker 线程跑，主线程等它、顺手做界面线程上排着的活（loop.py）。
- **浏览器和出 PDF**：交给一个不露面的 Electron（electron_app.py），用到才起；没有 Electron 时别的照常，用到那一步说明用不了。
- **收尾**（`cleanup_side_effects` / `shutdown_services`）：关浏览器、停后台命令、关语言服务器和 MCP。
- **无界面审批**（`CliUI`）：既当 agent_loop 的 ui，又当 `state.ui_ref`。要不要问人和界面确认卡用
  同一份判定（permission_modes.check_command / check_edit）；判到要问，没人能答，就拒绝并把原因交给模型。

本模块不 import 窗口代码。
"""
import os
import threading

from .paths import logger


def pump():
    """界面线程上排着的活做一轮（信号、定时器）。"""
    from .loop import loop
    loop.spin_once()


def run_in_worker(fn, *, name: str = "headless-agent", on_interrupt=None):
    """在 worker 线程跑 fn()，主线程等它结束、做界面线程上排着的活。

    返回 fn 的返回值；fn 抛的异常（含 KeyboardInterrupt 之类）原样在主线程抛出。
    Ctrl+C（主线程收到 KeyboardInterrupt）：第一次调 on_interrupt()（设停止标志），接着等 worker
    自己收尾——这样运行记录照常写完；再按一次（或没给 on_interrupt）不再等，KeyboardInterrupt 往外抛。
    """
    from . import paths
    box = {}
    # 数据根是线程本地的（Web 多用户 / 测试隔离）：带进 worker，会话、运行记录才落在调用方的数据根
    data_dir = getattr(paths._data_ctx, "dir", None)

    def _work():
        if data_dir:
            paths.set_data_dir(data_dir)
        try:
            box["result"] = fn()
        except BaseException as exc:        # 交回主线程统一抛
            box["error"] = exc

    worker = threading.Thread(target=_work, name=name, daemon=True)
    interrupted = False
    worker.start()
    while worker.is_alive():
        try:
            pump()
            worker.join(0.02)
        except KeyboardInterrupt:
            if interrupted or on_interrupt is None:
                raise
            interrupted = True
            on_interrupt()
    if "error" in box:
        raise box["error"]
    return box.get("result")


# ══════════════════════════════════════
# 收尾
# ══════════════════════════════════════

def cleanup_side_effects(sess):
    """一次运行结束：关掉浏览器、停掉这个会话起的后台命令。**主线程调。**

    不停的话模型起的 dev server 一直占着工作区（Windows 上临时目录删不掉），下一次运行
    还可能撞端口；浏览器不关，下一次运行会接着用上一次的页面。没用到浏览器就不
    导入它（sys.modules 里没有就说明没开过）。"""
    import sys
    page = sys.modules.get("src.browser.page")
    if page is not None:
        try:
            if page.is_browser_open():
                page.close_browser()
                pump()
        except Exception as e:
            logger.warning(f"关浏览器失败: {e}")
    stop_commands(sess)


def stop_commands(sess):
    """停掉这个会话起的后台命令。"""
    try:
        from . import background as _bg
        for snap in _bg.list_snapshots(owner_id=getattr(sess, "background_owner_id", None)):
            if snap.get("running") is not False:
                _bg.stop(snap["bg_id"], wait_timeout=5.0)
    except Exception as e:
        logger.warning(f"停后台命令失败: {e}")


def shutdown_services():
    """进程要退出了：停所有后台命令、关语言服务器和 MCP 子进程、关浏览器桥。各步互不影响。"""
    import sys
    steps = [("后台命令", lambda: __import__("src.tools", fromlist=["stop_all_background"])
              .stop_all_background(shutdown=True))]
    if "src.lsp_client" in sys.modules:
        steps.append(("语言服务器", lambda: sys.modules["src.lsp_client"].shutdown()))
    if "src.mcp_client" in sys.modules:
        steps.append(("MCP", lambda: sys.modules["src.mcp_client"].shutdown()))
    if "src.office_host" in sys.modules:
        steps.append(("Office 实例", lambda: sys.modules["src.office_host"].shutdown()))
    if "src.browser.bridge" in sys.modules:
        steps.append(("浏览器桥", lambda: sys.modules["src.browser.bridge"].shutdown()))
    if "src.electron_app" in sys.modules:
        steps.append(("Electron", lambda: sys.modules["src.electron_app"].stop()))
    for what, step in steps:
        try:
            step()
        except Exception as e:
            logger.debug(f"退出时关{what}失败（已忽略）: {e}")


def ledger_summary(sess):
    """运行账本的摘要：轮数、各类 token、费用、每个工具的调用次数和结果字数。

    比数 AIMessage 和 session_token_usage 更全：带缓存命中和思考 token，子 Agent / explore 的
    用量也并在里面。没有账本返回 None。未上报的分项保持 None，不填 0（见 run_ledger）。"""
    ledger = getattr(sess, "run_ledger", None)
    if ledger is None:
        return None
    from .config import MODEL_PRICING
    snap = ledger.snapshot(MODEL_PRICING)
    total = snap.get("total") or {}
    return {
        **{key: total.get(key) for key in ("rounds", "input", "output", "cache_read", "reasoning")},
        "tools": {name: dict(counts) for name, counts in (snap.get("tools") or {}).items()},
        "cache_breaks": len(snap.get("cache_breaks") or []),
        "cost": snap.get("cost"),
    }


# ══════════════════════════════════════
# 无界面的 UI：输出事件 + 审批
# ══════════════════════════════════════

_KIND_WHAT = {
    "git_write": "Git 写操作", "mcp": "调用 MCP 工具", "spawn_agents": "派出并行子 Agent",
    "browser": "这个浏览器操作", "http": "往外发这个请求", "admin": "用管理员权限跑命令",
}
_OP_WHAT = {"edit": "改文件", "copy": "复制文件", "delete": "删除文件", "move": "移动文件",
            "outside": "改项目外的文件"}


def what_command(command: str, kind: str = "command") -> str:
    """命令类的操作说成一句话，拒绝时用。"""
    return f"执行命令「{_short(command, 80)}」" if kind == "command" else _KIND_WHAT.get(kind, "这个操作")


def what_edit(path: str, op: str = "edit") -> str:
    shown = os.path.basename(path) if path and path != "(patch)" else "（补丁）"
    return f"{_OP_WHAT.get(op, '改文件')}「{shown}」"


TOOL_RESULT_EVENT_CHARS = 4000      # stream-json 里一条工具结果最多带这么多字


def _message_text(msg) -> str:
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text", "")) for b in content
                       if isinstance(b, dict) and b.get("type") == "text")
    return str(content or "")


def _short(text, limit=200) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


class CliUI:
    """命令行无界面运行的 UI：既是 agent_loop 的 ui，也是 `state.ui_ref`。

    - 事件：流式正文 / 思考、历史里新出现的消息（带工具调用的回复、工具结果）、重试、拒绝，
      交给 on_event（cli.py 按 --output 打印）。历史在每次 show_message 时同步——都在 worker 线程，
      顺序和实际发生的一致。
    - 审批：判定和界面确认卡共用（permission_modes.check_command / check_edit）。不用问的放行；
      要问的没人能答，拒绝并把原因交给模型（不停止这一轮，让它换个做法或在回复里说明）。
    - ask_user / propose_plan：故意不提供这两个方法，工具自己按"没有界面"处理（tools_ask._no_card_reason）。
    """

    bridge = None

    def __init__(self, sess, *, on_event=None):
        self.sess = sess
        self._on_event = on_event
        self._lock = threading.RLock()
        self._seen = len(sess.chat_history or [])
        self.final_text = ""
        self.denials: list[dict] = []
        self.retries = 0

    # ── 事件 ──
    def emit(self, event: dict):
        if self._on_event is None:
            return
        with self._lock:
            try:
                self._on_event(event)
            except Exception as e:      # 输出坏了（管道关了）不该把 agent 打断
                logger.debug(f"输出事件失败: {e}")

    def sync_history(self):
        """把历史里新出现的消息作为事件发出去：带工具调用的回复、工具结果。"""
        with self._lock:
            history = list(self.sess.chat_history or [])
            new, self._seen = history[self._seen:], len(history)
            names = {}
            for msg in history:
                for tc in getattr(msg, "tool_calls", None) or []:
                    if isinstance(tc, dict):
                        names[tc.get("id")] = tc.get("name")
            for msg in new:
                kind = type(msg).__name__
                if kind == "AIMessage":
                    calls = [{"id": tc.get("id"), "name": tc.get("name"), "args": tc.get("args") or {}}
                             for tc in (getattr(msg, "tool_calls", None) or []) if isinstance(tc, dict)]
                    self.emit({"type": "assistant", "text": _message_text(msg).strip(),
                               "tool_calls": calls})
                elif kind == "ToolMessage":
                    text = _message_text(msg)
                    call_id = getattr(msg, "tool_call_id", None)
                    self.emit({"type": "tool_result", "tool_call_id": call_id,
                               "name": names.get(call_id), "content": text[:TOOL_RESULT_EVENT_CHARS],
                               "truncated": len(text) > TOOL_RESULT_EVENT_CHARS})

    def show_message(self, text, tag: str = "ai_msg"):
        self.sync_history()
        text = "" if text is None else str(text)
        if not text:
            return
        if tag == "ai_msg":
            self.emit({"type": "text", "text": text})
        elif tag == "think_msg":
            self.emit({"type": "thinking", "text": text})
        elif tag == "hook_row":         # 钩子跑了一次（拦下 / 要求接着做 / 出错 / 改写了参数……）
            import json as _json
            try:
                view = _json.loads(text)
            except ValueError:
                return
            if isinstance(view, dict):
                self.emit({"type": "hook", **view})

    def render_final_markdown(self, markdown_text, speak: bool = True):
        self.sync_history()
        if speak:                       # speak=False 是带工具调用的中间轮
            self.final_text = str(markdown_text or "")

    def show_retry(self, error_text):
        self.retries += 1
        self.emit({"type": "retry", "text": str(error_text or "")})

    def show_token_usage(self, total_usage, round_usage=None):
        pass

    def remove_thinking_indicator(self):
        pass

    def update_thinking_indicator(self, text):
        pass

    def show_plan(self, items):
        self.emit({"type": "plan", "items": [dict(it) for it in (items or []) if isinstance(it, dict)]})

    # ── 审批 ──
    def _deny(self, what: str, target: str, mode: str, detail: str = "") -> tuple[bool, str]:
        from . import hooks as _hooks
        from . import permission_modes as _pm
        rewrite = _hooks.rewrite_note()
        if rewrite:                     # 参数被调用工具前的钩子改写过：和界面确认卡一样标出来
            detail = "；".join(p for p in (detail, "参数已被钩子改写") if p)
        record = {"what": what, "target": _short(target, 300), "mode": mode, "detail": detail}
        if rewrite:
            record["rewrite"] = rewrite
        self.denials.append(record)
        self.emit({"type": "permission_denied", **record})
        note = f"（{detail}）" if detail else ""
        how = "把要跑的命令写出来，请他以管理员身份打开终端自己跑" if what == _KIND_WHAT["admin"] else "用户可以换 --mode 重新运行"
        return False, (
            f"这是无界面运行（命令行 main.py -p），没有人能确认这一步。{_pm.label(mode)}下{what}要先问用户{note}，"
            "已自动拒绝。不要重试同样的操作：换一个不需要确认的做法；做不到就在最终回复里写明需要用户做什么"
            f"（{how}）。")

    def note_denial(self, what: str, target: str, mode: str) -> None:
        """外部程序（Claude Code CLI）自己拒绝的操作：和这里拒绝的记在一起，结果的 denied 里看得到。"""
        record = {"what": what, "target": _short(target, 300), "mode": mode, "detail": "Claude Code 自己拒绝"}
        self.denials.append(record)
        self.emit({"type": "permission_denied", **record})

    def confirm_command(self, command: str, kind: str = "command", tool: str = "",
                        stdin: str = "", browser_origin: str = "",
                        browser_consequential: bool = False,
                        browser_action: str = "") -> tuple[bool, str]:
        from . import permission_modes as _pm
        from . import session as _session
        sess = _session.current_session()
        chk = _pm.check_command(sess, command, kind=kind, tool=tool, stdin=stdin,
                                browser_consequential=browser_consequential)
        if chk.allowed:
            return True, ""
        target = command + (f"\n（标准输入 {len(stdin)} 字）" if stdin else "")
        what = what_command(command, kind)
        detail = ("危险操作" if chk.destructive
                  else f"脚本会改文件：{_short(chk.script_write_reason, 120)}" if chk.script_write else "")
        return self._deny(what, target, _pm.current(sess), detail)

    def confirm_edit(self, path: str, diff_text: str, op: str = "edit") -> tuple[bool, str]:
        from . import permission_modes as _pm
        from . import session as _session
        sess = _session.current_session()
        if _pm.check_edit(sess, path, op):
            return True, ""
        return self._deny(what_edit(path, op), path or "", _pm.current(sess),
                          "删除、移动和改项目外的文件只有 bypass 模式放行" if op in _pm.ALWAYS_ASK_PATH_OPS else "")
