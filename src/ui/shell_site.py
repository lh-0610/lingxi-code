"""外壳里一个网页标签的界面：工具条、空白页、打不开的页、网站弹的框、下载、「灵犀正在操作」（Python 这边的一半）。

画在网页的 panels/Site.tsx；写什么在 control/site_view.py。这里定的：

- **能不能去、信不信任、存到哪**都在这边判断。界面页只报点了什么、填了什么；地址栏填的过 `security.validate_url`。用户自己打开的
  不等于给模型放行，只有空白页里点「打开」灵犀自己起的服务才算（同后台面板）。
- **网站说的话只是字**：网址、标题、文件名、框里写的，都当纯文本给界面页；图标解开、缩小、重新编码过才给。
- **网站要人答的画在它自己那一块里**，不走 web_popups 的弹窗：弹窗盖住整个窗口，网站一直弹就能把确认卡盖住。顶上写明是哪个网站说的。
  一个标签一次露一个，别的排着；网页走了、没了，跟着收。
- **账号密码**只从这里交给外壳、再给网站，用完不留；出错的日志里也不带（web_message_view._on_post）。
"""
import time

from .. import config, pictures
from ..box import Box, Point, Rect
from ..browser import page, security
from ..browser.bridge import get_bridge
from ..control import site_view
from ..loop import Signal, Timer
from . import desktop, dialogs
from .theme import color

# 各行多高，web/src/panels/site.css 照同样的数摆（test_shell_browser_ui 量着核对）
BAR, SAYS, SAVED, STATUS, TOOLS_HEAD = 52, 36, 40, 74, 34
TOOLS_MIN = 140                  # 开发者工具、网页各自最少留这么高
PHONE = 390, 844                 # 手机版的一块屏：宽、高（页面像素）。面板没这么大就有多大用多大
_LINGER_MS = 900                 # 两次动作之间的空当不收「操作中」，免得一闪一闪
_SAYS_MS, _SAVED_MS, _SERVICES_MS = 3000, 8000, 2000
_SETTLE_S = 0.45                 # 刚露出来的框，答应的那种点击不算（网页自己先挡 0.5 秒）
_ICON_PX = 28
CLEAR_TITLE = "清掉浏览器数据？"
CLEAR_TEXT = "会退出所有网站的登录，网站存在本机的设置和缓存也一起清掉；开着的网页会关掉。清掉就找不回来了。"


class Ask:
    """网站要用户答的一件：弹框、下载、登录。"""

    def __init__(self, words, answer):
        self.id, self.kind, self.url = f"q{words['ask']}", words["kind"], words["url"]
        self.number, self.answer = words["ask"], answer
        self.text, self.value = str(words.get("text") or ""), str(words.get("value") or "")
        self.size, self.folder = int(words.get("size") or 0), str(words.get("folder") or "")
        self.since = 0.0                         # 什么时候露出来的
        if self.kind == "download":
            self.text = site_view.file_name(self.text)

    def view(self) -> dict:
        title = f"登录 {site_view.who(self.url)}" if self.kind == "auth" else site_view.ASK_TITLES[self.kind]
        note = {"auth": lambda: site_view.auth_note(self.text), "download": lambda: site_view.size_text(self.size)}.get(self.kind, str)()
        return {"id": self.id, "kind": self.kind, "title": title, "local": security.is_localhost(self.url), "host": site_view.who(self.url),
                "text": "" if self.kind == "auth" else self.text or "（网页没写内容）", "value": self.value, "note": note}


class SitePane(Box):
    """一个网页标签。接口是 FilePanel 用到的那几个。自己什么都不画。"""

    closed = Signal()
    tab_state_changed = Signal()
    stop_requested = Signal()
    background_requested = Signal()
    close_requested = Signal()

    def __init__(self, tab_id, panel):
        super().__init__()
        self.tab_id, self.key, self._panel = tab_id, f"w{tab_id}", panel
        self.model_active = False
        self._doing, self._steps, self._stopping = "", 0, False
        self._says = ""
        self._saved = None                       # (存到哪, 成没成)
        self._asks = []
        self._docked, self._tools_h = False, 0   # 开发者工具停靠着没有；多高，0 是还没拖过
        self.frame = None                       # 手机版的网页在留出来的那块里的哪儿
        self._rows, self._row_keys = {}, {}      # 空白页上的编号 ↔ (网址, 哪个会话起的)。编号不重用：列表刚变过，迟到的一下也落不到别的行上
        self._waved = None                       # 证书页点了「返回」又没处可回的那一次
        self._seen = ("", "")                    # 记进「最近打开」的
        self._icon_of = b"", ""                  # 网站给的图标 → 重新编码过的
        self._linger = Timer(self, singleShot=True, interval=_LINGER_MS)
        self._linger.timeout.connect(self._rest)
        self._says_out = Timer(self, singleShot=True, interval=_SAYS_MS)
        self._says_out.timeout.connect(lambda: self.flash(""))
        self._saved_out = Timer(self, singleShot=True, interval=_SAVED_MS)
        self._saved_out.timeout.connect(lambda: self._save_bar(None))
        self._services = Timer(self, interval=_SERVICES_MS)
        self._services.timeout.connect(self.draw)
        engine = get_bridge()
        engine.activity.connect(self._on_activity)
        engine.cursor_event.connect(self._on_cursor)
        engine.tab_changed.connect(self._on_changed)
        engine.icon_changed.connect(self._on_changed)
        self._on_changed(tab_id)

    # ── 网页此刻怎样 ──

    def _tab(self):
        b = page._browser
        return b.tab(self.tab_id) if b is not None else None

    @property
    def failed(self) -> bool:
        t = self._tab()
        return t is not None and bool(t.failed) and self._waved != t.nav

    def page_url(self) -> str:
        t = self._tab()
        return "" if t is None else (t.going or t.url) if self.failed else t.url

    def tab_title(self) -> str:
        t = self._tab()
        return site_view.tab_title(self.page_url(), t.title if t is not None else "", self.failed)

    def tab_icon(self) -> str:
        """网站的图标，解开、缩小、重新编码过；没有、解不开画地球，打不开画警示。"""
        if self.failed:
            return "err"
        t = self._tab()
        given = b"" if t is None else t.icon
        if given != self._icon_of[0]:
            size = pictures.size(given)
            fits = size is not None and max(size) <= 2048          # 几十 KB 的文件能解出上亿个像素
            self._icon_of = given, pictures.url(pictures.shrink(given, _ICON_PX, _ICON_PX)) if fits else ""
        return self._icon_of[1] or "web"

    @property
    def wants(self) -> bool:
        """网站有话等着用户答：标签上标出来。"""
        return bool(self._asks)

    def body(self) -> str:
        t = self._tab()
        if self._asks:
            return "ask"
        if self.failed:
            return "fail"
        if t is None or (site_view.is_blank(t.url) and not t.loading) or (t.failed and self._waved == t.nav):
            return "empty"
        return "page"

    def _on_changed(self, tab_id):
        t = self._tab()
        if tab_id != self.tab_id or t is None:
            return
        if not t.loading and not t.failed and not site_view.is_blank(t.url) and self._seen != (t.title, t.url):
            self._seen = t.title, t.url
            site_view.remember_page(t.title, t.url)
        self.tab_state_changed.emit()

    # ── 画 ──

    def draw(self):
        self._panel.draw_site()

    def shown(self, on):
        """自己这一页露出来了没有。空白页露着的时候隔一会儿看看有没有新起来的服务。"""
        wanted = on and self.body() == "empty"
        if wanted != self._services.isActive():
            self._services.start() if wanted else self._services.stop()
        if on and self._asks and not self._asks[0].since:
            self._asks[0].since = time.monotonic()

    def view(self) -> dict:
        t, url, body = self._tab(), self.page_url(), self.body()
        said = site_view.chip(url, site_view.trusting_session())
        services, recents = self._empty_rows() if body == "empty" else ([], [])
        return {
            "key": self.key, "url": "" if site_view.is_blank(url) else url, "loading": bool(t and t.loading), "back": bool(t and t.back), "forward": bool(t and t.forward),
            "reload": not site_view.is_blank(url), "chip": None if said is None else dict(zip(("text", "tone", "tip"), said)), "says": self._says, "body": body,
            "services": services, "recents": recents, "fail": self._fail(t) if body == "fail" else None, "ask": self._asks[0].view() if self._asks else None,
            "status": self._status(), "saved": None if self._saved is None else {"text": site_view.saved_text(*self._saved), "ok": self._saved[1]},
            "tools": self._docked, "toolsHeight": self._tools_h, "phone": bool(t and t.phone), "frame": self.frame}

    def _status(self):
        if not self.model_active or self.body() != "page":
            return None
        return {"title": "正在停止…" if self._stopping else f"灵犀正在{self._doing}", "sub": f"第 {self._steps} 步 · 点「停止」可以接手"}

    def _empty_rows(self):
        def row(url, owner, title, note):
            key = self._row_keys.setdefault((url, owner), f"r{len(self._row_keys)}")
            self._rows[key] = url, owner
            return {"key": key, "title": title, "note": note, "tip": url}
        services = [row(s["url"], s.get("owner_id"), site_view.host_port(s["url"]), f"{s['command']} · {site_view.ago(s.get('started_at'))}")
                    for s in site_view.running_services()]
        return services, [row(r["url"], None, r["title"], r["url"].split("://", 1)[-1]) for r in site_view.recent_pages()]

    @staticmethod
    def _fail(t) -> dict:
        url = t.going or t.url
        if t.cert:
            said = site_view.cert_failure(t.cert["url"], t.cert["desc"], security.is_localhost(t.cert["url"]))
            acts = [("proceed", "仍然访问（只这次）")] * said["through"] + [("leave", "返回")]
        elif t.crashed:
            said = {"title": "这个网页崩溃了", "body": "它自己停了，灵犀和别的网页不受影响。重新加载一般就好。", "code": t.failed}
            acts = [("reload", "重新加载")]
        else:
            said = site_view.failure(url, t.failed)
            acts = [("reload", "重新加载")] + [("background", "去后台看看")] * said["local"]
        return {"cert": bool(t.cert), "title": said["title"], "body": said["body"], "code": said["code"], "acts": [{"what": what, "text": text} for what, text in acts]}

    # ── 网页露在哪 ──

    def spot(self, content, inner, covered):
        """告诉外壳网页摆在哪（窗口坐标），不露是 None。content：面板给内容留的、没被任务面板的浮层压住的那块；inner：整块。"""
        body, self.frame = self.body(), None
        if body not in ("page", "ask"):
            return None
        left, top, wide = content.x() + inner.x(), content.y() + inner.y() + BAR + (SAYS if self._says else 0), inner.width()
        high = content.y() + inner.y() + inner.height() - top - (SAVED if self._saved else 0)
        tools = None
        if self._docked:
            tall = max(TOOLS_MIN, min(self._tools_h or round(high * 0.42), high - TOOLS_MIN))
            high -= tall
            tools = Rect(left, top + high + TOOLS_HEAD, wide, tall - TOOLS_HEAD) & content
        area = page_at = Rect(left, top, wide, high)
        if self._tab().phone:                    # 手机那么大，摆在中间
            w, h = min(PHONE[0], wide), min(PHONE[1], high)
            page_at = Rect(left + (wide - w) // 2, top + (high - h) // 2, w, h)
            self.frame = {"left": page_at.x() - left, "top": page_at.y() - top, "width": w, "height": h}
        box = page_at & Rect(left, top, wide, high - (STATUS if self._status() else 0)) & content       # 状态卡垫在网页下面那一截：盖住、不重排
        if box.isEmpty():
            return None

        def four(r):
            return [r.x(), r.y(), r.width(), r.height()]
        return {"tab": self.tab_id, "box": four(box), "page": [page_at.x() - box.x(), page_at.y() - box.y(), page_at.width(), page_at.height()], "room": [wide, high],
                "tools": four(tools) if tools is not None and not tools.isEmpty() else None, "glow": four(page_at & content),
                "under": body == "ask" or covered(area)}

    # ── 灵犀正在操作 ──

    def _on_activity(self, text):
        if text and page.current_tab_id() == self.tab_id:
            self._linger.stop()
            if not self.model_active:
                self.model_active, self._steps = True, 0
            self._steps += 1
            self._doing, self._stopping = text, False
            get_bridge().halo(True, self._hues(), tab_id=self.tab_id)
            self.tab_state_changed.emit()
        elif not text and self.model_active:
            self._linger.start()

    def _rest(self):
        self.model_active = False
        get_bridge().halo(False)
        self.tab_state_changed.emit()

    def _on_cursor(self, tab_id, x, y, kind, label):
        if tab_id != self.tab_id:
            return
        if label and kind != "blocked":
            self._doing = label
            self.draw()
        if config.AGENT_CURSOR:
            get_bridge().halo(True, self._hues(), tab_id=self.tab_id, cursor={"x": x, "y": y, "kind": kind, "label": site_view.CURSOR_LABELS.get(kind, "灵犀")})

    @staticmethod
    def _hues() -> dict:
        return {name: color(key) for name, key in (("accent", "mv_indigo"), ("bad", "mv_bad"), ("bg", "mv_view_bg"))}

    # ── 网站要用户答的 ──

    def ask(self, words, answer):
        self._asks.append(Ask(words, answer))
        self.tab_state_changed.emit()

    def unask(self, number):
        """不用答了：外壳那边已经按没答应收了。"""
        left = [a for a in self._asks if a.number != number]
        if len(left) != len(self._asks):
            self._asks = left
            self.tab_state_changed.emit()

    def _take(self, id, sure) -> Ask | None:
        """答的是不是正露着的这一个。sure：答应的那种，刚露出来的不算。"""
        ask = self._asks[0] if self._asks else None
        if ask is None or ask.id != id or (sure and (not ask.since or time.monotonic() - ask.since < _SETTLE_S)):
            return None
        self._asks.pop(0)
        return ask

    def answer(self, id, how, text="", mute=False):
        """how：yes / no，下载是 save / saveAs / no。"""
        ask = self._take(id, how != "no")
        if ask is None:
            return
        got = None
        if ask.kind == "download":
            if how == "save":
                got = ask.folder, site_view.unique_name(ask.folder, ask.text)
            elif how == "saveAs":
                self.tab_state_changed.emit()
                path, _ = desktop.FileDialog.getSaveFileName(None, "另存为", f"{ask.folder}/{ask.text}")
                got = ("", path) if path else None
        elif ask.kind != "auth":
            got = how == "yes", text if ask.kind == "prompt" else "", mute is True
        ask.answer(got)
        self.tab_state_changed.emit()

    def login(self, id, user, password):
        ask = self._take(id, bool(user))
        if ask is not None:
            ask.answer((user, password) if user and ask.kind == "auth" else None)
            self.tab_state_changed.emit()

    # ── 用户点的 ──

    def navigate(self, url):
        url = (url or "").strip()
        why = security.validate_url(url)
        if why:
            self.flash(why)
        else:
            get_bridge().visit(url, self.tab_id)

    def go(self, text):
        self.navigate(site_view.complete(text))

    def open_row(self, key):
        url, owner = self._rows.get(key, ("", None))
        if url:
            if owner is not None:
                site_view.trust_service(url, owner)
            self.navigate(url)

    def do(self, what):
        t, engine = self._tab(), get_bridge()
        if t is None:
            return
        if what in ("back", "forward", "reload", "stop"):
            engine.drive(what, self.tab_id)
        elif what == "phone":
            engine.drive("phone", self.tab_id, size=None if t.phone else {"width": PHONE[0], "height": PHONE[1]})
        elif what == "tools":
            self.dock(not self._docked)
        elif what == "popTools":
            self._docked = False
            engine.drive("poptools", self.tab_id)
            self.draw()
        elif what == "background":
            self.background_requested.emit()
        elif what == "proceed" and t.cert and security.is_localhost(t.cert["url"]):       # 公网的证书错了多半是冒充，不给这个口子
            page.allow_certificate(t.cert["url"])
            self.navigate(t.cert["url"])
        elif what == "leave" and t.failed:
            if t.back:
                engine.drive("back", self.tab_id)
            else:
                self._waved = t.nav
                self.tab_state_changed.emit()

    def dock(self, on):
        """开发者工具停靠在网页下面 / 收起来。"""
        self._docked = on
        self.draw()                              # 先说好摆在哪，再开
        get_bridge().drive("tools" if on else "untools", self.tab_id)

    def tools_height(self, height):
        self._tools_h = max(TOOLS_MIN, round(height))
        self.draw()

    def more(self, x, y):
        from . import context_menus as cm
        url, menu = self.page_url(), cm.make_menu()
        self._address_items(menu, url, "复制网址")
        menu.addSeparator()
        cm.add_item(menu, "清掉浏览器数据…", self._clear)
        cm.add_item(menu, "关闭浏览器", self.close_requested.emit)
        self._pop(menu, x, y, True)

    def _address_items(self, menu, url, copy):
        from . import context_menus as cm
        real = bool(url) and not security.validate_url(url)
        cm.add_item(menu, "在系统浏览器中打开", lambda: desktop.open_url(url), enabled=real)
        cm.add_item(menu, copy, lambda: desktop.clipboard.setText(url), enabled=real)

    def _pop(self, menu, x, y, right=False):
        menu.exec(self._panel._view.view.mapToGlobal(Point(round(x), round(y))), right)
        menu.deleteLater()

    def _clear(self):
        if dialogs.confirm_danger(self._panel.window(), CLEAR_TITLE, CLEAR_TEXT, "清掉"):
            get_bridge().clear_data()

    def page_menu(self, at):
        """用户在网页上点了右键：可编辑的给编辑项，链接给链接项，选中了字给复制 / 发到输入框，空白处给后退、刷新这些；最后都有「检查元素」。
        项目和次序同 browser_panel.build_page_menu。"""
        from . import context_menus as cm
        t = self._tab()
        spot = self._panel.site_spot()
        if t is None or spot is None or spot["tab"] != self.tab_id:
            return
        engine, menu, host = get_bridge(), cm.make_menu(), cm._host()
        link, text, can = str(at.get("link") or ""), str(at.get("text") or ""), at.get("can") or {}

        def act(what, **more):
            return lambda: engine.drive(what, self.tab_id, **more)

        def copy_items():
            cm.add_item(menu, "复制", act("copy"), shortcut="Ctrl+C")
            cm.add_item(menu, "把选中文字发到输入框", lambda: host.context_menu_quote(text), enabled=host is not None)
        if at.get("edit"):
            groups = ((("撤销", "undo", "Ctrl+Z", "canUndo"), ("重做", "redo", "Ctrl+Y", "canRedo")),
                      (("剪切", "cut", "Ctrl+X", "canCut"), ("复制", "copy", "Ctrl+C", "canCopy"), ("粘贴", "paste", "Ctrl+V", "canPaste")),
                      (("全选", "selectAll", "Ctrl+A", "canSelectAll"),))
            for i, group in enumerate(groups):
                if i:
                    menu.addSeparator()
                for name, what, keys, flag in group:
                    cm.add_item(menu, name, act(what), shortcut=keys, enabled=bool(can.get(flag)))
        elif link:
            web = not security.validate_url(link)
            cm.add_item(menu, "打开链接", lambda: self.navigate(link), enabled=web)
            cm.add_item(menu, "复制链接地址", lambda: desktop.clipboard.setText(link))
            cm.add_item(menu, "在系统浏览器中打开链接", lambda: desktop.open_url(link), enabled=web)
            if text:
                menu.addSeparator()
                copy_items()
        elif text:
            copy_items()
        else:
            cm.add_item(menu, "后退", act("back"), shortcut="Alt+←", enabled=t.back)
            cm.add_item(menu, "前进", act("forward"), shortcut="Alt+→", enabled=t.forward)
            cm.add_item(menu, "重新加载", act("reload"), shortcut="F5")
            menu.addSeparator()
            self._address_items(menu, t.url, "复制页面地址")
        menu.addSeparator()

        def inspect():
            self._docked = True
            self.draw()
            engine.drive("inspect", self.tab_id, x=at["x"], y=at["y"])
        cm.add_item(menu, "检查元素", inspect, shortcut="F12")
        left, top = (spot["box"][i] + spot["page"][i] for i in (0, 1))
        self._pop(menu, left + at["x"], top + at["y"])

    # ── 提示、下载条 ──

    def flash(self, text):
        self._says = text
        self._says_out.start() if text else self._says_out.stop()
        self.draw()

    def show_download_done(self, path, ok):
        self._save_bar((path, ok))
        self._saved_out.start()

    def _save_bar(self, saved):
        self._saved = saved
        self.draw()

    def saved(self, what):
        """下载条上点了「打开」「在文件夹中显示」。"""
        if self._saved is not None and self._saved[1]:
            from .helpers import open_with_default_app, reveal_in_folder
            (open_with_default_app if what == "open" else reveal_in_folder)(self._saved[0])

    # ── 收 ──

    def apply_theme(self):
        """网页的颜色是网站自己的，界面的跟着页面的 CSS 变量走。"""

    def detach(self):
        for timer in (self._linger, self._says_out, self._saved_out, self._services):
            timer.stop()
        if self.model_active:
            get_bridge().halo(False)
        asks, self._asks = self._asks, []
        for ask in asks:
            ask.answer(None)

    def release(self):
        self.detach()
        page.close_tab(self.tab_id)
