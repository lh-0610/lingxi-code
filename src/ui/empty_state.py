"""没有消息时的欢迎页：图标、建议卡片（有项目 / 没项目两套）、窄窗口适配。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""
from .. import agent
from ..loop import PLAIN

if not PLAIN:                # 画控件的那些要的；外壳里的窗口（shell/app.py）用同一个类，欢迎页画在网页里
    from PySide6.QtCore import Qt, QSize, QTimer
    from PySide6.QtWidgets import (
        QWidget, QVBoxLayout, QPushButton, QLabel,
    )


class EmptyStateMixin:
    def _show_empty_state(self):
        """聊天为空时显示欢迎态。"""
        web = getattr(getattr(self, "chat_area", None), "show_welcome", None)      # 网页版消息区自己画
        if not hasattr(self, "chat_area") or (web is None and not hasattr(self, "empty_state")):
            return
        self._empty_state_visible = True
        if web is None:
            self._mark_empty("true")
        self.chat_area.clear()
        # 首次上手：一个可用模型都没有 → 显示"填 key"引导，藏掉点了会报错的建议 chips
        try:
            no_key = not agent.has_usable_model()
        except Exception:
            no_key = False
        if web is not None:
            web(**self._welcome(no_key))
            return
        if hasattr(self, "_empty_onboarding"):
            self._empty_onboarding.setVisible(no_key)
        for attr in ("_empty_title", "_empty_subtitle", "_empty_suggestions"):
            w = getattr(self, attr, None)
            if w is not None:
                w.setVisible(not no_key)
        self._refresh_empty_suggestion_set()
        self._position_empty_state()
        self.empty_state.show()
        self.empty_state.raise_()
        # 初次打开时 viewport 还没完成最终布局，立刻算出来的 width/height
        # 会偏小导致欢迎态居中错位；延迟几次再 reposition，覆盖到布局稳定后的尺寸。
        for delay in (0, 30, 120):
            QTimer.singleShot(delay, self, self._position_empty_state)

    def _clear_empty_state(self):
        if getattr(self, "_empty_state_visible", False):
            self._empty_state_visible = False
            qt = hasattr(self, "empty_state")
            if qt:
                self.empty_state.hide()
            self.chat_area.clear()
            if qt:
                self._mark_empty("false")

    def _mark_empty(self, on):
        """Qt 版的样式表认这个标记。"""
        self.chat_area.setProperty("empty", on)
        self.chat_area.style().unpolish(self.chat_area)
        self.chat_area.style().polish(self.chat_area)

    def _welcome(self, no_key) -> dict:
        """空白页上写什么（网页版）：没有可用模型时引导去设置，否则是和项目有关 / 通用的建议。"""
        from .. import session as _session
        if no_key:
            return {"title": self._SETUP_TITLE, "lines": self._SETUP_NOTE.split("\n"), "suggestions": (), "setup": True}
        project = bool(_session.current_project())
        return {"title": self._TITLE, "lines": [self._SUBTITLE], "setup": False,
                "suggestions": self._PROJECT_SUGGESTIONS if project else self._GENERAL_SUGGESTIONS}

    _TITLE, _SUBTITLE = "今天想聊点什么？", "灵犀时刻准备为你提供帮助"
    _SETUP_TITLE, _SETUP_NOTE = "还没有可用模型", "配置一个 API Key 后重启应用即可开始。\n只填你手头有的那一个就够用。"

    def _build_empty_state(self):
        if hasattr(self.chat_area, "show_welcome"):
            return
        self.empty_state = QWidget(self.chat_area.viewport())
        self.empty_state.setObjectName("emptyState")
        self.empty_state.setAttribute(Qt.WA_TransparentForMouseEvents, False)

        layout = QVBoxLayout(self.empty_state)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        logo = QLabel("灵")          # 和侧栏一样的圆形字标
        logo.setObjectName("emptyLogo")
        logo.setFixedSize(48, 48)
        logo.setAlignment(Qt.AlignCenter)

        title = QLabel(self._TITLE)
        title.setObjectName("emptyTitle")
        title.setAlignment(Qt.AlignCenter)
        self._empty_title = title

        subtitle = QLabel(self._SUBTITLE)
        subtitle.setObjectName("emptySubtitle")
        subtitle.setAlignment(Qt.AlignCenter)
        self._empty_subtitle = subtitle

        layout.addWidget(logo, 0, Qt.AlignHCenter)
        layout.addSpacing(6)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        # 首次上手引导：一个可用模型都没有时显示（默认隐藏，_show_empty_state 按 has_usable_model 切换）。
        # 复用 emptyTitle/emptySubtitle/emptySuggestion 的 objectName → 直接套用主题样式，无需改 theme。
        self._empty_onboarding = QWidget()
        ob_layout = QVBoxLayout(self._empty_onboarding)
        ob_layout.setContentsMargins(0, 4, 0, 0)
        ob_layout.setSpacing(12)
        ob_hint = QLabel(self._SETUP_TITLE)
        ob_hint.setObjectName("emptyTitle")
        ob_hint.setAlignment(Qt.AlignCenter)
        ob_btn = QPushButton("打开设置")
        ob_btn.setObjectName("emptySuggestion")
        ob_btn.setIcon(self._svg_icon("settings_lucide.svg", self._t("brand_color")))
        ob_btn.setIconSize(QSize(16, 16))
        ob_btn.setCursor(Qt.PointingHandCursor)
        ob_btn.clicked.connect(self._open_settings_menu)
        ob_note = QLabel(self._SETUP_NOTE)
        ob_note.setObjectName("emptySubtitle")
        ob_note.setAlignment(Qt.AlignCenter)
        ob_layout.addWidget(ob_hint)
        ob_layout.addWidget(ob_note)
        ob_layout.addWidget(ob_btn, 0, Qt.AlignHCenter)
        layout.addWidget(self._empty_onboarding, 0, Qt.AlignHCenter)
        self._empty_onboarding.hide()
        self._empty_onboarding_btn = ob_btn

        # 建议（两列小卡片）：打开了项目就给和这个项目相关的，没有项目给通用的。点一下填进输入框
        from PySide6.QtWidgets import QGridLayout
        suggestions = QWidget()
        suggestions.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        sug_v = QVBoxLayout(suggestions)
        sug_v.setContentsMargins(0, 20, 0, 0)
        sug_v.setSpacing(0)
        self._empty_suggestion_buttons = []
        self._empty_suggestion_sets = {}
        self._empty_suggestion_grids = []
        for kind, items in (("project", self._PROJECT_SUGGESTIONS), ("general", self._GENERAL_SUGGESTIONS)):
            box = QWidget()
            grid = QGridLayout(box)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(10)
            for i, (icon_file, text, compact_text) in enumerate(items):
                btn = QPushButton(text)
                btn.setIcon(self._svg_icon(icon_file, self._t("mv_text_sec")))
                btn.setIconSize(QSize(16, 16))
                btn.setObjectName("emptySuggestion")
                btn.setCursor(Qt.PointingHandCursor)
                btn.setMinimumWidth(0)
                btn.clicked.connect(lambda checked=False, t=text: self._use_suggestion(t))
                grid.addWidget(btn, i // 2, i % 2)
                self._empty_suggestion_buttons.append((btn, icon_file, text, compact_text))
            sug_v.addWidget(box, 0, Qt.AlignHCenter)
            self._empty_suggestion_sets[kind] = box
            self._empty_suggestion_grids.append(grid)
        layout.addWidget(suggestions, 0, Qt.AlignHCenter)
        self._empty_suggestions = suggestions

        self.empty_state.hide()

    # 空状态的建议：(图标, 完整文字, 窄窗口时的短文字)
    _PROJECT_SUGGESTIONS = (
        ("folder_open_lucide.svg", "讲讲这个项目的结构", "项目结构"),
        ("scan-search.svg", "找出最近改动里可能的问题", "检查改动"),
        ("flask-conical.svg", "跑一遍测试，看看哪里失败", "跑测试"),
        ("file-pen.svg", "给 README 补一段安装说明", "补 README"),
    )
    _GENERAL_SUGGESTIONS = (
        ("code_lucide.svg", "解释这段代码的逻辑", "解释代码"),
        ("file_text_lucide.svg", "总结一下这篇文档", "总结文档"),
        ("sparkles_lucide.svg", "帮我生成一张插画", "生成插画"),
        ("wand-sparkles.svg", "帮我写一个小脚本", "写脚本"),
    )

    def _refresh_empty_suggestion_set(self):
        """打开了项目就显示和项目相关的建议，没有项目显示通用的。"""
        sets = getattr(self, "_empty_suggestion_sets", None)
        if not sets:
            return
        from .. import session as _session
        has_project = bool(_session.current_project())
        sets["project"].setVisible(has_project)
        sets["general"].setVisible(not has_project)

    def _refresh_empty_state_layout(self, viewport_width=None):
        """刷新空状态的图标色与窄屏文案，避免首屏 chip 在小窗口里挤出视口。"""
        if viewport_width is None and hasattr(self, "chat_area"):
            viewport_width = self.chat_area.viewport().width()
        compact = bool(viewport_width and viewport_width < 620)
        for grid in getattr(self, "_empty_suggestion_grids", []):
            grid.setHorizontalSpacing(8 if compact else 10)

        btn = getattr(self, "_empty_onboarding_btn", None)
        if btn is not None:
            btn.setIcon(self._svg_icon("settings_lucide.svg", self._t("brand_color")))
            btn.setIconSize(QSize(16, 16))

        for item in getattr(self, "_empty_suggestion_buttons", []):
            btn, icon_file, full_text, compact_text = item
            btn.setText(compact_text if compact else full_text)
            btn.setIcon(self._svg_icon(icon_file, self._t("mv_text_sec")))
            btn.setIconSize(QSize(15 if compact else 16, 15 if compact else 16))
            btn.setMinimumHeight(36 if compact else 40)
            btn.setFixedWidth(140 if compact else 240)

    def _position_empty_state(self):
        if not hasattr(self, "empty_state"):
            return
        vp = self.chat_area.viewport()
        self._refresh_empty_state_layout(vp.width())
        # 让 widget 自然 sizeToContent
        self.empty_state.adjustSize()
        sh = self.empty_state.sizeHint()
        w, h = sh.width(), sh.height()

        # chat_area 的 CSS padding 是 28/28/18/52（左右不对称），
        # 直接用 viewport 中心居中会偏右。
        # 改用 chat_area 的几何中心做视觉中心，再换算成 viewport 内的坐标。
        chat_w = self.chat_area.width()
        chat_h = self.chat_area.height()
        vp_offset = vp.mapTo(self.chat_area, vp.rect().topLeft())

        target_x = chat_w // 2 - vp_offset.x() - w // 2
        # 垂直方向：在 chat_area 几何中心略偏下（+40 把内容压向下方视觉重心）
        target_y = chat_h // 2 - vp_offset.y() - h // 2

        x = max(0, target_x)
        y = max(34, target_y)
        self.empty_state.setGeometry(x, y, w, h)

    def _use_suggestion(self, text):
        self.entry.setPlainText(text)
        self.entry.setFocus()
        self._check_input_state()
