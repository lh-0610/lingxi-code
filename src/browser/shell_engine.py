"""侧栏浏览器在外壳里的那一套：网页由 Electron 开（electron/browser.js），这里替 BrowserBridge 和 page.Browser 站着。

工具（tools_browser.py）、安全判断（security.py）、文字树一字不改，还是 `bridge.get_bridge().call(动作, …)`，只是动作经管道
（shell_pipe）交给外壳做、等它回话。问不问用户在工具里早就定好了，这里和外壳都不放行任何东西。

- **编号只用一次**：点了停止、等超时、断线就不再等那个编号，迟到的回话没人认，算不到下一个动作上。
- **page._browser 换成一份抄来的状态**（ShellBrowser）：开着哪些标签、哪个是当前的。外壳每有变化就报一次，而且总在回话前面报，
  所以工具拿到结果时看到的已经是做完以后的样子。
- **界面线程改了什么马上算数**（换标签、关标签）：记一个序号发过去，外壳报回来的状态带着它；比它旧的是改之前的，不要。
- **网页弹的框、要的登录、下载、选文件**：灵犀正动手的时候算它弄出来的，一律不要，记进工具结果；其余问用户（page.set_ui_hooks
  那几个，和 Qt 版同一份），没人答就是不行。

收到的话在管道的线程里处理：工作线程等的就是它，不必绕界面线程，界面忙着也不耽误。不加载 QtWebEngine。
"""
import itertools
import threading
import time

from PySide6.QtCore import Qt, Signal

from src import state

from . import bridge, page, security, shell_keys
from .bridge import BrowserBridge

_WAIT_S = 0.3                    # 等结果时隔多久看一眼停止标志，和 Qt 版一样
_OPEN_GRACE_S = 2                # 打开网页超时由外壳先报（带着停在哪一页），这边多等一会儿
_KINDS = {"alert": "提示", "confirm": "确认框", "prompt": "输入框"}


class ShellTab:
    """一个标签此刻的样子，外壳报来的。"""

    def __init__(self, id):
        self.id = id
        self.url = self.title = self.failed = ""
        self.loading = False
        self.opener = None
        self.nav = 0


class _View:
    """工具只问它一句：网页这会儿画不画（藏着的话计时器被内核放慢，变化要多等一会儿）。"""

    seen = False

    def isVisible(self):
        return self.seen


class ShellBrowser:
    """顶替 page.Browser。只有工具和面板用到的那几样。"""

    def __init__(self, engine):
        self._engine = engine
        self.tabs = {}
        self.current_id = None
        self.quiet_tabs = set()
        self.view = _View()

    @property
    def current(self):
        return self.tabs.get(self.current_id)

    def tab(self, tab_id):
        return self.tabs.get(tab_id)

    def set_current(self, tab_id):
        self._engine.select(tab_id)


class ShellBridge(BrowserBridge):
    """tell(话)：说给外壳听，哪个线程都能叫。要在界面线程里建。"""

    tab_changed = Signal(int)                # 这个标签的网址、标题、加载中变了
    stopped = Signal(str, str, str)          # 用户自己点出来、拦下了的：(种类, 网址, 网页写的字)。没有界面可答，说一声
    cleared = Signal(bool)                   # 清掉浏览器数据：成没成
    _asked = Signal(object)

    def __init__(self, tell):
        super().__init__()
        self._tell = tell
        self._ids = itertools.count(1)
        self._waiting = {}                   # 编号 → (放结果的地方, 事件)
        self._lock = threading.RLock()
        self._n = 0                          # 界面线程直接改过几次
        self._muted = set()                  # 用户勾了「这个网页别再弹框了」的来源
        self._clearing = None
        self.focused = False                 # 键盘在网页里
        self._asked.connect(self._ask_user, Qt.ConnectionType.QueuedConnection)

    # ── 工作线程：叫外壳做一件事，等它做完 ──

    def call(self, op, timeout=30, **args):
        if self._closed:
            return {"ok": False, "error": "browser closed"}
        from src import session as _session_mod
        self._driver = _session_mod.current_session()
        self.activity.emit(self._activity_label({"op": op, "args": args}))
        if op == "open":
            page._notifier.model_opening.emit()
        t0 = time.perf_counter()
        r = self._do(op, timeout, self._pack(op, args))
        r["wallMs"] = round((time.perf_counter() - t0) * 1000)
        if r.get("ok"):
            self._show_cursor(op, args)
        self.activity.emit("")
        return r

    def _pack(self, op, args):
        if op == "key":
            return {**args, "key": shell_keys.parse(str(args.get("key") or ""))}
        if op == "grab_full":
            return {**args, "js": {"unfold": self._UNFOLD_JS, "refold": self._REFOLD_JS, "height": self._PAGE_HEIGHT_JS},
                    "max": {"width": self._FULL_PAGE_MAX_WIDTH_CSS, "height": self._FULL_PAGE_MAX_CSS},
                    "piece": {"width": self._FULL_PAGE_SEGMENT_W_CSS, "height": self._FULL_PAGE_SEGMENT_CSS}, "settle": self._FULL_PAGE_SETTLE_MS}
        return args

    def _do(self, op, timeout, args) -> dict:
        if op == "key" and args["key"] is None:
            return {"ok": False, "error": "不认识的按键"}
        n, holder, ev = next(self._ids), {}, threading.Event()
        with self._lock:
            self._waiting[n] = holder, ev
        self._tell({"id": n, "op": op, "args": args, "secs": timeout})
        deadline = time.monotonic() + timeout + (_OPEN_GRACE_S if op == "open" else 0)
        why = ""
        try:
            while not ev.wait(_WAIT_S):
                if state.stop_flag:
                    why = "已停止：用户停止了生成。"
                elif time.monotonic() > deadline:
                    why = f"等待超时 {timeout}s"
                if why:
                    self._tell({"cancel": n})
                    return {"ok": False, "error": why}
            got = holder["got"]
            return got if isinstance(got, dict) else {"ok": False, "error": "外壳没说做成了没有"}
        finally:
            with self._lock:
                self._waiting.pop(n, None)

    def _show_cursor(self, op, args):
        """「灵犀的鼠标」停到哪、在干什么：只给界面看。"""
        b = page._browser
        kind = {"mouse": "move" if args.get("move_only") else "click", "wheel": "move", "drag": "move", "cursor": str(args.get("kind") or "")}.get(op)
        if b is None or kind is None:
            return
        x, y = (args["x2"], args["y2"]) if op == "drag" else (args.get("x", 0), args.get("y", 0))
        self.cursor_event.emit(b.current_id or 0, float(x), float(y), kind, str(args.get("label") or ""))

    def shutdown(self):
        """断线、要退出：等着的都不等了，之后的一律说关了。"""
        super().shutdown()
        with self._lock:
            for holder, ev in self._waiting.values():
                holder["got"] = {"ok": False, "error": "浏览器已关闭"}
                ev.set()

    # ── 管道的线程：外壳说的 ──

    def hear(self, words: dict):
        if "got" in words:
            with self._lock:
                holder, ev = self._waiting.get(words["id"], ({}, None))
                if ev is not None:
                    holder["got"] = words["got"]
                    ev.set()
            if words["id"] == self._clearing:
                self.cleared.emit(bool((words["got"] or {}).get("ok")))
        elif "now" in words:
            self._now(words["now"], words.get("n") or 0)
        elif "ask" in words:
            self._ask(words)
        elif "event" in words:
            self._event(*words["event"])
        elif "saved" in words:
            page._notifier.download_done.emit(*words["saved"])
        elif "focus" in words:
            self.focused = bool(words["focus"])

    def _now(self, now, n):
        """外壳那边现在怎样，照着改自己这份，变了的告诉面板。"""
        say, follow = page._notifier, page._follow_display
        with self._lock:
            if n < self._n:
                return
            b, fresh = page._browser, False
            if not now["tabs"]:
                self._forget(b)
                return
            if b is None:
                b, fresh = ShellBrowser(self), True
            came, went, moved = [], [t for t in b.tabs if t not in {x["id"] for x in now["tabs"]}], []
            tabs = {}
            for x in now["tabs"]:
                old = b.tabs.get(x["id"])
                t = tabs[x["id"]] = old or ShellTab(x["id"])
                was = dict(vars(t))
                t.__dict__.update(x)
                if old is None:
                    came.append(t.id)
                    if not follow:
                        b.quiet_tabs.add(t.id)       # 后台对话开的：面板不切过去
                elif vars(t) != was:
                    moved.append(t.id)
            b.tabs = tabs
            b.quiet_tabs -= set(went)
            turned = now["current"] != b.current_id and not fresh
            b.current_id, b.view.seen = now["current"], bool(now["seen"])
            page._browser = b
        for tid in came:
            say.tab_added.emit(tid)
        if fresh:
            say.browser_created.emit()
        if turned and follow:
            say.current_changed.emit(b.current_id)
        for tid in went:
            say.tab_closed.emit(tid)
        for tid in moved:
            self.tab_changed.emit(tid)

    def _forget(self, b):
        """浏览器关了。"""
        if b is None:
            return
        page._browser = None
        page._cert_allowed.clear()
        self._muted.clear()
        self.focused = False
        for tid in b.tabs:
            page._notifier.tab_closed.emit(tid)

    def _event(self, kind, url, text):
        """网页弄出来、外壳已经拦下的。"""
        if kind == "popup":
            page._notifier.popup_blocked.emit(text)
        elif page.model_acting():
            page.model_events.append((kind, url, text))
        else:
            self.stopped.emit(kind, url, text)

    def _ask(self, words):
        """网页要人答的。灵犀弄出来的一律不要，记给它；登录例外，照样问用户（账号密码只交给网站，不经过它）。"""
        kind, url = words["kind"], words["url"]
        if kind != "auth" and page.model_acting():
            page.model_events.append(("file_chooser", url, "") if kind == "files" else (kind, url, str(words.get("text") or "")))
            self._tell({"answer": words["ask"], "value": None})
        else:
            self._asked.emit(words)

    # ── 界面线程 ──

    def _ask_user(self, words):
        value = None
        try:
            value = self._hook(words)
        finally:
            self._tell({"answer": words["ask"], "value": value})       # 出了错也要回，不然网页一直卡着

    def _hook(self, words):
        kind, url, text = words["kind"], words["url"], str(words.get("text") or "")
        hooks = page._ui_hooks
        if kind == "files":
            return hooks["files"](bool(words.get("many"))) if "files" in hooks else None
        if kind == "download":
            to = hooks["download"](text, int(words.get("size") or 0), url) if "download" in hooks else None
            import os
            return os.path.join(*to) if to else None
        if kind == "auth":
            creds = hooks["auth"](url, text) if "auth" in hooks else None
            if page.model_acting():
                page.model_events.append(("auth_ok" if creds else "auth_cancel", url, ""))
            return list(creds) if creds else None
        origin = security.parse_origin(url) or url
        if origin in self._muted or "js_dialog" not in hooks:
            return None
        ok, typed, mute = hooks["js_dialog"](kind, url, text, str(words.get("value") or ""))
        if mute:
            self._muted.add(origin)
        return [bool(ok), str(typed or "")]

    def _change(self, **words):
        """界面线程直接改的：外壳当场照做。之后比它旧的状态不要。"""
        self._n += 1
        self._tell({**words, "n": self._n})

    def select(self, tab_id):
        with self._lock:
            b = page._browser
            if b is None or tab_id not in b.tabs or tab_id == b.current_id:
                return
            b.current_id = tab_id
            self._change(select=tab_id)
        if page._follow_display:
            page._notifier.current_changed.emit(tab_id)

    def close_tab(self, tab_id):
        with self._lock:
            b = page._browser
            if b is None or tab_id not in b.tabs:
                return
            if len(b.tabs) == 1:
                self.close_browser()
                return
            gone, was = b.tabs.pop(tab_id), b.current_id
            b.quiet_tabs.discard(tab_id)
            if was == tab_id:
                b.current_id = gone.opener if gone.opener in b.tabs else list(b.tabs)[-1]
            self._change(shutTab=tab_id)
        if was == tab_id and page._follow_display:
            page._notifier.current_changed.emit(b.current_id)
        page._notifier.tab_closed.emit(tab_id)

    def close_browser(self):
        """关掉所有网页。登录数据留着，要清用 clear_data。"""
        with self._lock:
            b = page._browser
            self._change(shut=True)
            self._forget(b)

    def visit(self, url):
        """用户在面板里要打开的（后台面板、回复里的本机链接）：开在当前标签上，没开着就开一个。不等。"""
        self._tell({"id": next(self._ids), "op": "open", "args": {"url": url}, "secs": 30})

    def place(self, spot):
        """网页露在哪：{tab, x, y, width, height, cut}；None 都不露。"""
        self._tell({"place": spot})

    def trust(self, host):
        self._tell({"trust": host})

    def clear_data(self):
        """清掉浏览器数据：登录、网站存的东西、缓存。开着的网页先关掉，不然它们接着用手里那份。做完发 cleared。"""
        self.close_browser()
        self._clearing = next(self._ids)
        self._tell({"id": self._clearing, "op": "clear", "args": {}, "secs": 30})


def install(tell) -> ShellBridge:
    """外壳里启动时叫一次，在任何人碰浏览器之前。"""
    b = ShellBridge(tell)
    bridge.use(b)
    page.use_engine(b)
    return b


def uninstall():
    """放回去（测试用）。"""
    bridge.use(None)
    page.use_engine(None)
    page._browser = None
