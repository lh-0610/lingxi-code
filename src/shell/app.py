"""外壳（Electron）的后台里那个窗口：不继承任何 Qt 类，自己什么都不画。

规则在 control/，窗口上和画法无关的那些方法和 Qt 版是同一份（ui/ 里的各个 mixin，画 Qt 控件的方法这里走不到），画面归网页那半
（ui/web_*.py、ui/shell_view.py）。这里只剩四件：

- **建起来**：网页版的侧栏、顶栏、输入区、右侧面板各接上一份。
- **摆在哪**：窗口多大由外壳报来，各块的位置按 control/layout.py 算（`arrange`），告诉网页。
- **外壳报来的话**（`heard`）：点击、换大小、选了哪些文件、窗口露没露着、要关要退。
- **交给外壳做的事**：通知、闪任务栏、短提示、用系统的程序打开。
"""
import json
from types import SimpleNamespace
from urllib.parse import urlsplit

from .. import config, loop, pdf_web
from ..box_plain import Box, Point
from ..browser import page, shell_engine
from ..browser.bridge import get_bridge
from ..control import layout
from ..control.leaving import Leaving
from ..control.message_text import strip_emoji
from ..paths import logger
from ..prefs import _load_ui_prefs, _save_ui_prefs
from ..shell_print import ShellPrinter
from ..ui import context_menus, dialogs, shell_clipboard, shell_files
from ..ui.card_host import CardHostMixin
from ..ui.config_watch import ConfigWatchMixin
from ..ui.control_host import control_of
from ..ui.desktop_notify import DesktopNotifyMixin
from ..ui.empty_state import EmptyStateMixin
from ..ui.glyphs import COLUMN_MAX, COLUMN_SIDE, GUTTER
from ..ui.header import HeaderMixin
from ..ui.history_replay import HistoryReplayMixin
from ..ui.image_input import ImageInputMixin
from ..ui.input_area import InputAreaMixin
from ..ui.markdown_render import MarkdownRenderMixin
from ..ui.mention import MentionMixin
from ..ui.model_menu import ModelMenuMixin
from ..ui.queue_dispatch import QueueDispatchMixin
from ..ui.quote_input import QuoteInputMixin
from ..ui.rag_sidebar import RagSidebarMixin
from ..ui.run_admission import RunAdmissionMixin
from ..ui.run_results import RunResultMixin
from ..ui.send import SendMixin
from ..ui.shell_browser import ShellFilePanel
from ..ui.shell_view import ShellMessageView
from ..ui.side_panels import SidePanelsMixin
from ..ui.sidebar import SidebarMixin
from ..ui.slash_input import SlashCommandsMixin
from ..ui.theme import load_saved_theme, set_active_theme
from ..ui.timeline import TimelineMixin
from ..ui.web_header import WebHeader
from ..ui.web_popups import WebPopups
from ..ui.window_parts import WindowPartsMixin
from ..ui.window_theme import WindowThemeMixin
from ..ui.worker_bridge import WorkerBridgeMixin

WINDOW_BUTTONS = 138             # 外壳右上角系统画的那三个按钮多宽（titleBarOverlay，每个 46）


class Words(Box):
    """底下那行里的一段（项目、用量）：写着什么、露没露着。画由网页画，写字的地方和 Qt 版是同一份。"""

    def __init__(self, parent):
        self._text = self._tip = ""
        super().__init__(parent)

    def text(self) -> str:
        return self._text

    def setText(self, text):
        self._text = text

    def toolTip(self) -> str:
        return self._tip

    def setToolTip(self, tip):
        self._tip = tip


class ShellApp(CardHostMixin, DesktopNotifyMixin, SlashCommandsMixin, MarkdownRenderMixin, SidebarMixin, HeaderMixin, RagSidebarMixin,
               SendMixin, RunAdmissionMixin, QueueDispatchMixin, RunResultMixin, TimelineMixin, QuoteInputMixin, ConfigWatchMixin,
               WindowThemeMixin, HistoryReplayMixin, EmptyStateMixin, SidePanelsMixin, InputAreaMixin, ImageInputMixin, MentionMixin,
               ModelMenuMixin, WorkerBridgeMixin, WindowPartsMixin, Box):
    """wire：和外壳说话的那一头（shell_main.Wire）。scale：屏幕缩放。"""

    def __init__(self, wire, scale=1.0):
        super().__init__()
        self._wire, self.scale = wire, scale
        self.resize(1000, 700)
        self._arranging = False
        pdf_web.outside = self.printer = ShellPrinter(wire.tell)
        wire.site = shell_engine.install(lambda words: wire.tell(site=words))      # 在有人碰浏览器之前
        self.theme = load_saved_theme()
        set_active_theme(self.theme)
        context_menus.host_is(self)
        self._start_parts()
        self._build()
        self._parts_ready()
        self.leaving = Leaving(self._running_work_summary, lambda: wire.tell(front=True), self.web_popups.ask_leaving,
                               lambda what, how, words: wire.tell(out=what, how=how, **words),
                               ask_close=self.web_popups.ask_close, on_close=self._on_close, remember=self._remember_close)
        wire.tell(closes=self._on_close())
        shell_clipboard.push_to(lambda text: wire.tell(clip=text))

    def _build(self):
        """各块接上：侧栏、顶栏、消息区、输入区、底下那行、右侧面板，都在网页那一页里。"""
        view = self.chat_area = ShellMessageView(host=self, wire=self._wire)
        view.setParent(self)
        view.buttons_width = WINDOW_BUTTONS
        self.presence = view.presence
        self.web_popups = dialogs.page = WebPopups(view, self)
        shell_files.install(self.web_popups.files, lambda target: self._wire.tell(open=target))
        self._listen_to_page(view)

        self.sidebar = Box(self)
        self.sidebar.setFixedWidth(layout.SIDE)
        self._start_web_sidebar()
        self._header_bar = Box(self)
        self.web_header = WebHeader(view, self)
        self._wire_chat_area()
        self._watch_active_session()
        self._start_web_composer()
        self.project_btn, self.token_usage_label = Words(self), Words(self)
        self.footer = Box(self)
        self.footer_layout = SimpleNamespace(parentWidget=lambda: self.footer)       # 右侧面板（web_panels）这么找它
        self._refresh_project_indicator()
        self._build_plan_panel()
        self._build_file_panel()
        for panel in (self.plan_panel, self.file_panel):
            panel.setParent(self)
        self.web_popups.on_change = self.file_panel.place_site
        self.arrange()

    # ── 摆在哪 ──

    def arrange(self):
        """窗口这么大、这几块开着，各在哪。露没露着、多大变了的，网页那边自己会听到（Place、WebMessageView 的事件）。"""
        if self._arranging or not hasattr(self, "file_panel"):
            return                                   # 摆的时候各块的事件会叫回来
        self._arranging = True
        try:
            self._put_in_place()
        finally:
            self._arranging = False
        self.web_header.refresh()

    def _put_in_place(self):
        panels, task, file = control_of(self).panels, self.plan_panel, self.file_panel
        kept = bool(file.paths()) and not file.is_user_collapsed()
        if panels.expanded and not kept:             # 点了「收起 ×」、标签都关了：下次打开是停靠的
            panels.expanded = False
            file.set_expanded(False)
        if file.is_dragging():
            panels.file_wanted = file.width()        # 正拖着：按手上的来
        w, h, was_docked = self.width(), self.height(), panels.docked
        at = layout.place(panels, layout.Window(w, h, side=self._sidebar_visible, task=task.width(), file_kept=kept))
        left, top, tall = at["side"], layout.TOP, h - layout.TOP
        self.sidebar.setGeometry(0, 0, layout.SIDE, h)
        self._header_bar.setGeometry(left, 0, w - left, top)

        if panels.docked != was_docked:
            task.set_overlay(not panels.docked)      # 会让网页再听一次，没变就不叫，不然没完没了
        if at["task"] is not None:
            wide = at["task"]["width"]
            task.setGeometry(w - wide, top, wide, tall)
        task.set_collapsed(at["task"] is None)
        if at["file"] is not None:
            right = w - at["file"]["right"]
            wide = at["file"]["width"] or right - left                # 放大着：铺满对话区和它原来的位置
            file.setGeometry(right - wide, top, wide, tall)
        file.setVisible(at["file"] is not None)

        chat = at["chat"]
        wide = max(0, w - left - chat["right"])
        self.chat_area.setGeometry(left, top, wide, max(0, tall - layout.FOOT))
        self.chat_area.setVisible(at["shown"])
        self.footer.setGeometry(left, h - layout.FOOT, wide, layout.FOOT)

    def resizeEvent(self, _event):
        if hasattr(self, "chat_area"):
            self.chat_area.view.setGeometry(self.rect())
            self.arrange()

    # 共用的那份里该摆一摆的地方，都是重算一遍
    _refresh_responsive_layout = _apply_task_panel_collapse = _apply_file_panel_collapse = _position_task_panel_overlay = arrange

    def _toggle_sidebar(self):
        self._sidebar_visible = not self._sidebar_visible
        self.sidebar.setVisible(self._sidebar_visible)
        self.chat_area.tell_layout()                 # 当场说，只说一次：等下一轮的话侧栏先没了、对话区过一帧才挪过去

    def _set_browser_expanded(self, on: bool):
        """放大浏览器：对话区让出来，面板铺满对话区和它原来的位置。不记住，换对话就还原。"""
        file = self.file_panel
        on = bool(on) and file.has_browser() and file.isVisible()
        self._browser_expanded = on
        file.set_expanded(on)
        if on:
            self._sync_expand_banner()
        self.arrange()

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

    def press_escape(self):
        """在网页里按的 Esc，网页自己没有要收的。"""
        self._escape()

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
        loop.quit_app()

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

    def _watch_front(self):
        """在不在最前由外壳报来（_window_stands）。"""

    def _app_in_front(self):
        return self.presence.front

    def _come_forward(self):
        """点了通知：窗口外壳已经拿到最前了。"""

    def _say_outside(self, title, body):
        self._wire.tell(notify=[title, body])

    def _show_toast(self, text, duration=1500):
        self._wire.tell(toast=strip_emoji(text), ms=duration)

    # ── 画面上的 ──

    def _scroll_to_bottom(self):
        self.chat_area.scroll_to_end()

    def _apply_theme(self):
        """颜色跟着页面的 CSS 变量走，换一套变量就行。"""
        set_active_theme(self.theme)
        self.chat_area.apply_theme()
        self.file_panel.apply_theme()
        self.web_header.refresh()                # 月亮 / 太阳

    def _open_settings_menu(self, page=""):
        """打开设置（侧栏的齿轮、空白页的「打开设置」）；page 是哪一页，见 control/settings_form.PAGES。"""
        self.web_popups.settings.open(page if isinstance(page, str) else "")

    def _toggle_search(self):
        self.web_popups.search()

    def _show_image_dialog(self, picture):
        self.web_popups.picture(picture)

    def _project_menu_spot(self):
        """项目菜单贴着底下那行里的项目名（和消息正文的左边齐）。"""
        at, wide = self.footer.x(), self.footer.width()
        return Point(at + max(COLUMN_SIDE, (wide - COLUMN_MAX) // 2) + GUTTER, self.height() - 7)

    # ── 底下那行：写字的地方和 Qt 版是同一份，写完交给网页画 ──

    def _tell_footer(self):
        btn, usage = self.project_btn, self.token_usage_label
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

    # ── 侧栏浏览器 ──

    def _make_web_file_panel(self):
        from ..ui.desktop import FileDialog
        panel = ShellFilePanel(self.web_panels, self._t, self.web_popups.covers, lambda text: self._show_toast(text, 3500))
        page.set_ui_hooks(files=lambda many: FileDialog.getOpenFileNames(self, "选择要上传的文件")[0] if many
                          else [p for p in [FileDialog.getOpenFileName(self, "选择要上传的文件")[0]] if p])
        page.set_ui_hooks(**self._no_dialogs())
        get_bridge().stopped.connect(self._site_stopped)
        return panel

    def _no_dialogs(self) -> dict:
        """网页弹的框、下载、登录还没有界面可问：**一律当取消**，不等、更不能当成同意；说一声，用户才知道为什么点了没反应。"""
        def no(name, answer):
            def hook(*_asked):
                logger.warning(f"外壳里还没有这个界面，按取消处理：{name}")
                self._wire.tell(blocked=name)
                return answer
            return hook
        return {"js_dialog": no("网页弹的框", (False, "", False)), "download": no("下载", None), "auth": no("网页要登录", None)}

    def _site_stopped(self, kind, url, _text):
        """用户自己在网页上点出来、这一步还没有界面可答的。"""
        said = {"cert": "证书不受信任，没有打开", "confirm": "网页问要不要离开，先按不离开处理"}.get(kind)
        if said:
            self._show_toast(f"{said}：{urlsplit(url).hostname or ''}", 3500)
