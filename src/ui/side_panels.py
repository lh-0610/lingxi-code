"""对话区右边的任务面板和文件面板：把控件摆成该有的样子，以及点链接（回复正文、右键菜单）后在哪个面板打开。
停靠还是浮层、谁让位、各多宽由 control/panels.py 定。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""

from PySide6.QtWidgets import (
    QSizePolicy,
)
from PySide6.QtCore import QPoint

from ..control import panels, task_view
from .control_host import control_of


class _Panels:
    """窗口上的旧名字（`_task_panel_docked` 这类）：读写的就是控制逻辑里那份摆放状态。"""

    def __init__(self, field):
        self._field = field

    def __get__(self, window, owner=None):
        return self if window is None else getattr(control_of(window).panels, self._field)

    def __set__(self, window, value):
        setattr(control_of(window).panels, self._field, value)


class SidePanelsMixin:
    _TASK_PANEL_MIN_CHAT = _FILE_PANEL_MIN_CHAT = panels.MIN_CHAT

    web_panels = None        # 网页版右侧面板（web_panels.WebPanels）；None 就是下面这套 Qt 控件

    _task_panel_open = _Panels("task_open")
    _task_panel_overlay_open = _Panels("overlay_open")
    _task_panel_plan_open = _Panels("plan_open")
    _plan_step_titles = _Panels("plan_titles")
    _task_panel_docked = _Panels("docked")
    _file_panel_wanted_width = _Panels("file_wanted")
    _browser_expanded = _Panels("expanded")

    def _build_plan_panel(self):
        # 最右侧的一栏（B05 三段式 + 验证证据），由 _build_ui 放进主布局
        if self.web_composer is not None:
            from .web_panels import WebPanels
            from .web_task import WebTaskPanel
            self.web_panels = WebPanels(self.chat_area, self)
            self.plan_panel = WebTaskPanel(self.web_panels)
        else:
            from .task_panel import TaskPanel
            self.plan_panel = TaskPanel(None, theme_lookup=self._t)
        self._changed_files = task_view.ChangedFiles()
        self.plan_panel.setFixedWidth(control_of(self).panels.load())
        self.plan_panel.max_width_fn = self._task_panel_max_width
        self.plan_panel.width_changed.connect(self._on_task_panel_width_changed)
        self.plan_panel.step_clicked.connect(self._on_task_panel_step_clicked)
        self.plan_panel.file_clicked.connect(self._on_task_panel_file_clicked)
        self.plan_panel.files_provider = self._task_panel_files
        # 面板出现 / 消失 / 变宽会改变对话栏宽度：输入框宽度和顶栏折叠档位要跟着重算
        self.plan_panel.installEventFilter(self)
        self.plan_panel.on_undo_request = self._on_undo_task_switch
        if self.web_composer is not None:
            return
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

    def _panel_space(self) -> panels.Space:
        """此刻量到的：窗口、侧栏、两块面板各占多少，交给控制逻辑定怎么摆。"""
        task, file = self.plan_panel, getattr(self, "file_panel", None)
        return panels.Space(self.width(), self._sidebar_shown_width(), task.width(), task.isVisible(),
                            file is not None and bool(file.paths()) and not file.is_user_collapsed())

    def _task_panel_narrow(self):
        return control_of(self).panels.narrow(self._panel_space())

    def _task_panel_max_width(self):
        return control_of(self).panels.task_max(self._panel_space())

    def _task_panel_collapsed(self):
        return not control_of(self).panels.task_shown(self._panel_space())

    def _open_task_panel_for_new_plan(self, titles):
        """收到一份步骤标题变了的新计划：收着的面板临时打开（不改偏好）。"""
        if hasattr(self, "plan_panel") and control_of(self).panels.new_plan(titles, self._panel_space()):
            self._apply_task_panel_collapse()

    def _apply_task_panel_collapse(self):
        """按用户的开关和窗口宽度摆放面板：放得下就停靠在右边，放不下就收起，
        这时点按钮以浮层打开（盖在对话区上，不挤压它）。"""
        if not hasattr(self, "plan_panel"):
            return
        if control_of(self).panels.dock(self._panel_space()):
            self._dock_task_panel(self._task_panel_docked)
        collapsed = self._task_panel_collapsed()
        self.plan_panel.set_collapsed(collapsed)
        if not self._task_panel_docked and not collapsed:
            self._position_task_panel_overlay()
        btn = getattr(self, "task_panel_btn", None)
        if btn is not None:
            btn.setChecked(not collapsed)
        elif self.web_header is not None:
            self.web_header.refresh()

    def _dock_task_panel(self, dock):
        panel = self.plan_panel
        if dock:
            panel.set_overlay(False)
            self._main_layout.addWidget(panel)
        else:
            self._main_layout.removeWidget(panel)      # 仍是中心控件的子控件，按坐标摆成浮层
            panel.set_overlay(True)

    def _position_task_panel_overlay(self):
        """浮层贴在窗口最右边、从顶栏下面开始，盖在对话区上面——顶栏（包括开关它的按钮）一直能点。"""
        host = self.plan_panel.parentWidget()
        if host is None:
            return
        if self.web_composer is not None:
            # 网页版没有「对话区那一行」的容器控件，面板直接挂在中心控件上：按那一行布局占的地方摆
            row = self._main_layout.geometry()
            width = panels.RightPanels.overlay_width(self.plan_panel.width(), row.width())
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
        width = panels.RightPanels.overlay_width(self.plan_panel.width(), host.width())
        self.plan_panel.setFixedWidth(width)
        self.plan_panel.setGeometry(host.width() - width, top, width, host.height() - top)
        self.plan_panel.raise_()

    def _toggle_task_panel(self):
        """顶栏开关。放得下时切换停靠的面板并记住选择；放不下时只开关这一次的浮层。"""
        control_of(self).panels.toggle_task(self._panel_space())
        self._apply_task_panel_collapse()

    def _close_task_overlay(self) -> bool:
        """收起盖在对话区上的浮层；本来就没有返回 False。"""
        closed = control_of(self).panels.close_overlay()
        if closed:
            self._apply_task_panel_collapse()
        return closed

    def _on_task_panel_step_clicked(self, n, title):
        """点面板里的第 n 步：消息流滚到那一步的分段（收起的那一轮会展开）。"""
        if self.chat_area.scroll_to_step(n, title):
            self._close_task_overlay()      # 浮层会挡住消息流
            return
        from .. import session as _session
        self._show_toast(*task_view.missing_step(_session.get_active(), n))

    def _task_panel_files(self, sess):
        """面板「改动的文件」：这一轮写过的文件，加上此刻相对上次提交的增删行数。"""
        return self._changed_files.rows(sess, self._undo_workspace_for(sess))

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
        from ..control.doc_view import is_previewable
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
        control_of(self).panels.close_overlay()    # 从浮层点的：收起浮层，别挡住刚开的文件
        self._apply_task_panel_collapse()          # 有了文件面板，任务面板可能要让成浮层
        self._apply_file_panel_collapse()
        if self.file_panel.paths() and not self.file_panel.isVisible():
            # 窗口太小，面板放不下：标签页已经开好，窗口宽回来就会显示，这里说清楚
            self._show_toast("窗口太窄，文件面板暂时放不下；拉宽窗口就能看到", 3500)

    # ── 文件面板（对话区右边的停靠面板）──────────────────────────

    def _make_web_file_panel(self):
        from .web_panels import WebFilePanel
        return WebFilePanel(self.web_panels, self._t)

    def _build_file_panel(self):
        if self.web_composer is not None:
            self.file_panel = self._make_web_file_panel()
        else:
            from .file_panel import FilePanel
            self.file_panel = FilePanel(None, theme_lookup=self._t)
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
        return control_of(self).panels.file_max(self._panel_space())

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
        want = control_of(self).panels.file_width(self._panel_space())
        if want is None:
            panel.setVisible(False)
            return
        if panel.width() != want:
            panel.setFixedWidth(want)
        panel.setVisible(True)

    def _on_file_panel_width_changed(self, width):
        control_of(self).panels.file_dragged(width)
        self._refresh_responsive_layout()

    def _on_file_panel_closed(self):
        """面板收起（标签都关完了）：对话区恢复原来的宽度，输入框和顶栏跟着重算。"""
        self._refresh_responsive_layout()

    def _on_task_panel_width_changed(self, width):
        control_of(self).panels.task_dragged(width)
        self._refresh_responsive_layout()
