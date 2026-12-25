"""输入区：输入框、底栏写什么（项目指示）、发送键状态、「+」菜单。

窗口（shell/app.py 的 ShellApp）的 mixin；方法里的 self 就是窗口。
"""


class InputAreaMixin:
    # ── 输入区 ──

    web_composer = None      # 输入区（web_composer.WebComposer），窗口建的时候装上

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

        # 输入框宽度变了：补全浮窗若开着，等布局刷完（singleShot 0）再按 input_container
        # 的新尺寸/位置重对齐——立即调会拿到布局未稳定的旧几何，导致位置偏

    def _refresh_project_indicator(self):
        """根据当前项目刷新底栏项目按钮的文本、图标、tooltip。
        在以下时机调用：建窗口、_switch_project、_remove_current_project、切换隔离模式。
        """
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
            self.web_header.refresh()
            return
        if current:
            display = self._abbreviate_path(current, max_chars=60)
            # 附加目录：+几个；悬停看是哪几个。隔离模式下不算在内，就不写
            extra = _sess.extra_roots(active) if active.project in (current, _sess._UNSET) else []
            if extra:
                display += f"　+{len(extra)}"
            also = "".join(f"\n附加目录：{root}" for root in extra)
            if is_isolated:
                self.project_btn.setText(f"当前项目 {display}")
                self.project_btn.setToolTip(
                    f"隔离模式 · worktree: {active.worktree}\n"
                    f"项目：{current}\n（点击切换 / 添加 / 移除项目）"
                )
            else:
                self.project_btn.setText(f"当前项目 {display}")
                self.project_btn.setToolTip(f"当前项目：{current}{also}\n（点击切换 / 添加 / 移除项目）")
        else:
            self.project_btn.setText("无项目 · 全局工作区")
            self.project_btn.setToolTip("当前不在任何项目中\n（点击选择 / 添加项目）")
        self.web_header.refresh()
        # 隔离按钮可见性跟随"有无项目"(隔离=git worktree,必须有项目)。本方法在 __init__、
        # 切项目、切隔离时都会调,所以启动恢复了默认项目时这里就让隔离按钮出现——修"启动有
        # 默认项目却没有隔离按钮,要切一次会话才冒出来"。

    @staticmethod
    def _abbreviate_path(path, max_chars=60):
        """路径太长时做中部省略，让"盘符 + 项目名"两头都看得见。"""
        if not path or len(path) <= max_chars:
            return path
        keep_head = max_chars // 2 - 2
        keep_tail = max_chars - keep_head - 3
        return f"{path[:keep_head]}...{path[-keep_tail:]}"

    def _update_btn_state(self, state):
        # 运行中只有一个按钮（同主流做法）：输入框空着是停止；写了字就是发送箭头，点了排队，
        # 这一轮做完接着发（同回车）。想停：把字删掉，或按 Esc
        running = state == "stop"
        if running and self._has_input:
            state = "queue"
        tip = {"stop": "停止（Esc）", "queue": "排队发送：这一轮做完接着发"}.get(state, "发送")
        self.web_composer.set_send_button(state, tip)
        # 发送键跟着当前会话的运行状态走；任务面板里进行中的圆环同步转 / 停
        if hasattr(self, "plan_panel"):
            self.plan_panel.set_running(running)

    def _plus_menu(self):
        from .model_menu import MenuContent, MenuRow
        return MenuContent(rows=[
            MenuRow("上传图片", "PNG、JPG 都行，也可以直接 Ctrl+V 粘贴", self._pick_image, icon="image_lucide.svg"),
            MenuRow("导入项目", "把一个文件夹加为项目，会话按项目分组", self._add_project, icon="folder_open_lucide.svg"),
        ])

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
