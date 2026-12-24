"""无界面跑 agent_loop 的公共部分：命令行 `main.py -p`（cli.py）和评测（scripts/evals/runner.py）共用。

- **线程与事件泵**（`run_in_worker`）：agent_loop 在 worker 线程跑，主线程等它、顺手泵 Qt 事件。
  浏览器工具靠桥把操作投到主线程执行（browser/bridge.py），主线程必须有 QApplication 并一直处理事件。
- **浏览器和出 PDF 用哪个内核**（`choose_engine`，命令行一开始定）：有核对过的 Electron 就用它（electron_app.py，用到才起），
  这个进程里从头到尾没有 Qt；没有就照旧用 Qt。评测一直用 Qt。
- **用 Qt 时，用到浏览器才建 QApplication**（`request_qt_app`）：桥第一次要用时从 worker 线程叫醒主线程，
  主线程建一个 offscreen 的 QApplication 再放行。不用浏览器的任务从头到尾不碰 Qt 窗口代码。
- **收尾**（`cleanup_side_effects` / `shutdown_services`）：关浏览器、停后台命令、关语言服务器和 MCP。
- **无界面审批**（`CliUI`）：既当 agent_loop 的 ui，又当 `state.ui_ref`。要不要问人和界面确认卡用
  同一份判定（permission_modes.check_command / check_edit）；判到要问，没人能答，就拒绝并把原因交给模型。

本模块顶层不 import Qt、不 import 窗口代码。
"""
import os
import threading
import time

from .paths import logger

def choose_engine() -> str:
    """命令行一开始叫一次，在导入工具、浏览器那些之前：返回 "electron"、"qt" 或 "none"。只看文件在不在，不起任何东西。

    选了 Electron，这个进程里就不许再有 Qt（shell/no_qt.py），定时器、信号用自己的那套（loop_plain.py）。已经有人用上 Qt 的
    （测试、评测）不改。"""
    import sys
    if "src.loop" in sys.modules or "PySide6" in sys.modules:
        return "electron" if _plain_loop() is not None else "qt"
    from . import electron_app
    from importlib.util import find_spec
    found = bool(electron_app.usable())
    if not found and find_spec("PySide6") is not None:
        return "qt"
    from .shell import no_qt
    no_qt.install()
    if not found:
        return "none"                   # 两样都没有：别的照常做，用到浏览器、出 PDF 时说明用不了
    from . import pdf_web
    pdf_web.outside = electron_app.printer
    return "electron"


def _plain_loop():
    """用自己的界面线程时，要由主线程转的那个；用 Qt 的是 None。"""
    import sys
    mod = sys.modules.get("src.loop")
    return mod.loop if mod is not None and mod.PLAIN else None


# ══════════════════════════════════════
# Qt：用到浏览器时才建
# ══════════════════════════════════════

_QT_APP = None
_qt_request = threading.Event()     # worker 线程要 QApplication（浏览器第一次用）
_qt_ready = threading.Event()       # 主线程建好了（或建失败了，见 _qt_error）
_qt_error = ""
_pumping = False                    # 主线程正在 run_in_worker 里等 worker、泵事件


def qt_app():
    """无界面的 QApplication（offscreen），没有就建。**只在主线程调。**

    WebEngine 要求建 QApplication 之前就设好共享 OpenGL 上下文、登记 lxmedia: 协议（main.py 同一处理）。
    已经有一个（测试里、或 GUI 进程）就直接用它。"""
    global _QT_APP
    if _QT_APP is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
        # offscreen 平台自己找不到字体：不指过去的话 write_document 生成的 PDF 一个字都没有（实测）
        fonts = os.path.join(os.environ.get("WINDIR") or r"C:\Windows", "Fonts")
        if os.name == "nt" and os.path.isdir(fonts):
            os.environ.setdefault("QT_QPA_FONTDIR", fonts)
        from PySide6.QtCore import QCoreApplication, Qt
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None:
            QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
            try:
                from .browser import media as _media
                _media.register_scheme()
            except Exception as e:
                logger.debug(f"lxmedia 协议没登记上（不影响普通网页）: {e}")
            app = QApplication([])
        _QT_APP = app
    return _QT_APP


def request_qt_app():
    """浏览器桥第一次要用时调（任意线程）：返回 QApplication，不在无界面运行里返回 None。

    主线程直接建；worker 线程叫醒正在 `run_in_worker` 里泵事件的主线程去建，等它建好。
    没有主线程在泵事件（GUI 进程本来就有 QApplication、或别的场景）返回 None，调用方照旧。"""
    if _QT_APP is not None:
        return _QT_APP
    if threading.current_thread() is threading.main_thread():
        return qt_app()
    if not _pumping:
        return None
    _qt_request.set()
    from . import state
    while not _qt_ready.wait(0.1):
        if not _pumping or state.stop_flag:
            return None
    if _QT_APP is None:
        raise RuntimeError(f"无界面运行建不了浏览器要用的 Qt：{_qt_error}")
    return _QT_APP


def _serve_qt_request():
    global _qt_error
    if not _qt_request.is_set() or _qt_ready.is_set():
        return
    try:
        qt_app()
    except Exception as e:          # 没装 PySide6 / WebEngine 起不来：告诉等着的 worker，别让它干等
        _qt_error = f"{type(e).__name__}: {e}"
        logger.warning(f"无界面运行建 QApplication 失败: {_qt_error}")
    _qt_ready.set()


def pump(rounds: int = 30):
    """有 QApplication 时处理一会儿事件（关浏览器后让 deleteLater 落地）。没有就什么都不做。"""
    plain = _plain_loop()
    if plain is not None:
        plain.spin_once()
        return
    app = _QT_APP
    if app is None:
        import sys
        widgets = sys.modules.get("PySide6.QtWidgets")     # 别人建的（测试进程）也算；没导入过就肯定没有
        app = widgets.QApplication.instance() if widgets is not None else None
    if app is None:
        return
    for _ in range(rounds):
        app.processEvents()
        time.sleep(0.01)


def run_in_worker(fn, *, name: str = "headless-agent", on_interrupt=None, eager_qt: bool = False):
    """在 worker 线程跑 fn()，主线程等它结束并泵 Qt 事件（有 QApplication 时）。

    返回 fn 的返回值；fn 抛的异常（含 KeyboardInterrupt 之类）原样在主线程抛出。
    eager_qt：一开始就建 QApplication（评测：用例可能用浏览器，和以前一样先建好）。
    Ctrl+C（主线程收到 KeyboardInterrupt）：第一次调 on_interrupt()（设停止标志），接着等 worker
    自己收尾——这样运行记录照常写完；再按一次（或没给 on_interrupt）不再等，KeyboardInterrupt 往外抛。
    """
    global _pumping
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
    _pumping = True
    try:
        if eager_qt:
            qt_app()
        worker.start()
        while worker.is_alive():
            try:
                _serve_qt_request()
                app, plain = _QT_APP, _plain_loop()
                if app is not None:
                    app.processEvents()
                elif plain is not None:
                    plain.spin_once()
                worker.join(0.02)
            except KeyboardInterrupt:
                if interrupted or on_interrupt is None:
                    raise
                interrupted = True
                on_interrupt()
    finally:
        _pumping = False
    if "error" in box:
        raise box["error"]
    return box.get("result")


# ══════════════════════════════════════
# 收尾
# ══════════════════════════════════════

def cleanup_side_effects(sess):
    """一次运行结束：关掉浏览器、停掉这个会话起的后台命令。**主线程调。**

    不停的话模型起的 dev server 一直占着工作区（Windows 上临时目录删不掉），下一次运行
    还可能撞端口；浏览器不关，下一次运行会接着用上一次的页面。没用到浏览器就不 import
    WebEngine（sys.modules 里没有就说明没开过）。"""
    import sys
    page = sys.modules.get("src.browser.page")
    if page is not None:
        try:
            if page.is_browser_open():
                page.close_browser()
                pump()
        except Exception as e:
            logger.warning(f"关浏览器失败: {e}")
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
    "browser": "这个浏览器操作",
}
_OP_WHAT = {"edit": "改文件", "copy": "复制文件", "delete": "删除文件", "move": "移动文件",
            "outside": "改项目外的文件"}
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
        return False, (
            f"这是无界面运行（命令行 main.py -p），没有人能确认这一步。{_pm.label(mode)}下{what}要先问用户{note}，"
            "已自动拒绝。不要重试同样的操作：换一个不需要确认的做法；做不到就在最终回复里写明需要用户做什么"
            "（用户可以换 --mode 重新运行）。")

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
        if kind == _pm.KIND_COMMAND:
            what = f"执行命令「{_short(command, 80)}」"
        else:
            what = _KIND_WHAT.get(kind, "这个操作")
        detail = ("危险操作" if chk.destructive
                  else f"脚本会改文件：{_short(chk.script_write_reason, 120)}" if chk.script_write else "")
        return self._deny(what, target, _pm.current(sess), detail)

    def confirm_edit(self, path: str, diff_text: str, op: str = "edit") -> tuple[bool, str]:
        from . import permission_modes as _pm
        from . import session as _session
        sess = _session.current_session()
        if _pm.check_edit(sess, path, op):
            return True, ""
        what = _OP_WHAT.get(op, "改文件")
        shown = os.path.basename(path) if path and path != "(patch)" else "（补丁）"
        return self._deny(f"{what}「{shown}」", path or "", _pm.current(sess),
                          "删除、移动和改项目外的文件只有 bypass 模式放行" if op in _pm.ALWAYS_ASK_PATH_OPS else "")
