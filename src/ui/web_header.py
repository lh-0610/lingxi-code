"""顶栏在 Python 这边的一半：每个按钮的样子在 control/header_view.py，点了做什么是窗口现成的方法。

窗口的最小化 / 最大化 / 关闭由外壳让系统画在右上角；空白处能拖窗口，由网页的样式定（-webkit-app-region）。
"""
from .. import session as _session
from ..box import Point
from ..control import header_view
from .web_message_view import PagePart


class WebHeader(PagePart):
    """接在 WebMessageView 上：`view.header`。window 是主窗口。"""

    def __init__(self, view, window):
        super().__init__(view, window)
        self._sess, self._scene = None, 0    # 按钮说的是哪个会话、第几次换
        self._undo = None                    # 有没有可撤销的要翻磁盘：只在可能变了的时候算，改窗口大小不算
        self._buttons = {}                   # 现在露着的
        view.header = self

    def refresh(self, undo=False):
        w, sess = self._w, _session.get_active()
        if sess is not self._sess:
            self._sess, self._scene, undo = sess, self._scene + 1, True
        if undo or self._undo is None:
            self._undo = header_view.undo()
        panel = getattr(w, "plan_panel", None)
        view = header_view.describe(w._header_bar.width(), w.theme, w._browser_shown(),
                                    panel is not None and not w._task_panel_collapsed(), self._undo)
        self._buttons = {key: b for key, b in view.items() if b.shown}
        buttons = [{"key": key, "icon": b.icon, "text": b.text, "tip": b.tip, "on": b.on, "enabled": b.enabled}
                   for key, b in self._buttons.items()]
        last = self._shown.get("header")
        if last is None or last[1:] != (self._scene, buttons):
            self.show("header", self._scene, buttons)

    def _got_headerClick(self, scene, key, x, y):
        """换过会话以后才到的点击不算：上面的「撤销」「隔离」说的是刚才那个会话。"""
        button = self._buttons.get(key)
        if button is None or not button.enabled or scene != self._scene or _session.get_active() is not self._sess:
            return
        w = self._w
        {"sidebar": w._toggle_sidebar, "undo": w._on_undo_click, "isolation": w._toggle_isolation,
         "role": lambda: w._load_role_card(self._view.view.mapToGlobal(Point(int(x), int(y)))),
         "search": w._toggle_search, "theme": w._toggle_theme, "browser": w._open_browser_from_header,
         "task_panel": w._toggle_task_panel}[key]()
