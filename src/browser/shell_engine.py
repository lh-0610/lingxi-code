"""侧栏浏览器在 Python 这边的一半：网页由 Electron 开（electron/browser.js）。

工具（tools_browser.py）叫 `bridge.get_bridge().call(动作, …)`，动作经管道（shell_pipe；命令行 -p 是 electron_app）交给外壳做、等它回话。问不问用户在工具里早就定好了，这里和外壳都不放行任何东西。

- **编号只用一次**：点了停止、等超时、断线就不再等那个编号，迟到的回话没人认，算不到下一个动作上。
- **page._browser 换成一份抄来的状态**（ShellBrowser）：开着哪些标签、哪个是当前的。外壳每有变化就报一次，而且总在回话前面报，
  所以工具拿到结果时看到的已经是做完以后的样子。
- **界面线程改了什么马上算数**（换标签、关标签）：记一个序号发过去，外壳报回来的状态带着它；比它旧的是改之前的，不要。
- **网页弹的框、要的登录、下载、选文件**：灵犀正动手的时候算它弄出来的，一律不要，记进工具结果；其余问用户，没人答就是不行。
  弹框、下载、登录画在那个网页的标签里（`asker`，见 ui/shell_site.py），答了再说、不停在那里等；没有它的时候和选文件一样，走
  page.set_ui_hooks 那几个。
- **用户在面板上点的**（drive）：后退、刷新、地址栏、网页的右键菜单。不等结果，也不算灵犀动的手。

收到的话在管道的线程里处理：工作线程等的就是它，不必绕界面线程，界面忙着也不耽误。
"""
import base64
import itertools
import os
import threading
import time

from src import state
from src.loop import QUEUED, Object, Signal

from . import bridge, page, security, shell_keys

_WAIT_S = 0.3                    # 等结果时隔多久看一眼停止标志
_OPEN_GRACE_S = 2                # 打开网页超时由外壳先报（带着停在哪一页），这边多等一会儿
_KINDS = {"alert": "提示", "confirm": "确认框", "prompt": "输入框"}


class ShellTab:
    """一个标签此刻的样子，外壳报来的。"""

    def __init__(self, id):
        self.id = id
        self.url = self.title = self.failed = self.going = ""        # going：正要去、没去成的那个网址
        self.loading = self.crashed = self.back = self.forward = False
        self.phone = False                       # 手机版
        self.cert = None                         # 证书不受信任，没打开：{url, desc}
        self.icon = b""                          # 网站给的图标，原样，不可信
        self.opener = None
        self.nav = 0


class _View:
    """工具只问它一句：网页这会儿画不画（藏着的话计时器被内核放慢，变化要多等一会儿）。"""

    seen = False

    def isVisible(self):
        return self.seen


class ShellBrowser:
    """浏览器此刻的样子：工具和面板问的都是它。"""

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


class ShellBridge(Object):
    """tell(话)：说给外壳听，哪个线程都能叫。要在界面线程里建。"""

    activity = Signal(str)                   # 灵犀正在做的那一步（面板状态卡），做完发 ""
    # 「灵犀的鼠标」：标签 id、网页坐标、动作（click / type / blocked）、说明（点的是什么）
    cursor_event = Signal(int, float, float, str, str)
    tab_changed = Signal(int)                # 这个标签的网址、标题、加载中变了
    stopped = Signal(str, str, str)          # 用户自己点出来、拦下了的：(种类, 网址, 网页写的字)。没有界面可答，说一声
    cleared = Signal(bool)                   # 清掉浏览器数据：成没成
    icon_changed = Signal(int)
    unasked = Signal(int)                    # 这一问不用答了：网页走了、没了
    menu_wanted = Signal(object)             # 用户在网页上点了右键：{tab, x, y, link, text, edit, can}
    pressed = Signal(int, str)               # 键盘在网页里时按了面板的快捷键：(哪个标签, tools)
    _asked = Signal(object)

    def __init__(self, tell):
        super().__init__()
        self._tell = tell
        self._closed = False
        self._driver = None                  # 最近一次让浏览器干活的会话
        self._ids = itertools.count(1)
        self._waiting = {}                   # 编号 → (放结果的地方, 事件)
        self._lock = threading.RLock()
        self._n = 0                          # 界面线程直接改过几次
        self._muted = set()                  # 用户勾了「这个网页别再弹框了」的来源
        self._clearing = None
        self.focused = False                 # 键盘在网页里
        self.asker = None                    # asker(那句话, 答)：在界面线程里叫，什么时候答都行。答的样子同 page.set_ui_hooks
        self._open_asks = {}                 # 正等用户答的：编号 → 那句话
        self._asked.connect(self._ask_user, QUEUED)

    def driver_session(self):
        """最近一次让浏览器干活的会话（没有就 None）：状态卡上的「停止」停的是它，不是碰巧在前台的那个。"""
        return self._driver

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

    _ACTIVITY_LABELS = {"open": "打开页面", "js": "执行脚本", "frames": "列框架",
                        "settle": "等待页面", "close": "关闭浏览器",
                        "qturl": "读地址", "console": "读控制台", "grab": "截图", "grab_full": "截整页",
                        "history": "后退 / 前进", "upload_prepare": "准备上传", "upload_done": "上传",
                        "mouse": "点击", "wheel": "滚动", "tabs": "列标签", "tab_select": "切换标签",
                        "tab_close": "关闭标签", "tab_new": "新建标签"}
    _LX_LABELS = {"snapshot": "快照", "find": "查找", "click": "点击", "type": "输入",
                  "readText": "读正文", "console": "控制台", "info": "查元素", "state": "读状态",
                  "watchPrepare": "准备操作", "watchBaseline": "记样式", "watchReport": "核对样式",
                  "reveal": "滚到元素", "watchSettling": "等过渡结束",
                  "pointOf": "定位点击点", "pointArrived": "确认点击送达", "anchorOf": "定位输入框",
                  "describeAt": "看坐标落点", "scrollInfo": "定位滚动容器", "scrollState": "核对滚动位置",
                  "scrollSet": "滚到头", "hoverWatch": "准备悬停", "hoverArrived": "确认悬停送达",
                  "hasRef": "确认元素还在"}

    def _activity_label(self, req):
        op = req["op"]
        if op == "lx":
            return self._LX_LABELS.get(req["args"].get("method"), "操作页面")
        return self._ACTIVITY_LABELS.get(op, "操作页面")

    # 截整页
    # 整页截图：页面再高也只截这么多（CSS 像素）。Chromium 一张画布最多约 16384 物理像素，
    # 高 DPI 下要留余量；再长的页面多半是无限滚动，截不完也没必要
    _FULL_PAGE_MAX_CSS = 8000
    # 横向展开后最宽截这么多（CSS 像素）
    _FULL_PAGE_MAX_WIDTH_CSS = 4000
    # 交给模型的每段最高这么多（CSS 像素）。实测（2026-12-01，DeepSeek）：983×4246 的整页一张图
    # 两次只读对 15 / 20、14 / 20 个数字（被服务端缩小，还读串了行）；切成 ≤1500 高的三段两次都 20 / 20
    _FULL_PAGE_SEGMENT_CSS = 1500
    # 每段最宽这么多：展开横向滚动框后图可能很宽，一整张宽图同样会被服务端缩到看不清
    _FULL_PAGE_SEGMENT_W_CSS = 1600
    # 视口拉高后等页面按新高度排版、画出来
    _FULL_PAGE_SETTLE_MS = 600
    # 截整页前把横向滚动框展开（第九次复测：贷借对照表在窄面板里的横向滚动框中，右半截截不到，
    # 模型转头去下载网页源码）。只动「能横向滚动（overflow-x 是 auto / scroll）、内容比框宽、
    # 竖向没在滚」的框：横向溢出改成看得见；外层把展开的内容又裁掉的（card 之类 overflow 不是
    # visible、右边界比内容窄），一起放开。页面自己用 overflow:hidden 藏起来的（轮播）不是滚动框，
    # 不碰。竖向也在滚的框不展开——展开会改变竖向排版。原来的 style 属性整段存在隔离世界的
    # 全局里，截完原样写回（没有 style 属性的就删掉，不留个空 style=""）。
    _UNFOLD_JS = r"""(() => {
  const saved = [], done = new Set();
  let boxes = 0;
  const keep = (el) => { if (done.has(el)) return; done.add(el);
    saved.push([el, el.getAttribute('style')]);
    el.style.setProperty('overflow-x', 'visible', 'important');
    el.style.setProperty('overflow-y', 'visible', 'important'); };
  const top = (el) => el === document.documentElement || el === document.body;
  for (const el of document.querySelectorAll('*')) {
    if (top(el) || done.has(el)) continue;
    const cs = getComputedStyle(el);
    if (!/^(auto|scroll)$/.test(cs.overflowX)) continue;
    if (el.scrollWidth <= el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1) continue;
    const right = el.getBoundingClientRect().left + el.scrollWidth;
    keep(el);
    boxes += 1;
    for (let p = el.parentElement; p && !top(p); p = p.parentElement) {
      if (getComputedStyle(p).overflowX === 'visible' || done.has(p)) continue;
      if (p.getBoundingClientRect().right >= right - 1) continue;
      if (p.scrollHeight > p.clientHeight + 1) break;
      keep(p);
    }
  }
  window.__lxUnfold = saved;
  const d = document.documentElement, b = document.body;
  return JSON.stringify([boxes, Math.max(d.scrollWidth, b ? b.scrollWidth : 0),
    Math.max(d.scrollHeight, b ? b.scrollHeight : 0), scrollX, scrollY, innerWidth]);
})()"""
    _REFOLD_JS = r"""(() => {
  const saved = window.__lxUnfold || [];
  for (const [el, style] of saved) {
    if (style === null) el.removeAttribute('style'); else el.setAttribute('style', style);
  }
  window.__lxUnfold = null;
  return saved.length;
})()"""
    _PAGE_HEIGHT_JS = ("Math.max(document.documentElement.scrollHeight,"
                       " document.body ? document.body.scrollHeight : 0)")

    @staticmethod
    def phone_size(on):
        return dict(zip(("width", "height"), page.PHONE)) if on else None

    def _pack(self, op, args):
        if op == "key":
            return {**args, "key": shell_keys.parse(str(args.get("key") or ""))}
        if op == "open" and args.get("device"):
            return {"url": args["url"], "phone": self.phone_size(args["device"] == "phone")}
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
                    why = f"等待超时 {timeout}s" + self._held_up()
                if why:
                    self._tell({"cancel": n})
                    return {"ok": False, "error": why}
            got = holder["got"]
            return got if isinstance(got, dict) else {"ok": False, "error": "外壳没说做成了没有"}
        finally:
            with self._lock:
                self._waiting.pop(n, None)

    def _held_up(self) -> str:
        """网页弹着框等用户答，它自己是停着的：说清楚，不然模型会当成网页坏了。框里写的是网站的话，不带。"""
        b = page._browser
        words = next((w for w in list(self._open_asks.values()) if b is not None and w.get("tab") == b.current_id and w["kind"] in _KINDS), None)
        return f"：网页弹了{_KINDS[words['kind']]}，正等用户回答，答了它才接着动" if words else ""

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
        self._closed = True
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
        elif "unask" in words:
            self._open_asks.pop(words["unask"], None)
            self.unasked.emit(words["unask"])
        elif "icon" in words:
            self._icon(*words["icon"])
        elif "menu" in words:
            self.menu_wanted.emit(words["menu"])
        elif "press" in words:
            self.pressed.emit(*words["press"])

    def _icon(self, tab_id, data):
        t = page._browser.tab(tab_id) if page._browser is not None else None
        if t is not None:
            t.icon = base64.b64decode(data)
            self.icon_changed.emit(tab_id)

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
        self._open_asks.clear()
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
            self._open_asks[words["ask"]] = words
            self._asked.emit(words)

    # ── 界面线程 ──

    def _ask_user(self, words):
        id, kind = words["ask"], words["kind"]
        if id not in self._open_asks:            # 排着队的时候网页已经走了
            return
        if kind in _KINDS and self._origin(words) in self._muted:
            self._answer(words, None)
        elif self.asker is not None and kind != "files":
            try:
                self.asker(words, lambda got: self._answer(words, got))
            except Exception:
                self._answer(words, None)
                raise
        else:
            got = None
            try:
                got = self._hook(words)
            finally:
                self._answer(words, got)         # 出了错也要回，不然网页一直卡着

    @staticmethod
    def _origin(words):
        return security.parse_origin(words["url"]) or words["url"]

    @staticmethod
    def _hook(words):
        kind, url, text, hooks = words["kind"], words["url"], str(words.get("text") or ""), page._ui_hooks
        if kind == "files":
            return hooks["files"](bool(words.get("many"))) if "files" in hooks else None
        if kind == "download":
            return hooks["download"](text, int(words.get("size") or 0), url) if "download" in hooks else None
        if kind == "auth":
            return hooks["auth"](url, text) if "auth" in hooks else None
        return hooks["js_dialog"](kind, url, text, str(words.get("value") or "")) if "js_dialog" in hooks else None

    def _answer(self, words, got):
        """用户答了（None 是没答应）。每一问只答一次。"""
        if self._open_asks.pop(words["ask"], None) is None:
            return
        kind, value = words["kind"], got or None
        if kind == "download":
            value = os.path.join(*got) if got else None
        elif kind == "auth":
            if page.model_acting():              # 给模型的只有「登录了 / 取消了」，账号密码不经过它
                page.model_events.append(("auth_ok" if got else "auth_cancel", words["url"], ""))
            value = list(got) if got else None
        elif kind in _KINDS and got:
            ok, typed, mute = got
            if mute:
                self._muted.add(self._origin(words))
            value = [bool(ok), str(typed or "")]
        self._tell({"answer": words["ask"], "value": value})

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

    def visit(self, url, tab_id=None):
        """用户要打开的（地址栏、后台面板、回复里的本机链接）。没说开在哪就是当前标签，没开着就开一个。不等，不算灵犀开的。"""
        self.drive("go", tab_id, url=url)

    def drive(self, what, tab_id, **more):
        """用户在面板上点的。what：go back forward reload stop / phone（size 是多大一块屏，None 换回电脑）/ tools untools poptools inspect / undo redo cut copy paste selectAll。"""
        self._tell({"drive": what, "tab": tab_id, **more})

    def new_tab(self):
        """开一个空白标签。开好了照旧从 now 报来。"""
        self._tell({"id": next(self._ids), "op": "tab_new", "args": {}, "secs": 10})

    def place(self, spot):
        """网页露在哪：{tab, box, page, room, tools, glow, under}，见 electron/browser.js 的 put；None 都不露。"""
        self._tell({"place": spot})

    def halo(self, on, css=None, tab_id=None, cursor=None):
        """灵犀正在操作哪个网页：四周的柔光、「灵犀的鼠标」。cursor：{x, y, kind, label}，网页的坐标。"""
        self._tell({"halo": {"on": on, "css": css or {}, "tab": tab_id, "cursor": cursor}})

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
