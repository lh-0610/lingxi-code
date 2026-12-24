"""界面画在外壳（Electron）里的主窗口：整个 Qt 应用照跑，只是窗口不出来（offscreen），网页在外壳那边。

和 `--web-chat` 的差别只有「网页在哪、怎么连」：消息定义（web_protocol）、规则（control/）、摆法都是同一份。

- `ShellMessageView`：页面不在 Qt 里，操作和点击走管道（shell_pipe）。每加载一次页面换一个编号，点击带着它回来，
  旧页面、上一个后台的迟到点击一律不收。
- `ShellCards`：**没有备用的 Qt 卡**（画了也没人看得见）。页面崩了、画不出来，等着的卡一律按没同意处理。
- 弹窗和菜单画在网页里（web_popups），选文件用外壳开的系统对话框（shell_files），底下那行项目和用量也画在网页里。
- 窗口露没露着、在不在最前由外壳报来（control/presence.py）：藏着时卡和弹窗一直等，网页发来的动作不算。
- `ShellUI`：盖在窗口里的 Qt 浮层都换成了网页画的；没换掉的弹窗由 shell_guard 取消，说一声。
  托盘、通知、闪任务栏由外壳做，说不说、说什么由这边定；真正退出、重启前先问（control/leaving.py）。
"""
import json
import secrets

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QWidget

from .. import config, pdf_web
from ..browser import shell_engine
from ..browser.bridge import get_bridge
from ..control.leaving import Leaving
from ..control.presence import Presence
from ..paths import logger
from ..prefs import _load_ui_prefs, _save_ui_prefs
from ..shell_print import ShellPrinter
from . import dialogs, shell_clipboard, shell_files, shell_guard
from .chat_window import ChatUI
from .shell_browser import ShellFilePanel
from .theme import color as theme_color
from .web_cards import WebCards
from .web_message_view import WebMessageView
from .web_popups import WebPopups

WINDOW_BUTTONS = 138             # 外壳右上角系统画的那三个按钮多宽（titleBarOverlay，每个 46）


class ShellCards(WebCards):
    """页面画不了的时候没有别的地方能点：都放掉（命令 / 改文件算拒绝），之后来的也当场放掉，直到页面回来。

    窗口只是藏着不算「画不了」：页面被放慢，多久才画好没准，卡原样等着，露出来以后才开始算那 8 秒。"""

    gone = ""                    # 为什么画不了
    hidden = False               # 窗口收在托盘里、最小化了

    def show(self, card):
        if self.gone:
            raise RuntimeError(f"页面没了，没人能点：{self.gone}")      # CardDesk.request 接住，按没同意放掉
        super().show(card)
        self._tell_settings()

    def hide(self, card):
        super().hide(card)
        self._tell_settings()

    def _tell_settings(self):
        """设置盖在上面时看不见卡：在它底栏说一声。"""
        popups = self._composer._view.popups
        if popups is not None:
            popups.settings.card_waits(bool(self._cards))

    def give_up(self, why):
        logger.error(f"确认卡没人能点，按没同意处理：{why}")
        self.gone = why
        self._wait.stop()
        self._desk.release_all()

    def page_ready(self):
        self.gone = ""

    def _expect(self, ids):
        super()._expect(ids)
        if self.hidden:
            self._wait.stop()

    def _take_keyboard(self):
        return not self.hidden and not get_bridge().focused and super()._take_keyboard()        # 键盘在侧栏的网页里：不抢

    def window(self, shown):
        self.hidden = not shown
        if shown and self._undrawn:
            self._wait.start()
        else:
            self._wait.stop()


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
        self.presence = Presence()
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
        if self._counts(raw):
            self._on_post(raw)

    def _counts(self, raw) -> bool:
        """窗口藏着时、刚露出来的半秒里，会让灵犀去做什么的不算（control/presence.py）。"""
        try:
            said = json.loads(raw)
            event, action = said["t"], said.get("action")
        except Exception:
            return True                          # 不成样子的交给 _on_post 去报
        ok = self.presence.lets_in(event, action)
        if not ok:
            logger.info(f"窗口{'刚露出来' if self.presence.shown else '藏着'}，没算数：{event}")
        return ok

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

    def _got_image(self, key):
        source = self._images.get(key)
        if source is not None:
            self.popups.picture(source)

    def _on_thumb(self, number, src):
        if not self.popups.pictured(number, src):
            super()._on_thumb(number, src)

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
        pdf_web.outside = self.printer = ShellPrinter(wire.tell)
        wire.site = shell_engine.install(lambda words: wire.tell(site=words))      # 在有人碰浏览器之前
        super().__init__()
        self.setUpdatesEnabled(False)            # 看不见，不用画；摆法照算
        self.leaving = Leaving(self._running_work_summary, lambda: wire.tell(front=True), self.web_popups.ask_leaving,
                               lambda what, how, words: wire.tell(out=what, how=how, **words),
                               ask_close=self.web_popups.ask_close, on_close=self._on_close, remember=self._remember_close)
        wire.tell(closes=self._on_close())
        shell_guard.install(self, lambda name: wire.tell(blocked=name))
        shell_clipboard.push_to(lambda text: wire.tell(clip=text))
        QDesktopServices.openUrl = staticmethod(self._open_outside)

    def _make_message_view(self, host=None):
        view = ShellMessageView(host=host, wire=self._wire)
        view.buttons_width = WINDOW_BUTTONS
        self.presence = view.presence
        self.web_popups = dialogs.page = WebPopups(view, self)
        shell_files.install(self.web_popups.files)
        self.web_popups.on_change = lambda: hasattr(self, "file_panel") and self.file_panel.place_site()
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
        elif "stand" in msg:
            self._window_stands(*msg["stand"])
        elif "closing" in msg:
            self.leaving.close()
        elif "ask_again" in msg:
            self._remember_close("ask")
        elif "noticed" in msg:
            self._on_notify_clicked()
        elif "out" in msg:
            self.leaving.want(msg["out"])
        elif "printed" in msg:
            self.printer.done(msg["printed"], msg)
        elif "quit" in msg:
            self.close_down("要退出了")

    def _window_stands(self, shown, front):
        """外壳的窗口露没露着、在不在最前。"""
        changed, came_back = self.presence.tell(bool(shown), bool(front))
        if changed:
            self.web_composer.cards.window(shown)
            self.web_popups.window(shown)
            self._wire.tell(waiting=not shown and self._someone_waits())
        if came_back:
            self._notices.came_back()

    # ── 关窗口、退出、重启 ──
    def _on_close(self) -> str:
        """点 × 怎么办：ask 每次问 / tray 收进托盘 / quit 退出。"""
        how = _load_ui_prefs().get("shell_on_close")
        return how if how in ("tray", "quit") else "ask"

    def _remember_close(self, how):
        prefs = _load_ui_prefs()
        prefs["shell_on_close"] = how
        _save_ui_prefs(prefs)
        self._wire.tell(closes=how)              # 托盘菜单上多一项「点 × 时重新问我」

    def request_quit(self):
        self.leaving.want("quit")

    def _open_settings_menu(self, page=""):
        """打开设置（侧栏的齿轮、空白页的「打开设置」）；page 是哪一页，见 control/settings_form.PAGES。"""
        self.web_popups.settings.open(page if isinstance(page, str) else "")

    def restart(self):
        """重启（设置里的「立即重启」用）：还有任务在跑先问；答应了由外壳等这边收拾完再起一个新的。"""
        self.leaving.want("restart")

    def close_down(self, why):
        """窗口关了、外壳没了：没点过的卡都放掉（算没同意），正在跑的都停，退出。"""
        if getattr(self, "_quitting", False):
            return
        logger.info(f"外壳：{why}，退出")
        self._quitting = self.leaving.over = True
        self._cards.shut()
        self.web_popups.shut()
        self.printer.shut()
        self._cancel_queue_edit()
        from .. import session as _session
        for sess in _session.live_sessions():
            sess.stop_flag = True
        QApplication.quit()

    # ── 窗口自己的事交给外壳 ──
    def activateWindow(self):
        """来了要点的卡：右下角说一声就行，不跳出来打断用户，卡原样等着（用户 2026-12-24 定的，Qt 版会跳出来）。
        确认的通知关了的话没人说，还是把窗口拿出来，不然谁也不知道它在等。"""
        if not config.DESKTOP_NOTIFY_CONFIRM:
            self.emerge()

    def emerge(self):
        """收在托盘里就露出来，最小化的只闪一下。用户自己要窗口的那种走 front。"""
        self._wire.tell(emerge=True)

    def _desktop_notify(self, sess, kind, detail=""):
        said = super()._desktop_notify(sess, kind, detail)
        if kind != "done":
            self._wire.tell(waiting=True)        # 开着「勿扰」时通知弹不出来：托盘图标上也写着
        return said

    def _someone_waits(self) -> bool:
        """有没有等着用户点的卡，前台的、停靠在别的会话上的都算。"""
        from .. import session as _session
        return bool(self._cards.open) or any(getattr(s, "pending_confirm", None) is not None for s in _session.live_sessions())

    def _app_in_front(self):
        return self.presence.front

    def _say_outside(self, title, body):
        self._wire.tell(notify=[title, body])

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

    # ── Qt 版盖在窗口里的浮层：换成网页画的 ──
    def _toggle_search(self):
        self.web_popups.search()

    def _show_image_dialog(self, pixmap):
        self.web_popups.picture(pixmap.toImage())

    # ── 侧栏浏览器 ──
    def _make_web_file_panel(self):
        from PySide6.QtWidgets import QFileDialog

        from ..browser import page
        panel = ShellFilePanel(self.web_panels, self._t, self.web_popups.covers, lambda text: self._show_toast(text, 3500))
        page.set_ui_hooks(files=lambda many: QFileDialog.getOpenFileNames(self, "选择要上传的文件")[0] if many
                          else [p for p in [QFileDialog.getOpenFileName(self, "选择要上传的文件")[0]] if p])
        get_bridge().stopped.connect(self._site_stopped)
        return panel

    def _site_stopped(self, kind, url, _text):
        """用户自己在网页上点出来、这一步还没有界面可答的。"""
        said = {"cert": "证书不受信任，没有打开", "confirm": "网页问要不要离开，先按不离开处理"}.get(kind)
        if said:
            self._show_toast(f"{said}：{QUrl(url).host()}", 3500)
