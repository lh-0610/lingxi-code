"""输入区：输入框和它所在的栏、底栏（项目指示、Token 显示位置）、发送键状态、「+」菜单。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""
from ..loop import PLAIN

if not PLAIN:                # 下面摆控件的那些要的；外壳里的窗口（shell/app.py）用同一个类，输入框画在网页里
    from PySide6.QtCore import Qt, QSize, QTimer, QPoint
    from PySide6.QtGui import (
        QFont,
    )
    from PySide6.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout,
        QPushButton, QLabel, QSizePolicy, QMenu,
    )

    from .fonts import BODY, ui_font
    from .queue_panel import QueuePanel
    from .widgets import (
        DragDropTextEdit, FileCompleter,
    )


class InputAreaMixin:
    # ── 输入区 ──

    web_composer = None      # 网页版输入区（web_composer.WebComposer）；None 就是下面这套 Qt 控件

    def _build_input_area(self, parent_layout):
        self._watch_active_session()
        if hasattr(self.chat_area, "composer"):
            self._build_web_input_area(parent_layout)
            return
        wrapper = QWidget()
        wrapper_layout = QVBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(48, 8, 48, 12)
        self.input_wrapper = wrapper
        self.input_wrapper_layout = wrapper_layout

        # B09b：输入队列面板（本会话待发列表；空队列隐藏）。只画不判，处置在 ChatUI。
        self.queue_panel = QueuePanel(self._t)
        self.queue_panel.edit_requested.connect(self._on_queue_edit_requested)
        self.queue_panel.delete_requested.connect(self._on_queue_delete_requested)
        self.queue_panel.process_now_requested.connect(self._on_queue_process_now_requested)
        self.queue_panel.retry_requested.connect(self._on_queue_retry_requested)
        self.queue_panel.discard_requested.connect(self._on_queue_discard_requested)
        self.queue_panel.resume_requested.connect(self._on_queue_resume_requested)
        wrapper_layout.addWidget(self.queue_panel)
        self._build_cards(wrapper_layout)

        # 输入框外框（设计稿 A5）：上面一排待发送的图片 chip，中间输入，底下一行 + 和发送
        container = QWidget()
        container.setObjectName("inputContainer")
        self.input_container = container
        container.setFixedWidth(920)
        container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(12, 10, 10, 8)
        container_layout.setSpacing(6)

        # 引用卡（设计稿「消息区：引用」）：一段一张，在文字上方
        container_layout.addWidget(self._build_quote_area())

        # 待发送的图片：一排小 chip（缩略图 + 名字 + 移除），悬停看大图
        self.image_preview_area = QWidget()
        self.image_preview_area.setVisible(False)
        self.image_preview_layout = QHBoxLayout(self.image_preview_area)
        self.image_preview_layout.setContentsMargins(0, 0, 0, 0)
        self.image_preview_layout.setSpacing(6)
        self.image_preview_layout.addStretch()
        container_layout.addWidget(self.image_preview_area)

        self.entry = DragDropTextEdit()
        self.entry.setObjectName("inputEdit")
        self.entry.setPlaceholderText("向灵犀提问…  Enter 发送，Shift+Enter 换行，@ 引用文件，可拖入或粘贴图片")
        entry_font = ui_font(BODY)
        entry_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        entry_font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self.entry.setFont(entry_font)
        # 高度由 _on_input_change 按内容定（setFixedHeight）：QTextEdit 默认的 sizeHint 很高，
        # 交给布局的话空输入框也会撑到最大
        self.entry.setFixedHeight(self._ENTRY_MIN_H)
        self.entry.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.entry.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.entry.textChanged.connect(self._on_input_change)
        container_layout.addWidget(self.entry)

        # 底下一行：左边 +（上传图片 / 导入项目），右边发送 / 停止
        self._composer_bottom = QHBoxLayout()
        self._composer_bottom.setContentsMargins(0, 0, 0, 0)
        self._composer_bottom.setSpacing(4)
        # 变量名仍叫 img_btn：eventFilter 里的悬停换图标按这个名字找
        self.img_btn = QPushButton()
        self.img_btn.setToolTip("上传图片 / 导入项目")
        self.img_btn.setAccessibleName("上传图片或导入项目")
        self.img_btn.setCursor(Qt.PointingHandCursor)
        self.img_btn.setFixedSize(32, 32)
        self._style_img_btn()
        self.img_btn.clicked.connect(self._show_plus_menu)
        self._composer_bottom.addWidget(self.img_btn)
        self._composer_bottom.addStretch(1)
        container_layout.addLayout(self._composer_bottom)

        # img_btn 创建完成后再装事件过滤器，避免 eventFilter 提前触发时引用未定义属性
        self.entry.installEventFilter(self)
        self.img_btn.installEventFilter(self)

        # @文件名补全器
        self._file_completer = FileCompleter(self)
        self._file_completer.item_selected.connect(self._on_file_completer_selected)
        self._file_completer.lister = self._list_project_dir  # 逐层浏览：列单层目录的回调
        self._file_completer.reposition = self._position_completer  # 高度变后重定位（底部贴输入框）
        self._file_completer_files = None  # 缓存的文件列表
        self._file_completer_cache_key = None  # 缓存对应的项目路径
        self._apply_completer_theme()  # 初始就给 delegate 设好 text_color/sel_bg，否则选中项白字看不清
        self._build_slash_menu()       # 输入框开头打 / 弹的命令列表（slash_menu.py）
        self._file_completer.hide()    # 必须显式隐藏：它是主窗口子控件，不 hide 的话窗口一 show
                                       # 就会空着冒出来（停在 0,0，缩放窗口时被 _resize_input_container 重定位到输入框上方）

        # 发送按钮
        self.send_btn = QPushButton()
        self.send_btn.setIcon(self._icon_arrow)
        self.send_btn.setIconSize(QSize(16, 16))
        self.send_btn.setObjectName("sendBtn")
        self.send_btn.setCursor(Qt.PointingHandCursor)
        self.send_btn.setAccessibleName("发送")
        # 不接键盘焦点：点过它以后焦点会一直停在上面，生成中它是停止键，
        # 之后在窗口里按一下空格（比如想翻页）就把正在跑的任务停了
        self.send_btn.setFocusPolicy(Qt.NoFocus)
        self.send_btn.clicked.connect(self._on_send_click)
        # 模型按钮（模型名 · 思考强度）：原顶栏的模型下拉 + 「思考」开关合并到这里，
        # 在模式按钮左边，点开菜单向上弹（见 _show_model_menu）
        self.model_btn = QPushButton()
        self.model_btn.setObjectName("modelBtn")
        self.model_btn.setCursor(Qt.PointingHandCursor)
        self.model_btn.setFocusPolicy(Qt.NoFocus)    # 和发送键 / 模式键一样，不留键盘焦点
        self.model_btn.setFixedHeight(32)
        self.model_btn.clicked.connect(self._show_model_menu)
        self._composer_bottom.addWidget(self.model_btn)
        self._refresh_model_btn()
        # 模式按钮（五种权限模式，原来顶栏的「计划 / 执行」）：在发送键左边，点开菜单向上弹
        self.mode_btn = QPushButton()
        self.mode_btn.setObjectName("modeBtn")
        self.mode_btn.setCursor(Qt.PointingHandCursor)
        self.mode_btn.setFocusPolicy(Qt.NoFocus)     # 和发送键一样，不留键盘焦点
        self.mode_btn.setFixedHeight(32)
        self.mode_btn.clicked.connect(self._show_mode_menu)
        self._composer_bottom.addWidget(self.mode_btn)
        self._refresh_mode_btn()
        self._composer_bottom.addWidget(self.send_btn)
        # 初始化样式
        self._update_btn_state("disabled")

        wrapper_layout.addWidget(container, 0, Qt.AlignHCenter)
        parent_layout.addWidget(wrapper)
        QTimer.singleShot(0, self, self._resize_input_container)

    def _build_web_input_area(self, parent_layout):
        """网页版：输入框和等用户点的卡都在消息区那一页里（web_composer.py、web_cards.py）。这里只在网页下面
        留一块空的：页面画不了的时候放备用的 Qt 卡（_use_spare_cards），左右和消息对齐。"""
        wrapper = QWidget()
        self.input_wrapper = wrapper
        self.input_wrapper_layout = QVBoxLayout(wrapper)
        self.input_wrapper_layout.setSpacing(5)
        parent_layout.addWidget(wrapper)
        self._start_web_composer()
        QTimer.singleShot(0, self, self._resize_input_container)

    def _start_web_composer(self):
        """输入框、排队面板、等用户点的卡都在消息区那一页里。"""
        from .web_composer import WebComposer
        self._pending_quotes = []
        self._init_slash_commands()
        self.web_composer = WebComposer(self.chat_area, self)
        self.chat_area.page_lost.connect(self.web_composer.cards.give_up)
        self.entry = self.web_composer.entry
        self.queue_panel = self.web_composer.queue_panel
        self.entry.textChanged.connect(self._check_input_state)
        self._update_btn_state("disabled")
        self.web_composer.set_plus(True, "上传图片 / 导入项目")
        self._refresh_model_btn()
        self._refresh_mode_btn()

    def _build_cards(self, wrapper_layout):
        """等用户点的几张卡（确认命令 / 确认改文件 / 选择 / 方案 / 信任钩子），都默认隐藏。"""
        # 命令确认条（默认隐藏；AI 想 run_command 时由 _on_confirm_request 显示）
        self._build_command_confirm_bar()
        wrapper_layout.addWidget(self.command_confirm_bar, 0, Qt.AlignHCenter)

        # edit_file diff 预览卡（默认隐藏；AI 想改文件时由 _on_edit_confirm_request 显示）
        self._build_edit_confirm_bar()
        wrapper_layout.addWidget(self.edit_confirm_bar, 0, Qt.AlignHCenter)

        # ask_user 选择卡（默认隐藏；模型要你拍板时由 _on_ask_user_request 显示）
        self._build_ask_user_bar()
        wrapper_layout.addWidget(self.ask_user_bar, 0, Qt.AlignHCenter)

        # 「方案好了」卡（默认隐藏；Plan 模式下模型 propose_plan 时由 _on_plan_request 显示）
        self._build_plan_bar()
        wrapper_layout.addWidget(self.plan_bar, 0, Qt.AlignHCenter)
        # 「项目带了钩子，要运行吗？」卡（默认隐藏；第一次要跑没信任过的项目钩子时由 _on_hooks_trust_request 显示）
        self._build_hook_trust_bar()
        wrapper_layout.addWidget(self.hook_trust_bar, 0, Qt.AlignHCenter)
        # 确认卡出现 / 收起：浏览器放大着的话面板顶上跟着提示（显示和收起的入口有好几处，在这里统一听）
        self.command_confirm_bar.installEventFilter(self)
        self.edit_confirm_bar.installEventFilter(self)

    # 输入框高度：至少两行，最多约七行，再多就在框里滚动
    _ENTRY_MIN_H = 48
    _ENTRY_MAX_H = 160

    def _resize_input_container(self):
        """输入框（连同上面的队列、确认条和下面的底栏）和消息栏对齐：同一条居中的栏，
        左边让出线槽，跟消息正文的左边齐。"""
        if (not hasattr(self, "input_container") and self.web_composer is None) or not hasattr(self, "chat_area"):
            return
        from .mv_base import COLUMN_MAX, GUTTER
        vp = self.chat_area.viewport()
        viewport_width = vp.width()
        side = max(24, (viewport_width - COLUMN_MAX) // 2)        # 与 MessageView.resizeEvent 同一算法
        # 网页版多窄都留着线槽，消息和输入框都从它右边开始
        col_left = side + (GUTTER if viewport_width >= 520 or self.web_composer is not None else 0)
        # 消息正文的左右边换算到输入区自己的坐标：视口比输入区窄（滚动条等），按视口宽度
        # 直接当边距会让队列和输入框对不齐
        wrapper = getattr(self, "input_wrapper", None)
        if wrapper is not None:
            # mapTo 只能映射到祖先控件：两边都换算到主窗口坐标再相减
            origin = wrapper.mapTo(self, QPoint(0, 0)).x()
            left = vp.mapTo(self, QPoint(col_left, 0)).x() - origin
            right = wrapper.width() - (vp.mapTo(self, QPoint(viewport_width - side, 0)).x() - origin)
            width = max(260, wrapper.width() - left - right)
        else:
            left, right, width = col_left, side, max(260, viewport_width - col_left - side)
        if hasattr(self, "input_wrapper_layout"):
            # 网页版：输入框下面的 6 有 3 留在网页里（composer.css 说了为什么），这里只补另一半
            top, bottom = (8, 6) if self.web_composer is None else (0, 3)
            self.input_wrapper_layout.setContentsMargins(left, top, right, bottom)
        if hasattr(self, "footer_layout"):
            self.footer_layout.setContentsMargins(left, 0, right, 6)
        if self.web_composer is None:
            self.input_container.setFixedWidth(width)
        if hasattr(self, "command_confirm_bar"):
            self.command_confirm_bar.setFixedWidth(width)
        if hasattr(self, "edit_confirm_bar"):
            self.edit_confirm_bar.setFixedWidth(width)
        if hasattr(self, "ask_user_bar"):
            self.ask_user_bar.setFixedWidth(width)
        if hasattr(self, "plan_bar"):
            self.plan_bar.setFixedWidth(width)
        if hasattr(self, "hook_trust_bar"):
            self.hook_trust_bar.setFixedWidth(width)
        # 输入框宽度变了：补全浮窗若开着，等布局刷完（singleShot 0）再按 input_container
        # 的新尺寸/位置重对齐——立即调会拿到布局未稳定的旧几何，导致位置偏
        if hasattr(self, "_file_completer") and self._file_completer.isVisible():
            from PySide6.QtCore import QTimer as _QTimer
            _QTimer.singleShot(0, self, self._position_completer)


    def _refresh_project_indicator(self):
        """根据当前项目刷新底栏项目按钮的文本、图标、tooltip。
        在以下时机调用：__init__、_switch_project、_remove_current_project、_apply_theme、
        切换隔离模式。project_btn 现在位于底栏状态条左侧（见 _build_footer）。
        """
        if not hasattr(self, "project_btn"):
            return
        from .. import projects as _projects
        from .. import session as _sess
        from .. import config
        current = _projects.get_current()
        # 会话级隔离状态
        active = _sess.get_active()
        is_isolated = bool(getattr(active, "worktree", None))
        # 知识库工作区：底栏改显"当前知识库：目录名"，与代码项目彻底解耦（隔离按钮隐藏）
        if getattr(active, "session_kind", "code") == "rag":
            kb = config.RAG_KB_DIR
            if kb:
                import os as _os
                name = _os.path.basename(kb.rstrip("/\\")) or kb
                self.project_btn.setText(f"当前知识库：{name}")
                self.project_btn.setToolTip(f"知识库目录：{kb}")
            else:
                self.project_btn.setText("当前知识库：未配置")
                self.project_btn.setToolTip("知识库模式：请在左侧「选择目录」并重建索引")
            self._style_project_indicator()
            if self.web_header is not None:
                self.web_header.refresh()
            if hasattr(self, "isolation_btn"):
                self.isolation_btn.setVisible(False)
            return
        if current:
            display = self._abbreviate_path(current, max_chars=60)
            if is_isolated:
                self.project_btn.setText(f"当前项目 {display}")
                self.project_btn.setToolTip(
                    f"隔离模式 · worktree: {active.worktree}\n"
                    f"项目：{current}\n（点击切换 / 添加 / 移除项目）"
                )
            else:
                self.project_btn.setText(f"当前项目 {display}")
                self.project_btn.setToolTip(f"当前项目：{current}\n（点击切换 / 添加 / 移除项目）")
        else:
            self.project_btn.setText("无项目 · 全局工作区")
            self.project_btn.setToolTip("当前不在任何项目中\n（点击选择 / 添加项目）")
        self._style_project_indicator()
        if self.web_header is not None:
            self.web_header.refresh()
        # 隔离按钮可见性跟随"有无项目"(隔离=git worktree,必须有项目)。本方法在 __init__、
        # 切项目、切隔离时都会调,所以启动恢复了默认项目时这里就让隔离按钮出现——修"启动有
        # 默认项目却没有隔离按钮,要切一次会话才冒出来"。
        if hasattr(self, "isolation_btn"):
            self.isolation_btn.setVisible(bool(current))
            if current:
                self._style_isolation_btn()

    def _style_project_indicator(self):
        """底栏项目/知识库指示按钮的内联样式（用 footer 颜色 token，跟随主题）。"""
        self.project_btn.setStyleSheet(
            f"QPushButton#projectIndicatorBtn {{"
            f"  background: transparent; border: 1px solid transparent; border-radius: 8px;"
            f"  color: {self._t('text_dim')}; font-size: 12px; padding: 3px 10px;"
            f"  text-align: left;"
            f"}}"
            f"QPushButton#projectIndicatorBtn:hover {{"
            f"  background: {self._t('history_hover_bg')};"
            f"  color: {self._t('text')};"
            f"  border-color: {self._t('sidebar_border')};"
            f"}}"
        )

    @staticmethod
    def _abbreviate_path(path, max_chars=60):
        """路径太长时做中部省略，让"盘符 + 项目名"两头都看得见。"""
        if not path or len(path) <= max_chars:
            return path
        keep_head = max_chars // 2 - 2
        keep_tail = max_chars - keep_head - 3
        return f"{path[:keep_head]}...{path[-keep_tail:]}"

    def _build_footer(self, parent_layout):
        """底栏状态条：左=当前项目（可点切换），右=Token 占用。"""
        from PySide6.QtWidgets import QHBoxLayout, QWidget as _W
        footer_widget = _W()
        if self.web_composer is not None:
            footer_widget.setObjectName("chatFooter")        # 浮在网页上面：自己垫底色，字才和原来一样锐
        footer_widget.setFixedHeight(28)
        footer_layout = QHBoxLayout(footer_widget)
        footer_layout.setContentsMargins(18, 0, 18, 6)   # 左右由 _resize_input_container 对齐消息栏
        footer_layout.setSpacing(0)
        self.footer_layout = footer_layout

        # 左：当前项目按钮（点击弹项目切换菜单，与侧栏菜单一致）。
        # 用 QPushButton 是因为它天然支持 hover / cursor / clicked，比 QLabel 干净。
        self.project_btn = QPushButton()
        self.project_btn.setObjectName("projectIndicatorBtn")
        self.project_btn.setCursor(Qt.PointingHandCursor)
        self.project_btn.clicked.connect(self._show_project_menu)
        footer_layout.addWidget(self.project_btn, 0, Qt.AlignVCenter | Qt.AlignLeft)

        footer_layout.addStretch(1)

        # 右：Token 占用
        self.token_usage_label = QLabel("")
        self.token_usage_label.setObjectName("tokenUsageLabel")
        self.token_usage_label.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        footer_layout.addWidget(self.token_usage_label, 0, Qt.AlignVCenter | Qt.AlignRight)

        parent_layout.addWidget(footer_widget)
        self._refresh_project_indicator()
        return footer_widget

    def _on_input_change(self):
        self._check_input_state()

        # 自动调整高度：两行起，最多 _ENTRY_MAX_H，再多在框里滚动
        doc_height = self.entry.document().size().height() + 4
        self.entry.setFixedHeight(int(min(max(doc_height, self._ENTRY_MIN_H), self._ENTRY_MAX_H)))

        # @文件补全触发
        self._check_at_mention()
        # 开头打 / ：命令列表
        self._check_slash_command()

    def _update_btn_state(self, state):
        # 运行中只有一个按钮（同主流做法）：输入框空着是停止；写了字就是发送箭头，点了排队，
        # 这一轮做完接着发（同回车）。想停：把字删掉，或按 Esc
        running = state == "stop"
        if running and self._has_input:
            state = "queue"
        tip = {"stop": "停止（Esc）", "queue": "排队发送：这一轮做完接着发"}.get(state, "发送")
        if self.web_composer is not None:
            self.web_composer.set_send_button(state, tip)
        else:
            self.send_btn.setProperty("state", state)
            self.send_btn.setIcon(self._icon_pause if state == "stop" else self._icon_arrow)
            self.send_btn.setToolTip(tip)
            self.send_btn.setIconSize(QSize(16, 16))
            # 强制刷新样式
            self.send_btn.style().unpolish(self.send_btn)
            self.send_btn.style().polish(self.send_btn)
        # 发送键跟着当前会话的运行状态走；任务面板里进行中的圆环同步转 / 停
        if hasattr(self, "plan_panel"):
            self.plan_panel.set_running(running)

    def _plus_menu(self):
        from .model_menu import MenuContent, MenuRow
        return MenuContent(rows=[
            MenuRow("上传图片", "PNG、JPG 都行，也可以直接 Ctrl+V 粘贴", self._pick_image, icon="image_lucide.svg"),
            MenuRow("导入项目", "把一个文件夹加为项目，会话按项目分组", self._add_project, icon="folder_open_lucide.svg"),
        ])

    def _show_plus_menu(self):
        """点 + 按钮：弹菜单选「上传图片 / 导入项目」。"""
        from .. import session as _session
        if _session.get_active().is_generating:
            return
        from .widgets import DescribedMenuItem
        menu = QMenu(self)
        menu.setObjectName("plusMenu")
        for row in self._plus_menu().rows:
            DescribedMenuItem.add_to(menu, self._svg_icon(row.icon, self._t("mv_text_sec")), row.title, row.desc, row.run,
                                     text=self._t("mv_text"), sub=self._t("mv_text_sec"),
                                     hover=self._t("mv_header_bg"))
        menu.setStyleSheet(
            f"QMenu#plusMenu {{ background: {self._t('mv_card_bg')}; border: 1px solid {self._t('mv_chip_border')}; "
            f"border-radius: 10px; padding: 4px; }}")
        # 菜单从按钮正上方弹出，左边和按钮对齐，不挡输入框
        anchor = self.img_btn.mapToGlobal(QPoint(0, 0))
        menu.exec(anchor - QPoint(0, menu.sizeHint().height() + 6))
        menu.deleteLater()   # 每次点 + 都新建一个菜单，用完删掉，不留在窗口上

    def _check_input_state(self):
        """文本或图片有任一存在即可发送"""
        text = self.entry.toPlainText().strip()
        has_input = bool(text) or bool(self._pending_images) or bool(self._pending_quotes)
        if has_input != self._has_input:
            self._has_input = has_input
            self._sync_send_btn()

    def _sync_send_btn(self):
        """输入框有没有字变了：发送键跟着换（运行中在停止 / 排队发送之间换，见 _update_btn_state）。"""
        from .. import session as _session
        if _session.get_active().is_generating:
            self._update_btn_state("stop")
        else:
            self._update_btn_state("enabled" if self._has_input else "disabled")
