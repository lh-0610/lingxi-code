"""网页版右侧面板在 Python 这边的一半：外壳归网页画，标签里还是 Qt 的内容（文件差异、文档预览、浏览器、调试）浮在
外壳留出来的那块上。

- `WebFilePanel` 接口和 file_panel.FilePanel 一样（标签怎么开关、浏览器标签怎么跟着走都用它的），自己在布局里只是个
  占位的：不画、鼠标穿过去。各块多宽、谁让位照旧由 control/panels.py 定。
- **内容区等网页说外壳画到那儿了再挪**（`aim` / `land`）。Qt 控件一挪就上屏，网页要晚一两帧：不等的话拖宽时两边
  一路错开（实测快拖时九成的画面对不上，等了是两三成），开关面板时内容先冒出来、外壳后到。
- 网页只报点了哪个编号，路径和网址由这里查。
"""
import shiboken6
from PySide6.QtCore import QObject, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QStackedWidget, QWidget

from ..control import panels
from .file_panel import FilePanel, _norm
from .web_message_view import PagePart, _data_url

# 外壳的尺寸，和 Qt 版一样；web/src/panels/panels.css 按同样的数摆（test_web_panels 量着核对）
_LEFT, _RIGHT, _BOTTOM = 13, 12, 8       # 内容离外壳左、右、下边
_TABS, _BANNER, _PATH, _HINT = 44, 46, 22, 18    # 顶上每一行连同它下面的空当


class WebPanels(PagePart):
    """接在 WebMessageView 上：`view.panels`。window 是主窗口。"""

    LATE_MS = 120                        # 网页一直不说画好了（窗口被挡住、正忙）：不再等

    def __init__(self, view, window):
        super().__init__(view, window)
        self.files = None                # WebFilePanel，它自己登记
        self._aims = []                  # 内容区要挪到的地方，等网页画到：(第几次摆法, 窗口多大, 在哪)
        self._late = QTimer(self, singleShot=True, interval=self.LATE_MS)
        self._late.timeout.connect(self._settle)
        view.panels = self
        view.page_lost.connect(lambda _why: self.files.show_content())
        view.ready.connect(lambda: self.files.show_content())

    # ── 摆在哪 ──

    def places(self) -> tuple:
        """告诉网页的那几个数。说离右边多远、多宽：拖窗口边时不变，不用一帧一帧追着改。"""
        return (self._file_place(),)

    def taken(self) -> int:
        """右边一共被占了多宽。"""
        place = self._file_place()
        return 0 if place is None else place["right"] + (place["width"] or self.files.width())

    def _file_place(self):
        fp = self.files
        if fp is None or fp.isHidden():
            return None
        return {"right": self._view._host.width() - fp.x() - fp.width(), "width": 0 if fp.is_expanded() else fp.width(), "top": fp.shell_height()}

    def aim(self):
        fp = self.files
        if fp is None or fp.isHidden():
            self._aims.clear()
            return
        want = (self._view.seq, self._view._host.size(), fp.content_rect())
        if (self._aims[-1][1:] if self._aims else fp.landed) != want[1:]:
            self._aims.append(want)
            fp.hold(want[2])
            if not self._late.isActive():
                self._late.start()

    def land(self, seq, width, height):
        """网页画出来了：窗口这么大、第 seq 次说的摆法。挪到那时候该在的地方，不是挪到最新的——最新的它还没画。"""
        done = [i for i, (n, size, _rect) in enumerate(self._aims) if n <= seq and size == QSize(width, height)]
        if done:
            self._put(done[-1])

    def _settle(self):
        if self._aims:
            self._put(len(self._aims) - 1)

    def _put(self, i):
        self.files.land(*self._aims[i][1:])
        del self._aims[:i + 1]
        if not self._aims:
            self._late.stop()

    def restore(self):
        self.files.drop_edge()               # 拖到一半页面没了：收不到松手了
        super().restore()

    # ── 网页报上来的 ──

    def _got_pickTab(self, key):
        self.files.pick(key)

    def _got_closeTab(self, key):
        data = self.files.tab_of(key)
        if data is not None:
            self.files.close_file(data)

    def _got_newWebTab(self):
        if self.files.has_browser():
            self.files.new_browser_tab()

    def _got_expandBrowser(self, on):
        self.files.expand_requested.emit(on)

    def _got_collapsePanel(self):
        self.files.collapse()

    def _got_grabEdge(self, x):
        self.files.grab_edge(x)

    def _got_dragEdge(self, x):
        if self.files.drag_edge(x):
            self._view.tell_layout()         # 当场说：跟手

    def _got_dropEdge(self):
        self.files.drop_edge()


class _Tabs(QObject):
    """开着哪些标签、停在哪一个。接口取 FilePanel 用到的那几个 QTabBar 方法，次序和它一样；画由网页画。"""

    currentChanged = Signal(int)

    def __init__(self, parent):
        super().__init__(parent)
        self._data, self._at = [], -1

    def count(self):
        return len(self._data)

    def tabData(self, i):
        return self._data[i] if 0 <= i < len(self._data) else None

    def currentIndex(self):
        return self._at

    def setCurrentIndex(self, i):
        if 0 <= i < len(self._data) and i != self._at:
            self._at = i
            self.currentChanged.emit(i)

    def setTabData(self, i, data):
        self._data[i] = data

    def insertTab(self, i):
        self._data.insert(i, None)           # 和 QTabBar 一样，发 currentChanged 时还不知道是哪个标签
        if len(self._data) == 1:
            self.setCurrentIndex(0)
        elif i <= self._at:
            self._at += 1                    # 插在前面：停着的还是那一个

    def removeTab(self, i):
        del self._data[i]
        if i < self._at:
            self.setCurrentIndex(self._at - 1)
        elif i == self._at:                  # 关的是正看着的：换到右边那个，没有就左边
            self._at = -1
            if self._data:
                self.setCurrentIndex(min(i, len(self._data) - 1))
            else:
                self.currentChanged.emit(-1)


class WebFilePanel(FilePanel):
    """文件面板：标签和内容的规矩用 FilePanel 的，外壳换成发给网页。"""

    def __init__(self, view, window, theme_lookup):
        self._view = view
        self._part = view.panels or WebPanels(view, window)
        self._part.files = self
        self._keys = {}                      # 标签 → 发给网页的编号
        self.landed = None                   # 内容区现在按哪个窗口大小、摆在哪
        super().__init__(None, theme_lookup)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def _build_ui(self):
        self.tabs = _Tabs(self)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.content = QWidget(self._view._host)         # 网页上面；里面的内容可以比它宽，露出来的只是这一块
        self.content.setObjectName("panelContent")
        self.content.setAttribute(Qt.WA_StyledBackground, True)
        self.content.hide()
        self.stack = QStackedWidget(self.content)

    # ── 画外壳：都变成「重新算一份发过去」 ──

    def _paint_shell(self):
        self.content.setStyleSheet(f"#panelContent {{ background: {self._t('sidebar_bg')}; }}")

    def _insert_tab(self, index, data, text, tip, close_tip, label=None):
        self.tabs.insertTab(index)
        self.tabs.setTabData(index, data)
        self.sync()
        return index

    def _browser_label(self):
        return None

    def _text_label(self, text):
        return None

    def _draw_badge(self, key, entry):
        self.sync()

    def _draw_browser_btns(self):
        self.sync()

    def _paint_expand_btn(self):
        self.sync()

    def _draw_banner(self):
        self.sync()

    def _refresh_browser_tab(self, tab_id=None):
        self.sync()

    def _sync_header(self):
        self.sync()

    def sync(self):
        path, hint = self._head()
        self._part.show("fileShell", {
            "tabs": [self._tab(i) for i in range(self.tabs.count()) if self.tabs.tabData(i)], "web": self.has_browser(), "expanded": self.is_expanded(),
            "banner": self.banner_kind(), "said": self._banner_said if self.banner_kind() else "", "path": path, "hint": hint})
        self._moved()                        # 顶上多一行少一行，内容区跟着挪

    def _head(self) -> tuple:
        """文件标签才有的两行：路径和说明。文档的说明在预览里，不写第二遍。"""
        key = _norm(self.current_path())
        if key in self._docs:
            return key, ""
        return (key, self._hints.get(key, self.DEFAULT_HINT)) if key in self._panes else ("", "")

    def _tab(self, i) -> dict:
        data = self.tabs.tabData(i)
        key = _norm(data)
        view = {"key": self._keys.setdefault(key, f"p{len(self._keys)}"), "text": key.rsplit("/", 1)[-1] or key, "tip": key,
                "close": "", "icon": "", "busy": False, "current": i == self.tabs.currentIndex()}
        view["close"] = f"关闭 {view['text']}"
        page = next((v for tid, (v, _label) in self._bviews.items() if key == f"lingxi:browser#{tid}"), None)
        entry = self._widget_tabs.get(key)
        if page is not None:
            view.update(text=page.tab_title() or "新标签页", tip=self._browser_tip(page), close="关闭这个网页", icon=self._icon(page.tab_icon()),
                        busy=bool(page.model_active and not page.failed))
        elif entry is not None:
            text = entry["text"]
            view.update(text=f"{text} {entry['badge']}" if entry["badge"] else text, tip=entry["tip"], close=f"收起「{text}」标签")
        return view

    def _icon(self, icon) -> str:
        """网站的图标：只拿画出来的像素，重新编码成 PNG，网站给的文件不进我们的页面。"""
        return "" if icon is None or icon.isNull() else _data_url(icon.pixmap(QSize(28, 28)).toImage())

    # ── 内容区 ──

    def shell_height(self) -> int:
        path, hint = self._head()
        return _TABS + (_BANNER if self.banner_kind() else 0) + (_PATH if path else 0) + (_HINT if hint else 0)

    def content_rect(self) -> QRect:
        """外壳留出来的那块，窗口坐标。"""
        top = self.shell_height()
        return QRect(self.x() + _LEFT, self.y() + top, max(0, self.width() - _LEFT - _RIGHT), max(0, self.height() - top - _BOTTOM))

    def hold(self, rect):
        """要挪到 rect、网页还没画到：先让出不该再占的地方，绝不伸到外壳外面去；多出来的等画好了再占。"""
        now = self.content.geometry()
        self.content.setGeometry(now & rect)
        if now.contains(rect):               # 变窄：里面马上按新的排
            self.stack.setGeometry(0, 0, rect.width(), rect.height())
        else:
            self.stack.move(now.topLeft() - self.content.pos())

    def land(self, size, rect):
        self.landed = (size, rect)
        self.content.setGeometry(rect)
        self.stack.setGeometry(0, 0, rect.width(), rect.height())

    def show_content(self):
        """页面没了、不会自己再重来的时候外壳也没了：内容不能悬在空处没法关，一起藏起来。标签都留着，重新加载就回来。"""
        self.content.setVisible(self.isVisible() and not self._view.lost)

    def _moved(self):
        if shiboken6.isValid(self._view):    # 窗口销毁时网页先没了，这边才藏起来
            self._view.place_soon()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._moved()

    def resizeEvent(self, event):
        super(FilePanel, self).resizeEvent(event)
        self._moved()

    def showEvent(self, event):
        super().showEvent(event)
        self.show_content()
        self._moved()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.content.hide()
        self.land(None, QRect())             # 再打开时先不露，等外壳画好
        self._moved()

    # ── 标签、左边缘 ──

    def tab_of(self, key):
        """编号 → 标签；已经关掉的没有。"""
        return next((d for d in self.paths() if self._keys.get(_norm(d)) == key), None)

    def pick(self, key):
        for i, data in enumerate(self.paths()):
            if self._keys.get(_norm(data)) == key:
                self.tabs.setCurrentIndex(i)

    def grab_edge(self, x):
        if self.isVisible() and not self.is_expanded():
            self._drag_from = (x, self.width())

    def drag_edge(self, x) -> bool:
        if self._drag_from is None:
            return False
        start_x, start_w = self._drag_from
        self.setFixedWidth(panels.dragged(start_w, start_x, x, self.MIN_WIDTH, self._max_width()))
        return True

    def drop_edge(self):
        if self._drag_from is not None:
            self._drag_from = None
            self.width_changed.emit(self.width())
