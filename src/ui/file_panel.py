"""对话区右边的文件面板：点任务面板里的改动文件，就在这里开一个标签页看它此刻的差异。

像 Claude 桌面版那样停靠在对话区右边——不弹模态、不挡对话，看文件的同时照常能读能输入：

- 一个文件一个标签页，同一个文件再点只是切过去，不会重复开；标签上有 ×，面板右上的
  「收起 ×」只隐藏面板、标签和网页都保留（再点顶栏按钮恢复）；关到没有标签时面板自动
  收起（对话区恢复原来的宽度）；
- 顶部一行是当前文件的完整路径，正文按行显示、带行号（新文件一侧的行号）；diff 里新增的
  行标绿、删除的行标红，hunk 头和 diff 头另给色调；代码行再做一层语法高亮（关键字、字符串、
  注释、数字、函数 / 类名分开上色，见 ui/syntax_highlight.py）——整行底色保留，颜色只叠在
  文字上；认不出语言、没装语法库或文件太大时就不高亮，照原样显示；
- 左边缘可以拖动改宽度（和任务面板同一套手感），宽度由 窗口 记进界面偏好；
- 办公文档和 PDF 开的是预览（web_docs.WebDoc）：成品的页面，另有「改动」看文字对比；
- 除了文件和浏览器，「后台」（后台任务）和「调试」（原 F12 独立窗口）也是这里的标签
  （open_widget_tab）：控件由 窗口 持有、常驻复用，关标签只是摘下来藏起，不销毁、不停命令。

这里只管标签怎么开关、停在哪一个；差异内容由窗口用 tools_git.file_diff_lines 取好后交进来，怎么画在 web_panels.WebFilePanel。
"""
from __future__ import annotations

from typing import Callable

from ..box import Box
from ..control import panels
from ..loop import Signal, Timer, alive
from . import syntax_highlight


def _norm(path: str) -> str:
    """同一个文件的两种写法（反斜杠 / 正斜杠）算同一个标签页。"""
    return (path or "").replace("\\", "/")

_DONE_BANNER_MS = 8000          # 「回复完了」那条自己收起
_BROWSER_TIP = "模型可操作的侧边栏浏览器（F12 开发者工具）"


# 浏览器标签的哨兵 tabData（不是文件路径）：paths() 只用来判面板空不空，无持久化顾虑。
# 每个网页一个标签：lingxi:browser#<标签 id>；单独的 BROWSER_KEY 指「当前那个网页标签」
BROWSER_KEY = "lingxi:browser"


def browser_key(tab_id) -> str:
    return f"{BROWSER_KEY}#{tab_id}"


def is_browser_key(key) -> bool:
    return bool(key) and (key == BROWSER_KEY or str(key).startswith(BROWSER_KEY + "#"))


def browser_tab_id(key):
    try:
        return int(str(key).split("#", 1)[1])
    except (IndexError, ValueError):
        return None
BACKGROUND_KEY = "lingxi:background"
DEBUG_KEY = "lingxi:debug"


class FilePanel(Box):
    """停靠在对话区右侧的文件面板（见模块说明）。"""

    MIN_WIDTH, DEFAULT_WIDTH, MAX_WIDTH = panels.FILE_MIN, panels.FILE_DEFAULT, panels.FILE_MAX
    DEFAULT_HINT = "此刻相对上次提交的差异（当前状态，不是哪一轮保存下来的历史）"

    closed = Signal()              # 面板收起了（标签都关完了 / 点了「收起 ×」）
    shown_changed = Signal()       # 面板显示 / 隐藏了（顶栏地球按钮的「开着」跟着它）
    browser_stop_requested = Signal()   # 浏览器状态卡「停止」→ 窗口 停驱动浏览器的那个会话
    background_requested = Signal()     # 浏览器错误页「去后台看看」→ 窗口 开后台标签
    width_changed = Signal(int)    # 拖完松手时发，窗口 记进界面偏好
    expand_requested = Signal(bool)   # 放大键 / 还原键 /「回到对话」/ 放大时收起：窗口 改布局

    def __init__(self, parent: Box | None, theme_lookup: Callable[[str], str]):
        super().__init__(parent)
        self.setObjectName("filePanel")
        self.theme_lookup = theme_lookup
        self.setVisible(False)
        self.setFixedWidth(self.DEFAULT_WIDTH)
        self._drag_from = None               # 拖宽时：(按下时的全局 x, 按下时的宽度)
        # 窗口 给：窗口放不下时最多能拖多宽
        self.max_width_fn: Callable[[], int] | None = None
        self._panes: dict = {}   # 归一化路径 → 正文
        self._rows: dict[str, list] = {}        # 归一化路径 → 交进来的逐行差异（切主题要重画）
        self._full: dict[str, str] = {}         # 归一化路径 → 完整路径，用编辑器打开时要
        self._hints: dict[str, str] = {}        # 归一化路径 → 内容说明（diff / 新文件 / 无差异）
        self._spans: dict[str, dict] = {}       # 归一化路径 → {行下标: 高亮范围}（切主题不用重解析）
        self._docs: dict[str, Box] = {}     # 归一化路径 → 文档预览（WebDoc）
        # 浏览器：每个网页一个标签（key = lingxi:browser#<标签 id>），标签 id → (SitePane, 标签文字)
        self._bviews: dict[int, tuple] = {}
        self._user_collapsed = False            # 用户点「收起 ×」藏的：响应式布局别自动弹回来
        self._expanded = False                  # 浏览器放大着（对话区让出来了），见 set_expanded
        self._banner_kind = self._banner_said = ""   # 放大时顶上的提示：""（没有）/ confirm / done，和写着什么
        self._banner_timer = Timer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(lambda: self.hide_banner("done"))
        self._widget_tabs: dict[str, dict] = {}  # 后台 / 调试这类常驻控件标签：key → 控件与文案
        self._build_ui()
        self.apply_theme()
        # 浏览器开 / 关标签、当前标签换了：面板跟着变（模型点开新标签也看得见）。
        # 接这几个信号不会把浏览器起起来
        from ..browser import page as _bpage
        _bpage._notifier.tab_added.connect(self._on_browser_tab_added)
        _bpage._notifier.tab_closed.connect(self._on_browser_tab_closed)
        _bpage._notifier.current_changed.connect(self._on_browser_current_changed)
        _bpage._notifier.popup_blocked.connect(self._on_popup_blocked)
        _bpage._notifier.download_done.connect(self._on_download_done)

    # ── 浏览器标签的兼容入口：只有一个浏览器标签时代的调用方 / 测试 ──
    @property
    def _browser_view(self):
        """当前浏览器标签的视图（没开浏览器是 None）。"""
        entry = self._bviews.get(self._current_browser_id())
        return entry[0] if entry else None

    def _current_browser_id(self):
        from ..browser import page as _bpage
        cur = _bpage.current_tab_id()
        if cur in self._bviews:
            return cur
        return next(iter(self._bviews), None)

    def has_browser(self) -> bool:
        return bool(self._bviews)

    # ── 主题 ──
    def _t(self, key: str) -> str:
        try:
            return self.theme_lookup(key)
        except Exception:
            return "#64748b"

    def apply_theme(self):
        """面板、标签条、正文都按当前主题重新上色（正文要重画：行底色是逐块格式）。"""
        for view in self._panes.values():
            self._fill(view, self._rows.get(self._path_of(view)) or [])
        for view, _label in self._bviews.values():
            if alive(view):
                view.apply_theme()
        for view in self._docs.values():
            view.apply_theme()
        self.sync()

    # ── 标签页 ──
    def paths(self) -> list[str]:
        """开着的标签页（按标签顺序，原始路径写法）。"""
        return [self.tabs.tabData(i) for i in range(self.tabs.count())]

    def current_path(self) -> str:
        i = self.tabs.currentIndex()
        return self.tabs.tabData(i) if i >= 0 else ""

    def open_file(self, rel_path: str, rows: list, hint: str = "", line: int = 0, full_path: str = ""):
        """开一个文件标签页；已经开着就切过去，并把内容刷成最新（不重复开）。

        line > 0 时滚到那一行（回复正文里带行号的链接），0 表示停在文件开头。
        """
        key = _norm(rel_path)
        if not key:
            return
        self._hints[key] = hint or self.DEFAULT_HINT
        self._full[key] = full_path
        if key in self._panes:
            view = self._panes[key]
            view.goto_line = int(line or 0)
            self._rows[key] = list(rows or [])
            self._fill(view, self._rows[key])
            self.tabs.setCurrentIndex(self._tab_index(key))
            self.sync()
            self._show_self()
            return
        view = self._make_pane()
        view.goto_line = int(line or 0)
        self._panes[key] = view
        self._rows[key] = list(rows or [])
        self._fill(view, self._rows[key])
        self._add_file_tab(key, rel_path, view)

    def place_at(self, shown: int) -> tuple:
        """正看着的文件页面上第 shown 行（从 0 数）：(完整路径, 第几行)。看的不是文件差异是 ("", 0)。"""
        key = _norm(self.current_path())
        view = self._panes.get(key)
        return (self._full.get(key, ""), view.line_at(shown)) if view is not None and shown >= 0 else ("", 0)

    def open_document(self, rel_path: str, full_path: str, changes: Callable[[], list]):
        """开一份文档的预览；已经开着就切过去（它自己盯着文件变没变）。changes 给「改动」用，切过去才调。"""
        key = _norm(rel_path)
        if not key:
            return
        if key in self._docs:
            self.tabs.setCurrentIndex(self._tab_index(key))
            self.sync()
            self._show_self()
            return
        view = self._docs[key] = self._make_doc(full_path, changes)
        self._add_file_tab(key, rel_path, view)


    def _discard(self, view: Box):
        """关掉一份文件 / 文档的正文。"""
        self.stack.removeWidget(view)
        view.deleteLater()

    def _add_file_tab(self, key: str, rel_path: str, view: Box):
        self.stack.addWidget(view)
        self.tabs.setCurrentIndex(self._insert_tab(self.tabs.count(), rel_path))
        self._show_self()

    def open_browser(self, url: str = ""):
        """开浏览器（已开就切到当前那个网页标签）；url 非空则在当前标签导航。
        浏览器第一次打开才创建（懒加载）；每个网页一个标签，见 _ensure_browser_view。"""
        from ..browser import page as _bpage
        b = _bpage.get_browser()
        for tid in list(b.tabs):
            self._ensure_browser_view(tid)
        cur = b.current_id
        index = self._tab_index(browser_key(cur))
        if index >= 0:
            self.tabs.setCurrentIndex(index)
        entry = self._bviews.get(cur)
        if url and entry is not None:
            entry[0].navigate(url)
        self.sync()
        self._show_self()

    def _ensure_browser_view(self, tab_id):
        """给浏览器的一个标签建面板标签（已有就不动）。返回是否新建了。"""
        from ..browser import page as _bpage
        b = _bpage._browser
        if tab_id in self._bviews or b is None or b.tab(tab_id) is None:
            return False
        view = self._make_browser_view(tab_id)
        self.stack.addWidget(view)
        key = browser_key(tab_id)
        # 新网页标签排在最后一个网页标签后面（文件标签不夹在中间）
        last = max((i for i in range(self.tabs.count()) if is_browser_key(self.tabs.tabData(i))),
                   default=self.tabs.count() - 1)
        index = self._insert_tab(last + 1, key)
        # insertTab 的位置和 stack 的顺序要一致：stack 按标签下标切
        self.stack.removeWidget(view)
        self.stack.insertWidget(index, view)
        self._bviews[tab_id] = (view, None)
        view.closed.connect(lambda t=tab_id: self._drop_browser_view(t))
        view.tab_state_changed.connect(self.sync)
        view.stop_requested.connect(self.browser_stop_requested)
        view.background_requested.connect(self.background_requested)
        # 「更多」里的关闭浏览器：整个浏览器（所有网页）
        view.close_requested.connect(lambda: self.close_file(BROWSER_KEY))
        self.sync()
        self._sync_new_tab_btn()
        return True


    def _drop_browser_view(self, tab_id):
        """浏览器那边已经关了这个标签：只拆面板上的标签和视图（不再去关一次）。"""
        entry = self._bviews.pop(tab_id, None)
        if entry is None:
            return
        view, _label = entry
        index = self._tab_index(browser_key(tab_id))
        if index >= 0:
            self.tabs.removeTab(index)
        if alive(view):
            self.stack.removeWidget(view)
            view.detach()
            view.deleteLater()
        self._sync_new_tab_btn()
        if self.tabs.count() == 0:
            self.close_all()
        else:
            self._on_tab_changed(self.tabs.currentIndex())

    def _on_browser_tab_added(self, tab_id):
        from ..browser import page as _bpage
        if not self.isVisible() and not self._bviews:
            return        # 面板还没开浏览器：等 open_browser 一起建（browser_created 会开）
        if (self._ensure_browser_view(tab_id) and _bpage.current_tab_id() == tab_id
                and not _bpage.opened_quietly(tab_id)):      # 后台对话开的：不切过去
            index = self._tab_index(browser_key(tab_id))
            if index >= 0:
                self.tabs.setCurrentIndex(index)     # 模型点开的新标签：切过去让用户看见
            self._show_self()

    def _on_browser_tab_closed(self, tab_id):
        self._drop_browser_view(tab_id)

    def _on_browser_current_changed(self, tab_id):
        """模型切了标签：用户正看着浏览器就跟着切（看着文件时不打断）。"""
        self.show_browser_tab(tab_id)

    def show_browser_tab(self, tab_id):
        """用户正看着浏览器就切到这个网页标签（看着文件时不打断）：模型切了标签、
        用户换到了另一个对话（面板跟着那个对话的标签）都走这里。"""
        if tab_id is None or not is_browser_key(self.current_path()):
            return
        index = self._tab_index(browser_key(tab_id))
        if index >= 0 and index != self.tabs.currentIndex():
            self.tabs.setCurrentIndex(index)

    def _on_popup_blocked(self, url):
        view = self._browser_view
        if view is not None and alive(view):
            view.flash(f"页面自己弹出的新窗口已拦截：{url}")

    def _on_download_done(self, path, ok):
        view = self._browser_view
        if view is not None and alive(view):
            view.show_download_done(path, ok)

    def open_widget_tab(self, key: str, label_text: str, widget: Box, *, header: str,
                        hint: str, tooltip: str = ""):
        """开一个常驻控件标签（后台 / 调试）：已开就切过去。控件由调用方持有，关标签只摘下来
        藏起，不销毁——再开还是同一个控件（后台面板的选中项、调试面板的记录都还在）。"""
        index = self._tab_index(key)
        if index < 0:
            self.stack.addWidget(widget)
            index = self._insert_tab(self.tabs.count(), key)
            self._widget_tabs[key] = {"widget": widget, "text": label_text, "tip": tooltip,
                                      "header": header, "hint": hint, "badge": 0}
        self.tabs.setCurrentIndex(index)
        self._on_tab_changed(index)
        self._show_self()

    def set_tab_badge(self, key: str, count: int):
        """标签文字后面的数字（后台标签：还在运行的命令数）；0 不显示。"""
        entry = self._widget_tabs.get(key)
        if entry is None:
            return
        entry["badge"] = max(0, int(count or 0))
        self.sync()

    def is_tab_current(self, key: str) -> bool:
        return self.isVisible() and _norm(self.current_path()) == key

    def _detach_widget_tab(self, key: str):
        entry = self._widget_tabs.pop(key, None)
        if entry is None:
            return
        widget = entry["widget"]
        if alive(widget):
            self.stack.removeWidget(widget)
            widget.hide()                 # 后台面板隐藏只停刷新，不停命令

    def close_file(self, rel_path: str):
        """关掉一个标签页；最后一个关掉时面板一起收起。"""
        key = _norm(rel_path)
        if key in self._widget_tabs:
            index = self._tab_index(key)
            if index >= 0:
                self.tabs.removeTab(index)
            self._detach_widget_tab(key)
            if self.tabs.count() == 0:
                self.close_all()
            else:
                self._on_tab_changed(self.tabs.currentIndex())
            return
        if key == BROWSER_KEY:
            # 整个浏览器（所有网页）：各标签的视图由 tab_closed 通知拆掉
            if not self._bviews:
                return
            for view, _label in list(self._bviews.values()):
                if alive(view):
                    view.detach()
            from ..browser import page as _bpage
            _bpage.close_browser()        # 释放 view/page，profile 常驻（§11.6）
            for tid in list(self._bviews):
                self._drop_browser_view(tid)
            return
        if is_browser_key(key):
            # 一个网页：浏览器那边关掉它（最后一个等于关浏览器），面板标签随 tab_closed 拆
            tid = browser_tab_id(key)
            entry = self._bviews.get(tid)
            if entry is None:
                return
            entry[0].release()
            self._drop_browser_view(tid)
            return
        index = self._tab_index(key)
        if index < 0:
            return
        view = self._panes.pop(key, None) or self._docs.pop(key, None)
        self._rows.pop(key, None)
        self._spans.pop(key, None)
        self._hints.pop(key, None)
        self._full.pop(key, None)
        self.tabs.removeTab(index)
        if view is not None:
            self._discard(view)
        if self.tabs.count() == 0:
            self.close_all()
        else:
            self._on_tab_changed(self.tabs.currentIndex())

    def collapse(self):
        """收起 ×：只隐藏面板，标签和网页都保留（页面 / cookie / 登录态不丢）。
        真关浏览器走网页标签 ×、「更多 → 关闭浏览器」、模型 browser_close。"""
        self._user_collapsed = True
        self.setVisible(False)
        self.closed.emit()

    def is_user_collapsed(self) -> bool:
        return self._user_collapsed

    def close_all(self):
        """关掉所有标签页并收起面板（对话区恢复原来的宽度）。"""
        self._user_collapsed = False
        if self._bviews:
            views = [v for v, _l in self._bviews.values()]
            self._bviews.clear()
            for view in views:
                if alive(view):
                    self.stack.removeWidget(view)
                    view.detach()
                    view.deleteLater()
            from ..browser import page as _bpage
            _bpage.close_browser()
            self._sync_new_tab_btn()
        for key in list(self._panes):
            view = self._panes.pop(key)
            self._rows.pop(key, None)
            self._spans.pop(key, None)
            self._discard(view)
        for key in list(self._docs):
            self._discard(self._docs.pop(key))
        self._hints.clear()
        self._full.clear()
        while self.tabs.count():
            self.tabs.removeTab(0)
        for key in list(self._widget_tabs):
            self._detach_widget_tab(key)
        self.sync()
        self.setVisible(False)
        self.closed.emit()

    def _tab_index(self, key: str) -> int:
        if key == BROWSER_KEY:          # 「当前那个网页标签」
            cur = self._current_browser_id()
            if cur is None:
                return -1
            key = browser_key(cur)
        for i in range(self.tabs.count()):
            if _norm(self.tabs.tabData(i)) == key:
                return i
        return -1

    def _path_of(self, view) -> str:
        for key, v in self._panes.items():
            if v is view:
                return key
        return ""

    def showEvent(self, event):
        super().showEvent(event)
        self.shown_changed.emit()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.shown_changed.emit()

    def _show_self(self):
        self._user_collapsed = False
        if not self.isVisible():
            self.setVisible(True)

    def _on_tab_changed(self, index: int):
        self.stack.setCurrentIndex(index)
        key = self.tabs.tabData(index) if index >= 0 else ""
        if is_browser_key(key) and browser_tab_id(key) is not None:
            # 用户点了某个网页标签：模型之后的操作也作用于它（双向同步）
            from ..browser import page as _bpage
            _bpage.set_current_tab(browser_tab_id(key))
        self.sync()


    def _sync_new_tab_btn(self):
        self.sync()
        if self._expanded and not self._bviews:
            self.expand_requested.emit(False)    # 网页都关了：没东西可放大，对话区回来

    # ── 放大浏览器（设计稿「浏览器面板 · 放大与还原」）──
    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, on: bool):
        """窗口 改完布局后告诉面板：换放大 / 还原键的样子；还原了提示条也收掉。"""
        self._expanded = bool(on)
        self.sync()
        if not self._expanded:
            self.hide_banner()

    def banner_kind(self) -> str:
        return self._banner_kind

    def show_banner(self, kind: str, text: str):
        """放大时顶上的提示：confirm 灵犀在等你确认（不处理它就卡着，优先）/ done 回复完了
        （8 秒后自己收起）。同一时间只出一条；没放大时不出（对话区本来就看得见）。"""
        if not self._expanded or (kind == "done" and self._banner_kind == "confirm"):
            return
        self._banner_kind, self._banner_said = kind, text
        self.sync()
        if kind == "done":
            self._banner_timer.start(_DONE_BANNER_MS)
        else:
            self._banner_timer.stop()

    def hide_banner(self, kind: str | None = None):
        """收掉提示条；给了 kind 只收那一种（确认处理完了不收「回复完了」，反之亦然）。"""
        if kind is not None and self._banner_kind != kind:
            return
        self._banner_kind = ""
        self._banner_timer.stop()
        self.sync()


    @staticmethod
    def _browser_tip(view) -> str:
        url = view.page_url()
        return f"{view.tab_title()}\n{url}" if url and url != "about:blank" else _BROWSER_TIP


    # ── 正文 ──
    def _spans_for(self, key: str, rows: list) -> dict:
        """这个文件的语法高亮范围；内容换了才重新解析（切主题只重画、不再解析一遍）。

        返回 {行下标: [(起, 止, 类别)]}，空字典表示这一份内容不高亮（语言认不出 / 没装
        语法库 / 文件太大）。
        """
        cached = self._spans.get(key)
        if cached is not None and cached[0] is rows:
            return cached[1]
        spans = syntax_highlight.highlight_rows(rows, key) if key else {}
        self._spans[key] = (rows, spans)
        return spans

    # ── 拖左边缘改宽度 ──
    def is_dragging(self) -> bool:
        """正在拖左边缘改宽度：这期间别让外部按可用空间改写宽度（会跟手抢）。"""
        return self._drag_from is not None


    def resizeEvent(self, event):
        # 窗口变窄时 窗口 会压窄面板：路径按新宽度重新省略
        super().resizeEvent(event)
        self.sync()

