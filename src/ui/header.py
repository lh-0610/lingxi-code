"""顶栏构造 + 按钮样式（mixin for ChatUI）。

抽出来的整块顶栏 + 散落各处的按钮样式代码：

- 顶栏构造：撤销 / 隔离 / 角色卡 / 搜索 / 主题切换 / 任务面板
  （模型选择与思考强度已挪到输入框底栏的模型按钮，见 chat_window._show_model_menu）
- 顶栏响应式：窗口窄到一定宽度时按钮压缩成"图标 + 短词"或纯图标
- 按钮样式：所有 `_style_*_btn` 都在这里（含输入区的 img/mic/tts 按钮）
- 角色卡 UI：加载 / 清除 / 状态恢复

依赖宿主：self._t / self._svg_icon / self.theme / self._toggle_sidebar /
self._toggle_theme / self._show_toast / self._append_html /
self._refresh_session_list / self._refresh_header_compactness
"""
import os

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFileDialog, QGridLayout, QHBoxLayout, QLabel, QMenu,
    QPushButton, QWidget,
)

from .. import agent
from ..control import ChatControl, header_view
from ..control.sessions import role_choices
from ._base import BASE_DIR
from .control_host import control_of
from .helpers import _make_upload_icon


class HeaderMixin:
    """顶栏 + 全部按钮样式 + 角色卡 UI。"""

    web_header = None        # 网页版顶栏（web_header.WebHeader）；None 就是下面这套 Qt 按钮

    # ── 顶栏构造 ──

    def _build_web_header(self, column):
        """网页版：按钮画在网页里，布局里只留占位的控件。窗口按钮还是 Qt 的，和占位的叠在同一格里、靠右上角。"""
        from .web_header import WebHeader
        self._header_bar = QWidget()
        self._header_bar.setFixedHeight(56)
        self._header_bar.setAttribute(Qt.WA_TransparentForMouseEvents)
        row = QGridLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        column.addLayout(row)
        row.addWidget(self._header_bar, 0, 0)
        fc = getattr(self, "_frameless", None)
        if fc is not None:
            row.addWidget(fc.buttons, 0, 0, Qt.AlignRight | Qt.AlignTop)
            self.chat_area.buttons_width = fc.buttons.width()
        self.web_header = WebHeader(self.chat_area, self)

    def _build_header(self, parent_layout):
        """顶栏（设计稿 A5）：左边侧栏开关；右边一排不带边框的图标按钮——
        撤销、隔离、角色、搜索、深浅色、任务面板。模型和思考强度在输入框底栏
        （chat_window 的 model_btn），顶栏不再放这两样。
        样式在 theme.py 的 #header 段，按钮只设 class / on 属性和按状态现画的图标。"""
        header = QWidget()
        header.setObjectName("header")
        header.setFixedHeight(56)
        self._header_bar = header        # 折叠档位按【顶栏自己的宽度】判断（见 _refresh_header_compactness）
        layout = QHBoxLayout(header)
        layout.setContentsMargins(12, 0, 14, 0)
        layout.setSpacing(6)

        toggle_btn = self._header_button("", "icon", "收起 / 展开侧栏")
        toggle_btn.setObjectName("toggleBtn")
        toggle_btn.clicked.connect(self._toggle_sidebar)
        self.sidebar_toggle_btn = toggle_btn
        layout.addWidget(toggle_btn)

        # 品牌字符 — 灵犀（仅在主题 brand_visible 打开时显示）
        self.header_brand = QLabel("灵犀")
        self.header_brand.setObjectName("headerBrand")
        layout.addWidget(self.header_brand)
        self.header_brand_dot = QLabel("·")
        self.header_brand_dot.setObjectName("headerBrandDot")
        layout.addWidget(self.header_brand_dot)
        # 品牌已移到侧栏（灵 logo + 灵犀 / local & cloud），顶栏默认不重复显示，留空间给控件。
        # 由主题 token brand_visible 控制（当前两主题都为 "false"），与 _apply_theme 同源。
        brand_visible = self._t("brand_visible") == "true"
        self.header_brand.setVisible(brand_visible)
        self.header_brand_dot.setVisible(brand_visible)

        # 模型选择与思考强度已挪到输入框底栏的模型按钮（chat_window 的 model_btn /
        # _show_model_menu）——顶栏不放模型下拉和"思考"开关，左侧只留侧栏开关。
        layout.addStretch()

        # 撤销按钮：用 file_history 的写前备份复原 AI 最近一次文件修改。无可撤销记录时按钮禁用
        self.undo_btn = self._header_button("撤销", "ghost")
        self.undo_btn.clicked.connect(self._on_undo_click)
        self._style_undo_btn()
        layout.addWidget(self.undo_btn)

        # 隔离模式按钮（Git worktree 保护主目录）
        self.isolation_btn = self._header_button("隔离", "ghost")
        self.isolation_btn.clicked.connect(self._toggle_isolation)
        self._style_isolation_btn()
        self.isolation_btn.setVisible(False)  # 无项目时隐藏
        layout.addWidget(self.isolation_btn)

        # 计划 / 执行 已挪到输入框底栏的"模式"菜单（五种权限模式，见 permission_modes.py）。
        # 注：「编码/知识库」模式入口和知识库管理控件在左侧栏（rag_sidebar.py），顶栏不放

        # 角色卡按钮
        self.role_btn = self._header_button("默认助手", "ghost")
        self._style_role_btn(active=False)
        self.role_btn.clicked.connect(self._load_role_card)
        layout.addWidget(self.role_btn)

        # 对话内搜索（Ctrl+F）
        self.search_btn = self._header_button("", "icon", "在对话中搜索（Ctrl+F）")
        self.search_btn.clicked.connect(lambda _=False: self._toggle_search())
        layout.addWidget(self.search_btn)

        # 深浅色切换：图标是"切过去会变成什么"——浅色下显示月亮
        self.theme_btn = self._header_button("", "icon")
        self.theme_btn.setObjectName("themeBtn")
        self.theme_btn.clicked.connect(self._toggle_theme)
        layout.addWidget(self.theme_btn)

        # 侧栏浏览器（模型和人共用的那个页面）：已开就切过去，关过就开上次的地址，没有就空白页
        self.browser_btn = self._header_button("", "icon", "浏览器：模型和你共用的侧栏页面")
        # 同任务面板按钮：浏览器开着（右侧面板显示着、当前是网页标签）时按下态，再点收起
        self.browser_btn.setCheckable(True)
        self.browser_btn.clicked.connect(lambda _=False: self._open_browser_from_header())
        layout.addWidget(self.browser_btn)

        # 任务面板开关：面板停靠在右侧，这里收起 / 展开（选择会被记住）
        self.task_panel_btn = self._header_button("", "icon", "任务面板：要求、计划、验证状态与证据")
        self.task_panel_btn.setCheckable(True)
        self.task_panel_btn.toggled.connect(lambda _: self._style_task_panel_btn())
        self.task_panel_btn.clicked.connect(lambda _=False: self._toggle_task_panel())
        self._style_task_panel_btn()
        layout.addWidget(self.task_panel_btn)

        # 自绘标题栏（Windows）：最小化 / 最大化 / 关闭排在顶栏这一行最右边，贴着窗口右边缘
        fc = getattr(self, "_frameless", None)
        if fc is not None:
            layout.addSpacing(8)
            layout.addWidget(fc.buttons, 0, Qt.AlignTop)
            layout.setContentsMargins(12, 0, 0, 0)

        parent_layout.addWidget(header)
        self._refresh_header_icons()

    def _browser_shown(self) -> bool:
        """右侧面板显示着、而且当前是网页标签（不是文件 / 后台标签）。"""
        from .file_panel import is_browser_key
        fp = getattr(self, "file_panel", None)
        return bool(fp is not None and not fp.isHidden() and is_browser_key(fp.current_path()))

    def _open_browser_from_header(self):
        """顶栏地球：浏览器开着就收起（同标签条上的「收起 ×」，标签和网页都保留），
        没开 / 面板在看别的标签就打开或切到浏览器。"""
        if self._browser_shown():
            self.file_panel.collapse()
        else:
            self.file_panel.open_last_browser()
            self._settle_file_panel()
        self._sync_browser_btn()

    def _sync_browser_btn(self):
        """地球按钮的按下态跟着面板走：模型拉起浏览器、点「收起 ×」、切标签、关标签都会变。"""
        if self.web_header is not None:
            self.web_header.refresh()
            return
        btn = getattr(self, "browser_btn", None)
        if btn is None:
            return
        v = header_view.browser(self._browser_shown())
        if btn.isChecked() != v.on:
            btn.setChecked(v.on)
        btn.setIcon(self._svg_icon(v.icon, self._header_icon_color(btn)))
        btn.setToolTip(v.tip)

    def _header_button(self, text, kind, tip=""):
        btn = QPushButton(text)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setProperty("class", kind)
        btn.setIconSize(QSize(16, 16))
        if tip:
            btn.setToolTip(tip)
            btn.setAccessibleName(tip.split("：")[0].split("（")[0])
        return btn

    @staticmethod
    def _set_on(btn, on):
        """非 checkable 的"开着"状态（隔离中、已加载角色卡）：给 QSS 的 [on="true"] 用。"""
        if btn.property("on") != ("true" if on else "false"):
            btn.setProperty("on", "true" if on else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _header_icon_color(self, btn):
        if not btn.isEnabled():
            return self._t("mv_muted3")
        if btn.isChecked() or btn.property("on") == "true":
            return self._t("mv_indigo")
        return self._t("mv_text_sec")

    def _refresh_header_icons(self):
        """顶栏图标按当前主题和各按钮状态重画（图标是单色 pixmap，跟不了 QSS 的文字色）。"""
        specs = (
            ("sidebar_toggle_btn", "panel-left.svg"),
            ("undo_btn", "undo-2.svg"),
            ("role_btn", "user.svg"),
            ("search_btn", "search.svg"),
            ("theme_btn", header_view.theme(self.theme).icon),
            ("browser_btn", "globe.svg"),
            ("task_panel_btn", "panel-right.svg"),
        )
        for attr, icon in specs:
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setIcon(self._svg_icon(icon, self._header_icon_color(btn)))
        if hasattr(self, "theme_btn"):
            self.theme_btn.setToolTip(header_view.theme(self.theme).tip)
            self.theme_btn.setAccessibleName(self.theme_btn.toolTip())
        if hasattr(self, "isolation_btn"):
            on = self.isolation_btn.property("on") == "true"
            self.isolation_btn.setIcon(self._svg_icon(
                "unlock.svg" if on else "lock.svg", self._header_icon_color(self.isolation_btn)))

    # ── 顶栏响应式 ──

    # 顶栏窄到多宽收起哪些文字：control/header_view.py
    _HEADER_FULL_WIDTH = header_view.FULL_WIDTH
    _HEADER_COMPACT_WIDTH = header_view.COMPACT_WIDTH

    def _refresh_header_compactness(self):
        """顶栏变窄时先收文字、留图标，按钮之间不会互相压住。

        用【顶栏自己的宽度】判断，不用整窗宽度：侧栏和任务面板开着时，顶栏的可用宽度
        比窗口窄得多，按整窗算会判成"宽"而不折叠，按钮挤成一团。"""
        if self.web_header is not None:
            self.web_header.refresh()
            return
        w = self.width()
        _hdr = getattr(self, "_header_bar", None)
        if _hdr is not None and _hdr.width() > 0:
            w = _hdr.width()
        level = header_view.level_for(w)
        if hasattr(self, "undo_btn"):
            self.undo_btn.setText("" if level else "撤销")
        if hasattr(self, "isolation_btn"):
            active = self.isolation_btn.property("on") == "true"
            self.isolation_btn.setText("" if level else ("恢复" if active else "隔离"))
        if hasattr(self, "role_btn"):
            v = header_view.role(level)
            self.role_btn.setText(v.text)
            self.role_btn.setToolTip(v.tip)
        self._header_level = level

    # ── 顶栏按钮交互 ──

    def _on_model_changed(self, index):
        """用户亲手切换模型（输入框底栏的模型菜单调这里）。

        原顶栏下拉框的行为逐条保留：生成中先把这一轮停掉、切当前的模型、
        标记 `model_user_choice`（「继续任务」据此不再改回记录里的模型）、
        不支持思考的模型把档位归 off，最后补一次配置缺项提示。
        切会话的同步不走这里（那条路只重画按钮），不会误标成"用户选的"。
        """
        from .. import session as _session
        sess = _session.get_active()
        if sess.is_generating:
            self._force_stop_generation()
        agent.switch_model(index)
        sess.model_user_choice = True
        # 这个模型不支持思考：档位归 off，免得之后切到支持思考的模型时带着旧档位
        _, _, _, supports_think = agent.MODEL_LIST[index]
        if not supports_think:
            agent.set_reasoning(False)
        self._refresh_model_btn()
        self._show_current_model_config_warning()

    # 撤销、隔离的规则在 src/control/undo.py

    def _on_undo_click(self):
        ChatControl.on_undo_click(control_of(self))

    def _undo_wait(self, sess, checkpoint_id, sid, attempts):
        ChatControl.undo_wait(control_of(self), sess, checkpoint_id, sid, attempts)

    def _undo_still_owned(self, sess, sid) -> bool:
        return ChatControl.undo_still_owned(control_of(self), sess, sid)

    def _undo_workspace_for(self, sess) -> str:
        return ChatControl.undo_workspace_for(control_of(self), sess)

    def _perform_undo(self, sess, checkpoint_id, root):
        ChatControl.perform_undo(control_of(self), sess, checkpoint_id, root)

    def _toggle_isolation(self):
        ChatControl.toggle_isolation(control_of(self))

    def _sync_header_from_session(self):
        """切会话后把顶栏（模型 / 模式 / 隔离）同步到当前会话的状态。

        model / mode / 思考强度都是会话级——切到哪个会话，底栏的模型按钮就显示那个
        会话自己的模型和档位。这里只重画按钮、不经过 `_on_model_changed`，
        所以不会误标成"用户亲手选的模型"，也不会触发停止/重建 llm。"""
        from .. import session as _session
        sess = _session.get_active()
        if hasattr(self, "model_btn") or self.web_composer is not None:
            self._refresh_model_btn()
        if hasattr(self, "mode_btn") or self.web_composer is not None:
            self._refresh_mode_btn()       # 输入框底栏的模式按钮显示这个会话自己的模式
        # 侧栏「编码/知识库」入口跟随该会话的 session_kind（逻辑在 rag_sidebar.py）
        if hasattr(self, "_sync_rag_sidebar_from_session"):
            self._sync_rag_sidebar_from_session()
        # 知识库工作区是纯只读检索问答：隐藏编码专属控件（Plan/Act、撤销、角色卡）。
        # 项目/隔离由 _refresh_project_indicator 处理；模型/思考/主题保留。
        is_rag = getattr(sess, "session_kind", "code") == "rag"
        for _attr in ("mode_btn", "undo_btn", "role_btn"):
            _w = getattr(self, _attr, None)
            if _w is not None:
                _w.setVisible(not is_rag)
        if self.web_header is not None:
            self.web_header.refresh(undo=True)
        # 隔离按钮：知识库模式恒隐藏；编码模式跟随"有无项目"+ worktree 高亮
        if hasattr(self, "isolation_btn"):
            self.isolation_btn.setVisible(header_view.isolation().shown)
            if not is_rag:
                self._style_isolation_btn()
        if hasattr(self, "_refresh_header_compactness"):
            self._refresh_header_compactness()

    # ── 角色卡 ──

    def _restore_role_card_ui(self):
        """启动时恢复角色卡按钮状态"""
        name = agent.get_current_role_name()
        if self.web_header is not None:
            self.web_header.refresh()
        elif name:
            self._style_role_btn(active=True)
        else:
            self._style_role_btn(active=False)
        # 让窗口窄的时候角色名也跟着截断
        if hasattr(self, "_header_bar"):  # 主 UI 已构造完
            self._refresh_header_compactness()

    def _start_chat_for_role(self):
        ChatControl.start_chat_for_role(control_of(self))

    def _apply_role_card(self, path):
        ChatControl.apply_role_card(control_of(self), path)

    def _reset_role_card(self):
        ChatControl.reset_role_card(control_of(self))

    def _load_role_card(self, at=None):
        """角色菜单。at：弹在屏幕哪里（网页版给按钮的左下角），默认贴着角色按钮。"""
        # 弹出菜单：roles/ 快捷切换 / 导入 / 清除
        from .context_menus import show_icon, web_menu
        menu = web_menu(self) or QMenu(self)
        role_actions = {}
        current = agent.get_current_role_name()
        role_files = role_choices(os.path.join(BASE_DIR, "roles"))
        for name, path, on in role_files:
            action = show_icon(menu.addAction(self._svg_icon("id_card_lucide.svg", self._t("menu_text")), name), "id_card_lucide.svg")
            action.setCheckable(True)
            action.setChecked(on)
            role_actions[action] = path

        if role_files:
            menu.addSeparator()
        load_action = menu.addAction(self._svg_icon("folder_open_lucide.svg", self._t("menu_text")), "导入角色卡 (.md)")
        show_icon(load_action, "folder_open_lucide.svg")
        clear_action = menu.addAction(self._svg_icon("rotate_ccw_lucide.svg", self._t("menu_text")), "恢复默认角色")
        show_icon(clear_action, "rotate_ccw_lucide.svg")

        # 显示当前角色
        if current:
            menu.addSeparator()
            info = menu.addAction(f"当前: {current}")
            info.setEnabled(False)

        action = menu.exec(at or self.role_btn.mapToGlobal(self.role_btn.rect().bottomLeft()))

        if action in role_actions:
            self._apply_role_card(role_actions[action])

        elif action == load_action:
            path, _ = QFileDialog.getOpenFileName(
                self, "选择角色卡文件", "",
                "Markdown 文件 (*.md);;文本文件 (*.txt);;所有文件 (*)"
            )
            if path:
                self._apply_role_card(path)

        elif action == clear_action:
            self._reset_role_card()

    # ══════════════════════════════════════
    # 按钮样式（顶栏 + 输入区）
    # ══════════════════════════════════════

    def _style_task_panel_btn(self):
        self.task_panel_btn.setIcon(
            self._svg_icon("panel-right.svg", self._header_icon_color(self.task_panel_btn)))
        self.task_panel_btn.setToolTip(header_view.task_panel(self.task_panel_btn.isChecked()).tip)

    def _style_undo_btn(self):
        """撤销按钮配色：当前会话 + 当前实际工作区有可撤销记录时高亮，否则灰禁。"""
        if self.web_header is not None:
            self.web_header.refresh(undo=True)
            return
        v = header_view.undo()
        self.undo_btn.setEnabled(v.enabled)
        # 能撤时是正常的次要色，不能撤时灰掉（QSS :disabled）；图标跟着现画
        self.undo_btn.setIcon(self._svg_icon(v.icon, self._header_icon_color(self.undo_btn)))
        self.undo_btn.setToolTip(v.tip)

    def _style_isolation_btn(self):
        """隔离按钮：正在隔离时按下。

        只设图标 / 颜色 / tooltip，**不设文字**——文字（含窄屏折叠成纯图标）由
        _refresh_header_compactness 统一管理，否则两边抢着 setText、窄屏不折叠会重叠。
        """
        v = header_view.isolation()
        self._set_on(self.isolation_btn, v.on)     # 隔离中：QSS [on="true"] 浅主题色底
        self.isolation_btn.setIcon(self._svg_icon(v.icon, self._header_icon_color(self.isolation_btn)))
        self.isolation_btn.setToolTip(v.tip)
        # 文字按当前窗口宽度刷新（UI 已构造完才调，避免构造期半成品）
        if hasattr(self, "_header_bar"):
            self._refresh_header_compactness()

    def _style_role_btn(self, active):
        """加载了角色卡时按钮"开着"（浅主题色底），默认助手时是普通的次要色。"""
        self._set_on(self.role_btn, active)
        self.role_btn.setIcon(self._svg_icon("user.svg", self._header_icon_color(self.role_btn)))
        if hasattr(self, "_header_bar"):
            self._refresh_header_compactness()   # 按钮上的角色名由它按顶栏宽度写

    def _style_settings_btn(self):
        color = self._t('text_dim')
        hover_color = self._t('text')
        svg_path = os.path.join(BASE_DIR, "icons", "settings_lucide.svg")

        def _svg_to_icon(svg_str, clr, size=20):
            from PySide6.QtSvg import QSvgRenderer
            svg_filled = svg_str.replace('currentColor', clr)
            renderer = QSvgRenderer(svg_filled.encode('utf-8'))
            dpr = self.devicePixelRatioF() if hasattr(self, 'devicePixelRatioF') else 1.0
            px = QPixmap(int(size * dpr), int(size * dpr))
            px.fill(Qt.transparent)
            painter = QPainter(px)
            renderer.render(painter)
            painter.end()
            px.setDevicePixelRatio(dpr)
            return QIcon(px)

        if os.path.exists(svg_path):
            with open(svg_path, 'r', encoding='utf-8') as f:
                svg_tpl = f.read()
            self._settings_btn_icon = _svg_to_icon(svg_tpl, color)
            self._settings_btn_icon_hover = _svg_to_icon(svg_tpl, hover_color)
        else:
            self._settings_btn_icon = QIcon()
            self._settings_btn_icon_hover = QIcon()

        self.settings_btn.setText("")
        self.settings_btn.setIcon(self._settings_btn_icon)
        self.settings_btn.setIconSize(QSize(19, 19))

    def _style_img_btn(self):
        color = self._t('img_btn')
        hover_color = self._t('img_btn_hover')
        # 用 plus 图标（点击弹菜单：上传图片 / 导入项目）
        svg_path = os.path.join(BASE_DIR, "icons", "plus_lucide.svg")
        if os.path.exists(svg_path):
            from PySide6.QtSvg import QSvgRenderer
            with open(svg_path, 'r', encoding='utf-8') as f:
                svg_tpl = f.read()
            def _svg_to_icon(svg_str, clr):
                svg_filled = svg_str.replace('currentColor', clr)
                renderer = QSvgRenderer(svg_filled.encode('utf-8'))
                # 取设备像素比，画布渲染高分屏才不糊
                dpr = self.devicePixelRatioF() if hasattr(self, 'devicePixelRatioF') else 1.0
                px = QPixmap(int(24 * dpr), int(24 * dpr))
                px.fill(Qt.transparent)
                painter = QPainter(px)
                renderer.render(painter)
                painter.end()
                px.setDevicePixelRatio(dpr)
                return QIcon(px)
            self._img_btn_icon = _svg_to_icon(svg_tpl, color)
            self._img_btn_icon_hover = _svg_to_icon(svg_tpl, hover_color)
        else:
            self._img_btn_icon = _make_upload_icon(color)
            self._img_btn_icon_hover = _make_upload_icon(hover_color)
        self.img_btn.setIcon(self._img_btn_icon)
        self.img_btn.setIconSize(QSize(18, 18))
        self.img_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; padding: 0; border-radius: 6px; }"
            f"QPushButton:hover {{ background: {self._t('mv_header_bg')}; }}"
        )

    # 语音输入/朗读按钮样式（_style_mic_btn / _style_tts_btn）已随语音模块移除。
