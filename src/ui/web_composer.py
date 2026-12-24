"""网页版输入区在 Python 这边的一半：和网页版消息区在同一页、走同一条通道（web_message_view.py）。

网页只报告「用户做了什么」（打了什么字、按了 Enter、点了哪一项），能不能发、列表里有什么由这边定：
规则在 src/control/ 和窗口现成的方法里，这里只转接。文件、图片、剪贴板都由 Python 读，网页不能指定路径。

两边来回的消息定义在 web_protocol.py 的 ComposerOps / ComposerEvents。输入框上方等用户点的卡在 web_cards.py。
"""
import os

from PySide6.QtCore import QObject, QPoint, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from ..slash_commands import SOURCE_BUILTIN, SOURCE_PROJECT
from .web_cards import WebCards
from .web_message_view import _data_url

PREVIEW_W = 240              # 悬停看的图多宽
MAX_FILES = 200              # @ 列表一次最多给这么多，再多让用户接着打字筛
PLACEHOLDER = "向灵犀提问…  Enter 发送，Shift+Enter 换行，@ 引用文件，可拖入或粘贴图片"


class WebEntry(QObject):
    """窗口上的 `entry`：网页里那个输入框的影子，接口取宿主用到的那几个 QTextEdit 方法。

    字在网页里，这里是它最近一次报上来的。Python 要改（发出去后清空、填建议）时先改自己这份、版本号
    加一再通知网页，网页留着这段时间里用户接着打的字、再报一次。版本号对不上的旧报告不收——
    不然刚清空又被路上那份旧草稿填回来。"""

    textChanged = Signal()

    def __init__(self, composer):
        super().__init__(composer)
        self._send = composer.send
        self._focus = composer.focus
        self._text = ""
        self._version = 0

    def toPlainText(self) -> str:
        return self._text

    def setPlainText(self, text: str):
        was, self._text = self._text, text or ""
        self._version += 1
        self._send("draft", self._version, self._text, was)
        self.textChanged.emit()

    def clear(self):
        self.setPlainText("")

    def insertPlainText(self, text: str):
        self._send("insert", text, False, False)

    def insert_block(self, text: str, at_end: bool):
        """贴进来的一整块：前面不在行首就先换行。"""
        self._send("insert", text, True, at_end)

    def setFocus(self):
        self._focus()

    def reported(self, version: int, text: str):
        if version == self._version and text != self._text:
            self._text = text
            self.textChanged.emit()

    def refill(self):
        """新加载的页面是空的：把草稿填进去。"""
        if self._text:
            self._version += 1
            self._send("draft", self._version, self._text, "")


class _Files:
    """@ 列表在哪一层：打 @ 从项目根开始，选文件夹进去一层，选 .. 回来。网页只给名字，
    而且必须是刚列出来的那一层里的——拼不出别处的路径。"""

    def __init__(self, list_dir):
        self._list = list_dir                # 相对项目根的目录 → [(名字, 是不是文件夹)]，同 Qt 版
        self.dir = ""

    def rows(self, query):
        from .widgets import FileCompleter
        found = []
        for name, folder in self._list(self.dir):
            score, hits = FileCompleter.fuzzy_match_positions(query, name) if query else (0, [])
            if score >= 0:
                found.append({"name": name, "folder": folder, "hits": hits})
        return found

    def pick(self, name):
        """选了一项：是文件就返回它相对项目根的路径，是文件夹就进去、返回空串；不在这一层里返回 None。"""
        if name == ".." and self.dir:
            self.dir = os.path.dirname(self.dir)
            return ""
        folder = dict(self._list(self.dir)).get(name)
        if folder is None:
            return None
        path = f"{self.dir}/{name}".strip("/")
        if folder:
            self.dir = path
            return ""
        return path


class WebQueuePanel:
    """窗口上的 `queue_panel`：排队面板画在网页里，画什么和 Qt 版同一份描述（queue_panel.describe）。"""

    def __init__(self, composer):
        self._composer = composer
        self._queue = None

    def render_queue(self, queue):
        self._queue = queue
        self._composer.send("queue", self._view())

    def apply_theme(self, paused=False):
        """颜色跟着页面的 CSS 变量走，不用重画。"""

    def _view(self):
        from . import queue_panel as qp
        view = qp.describe(self._queue)
        if view is None:
            return None
        edit = self._composer.queue_edit()
        return {"paused": view["paused"], "title": view["title"], "state": view["state"],
                "rows": [self._row(r, qp, edit) for r in view["rows"]], "done": [self._row(r, qp, edit) for r in view["done"]]}

    @staticmethod
    def _row(r, qp, edit):
        quotes, body = qp.split_text(r["text"], r["images"])
        editing = r["id"] == edit
        return {"id": r["id"], "quotes": quotes[:1], "quoteCount": len(quotes), "body": body, "tip": r["text"][:2000],
                "label": r["label"], "tone": r["tone"].replace("_", "-"), "result": r["result"], "note": r["note"],
                "buttons": [{"action": a, "text": t, "tip": tip, "primary": p} for a, t, p, tip in r["actions"]],
                "editing": editing, "text": r["text"] if editing else ""}


class WebComposer(QObject):
    """接在 WebMessageView 上：`view.composer`。window 是主窗口（ChatUI）。"""

    def __init__(self, view, window):
        super().__init__(view)
        self._view = view
        self._w = window
        self._shown = {}                 # 操作名 → 上次发的：页面重新加载时照着再发一遍
        self._images = []                # [(key, 窗口 _pending_images 里的那一项, 发给网页的样子)]
        self._quotes = []                # [(key, 文字)]
        self._menu = {}                  # 开着的菜单：key → 点了做什么
        self._files = _Files(window._list_project_dir)
        self.entry = WebEntry(self)
        self.queue_panel = WebQueuePanel(self)
        self.cards = getattr(view, "cards_class", WebCards)(self, window)
        view.composer = self
        view.bottom_inset = 120          # 页面报上来之前先按两行高算，早到的提示才不会压在输入框上
        self._show("composer", PLACEHOLDER)

    def send(self, *op):
        self._view._send(*op)

    def _show(self, *op):
        self._shown[op[0]] = op
        self.send(*op)

    def restore(self):
        """渲染进程没了、页面重新加载：输入区照原样画回来。"""
        for op in self._shown.values():
            self.send(*op)
        self.queue_panel.render_queue(self.queue_panel._queue)
        self.cards.restore()

    def page_ready(self):
        """页面能收操作了。草稿等到这时才填：上一个页面最后报的几个字这时已经收到，不会少一截。"""
        self._view._queue = [op for op in self._view._queue if op[0] != "draft"]
        self.entry.refill()
        self.cards.page_ready()

    def focus(self):
        self._view.view.setFocus()
        self.send("focusInput")

    # ── 窗口要画的 ──
    def set_send_button(self, state, tip):
        self._show("sendButton", state, tip)

    def set_plus(self, enabled, tip):
        self._show("plusButton", enabled, tip)

    def set_model(self, text, tip):
        self._show("modelButton", text, tip)

    def set_mode(self, text, tip, warn=False):
        self._show("modeButton", text, tip, warn)

    def set_images(self, items):
        """待发送的图片换成 items（窗口的 _pending_images）。已经在的不重新读盘缩图。"""
        old = {id(row[1]): row for row in self._images}
        self._images = [old.get(id(it)) or self._thumb(it) for it in items]
        self._show("images", [view for _k, _it, view in self._images])

    def _thumb(self, item):
        path = item[0]
        img = QImage(path)
        if not img.isNull():
            px = round(PREVIEW_W * self._view.devicePixelRatioF())
            if img.width() > px:
                img = img.scaledToWidth(px, Qt.SmoothTransformation)
        key = self._view._next_id("p")
        return key, item, {"key": key, "name": os.path.basename(path), "path": path,
                           "src": "" if img.isNull() else _data_url(img, "PNG" if img.hasAlphaChannel() else "JPG")}

    def set_quotes(self, texts):
        old = {text: key for key, text in self._quotes}
        self._quotes = [(old.get(t) or self._view._next_id("q"), t) for t in texts]
        self._show("quotes", [{"key": k, "text": t} for k, t in self._quotes])

    # ── 网页报上来的：输入框 ──
    def _got_typed(self, n, text):
        self.entry.reported(n, text)

    def _got_typing(self):
        from ..browser import page
        page.note_user_typing()

    def _got_enter(self):
        self._w._on_entry_enter()

    def _got_sendClick(self):
        self._w._on_send_click()

    def _got_paste(self):
        """图片、文件和 Qt 版走同一个入口；其余只贴纯文本（富文本的样式不带进来）。"""
        if self._w._paste_attachments():
            return
        text = QApplication.clipboard().text()
        if text:
            self.entry.insertPlainText(text)

    def _got_removeImage(self, key):
        for i, (k, _it, _view) in enumerate(self._images):
            if k == key:
                self._w._remove_pending_image(i)
                return

    def _got_removeQuote(self, key):
        text = dict(self._quotes).get(key)
        if text is not None:
            self._w._remove_quote(text)

    def _got_composerHeight(self, h):
        self._view.bottom_inset = h

    def _got_inputMenu(self, x, y, selected, empty):
        """右键菜单：同 Qt 输入框那份（context_menus.build_text_menu）。排队消息的编辑框也用它，
        所以粘贴走浏览器自己的命令——贴到光标所在的那个框里，主输入框会再转成 paste 事件。"""
        from PySide6.QtWebEngineCore import QWebEnginePage

        from . import context_menus as cm
        page, act = self._view._page, QWebEnginePage.WebAction
        menu = cm.make_menu(self._view)

        def add(text, action, shortcut, enabled=True):
            cm.add_item(menu, text, lambda: page.triggerAction(action), shortcut=shortcut, enabled=enabled)
        add("撤销", act.Undo, "Ctrl+Z", page.action(act.Undo).isEnabled())
        add("重做", act.Redo, "Ctrl+Y", page.action(act.Redo).isEnabled())
        menu.addSeparator()
        add("剪切", act.Cut, "Ctrl+X", selected)
        add("复制", act.Copy, "Ctrl+C", selected)
        mime = QApplication.clipboard().mimeData()
        add("粘贴", act.Paste, "Ctrl+V", mime is not None and (mime.hasText() or mime.hasImage() or mime.hasUrls()))
        menu.addSeparator()
        add("全选", act.SelectAll, "Ctrl+A", not empty)
        menu.exec(self._view.view.mapToGlobal(QPoint(int(x), int(y))))
        menu.deleteLater()

    # ── 菜单：里面有什么由窗口给（ModelMenuMixin._menu_content），和 Qt 菜单同一份 ──
    def _got_askMenu(self, name):
        from .. import session as _session
        if name == "plus" and _session.get_active().is_generating:
            return
        content = self._w._menu_content(name)
        self._menu, items = {}, []
        for i, row in enumerate(content.rows):
            key = f"{name}{i}" if row is not None else ""
            if row is not None:
                self._menu[key] = (lambda sub=row.sub: self._got_askMenu(sub)) if row.sub else row.run
            items.append({"key": key, "title": row.title if row else "", "desc": row.desc if row else "",
                          "icon": row.icon if row else "", "checked": bool(row and row.checked),
                          "number": row.number if row else 0, "more": bool(row and row.sub)})
        self.send("openMenu", name, content.title, content.note, items)

    def _got_pickMenu(self, key):
        run = self._menu.get(key)
        self._menu = {}
        if run is not None:
            run()

    # ── / 命令、@ 文件 ──
    def _got_askCommands(self, prefix):
        from .. import slash_commands as sc
        from .slash_menu import MAX_ROWS
        found = sc.matching(prefix)
        source = {SOURCE_BUILTIN: "builtin", SOURCE_PROJECT: "project"}
        self.send("commands", prefix, [{"name": c.name, "desc": c.description or "", "source": source.get(c.source, "mine")}
                                       for c in found[:MAX_ROWS]], max(0, len(found) - MAX_ROWS))

    def _got_runCommand(self, name):
        from .. import slash_commands as sc
        cmd = sc.find(name)
        if cmd is None:
            self._w._show_toast(f"/{name} 已经不在了", 2500)
            return
        self._w._slash_activate(cmd)

    def _got_newCommand(self, prefix):
        self._w._new_slash_command(prefix)

    def _got_askFiles(self, query, fresh):
        if fresh:
            self._files.dir = ""
        rows = self._files.rows(query)
        self.send("files", query, bool(self._files.dir), rows[:MAX_FILES], max(0, len(rows) - MAX_FILES))

    def _got_pickFile(self, name):
        path = self._files.pick(name)
        if path:
            self.send("pickedFile", path)
        elif path == "":
            self._got_askFiles("", False)

    # ── 排队面板 ──
    def queue_edit(self) -> str:
        """正在页内编辑哪一条。"""
        from .control_host import control_of
        edit = control_of(self._w).queue_edit
        return edit[1] if edit else ""

    def _got_queueAction(self, id, action):
        if action == "edit":
            self._w._begin_queue_edit(id)
        else:
            {"process_now": self._w._on_queue_process_now_requested, "delete": self._w._on_queue_delete_requested,
             "retry": self._w._on_queue_retry_requested, "discard": self._w._on_queue_discard_requested}[action](id)

    def _got_queueSave(self, text):
        self._w._finish_queue_edit(text.strip())

    def _got_queueCancel(self):
        self._w._finish_queue_edit(None)

    def _got_queueResume(self):
        self._w._on_queue_resume_requested()
