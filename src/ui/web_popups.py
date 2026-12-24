"""画在网页里的弹窗和菜单（外壳用）在 Python 这边的一半：弹出来、等结果。点的算不算数在 control/popups.py。

调用处照旧「叫了就等结果」（dialogs.confirm_danger、菜单的 exec …），这里用嵌套的事件循环等。等的时候别的都照跑：别的会话接着
干活，走秒、保存照常，又来一个弹窗就叠在上面。所以：
- **一定等得到**：页面没了、换过页、画不出来、要退出，`PopupDesk` 把开着的全按取消结束，循环跟着停。一层套一层时里面的先停，
  外面的接着停，不会卡住退出。
- **弹窗开着时网页发来的动作不算**（`lets_in`）：Python 已经弹了、网页还没画出来的那几毫秒里，点到底下的「允许」「发送」不能算数。
  打了什么字、滚到哪了这类只报个数的照收，不然两边对不上。
- 编号、按钮代表什么、复制哪段字，都查自己这份，网页不传。
"""
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu

from ..control import pinned_limits
from ..control.popups import Popup, PopupDesk, dialog_view
from ..control.presence import REPORTS
from ..paths import logger
from . import web_thumbs
from .web_message_view import PagePart
from .web_settings import WebSettings

DRAW_WAIT_MS = 8000          # 等网页画出来最多多久（同确认卡）

# 弹窗、菜单开着时照收的：只是报个数、报打了什么字、问列表里有什么，不会让灵犀去做什么；右键菜单也是弹窗的一种
STILL = REPORTS | frozenset("popupPress popupEnter popupClose popupCheck popupCopy inputMenu textMenu formSave formReveal settingsDo".split())


class WebMenu(QMenu):
    """菜单照旧用 QAction 拼，画和选在网页里。exec 选了哪项就触发哪项、返回它；没选返回 None。"""

    def __init__(self, popups, parent=None):
        super().__init__(parent)
        self._popups = popups

    def exec(self, at=None, right=False):
        """at：弹在屏幕哪里；right：右上角贴着它（默认左上角）。"""
        return self._popups.pick(self, at, right)


class WebPopups(PagePart):
    """接在外壳的消息区上：`view.popups`；`dialogs.page` 也是它。window 是主窗口。"""

    def __init__(self, view, window):
        super().__init__(view, window)
        self.desk = PopupDesk(self._draw, self._drop, lambda p, note, bad, ok: view._send("popupNote", p.id, note, bad, ok))
        self._undrawn = set()
        self._pictures = {}                      # 正在画的大图：第几件 → (哪一个, 摆多宽, 多高)
        self.on_change = lambda: None            # 弹出来、收起来都叫一声：盖在网页上面的东西要让开
        self._hidden = False                     # 窗口收在托盘里、最小化了：页面被放慢，不能拿「多久没画好」来判
        self._late = QTimer(self, singleShot=True, interval=DRAW_WAIT_MS)
        self._late.timeout.connect(lambda: self.lost("等了一阵没画出来"))
        self.settings = WebSettings(self, window)      # 设置窗口和三个编辑框（web_settings.py）
        view.popups = self

    # ── 弹一个，等结果 ──

    def wait(self, popup) -> Popup:
        """弹出来，等到有结果才返回。没人能点时当场返回，结果是取消。"""
        loop = QEventLoop()
        popup.wake = loop.quit
        if self.desk.add(popup) and not popup.done:
            loop.exec()
            if not popup.done:                   # 循环是被退出带停的
                self.desk.shut()
        return popup

    def _draw(self, popup):
        if popup.kind == "files":
            self._view.open_files(popup.view)
            return
        self.on_change()
        self._undrawn.add(popup.id)
        if self._hidden:
            self._w.emerge()                     # 弹窗没有通知，弹在藏着的窗口里没人知道：把窗口拿出来
        else:
            self._late.start()
        self._view._send("popup", popup.view)

    def _drop(self, popup):
        if popup.kind != "files":
            self._drawn(popup.id)
            self._view._send("popupGone", popup.id)
            self.on_change()

    def _drawn(self, id):
        self._undrawn.discard(id)
        if not self._undrawn:
            self._late.stop()

    def ask(self, **spec) -> tuple:
        """dialogs 里的便捷函数都走这里：(按了哪个的 key, 框里的字)。"""
        popup = self.wait(dialog_view(**spec))
        return popup.result, popup.text

    def ask_leaving(self, spec) -> bool | None:
        """退出、重启前的那一问（control/leaving.py）：True 走 / False 不走 / None 没人能点，不算回答过。"""
        popup = self.wait(dialog_view(**spec))
        return None if popup.dropped else popup.result == spec["actions"][1].key

    def show_text(self, title, text):
        self.wait(Popup("sheet", {"title": title, "text": text, "copyable": True, "focus": "ok", "buttons": [
            {"key": "ok", "text": "关闭", "look": "primary"}]}, {"ok": None}, enter="ok"))

    def edit_limits(self, form) -> bool:
        """编辑固定限制：边打边数字数，没存成就留在原处说原因。返回存没存。"""
        said, _over = form.count(form.text)
        view = {
            "title": pinned_limits.TITLE, "info": pinned_limits.HINT, "infoTip": pinned_limits.HINT_TIP, "note": said, "buttons": [
                {"key": "no", "text": "取消", "look": "secondary"}, {"key": "save", "text": "保存限制", "look": "primary"}],
            "field": {"label": "", "text": form.text, "placeholder": pinned_limits.PLACEHOLDER, "multiline": True, "rows": 9}}

        def typed(text):
            said, over = form.count(text)
            return said, over, not over
        return self.wait(Popup("sheet", view, {"no": False, "save": True}, no=False, enter="save", text=form.text,
                               typed=typed, submit=form.save)).result

    def picture(self, source):
        """看大图：最多占窗口的 85%，不放大。source：路径或者 QImage。不等结果，用户点一下、按 Esc 收起。"""
        popup = Popup("picture", {}, {})
        if not self.desk.add(popup):
            return
        size = web_thumbs.size(source) if isinstance(source, str) else (source.width(), source.height())
        if not size or not min(size):
            self._view._send("popupPicture", popup.id, "", 0, 0)
            return
        shrink = min(1, self._w.width() * 0.85 / size[0], self._w.height() * 0.85 / size[1])
        w, h = (max(1, round(n * shrink)) for n in size)
        ratio = self._view.devicePixelRatioF()
        self._pictures[web_thumbs.enlarge(source, round(w * ratio), round(h * ratio))] = popup.id, w, h

    def pictured(self, number, src) -> bool:
        """后台画好了一张。是不是这边要的；收起了的不再发。"""
        id, w, h = self._pictures.pop(number, ("", 0, 0))
        if self.desk.find(id) is not None:
            self._view._send("popupPicture", id, src, w, h)
        return bool(id)

    def search(self):
        """打开、收起对话内搜索那一条：搜和数都在网页里。"""
        self._view._send("searchBar")

    def menu(self, parent=None) -> WebMenu:
        return WebMenu(self, parent)

    def pick(self, menu, at, right) -> QAction | None:
        items, keys = [], {}
        for i, act in enumerate(menu.actions()):
            text, _tab, shortcut = act.text().partition("\t")
            key = "" if act.isSeparator() else f"m{i}"
            if key and act.isEnabled():
                keys[key] = act
            tip, plain = act.toolTip(), QAction(act.text()).toolTip()      # 没写过提示的，Qt 拿文字改一改当提示：不用再说一遍
            items.append({"key": key, "text": text, "shortcut": shortcut, "icon": act.property("lx_icon") or "", "danger": bool(act.property("lx_danger")),
                          "checked": act.isChecked(), "enabled": act.isEnabled(), "tip": "" if tip == plain else tip})
        if not items:
            return None
        spot = self._w.mapFromGlobal(at) if at is not None else self._w.rect().center()
        act = self.wait(Popup("menu", {"items": items, "x": spot.x(), "y": spot.y(), "right": right}, keys)).result
        if act is not None:
            act.trigger()
        return act

    def files(self, **request) -> list:
        """系统的选文件对话框，由外壳开（ShellMessageView.open_files）。返回选了哪些路径。"""
        return self.wait(Popup("files", request, {}, no=[])).result

    # ── 页面没了、回来了、要退出 ──

    def lost(self, why):
        if self.desk.open:
            logger.warning(f"弹窗没人能点，按取消处理：{why}")
        self._late.stop()
        self._undrawn.clear()
        self.desk.leave()

    def page_ready(self):
        self.desk.back()

    def ask_close(self, spec) -> tuple:
        """点 × 的那一问：(选了哪个, 要不要记住)；没人能点是 (None, False)。"""
        popup = self.wait(dialog_view(**spec))
        return (None, False) if popup.dropped else (popup.result, popup.checked)

    def window(self, shown):
        """外壳的窗口藏起来、又露出来了。藏着时一直等；露出来才开始算「多久没画好」，也重新等半秒。"""
        self._hidden = not shown
        if not shown:
            self._late.stop()
            return
        self.desk.again()
        if self._undrawn:
            self._late.start()

    def shut(self):
        self._late.stop()
        self.desk.shut()

    def covers(self) -> bool:
        """有画在网页里的弹窗、菜单开着（系统的选文件对话框不算，它不在这个窗口里）。"""
        return any(p.kind != "files" for p in self.desk.open)

    def lets_in(self, event) -> bool:
        return self.desk.top is None or event in STILL

    # ── 网页报上来的 ──

    def _got_popupDrawn(self, id):
        self._drawn(id)
        self.desk.back()                         # 画得出来：之前等不到只是页面慢

    def _got_popupPress(self, id, key, text):
        self.desk.press(id, key, text)

    def _got_popupEnter(self, id, on, text):
        self.desk.press_enter(id, on, text)

    def _got_popupClose(self, id):
        popup = self.desk.find(id)
        if popup is not None and id in self._undrawn:
            popup.dropped = True                 # 网页画不出来自己收的，用户没看见过
        self.desk.dismiss(id)

    def _got_popupText(self, id, text):
        self.desk.write(id, text)

    def _got_popupCheck(self, id, on):
        self.desk.tick(id, on)

    def _got_popupCopy(self, id):
        popup = self.desk.find(id)
        if popup is not None:
            QApplication.clipboard().setText(popup.view.get("detail") or popup.view.get("text", ""))

    def _got_fieldCopied(self, text):
        QApplication.clipboard().setText(text)

    def _got_debug(self):
        self._w._toggle_debug_inspector()

    def _got_projectMenu(self):
        self._w._show_project_menu()
