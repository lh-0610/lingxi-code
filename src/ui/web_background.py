"""网页版「后台任务」页在 Python 这边的一半。列什么、能不能停、停一条命令的先后在 control/background_view.py
（和 Qt 版同一份），这里发给网页、把点击转回去。

- **停的是按钮画出来时看着的那一条**：网页带着编号回来，编号由这里发、只认那条命令、不给别人用；停之前再按编号核对一次。
  列表刷新、选了别的、换了会话都不会让它落到别的命令上。
- **输出只发新增的那一截**：可能有二十万字、每半秒刷新一次。开头被注册表丢掉多少、后面多了多少按「总共读到第几个字」算，
  再和手里那份逐字核对，对不上就整份重发，不丢段。
- 看不见（切到别的标签、面板收起、窗口进托盘）只停刷新，不停命令。
"""
from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget

from .. import session as _session
from ..control.background_view import BackgroundDesk, owner_session


def _lines(text) -> str:
    """换行统一成 \\n：网页不把单独的 \\r（进度条常用）当换行，Qt 那版当。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _units(text) -> int:
    """网页那边数字数按 UTF-16。"""
    return len(text) + sum(c > "\uffff" for c in text)


class WebBackground(QWidget):
    """文件面板的一个标签：自己什么都不画，跟着标签露出来、藏起来。接口取窗口用到的那几个 BackgroundPanel 方法。"""

    running_count_changed = Signal(int)
    _stopped = Signal(str, object)           # 从停止线程发，回到界面线程再处理

    def __init__(self, part):
        super().__init__()
        self._part, self._view = part, part.view
        part.background = self
        self.open_browser_fn = None          # 窗口给：(网址, 会话) → 开浏览器面板、信任这个来源
        self._desk = BackgroundDesk(self._stopped.emit)
        self._stopped.connect(self._stop_finished, Qt.QueuedConnection)
        self._last_running = None
        self._keys, self._ids = {}, {}       # 后台编号 ↔ 发给网页的编号
        self._expanded, self._follow, self._split = False, True, 220
        self._sent = None                    # 网页上那份输出：(哪一条, 从总共读到的第几个字起, 正文, 网页上的样子)
        self._timer = QTimer(self, interval=500)
        self._timer.timeout.connect(self.refresh)

    def apply_theme(self):
        """颜色跟着页面的 CSS 变量走。"""

    def _key(self, bg_id) -> str:
        if not bg_id:
            return ""
        key = self._keys.setdefault(bg_id, f"bg{len(self._keys)}")
        self._ids[key] = bg_id
        return key

    def refresh(self):
        desk = self._desk
        if desk.refresh():
            running = desk.running()
            if running != self._last_running:
                self._last_running = running
                self.running_count_changed.emit(running)
        self._draw()

    def _draw(self):
        desk = self._desk
        rows = [{"key": self._key(r["id"]), "tip": r["full"][:700] + r["about"]}           # 悬停提示到一千来字就截了，来源和退出码要留得下
                | {k: r[k] for k in ("command", "status", "color", "badge", "elapsed")} for r in desk.rows()]
        self._part.show("bgPage", {
            "mine": desk.mine, "counts": desk.counts(), "stale": bool(desk.error), "note": (desk.error or desk.empty_note())[:250],
            "tip": desk.error, "rows": rows, "current": self._key(desk.selected), "split": self._split})
        v = desk.detail()
        can_open = bool(v["url"]) and self.open_browser_fn is not None
        self._part.show("bgDetail", {k: v[k] for k in ("title", "command", "cwd", "info", "feedback", "stop", "can_stop", "note", "warn")} | {
            "key": self._key(v["id"]), "expanded": self._expanded, "receipt": "" if v["receipt"] == v["feedback"] else v["receipt"],
            "can_open": can_open, "follow": self._follow,
            "open_tip": f"在侧栏浏览器打开 {v['url']}（并信任此来源）" if can_open else "未从任务输出识别到 localhost 地址"})
        self._send_output(v["id"])

    def _send_output(self, bg_id):
        snap = self._desk.snapshots.get(bg_id)
        start, text = (snap["output_dropped_chars"], self._desk.output()) if snap else (0, "")
        was, self._sent = self._sent, (bg_id, start, text, _lines(text))
        if was is not None and was[0] == bg_id and 0 <= start - was[1] <= len(was[2]):
            gone = _lines(was[2][:start - was[1]])           # 开头丢掉的那一截
            kept = was[3][len(gone):]
            if self._sent[3].startswith(kept):
                if gone or len(self._sent[3]) > len(kept):
                    self._view._send("bgOutput", _units(gone), self._sent[3][len(kept):])
                return
        self._view._send("bgOutput", -1, self._sent[3])

    def restore(self):
        """页面重新加载：输出整份再发一遍（别的由 WebPanels 记着）。"""
        if self._sent is not None:
            self._view._send("bgOutput", -1, self._sent[3])

    def _stop_finished(self, bg_id, result):
        self._desk.stopped(bg_id, result)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self._timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()

    # ── 网页报上来的 ──

    def _got_bgScope(self, mine):
        self._desk.mine = mine
        self.refresh()

    def _got_bgRefresh(self):
        self.refresh()

    def _got_bgPick(self, key):
        bg_id = self._ids.get(key)
        if bg_id in self._desk.snapshots and bg_id != self._desk.selected:
            self._desk.selected = bg_id
            self._part.scrolled.pop("bgOutput", None)
            self._draw()

    def _got_bgInfo(self, on):
        self._expanded = on
        self._draw()

    def _got_bgFollow(self, on):
        self._follow = on
        self._draw()

    def _got_bgSplit(self, height):
        self._split = height
        self._draw()

    def _got_bgStop(self, key):
        bg_id = self._ids.get(key)
        if bg_id not in self._desk.snapshots:
            return
        if self._desk.stop(bg_id):
            self._draw()
        else:
            self.refresh()

    def _got_bgOpen(self, key):
        """用户主动点的：导航放行、不需确认，来源加进这条命令所属会话的白名单。网址是这里认出来的，不收网页传来的。"""
        from ..background import dev_server_url
        snap = self._desk.snapshots.get(self._ids.get(key))
        url = dev_server_url(snap) if snap is not None else ""
        if url and self.open_browser_fn is not None:
            self.open_browser_fn(url, owner_session(snap) or _session.get_active())

    def _got_bgMenu(self, x, y, text):
        from . import context_menus as cm
        menu = cm.make_menu(self._view)
        cm.add_item(menu, "复制", lambda: QApplication.clipboard().setText(text), shortcut="Ctrl+C", enabled=bool(text))
        cm._quote_item(menu, text)
        menu.addSeparator()
        cm.add_item(menu, "全选", lambda: self._view._send("bgSelectAll"), shortcut="Ctrl+A")
        menu.exec(self._view.view.mapToGlobal(QPoint(x, y)))
        menu.deleteLater()
