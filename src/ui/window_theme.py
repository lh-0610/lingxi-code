"""主窗口的主题与样式：取主题色 _t、切换主题、全局样式表、提示框配色、设置弹窗入口、SVG 图标。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""
import os
import base64

from .. import agent
from ..loop import PLAIN
from ._base import BASE_DIR
from .theme import THEMES, build_stylesheet, save_theme_choice, set_active_theme

if not PLAIN:                # 画控件的那些要的；外壳里的窗口（shell/app.py）用同一个类，颜色归网页管
    from PySide6.QtCore import Qt
    from PySide6.QtGui import (
        QIcon, QPixmap, QPainter,
    )

    from .settings_dialog import SettingsDialog


class WindowThemeMixin:
    # ── 主题工具 ──
    def _t(self, key):
        """读取当前主题的 token 颜色"""
        return THEMES[self.theme][key]

    def _toggle_theme(self):
        """白天 ↔ 夜间。刷新全局样式和各处 chrome，再重绘消息流——
        消息块是构造时取的色，不重绘的话已经显示的内容会停在旧主题。
        正在生成时连同本轮还没进历史的部分一起重画（以前只画历史：正在写的回复、运行中的
        工具卡整片消失，之后的输出也落不回去）。"""
        self.theme = "light" if self.theme == "dark" else "dark"
        save_theme_choice(self.theme)
        self._apply_theme()
        self._redraw_chat_live()
        self._refresh_queue_panel()
        self._render_plan_panel()   # 面板里的状态行和证据也是按旧主题取的色

    # ── 设置弹窗 ──

    def _open_settings_menu(self):
        """齿轮按钮：弹出 VSCode 风格的设置对话框。"""
        dlg = SettingsDialog(self)
        if dlg.exec():
            self._on_config_applied(getattr(dlg, "applied_result", None), from_settings=True)

    def _apply_tooltip_style(self):
        """把 QToolTip 颜色强行刷成跟主题一致。

        QToolTip 是顶层弹窗，**不继承主窗口 setStyleSheet**。在 Windows 上 Qt 还会
        在多种情况下绕过 app.setStyleSheet 的 QToolTip 规则，用系统默认（黑底白字）。

        所以这里**三管齐下**全设上：
          1. app.setStyleSheet(QToolTip QSS) —— 标准路径
          2. app.setPalette(ToolTipBase/Text) —— Qt 优先级最高的色板系统
          3. QToolTip.setPalette(同) —— 类级 palette 兜底
        三条都设上，无论 Qt 走哪条路解析颜色，结果都跟我们主题一致。
        """
        from PySide6.QtWidgets import QApplication, QToolTip
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtCore import QTimer
        from .theme import build_app_qss

        app = QApplication.instance()
        if app is None:
            return

        bg = QColor(self._t("tooltip_bg"))
        fg = QColor(self._t("tooltip_text"))

        def _apply():
            # 1. QSS（tooltip + 全局滚动条：细圆角条、没有上下箭头）
            app.setStyleSheet(build_app_qss(self.theme))
            # 2. App palette（覆盖整个 app 的 ToolTipBase/Text 角色色板）
            app_palette = app.palette()
            app_palette.setColor(QPalette.ToolTipBase, bg)
            app_palette.setColor(QPalette.ToolTipText, fg)
            app_palette.setColor(QPalette.Inactive, QPalette.ToolTipBase, bg)
            app_palette.setColor(QPalette.Inactive, QPalette.ToolTipText, fg)
            app.setPalette(app_palette)
            # 3. QToolTip 类级 palette
            tooltip_palette = QToolTip.palette()
            tooltip_palette.setColor(QPalette.ToolTipBase, bg)
            tooltip_palette.setColor(QPalette.ToolTipText, fg)
            tooltip_palette.setColor(QPalette.Inactive, QPalette.ToolTipBase, bg)
            tooltip_palette.setColor(QPalette.Inactive, QPalette.ToolTipText, fg)
            QToolTip.setPalette(tooltip_palette)

        _apply()
        # 再延迟一次：有些场景 Qt 在 init 过程中会重置 palette，延一个 tick 再覆盖
        QTimer.singleShot(0, self, _apply)

    def _apply_theme(self):
        """重新生成全局 QSS，并刷新所有用 setStyleSheet 直接设置的 chrome。"""
        set_active_theme(self.theme)
        self.setStyleSheet(build_stylesheet(self.theme))
        self._apply_tooltip_style()  # 切主题时 tooltip 也跟着刷
        # 顶栏图标是按主题色现画的单色图（深浅色按钮还要换成月亮 / 太阳）
        if hasattr(self, "theme_btn"):
            self._refresh_header_icons()
        if self.web_header is not None:
            self.web_header.refresh()          # 图标颜色跟着页面的 CSS 变量走，只有月亮 / 太阳要换
        # 品牌字符在白天主题里隐藏，夜间显示
        if hasattr(self, "header_brand"):
            visible = self._t("brand_visible") == "true"
            self.header_brand.setVisible(visible)
            self.header_brand_dot.setVisible(visible)
        # 各内联样式区域重新涂色
        if hasattr(self, "history_widget"):
            self._style_sidebar_scroll()
        if hasattr(self, "settings_btn"):
            self._style_settings_btn()
        if getattr(self, "_background_panel", None) is not None:
            self._background_panel.apply_theme()
        if getattr(self, "_debug_inspector", None) is not None:
            self._debug_inspector.apply_theme()
        if getattr(self, "_frameless", None) is not None:
            self._frameless.buttons.refresh_theme()
        if hasattr(self, "chat_area"):
            self._style_chat_area()
        if hasattr(self, "queue_panel"):
            self.queue_panel.apply_theme()
        if hasattr(self, "quote_area"):
            self._refresh_quote_cards()
        if hasattr(self, "empty_state"):
            self._refresh_empty_state_layout()
            self._position_empty_state()
        if hasattr(self, "model_btn"):
            self._refresh_model_btn()      # 底栏模型按钮的文字色 / 模型名跟着主题走
        if hasattr(self, "task_panel_btn"):
            self._style_task_panel_btn()
        # 段控（计划|执行）样式走全局 QSS，setStyleSheet 重建即生效，无需单独刷
        if hasattr(self, "undo_btn"):
            self._style_undo_btn()
        if hasattr(self, "role_btn"):
            self._restore_role_card_ui()
        if hasattr(self, "img_btn"):
            self._style_img_btn()
        if hasattr(self, "mode_btn"):
            self._refresh_mode_btn()
        if hasattr(self, "scroll_bottom_btn"):
            self._style_scroll_bottom_btn()
        if hasattr(self, "plan_panel"):
            self._style_plan_panel()
        if hasattr(self, "file_panel"):
            self.file_panel.apply_theme()
        # 新一轮历史项（删除按钮）会用新色
        if hasattr(self, "history_layout"):
            self._refresh_session_list()
        if hasattr(self, "project_btn"):
            self._refresh_project_indicator()
        if hasattr(self, "command_confirm_bar"):
            self._style_command_confirm_bar()
        if hasattr(self, "edit_confirm_bar"):
            self._style_edit_confirm_bar()
        if hasattr(self, "ask_user_bar"):
            self._style_ask_user_bar()
        if hasattr(self, "plan_bar"):
            self._style_plan_bar()
        if hasattr(self, "hook_trust_bar"):
            self._style_hook_trust_bar()
        if hasattr(self, "page_lost_bar"):
            self.page_lost_bar.apply_theme()
        if hasattr(self, "_file_completer"):
            self._apply_completer_theme()
        if hasattr(self, "_slash_menu"):
            self._style_slash_menu()
        # 已存在的搜索浮层销毁，下次再显示用新主题重建
        if getattr(self, "_search_widget", None) is not None:
            try:
                self._search_widget.deleteLater()
            except Exception:
                pass
            self._search_widget = None

    def _show_current_model_config_warning(self):
        # 默认模型没找到、换成了别的：说一声（只说一次），不然用户只会觉得「怎么不是我设的那个」
        note = getattr(agent, "default_model_note", "")
        if note and not getattr(self, "_default_model_note_shown", False):
            self._default_model_note_shown = True
            self.show_message("\n" + note + "\n", "tool_result")
            self._show_toast(note, duration=6000)
        issues = agent.get_model_config_issues()
        if not issues:
            return
        warning_key = (agent.current_model_index, tuple(issues))
        if getattr(self, "_last_config_warning_key", None) == warning_key:
            return
        self._last_config_warning_key = warning_key
        text = "\n" + "\n".join(issues) + "\n"
        self.show_message(text, "tool_result")
        self._show_toast(issues[0], duration=5000)

    # ── 顶栏 ──


    def _svg_icon(self, filename, color):
        """共用 helper：把 icons/*.svg 渲染成 QIcon（支持高 DPI）。按（文件，颜色，缩放比例）
        缓存：同一个图标在切主题、改窗口大小时会被反复要，每次读盘再渲染不划算。"""
        dpr = self.devicePixelRatioF() if hasattr(self, 'devicePixelRatioF') else 1.0
        key = (filename, color, dpr)
        cache = type(self).__dict__.get("_svg_icon_cache")   # 缓存挂在具体的窗口类上
        if cache is None:
            cache = type(self)._svg_icon_cache = {}
        hit = cache.get(key)
        if hit is not None:
            return hit
        icon = self._render_svg_icon(filename, color, dpr)
        if len(cache) > 256:
            cache.clear()
        cache[key] = icon
        return icon

    def _render_svg_icon(self, filename, color, dpr):
        svg_path = os.path.join(BASE_DIR, "icons", filename)
        if not os.path.exists(svg_path):
            return QIcon()
        from PySide6.QtSvg import QSvgRenderer
        with open(svg_path, 'r', encoding='utf-8') as f:
            svg_tpl = f.read()
        svg_filled = svg_tpl.replace('currentColor', color)
        renderer = QSvgRenderer(svg_filled.encode('utf-8'))
        px = QPixmap(int(24 * dpr), int(24 * dpr))
        px.fill(Qt.transparent)
        painter = QPainter(px)
        renderer.render(painter)
        painter.end()
        px.setDevicePixelRatio(dpr)
        return QIcon(px)

    def _inline_svg_img(self, filename, color, size=15, alt=""):
        """给 QTextBrowser HTML 链接用的内联 SVG 图标。"""
        svg_path = os.path.join(BASE_DIR, "icons", filename)
        if not os.path.exists(svg_path):
            return alt
        with open(svg_path, "r", encoding="utf-8") as f:
            svg = f.read().replace("currentColor", color)
        # 归一化 SVG 自身宽高到目标尺寸：QTextBrowser 渲染内联 SVG 时按 SVG 自带的
        # width/height（这批图标都是 24）来画，<img> 的 width/height 未必生效——不归一
        # 化图标会按 24px 渲染、比 14/15px 文字大，撑破行高看着"不在一行"。
        svg = svg.replace('width="24" height="24"', f'width="{size}" height="{size}"', 1)
        data = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        return (
            f'<img src="data:image/svg+xml;base64,{data}" width="{size}" height="{size}" '
            f'alt="{alt}" style="vertical-align:middle;" />'
        )
