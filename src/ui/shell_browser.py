"""外壳里的侧栏浏览器在界面这边的一半：文件面板的网页标签，和网页露在哪。一个标签自己的界面在 shell_site.py。

网页是外壳开的，画在界面页上面、文件面板给内容留出来的那一块里（工具条、状态卡、下载条这些界面页自己画，网页让出那几行），所以：
- **盖住了什么就得让开**：弹窗、盖得到它的菜单开着时网页整个收起来，外壳补一张截图垫着；任务面板的浮层压着它时只露没被压住的那截，
  里面不重排。离得远的菜单不用让。
- **先说收起来、再画弹窗**：两句话走同一根管道，外壳照先后做。
- 挪动照旧等界面画到了再挪（web_panels.WebPanels.land）。

界面页报上来的 `site…` 都先对编号：说的是正看着的那个网页才算。
"""
from .. import loop
from ..browser import page, security
from ..browser.bridge import get_bridge
from .file_panel import _norm, browser_key, browser_tab_id, is_browser_key
from .shell_site import SitePane
from .web_panels import WebFilePanel

STAYED = "网页上有没保存的修改，没有离开。真要离开就点后退、刷新，或者在地址栏打开别的"
CLEARED = {True: "浏览器数据清掉了，所有网站都退出了登录", False: "浏览器数据没能清干净，再清一次试试"}


class ShellFilePanel(WebFilePanel):
    """covered(哪一块)：有没有弹窗、菜单盖着它；say(话)：在界面上说一声。"""

    def __init__(self, part, theme_lookup, covered, say):
        self._covered, self._say = covered, say
        self._spot = None                        # 上次告诉外壳网页露在哪
        self._told = None                        # 正画着哪个网页标签
        self._to_type = False                    # 用户要了一个空白标签：开好了光标放进地址栏
        part.site = self
        super().__init__(part, theme_lookup)
        engine = get_bridge()
        engine.asker = self._ask
        engine.unasked.connect(self._unask)
        engine.menu_wanted.connect(lambda at: self._of(at.get("tab"), lambda pane: pane.page_menu(at)))
        engine.pressed.connect(lambda tab_id, what: self._of(tab_id, lambda pane: pane.do(what)))
        engine.stopped.connect(self._stopped)
        engine.cleared.connect(lambda ok: self._say(CLEARED[ok]))

    # ── 开标签 ──

    def _make_browser_view(self, tab_id):
        return SitePane(tab_id, self)

    def _on_browser_tab_added(self, tab_id):
        super()._on_browser_tab_added(tab_id)
        self._type_now()

    def open_browser(self, url=""):
        """开着就切过去；没开着的话等外壳开好了报来，再从 browser_created 走到这里。"""
        if url:
            why = security.validate_url(url)
            if why:
                self._say(why)
                return
            get_bridge().visit(url)
        if page.is_browser_open():
            super().open_browser("")
            self._type_now()

    def open_last_browser(self):
        if page.is_browser_open():
            super().open_browser("")
        else:
            self._blank()

    def new_browser_tab(self):
        pane = self._site()
        if page.is_browser_open() and len(page._browser.tabs) >= page.MAX_TABS:
            (pane.flash if pane is not None else self._say)(f"网页标签最多 {page.MAX_TABS} 个，先关掉几个")
        else:
            self._blank()

    def _blank(self):
        self._to_type = True
        get_bridge().new_tab()

    def _type_now(self):
        """用户要的空白标签开好了：切过去，光标落在地址栏。"""
        tab_id = page.current_tab_id()
        if self._to_type and tab_id in self._bviews:
            self._to_type = False
            self.tabs.setCurrentIndex(self._tab_index(browser_key(tab_id)))
            self._show_self()
            self._view._send("siteAddress", self._bviews[tab_id][0].key)

    # ── 画 ──

    def _site(self) -> SitePane | None:
        """正看着的那个网页标签。"""
        key = _norm(self.current_path())
        entry = self._bviews.get(browser_tab_id(key)) if is_browser_key(key) else None
        return entry[0] if entry else None

    def _body(self):
        pane = self._site()
        return super()._body() if pane is None else ("site", pane.key)

    def _tab(self, i):
        view, tab_id = super()._tab(i), browser_tab_id(_norm(self.tabs.tabData(i)))
        if tab_id in self._bviews:
            view["wants"] = self._bviews[tab_id][0].wants
        return view


    def sync(self):
        super().sync()
        self.draw_site()

    def draw_site(self):
        pane = self._site()
        if self._told is not None and self._told is not pane and loop.alive(self._told):
            self._told.shown(False)
        self._told = pane
        if pane is not None:
            pane.shown(self.isVisible())
        self._part.show("site", pane.view() if pane is not None else None)
        self.place_site()

    # ── 网页露在哪 ──

    def site_spot(self):
        return self._spot

    def place_site(self):
        """每次摆法变了、换了标签、有东西盖上来或者走了都叫一次；和上次一样就不说。"""
        engine = get_bridge()
        if not hasattr(engine, "place"):
            return
        spot, content, pane = None, self.content, self._site()
        # 还没落过地的（面板刚开、界面没画到）先不露：那时的大小是控件的默认值，网页会照着它重排一遍
        if pane is not None and self._part._landed is not None and content.isVisible() and not content.geometry().isEmpty():
            was = pane.frame
            spot = pane.spot(content.geometry(), self.stack.geometry(), self._covered)
            if pane.frame != was:                # 手机版的那一框画在界面页上，跟着网页走
                self._part.show("site", pane.view())
        if spot != self._spot:
            self._spot = spot
            engine.place(spot)

    def hold(self, rect):
        super().hold(rect)
        self.place_site()

    def land(self, rect, cover=None):
        super().land(rect, cover)
        self.place_site()

    def show_content(self):
        super().show_content()
        self.draw_site()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.draw_site()

    def _on_tab_changed(self, index):
        super()._on_tab_changed(index)
        self.draw_site()

    def _drop_browser_view(self, tab_id):
        super()._drop_browser_view(tab_id)
        if loop.alive(self):
            self.draw_site()

    # ── 外壳报来的 ──

    def _of(self, tab_id, then):
        entry = self._bviews.get(tab_id)
        if entry is not None:
            then(entry[0])

    def _ask(self, words, answer):
        """网站要用户答的：画在它自己那个标签里。没看着它的话说一声。"""
        entry = self._bviews.get(words.get("tab")) or self._bviews.get(page.current_tab_id())
        if entry is None:
            answer(None)
            return
        pane = entry[0]
        pane.ask(words, answer)
        if pane is not self._site() or not self.isVisible():
            from ..control.site_view import who
            self._say(f"{who(words['url'])} 在等你回答，在右侧的浏览器标签里")

    def _unask(self, number):
        for pane, _label in self._bviews.values():
            pane.unask(number)

    def _stopped(self, kind, _url, _text):
        """用户自己点出来、外壳当场拦下的。证书的有整页说明，不用再说。"""
        if kind == "confirm":
            pane = self._site()
            (pane.flash if pane is not None else self._say)(STAYED)

    # ── 界面页报上来的（经 web_message_view 分过来）──

    def _at(self, key) -> SitePane | None:
        pane = self._site()
        return pane if pane is not None and pane.key == key else None

    def _got_siteGo(self, key, text):
        if pane := self._at(key):
            pane.go(text)

    def _got_siteDo(self, key, what):
        if pane := self._at(key):
            pane.do(what)

    def _got_siteMore(self, key, x, y):
        if pane := self._at(key):
            pane.more(x, y)

    def _got_siteOpen(self, key, row):
        if pane := self._at(key):
            pane.open_row(row)

    def _got_siteHalt(self, key):
        """状态卡上的「停止」：停的是正在用浏览器的那个会话（窗口的 _stop_browser_driver）。"""
        pane = self._at(key)
        if pane is not None and pane.model_active:
            pane._stopping = True
            pane.draw()
            pane.stop_requested.emit()

    def _got_siteAnswer(self, key, id, how, text, mute):
        if pane := self._at(key):
            pane.answer(id, how, text, mute)

    def _got_siteLogin(self, key, id, user, password):
        if pane := self._at(key):
            pane.login(id, user, password)

    def _got_siteSaved(self, key, what):
        if pane := self._at(key):
            pane.saved(what)

    def _got_siteTools(self, key, height):
        if pane := self._at(key):
            pane.tools_height(height)
