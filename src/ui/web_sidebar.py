"""网页版侧栏在 Python 这边的一半：列什么、每行什么标记在 control/sidebar_view.py，换会话、删除、搜索的规则在
control/sessions.py，这里把算好的发给网页、把点击转回去。

**网页只报点了哪个编号**。每个会话、每个分组第一次列出来时发一个编号，之后一直是它、不给别人用：列表刷新过、
顺序变了，迟到的点击还是落在原来那个会话上；已经不在列表里的，整个当没点。标题、项目名、摘要按纯文本画。
"""
import os
import time

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QIcon

from .. import session as _session
from ..control import kb_view, sidebar_view
from ._base import BASE_DIR
from .control_host import control_of
from .web_message_view import PagePart, _data_url
from .web_protocol import KbCard

_GROUP = ("name", "tip", "active", "current", "listed", "section", "collapsed", "count", "hidden")


class WebSidebar(PagePart):
    """接在 WebMessageView 上：`view.sidebar`。window 是主窗口。"""

    def __init__(self, view, window):
        super().__init__(view, window)
        self._keys = {}                  # (种类, 会话编号或折叠键) → 发给网页的编号
        self._rows, self._groups = {}, {}    # 现在列着的：编号 → sidebar_view 算的那一行 / 那一组
        self._drawn = None               # 上次发的那份是照着什么画的
        self._search_n = 0               # 搜索框里的字是第几版：Python 清过就加一，旧版本打的字不收
        self.search_text = ""
        view.sidebar = self
        self.show("brand", self._icon())
        self.show("searchBox", 0, "")

    def _icon(self) -> str:
        """品牌图标：和 Qt 版一样从 .ico 里取大图再缩，不会拿到 16×16 那张。"""
        px = round(32 * self._view.devicePixelRatioF())
        pix = QIcon(os.path.join(BASE_DIR, "icon.ico")).pixmap(QSize(256, 256))
        return "" if pix.isNull() else _data_url(pix.scaled(px, px, Qt.KeepAspectRatio, Qt.SmoothTransformation).toImage())

    # ── 窗口要画的 ──

    def set_workspace(self, is_kb):
        self.show("workspace", is_kb, "新知识库对话" if is_kb else "新对话")

    def set_kb(self, view, locked):
        card = {k: view[k] for k in KbCard.__annotations__ if k in view}
        self.show("kbCard", {**card, "locked": locked})

    def set_running(self, n, tip):
        self.show("running", n, tip)

    def clear_search(self):
        self._search_n += 1
        self.search_text = ""
        self.show("searchBox", self._search_n, "")

    def refresh_sessions(self):
        view = sidebar_view.describe(control_of(self._w).sidebar)
        if view != self._drawn:              # 刷新的地方很多，大多数时候什么都没变
            self._drawn = view
            self.show("sessions", self._list(view))

    def _key(self, kind, of) -> str:
        return self._keys.setdefault((kind, of), f"{kind}{len(self._keys)}")

    def _list(self, view) -> dict:
        self._rows, self._groups = {}, {}
        groups = []
        for g in view["groups"]:
            key = self._key("g", g["key"])
            self._groups[key] = g
            groups.append({k: g[k] for k in _GROUP} | {"key": key, "rows": [self._row(r) for r in g["rows"]]})
        found = view["search"]
        return {"groups": groups, "note": found["note"] if found else "",
                "found": None if found is None else [self._found(r) for r in found["rows"]],
                "empty": kb_view.empty_note() if view["kind"] == "rag" else ""}

    def _listed(self, r) -> str:
        key = self._key("s", r["id"])
        self._rows[key] = r
        return key

    def _row(self, r) -> dict:
        return {"key": self._listed(r), "title": r["title"], "current": r["current"], "mark": r["state"], "time": r["time"],
                "tip": r["time_tip"], "elapsed": 0.0 if r["started"] is None else float(time.monotonic() - r["started"])}

    def _found(self, r) -> dict:
        return {"key": self._listed(r), "title": r["title"], "current": r["current"], "sub": r["sub"], "tip": r["sub_tip"]}

    def restore(self):
        """页面重新加载：搜索框里的字和正在转圈的用时按现在的来。"""
        self._shown["searchBox"] = ("searchBox", self._search_n, self.search_text)
        if self._drawn is not None:
            self._shown["sessions"] = ("sessions", self._list(self._drawn))
        super().restore()

    # ── 网页报上来的 ──

    def _got_pickWorkspace(self, kb):
        self._w._set_ui_mode("kb" if kb else "code")

    def _got_kbPick(self):
        self._w._kb_pick_dir()

    def _got_kbReindex(self):
        self._w._kb_reindex()

    def _got_newChat(self):
        self._w._new_chat()

    def _got_openBackground(self):
        self._w._open_background_panel()

    def _got_searchSessions(self, n, text, now):
        """打字时不搜，停手 250 毫秒才搜（窗口的定时器，和 Qt 版同一个）；回车立刻搜。"""
        if n != self._search_n:
            return
        self.search_text = text
        timer = self._w._sidebar_search_timer
        if now:
            timer.stop()
            self._w._start_sidebar_search(text)
        else:
            timer.start()

    def _got_openSession(self, key):
        row = self._rows.get(key)
        if row is not None:
            self._w._load_session(row["id"])

    def _got_sessionMenu(self, key, x, y):
        row = self._rows.get(key)
        live = _session.get(row["id"]) if row is not None else None
        self._pop(row and self._w._session_row_menu(row["id"], row["title"], bool(live and live.is_generating)), x, y)

    def _got_foldGroup(self, key):
        group = self._groups.get(key)
        if group is not None and not group["section"]:
            self._w._toggle_project_fold(group["key"])

    def _got_moreSessions(self, key):
        group = self._groups.get(key)
        if group is not None:
            self._w._load_more_group(group["key"])

    def _got_groupMenu(self, key, x, y):
        group = self._groups.get(key)
        self._pop(group and self._w._project_header_menu(group["path"]), x, y)

    def _pop(self, menu, x, y):
        """菜单和 Qt 版同一份，右上角贴着 (x, y)。收起后告诉网页：那一行的悬停样子一直留到这时。"""
        if menu:
            at = self._view.view.mapToGlobal(QPoint(int(x), int(y)))
            if self._view.popups is not None:
                menu.exec(at, right=True)        # 多宽由网页画出来才知道
            else:
                menu.exec(at - QPoint(menu.sizeHint().width(), 0))
            menu.deleteLater()
        self._view._send("sideMenuClosed")
