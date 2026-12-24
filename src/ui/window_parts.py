"""主窗口上和画法无关的那些：构造时的状态、worker 推来的事接到哪、听网页说什么、开后台 / 调试标签、还有什么在跑。

Qt 的窗口（chat_window.ChatUI）和外壳里的窗口（shell/app.py 的 ShellApp）都混进这一份；别的 mixin 也一样，画 Qt 控件的方法
只有 ChatUI 走得到（各文件里 `if not PLAIN` 那一段是它们要的）。
"""
from .. import state
from ..control import ChatControl
from ..control.leaving import running_work
from ..loop import Timer
from .control_host import control_of
from .prefs import _load_ui_prefs
from .signal_bridge import SignalBridge


class WindowPartsMixin:
    def _start_parts(self):
        """构造时，画任何东西之前。"""
        # 注意：self.is_generating 已迁移至 session.is_generating
        # 构造时仍初始化一份作为 fallback（不应在正常流程中使用）
        self.is_generating = False
        self._has_input = False
        self._sidebar_visible = True
        self._pending_images = []  # [(file_path, base64_data), ...]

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
        self._msg_buffers = {}             # msg_idx -> AI message plain text
        # 当前消息流里已经画过结果卡的 run_id（同一轮只画一张，重复信号不重复追加）
        self._rendered_result_run_id = ""
        # 命令 / 编辑白名单已迁移到 session.Session（会话级，见 control/cards.py）：用户"允许
        # 并记住"只影响发起确认的那个会话，不再作为 ChatUI 全局属性跨会话共享/泄漏。

    def _parts_ready(self):
        """该有的都建好了。"""
        # 启动时的会话用上次选的模式（跳过权限确认从不记成默认，见 _choose_mode）
        from .. import permission_modes as _pm
        from .. import session as _session
        _pm.apply(_session.get_active(), _pm.default_for_new_session(
            _load_ui_prefs().get("permission_mode"), "manual"))
        self._refresh_mode_btn()
        self._refresh_session_list()
        self._restore_role_card_ui()
        self._show_empty_state()
        Timer.singleShot(300, self, self._show_current_model_config_warning)
        # 启动后空闲时预热知识库（加载向量库 + 读一次状态，首次约 1.8s）：第一次切到知识库就不卡
        Timer.singleShot(2500, self, self._prewarm_kb_status)
        # 改设置 / 手改 config.json 当场生效，不用重启（config_watch.py → config_apply.py）
        self._install_config_watcher()

    def _listen_to_page(self, view):
        view.content_lost.connect(self._redraw_chat_live)      # 渲染进程崩了：重画当前会话
        view.toast_requested.connect(self._show_toast)
        view.suggestion_picked.connect(self._use_suggestion)
        view.settings_requested.connect(self._open_settings_menu)
        return view

    def _wire_chat_area(self):
        """消息区里点了什么，交给谁。"""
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

    def _escape(self) -> bool:
        """按了 Esc，窗口里没有别的要收的：先收起盖着对话区的任务面板；也没有的话，灵犀在干活就停下（运行中写了字时
        发送键是排队发送，停止靠它）。做了什么返回 True。"""
        if self._close_task_overlay():
            return True
        from .. import session as _session
        if _session.get_active().is_generating:
            self._force_stop_generation()
            return True
        return False

    def _stream_meta(self):
        from .. import permission_modes as _pm
        from .. import session as _session
        return {"mode": _pm.label(_pm.current(_session.get_active()))}

    def _on_entry_enter(self):
        """输入框里按了 Enter：有东西就发（运行中是排队），空着什么都不做——停止只能点按钮或按 Esc。"""
        if self._has_input or self._pending_images:
            self._send_message()

    def _show_retry(self, error_msg):
        """在聊天区显示错误信息和重试按钮（MessageView）。"""
        self.chat_area.show_retry(error_msg, self._on_retry)

    def _open_background_panel(self):
        """用户主动打开的应用级入口，不改变当前会话或模型的工具权限。
        停靠在对话区右边的「后台」标签（原来是独立窗口）；面板只建一次，收起再开还是它。"""
        from .file_panel import BACKGROUND_KEY
        if getattr(self, "_background_panel", None) is None:
            if self.web_composer is not None:
                from .web_background import WebBackground
                self._background_panel = WebBackground(self.web_panels)
            else:
                from .background_panel import BackgroundPanel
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

    def _running_work_summary(self) -> str:
        """还在跑的对话和后台命令，拼成一句话（如"2 个对话、1 个后台命令还在运行"）；都没有返回空串。"""
        from .. import background as _bg
        from .. import session as _session
        chats = sum(1 for s in _session.live_sessions() if self._worker_alive(s))
        try:
            commands = sum(1 for t in _bg.list_snapshots() if t.get("running"))
        except Exception:
            commands = 0
        return running_work(chats, commands)

    def _toggle_debug_inspector(self):
        """F12：打开 / 收起右侧停靠栏的「调试」标签（原来是独立的置顶窗口，懒构造、常驻复用）。"""
        from .file_panel import DEBUG_KEY
        if self.file_panel.is_tab_current(DEBUG_KEY):
            self.file_panel.close_file(DEBUG_KEY)
            return
        insp = getattr(self, "_debug_inspector", None)
        if insp is None:
            if self.web_panels is not None:
                from .web_debug import WebDebug
                insp = WebDebug(self.web_panels)
            else:
                from .debug_inspector import DebugInspector
                insp = DebugInspector(self.file_panel)
            self._debug_inspector = insp
        self.file_panel.open_widget_tab(
            DEBUG_KEY, "调试", insp, header="调试",
            hint="每次模型调用的请求、响应和用量 · F12 收起", tooltip="F12")
        self._settle_file_panel()

    def _on_retry(self):
        ChatControl.on_retry(control_of(self))
