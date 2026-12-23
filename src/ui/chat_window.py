"""主聊天窗口 ChatUI。

UI/Agent 解耦：agent 线程通过 SignalBridge.emit 把渲染请求 queue 到主线程，
ChatUI 暴露给 agent 的全部公开方法（show_message / render_final_markdown /
remove_thinking_indicator / show_token_usage / show_retry）都是线程安全 wrapper。
"""
import os

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QDialog,
)
from PySide6.QtCore import Qt, QTimer, QPoint
from PySide6.QtGui import (
    QIcon,
)

from .. import state
from ..control import ChatControl
from ._base import BASE_DIR
from .theme import build_stylesheet, load_saved_theme, set_active_theme
from .widgets import (
    QuitConfirmDialog,
    SignalBridge,
)
from .helpers import (
    _make_button_icon, _make_upload_icon, strip_emoji,
)
from .prefs import _load_ui_prefs, _save_ui_prefs
from .confirm_bars import ConfirmBarsMixin
from .control_host import control_of
from .ask_card import AskCardMixin
from .plan_card import PlanCardMixin
from .hook_trust_card import HookTrustCardMixin
from .desktop_notify import DesktopNotifyMixin
from .slash_menu import SlashCommandsMixin
from .markdown_render import MarkdownRenderMixin
from .search_overlay import SearchOverlayMixin
from .sidebar import SidebarMixin
from .header import HeaderMixin
from .rag_sidebar import RagSidebarMixin
from .run_admission import RunAdmissionMixin
from .queue_dispatch import QueueDispatchMixin
from .send import SendMixin
from .run_results import RunResultMixin
from .timeline import TimelineMixin
from .quote_input import QuoteInputMixin
from .config_watch import ConfigWatchMixin
from .window_theme import WindowThemeMixin
from .history_replay import HistoryReplayMixin
from .empty_state import EmptyStateMixin
from .side_panels import SidePanelsMixin
from .input_area import InputAreaMixin
from .image_input import ImageInputMixin
from .mention import MentionMixin
from .model_menu import ModelMenuMixin
from .worker_bridge import WorkerBridgeMixin


class _ChatColumn:
    """网页版没有「对话区」这个容器控件，这一列的几个控件一起藏、一起露，用起来像一个。"""

    def __init__(self, row, column, *widgets):
        self._row, self._column, self._widgets = row, column, widgets

    def setVisible(self, on):
        # 空了的嵌套布局照样按伸展系数分地方（空了的控件不会，实测），不清零右边的面板铺不开
        self._row.setStretchFactor(self._column, int(on))
        for w in self._widgets:
            w.setVisible(on)

    def isVisible(self):
        return any(w.isVisible() for w in self._widgets)


class ChatUI(ConfirmBarsMixin, AskCardMixin, PlanCardMixin, HookTrustCardMixin, DesktopNotifyMixin, SlashCommandsMixin,
             MarkdownRenderMixin, SearchOverlayMixin,
             SidebarMixin, HeaderMixin, RagSidebarMixin,
             SendMixin, RunAdmissionMixin, QueueDispatchMixin, RunResultMixin,
             TimelineMixin, QuoteInputMixin, ConfigWatchMixin,
             WindowThemeMixin, HistoryReplayMixin, EmptyStateMixin, SidePanelsMixin, InputAreaMixin,
             ImageInputMixin, MentionMixin, ModelMenuMixin, WorkerBridgeMixin, QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("灵犀")
        self.resize(1000, 700)
        self.setMinimumSize(600, 400)
        self.theme = load_saved_theme()
        set_active_theme(self.theme)   # 消息流按需取色，构造控件之前就要知道当前主题
        self.setStyleSheet(build_stylesheet(self.theme))
        self._apply_tooltip_style()  # QToolTip 要设到 app 级才生效
        # 输入框 / 聊天记录 / 只读文本的右键菜单换成中文、跟随主题的（全局过滤器，装一次）
        from PySide6.QtWidgets import QApplication as _QApp
        from . import context_menus
        context_menus.install(_QApp.instance(), host=self)
        # 自绘标题栏（Windows）：去掉系统白标题栏，窗口按钮放进自己的顶栏；退路见 titlebar.enabled
        from . import titlebar as _titlebar
        self._frameless = _titlebar.FramelessController(self) if _titlebar.enabled() else None

        # 设置图标
        icon_path = os.path.join(BASE_DIR, "icon.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        # 注意：self.is_generating 已迁移至 session.is_generating
        # 构造时仍初始化一份作为 fallback（不应在正常流程中使用）
        self.is_generating = False
        self._has_input = False
        self._sidebar_visible = True
        self._pending_images = []  # [(file_path, base64_data), ...]
        # 发送停止按钮图标
        self._icon_arrow = _make_button_icon(arrow=True)
        self._icon_pause = _make_button_icon(arrow=False)
        self._icon_upload = _make_upload_icon(color="#888888")
        self._settings_btn_icon = None
        self._settings_btn_icon_hover = None

        # 信号
        self.bridge = SignalBridge()
        self.bridge.append_signal.connect(self._append_html)
        self.bridge.remove_thinking.connect(self._remove_thinking)
        self.bridge.update_thinking.connect(self._update_thinking)
        self.bridge.render_md.connect(self._render_markdown)
        self.bridge.show_retry.connect(self._show_retry)
        self.bridge.finished.connect(self._on_finished_sess)
        self.bridge.token_usage.connect(self._update_token_usage)
        self.bridge.sessions_refresh.connect(self._refresh_session_list)
        self.bridge.session_search_done.connect(self._on_session_search_done)
        self.bridge.confirm_request.connect(self._on_confirm_request)
        self.bridge.edit_confirm_request.connect(self._on_edit_confirm_request)
        self.bridge.ask_user_request.connect(self._on_ask_user_request)
        self.bridge.plan_request.connect(self._on_plan_request)
        self.bridge.hooks_trust_request.connect(self._on_hooks_trust_request)
        self._init_desktop_notify()
        self.bridge.remote_submit.connect(self._on_remote_submit)
        self.bridge.dismiss_confirm.connect(self._on_dismiss_confirm)
        self.bridge.show_plan.connect(self._on_plan_update)
        self.bridge.run_result.connect(self._on_run_result)
        self.bridge.kb_status.connect(self._on_kb_status)
        self.bridge.kb_status_read.connect(self._on_kb_status_read)

        # 让 tools.py 在 worker 线程里能找到主窗口（弹确认框用）
        state.ui_ref = self

        # 跟踪位置
        self._ai_reply_start = None
        self._thinking_start = None
        self._thinking_end = None
        self._think_block_start = None
        self._think_block_chars = 0
        self._think_block_text = ""        # 累积思考原文，用于折叠后查看
        self._code_blocks = {}             # code_idx -> raw code text
        self.setAcceptDrops(True)
        self._search_widget = None         # Ctrl+F search floating window
        self._msg_buffers = {}             # msg_idx -> AI message plain text
        # 当前消息流里已经画过结果卡的 run_id（同一轮只画一张，重复信号不重复追加）
        self._rendered_result_run_id = ""
        # 命令 / 编辑白名单已迁移到 session.Session（会话级，见 control/cards.py）：用户"允许
        # 并记住"只影响发起确认的那个会话，不再作为 ChatUI 全局属性跨会话共享/泄漏。

        self._build_ui()
        # 启动时的会话用上次选的模式（跳过权限确认从不记成默认，见 _choose_mode）
        from .. import permission_modes as _pm
        from .. import session as _session
        _pm.apply(_session.get_active(), _pm.default_for_new_session(
            _load_ui_prefs().get("permission_mode"), "manual"))
        self._refresh_mode_btn()
        self._refresh_session_list()
        self._restore_role_card_ui()
        self._show_empty_state()
        QTimer.singleShot(300, self, self._show_current_model_config_warning)
        # 启动后空闲时预热知识库（加载向量库 + 读一次状态，首次约 1.8s）：第一次切到知识库就不卡
        QTimer.singleShot(2500, self, self._prewarm_kb_status)
        # 改设置 / 手改 config.json 当场生效，不用重启（config_watch.py → config_apply.py）
        self._install_config_watcher()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        self._browser_expanded = False
        view = self._make_message_view(central)
        if hasattr(view, "composer"):
            self._build_over_page(central, view)
            return
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 侧边栏
        self._build_sidebar()
        main_layout.addWidget(self.sidebar)

        # 主区域：顶栏一整行横跨对话区和右侧面板（窗口按钮在它最右边，参照 Claude 桌面版），
        # 下面一行才是 对话区 | 文件面板 | 任务面板——右侧面板自己的标签行 / 关闭按钮在顶栏下面，
        # 不和窗口的最小化 / 关闭挤在一条线上
        main_col = QWidget()
        main_col_layout = QVBoxLayout(main_col)
        main_col_layout.setContentsMargins(0, 0, 0, 0)
        main_col_layout.setSpacing(0)
        self._build_header(main_col_layout)

        body = QWidget()
        body.setObjectName("mainBody")
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        main_col_layout.addWidget(body, 1)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        self._build_chat_area(right_layout, view)
        self._build_input_area(right_layout)
        self._build_footer(right_layout)
        body_layout.addWidget(right, 1)
        self._chat_column = right          # 放大浏览器时藏起来（对话区让出来），见 _set_browser_expanded

        main_layout.addWidget(main_col, 1)
        self._build_right_panels(body_layout)

    def _build_over_page(self, central, page):
        """网页版：网页铺满整个窗口、垫在最底层；已经换成网页的区域在布局里只留占位的（鼠标穿过去），
        还是 Qt 的面板照旧由布局摆，浮在网页上面。

        布局和 _build_ui 一样，只是中间那几层用嵌套布局、不用容器控件：容器会盖住网页、把鼠标都接走。"""
        def nested(kind, parent, stretch=0):
            lay = kind()
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
            parent.addLayout(lay, stretch)
            return lay
        row = QHBoxLayout(central)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.chat_area = page            # 侧栏、顶栏和它在同一页里
        self._build_web_sidebar(row)
        column = nested(QVBoxLayout, row, 1)
        self._build_web_header(column)
        body = nested(QHBoxLayout, column, 1)
        chat = nested(QVBoxLayout, body, 1)
        self._build_chat_area(chat, page)
        self._build_input_area(chat)
        self._chat_column = _ChatColumn(body, chat, self.chat_area, self.input_wrapper, self._build_footer(chat))
        self._build_right_panels(body)

    def _build_right_panels(self, body_layout):
        # 任务面板在最右侧，像 Claude / Codex 的侧栏一样由顶栏按钮开关；
        # 窗口放不下时改成盖在对话区上的浮层（见 _apply_task_panel_collapse）
        self._main_layout = body_layout
        self._build_plan_panel()
        self._task_panel_docked = True
        # 文件面板紧挨着对话区（在任务面板左边），默认收起；点"改动的文件"才出来
        self._build_file_panel()
        body_layout.addWidget(self.file_panel)
        body_layout.addWidget(self.plan_panel)
        self._apply_task_panel_collapse()

    def _build_chat_area(self, parent_layout, view):
        # 消息流改成真控件渲染（MessageView：QScrollArea + 每轮控件树），
        # 圆角卡/思考块/工具卡走 message_view.py 的组件（QTextBrowser 画不了圆角/阴影）。
        self.chat_area = view
        self.chat_area.setObjectName("chatArea")
        self.chat_area.image_clicked.connect(self._show_image_dialog)   # 点击图片 → 放大遮罩
        # 命令卡上"改动了 N 个文件"里的文件名：和任务面板的改动文件一样，在文件面板里开
        self.chat_area.file_clicked.connect(self._on_task_panel_file_clicked)
        # 回复正文里用行内代码写的项目文件路径（可带行号）：同样在文件面板里打开
        self.chat_area.file_link_clicked.connect(self._on_file_link_clicked)
        # 用户气泡上的时间轴操作（参数是该消息在 chat_history 里的绝对下标）
        self.chat_area.user_edit_requested.connect(self._on_user_edit)
        self.chat_area.quote_requested.connect(self.context_menu_quote)
        self.chat_area.user_rewind_requested.connect(self._on_user_rewind)
        self.chat_area.user_fork_requested.connect(self._on_user_fork)
        self.chat_area.user_save_command_requested.connect(self._on_user_save_command)
        self.chat_area.meta_provider = self._stream_meta               # 回复上方那行小字里的模式
        self.chat_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        parent_layout.addWidget(self.chat_area, 1)
        self._build_empty_state()

        # 浮动 "回到底部" 按钮（作为主窗口浮层，避免 QTextBrowser 抢焦点/锚点）
        self.scroll_bottom_btn = QPushButton("▼", self)
        self.scroll_bottom_btn.setObjectName("scrollBottomBtn")
        self.scroll_bottom_btn.setFixedSize(36, 36)
        self.scroll_bottom_btn.setCursor(Qt.PointingHandCursor)
        self.scroll_bottom_btn.setToolTip("回到底部")
        self.scroll_bottom_btn.clicked.connect(lambda checked=False: self._scroll_to_bottom())
        self.scroll_bottom_btn.hide()
        self._style_scroll_bottom_btn()

        # 监听滚动条变化，决定是否显示浮动按钮
        sb = self.chat_area.verticalScrollBar()
        sb.valueChanged.connect(self._on_scroll_changed)
        sb.rangeChanged.connect(self._on_scroll_changed)

    def _make_message_view(self, host=None):
        """消息区：默认是 Qt 控件版；`main.py --web-chat` 换成网页版（web_message_view），网页铺满 host。
        网页版起不来（没装 WebEngine 之类）就退回 Qt 版，不能让主窗口开不了。"""
        if os.environ.get("LINGXI_WEB_CHAT") == "1":
            try:
                from .web_message_view import WebMessageView
                view = WebMessageView(host=host)
                view.content_lost.connect(self._redraw_chat_live)      # 渲染进程崩了：重画当前会话
                view.toast_requested.connect(self._show_toast)
                view.suggestion_picked.connect(self._use_suggestion)
                view.settings_requested.connect(self._open_settings_menu)
                return view
            except Exception:
                from ..paths import logger
                logger.exception("网页版消息区起不来，改用 Qt 版")
        from .message_view import MessageView
        return MessageView()

    def _stream_meta(self):
        from .. import permission_modes as _pm
        from .. import session as _session
        return {"mode": _pm.label(_pm.current(_session.get_active()))}

    def _style_chat_area(self):
        # 消息区是 MessageView（QScrollArea）。背景和滚动条要一次设好：setStyleSheet 会整体替换，
        # 以前这里单独设一份 QTextBrowser 样式，把 MessageView 自己的背景冲掉了。
        self.chat_area.apply_theme(
            f"QScrollBar:vertical {{ width: 6px; background: transparent; margin: 4px 2px 4px 0px; }}"
            f"QScrollBar::handle:vertical {{ background: {self._t('chat_scroll_handle')}; border-radius: 3px; min-height: 30px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {self._t('chat_scroll_handle_hover')}; }}"
            f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}"
            f"QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}"
        )

    def _style_scroll_bottom_btn(self):
        self.scroll_bottom_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: {self._t('scroll_btn_bg')};"
            f"  border: 1px solid {self._t('scroll_btn_border')};"
            f"  border-radius: 18px;"
            f"  color: {self._t('scroll_btn_icon')};"
            f"  font-size: 16px;"
            f"  font-weight: 600;"
            f"}}"
            f"QPushButton:hover {{"
            f"  background: {self._t('scroll_btn_hover_bg')};"
            f"}}"
        )

    def _position_scroll_btn(self):
        """将浮动按钮定位到 chat_area 的右下角"""
        if not hasattr(self, 'scroll_bottom_btn'):
            return
        btn = self.scroll_bottom_btn
        pos = self.chat_area.mapTo(self, self.chat_area.rect().bottomRight())
        btn.move(pos.x() - btn.width() - 20, pos.y() - btn.height() - 20)

    def _on_scroll_changed(self):
        """滚动位置变化时，决定是否显示浮动按钮"""
        if self.web_composer is not None:
            return                       # 网页版自己画：Qt 的按钮会盖在从输入框弹上来的列表上面
        sb = self.chat_area.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 30
        if at_bottom:
            self.scroll_bottom_btn.hide()
        else:
            self.scroll_bottom_btn.show()
            self.scroll_bottom_btn.raise_()
            self._position_scroll_btn()

    def _scroll_to_bottom(self):
        """滚动到聊天区底部并恢复贴底跟随：之后内容还在排版、变高，消息流自己跟到底
        （MessageView 跟着滚动范围走），不用再隔几百毫秒补滚几次。"""
        self.chat_area.scroll_to_end()
        self._on_scroll_changed()

    # ── 事件处理 ──

    def eventFilter(self, obj, event):
        # 确认条按键（1/2/3/Esc）派到 mixin 处理
        if self._handle_confirm_bar_keys(obj, event):
            return True
        if self._handle_ask_bar_keys(obj, event):
            return True
        if self._handle_plan_bar_keys(obj, event):
            return True
        if self._handle_hook_trust_keys(obj, event):
            return True

        # 确认卡出现 / 收起（放大时对话区藏着，收不到 Show / Hide，看 ToParent 那一对）
        if (event.type() in (event.Type.ShowToParent, event.Type.HideToParent)
                and obj in (getattr(self, "command_confirm_bar", None),
                            getattr(self, "edit_confirm_bar", None),
                            getattr(self, "ask_user_bar", None),
                            getattr(self, "plan_bar", None),
                            getattr(self, "hook_trust_bar", None))):
            self._sync_expand_banner()

        # 用户在输入框里打字：模型这时真实点击网页，点完把键盘焦点还回来（bridge._mouse）
        if obj is getattr(self, "entry", None) and event.type() == event.Type.KeyPress:
            from ..browser import page as _bpage
            _bpage.note_user_typing()

        if hasattr(self, 'settings_btn') and obj == self.settings_btn and self._settings_btn_icon:
            if event.type() == event.Type.Enter:
                self.settings_btn.setIcon(self._settings_btn_icon_hover)
                return False
            elif event.type() == event.Type.Leave:
                self.settings_btn.setIcon(self._settings_btn_icon)
                return False

        # img_btn hover 图标切换
        if hasattr(self, 'img_btn') and obj == self.img_btn and hasattr(self, '_img_btn_icon'):
            if event.type() == event.Type.Enter:
                self.img_btn.setIcon(self._img_btn_icon_hover)
                return False
            elif event.type() == event.Type.Leave:
                self.img_btn.setIcon(self._img_btn_icon)
                return False

        if (hasattr(self, 'plan_panel') and obj is self.plan_panel
                and event.type() in (event.Type.Show, event.Type.Hide, event.Type.Resize)):
            for delay in (0, 30):
                QTimer.singleShot(delay, self, self._refresh_responsive_layout)
            return False

        if (hasattr(self, 'file_panel') and obj is self.file_panel
                and event.type() in (event.Type.Show, event.Type.Hide, event.Type.Resize)):
            for delay in (0, 30):
                QTimer.singleShot(delay, self, self._refresh_responsive_layout)
            return False
        """Enter 发送，Shift+Enter 换行，Ctrl+V 粘贴图片"""
        if not hasattr(self, 'entry'):
            return super().eventFilter(obj, event)

        if obj == self.entry and event.type() == event.Type.Resize:
            y = self.entry.height() - 40
            self.img_btn.move(4, y)
        if obj == self.entry and event.type() == event.Type.KeyPress:
            # 斜杠命令列表开着：↑ ↓ / Tab / Enter / Esc 归它
            if self._handle_slash_keys(event):
                return True
            # @文件补全浮窗激活时，拦截导航/确认/取消键，不触发发送或换行
            if (hasattr(self, '_file_completer')
                    and self._file_completer.isVisible()):
                key = event.key()
                if key == Qt.Key_Up:
                    self._file_completer.navigate_up()
                    return True
                if key == Qt.Key_Down:
                    self._file_completer.navigate_down()
                    return True
                if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
                    self._file_completer.confirm_selection()
                    return True
                if key == Qt.Key_Escape:
                    self._file_completer.hide()
                    return True
            if event.key() == Qt.Key_Return and not event.modifiers() & Qt.ShiftModifier:
                self._on_entry_enter()
                return True
            # Ctrl+V 粘贴图片和文件；普通文本粘贴走默认处理
            if event.key() == Qt.Key_V and event.modifiers() & Qt.ControlModifier and self._paste_attachments():
                return True
        return super().eventFilter(obj, event)

    def _on_entry_enter(self):
        """输入框里按了 Enter：有东西就发（运行中是排队），空着什么都不做——停止只能点按钮或按 Esc。"""
        if self._has_input or self._pending_images:
            self._send_message()

    def _toggle_sidebar(self):
        self._sidebar_visible = not self._sidebar_visible
        self.sidebar.setVisible(self._sidebar_visible)
        if self.web_sidebar is not None:
            # 当场重排、只告诉网页一次：等下一轮的话侧栏先没了、对话区过一帧才挪过去
            self.centralWidget().layout().activate()
            self.chat_area.tell_layout()
        for delay in (0, 30, 120):
            QTimer.singleShot(delay, self, self._refresh_responsive_layout)

    def _refresh_responsive_layout(self):
        self._resize_input_container()
        # 空白页没显示（打开着会话）就不摆它：以前每次改窗口大小都把它那些推荐按钮的图标
        # 重画一遍（每个都从磁盘读 SVG），长会话里拖窗口白白多花十几毫秒（实测）
        if hasattr(self, "empty_state") and self.empty_state.isVisible():
            self._position_empty_state()
        if hasattr(self, 'scroll_bottom_btn'):
            self._position_scroll_btn()
        self._apply_task_panel_collapse()
        self._apply_file_panel_collapse()
        self._refresh_header_compactness()
        # 对话内搜索框跟着对话区走（面板收展会改对话区的位置和宽度，放在最后）
        if getattr(self, "_search_widget", None) is not None and self._search_widget.isVisible():
            self._position_search()

    # ── 自绘标题栏（ui/titlebar）──

    def nativeEvent(self, event_type, message):
        fc = getattr(self, "_frameless", None)
        if fc is not None:
            handled = fc.handle(event_type, message)
            if handled is not None:
                return handled
        return super().nativeEvent(event_type, message)

    def showEvent(self, event):
        super().showEvent(event)
        fc = getattr(self, "_frameless", None)
        if fc is not None:
            fc.apply_native_frame()
            fc.buttons.sync_state()

    def changeEvent(self, event):
        super().changeEvent(event)
        fc = getattr(self, "_frameless", None)
        if fc is not None and event.type() == event.Type.WindowStateChange:
            fc.buttons.sync_state()

    def _show_retry(self, error_msg):
        """在聊天区显示错误信息和重试按钮（MessageView）。"""
        self.chat_area.show_retry(error_msg, self._on_retry)


    def resizeEvent(self, event):
        """窗口尺寸变化时，让图片遮罩跟随"""
        super().resizeEvent(event)
        self._refresh_responsive_layout()
        ov = getattr(self, "_image_overlay", None)
        if ov is not None:
            ov.setGeometry(0, 0, self.width(), self.height())
            # 重新居中图片
            for child in ov.findChildren(QLabel):
                pm = child.pixmap()
                if pm and not pm.isNull():
                    child.setGeometry(
                        (ov.width() - pm.width()) // 2,
                        (ov.height() - pm.height()) // 2,
                        pm.width(), pm.height()
                    )

    def _open_background_panel(self):
        """用户主动打开的应用级入口，不改变当前会话或模型的工具权限。
        停靠在对话区右边的「后台」标签（原来是独立窗口）；面板只建一次，收起再开还是它。"""
        from .background_panel import BackgroundPanel
        from .file_panel import BACKGROUND_KEY
        if getattr(self, "_background_panel", None) is None:
            self._background_panel = BackgroundPanel(self._t, self.file_panel)
            self._background_panel.open_browser_fn = self._open_browser_in_panel
            self._background_panel.running_count_changed.connect(
                lambda n: self.file_panel.set_tab_badge(BACKGROUND_KEY, n))
        self.file_panel.open_widget_tab(
            BACKGROUND_KEY, "后台", self._background_panel, header="后台任务",
            hint="后台命令的运行状态与输出 · 收起面板不会停止命令",
            tooltip="后台命令（run_command 后台启动的 dev server 等）")
        self._background_panel.refresh()
        # 面板构造时已经刷过一次（那时信号还没接上）：标签上的运行数这里补一次，之后有变化才发信号
        self.file_panel.set_tab_badge(BACKGROUND_KEY, self._background_panel._last_running or 0)
        self._settle_file_panel()

    def closeEvent(self, event):
        # main.py 挂上系统托盘后会把 _hide_on_close 置 True；没挂（测试里直接建的窗口）就是普通关窗。
        # _quitting：request_quit 已确认退出，QApplication.quit() 关窗时走到这里，要真关
        if not getattr(self, "_hide_on_close", False) or getattr(self, "_quitting", False):
            # 关窗前先唤醒任何还挂着的确认 / 选择 / 方案卡——worker 在 done.wait() 上无限等，
            # 不唤醒的话 agent 线程会一直挂着
            self._cards.release_all()
            if self.web_composer is not None:
                self._cancel_queue_edit()      # 页内编辑到一半：条目放回原样，别带着「正在编辑」存下去
            super().closeEvent(event)
            return

        # 和 Codex 一样：点 × / Alt+F4 只收进托盘，对话、命令和等你确认的请求都原样留着，
        # 真正退出走托盘右键「退出」（request_quit）。托盘不可用时没处可收，关窗就是退出。
        event.ignore()
        tray = getattr(self, "_tray", None)
        if tray is not None and tray.isVisible():
            self.hide()
            self._hint_still_running(tray)
        else:
            self.request_quit()

    def request_quit(self):
        """真正退出灵犀（托盘右键「退出」）。还有对话或后台命令在跑时先问一句，
        默认按钮是「取消」，误点不会把任务杀掉。"""
        if getattr(self, "_quitting", False):
            return
        busy = self._running_work_summary()
        if busy and QuitConfirmDialog(busy, self).exec() != QDialog.Accepted:
            return
        self._quitting = True
        # 窗口在托盘里时 QApplication.quit() 不会再走 closeEvent，这里先唤醒挂着的确认请求
        self._cards.release_all()
        if self.web_composer is not None:
            self._cancel_queue_edit()
        from PySide6.QtWidgets import QApplication
        QApplication.quit()

    def _running_work_summary(self) -> str:
        """还在跑的对话和后台命令，拼成一句话（如"2 个对话、1 个后台命令还在运行"）；都没有返回空串。"""
        from .. import background as _bg
        from .. import session as _session
        chats = sum(1 for s in _session.live_sessions() if self._worker_alive(s))
        try:
            commands = sum(1 for t in _bg.list_snapshots() if t.get("running"))
        except Exception:
            commands = 0
        parts = [f"{chats} 个对话" if chats else "", f"{commands} 个后台命令" if commands else ""]
        parts = [p for p in parts if p]
        return f"{'、'.join(parts)}还在运行" if parts else ""

    def _hint_still_running(self, tray):
        """第一次收进托盘时冒个气泡说清楚：任务没停、怎么找回窗口、怎么真正退出。只提示这一次。"""
        prefs = _load_ui_prefs()
        if prefs.get("tray_hint_shown"):
            return
        prefs["tray_hint_shown"] = True
        _save_ui_prefs(prefs)
        tray.showMessage("灵犀还在后台运行",
                         "关掉窗口不会停止对话和命令。点托盘图标打开窗口，右键 → 退出才会真正关闭。")

    def keyPressEvent(self, event):
        """Esc / Ctrl+F / F3 / F12 key handler"""
        if event.key() == Qt.Key_Escape:
            if getattr(self, "_image_overlay", None) is not None:
                self._image_overlay.deleteLater()
                self._image_overlay = None
                return
            if self._search_widget is not None and self._search_widget.isVisible():
                self._close_search()
                return
            if getattr(self, "_task_panel_overlay_open", False) and not getattr(self, "_task_panel_docked", True):
                self._task_panel_overlay_open = False     # 浮层打开时，Esc 收起它
                self._apply_task_panel_collapse()
                return
            # 都没有要收的：灵犀在干活就停下（运行中写了字时发送键是排队发送，停止靠它）
            from .. import session as _session
            if _session.get_active().is_generating:
                self._force_stop_generation()
                return
        # ---- #7 Ctrl+F ----
        if event.key() == Qt.Key_F and event.modifiers() & Qt.ControlModifier:
            self._toggle_search()
            return
        if event.key() == Qt.Key_F3:
            if self._search_widget and self._search_widget.isVisible():
                text = self._search_widget._input.text()
                if event.modifiers() & Qt.ShiftModifier:
                    self._search_prev(text)
                else:
                    self._search_next(text)
                return
        # ---- F12: Debug Inspector ----
        if event.key() == Qt.Key_F12:
            self._toggle_debug_inspector()
            return
        super().keyPressEvent(event)

    def _toggle_debug_inspector(self):
        """F12：打开 / 收起右侧停靠栏的「调试」标签（原来是独立的置顶窗口，懒构造、常驻复用）。"""
        from .file_panel import DEBUG_KEY
        if self.file_panel.is_tab_current(DEBUG_KEY):
            self.file_panel.close_file(DEBUG_KEY)
            return
        insp = getattr(self, "_debug_inspector", None)
        if insp is None:
            from .debug_inspector import DebugInspector
            insp = DebugInspector(self.file_panel)
            self._debug_inspector = insp
        self.file_panel.open_widget_tab(
            DEBUG_KEY, "调试", insp, header="调试",
            hint="每次模型调用的请求、响应和用量 · F12 收起", tooltip="F12")
        self._settle_file_panel()


    # ---- #7 Ctrl+F in-chat search ----


    def _on_retry(self):
        ChatControl.on_retry(control_of(self))

    def _show_toast(self, text, duration=1500):
        """Brief toast notification that auto-disappears"""
        from PySide6.QtWidgets import QLabel
        from PySide6.QtCore import QTimer
        if hasattr(self, '_toast_label') and self._toast_label is not None:
            try:
                self._toast_label.deleteLater()
            except Exception:
                pass

        toast = QLabel(self)
        # 界面不显示 emoji：无论提示来自界面还是后端，一律去掉后按纯文本显示
        toast.setTextFormat(Qt.PlainText)
        toast.setText(strip_emoji(text))
        toast.setStyleSheet(
            f"QLabel {{ background: {self._t('toast_bg')}; color: {self._t('toast_text')}; "
            f"padding: 8px 18px; border: 1px solid {self._t('toast_border')}; border-radius: 10px; "
            f"font-size: 12px; }}"
        )
        toast.setAlignment(Qt.AlignCenter)
        toast.adjustSize()
        # 浮在输入框上方、对着对话栏居中；不压在输入框和发送按钮上
        frame = getattr(self, "input_container", None)
        if self.web_composer is not None and self.chat_area.isVisible():
            area = self.chat_area
            corner = area.mapTo(self, QPoint(0, area.height() - area.bottom_inset))
            x = corner.x() + (area.width() - toast.width()) // 2
            y = corner.y() - toast.height() - 4          # 输入区上边自带 8 的留白，和 Qt 版离输入框一样远
        elif frame is not None and frame.isVisible():
            top_left = frame.mapTo(self, QPoint(0, 0))
            x = top_left.x() + (frame.width() - toast.width()) // 2
            y = top_left.y() - toast.height() - 12
        else:
            x = (self.width() - toast.width()) // 2
            y = self.height() - 80
        toast.move(max(8, x), max(8, y))
        toast.show()
        toast.raise_()
        self._toast_label = toast
        QTimer.singleShot(duration, self, lambda: self._dismiss_toast(toast))

    def _dismiss_toast(self, toast):
        try:
            if toast:
                toast.deleteLater()
        except Exception:
            pass
