"""侧栏 + 会话列表 + 项目切换（mixin for ChatUI）。

抽出来的两块紧密耦合逻辑：

- 左侧侧栏构造（品牌头、"+ 新对话"、按项目分组的历史会话列表、底部齿轮按钮）
- 项目管理（添加 / 移除 / 切换 / 当前会话归属判定）

会话列表按项目分组渲染：注册项目 → 游离项目 → "无项目"。
切项目时同步 state.current_project + system prompt（让角色卡 / .lingxirules
跟着重新加载）。

依赖宿主：self._t / self._svg_icon / self._style_settings_btn /
self.chat_area / self.is_generating / self._reset_render_state /
self._redraw_chat / self._refresh_project_indicator / self._show_empty_state /
self._open_settings_menu
"""
import os

from PySide6.QtCore import Qt, QSize, QTimer
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)
from langchain_core.messages import SystemMessage

from .. import agent
from .. import state
from ..limits import SIDEBAR_GROUP_VISIBLE_INITIAL, SIDEBAR_GROUP_VISIBLE_STEP
from ._base import BASE_DIR
from . import dialogs
from .widgets import ElidedButton, GroupHeader, HistoryRow


def _relative_time(iso: str, now=None) -> str:
    """会话行右侧的时间：刚刚 / N 分钟前 / 今天 HH:MM / 昨天 / M/D / YYYY/M/D。"""
    from datetime import datetime, timedelta
    try:
        t = datetime.fromisoformat((iso or "").strip())
    except ValueError:
        return ""
    now = now or datetime.now()
    if t.tzinfo is not None and now.tzinfo is None:
        t = t.astimezone().replace(tzinfo=None)
    secs = (now - t).total_seconds()
    if secs < 60:
        return "刚刚"
    if secs < 3600 and t.date() == now.date():
        return f"{int(secs // 60)} 分钟前"
    if t.date() == now.date():
        return t.strftime("%H:%M")
    if t.date() == (now - timedelta(days=1)).date():
        return "昨天"
    if t.year == now.year:
        return f"{t.month}/{t.day}"
    return f"{t.year}/{t.month}/{t.day}"


class SidebarMixin:
    """左侧栏所有 UI + 会话/项目状态管理。"""

    # RAG「知识库对话」分组的折叠键：它和编码「历史会话」都以 project_path=None 渲染，
    # 但折叠状态必须独立（含 \x00，绝不与任何真实项目路径相撞）。
    _RAG_FOLD_KEY = "\x00rag-workspace"

    # ── 构造 ──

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
        self._sidebar_search_query = ""
        self._sidebar_search_results = []
        self._sidebar_search_pending = False
        search_input = QLineEdit()
        search_input.setObjectName("sidebarSearch")
        search_input.setFixedHeight(34)
        search_input.setPlaceholderText("搜索会话（标题 / 内容）")
        search_input.setAccessibleName("搜索会话")
        search_input.setClearButtonEnabled(True)
        self._sidebar_search_icon = search_input.addAction(QIcon(), QLineEdit.LeadingPosition)
        self._sidebar_search_input = search_input
        self._sidebar_search_timer = QTimer(self)
        self._sidebar_search_timer.setSingleShot(True)
        self._sidebar_search_timer.setInterval(250)
        self._sidebar_search_timer.timeout.connect(
            lambda: self._start_sidebar_search(self._sidebar_search_input.text()))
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

        # 后台任务运行中数量：读后台注册表（加锁拷快照，很便宜），变了才改徽章
        self._bg_badge_timer = QTimer(self)
        self._bg_badge_timer.setInterval(2000)
        self._bg_badge_timer.timeout.connect(self._refresh_bg_badge)
        self._bg_badge_timer.start()
        self._style_sidebar_scroll()
        self._refresh_bg_badge()

    def _refresh_bg_badge(self):
        if not hasattr(self, "_bg_badge"):
            return
        try:
            from .. import background as _bg
            running = sum(1 for s in _bg.list_snapshots() if s.get("running") is True)
        except Exception:
            running = 0
        text = str(running) if running else ""
        if self._bg_badge.text() != text:
            self._bg_badge.setText(text)
            self._bg_badge.setVisible(bool(running))
            self.background_btn.setToolTip(
                (f"{running} 个后台命令运行中 · " if running else "")
                + "查看本次启动的后台命令、输出和停止结果")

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
        """按项目分组渲染：项目在上、无项目在下；每组的会话列表显示在组下方。

        索引是全量的（历史不因数量被清理），每组初始只显示前
        SIDEBAR_GROUP_VISIBLE_INITIAL 条，其余靠组尾的「加载更多」追加——
        展示数量是界面状态，与历史保留无关，刷新不重置用户已展开的数量。
        """
        # 清空
        while self.history_layout.count() > 1:
            item = self.history_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # 搜索态：用搜索结果替换分组列表（任何刷新都重渲染搜索视图，保持一致）
        if getattr(self, "_sidebar_search_query", ""):
            self._render_search_results()
            return

        from .. import projects as _projects
        from .. import session as _session

        # 排序键：更新时间倒序；同刻按 id 倒序——id 是"年月日_时分秒_微秒"，
        # 同一时刻创建的会话也能得到与重启无关的稳定顺序。保存旧会话会刷新它的
        # updated，把它带回所在分组的近期位置。
        def _recency(e):
            return (e.get("updated", ""), e.get("id", ""))

        # 按当前工作区（活动会话的 session_kind）过滤——两个工作区各显示各自会话，互不串。
        active_kind = getattr(_session.get_active(), "session_kind", "code")
        if active_kind == "rag":
            # 知识库工作区：扁平列表、独立标题、按更新时间倒序，不做项目分组/项目节点。
            rag_sessions = agent.list_sessions("__all__", kind="rag")
            rag_sessions.sort(key=_recency, reverse=True)
            self._render_project_group(None, "知识库对话", rag_sessions, is_active=True,
                                        collapse_key=self._RAG_FOLD_KEY, section=True)
            self.history_widget.setStyleSheet(self.history_widget.styleSheet())
            return

        all_sessions = agent.list_sessions("__all__", kind="code")
        all_sessions.sort(key=_recency, reverse=True)

        # 按 project 分组
        grouped = {}  # path -> list[session]
        for s in all_sessions:
            grouped.setdefault(s.get("project"), []).append(s)

        # 项目列表（用户主动添加的，保持顺序）；不在列表里但有 session 的项目作为"游离项目"附加
        registered = _projects.list_projects()
        registered_paths = [p["path"] for p in registered]
        orphan_paths = [k for k in grouped.keys() if k and k not in registered_paths]

        active_project = _projects.get_current()

        # 启动后首次渲染：除当前项目外的项目分组默认折叠（少干扰）。只做一次——之后
        # 用户手动展开/折叠的状态在本次会话里保留，不被后续刷新重置。
        if not getattr(self, "_collapsed_init_done", False):
            self._collapsed_init_done = True
            self._collapsed_projects = {
                p for p in (registered_paths + orphan_paths) if p != active_project
            }

        # 渲染顺序：注册项目 → 游离项目 → 无项目
        for p in registered:
            self._render_project_group(p["path"], p["name"], grouped.get(p["path"], []),
                                        is_active=(active_project == p["path"]))
        for path in orphan_paths:
            name = os.path.basename(path) or path
            self._render_project_group(path, name, grouped[path],
                                        is_active=(active_project == path))
        # 无项目放最下面
        no_proj = grouped.get(None, [])
        self._render_project_group(None, "无项目", no_proj,
                                    is_active=(active_project is None))

        # 刷新样式
        self.history_widget.setStyleSheet(self.history_widget.styleSheet())

    def _render_project_group(self, project_path, project_name, sessions, is_active,
                              collapse_key=None, section=False):
        """渲染一个分组：标题 + 该分组下的会话行。

        collapse_key：折叠状态用的键，默认用 project_path。RAG「知识库对话」与编码
        「无项目」都以 project_path=None 渲染，折叠状态却必须各自独立——RAG 传入
        独立的 collapse_key，避免折叠其一连带折叠另一个。

        section=True（知识库对话）：不折叠的小标题，没有箭头。

        展示数量同样按 collapse_key 独立维护（内存级）：初始只显示前
        SIDEBAR_GROUP_VISIBLE_INITIAL 条，组尾「显示更早的 N 条」按步长追加，刷新不重置；
        编码项目、无项目、知识库各自计数，互不串用。
        """
        if not hasattr(self, "_collapsed_projects"):
            self._collapsed_projects = set()
        fold_key = project_path if collapse_key is None else collapse_key
        collapsed = (not section) and fold_key in self._collapsed_projects

        title_btn = GroupHeader(project_name)
        title_btn.setObjectName("projectHeaderActive" if is_active else "projectHeader")
        title_btn.setFixedHeight(30)
        title_btn.setCursor(Qt.ArrowCursor if section else Qt.PointingHandCursor)
        title_btn.setToolTip(project_path or ("知识库对话" if section else "无项目（全局工作区）"))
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
            if is_active and project_path:
                chip = QLabel("当前")
                chip.setObjectName("sbChip")
                chip.setToolTip("当前项目")
                title_btn.add_right(chip)
            if collapsed and sessions:
                count = QLabel(str(len(sessions)))
                count.setObjectName("sbCount")
                count.setToolTip(f"{len(sessions)} 个会话")
                title_btn.add_right(count)

        from .. import projects as _projects
        if project_path and project_path in [p["path"] for p in _projects.list_projects()]:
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

        if not sessions:
            if section:
                self._insert_kb_empty_card()
            else:
                empty = QLabel("暂无对话")
                empty.setObjectName("historyEmptyHint")
                self.history_layout.insertWidget(self.history_layout.count() - 1, empty)
            return

        if not hasattr(self, "_group_visible_counts"):
            self._group_visible_counts = {}
        visible = self._group_visible_counts.get(fold_key, SIDEBAR_GROUP_VISIBLE_INITIAL)
        shown = sessions[:visible]

        import time as _time
        from .. import session as _session
        if not hasattr(self, "_gen_started"):
            self._gen_started = {}        # sid → 生成开始 monotonic 时间戳（转圈的悬停提示里显示用时）
        _seen_gen = set()
        indent = 10 if section else 26     # 分组下的会话往里缩一截，和箭头后的名字对齐
        for s in shown:
            sid = s["id"]
            title = s["title"]
            is_current = (sid == agent.current_session_id)
            # 右侧只放一个状态：生成中（转圈）/ 待确认（徽章）/ 后台跑完未看（绿点）/ 时间
            _so = _session.get(sid)
            is_pending = bool(_so and getattr(_so, "pending_confirm", None))
            is_gen = bool(_so and _so.is_generating)
            is_done_unseen = bool(_so and not is_gen and getattr(_so, "needs_redraw", False))

            row = HistoryRow()
            row.setObjectName("historyRow")
            row.setFixedHeight(32)
            row.setProperty("rowstate",
                            "generating" if is_gen else
                            "pending" if is_pending else
                            "done" if is_done_unseen else "")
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
                lambda pos, r=row, s=sid, t=title, g=is_gen: self._show_session_row_menu(r, s, t, g))
            row_layout.addWidget(btn, 1)

            rest = None
            if is_gen:
                _seen_gen.add(sid)
                start_ts = self._gen_started.get(sid)
                if start_ts is None:
                    start_ts = _time.monotonic()
                    self._gen_started[sid] = start_ts
                from .widgets import GeneratingBadge
                badge = GeneratingBadge(start_ts, spin_color=self._t("sb_accent"), compact=True)
                badge.setObjectName("historyRunSpinner")
                row_layout.addWidget(badge, 0, Qt.AlignVCenter)
            elif is_pending:
                row_layout.addWidget(self._make_state_badge("待确认", "warn"), 0, Qt.AlignVCenter)
            elif is_done_unseen:
                dot = QLabel()
                dot.setObjectName("sbDoneDot")
                dot.setFixedSize(7, 7)
                dot.setToolTip("后台已跑完，切过去查看")
                dot.setAccessibleName("后台已完成")
                row_layout.addWidget(dot, 0, Qt.AlignVCenter)
                row_layout.addSpacing(2)
            else:
                rest = QLabel(_relative_time(s.get("updated", "")))
                rest.setObjectName("sbTime")
                rest.setToolTip((s.get("updated") or "").replace("T", " ")[:16])
                row_layout.addWidget(rest, 0, Qt.AlignVCenter)
                row_layout.addSpacing(2)

            more = self._make_more_btn("更多操作")
            more.clicked.connect(lambda checked=False, r=row, s=sid, t=title, g=is_gen:
                                 self._show_session_row_menu(r, s, t, g))
            row_layout.addWidget(more, 0, Qt.AlignVCenter)
            row.set_hover_widgets(show_on_hover=[more], hide_on_hover=[rest])
            self.history_layout.insertWidget(self.history_layout.count() - 1, row)

        # 清掉已不再生成的会话的秒表起点（下次再生成重新计时）
        self._gen_started = {k: v for k, v in self._gen_started.items() if k in _seen_gen}

        hidden = len(sessions) - len(shown)
        if hidden > 0:
            more_btn = QPushButton(f"显示更早的 {hidden} 条")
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
        from .. import config as _config
        kb = getattr(_config, "RAG_KB_DIR", "") or ""
        name = os.path.basename(kb.rstrip("/\\")) if kb else ""
        card = QWidget()
        card.setObjectName("kbEmptyCard")
        card.setAttribute(Qt.WA_StyledBackground, True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(4)
        t = QLabel("还没有知识库对话")
        t.setObjectName("kbEmptyTitle")
        d = QLabel(f"新建一个，回答会从 {name} 里检索资料，并标出出处。" if name
                   else "先在上面选好知识库目录，再新建对话。")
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
        """展开某分组接下来的 SIDEBAR_GROUP_VISIBLE_STEP 条。

        展示数量是内存级界面状态：按分组键独立累加，普通刷新（重渲染）不重置；
        删除会话后剩余条数变少，按钮自然消失或按剩余量提示。
        """
        if not hasattr(self, "_group_visible_counts"):
            self._group_visible_counts = {}
        self._group_visible_counts[fold_key] = (
            self._group_visible_counts.get(fold_key, SIDEBAR_GROUP_VISIBLE_INITIAL)
            + SIDEBAR_GROUP_VISIBLE_STEP)
        self._refresh_session_list()

    def _toggle_project_fold(self, project_path):
        """收起/展开某项目下的历史会话(内存级状态,重新渲染列表)。"""
        if not hasattr(self, "_collapsed_projects"):
            self._collapsed_projects = set()
        if project_path in self._collapsed_projects:
            self._collapsed_projects.discard(project_path)
        else:
            self._collapsed_projects.add(project_path)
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
        """项目标题右键菜单：移除项目（仅注册项目可移除）。"""
        from .. import projects as _projects
        if project_path not in [p["path"] for p in _projects.list_projects()]:
            return
        from .context_menus import make_menu
        menu = make_menu(self)
        a_remove = QAction("从列表移除此项目", menu)
        a_remove.setIcon(self._svg_icon("trash_lucide.svg", self._t("sb_danger")))

        def _do_remove():
            name = (_projects.get_current_name() if _projects.get_current() == project_path
                    else os.path.basename(project_path))
            if not self._confirm_remove_project(name, project_path):
                return
            # 先从注册表移除项目；【成功后】再把它名下会话归到"无项目"。顺序反过来能避免
            # 移除存盘失败时出现"会话已归无项目、项目却还在列表"的不一致。
            if not _projects.remove_project(project_path):
                dialogs.warning(
                    self, "移除项目",
                    "移除未能保存（磁盘 / 权限问题），项目保持不变，请稍后重试。")
                return
            try:
                agent.move_sessions_to_no_project(project_path)
            except Exception:
                dialogs.warning(
                    self, "移除项目",
                    "项目已移除；个别会话的归类文件未能即时写入，已在内存中修正，下次保存会自动写正。")
            # 如果删除的是当前激活项目，切到无项目
            if _projects.get_current() is None:
                self._switch_project(None)
            else:
                self._refresh_session_list()
        a_remove.triggered.connect(_do_remove)
        menu.addAction(a_remove)
        self._exec_sidebar_menu(menu, anchor_widget)

    # ── 会话重命名 ──

    def _session_row_menu(self, session_id, title, generating=False):
        """会话「⋯」和右键共用的菜单：重命名 / 删除会话。生成中的会话删除置灰——
        要删先停（和早先「生成中不给 ×」同一条规则）。单独成函数，测试能直接拿到菜单项。"""
        from .context_menus import add_item, make_menu
        menu = make_menu(self)
        a_rename = add_item(menu, "重命名",
                            lambda s=session_id, t=title: self._rename_session_dialog(s, t))
        a_rename.setIcon(self._svg_icon("square-pen.svg", self._t("menu_text")))
        menu.addSeparator()
        a_del = add_item(menu, "删除会话",
                         lambda s=session_id, t=title: self._confirm_delete_session(s, t),
                         enabled=not generating)
        a_del.setIcon(self._svg_icon("trash_lucide.svg", self._t("sb_danger")))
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
        """弹输入框改名：非空校验 → agent.rename_session（三处一起改）→ 刷新侧栏。"""
        text, ok = dialogs.get_text(self, "重命名会话", "会话标题", old_title or "")
        if not ok:
            return
        text = (text or "").strip()
        if not text:
            self._show_toast("会话标题不能为空")
            return
        try:
            renamed = agent.rename_session(session_id, text)
        except Exception as e:
            self._show_toast(f"重命名失败：{e}", 3000)
            return
        if not renamed:
            self._show_toast("会话不存在或已被删除")
        self._refresh_session_list()

    # ── 跨会话搜索 ──

    def _start_sidebar_search(self, text):
        """防抖到期 / 回车：设查询词，后台线程扫描会话正文，结果经 bridge 回主线程。

        扫描放 worker 线程：search_sessions 要逐个读会话正文（可能很大），绝不能卡 UI。
        空查询 → 立即恢复分组列表。kind 跟随当前工作区（编码/知识库各搜各的）。
        """
        text = (text or "").strip()
        self._sidebar_search_query = text
        if not text:
            self._sidebar_search_results = []
            self._sidebar_search_pending = False
            self._refresh_session_list()
            return
        self._sidebar_search_pending = True
        self._refresh_session_list()          # 先显示「搜索中…」
        from .. import session as _session
        kind = getattr(_session.get_active(), "session_kind", "code")
        import threading
        # 数据根是线程本地的：worker 必须继承启动时刻的根，否则 Web 多用户模式下
        # 会读到默认根（别人的数据），测试里也会读不到隔离目录。与 send worker 同套路。
        from .. import paths as _paths
        inherited_root = _paths.get_data_dir()

        def _work():
            _paths.set_data_dir(inherited_root)
            try:
                results = agent.search_sessions(text, kind=kind)
            except Exception:
                results = []
            finally:
                _paths.set_data_dir(None)
            self.bridge.session_search_done.emit(text, results)

        threading.Thread(target=_work, daemon=True).start()

    def _on_session_search_done(self, text, results):
        """bridge.session_search_done 槽（主线程）：丢弃过期结果，渲染最新命中。"""
        if text != self._sidebar_search_query:
            return                            # 用户又改了词，这次结果已过期
        self._sidebar_search_results = results or []
        self._sidebar_search_pending = False
        self._refresh_session_list()

    def _render_search_results(self):
        """把搜索结果渲染成扁平列表（替换分组视图）：标题 + 命中预览，点击跳转。"""
        def _add_hint(txt):
            lbl = QLabel(txt)
            lbl.setObjectName("historyEmptyHint")
            self.history_layout.insertWidget(self.history_layout.count() - 1, lbl)

        if self._sidebar_search_pending:
            _add_hint("搜索中…")
            return
        results = self._sidebar_search_results
        if not results:
            _add_hint("无匹配会话")
            return
        for r in results:
            sid = r["id"]
            title = r.get("title") or "新对话"
            is_current = (sid == agent.current_session_id)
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
            # 副行：命中预览（正文命中）或「标题命中」；跨项目时带上项目名帮助区分
            snippet = r.get("snippet") or ("标题命中" if r.get("match_in_title") else "")
            proj = r.get("project")
            tag = os.path.basename(proj) if proj else "无项目"
            sub_text = f"{tag} · {snippet}" if snippet else tag
            sub = QLabel(sub_text)
            sub.setObjectName("searchResultSub")
            sub.setWordWrap(False)
            sub.setTextFormat(Qt.PlainText)
            sub.setStyleSheet(
                f"QLabel#searchResultSub {{ color: {self._t('history_label')};"
                f" font-size: 11px; background: transparent; padding-left: 2px; }}")
            sub.setToolTip(snippet or title)
            vbox.addWidget(sub)
            self.history_layout.insertWidget(self.history_layout.count() - 1, row)

    def _clear_sidebar_search(self):
        """清空搜索态（切工作区时调用）：不复触发搜索，随后由调用方刷新列表。"""
        if not hasattr(self, "_sidebar_search_input"):
            return
        self._sidebar_search_timer.stop()
        self._sidebar_search_query = ""
        self._sidebar_search_results = []
        self._sidebar_search_pending = False
        self._sidebar_search_input.blockSignals(True)
        self._sidebar_search_input.clear()
        self._sidebar_search_input.blockSignals(False)

    def _stop_session_generation(self, sess, wait: bool = False, timeout: float = 3.0):
        """停一条（可能是后台）会话的 worker。

        忙碌判据是 worker 线程本身而非 is_generating 标志（B09a）：非阻塞停止会
        立刻把标志清 False，线程却还在收尾——此时删正文，收尾的 save_session 会把
        已删会话原样存回来。wait=True 时 join 到线程真正退出为止。
        """
        if sess is None or not self._worker_alive(sess):
            return True
        import threading
        thread = getattr(sess, "thread", None) or getattr(sess, "last_worker", None)
        sess.stop_flag = True
        pc = getattr(sess, "pending_confirm", None)
        if pc:
            try:
                # 各种挂起请求的元组最后两项都是 (回传结果的 dict, event)；选择卡不写答案，
                # 工具回「没等到回答」
                result_holder, done_event = pc[-2], pc[-1]
                if result_holder is not None:
                    result_holder["allow"] = False
                done_event.set()
            except Exception:
                pass
            sess.pending_confirm = None
        if wait and thread and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():
                return False
        sess.is_generating = False
        if sess.thread is thread:
            sess.thread = None
        return True

    def _confirm_delete_session(self, session_id, title):
        """菜单里的「删除会话」：先确认（删了找不回来：聊天记录、截图、文件撤销记录一起删）。"""
        from . import dialogs
        name = (title or "").strip() or "新对话"
        if dialogs.confirm_danger(
            self, "删除会话？", f"确认删除「{name}」？", "删除", glyph="trash",
            informative="聊天记录和它截过的图会一起删除，删了找不回来；它改过的文件留着，但不能再一键撤销。",
        ):
            self._delete_session(session_id)

    def _delete_session(self, session_id):
        from .. import session as _session
        _sess = _session.get(session_id)
        if _sess is not None:
            # B09a：会话要没了，挂着的待启动请求一并取消（不发给别的会话）
            self._cancel_pending_run(_sess, "会话已删除，待发送的消息已取消")
        if _sess is not None and self._worker_alive(_sess):
            # 忙碌判据是线程而非 is_generating：非阻塞停止已清掉标志、旧线程还在收尾，
            # 现在删正文，收尾的 save_session 会把已删会话连正文带索引原样存回来。
            # 必须等到线程真正退出再删；等不到（卡在长工具里）就明说放弃。
            if agent.current_session_id == session_id:
                if not self._force_stop_generation(wait=True):
                    self._show_toast("会话仍在结束中，删除未执行，请稍后再试", 3000)
                    return
            else:
                if not self._stop_session_generation(_sess, wait=True):
                    self._show_toast("会话仍在结束中，删除未执行，请稍后再试", 3000)
                    return
        # 会话结束时的钩子（SessionEnd）：后台跑，不挡删除
        if _sess is not None:
            try:
                from .. import hooks as _hooks
                _hooks.session_end(_sess, "delete")
            except Exception:
                pass
        # 删除会话前回收其 worktree
        try:
            from ..worktree import finish
            if _sess and getattr(_sess, "worktree", None):
                finish(_sess, apply_changes=False)
        except Exception:
            pass
        agent.delete_session(session_id)
        if agent.current_session_id == session_id:
            from ..roles import get_system_prompt
            agent.chat_history.clear()
            # 用 get_system_prompt() 而不是裸 SYSTEM_PROMPT，保留角色卡 / 项目上下文 / .lingxirules
            agent.chat_history.append(SystemMessage(content=get_system_prompt()))
            state.current_session_id = None
            state.current_session_title = None
            self.chat_area.clear()
        self._refresh_session_list()

    def _load_session(self, session_id):
        from .. import session as _session
        _prev = _session.get_active()  # 切换前的会话，新建会话继承它的 model/mode
        # B09b：切走前把旧会话的队列暂停（保留条目；尚未接纳的派发等待由
        # 下面的 _cancel_pending_run 取消）。在保存前改，本次 save 顺带落盘。
        self._queue_pause_for_switch(_prev)
        # 存当前 active（不打断正在后台跑的会话；save 内部会把它 re-key 进注册表）
        agent.save_session()
        # 命中注册表 → 该会话已在内存（可能正在后台跑），直接切 active，绝不重读盘覆盖它。
        target = _session.get(session_id)
        # 但要校验它【确实仍是这个会话】：reset_history（切角色卡 / 恢复默认）会把某个 Session
        # 对象"回收"成空白新对话（current_session_id 置 None、历史清空），却仍以旧 id 留在注册表。
        # 若不校验，点击侧栏该会话会命中这个被清空的陈旧对象、显示空白且不重读盘（本会话"加载
        # 不出来"，直到新对话把它挤掉才恢复）。id 不匹配即视为未命中、重新读盘。
        if target is not None and getattr(target, "current_session_id", None) != session_id:
            target = None
        if target is None:
            # 未打开：新建 Session 读盘填充并注册（key = session_id）
            target = _session.Session()
            # 历史会话不持久化 model → 继承当前会话的 model/mode 作起点（之后随该会话独立）
            target.current_model_index = _prev.current_model_index
            target.agent_mode = _prev.agent_mode
            target.reasoning_effort = _prev.reasoning_effort
            target.rag_mode = _prev.rag_mode
            if not agent.load_session(session_id, session=target):
                return
            _session.register(target)
        if _prev is not target:
            # B09a：离开当前会话，挂待启动请求的消息不跟着走（也不发给新会话）——
            # 明确取消，输入保留在输入框。
            self._cancel_pending_run(_prev, "已切换到其它会话，待发送的消息已取消（输入保留在输入框）")
        # 先挂上「正在重画」：设成前台之后、重画完之前 worker 到的事件只记 log，重画完一起重放
        # （_redraw_chat_live 收尾时关掉；中途出异常也由下面的 finally 关掉，不会一直不实时显示）
        with target.render_lock:
            target.replay_pending = True
        try:
            self._switch_to_session(target, session_id)
        finally:
            with target.render_lock:
                target.replay_pending = False

    def _switch_to_session(self, target, session_id):
        from .. import session as _session
        _session.set_active(target)
        target.needs_redraw = False  # 切过去查看了 → 清"完成未读"标记（侧栏绿点消失）
        self._sync_header_from_session()  # 顶栏 model/Plan-Act/思考 同步到该会话
        self._refresh_token_label_from_session()  # 底部 token 刷成该会话的累计用量

        # 分类感知：rag 会话与代码项目彻底解耦——不激活/不修改全局编码项目，只校验知识库
        # 锚点；code 会话保持原有"跟随切项目"行为。
        from .. import projects as _projects
        is_rag = (getattr(target, "session_kind", "code") == "rag")
        if is_rag:
            # rag 不能用 Claude Code（CLI 无 search_knowledge）。历史会话不持久化 model、
            # 会继承切换前会话的 model——若继承到 CC，换成兼容 API 模型并刷新下拉。
            ci = self._compatible_model_index(target.current_model_index)
            if ci != target.current_model_index:
                target.current_model_index = ci
                self._sync_header_from_session()
            self._check_rag_session_anchor(target)
        else:
            session_project = self._get_session_project(session_id)
            if session_project != _projects.get_current():
                if not _projects.set_current(session_project):
                    from ..paths import logger
                    logger.warning(
                        f"切会话时项目切换未能持久化（重启后可能不一致）: {session_project}")
                state.current_project = session_project
                state.shell_cwd = None  # 切项目时 cd 上下文回新项目根
        # 系统提示词按【目标会话】的 kind 重建（此刻 state.rag_mode 已随 active）
        from ..roles import get_system_prompt
        if state.chat_history and isinstance(state.chat_history[0], SystemMessage):
            state.chat_history[0] = SystemMessage(content=get_system_prompt())

        # 重绘目标会话（state.chat_history 已代理到新 active=target）；正在后台跑的连同本轮
        # "还没固化到 chat_history"的渲染一起重放（render_log：当前流式 / 工具显示部分）。
        # _redraw_chat 画的是已固化的历史，render_log 是其后的当前部分，两者不重叠（每次
        # append chat_history 都会同步清空 render_log）。
        self._reset_render_state()
        self._redraw_chat_live(target)
        self._scroll_to_bottom()
        self._refresh_session_list()
        # 始终刷新指示条（项目可能没变，但会话的隔离状态可能不同）
        self._refresh_project_indicator()
        # 同步前台按钮态：目标会话正在后台跑 → 停止态；否则按输入框恢复（之后 worker 的
        # 后续输出会因为该会话已是 active 而实时渲染、接续上面重放的内容）
        if target.is_generating:
            self._update_btn_state("stop")
        else:
            self._update_btn_state("enabled" if self._has_input else "disabled")

        self._refresh_queue_panel()      # B09b：队列面板切到新会话的队列
        # 该会话在后台跑时积压的确认（命令/编辑）→ 现在切过来了，弹出来让用户处理。
        # worker 一直阻塞在 done.wait()，弹卡点完才会继续。
        pc = target.pending_confirm
        if pc is not None:
            target.pending_confirm = None
            if pc[0] == "command":
                self._on_confirm_request(pc[1], pc[2], pc[3])
            elif pc[0] == "ask":
                self._on_ask_user_request(pc[1], pc[2], pc[3])
            elif pc[0] == "plan":
                self._on_plan_request(pc[1], pc[2], pc[3])
            elif pc[0] == "hooks_trust":
                self._on_hooks_trust_request(pc[1], pc[2], pc[3])
            else:  # "edit"
                self._on_edit_confirm_request(pc[1], pc[2], pc[3], pc[4])

    def _get_session_project(self, session_id):
        """从 index 取指定 session 的 project 字段（不在 index 中返回 None）。"""
        for s in agent.list_sessions("__all__"):
            if s["id"] == session_id:
                return s.get("project")
        return None

    def _new_chat(self):
        """新建对话，类型 = 当前工作区（编码/知识库）。存旧会话、建新会话、切过去。
        创建 + 激活复用 RagSidebarMixin 的共享 helper，不复制会话构造/激活逻辑。"""
        from .. import session as _session
        _prev = _session.get_active()
        agent.save_session()
        self._remember_ws_active(_prev)
        kind = getattr(_prev, "session_kind", "code")   # 新会话沿用当前工作区
        self._activate_session(self.create_session_for_kind(kind))

    # ── 项目切换器 ──

    def _show_project_menu(self):
        # 知识库工作区禁用项目切换：切项目属于编码工作区，混着切会产生
        # session_kind="code" 却仍是 RAG 提示词的混合会话。先切回编码再切项目。
        from .. import session as _session
        if getattr(_session.get_active(), "session_kind", "code") == "rag":
            self._show_toast("知识库模式下不切换项目——请先在左侧切回「编码」工作区")
            return
        from .. import projects as _projects
        menu = QMenu(self)

        current = _projects.get_current()
        all_projects = _projects.list_projects()

        # "无项目（全局）" 永远在最上
        a_none = QAction("无项目（全局）", menu)
        a_none.setIcon(self._svg_icon("circle_lucide.svg", self._t("menu_text")))
        a_none.setCheckable(True)
        a_none.setChecked(current is None)
        a_none.triggered.connect(lambda: self._switch_project(None))
        menu.addAction(a_none)

        if all_projects:
            menu.addSeparator()
            for p in all_projects:
                a = QAction(p["name"], menu)
                a.setIcon(self._svg_icon("folder_lucide.svg", self._t("menu_text")))
                a.setCheckable(True)
                a.setChecked(current == p["path"])
                a.setToolTip(p["path"])
                a.triggered.connect(lambda checked=False, path=p["path"]: self._switch_project(path))
                menu.addAction(a)

        menu.addSeparator()

        a_add = QAction("添加项目...", menu)
        a_add.setIcon(self._svg_icon("plus_lucide.svg", self._t("menu_text")))
        a_add.triggered.connect(self._add_project)
        menu.addAction(a_add)

        if current is not None:
            a_remove = QAction("从列表移除当前项目", menu)
            a_remove.setIcon(self._svg_icon("trash_lucide.svg", self._t("menu_text")))
            a_remove.triggered.connect(self._remove_current_project)
            menu.addAction(a_remove)

        menu.exec(self.project_btn.mapToGlobal(self.project_btn.rect().bottomLeft()))

    def _switch_project(self, path):
        from .. import projects as _projects
        from ..roles import get_system_prompt
        from .. import session as _session

        # B09b：切项目 = 切会话，旧会话的队列暂停（条目保留，切回后明确恢复）
        self._queue_pause_for_switch(_session.get_active())
        # 1. 先存当前会话（用它自己锚定的 project；set_current 不会影响它的 tag）
        agent.save_session()

        # 2. 切换项目（全局当前项目 + tools 项目根）。持久化失败时提醒用户：内存里仍切
        #    过去（不打断操作），但重启可能回到旧项目，让用户知情而非静默不一致。
        if not _projects.set_current(path):
            dialogs.warning(
                self, "项目切换",
                "项目切换未能保存（磁盘 / 权限问题）。本次仍会切换，但重启后可能恢复为原项目。")
        state.current_project = path
        state.shell_cwd = None  # 切项目时 cd 上下文回新项目根
        # 切到的项目自动展开（点项目名 = 切换并展开;折叠靠左侧 ▸ 箭头）
        if hasattr(self, "_collapsed_projects"):
            self._collapsed_projects.discard(path)

        # 3. 新建空会话切过去（它的 project 首次 save 时锚定为新项目）。旧会话留注册表，
        #    若正在后台跑则继续——不再 _force_stop_generation、也不清空它的 chat_history
        #    （那会和正在跑的 worker 抢同一个 list，正是"无项目对话被归到新项目"的来源）。
        _prev = _session.get_active()  # 继承当前会话的 model/mode（切项目不改这些）
        # B09a：切项目 = 切到新会话，旧会话挂着的待启动请求明确取消（输入保留在输入框），
        # 绝不在后台把消息发进旧项目的会话。
        self._cancel_pending_run(_prev, "已切换项目，待发送的消息已取消（输入保留在输入框）")
        new_sess = _session.Session()  # 默认 session_kind="code"
        new_sess.current_model_index = _prev.current_model_index
        new_sess.agent_mode = _prev.agent_mode
        from .prefs import inherited_permission_mode
        new_sess.permission_mode = inherited_permission_mode(_prev)
        new_sess.reasoning_effort = _prev.reasoning_effort
        new_sess.rag_mode = False      # 切项目 = 编码工作区，绝不继承 rag_mode（防混合会话）
        _session.register(new_sess)
        _session.set_active(new_sess)  # 先激活，get_system_prompt 才按新会话（code + 新项目）生成
        new_sess.chat_history.append(SystemMessage(content=get_system_prompt()))

        # 4. UI
        self.chat_area.clear()
        self._reset_render_state()
        self._refresh_session_list()
        self._refresh_project_indicator()
        self._show_empty_state()
        self._update_btn_state("enabled" if self._has_input else "disabled")
        self._sync_header_from_session()
        self._refresh_token_label_from_session()

    def _add_project(self):
        from .. import projects as _projects
        path = QFileDialog.getExistingDirectory(self, "选择项目根目录", "")
        if not path:
            return
        if _projects.add_project(path):
            # 添加完成后自动切过去
            normalized = os.path.normpath(path).replace("\\", "/")
            self._switch_project(normalized)
        else:
            dialogs.warning(self, "添加失败", "该项目已存在或路径无效。", detail=path,
                            detail_label="选择的目录")

    def _confirm_remove_project(self, name, path):
        """移除项目前确认：默认「取消」（Enter 等于取消），和原来原生确认框的默认「否」一致。"""
        return dialogs.question(
            self, "移除项目？", f"从列表移除项目「{name}」？",
            dialogs.Yes | dialogs.No, dialogs.No,
            labels={dialogs.Yes: "移除", dialogs.No: "取消"}, tone="warning", glyph="folder",
            detail=path, detail_label="项目目录",
            footnote="不会删除磁盘上的项目文件；该项目下的历史会话会一并归到「无项目（全局）」。",
        ) == dialogs.Yes

    def _remove_current_project(self):
        from .. import projects as _projects
        current = _projects.get_current()
        if not current:
            return
        if not self._confirm_remove_project(_projects.get_current_name(), current):
            return
        # 先移除项目；成功后再迁移会话——避免移除存盘失败时"会话已归无项目、项目仍在"的不一致。
        if not _projects.remove_project(current):
            dialogs.warning(
                self, "移除项目",
                "移除未能保存（磁盘 / 权限问题），项目保持不变，请稍后重试。")
            return
        try:
            agent.move_sessions_to_no_project(current)
        except Exception:
            dialogs.warning(
                self, "移除项目",
                "项目已移除；个别会话的归类文件未能即时写入，已在内存中修正，下次保存会自动写正。")
        self._switch_project(None)
