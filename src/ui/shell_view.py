"""界面画在外壳（Electron）里的主窗口：整个 Qt 应用照跑，只是窗口不出来（offscreen），网页在外壳那边。

和 `--web-chat` 的差别只有「网页在哪、怎么连」：消息定义（web_protocol）、规则（control/）、摆法都是同一份。

- `ShellMessageView`：页面不在 Qt 里，操作和点击走管道（shell_pipe）。每加载一次页面换一个编号，点击带着它回来，
  旧页面、上一个后台的迟到点击一律不收。
- `ShellCards`：**没有备用的 Qt 卡**（画了也没人看得见）。页面崩了、画不出来，等着的卡一律按没同意处理。
- 弹窗和菜单画在网页里（web_popups），选文件用外壳开的系统对话框（shell_files），底下那行项目和用量也画在网页里。
- `ShellUI`：还没换成网页的那些 Qt 浮层（搜索框、看大图、浏览器、调试）不建，说一声；没换掉的弹窗由 shell_guard 取消。
"""
import json
import secrets

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QWidget

from ..paths import logger
from . import dialogs, shell_clipboard, shell_files, shell_guard
from .chat_window import ChatUI
from .theme import color as theme_color
from .web_cards import WebCards
from .web_message_view import WebMessageView
from .web_popups import WebPopups

WINDOW_BUTTONS = 138             # 外壳右上角系统画的那三个按钮多宽（titleBarOverlay，每个 46）


class ShellCards(WebCards):
    """页面画不了的时候没有别的地方能点：都放掉（命令 / 改文件算拒绝），之后来的也当场放掉，直到页面回来。"""

    gone = ""                    # 为什么画不了

    def show(self, card):
        if self.gone:
            raise RuntimeError(f"页面没了，没人能点：{self.gone}")      # CardDesk.request 接住，按没同意放掉
        super().show(card)

    def give_up(self, why):
        logger.error(f"确认卡没人能点，按没同意处理：{why}")
        self.gone = why
        self._wait.stop()
        self._desk.release_all()

    def page_ready(self):
        self.gone = ""


class _Stand(QWidget):
    """网页在外壳里，这个控件在窗口上占着它的位置：多大、焦点在不在网页上，照旧问它。"""

    blank_at = None

    def __init__(self, parent):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)


class ShellMessageView(WebMessageView):
    cards_class = ShellCards

    def __init__(self, parent=None, host=None, wire=None):
        self._wire = wire                # tell(**话) 说给外壳听；first_page：外壳已经在加载的那一页的编号
        self._page_id = ""
        super().__init__(parent, host)
        self.page_lost.connect(lambda why: wire.tell(lost=why))

    def _open_page(self, parent):
        return _Stand(parent)

    def _load(self):
        self._ready = False
        if self.popups is not None:
            self.popups.lost("换了一页")
        first, self._wire.first_page = self._wire.first_page, ""
        self._page_id = first or secrets.token_hex(8)
        if not first:
            self._wire.tell(load=self._page_id)

    def _put(self, raw):
        self._wire.send(f'{{"ops":{raw},"n":"{self._page_id}"}}')

    def _drop_page(self):
        pass

    def _paint_behind(self, color):
        self._wire.tell(paint=color.name(), ink=theme_color("text"))

    # ── 外壳报来的 ──
    def from_page(self, page_id, raw):
        """网页发回来的一条。不是现在这一页发的不收：点的是已经没了的那张卡。"""
        if page_id != self._page_id or self._closed:
            logger.warning("外壳：旧页面发来的，没算数")
            return
        self._on_post(raw)

    def edit_field(self, what):
        """文字框的右键菜单：由页面自己做，剪切、复制到的字报回来再写进剪贴板。粘贴的字由这里读。"""
        text = ""
        if what == "Paste":
            shell_clipboard.pull()
            text = QApplication.clipboard().text()
        self._send("fieldDo", what[0].lower() + what[1:], text)

    def can_paste(self):
        return shell_clipboard.has_something()

    def open_files(self, request):
        self._wire.tell(pick=request)

    def _got_paste(self):
        """先把系统剪贴板抄过来，其余照旧（WebComposer）。"""
        shell_clipboard.pull()
        self.composer._got_paste()

    def _got_ready(self):
        super()._got_ready()
        if self.popups is not None:
            self.popups.page_ready()
        if self.composer is not None:
            self.composer.focus()            # 打开就能打字；新页面的焦点默认谁也不在

    def page_gone(self, page_id, why):
        """外壳里的渲染进程没了：等着的卡先按没同意放掉，再照原来的办法重新加载、重画。"""
        if page_id != self._page_id or self._closed:
            return
        if self.composer is not None:
            self.composer.cards.give_up(why)
        if self.popups is not None:
            self.popups.lost(why)
        self._on_crash(why, 0)


class ShellUI(ChatUI):
    """wire：和外壳说话的那一头（shell_main.Wire）。"""

    def __init__(self, wire):
        self._wire = wire
        super().__init__()
        self.setUpdatesEnabled(False)            # 看不见，不用画；摆法照算
        shell_guard.install(self, lambda name: wire.tell(blocked=name))
        shell_clipboard.push_to(lambda text: wire.tell(clip=text))
        QDesktopServices.openUrl = staticmethod(self._open_outside)

    def _make_message_view(self, host=None):
        view = ShellMessageView(host=host, wire=self._wire)
        view.buttons_width = WINDOW_BUTTONS
        self.web_popups = dialogs.page = WebPopups(view, self)
        shell_files.install(self.web_popups.files)
        return self._listen_to_page(view)

    # ── 外壳报来的 ──
    def heard(self, line: str):
        msg = json.loads(line)
        view = self.chat_area
        if "post" in msg:
            view.from_page(msg["n"], msg["post"])
        elif "size" in msg:
            self.resize(*msg["size"])
        elif "gone" in msg:
            view.page_gone(msg["n"], msg["gone"])
        elif "reload" in msg:
            view.reload()
        elif "picked" in msg:
            view.popups.desk.files(msg["picked"], [p for p in msg["paths"] if isinstance(p, str) and p])
        elif "drop" in msg:
            if view.popups.desk.top is None:         # 弹窗开着，底下的输入框不收
                self._accept_local_files([p for p in msg["drop"] if isinstance(p, str)])
        elif "quit" in msg:
            self.close_down("关了窗口")

    def close_down(self, why):
        """窗口关了、外壳没了：没点过的卡都放掉（算没同意），正在跑的都停，退出。"""
        if getattr(self, "_quitting", False):
            return
        logger.info(f"外壳：{why}，退出")
        self._quitting = True
        self._cards.shut()
        self.web_popups.shut()
        self._cancel_queue_edit()
        from .. import session as _session
        for sess in _session.live_sessions():
            sess.stop_flag = True
        QApplication.quit()

    # ── 窗口自己的事交给外壳 ──
    def activateWindow(self):
        self._wire.tell(front=True)

    def _show_toast(self, text, duration=1500):
        from .helpers import strip_emoji
        self._wire.tell(toast=strip_emoji(text), ms=duration)

    # ── 底下那行：Qt 的那行照样建、照样更新，只是看不见，把它写的字交给网页画 ──
    def _tell_footer(self):
        btn, usage = getattr(self, "project_btn", None), getattr(self, "token_usage_label", None)
        if btn is not None and usage is not None:
            shown = not usage.isHidden()
            self.web_popups.show("footer", btn.text(), btn.toolTip(), usage.text() if shown else "", usage.toolTip() if shown else "")

    def _refresh_project_indicator(self):
        super()._refresh_project_indicator()
        self._tell_footer()

    def _update_token_usage(self, *usage):
        super()._update_token_usage(*usage)
        self._tell_footer()

    def _refresh_token_label_from_session(self):
        super()._refresh_token_label_from_session()
        self._tell_footer()

    def _open_outside(self, url) -> bool:
        """用系统的程序打开网址、文件。由外壳去开：从这里开的会跟着后台一起被结束（win_job）。"""
        url = QUrl(url)
        self._wire.tell(open=url.toLocalFile() if url.isLocalFile() else url.toString())
        return True

    # ── 还没换成网页的 Qt 浮层：看不见，不建 ──
    def _not_yet(self, name):
        self._wire.tell(blocked=name)

    def _toggle_search(self):
        self._not_yet("对话内搜索")

    def _show_image_dialog(self, _pixmap):
        self._not_yet("看大图")

    def _toggle_debug_inspector(self):
        self._not_yet("调试面板")

    def _open_browser_from_header(self):
        self._wire.tell(browse=True)             # 原型里外壳先单独开一个窗口给用户试

    def _open_browser_in_panel(self, _url, _sess=None):
        self._not_yet("侧栏浏览器")
