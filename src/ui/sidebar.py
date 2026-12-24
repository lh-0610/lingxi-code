"""侧栏：品牌、"+ 新对话"、搜索框、会话列表、底部按钮，项目菜单（mixin for ChatUI）。

这里只画 Qt 控件。列什么、每行什么标记在 control/sidebar_view.py；换会话、换项目、删除、搜索的先后规则在
control/sessions.py，窗口上的旧方法名各剩一行。

依赖宿主：self._t / self._svg_icon / self._style_settings_btn / self._open_settings_menu
"""
import os

from PySide6.QtCore import Qt, QSize, QTimer
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import agent  # noqa: F401 - 测试在这里换掉列会话的函数
from ..control import ChatControl, kb_view, sidebar_view
from ..control.sidebar_view import relative_time as _relative_time  # noqa: F401 - 旧入口
from ._base import BASE_DIR
from . import dialogs
from .control_host import control_of
from .widgets import ElidedButton, GroupHeader, HistoryRow


class _Side:
    """窗口上的旧名字（`_collapsed_projects` 这类）：读写的就是控制逻辑里那份侧栏状态。"""

    def __init__(self, field):
        self._field = field

    def __get__(self, window, owner=None):
        return self if window is None else getattr(control_of(window).sidebar, self._field)

    def __set__(self, window, value):
        setattr(control_of(window).sidebar, self._field, value)


class SidebarMixin:
    """左侧栏所有 UI + 会话/项目状态管理。"""

    # RAG「知识库对话」分组的折叠键：它和编码「历史会话」都以 project_path=None 渲染，
    # 但折叠状态必须独立（含 \x00，绝不与任何真实项目路径相撞）。
    _RAG_FOLD_KEY = sidebar_view.RAG_FOLD_KEY

    _collapsed_projects = _Side("collapsed")
    _collapsed_init_done = _Side("collapsed_init")
    _group_visible_counts = _Side("visible")
    _gen_started = _Side("gen_started")
    _sidebar_search_query = _Side("query")
    _sidebar_search_results = _Side("results")
    _sidebar_search_pending = _Side("pending")

    web_sidebar = None       # 网页版侧栏（web_sidebar.WebSidebar）；None 就是下面这套 Qt 控件

    # ── 构造 ──

    def _build_web_sidebar(self, row):
        """网页版：侧栏画在网页里，布局里只留占位的控件（什么都不画、鼠标穿过去），宽度照旧由它定。"""
        from .web_sidebar import WebSidebar
        self.sidebar = QWidget()
        self.sidebar.setFixedWidth(260)
        self.sidebar.setAttribute(Qt.WA_TransparentForMouseEvents)
        row.addWidget(self.sidebar)
        self.chat_area.side_place = self.sidebar
        self.web_sidebar = WebSidebar(self.chat_area, self)
        self._start_sidebar_timers(lambda: self.web_sidebar.search_text)
        self._apply_rag_mode_to_ui(False)
        self._refresh_bg_badge()

    def _start_sidebar_timers(self, search_text):
        # 搜索框停手 250ms 才搜（回车立即搜）
        self._sidebar_search_timer = QTimer(self)
        self._sidebar_search_timer.setSingleShot(True)
        self._sidebar_search_timer.setInterval(250)
        self._sidebar_search_timer.timeout.connect(lambda: self._start_sidebar_search(search_text()))
        # 后台任务运行中数量：读后台注册表（加锁拷快照，很便宜），变了才改徽章
        self._bg_badge_timer = QTimer(self)
        self._bg_badge_timer.setInterval(2000)
        self._bg_badge_timer.timeout.connect(self._refresh_bg_badge)
        self._bg_badge_timer.start()

    def _build_sidebar(self):
        """左侧栏（设计稿「左侧栏：编码与知识库两个工作区」）：品牌 → 编码/知识库切换（+ 知识库
        卡片）→ 新对话 → 搜索 → 会话列表 → 底栏（设置 / 后台任务带运行中数量）。"""
        self.sidebar = QWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(260)

        layout = QVBoxLayout(self.sidebar)
        layout.setContentsMargins(12, 14, 12, 0)
        layout.setSpacing(10)

        brand = QWidget()
        brand.setObjectName("sidebarBrand")
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(4, 0, 4, 2)
        brand_layout.setSpacing(10)

        # 品牌图标：用项目原 app 图标 icon.ico（保留原 logo,不用渐变 tile）
        icon_label = QLabel()
        icon_label.setFixedSize(32, 32)
        icon_path = os.path.join(BASE_DIR, "icon.ico")
        if os.path.exists(icon_path):
            # 从 .ico 取大尺寸源位图(通常 256×256)再按物理像素缩放,避免拿到比例不对的小图
            dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
            phys = int(round(32 * dpr))
            src = QIcon(icon_path).pixmap(QSize(256, 256))
            pix = src.scaled(phys, phys, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pix.setDevicePixelRatio(dpr)
            icon_label.setPixmap(pix)
            icon_label.setAlignment(Qt.AlignCenter)
        brand_title = QLabel("灵犀")
        brand_title.setObjectName("sidebarBrandTitle")
        brand_layout.addWidget(icon_label)
        brand_layout.addWidget(brand_title, 1)
        layout.addWidget(brand)

        # 编码/知识库 工作区切换 + 知识库卡片（RagSidebarMixin，品牌下方、新对话上方）
        self._build_rag_sidebar(layout)

        new_btn = QPushButton("新对话")
        new_btn.setObjectName("newChatBtn")
        new_btn.setFixedHeight(36)
        new_btn.setIconSize(QSize(16, 16))
        new_btn.setCursor(Qt.PointingHandCursor)
        new_btn.clicked.connect(self._new_chat)
        layout.addWidget(new_btn)
        self.new_chat_btn = new_btn   # 知识库模式下文案切换为「新知识库对话」

        # 跨会话搜索框：输入关键词（标题/正文）→ 后台线程扫描 → 结果替换下方列表。
        # 清空即恢复按项目分组的正常列表。防抖 250ms，回车立即搜。
        search_input = QLineEdit()
        search_input.setObjectName("sidebarSearch")
        search_input.setFixedHeight(34)
        search_input.setPlaceholderText("搜索会话（标题 / 内容）")
        search_input.setAccessibleName("搜索会话")
        search_input.setClearButtonEnabled(True)
        self._sidebar_search_icon = search_input.addAction(QIcon(), QLineEdit.LeadingPosition)
        self._sidebar_search_input = search_input
        self._start_sidebar_timers(search_input.text)
        search_input.textChanged.connect(lambda _t: self._sidebar_search_timer.start())
        search_input.returnPressed.connect(
            lambda: self._start_sidebar_search(search_input.text()))
        layout.addWidget(search_input)

        # 历史列表（可滚动）
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.history_scroll = scroll

        self.history_widget = QWidget()
        self.history_widget.setObjectName("historyWidget")
        self.history_layout = QVBoxLayout(self.history_widget)
        # 右边留 4px：会话行右侧的「⋯」/ 状态和滚动条之间有间距，不贴一起
        self.history_layout.setContentsMargins(0, 2, 4, 0)
        self.history_layout.setSpacing(2)
        self.history_layout.addStretch()

        scroll.setWidget(self.history_widget)
        layout.addWidget(scroll, 1)

        # 底栏：设置 + 后台任务（带运行中数量），顶部一条分隔线
        footer = QWidget()
        footer.setObjectName("sidebarFooter")
        footer.setAttribute(Qt.WA_StyledBackground, True)
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(0, 10, 0, 10)
        footer_layout.setSpacing(8)

        self.settings_btn = QPushButton()
        self.settings_btn.setObjectName("sidebarSettingsBtn")
        self.settings_btn.setFixedSize(36, 36)
        self.settings_btn.setCursor(Qt.PointingHandCursor)
        self.settings_btn.setToolTip("设置")
        self.settings_btn.setAccessibleName("设置")
        self.settings_btn.clicked.connect(self._open_settings_menu)
        self._style_settings_btn()
        self.settings_btn.installEventFilter(self)
        footer_layout.addWidget(self.settings_btn)
        self.background_btn = QPushButton("后台任务")
        self.background_btn.setObjectName("sidebarBgBtn")
        self.background_btn.setFixedHeight(36)
        self.background_btn.setIconSize(QSize(15, 15))
        self.background_btn.setCursor(Qt.PointingHandCursor)
        self.background_btn.setToolTip("查看本次启动的后台命令、输出和停止结果")
        self.background_btn.clicked.connect(self._open_background_panel)
        bg_lay = QHBoxLayout(self.background_btn)
        bg_lay.setContentsMargins(0, 0, 10, 0)
        bg_lay.addStretch(1)
        self._bg_badge = QLabel("")
        self._bg_badge.setObjectName("sbBadge")
        self._bg_badge.setFixedHeight(18)
        self._bg_badge.setAlignment(Qt.AlignCenter)
        self._bg_badge.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._bg_badge.setVisible(False)
        bg_lay.addWidget(self._bg_badge, 0, Qt.AlignVCenter)
        footer_layout.addWidget(self.background_btn, 1)
        layout.addWidget(footer)

        self._style_sidebar_scroll()
        self._refresh_bg_badge()

    def _refresh_bg_badge(self):
        running, tip = sidebar_view.running_commands()
        if self.web_sidebar is not None:
            self.web_sidebar.set_running(running, tip)
            return
        if not hasattr(self, "_bg_badge"):
            return
        text = str(running) if running else ""
        if self._bg_badge.text() != text:
            self._bg_badge.setText(text)
            self._bg_badge.setVisible(bool(running))
            self.background_btn.setToolTip(tip)

    def _style_sidebar_scroll(self):
        """主题相关的图标 / 局部样式（换主题时重调）。主体样式在 theme.py 的侧栏段。"""
        if hasattr(self, "background_btn"):
            self.background_btn.setIcon(self._svg_icon("terminal.svg", self._t("sb_meta")))
        if hasattr(self, "new_chat_btn"):
            self.new_chat_btn.setIcon(self._svg_icon("square-pen.svg", self._t("sb_accent")))
        if hasattr(self, "_sidebar_search_icon"):
            self._sidebar_search_icon.setIcon(self._svg_icon("search.svg", self._t("sb_placeholder")))
        if hasattr(self, "code_mode_btn"):
            self._style_mode_seg_icons()
        self.history_scroll.setStyleSheet(
            f"QScrollArea {{ background: {self._t('sidebar_bg')}; border: none; }}"
            f"QScrollBar:vertical {{ width: 5px; background: transparent; }}"
            f"QScrollBar::handle:vertical {{ background: {self._t('scrollbar_handle')}; border-radius: 2px; min-height: 32px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {self._t('scrollbar_handle_hover')}; }}"
            f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}"
        )
        # 必须用 ID 选择器限定:裸 `background:` 声明会级联到所有子控件(HistoryRow),
        # 把 #historyRow[current] 的整行底色盖掉(Qt 样式表经典坑)。
        self.history_widget.setStyleSheet(
            f"#historyWidget {{ background: {self._t('sidebar_bg')}; }}")

    # ── 会话列表 ──

    def _refresh_session_list(self):
        """重新列一遍会话。列什么（分组、排序、折叠、露出几条、每行的标记、搜索结果）在
        control/sidebar_view.py 算好，这里只画。"""
        if self.web_sidebar is not None:
            self.web_sidebar.refresh_sessions()
            return
        while self.history_layout.count() > 1:
            item = self.history_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        view = sidebar_view.describe(control_of(self).sidebar)
        # 搜索态：用搜索结果替换分组列表（任何刷新都重渲染搜索视图，保持一致）
        if view["search"] is not None:
            self._render_search_results(view["search"])
            return
        for g in view["groups"]:
            self._render_project_group(g["path"], g["name"], g, g["active"],
                                       collapse_key=g["key"], section=g["section"])
        # 刷新样式
        self.history_widget.setStyleSheet(self.history_widget.styleSheet())

    def _render_project_group(self, project_path, project_name, group, is_active,
                              collapse_key=None, section=False):
        """渲染一个分组：标题 + 该分组下的会话行。group 是 sidebar_view 算好的那一组。

        collapse_key：折叠、露出几条用的键（知识库对话和编码「无项目」都没有项目路径，靠它分开）。
        section=True（知识库对话）：不折叠的小标题，没有箭头。
        """
        fold_key, collapsed = collapse_key, group["collapsed"]

        title_btn = GroupHeader(project_name)
        title_btn.setObjectName("projectHeaderActive" if is_active else "projectHeader")
        title_btn.setFixedHeight(30)
        title_btn.setCursor(Qt.ArrowCursor if section else Qt.PointingHandCursor)
        title_btn.setToolTip(group["tip"])
        title_btn.setAccessibleName(project_name)
        if section:
            title_btn.setProperty("kind", "section")
        else:
            title_btn.setIcon(self._svg_icon(
                "chevron-right-sm.svg" if collapsed else "chevron-down-sm.svg", self._t("sb_meta")))
            title_btn.setIconSize(QSize(12, 12))
            title_btn.setProperty("aria_expanded", not collapsed)
            # 点击标题 = 折叠/展开（不切换项目；切项目用顶栏的项目按钮）
            title_btn.clicked.connect(lambda checked=False, k=fold_key: self._toggle_project_fold(k))
            if group["current"]:
                chip = QLabel("当前")
                chip.setObjectName("sbChip")
                chip.setToolTip("当前项目")
                title_btn.add_right(chip)
            if collapsed and group["count"]:
                count = QLabel(str(group["count"]))
                count.setObjectName("sbCount")
                count.setToolTip(f"{group['count']} 个会话")
                title_btn.add_right(count)

        if group["listed"]:
            # 注册项目：悬停出「⋯」（移除项目），右键同一个菜单
            more = self._make_more_btn("项目操作")
            more.clicked.connect(lambda checked=False, b=title_btn, p=project_path:
                                 self._show_project_header_menu(b, p))
            title_btn.add_right(more)
            title_btn.set_hover_widgets(show_on_hover=[more])
            title_btn.setContextMenuPolicy(Qt.CustomContextMenu)
            title_btn.customContextMenuRequested.connect(
                lambda pos, b=title_btn, p=project_path: self._show_project_header_menu(b, p))

        self.history_layout.insertWidget(self.history_layout.count() - 1, title_btn)

        if collapsed:
            return

        if not group["count"]:
            if section:
                self._insert_kb_empty_card()
            else:
                empty = QLabel("暂无对话")
                empty.setObjectName("historyEmptyHint")
                self.history_layout.insertWidget(self.history_layout.count() - 1, empty)
            return

        indent = 10 if section else 26     # 分组下的会话往里缩一截，和箭头后的名字对齐
        for r in group["rows"]:
            sid, title, is_current, mark = r["id"], r["title"], r["current"], r["state"]

            row = HistoryRow()
            row.setObjectName("historyRow")
            row.setFixedHeight(32)
            row.setProperty("rowstate", mark)
            row.setProperty("current", "true" if is_current else "false")
            row.setProperty("session_id", sid)
            row.setProperty("session_title", title)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(indent, 0, 4, 0)
            row_layout.setSpacing(6)

            btn = ElidedButton(title)
            btn.setProperty("class", "historyItemActive" if is_current else "historyItem")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(title)
            btn.setFixedHeight(32)
            # 注意：不要在这里 setStyleSheet。给 btn 设自己的 stylesheet 会切断
            # app 级 QToolTip 规则继承，tooltip 会变成系统默认黑底。
            btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            btn.setMinimumWidth(0)
            btn.clicked.connect(lambda checked=False, s=sid: self._load_session(s))
            btn.setContextMenuPolicy(Qt.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, r=row, s=sid, t=title, g=r["busy"]: self._show_session_row_menu(r, s, t, g))
            row_layout.addWidget(btn, 1)

            rest = None
            if mark == "generating":
                from .widgets import GeneratingBadge
                badge = GeneratingBadge(r["started"], spin_color=self._t("sb_accent"), compact=True)
                badge.setObjectName("historyRunSpinner")
                row_layout.addWidget(badge, 0, Qt.AlignVCenter)
            elif mark == "pending":
                row_layout.addWidget(self._make_state_badge("待确认", "warn"), 0, Qt.AlignVCenter)
            elif mark == "done":
                dot = QLabel()
                dot.setObjectName("sbDoneDot")
                dot.setFixedSize(7, 7)
                dot.setToolTip("后台已跑完，切过去查看")
                dot.setAccessibleName("后台已完成")
                row_layout.addWidget(dot, 0, Qt.AlignVCenter)
                row_layout.addSpacing(2)
            else:
                rest = QLabel(r["time"])
                rest.setObjectName("sbTime")
                rest.setToolTip(r["time_tip"])
                row_layout.addWidget(rest, 0, Qt.AlignVCenter)
                row_layout.addSpacing(2)

            more = self._make_more_btn("更多操作")
            more.clicked.connect(lambda checked=False, r=row, s=sid, t=title, g=r["busy"]:
                                 self._show_session_row_menu(r, s, t, g))
            row_layout.addWidget(more, 0, Qt.AlignVCenter)
            row.set_hover_widgets(show_on_hover=[more], hide_on_hover=[rest])
            self.history_layout.insertWidget(self.history_layout.count() - 1, row)

        if group["hidden"]:
            more_btn = QPushButton(f"显示更早的 {group['hidden']} 条")
            more_btn.setObjectName("loadMoreBtn")
            more_btn.setFixedHeight(28)
            more_btn.setCursor(Qt.PointingHandCursor)
            more_btn.setToolTip("显示更早的会话（不会影响历史保留）")
            more_btn.clicked.connect(lambda checked=False, k=fold_key: self._load_more_group(k))
            self.history_layout.insertWidget(self.history_layout.count() - 1, more_btn)

    def _make_more_btn(self, name):
        """会话行 / 项目标题右侧的「⋯」：平时藏着，悬停才出现（HistoryRow / GroupHeader 管）。"""
        more = QPushButton()
        more.setObjectName("sbMoreBtn")
        more.setFixedSize(26, 26)
        more.setIcon(self._svg_icon("ellipsis.svg", self._t("sb_meta")))
        more.setIconSize(QSize(14, 14))
        more.setCursor(Qt.PointingHandCursor)
        more.setToolTip(name)
        more.setAccessibleName(name)
        more.setVisible(False)
        return more

    def _insert_kb_empty_card(self):
        """知识库还没有对话：一句说明，告诉用户新建后会从哪个库检索。"""
        card = QWidget()
        card.setObjectName("kbEmptyCard")
        card.setAttribute(Qt.WA_StyledBackground, True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(4)
        t = QLabel("还没有知识库对话")
        t.setObjectName("kbEmptyTitle")
        d = QLabel(kb_view.empty_note())
        d.setObjectName("kbEmptyText")
        d.setWordWrap(True)
        lay.addWidget(t)
        lay.addWidget(d)
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(6, 4, 2, 0)
        wl.addWidget(card)
        self.history_layout.insertWidget(self.history_layout.count() - 1, wrap)

    def _load_more_group(self, fold_key):
        """展开某分组接下来的几条（limits.SIDEBAR_GROUP_VISIBLE_STEP）。只是界面状态，普通刷新不重置。"""
        control_of(self).sidebar.show_more(fold_key)
        self._refresh_session_list()

    def _toggle_project_fold(self, project_path):
        """收起/展开某项目下的历史会话(内存级状态,重新渲染列表)。"""
        control_of(self).sidebar.toggle(project_path)
        self._refresh_session_list()

    def _make_state_badge(self, text, kind):
        """侧栏会话行右侧的运行态徽章：warn=待确认（琥珀）。"""
        bg = self._t(f"badge_{kind}_bg")
        fg = self._t(f"badge_{kind}_text")
        bd = self._t(f"badge_{kind}_border")
        lbl = QLabel(text)
        lbl.setStyleSheet(
            f"QLabel {{ background:{bg}; color:{fg}; border:1px solid {bd}; "
            f"border-radius:9px; padding:0 7px; font-size:11px; }}"
        )
        lbl.setFixedHeight(20)
        if kind == "warn":
            lbl.setToolTip("有待确认的命令/编辑，切到该会话处理")
        return lbl

    def _show_project_header_menu(self, anchor_widget, project_path):
        menu = self._project_header_menu(project_path)
        if menu is not None:
            self._exec_sidebar_menu(menu, anchor_widget)

    def _project_header_menu(self, project_path):
        """项目标题的「⋯」和右键共用的菜单：移除项目（仅注册项目可移除，别的返回 None）。"""
        from .. import projects as _projects
        if project_path not in [p["path"] for p in _projects.list_projects()]:
            return None
        from .context_menus import make_menu, show_icon
        menu = make_menu(self)
        a_remove = show_icon(QAction("从列表移除此项目", menu), "trash_lucide.svg", danger=True)
        a_remove.setIcon(self._svg_icon("trash_lucide.svg", self._t("sb_danger")))

        a_remove.triggered.connect(lambda: self._remove_listed_project(project_path))
        menu.addAction(a_remove)
        return menu

    # ── 会话重命名 ──

    def _session_row_menu(self, session_id, title, generating=False):
        """会话「⋯」和右键共用的菜单：重命名 / 删除会话。生成中的会话删除置灰——
        要删先停（和早先「生成中不给 ×」同一条规则）。单独成函数，测试能直接拿到菜单项。"""
        from .context_menus import add_item, make_menu, show_icon
        menu = make_menu(self)
        a_rename = add_item(menu, "重命名",
                            lambda s=session_id, t=title: self._rename_session_dialog(s, t))
        show_icon(a_rename, "square-pen.svg").setIcon(self._svg_icon("square-pen.svg", self._t("menu_text")))
        menu.addSeparator()
        a_del = add_item(menu, "删除会话",
                         lambda s=session_id, t=title: self._confirm_delete_session(s, t),
                         enabled=not generating)
        show_icon(a_del, "trash_lucide.svg", danger=True).setIcon(self._svg_icon("trash_lucide.svg", self._t("sb_danger")))
        if generating:
            a_del.setToolTip("正在生成，先停止再删")
            menu.setToolTipsVisible(True)
        return menu

    def _show_session_row_menu(self, anchor_widget, session_id, title, generating=False):
        self._exec_sidebar_menu(self._session_row_menu(session_id, title, generating),
                                anchor_widget)

    def _exec_sidebar_menu(self, menu, anchor_widget):
        """菜单贴着行的右下角弹出；弹出期间行保持悬停态（「⋯」不消失）。"""
        row = anchor_widget
        while row is not None and not hasattr(row, "set_menu_open"):
            row = row.parentWidget()
        if row is not None:
            row.set_menu_open(True)
        try:
            pos = anchor_widget.mapToGlobal(anchor_widget.rect().bottomRight())
            pos.setX(pos.x() - menu.sizeHint().width())
            menu.exec(pos)
        finally:
            import shiboken6
            if row is not None and shiboken6.isValid(row):
                row.set_menu_open(False)

    def _rename_session_dialog(self, session_id, old_title):
        ChatControl.rename_session_dialog(control_of(self), session_id, old_title)

    # ── 跨会话搜索（规则在 src/control/sessions.py）──

    def _start_sidebar_search(self, text):
        ChatControl.start_sidebar_search(control_of(self), text)

    def _on_session_search_done(self, text, results):
        ChatControl.on_session_search_done(control_of(self), text, results)

    def _clear_sidebar_search(self):
        ChatControl.clear_sidebar_search(control_of(self))

    def _clear_search_box(self):
        """清空搜索框里的字，不触发搜索。"""
        if self.web_sidebar is not None:
            self._sidebar_search_timer.stop()
            self.web_sidebar.clear_search()
            return
        if not hasattr(self, "_sidebar_search_input"):
            return
        self._sidebar_search_timer.stop()
        self._sidebar_search_input.blockSignals(True)
        self._sidebar_search_input.clear()
        self._sidebar_search_input.blockSignals(False)

    def _render_search_results(self, view):
        """把搜索结果渲染成扁平列表（替换分组视图）：标题 + 命中预览，点击跳转。"""
        if view["note"]:
            lbl = QLabel(view["note"])
            lbl.setObjectName("historyEmptyHint")
            self.history_layout.insertWidget(self.history_layout.count() - 1, lbl)
        for r in view["rows"]:
            sid, title, is_current = r["id"], r["title"], r["current"]
            row = HistoryRow()
            row.setObjectName("historyRow")
            row.setProperty("current", "true" if is_current else "false")
            vbox = QVBoxLayout(row)
            vbox.setContentsMargins(8, 4, 6, 4)
            vbox.setSpacing(1)
            display = title if len(title) <= 16 else title[:16] + "..."
            btn = QPushButton(display)
            btn.setProperty("class", "historyItemActive" if is_current else "historyItem")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(title)
            btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            btn.setMinimumWidth(0)
            btn.clicked.connect(lambda checked=False, s=sid: self._load_session(s))
            vbox.addWidget(btn)
            sub = QLabel(r["sub"])
            sub.setObjectName("searchResultSub")
            sub.setWordWrap(False)
            sub.setTextFormat(Qt.PlainText)
            sub.setStyleSheet(
                f"QLabel#searchResultSub {{ color: {self._t('history_label')};"
                f" font-size: 11px; background: transparent; padding-left: 2px; }}")
            sub.setToolTip(r["sub_tip"])
            vbox.addWidget(sub)
            self.history_layout.insertWidget(self.history_layout.count() - 1, row)

    # ── 换会话、开新的、停、删（先后规则在 src/control/sessions.py）──

    def _stop_session_generation(self, sess, wait: bool = False, timeout: float = 3.0):
        return ChatControl.stop_session_generation(control_of(self), sess, wait=wait, timeout=timeout)

    def _confirm_delete_session(self, session_id, title):
        ChatControl.confirm_delete_session(control_of(self), session_id, title)

    def _delete_session(self, session_id):
        ChatControl.delete_session(control_of(self), session_id)

    def _load_session(self, session_id):
        ChatControl.load_session(control_of(self), session_id)

    def _switch_to_session(self, target, session_id):
        ChatControl.switch_to_session(control_of(self), target, session_id)

    def _get_session_project(self, session_id):
        return ChatControl.get_session_project(control_of(self), session_id)

    def _new_chat(self):
        ChatControl.new_chat(control_of(self))

    # ── 项目切换器 ──

    def _show_project_menu(self):
        # 知识库工作区禁用项目切换：切项目属于编码工作区，混着切会产生
        # session_kind="code" 却仍是 RAG 提示词的混合会话。先切回编码再切项目。
        from .. import session as _session
        if getattr(_session.get_active(), "session_kind", "code") == "rag":
            self._show_toast("知识库模式下不切换项目——请先在左侧切回「编码」工作区")
            return
        from .. import projects as _projects
        from .context_menus import show_icon, web_menu
        menu = web_menu(self) or QMenu(self)

        current = _projects.get_current()
        all_projects = _projects.list_projects()

        # "无项目（全局）" 永远在最上
        a_none = QAction("无项目（全局）", menu)
        show_icon(a_none, "circle_lucide.svg").setIcon(self._svg_icon("circle_lucide.svg", self._t("menu_text")))
        a_none.setCheckable(True)
        a_none.setChecked(current is None)
        a_none.triggered.connect(lambda: self._switch_project(None))
        menu.addAction(a_none)

        if all_projects:
            menu.addSeparator()
            for p in all_projects:
                a = QAction(p["name"], menu)
                show_icon(a, "folder_lucide.svg").setIcon(self._svg_icon("folder_lucide.svg", self._t("menu_text")))
                a.setCheckable(True)
                a.setChecked(current == p["path"])
                a.setToolTip(p["path"])
                a.triggered.connect(lambda checked=False, path=p["path"]: self._switch_project(path))
                menu.addAction(a)

        menu.addSeparator()

        a_add = QAction("添加项目...", menu)
        show_icon(a_add, "plus_lucide.svg").setIcon(self._svg_icon("plus_lucide.svg", self._t("menu_text")))
        a_add.triggered.connect(self._add_project)
        menu.addAction(a_add)

        if current is not None:
            a_remove = QAction("从列表移除当前项目", menu)
            show_icon(a_remove, "trash_lucide.svg").setIcon(self._svg_icon("trash_lucide.svg", self._t("menu_text")))
            a_remove.triggered.connect(self._remove_current_project)
            menu.addAction(a_remove)

        menu.exec(self.project_btn.mapToGlobal(self.project_btn.rect().bottomLeft()))

    def _switch_project(self, path):
        ChatControl.switch_project(control_of(self), path)

    def _add_project(self):
        ChatControl.add_project(control_of(self))

    def _remove_current_project(self):
        ChatControl.remove_current_project(control_of(self))

    def _remove_listed_project(self, path):
        ChatControl.remove_listed_project(control_of(self), path)

    def _confirm_remove_project(self, name, path):
        """移除项目前确认：默认「取消」（Enter 等于取消），和原来原生确认框的默认「否」一致。"""
        return dialogs.question(
            self, "移除项目？", f"从列表移除项目「{name}」？",
            dialogs.Yes | dialogs.No, dialogs.No,
            labels={dialogs.Yes: "移除", dialogs.No: "取消"}, tone="warning", glyph="folder",
            detail=path, detail_label="项目目录",
            footnote="不会删除磁盘上的项目文件；该项目下的历史会话会一并归到「无项目（全局）」。",
        ) == dialogs.Yes
