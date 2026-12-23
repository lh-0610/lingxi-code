"""对话区右边的任务面板和文件面板：停靠还是浮层、宽度怎么分、浏览器放大与还原，
以及点链接（回复正文、右键菜单）后在哪个面板打开。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""

from PySide6.QtWidgets import (
    QSizePolicy,
)
from PySide6.QtCore import QPoint

from .prefs import _load_ui_prefs, _save_ui_prefs


class SidePanelsMixin:
    # 面板停靠后，对话栏（含顶栏）至少要留这么宽，否则改成浮层——顶栏最窄一档约 590
    _TASK_PANEL_MIN_CHAT = 592
    # 文件面板停靠时对话区也至少留这么宽（再窄顶栏按钮会叠在一起）；放不下时任务面板先让成浮层，
    # 还放不下就把文件面板藏起来（标签页留着）
    _FILE_PANEL_MIN_CHAT = _TASK_PANEL_MIN_CHAT

    def _build_plan_panel(self):
        # 最右侧的一栏（B05 三段式 + 验证证据），由 _build_ui 放进主布局
        from .task_panel import TaskPanel
        self.plan_panel = TaskPanel(None, theme_lookup=self._t)
        prefs = _load_ui_prefs()
        # 用户的开关：默认打开，选择记在界面偏好里（沿用 task_panel_collapsed 这个键）
        self._task_panel_open = not bool(prefs.get("task_panel_collapsed", False))
        self._task_panel_overlay_open = False     # 窗口放不下时临时打开的浮层，不改偏好
        # 收到一份新计划（步骤标题变了）时临时打开停靠的面板，同样不改偏好：用户收起面板后
        # 新计划要能自己出来，但同一份计划的推进（勾步骤、换下一步）不再弹。用户亲手关掉
        # 这份计划即作废，直到下一份新计划。
        self._task_panel_plan_open = False
        self._plan_step_titles = ()               # 上一份计划（渲染过的）的步骤标题快照
        try:
            width = int(prefs.get("task_panel_width", TaskPanel.DEFAULT_WIDTH))
        except (TypeError, ValueError):
            width = TaskPanel.DEFAULT_WIDTH
        self.plan_panel.setFixedWidth(max(TaskPanel.MIN_WIDTH, min(TaskPanel.MAX_WIDTH, width)))
        self.plan_panel.max_width_fn = self._task_panel_max_width
        self.plan_panel.width_changed.connect(self._on_task_panel_width_changed)
        self.plan_panel.step_clicked.connect(self._on_task_panel_step_clicked)
        self.plan_panel.file_clicked.connect(self._on_task_panel_file_clicked)
        self.plan_panel.files_provider = self._task_panel_files
        # 面板出现 / 消失 / 变宽会改变对话栏宽度：输入框宽度和顶栏折叠档位要跟着重算
        self.plan_panel.installEventFilter(self)
        self.plan_panel.on_undo_request = self._on_undo_task_switch
        # 兼容旧属性别名
        self.plan_title_icon = self.plan_panel.plan_title_icon
        self.plan_title = self.plan_panel.plan_title
        self.plan_count = self.plan_panel.plan_count
        self.plan_progress = self.plan_panel.plan_progress
        self.plan_scroll = self.plan_panel.plan_scroll
        self.plan_body = self.plan_panel.plan_body
        self._plan_items = self.plan_panel._plan_items
        self._plan_spinner_timer = self.plan_panel._plan_spinner_timer

    def _style_plan_panel(self):
        if hasattr(self, "plan_panel"):
            self.plan_panel.apply_theme()

    def _sidebar_shown_width(self):
        side = getattr(self, "sidebar", None)
        return side.width() if side is not None and getattr(self, "_sidebar_visible", True) else 0

    def _task_panel_narrow(self):
        """停靠进来的话，对话栏剩下的宽度不够：这时面板只能以浮层打开。

        文件面板开着标签页时先给它留出最窄一档——用户正在看文件，任务面板让成浮层，
        关掉文件面板后自己停靠回来。"""
        rest = (self.width() - self._sidebar_shown_width() - self.plan_panel.width()
                - self._file_panel_reserved_width())
        return rest < self._TASK_PANEL_MIN_CHAT

    def _task_panel_max_width(self):
        """拖宽的上限：停靠时不能把对话栏挤到放不下顶栏；浮层时只要不超出窗口。"""
        if getattr(self, "_task_panel_docked", True):
            return (self.width() - self._sidebar_shown_width() - self._file_panel_reserved_width()
                    - self._TASK_PANEL_MIN_CHAT)
        return self.width() - 120

    def _task_panel_wanted_open(self):
        """放得下时该不该显示：用户的开关，或这一份新计划临时打开（窗口窄时只认浮层）。"""
        return self._task_panel_open or self._task_panel_plan_open

    def _task_panel_collapsed(self):
        narrow = self._task_panel_narrow()
        return not (self._task_panel_overlay_open if narrow else self._task_panel_wanted_open())

    def _open_task_panel_for_new_plan(self, titles):
        """收到一份步骤标题变了的新计划：临时打开停靠的面板（不改偏好）。

        同一份计划的推进（勾步骤、换下一步）标题没变，不重复弹；窗口太窄、面板只能当
        浮层盖住对话时不自动弹；用户亲手收起过就不再自己出来，直到下一份新计划。
        """
        # 新的一份计划：之前的"手动关掉"作废，之后的推进不再弹
        self._task_panel_plan_open = False
        if not titles or not hasattr(self, "plan_panel"):
            return
        if self._task_panel_narrow():
            return          # 放不下：这时面板只能当浮层盖住对话，不自动弹
        if self._task_panel_open:
            return          # 面板本来就开着（用户没收起过）
        self._task_panel_plan_open = True
        self._apply_task_panel_collapse()

    def _apply_task_panel_collapse(self):
        """按用户的开关和窗口宽度摆放面板：放得下就停靠在右边，放不下就收起，
        这时点按钮以浮层打开（盖在对话区上，不挤压它）。"""
        if not hasattr(self, "plan_panel"):
            return
        narrow = self._task_panel_narrow()
        self._dock_task_panel(not narrow)
        collapsed = self._task_panel_collapsed()
        self.plan_panel.set_collapsed(collapsed)
        if narrow and not collapsed:
            self._position_task_panel_overlay()
        btn = getattr(self, "task_panel_btn", None)
        if btn is not None:
            btn.setChecked(not collapsed)
        elif self.web_header is not None:
            self.web_header.refresh()

    def _dock_task_panel(self, dock):
        if dock == getattr(self, "_task_panel_docked", True):
            return
        panel = self.plan_panel
        if dock:
            self._task_panel_overlay_open = False      # 回到停靠：浮层那次临时打开作废，按用户偏好来
            panel.set_overlay(False)
            self._main_layout.addWidget(panel)
        else:
            self._main_layout.removeWidget(panel)      # 仍是中心控件的子控件，按坐标摆成浮层
            panel.set_overlay(True)
        self._task_panel_docked = dock

    def _position_task_panel_overlay(self):
        """浮层贴在窗口最右边、从顶栏下面开始，盖在对话区上面——顶栏（包括开关它的按钮）一直能点。"""
        host = self.plan_panel.parentWidget()
        if host is None:
            return
        if self.web_composer is not None:
            # 网页版没有「对话区那一行」的容器控件，面板直接挂在中心控件上：按那一行布局占的地方摆
            row = self._main_layout.geometry()
            width = min(self.plan_panel.width(), max(self.plan_panel.MIN_WIDTH, row.width() - 120))
            self.plan_panel.setFixedWidth(width)
            self.plan_panel.setGeometry(row.right() + 1 - width, row.top(), width, row.height())
            self.plan_panel.raise_()
            return
        header = getattr(self, "_header_bar", None)
        # 顶栏现在在面板宿主（对话区那一行）的上面，不在宿主里：宿主的 0 就是顶栏下沿
        if header is not None and host.isAncestorOf(header):
            top = header.mapTo(host, QPoint(0, header.height())).y()
        else:
            top = 0
        width = min(self.plan_panel.width(), max(self.plan_panel.MIN_WIDTH, host.width() - 120))
        self.plan_panel.setFixedWidth(width)
        self.plan_panel.setGeometry(host.width() - width, top, width, host.height() - top)
        self.plan_panel.raise_()

    def _toggle_task_panel(self):
        """顶栏开关。放得下时切换停靠的面板并记住选择；放不下时只开关这一次的浮层。"""
        if self._task_panel_narrow():
            self._task_panel_overlay_open = not self._task_panel_overlay_open
        elif self._task_panel_wanted_open():
            # 当前正显示：关掉。这一份计划临时打开的那次一并作废——用户手动关掉后
            # 同一份计划再推进也不再自己出来，直到下一份新计划。
            self._task_panel_plan_open = False
            if self._task_panel_open:
                self._task_panel_open = False
                prefs = _load_ui_prefs()
                prefs["task_panel_collapsed"] = True
                _save_ui_prefs(prefs)
        else:
            self._task_panel_open = True
            prefs = _load_ui_prefs()
            prefs["task_panel_collapsed"] = False
            _save_ui_prefs(prefs)
        self._apply_task_panel_collapse()

    def _on_task_panel_step_clicked(self, n, title):
        """点面板里的第 n 步：消息流滚到那一步的分段（收起的那一轮会展开）。"""
        if self.chat_area.scroll_to_step(n, title):
            if not getattr(self, "_task_panel_docked", True) and self._task_panel_overlay_open:
                self._task_panel_overlay_open = False      # 浮层会挡住消息流：跳过去就收起
                self._apply_task_panel_collapse()
            return
        from .. import session as _session
        plan = list(getattr(_session.get_active(), "current_plan", None) or [])
        status = plan[n - 1].get("status") if 0 < n <= len(plan) else None
        if status == "pending":
            self._show_toast(f"第 {n} 步还没开始", 2500)
        else:
            self._show_toast("对话里没有这一步的分段（可能是在之前的会话里做的）", 3500)

    def _task_panel_files(self, sess):
        """面板"改动的文件"：这一轮写过的文件，加上此刻相对上次提交的增删行数。
        行数要跑 git，按（工作区, 文件列表, 改动次数）缓存——只在又写了文件时重算，
        面板每 2 秒的刷新不会每次都起 git 进程。"""
        v = getattr(sess, "verification", None) or {}
        files = list(v.get("dirty_files") or [])
        if not files:
            return []
        work = self._undo_workspace_for(sess)
        key = (work, tuple(files), int(v.get("change_revision", 0) or 0))
        cache = getattr(self, "_panel_files_cache", None)
        if cache is None or cache[0] != key:
            from ..tools_git import diff_numstat
            stats = diff_numstat(work, files) or {}
            rows = [(f, *stats.get(f, (None, None, False))) for f in files]
            self._panel_files_cache = (key, rows)
        return self._panel_files_cache[1]

    def _on_task_panel_file_clicked(self, rel_path):
        """点改动的文件：在右边停靠的文件面板里开一个标签页（只读，不替模型记"已审阅"）。

        不开模态窗口——看文件的时候对话照常能读、能输入，几个文件也能并排切着看。
        """
        self._open_file_in_panel(rel_path)
        self._settle_file_panel()

    # ── 右键菜单（ui/context_menus）要的入口；context_menu_quote 在 QuoteInputMixin ──
    def context_menu_open_link(self, href):
        """右键「打开」：和点链接走同一条路（文件进文件面板，网页按设置）。"""
        self._on_file_link_clicked(href)

    def open_link_in_panel(self, href):
        """右键「在侧栏浏览器打开」。"""
        self._open_browser_in_panel(href)

    @staticmethod
    def open_link_in_system(href):
        """右键「用系统浏览器打开」（也是公网链接的默认，侧栏浏览器播不了 H.264 视频）。"""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl(href))

    def _on_file_link_clicked(self, href):
        """点回复正文里的链接。

        - 文件链接（`lingxi-file:src/ui/task_panel.py:835`）：和任务面板「改动的文件」一样走
          文件面板，带行号的打开后滚到那一行；
        - 本机地址（localhost）：在侧栏浏览器面板打开（§7.4），调试时模型也看得到这一页；
        - 公网网址：按设置（config.LINK_OPEN_MODE），默认系统浏览器。以前公网链接点了没反应；
        - 代码块右上角的复制（`action:copy_code:N`）：把那块代码放进剪贴板。以前这里不认它，
          按钮点了没有任何反应。
        """
        from ..browser import security
        if (href or "").startswith("action:copy_code:"):
            code = self._code_blocks.get(href.rsplit(":", 1)[-1])
            if code is not None:
                from PySide6.QtWidgets import QApplication
                QApplication.clipboard().setText(code)
                self._show_toast("已复制代码")
            return
        if (href or "").startswith(("http://", "https://")):
            from .. import config as _cfg
            if security.is_localhost(href) or _cfg.LINK_OPEN_MODE == "panel":
                self._open_browser_in_panel(href)
            else:
                self.open_link_in_system(href)
            return
        from .markdown_render import parse_file_link
        target = parse_file_link(href)
        if target is None:
            return
        rel_path, line = target
        self._open_file_in_panel(rel_path, line=line)
        self._settle_file_panel()

    def _open_browser_in_panel(self, url, sess=None):
        """在浏览器面板打开 url（回复链接 / 后台任务按钮共用）。sess 非空时把来源加进
        该会话的来源白名单（§7.3：灵犀自己起的 dev server，人点按钮即信任）。"""
        if sess is not None:
            from ..browser import security
            origin = security.parse_origin(url)
            if origin:
                sess.browser_origin_allowlist.add(origin)
        self.file_panel.open_browser(url)
        self._settle_file_panel()

    def _open_file_in_panel(self, rel_path, work_dir=None, line: int = 0):
        """按指定目录取这个文件此刻的差异，开一个标签页（已经开着就切过去）。

        work_dir 不给才用当前会话的工作区。结果卡要看**那一轮自己的**目录：
        worktree 里跑的那轮改动在隔离区，拿主会话的项目目录取 diff 只会说"没有差异"。
        line 是正文链接带的行号，打开后滚到那一行（0 表示不带行号）。
        """
        import os

        from .. import session as _session
        from ..tools_git import doc_diff_lines, file_diff_lines
        from .doc_preview import is_previewable
        sess = _session.get_active()
        work = work_dir or self._undo_workspace_for(sess)
        if is_previewable(rel_path):
            # 文档看成品的页面，不是满屏「二进制文件」。工具行给的是完整路径：项目里的换成相对路径，
            # 和从别处点开的是同一个标签
            full = os.path.normpath(os.path.join(work or "", rel_path))
            try:
                inside = os.path.relpath(full, work) if work else full
            except ValueError:              # 不在同一个盘
                inside = full
            rel_path = full if inside.startswith("..") or os.path.isabs(inside) else inside.replace("\\", "/")
            sid = sess.current_session_id or ""
            self.file_panel.open_document(rel_path, full, lambda: doc_diff_lines(work, rel_path, sid))
            return
        rows = file_diff_lines(work, rel_path)
        self.file_panel.open_file(rel_path, rows, line=line)

    def _settle_file_panel(self):
        """标签页开完之后结算面板位置：收起挡路的浮层任务面板，按空间决定显示与否。"""
        if not getattr(self, "_task_panel_docked", True) and self._task_panel_overlay_open:
            self._task_panel_overlay_open = False      # 从浮层点的：收起浮层，别挡住刚开的文件
        self._apply_task_panel_collapse()          # 有了文件面板，任务面板可能要让成浮层
        self._apply_file_panel_collapse()
        if not self.file_panel.isVisible():
            # 窗口太小，面板放不下：标签页已经开好，窗口宽回来就会显示，这里说清楚
            self._show_toast("窗口太窄，文件面板暂时放不下；拉宽窗口就能看到", 3500)

    # ── 文件面板（对话区右边的停靠面板）──────────────────────────

    def _build_file_panel(self):
        from .file_panel import FilePanel
        prefs = _load_ui_prefs()
        self.file_panel = FilePanel(None, theme_lookup=self._t)
        try:
            width = int(prefs.get("file_panel_width", FilePanel.DEFAULT_WIDTH))
        except (TypeError, ValueError):
            width = FilePanel.DEFAULT_WIDTH
        # 用户想要的宽度（拖宽时更新）；实际宽度还要受窗口空间约束，见 _apply_file_panel_collapse
        self._file_panel_wanted_width = max(FilePanel.MIN_WIDTH, min(FilePanel.MAX_WIDTH, width))
        self.file_panel.setFixedWidth(self._file_panel_wanted_width)
        self.file_panel.max_width_fn = self._file_panel_max_width
        self.file_panel.width_changed.connect(self._on_file_panel_width_changed)
        self.file_panel.closed.connect(self._on_file_panel_closed)
        # 顶栏地球按钮的按下态：面板显示 / 隐藏、切标签都要跟上
        self.file_panel.shown_changed.connect(self._sync_browser_btn)
        self.file_panel.tabs.currentChanged.connect(lambda _i: self._sync_browser_btn())
        self.file_panel.browser_stop_requested.connect(self._stop_browser_driver)
        self.file_panel.expand_requested.connect(self._set_browser_expanded)
        self.file_panel.background_requested.connect(self._open_background_panel)
        # 模型首次拉起浏览器 → 自动开面板标签并切过去（复审 7：用户看得见、view 不 hidden）
        from ..browser import page as _bpage
        _bpage._notifier.browser_created.connect(self._on_model_browser_created)
        _bpage._notifier.model_opening.connect(self._on_model_browser_opening)
        # 出现 / 消失 / 变宽都会改变对话栏宽度：输入框和顶栏折叠档位要跟着重算
        self.file_panel.installEventFilter(self)

    def _stop_browser_driver(self):
        """浏览器状态卡「停止」：停的是正在驱动浏览器的会话。它就是前台会话时走停止按钮那一套；
        在后台跑的会话只置它的 stop_flag（桥的分片等待每 0.3s 看一次，立刻返回"已停止"）。"""
        from .. import session as _session
        from ..browser.bridge import get_bridge
        sess = get_bridge().driver_session()
        if sess is None or sess is _session.get_active():
            self._force_stop_generation()
            self._update_btn_state("enabled" if self._has_input else "disabled")
        else:
            sess.stop_flag = True

    def _on_model_browser_created(self):
        self.file_panel.open_browser("")

    def _on_model_browser_opening(self):
        """模型要打开网页时面板没显示（用户点了「收起 ×」）：弹回来，和第一次拉起浏览器一样，
        让用户看得见、页面也不处在隐藏状态。面板开着就不动（不抢用户正看的标签）。"""
        if not self.file_panel.isVisible():
            self.file_panel.open_browser("")

    def _file_panel_max_width(self):
        """拖宽上限：对话栏至少还要留 _FILE_PANEL_MIN_CHAT，别把对话挤没了。"""
        from .file_panel import FilePanel
        return max(FilePanel.MIN_WIDTH, self._file_panel_room())

    def _plan_panel_shown_width(self):
        """停靠的任务面板占的宽度；浮层式打开是盖在对话上的，不占位置。"""
        panel = getattr(self, "plan_panel", None)
        if panel is None or not panel.isVisible() or not getattr(self, "_task_panel_docked", True):
            return 0
        return panel.width()

    def _file_panel_reserved_width(self):
        """任务面板决定停靠还是浮层时，要给开着标签页的文件面板留的宽度（最窄一档）。"""
        panel = getattr(self, "file_panel", None)
        if panel is None or not panel.paths() or panel.is_user_collapsed():
            return 0
        return panel.MIN_WIDTH

    def _file_panel_room(self):
        """文件面板最多能占多宽：窗口去掉侧栏、停靠的任务面板，再给对话栏留一条底线。"""
        return (self.width() - self._sidebar_shown_width() - self._plan_panel_shown_width()
                - self._FILE_PANEL_MIN_CHAT)

    def _set_browser_expanded(self, on: bool):
        """放大浏览器（设计稿「浏览器面板 · 放大与还原」）：对话区让出来，面板铺满对话区和它原来的
        位置；左侧栏、顶栏、任务面板不动。用户拖过的面板宽度不改，还原时原样回来。不记住：
        换对话、重开都回到停靠（_reset_render_state 里还原）。"""
        panel = getattr(self, "file_panel", None)
        column = getattr(self, "_chat_column", None)
        if panel is None or column is None:
            return
        on = bool(on) and panel.has_browser() and panel.isVisible()
        if on == self._browser_expanded:
            panel.set_expanded(on)
            return
        self._browser_expanded = on
        if on:
            # 对话区藏起来后面板是这一行唯一能伸展的：放开固定宽度就铺满了
            column.setVisible(False)
            panel.setMinimumWidth(panel.MIN_WIDTH)
            panel.setMaximumWidth(16777215)          # QWIDGETSIZE_MAX
            panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        else:
            # 宽度由下面的 _apply_file_panel_collapse 按用户拖过的宽度设回去
            panel.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
            column.setVisible(True)
        panel.set_expanded(on)
        if on:
            self._sync_expand_banner()
        self._apply_file_panel_collapse()
        self._refresh_responsive_layout()

    def _confirm_pending(self) -> bool:
        """对话区里有确认卡等着（命令 / 改文件 / 浏览器动作……）。放大时对话区藏着，用 isVisibleTo。"""
        if self.web_composer is not None:
            return bool(self._cards.open)
        column = getattr(self, "_chat_column", None)
        return any(bar is not None and column is not None and bar.isVisibleTo(column)
                   for bar in (getattr(self, "command_confirm_bar", None),
                               getattr(self, "edit_confirm_bar", None),
                               getattr(self, "ask_user_bar", None),
                               getattr(self, "plan_bar", None),
                               getattr(self, "hook_trust_bar", None)))

    def _sync_expand_banner(self):
        """放大时灵犀在等你确认：面板顶上提示（不自己把布局变回去——不在你操作页面时挪东西）。"""
        panel = getattr(self, "file_panel", None)
        if panel is None or not self._browser_expanded:
            return
        if self._confirm_pending():
            panel.show_banner("confirm", "灵犀在等你确认，回到对话里处理")
        else:
            panel.hide_banner("confirm")

    def _apply_file_panel_collapse(self):
        """文件面板只在有标签页、且窗口放得下时显示；收起时对话区恢复原来的宽度。

        窗口临时变窄只把面板压窄（有下限），压不下就先藏起来——标签页留着，
        窗口宽回来再显示，不替用户丢掉正在看的文件。
        """
        panel = getattr(self, "file_panel", None)
        if panel is None:
            return
        if getattr(self, "_browser_expanded", False):
            if panel.paths() and not panel.is_user_collapsed():
                return          # 放大着：铺满，不按停靠时的宽度改
            # 点了「收起 ×」/ 标签都关了：先还原（下次打开是停靠的）。网页关完、只剩文件由
            # 面板自己发 expand_requested(False)
            self._set_browser_expanded(False)
            return
        if not panel.paths():
            if panel.isVisible():
                panel.setVisible(False)
            return
        if panel.is_dragging():
            return          # 用户正拖着改宽度，别在这时候按可用空间改回去
        if panel.is_user_collapsed():
            # 用户点「收起 ×」藏的（标签和网页都还在）：窗口变宽也不自动弹回来
            if panel.isVisible():
                panel.setVisible(False)
            return
        room = self._file_panel_room()
        if room < panel.MIN_WIDTH:
            panel.setVisible(False)
            return
        want = max(panel.MIN_WIDTH, min(self._file_panel_wanted_width, room))
        if panel.width() != want:
            panel.setFixedWidth(want)
        panel.setVisible(True)

    def _on_file_panel_width_changed(self, width):
        self._file_panel_wanted_width = max(self.file_panel.MIN_WIDTH,
                                            min(self.file_panel.MAX_WIDTH, int(width)))
        prefs = _load_ui_prefs()
        prefs["file_panel_width"] = self._file_panel_wanted_width
        _save_ui_prefs(prefs)
        self._refresh_responsive_layout()

    def _on_file_panel_closed(self):
        """面板收起（标签都关完了）：对话区恢复原来的宽度，输入框和顶栏跟着重算。"""
        self._refresh_responsive_layout()

    def _on_task_panel_width_changed(self, width):
        prefs = _load_ui_prefs()
        prefs["task_panel_width"] = int(width)
        _save_ui_prefs(prefs)
        self._refresh_responsive_layout()
