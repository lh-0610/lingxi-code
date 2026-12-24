"""网页版右侧面板在 Python 这边的一半：摆在哪，和文件面板的外壳。标签里还是 Qt 的内容（浏览器、调试）浮在外壳留出来的
那块上，其余也归网页画：文件差异在 web_bodies.py，文档预览在 web_docs.py，「后台任务」页在 web_background.py。任务面板在
web_task.py。

- `WebFilePanel` 接口和 file_panel.FilePanel 一样（标签怎么开关、浏览器标签怎么跟着走都用它的），自己在布局里只是个
  占位的：不画、鼠标穿过去。各块多宽、谁让位照旧由 control/panels.py 定。
- **内容区等网页说外壳画到那儿了再挪**（`aim` / `land`）。Qt 控件一挪就上屏，网页要晚一两帧：不等的话拖宽时两边
  一路错开（实测快拖时九成的画面对不上，等了是两三成），开关面板时内容先冒出来、外壳后到。
- **浮层盖不住 Qt 控件**：网页在最底层。任务面板当浮层时，被它压住的 Qt 内容只露浮层左边那一截（剪掉，里面不重排），
  收起浮层再整个露出来。看上去和真盖在上面一样。
- 网页只报点了哪个编号，路径和网址由这里查。
"""
from ..box import Point, Rect, Size, Stack, Widget, see_through
from ..control import panels
from ..loop import PLAIN, Object, Signal, Timer, alive
from .desktop import clipboard
from .file_panel import BACKGROUND_KEY, DEBUG_KEY, FilePanel, _norm
from .web_bodies import COLOUR_MAX, WebBodies, WebPane
from .web_message_view import PagePart

if not PLAIN:                # 标签里浮着 Qt 控件的时候才要的
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QRegion

    from .web_message_view import _data_url

# 外壳的尺寸，和 Qt 版一样；web/src/panels/panels.css 按同样的数摆（test_web_panels 量着核对）
_LEFT, _RIGHT, _BOTTOM = 13, 12, 8       # 内容离外壳左、右、下边
_TABS, _BANNER, _PATH, _HINT = 44, 46, 22, 18    # 顶上每一行连同它下面的空当


class WebPanels(PagePart):
    """接在 WebMessageView 上：`view.panels`，窗口上是 `web_panels`。window 是主窗口。"""

    LATE_MS = 120                        # 网页一直不说画好了（窗口被挡住、正忙）：不再等

    def __init__(self, view, window):
        super().__init__(view, window)
        self.view = view
        self.files = self.task = self.background = self.debug = None      # WebFilePanel / WebTaskPanel / WebBackground / WebDebug，各自登记
        self.site = None                 # 网页标签（外壳才有，shell_browser.ShellFilePanel）
        self.bodies = WebBodies(lambda key: self.files.body_of(key))      # 差异和预览的点击分给那一份
        self.scrolled = {}              # 哪块滚到哪了：页面重来时照着滚回去
        self._landed = None              # Qt 内容现在按什么摆的：(窗口多大, 文件面板的内容区, 浮层从哪儿开始盖)
        self._aims = []                  # 要挪到的地方，等网页画到：(第几次摆法, 同上三样)
        self._late = Timer(self, singleShot=True, interval=self.LATE_MS)
        self._late.timeout.connect(self._settle)
        view.panels = self
        view.page_lost.connect(lambda _why: self._page_changed())
        view.ready.connect(self._page_changed)

    def _page_changed(self):
        """页面没了（不会自己再重来），或者又好了。"""
        self.files.show_content()
        self.view.place_soon()

    # ── 摆在哪 ──

    def places(self) -> tuple:
        """告诉网页的那几个数。说离右边多远、多宽：拖窗口边时不变，不用一帧一帧追着改。"""
        t = self.task
        return self._file_place(), None if t is None or t.isHidden() else {"width": t.width(), "over": self.cover() is not None}

    def taken(self) -> int:
        """右边一共被占了多宽。"""
        file, task = self.places()
        return max(0 if file is None else file["right"] + self.files.width(), 0 if task is None else task["width"])

    def cover(self):
        """任务面板当浮层时从哪儿开始盖（窗口里的横坐标）；没有浮层是 None。"""
        t = self.task
        if t is None or t.isHidden() or self._w._task_panel_docked or self._view.lost:
            return None
        return self._view._host.width() - t.width()

    def covers_chat(self) -> bool:
        cover, edges = self.cover(), self._view._edges
        return cover is not None and edges is not None and cover < self._view._host.width() - edges["right"]

    def _file_place(self):
        fp = self.files
        if fp is None or fp.isHidden():
            return None
        return {"right": self._view._host.width() - fp.x() - fp.width(), "width": 0 if fp.is_expanded() else fp.width(), "top": fp.shell_height()}

    def aim(self):
        fp = self.files
        want = (self._view._host.size(), None if fp is None or fp.isHidden() else fp.content_rect(), self.cover())
        if (self._aims[-1][1:] if self._aims else self._landed) != want:
            self._aims.append((self._view.seq, *want))
            if want[1] is not None:
                fp.hold(want[1])
            if not self._late.isActive():
                self._late.start()

    def land(self, seq, width, height):
        """网页画出来了：窗口这么大、第 seq 次说的摆法。挪到那时候该在的地方，不是挪到最新的——最新的它还没画。"""
        done = [i for i, (n, size, *_where) in enumerate(self._aims) if n <= seq and size == Size(width, height)]
        if done:
            self._put(done[-1])

    def _settle(self):
        if self._aims:
            self._put(len(self._aims) - 1)

    def _put(self, i):
        self._landed = _size, rect, cover = self._aims[i][1:]
        del self._aims[:i + 1]
        if not self._aims:
            self._late.stop()
        if rect is not None and not self.files.isHidden():       # 窗口在托盘里也照摆：回来时不会再说一次
            self.files.land(rect, cover)
        if PLAIN:
            return
        footer = self._w.footer_layout.parentWidget()
        left = footer.width() if cover is None else cover - footer.x()
        footer.clearMask() if left >= footer.width() else footer.setMask(QRegion(0, 0, max(1, left), footer.height()))

    def restore(self):
        for panel in (self.files, self.task):
            if panel is not None:
                panel.drop_edge()            # 拖到一半页面没了：收不到松手了
        super().restore()
        if self.background is not None:
            self.background.restore()
        for body in self.files.bodies():
            body.restore()
        for name, top in self.scrolled.items():
            self._view._send("panelScroll", name, top)

    # ── 网页报上来的 ──

    def _got_panelScrolled(self, name, top):
        self.scrolled[name] = top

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

    def _got_textMenu(self, x, y, text):
        """文件正文、命令输出、路径这些能选的字上点了右键。"""
        from . import context_menus as cm
        menu = cm.make_menu(self._view)
        cm.add_item(menu, "复制", lambda: clipboard.setText(text), shortcut="Ctrl+C", enabled=bool(text))
        cm._quote_item(menu, text)
        menu.addSeparator()
        cm.add_item(menu, "全选", lambda: self._view._send("textSelectAll"), shortcut="Ctrl+A")
        menu.exec(self._view.view.mapToGlobal(Point(x, y)))
        menu.deleteLater()

    def _panel(self, name):
        return self.files if name == "file" else self.task

    def _got_grabEdge(self, panel, x):
        if panel == "task" or not self.files.is_expanded():          # 放大着铺满了，没有宽度可拖
            self._panel(panel).grab_edge(x)

    def _got_dragEdge(self, panel, x):
        if self._panel(panel).drag_edge(x):
            if self.cover() is not None:
                self._w._position_task_panel_overlay()
            self._view.tell_layout()         # 当场说：跟手

    def _got_dropEdge(self, panel):
        self._panel(panel).drop_edge()


class Place:
    """右侧面板在布局里占着的那块地方：自己不画、鼠标穿过去，动了就告诉网页。混进 box.Widget 用。"""

    _view = _drag_from = None                # 拖宽时：(按下时鼠标在哪, 按下时多宽)

    def _moved(self):
        if alive(self._view):    # 窗口销毁时网页先没了，这边才藏起来
            self._view.place_soon()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._moved()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._moved()

    def showEvent(self, event):
        super().showEvent(event)
        self._moved()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._drag_from = None               # 藏起来就当松手了：网页上那条边没了，松手那一下不会再来
        self._moved()

    def grab_edge(self, x):
        if self.isVisible():
            self._drag_from = (x, self.width())

    def drag_edge(self, x) -> bool:
        if self._drag_from is None:
            return False
        start_x, start_w = self._drag_from
        self.setFixedWidth(panels.dragged(start_w, start_x, x, self.MIN_WIDTH, min(self.MAX_WIDTH, self.max_width_fn())))
        return True

    def drop_edge(self):
        if self._drag_from is not None:
            self._drag_from = None
            self.width_changed.emit(self.width())


class _Tabs(Object):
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


class WebFilePanel(Place, FilePanel):
    """文件面板：标签和内容的规矩用 FilePanel 的，外壳换成发给网页。"""

    def __init__(self, part: WebPanels, theme_lookup):
        self._part, self._view = part, part.view
        part.files = self
        self._keys = {}                      # 标签 → 发给网页的编号
        super().__init__(None, theme_lookup)
        see_through(self)

    def _build_ui(self):
        self.tabs = _Tabs(self)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.content = Widget(self._view._host)         # 网页上面；里面的内容可以比它宽，露出来的只是这一块
        self.content.setObjectName("panelContent")
        if not PLAIN:
            self.content.setAttribute(Qt.WA_StyledBackground, True)
        self.content.hide()
        self.stack = Stack(self.content)

    # ── 画外壳：都变成「重新算一份发过去」 ──

    def _paint_shell(self):
        """内容归网页画的标签：内容区这时只占个位子，看得穿、点得穿。"""
        if PLAIN:
            return
        through = bool(self._body()[0])
        qss = f"#panelContent {{ background: {'transparent' if through else self._t('sidebar_bg')}; }}"
        if self.content.styleSheet() != qss:             # 拖宽时一路都会来，重设一次里面的控件就全重新匹配一遍样式
            self.content.setAttribute(Qt.WA_TransparentForMouseEvents, through)
            self.content.setStyleSheet(qss)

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

    def set_expanded(self, on):
        if on:
            self._drag_from = None           # 铺满了没有宽度可拖：放大前按住的、机器忙时晚到的，都当松手
        super().set_expanded(on)

    def _draw_banner(self):
        self.sync()

    def _refresh_browser_tab(self, tab_id=None):
        self.sync()

    def _sync_header(self):
        self.sync()

    def sync(self):
        path, hint = self._head()
        body, at = self._body()
        self._paint_shell()
        self._part.show("fileShell", {
            "tabs": [self._tab(i) for i in range(self.tabs.count()) if self.tabs.tabData(i)], "web": self.has_browser(), "expanded": self.is_expanded(),
            "banner": self.banner_kind(), "said": self._banner_said if self.banner_kind() else "", "path": path, "hint": hint,
            "body": body, "at": at})
        self._moved()                        # 顶上多一行少一行，内容区跟着挪

    # ── 归网页画的内容 ──

    def _body(self) -> tuple:
        """正看着的标签归网页画的是哪种、哪一份；Qt 控件是空的。"""
        key = _norm(self.current_path())
        view = self._panes.get(key) or self._docs.get(key)
        return ({BACKGROUND_KEY: "background", DEBUG_KEY: "debug"}.get(key, ""), "") if view is None else (view.kind, view.key)

    def bodies(self) -> list:
        return [*self._panes.values(), *self._docs.values()]

    def body_of(self, key):
        return next((b for b in self.bodies() if b.key == key), None)

    def _make_pane(self):
        return WebPane(self._view)

    def _make_doc(self, full_path, changes):
        from .web_docs import WebDoc             # 用到才导入：不看文档就不加载 PDF 那一套
        return WebDoc(self._view, full_path, changes)

    def _discard(self, view):
        view.close_body()
        super()._discard(view)

    def _spans_for(self, key, rows):
        return {} if any(len(str(text)) > COLOUR_MAX for _no, _kind, text in rows) else super()._spans_for(key, rows)

    def _fill(self, view, rows):
        view.show_rows(rows, self._spans_for(self._path_of(view), rows), view.goto_line)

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
                "close": "", "icon": "", "busy": False, "wants": False, "current": i == self.tabs.currentIndex()}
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
        return "" if icon is None or icon.isNull() else _data_url(icon.pixmap(Size(28, 28)).toImage())

    # ── 内容区 ──

    def shell_height(self) -> int:
        path, hint = self._head()
        return _TABS + (_BANNER if self.banner_kind() else 0) + (_PATH if path else 0) + (_HINT if hint else 0)

    def content_rect(self) -> Rect:
        """外壳留出来的那块，窗口坐标。"""
        top = self.shell_height()
        return Rect(self.x() + _LEFT, self.y() + top, max(0, self.width() - _LEFT - _RIGHT), max(0, self.height() - top - _BOTTOM))

    def hold(self, rect):
        """要挪到 rect、网页还没画到：先让出不该再占的地方，绝不伸到外壳外面去；多出来的等画好了再占。"""
        now = self.content.geometry()
        self.content.setGeometry(now & rect)
        if now.contains(rect):               # 变窄：里面马上按新的排
            self.stack.setGeometry(0, 0, rect.width(), rect.height())
        else:
            self.stack.move(now.topLeft() - self.content.pos())

    def land(self, rect, cover=None):
        shown = rect if cover is None else rect & Rect(0, 0, cover, rect.bottom() + 1)
        self.content.setGeometry(shown if shown.isValid() else Rect(rect.topLeft(), Size(0, rect.height())))
        self.stack.setGeometry(0, 0, rect.width(), rect.height())

    def show_content(self):
        """页面没了、不会自己再重来的时候外壳也没了：内容不能悬在空处没法关，一起藏起来。标签都留着，重新加载就回来。"""
        self.content.setVisible(self.isVisible() and not self._view.lost)

    def showEvent(self, event):
        super().showEvent(event)
        self.show_content()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.content.hide()
        if self.isHidden():                  # 面板自己关了：再打开时先不露，等外壳画好。窗口收进托盘不算，外壳还在
            self.content.setGeometry(Rect())
            self._part._landed = None
            self._part._aims.clear()

    # ── 标签 ──

    def tab_of(self, key):
        """编号 → 标签；已经关掉的没有。"""
        return next((d for d in self.paths() if self._keys.get(_norm(d)) == key), None)

    def pick(self, key):
        for i, data in enumerate(self.paths()):
            if self._keys.get(_norm(data)) == key:
                self.tabs.setCurrentIndex(i)
