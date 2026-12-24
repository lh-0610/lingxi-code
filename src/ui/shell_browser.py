"""外壳里的侧栏浏览器在界面这边的一半：文件面板的网页标签，和网页露在哪。

网页是外壳开的，画在界面页上面、文件面板给内容留出来的那一块（和 Qt 版盖在网页上的 Qt 控件是同一块地方），所以：
- **盖住了什么就得让开**：弹窗、菜单开着时网页整个收起来；任务面板的浮层压着它时只露没被压住的那截，里面不重排。
- **先说收起来、再画弹窗**：两句话走同一根管道，外壳照先后做。
- 挪动照旧等界面画到了再挪（web_panels.WebPanels.land）。

地址栏、提示页、下载、弹框、「灵犀的鼠标」还没有，下一步做；要用的状态和动作都在 browser/shell_engine.py。
"""
import shiboken6
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QWidget

from ..browser import page, security
from ..browser.bridge import get_bridge
from .file_panel import _norm, browser_tab_id, is_browser_key
from .web_panels import WebFilePanel

NOTHING_OPEN = "还没有打开的网页：让灵犀打开一个，它就在这里显示（地址栏下一步做）"
_LINGER_MS = 900                 # 两次动作之间的空当不收「操作中」，免得一闪一闪（同 Qt 版）


class SitePane(QWidget):
    """一个网页标签：标签上写什么、灵犀是不是正在操作它。接口取 FilePanel 用到的那几个，同 browser_panel.BrowserView。"""

    closed = Signal()
    tab_state_changed = Signal()
    stop_requested = Signal()
    background_requested = Signal()
    close_requested = Signal()

    def __init__(self, tab_id, say):
        super().__init__()
        self.tab_id, self._say = tab_id, say
        self.model_active = False
        self._linger = QTimer(self, singleShot=True, interval=_LINGER_MS)
        self._linger.timeout.connect(lambda: self._active(False))
        engine = get_bridge()
        engine.activity.connect(self._on_activity)
        engine.tab_changed.connect(self._on_changed)

    def _tab(self):
        b = page._browser
        return b.tab(self.tab_id) if b is not None else None

    @property
    def failed(self) -> bool:
        t = self._tab()
        return t is not None and bool(t.failed)

    def page_url(self) -> str:
        t = self._tab()
        return t.url if t is not None else ""

    def tab_title(self) -> str:
        t = self._tab()
        if t is None or not t.url or t.url == "about:blank":
            return "新标签页"
        if t.failed:
            return "无法访问"
        if t.title and t.title != t.url and not t.title.startswith(("http://", "https://")):
            return t.title
        return t.url.split("://", 1)[-1].split("/", 1)[0]

    def tab_icon(self):
        return None

    def _on_changed(self, tab_id):
        if tab_id == self.tab_id:
            self.tab_state_changed.emit()

    def _on_activity(self, text):
        if text and page.current_tab_id() == self.tab_id:
            self._linger.stop()
            self._active(True)
        elif not text and self.model_active:
            self._linger.start()

    def _active(self, on):
        if on != self.model_active:
            self.model_active = on
            self.tab_state_changed.emit()

    def navigate(self, url):
        why = security.validate_url((url or "").strip())
        if why:
            self._say(why)
        else:
            get_bridge().visit(url.strip())

    def flash(self, text):
        self._say(text)

    def show_download_done(self, path, ok):
        self._say(f"已下载 {path}" if ok else f"没下载成：{path}")

    def apply_theme(self):
        """网页的颜色是网站自己的。"""

    def detach(self):
        self._linger.stop()

    def release(self):
        self.detach()
        page.close_tab(self.tab_id)


class ShellFilePanel(WebFilePanel):
    """covered()：有没有弹窗、菜单盖着；say(话)：在界面上说一声。"""

    def __init__(self, part, theme_lookup, covered, say):
        self._covered, self._say = covered, say
        self._spot = None                        # 上次告诉外壳网页露在哪
        super().__init__(part, theme_lookup)

    def _make_browser_view(self, tab_id):
        return SitePane(tab_id, self._say)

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

    def open_last_browser(self):
        if page.is_browser_open():
            super().open_browser("")
        else:
            self._say(NOTHING_OPEN)

    def new_browser_tab(self):
        self._say("空白标签要有地址栏才用得上，下一步做；要开新的让灵犀开")

    # ── 网页露在哪 ──

    def place_site(self):
        """每次摆法变了、换了标签、有东西盖上来或者走了都叫一次；和上次一样就不说。"""
        engine = get_bridge()
        if not hasattr(engine, "place"):
            return
        spot, content, stack = None, self.content, self.stack
        key = _norm(self.current_path())
        # 还没落过地的（面板刚开、界面没画到）先不露：那时的大小是控件的默认值，网页会照着它重排一遍
        if (is_browser_key(key) and browser_tab_id(key) in self._bviews and self._part._landed is not None and content.isVisible()
                and not content.geometry().isEmpty() and not self._covered()):
            box, inner = content.geometry(), stack.geometry()
            spot = {"tab": browser_tab_id(key), "box": [box.x(), box.y(), box.width(), box.height()],
                    "page": [inner.x(), inner.y(), inner.width(), inner.height()]}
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
        self.place_site()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.place_site()

    def _on_tab_changed(self, index):
        super()._on_tab_changed(index)
        self.place_site()

    def _drop_browser_view(self, tab_id):
        super()._drop_browser_view(tab_id)
        if shiboken6.isValid(self):
            self.place_site()
