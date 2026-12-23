"""确认命令、确认改文件这两张卡的 Qt 画法（mixin for ChatUI）。

谁能放行、能不能记住、归哪个会话在 src/control/cards.py，卡上写什么在 src/control/card_view.py，
窗口上的入口（confirm_command、信号槽、停靠）在 card_host.py；这里只有控件、配色和按键。

依赖宿主提供 `self._t(key)` 主题色查表和 `self._svg_icon(filename, color)` 单色 SVG 图标。
"""
import html as _html

from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout,
)

from ..control.card_view import FEEDBACK_HINT, describe
from .card_host import CardHostMixin
from .fonts import MONO_CSS, mono_font

_PRE = f"font-family: {MONO_CSS}; white-space: pre-wrap; word-wrap: break-word; font-size: 12px;"


def _button(view, key):
    """描述里的那个按钮；这张卡没给就是 None。"""
    return next((b for b in view["buttons"] if b["key"] == key), None)


class ConfirmBarsMixin(CardHostMixin):
    """两张确认卡的控件。"""

    # ══════════════════════════════════════
    # run_command 确认条
    # ══════════════════════════════════════

    def _build_command_confirm_bar(self):
        """AI 调 run_command 时显示在输入框上方的内联确认卡片。

        样式参考 Claude Code CLI：单卡内含标题、命令预览、3 个堆叠的选项行
        （1/2/3 数字快捷键），整体看起来"一体"。第 2 项"允许并记住"只在
        非危险命令下显示，避免给 AI 永久授权后被 rm -rf。
        """
        bar = QFrame()
        bar.setObjectName("commandConfirmBar")
        bar.setVisible(False)
        bar.setFixedWidth(920)  # _resize_input_container 会同步

        v = QVBoxLayout(bar)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)

        # ── 标题行：图标 + 标题 +「需要确认」徽章 ──
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self._cmd_confirm_icon = QLabel()
        self._cmd_confirm_icon.setFixedSize(16, 16)
        self._cmd_confirm_title = QLabel("确认执行命令")
        self._cmd_confirm_title.setObjectName("commandConfirmTitle")
        self._cmd_confirm_badge = QLabel("需要确认")
        self._cmd_confirm_badge.setObjectName("commandConfirmBadge")
        title_row.addWidget(self._cmd_confirm_icon)
        title_row.addWidget(self._cmd_confirm_title, 1)
        title_row.addWidget(self._cmd_confirm_badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        v.addLayout(title_row)

        # ── 描述行（文案见 card_view） ──
        self._cmd_confirm_desc = QLabel("灵犀想运行下面的命令，确认后执行。")
        self._cmd_confirm_desc.setObjectName("commandConfirmDesc")
        self._cmd_confirm_desc.setWordWrap(True)
        v.addWidget(self._cmd_confirm_desc)

        # ── 命令预览（等宽 + 内嵌灰底盒子） ──
        self.command_confirm_text = QTextBrowser()
        self.command_confirm_text.setObjectName("commandConfirmText")
        self.command_confirm_text.setMinimumHeight(96)
        self.command_confirm_text.setMaximumHeight(280)
        self.command_confirm_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.command_confirm_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.command_confirm_text.setOpenExternalLinks(False)
        cmd_font = mono_font(12)
        self.command_confirm_text.setFont(cmd_font)
        v.addWidget(self.command_confirm_text)

        # ── 工作目录行 ──
        self._cmd_confirm_cwd = QLabel("")
        # 说明里会带脚本原文（「依据：…」那行），按纯文本画：像 HTML 的内容不能被当标签吃掉
        self._cmd_confirm_desc.setTextFormat(Qt.PlainText)
        self._cmd_confirm_cwd.setTextFormat(Qt.PlainText)
        self._cmd_confirm_cwd.setObjectName("commandConfirmCwd")
        self._cmd_confirm_cwd.setWordWrap(True)
        v.addWidget(self._cmd_confirm_cwd)

        # ── 反馈输入框（拒绝时说明原因，AI 据此调整） ──
        self.command_confirm_feedback = QLineEdit()
        self.command_confirm_feedback.setObjectName("commandConfirmFeedback")
        self.command_confirm_feedback.setPlaceholderText(FEEDBACK_HINT)
        self.command_confirm_feedback.setMinimumHeight(30)
        self.command_confirm_feedback.textChanged.connect(lambda t: self._card_comment("command", t))
        # 在反馈框里按 Enter = 直接拒绝并把反馈带给 AI
        self.command_confirm_feedback.returnPressed.connect(
            lambda: self._resolve_command_confirm(False))
        v.addWidget(self.command_confirm_feedback)

        # ── 按钮行（水平，右对齐）：1 允许 / 2 拒绝 / 3 允许并记住 ──
        def _make_btn(num: str, label: str, object_name: str, on_click):
            btn = QPushButton(f"{num}  {label}")
            btn.setObjectName(object_name)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(34)
            btn.clicked.connect(on_click)
            return btn

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(10)
        btn_row.addStretch(1)
        self._cmd_allow_btn = _make_btn(
            "1", "允许", "commandConfirmAllowBtn",
            lambda: self._resolve_command_confirm(True, remember=False))
        self._cmd_deny_btn = _make_btn(
            "2", "拒绝", "commandConfirmDenyBtn",
            lambda: self._resolve_command_confirm(False))
        self._cmd_remember_btn = _make_btn(
            "3", "允许并记住", "commandConfirmRememberBtn",
            lambda: self._resolve_command_confirm(True, remember=True))
        btn_row.addWidget(self._cmd_allow_btn)
        btn_row.addWidget(self._cmd_deny_btn)
        btn_row.addWidget(self._cmd_remember_btn)
        v.addLayout(btn_row)

        # 装事件过滤器接 1 / 2 / 3 / Esc 键
        bar.installEventFilter(self)
        bar.setFocusPolicy(Qt.StrongFocus)

        self.command_confirm_bar = bar
        self._style_command_confirm_bar()

    def _style_command_confirm_bar(self):
        """根据当前主题刷确认卡片配色 + 图标。_apply_theme 里调。"""
        if not hasattr(self, "command_confirm_bar"):
            return
        accent = self._t("ai_label")  # 跟 AI 名牌一致的强调色
        divider = self._t("input_border")
        text = self._t("text")
        text_dim = self._t("text_dim")
        # 选项 hover 背景：在 input_bg 和 history_hover_bg 之间挑个能看出来的
        hover_bg = self._t("history_hover_bg")

        primary = self._t("send_active_bg")          # 主按钮(允许)蓝填充
        primary_hover = self._t("send_active_hover")
        primary_text = self._t("send_text")
        warn = self._t("warn")                        # 拒绝红
        deny_hover = self._t("del_btn_hover_bg")      # 拒绝 hover 浅红底
        badge_bg = self._t("badge_warn_bg")
        badge_fg = self._t("badge_warn_text")
        badge_bd = self._t("badge_warn_border")

        self.command_confirm_bar.setStyleSheet(
            # 卡片整体：圆角 + 中性边框（强调色留给徽章/危险态）
            f"QFrame#commandConfirmBar {{"
            f"  background: {self._t('input_bg')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 12px;"
            f"}}"
            # 标题
            f"QLabel#commandConfirmTitle {{"
            f"  color: {text}; font-size: 14px; font-weight: 600;"
            f"  letter-spacing: 0.3px; background: transparent;"
            f"}}"
            # 「需要确认」徽章
            f"QLabel#commandConfirmBadge {{"
            f"  background: {badge_bg}; color: {badge_fg}; border: 1px solid {badge_bd};"
            f"  border-radius: 9px; padding: 1px 9px; font-size: 12px;"
            f"}}"
            # 描述
            f"QLabel#commandConfirmDesc {{"
            f"  color: {text_dim}; font-size: 12px; background: transparent;"
            f"}}"
            # 命令预览（等宽 + 内嵌灰底盒子）
            f"QTextBrowser#commandConfirmText {{"
            f"  background: {self._t('md_pre_bg')};"
            f"  color: {self._t('md_pre_text')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 8px; padding: 10px 14px;"
            f"  font-family: {MONO_CSS};"
            f"  font-size: 13px;"
            f"  white-space: pre-wrap;"
            f"}}"
            # 工作目录
            f"QLabel#commandConfirmCwd {{"
            f"  color: {text_dim}; font-size: 12px; background: transparent;"
            f"  font-family: {MONO_CSS};"
            f"}}"
            # 主按钮(允许)：蓝填充
            f"QPushButton#commandConfirmAllowBtn {{"
            f"  background: {primary}; color: {primary_text}; border: none;"
            f"  border-radius: 8px; padding: 6px 18px; font-size: 13px; font-weight: 600;"
            f"}}"
            f"QPushButton#commandConfirmAllowBtn:hover {{ background: {primary_hover}; }}"
            # 拒绝：红描边
            f"QPushButton#commandConfirmDenyBtn {{"
            f"  background: transparent; color: {warn}; border: 1px solid {warn};"
            f"  border-radius: 8px; padding: 6px 16px; font-size: 13px;"
            f"}}"
            f"QPushButton#commandConfirmDenyBtn:hover {{ background: {deny_hover}; }}"
            # 允许并记住：素描边
            f"QPushButton#commandConfirmRememberBtn {{"
            f"  background: transparent; color: {text_dim}; border: 1px solid {divider};"
            f"  border-radius: 8px; padding: 6px 16px; font-size: 13px;"
            f"}}"
            f"QPushButton#commandConfirmRememberBtn:hover {{ background: {hover_bg}; color: {text}; }}"
            # 反馈输入框：跟命令预览框同底色，聚焦时强调色描边
            f"QLineEdit#commandConfirmFeedback {{"
            f"  background: {self._t('md_pre_bg')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 6px; padding: 6px 9px;"
            f"  color: {text}; font-size: 12px;"
            f"  font-family: {MONO_CSS};"
            f"}}"
            f"QLineEdit#commandConfirmFeedback:focus {{ border-color: {accent}; }}"
        )
        # 终端图标
        icon = self._svg_icon("code_lucide.svg", accent)
        if not icon.isNull():
            self._cmd_confirm_icon.setPixmap(icon.pixmap(QSize(16, 16)))

    def _card_comment(self, kind, text):
        """意见框里的字随时记到卡上：切走再回来照样填上。"""
        card, web = self._cards.open.get(kind), self._web_cards
        if card is not None and (web is None or web.lost):     # 换回网页画时这边收起来清空，不能把写的也清掉
            card.form.feedback = text

    def _command_html(self, segments) -> str:
        """命令上色。只按分好的段包一层颜色，一个字符都不增不减（card_view.command_segments）。"""
        dark = getattr(self, "theme", "light") == "dark"
        colors = {
            "name": ("#7c5cbf" if dark else "#7c3aed", "bold"),        # 命令名（每段的第一个词）
            "kw": ("#c084fc" if dark else "#7e22ce", "600"),           # 关键字（工具名、子命令）
            "danger": (self._command_danger_color(), "bold"),          # 危险词（rm、format、dd 等）
            "flag": ("#60a5fa" if dark else "#1d4ed8", "normal"),
            "sep": ("#94a3b8" if dark else "#475569", "normal"),       # 分隔符（|、&&、> 等）
            "path": ("#34d399" if dark else "#15803d", "normal"),      # 路径 / 网址
            "str": ("#fbbf24" if dark else "#b45309", "normal"),       # 引号里的
            "word": ("#e2e8f0" if dark else "#1f2937", "normal"),
        }
        out = []
        for style, text in segments:
            if style:
                color, weight = colors[style]
                out.append(f'<span style="color:{color};font-weight:{weight}">{_html.escape(text)}</span>')
            else:
                out.append("<br>" if text == "\n" else _html.escape(text))
        return "".join(out)

    def _command_danger_color(self) -> str:
        return "#f87171" if getattr(self, "theme", "light") == "dark" else "#dc2626"

    def _draw_command_card(self, card):
        """把命令灌进确认卡、显示、抢键盘焦点（1 / 2 / 3 / Esc 由 eventFilter 接管）。"""
        view = describe(card)
        if view["shell"]:
            alert = (self._inline_svg_img("triangle-alert.svg", self._command_danger_color(), 13, "⚠") + " "
                     if view["alert"] else "")
            body = (f'<div style="white-space:pre-wrap;word-wrap:break-word;">{alert}'
                    f'{self._command_html(view["body"])}</div>')
        else:
            text = "".join(t for _style, t in view["body"])
            body = f'<pre style="{_PRE} margin: 0; line-height: 1.45;">{_html.escape(text)}</pre>'
        if view["stdin"]:
            # 交给命令的脚本原样列在命令下面：用户同意的是这段代码，不只是"python -"
            body += (f'<div style="margin-top:8px; color:{self._t("text_dim")}; font-size:12px;">交给它的输入：</div>'
                     f'<pre style="{_PRE} margin: 2px 0 0 0; line-height: 1.45;">{_html.escape(view["stdin"])}</pre>')
        self.command_confirm_text.setHtml(self._rewrite_notice_html(view["rewrite"]) + body)
        self._cmd_confirm_title.setText(view["title"])
        self._cmd_confirm_badge.setText(view["badge"])
        self._cmd_confirm_desc.setText(view["desc"])
        self._cmd_confirm_cwd.setText(view["cwd"])
        self._cmd_confirm_cwd.setVisible(bool(view["cwd"]))
        self._offer(self._cmd_remember_btn, _button(view, "remember"))
        self.command_confirm_bar.setVisible(True)
        self.command_confirm_feedback.setText(card.form.feedback)
        self._give_keyboard(self.command_confirm_bar)

    @staticmethod
    def _offer(widget, button):
        """第 3 项：这张卡没给就藏起来（按 3 也不算数，见 _handle_confirm_bar_keys）。"""
        widget.setVisible(button is not None)
        if button is not None:
            widget.setToolTip(button["tip"])

    def _fold_command_card(self):
        self.command_confirm_bar.setVisible(False)
        self.command_confirm_text.clear()
        self.command_confirm_feedback.clear()

    # ══════════════════════════════════════
    # edit_file diff 预览条
    # ══════════════════════════════════════

    def _build_edit_confirm_bar(self):
        """AI 调 edit_file 时弹的 diff 预览卡（结构跟 command_confirm_bar 对齐，复用样式）。

        默认隐藏；1=接受并写入 / 2=拒绝 / 3=接受并信任此文件（删除、移动、项目外写入没有这项）。
        diff 用 unified diff 格式，加号绿色 / 减号红色。
        """
        bar = QFrame()
        bar.setObjectName("editConfirmBar")
        bar.setVisible(False)
        bar.setFixedWidth(920)

        v = QVBoxLayout(bar)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)

        # ── 标题行：图标 + 标题 +「需要确认」徽章 ──
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self._edit_confirm_icon = QLabel()
        self._edit_confirm_icon.setFixedSize(16, 16)
        self._edit_confirm_title = QLabel("确认应用修改")
        self._edit_confirm_title.setObjectName("editConfirmTitle")
        self._edit_confirm_badge = QLabel("需要确认")
        self._edit_confirm_badge.setObjectName("editConfirmBadge")
        title_row.addWidget(self._edit_confirm_icon)
        title_row.addWidget(self._edit_confirm_title, 1)
        title_row.addWidget(self._edit_confirm_badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        v.addLayout(title_row)

        # ── 文件路径 ──
        self.edit_confirm_path = QLabel("")
        self.edit_confirm_path.setObjectName("editConfirmPath")
        self.edit_confirm_path.setWordWrap(True)
        self.edit_confirm_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.edit_confirm_path)

        # diff 用 QTextBrowser 渲染（带行颜色）。
        # 给固定的最小/最大高度 + 强制竖向滚动条：否则在底部窄条里会被挤成几行、
        # 长 diff 看不全也滚不动。min 200 保证至少十几行可见，max 360 封顶（再长就滚）。
        self.edit_confirm_diff = QTextBrowser()
        self.edit_confirm_diff.setObjectName("editConfirmDiff")
        self.edit_confirm_diff.setMinimumHeight(200)
        self.edit_confirm_diff.setMaximumHeight(360)
        self.edit_confirm_diff.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.edit_confirm_diff.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.edit_confirm_diff.setOpenExternalLinks(False)
        diff_font = mono_font(12)
        self.edit_confirm_diff.setFont(diff_font)
        v.addWidget(self.edit_confirm_diff)

        # ── 反馈输入框（拒绝时说明原因，AI 据此调整） ──
        self.edit_confirm_feedback = QLineEdit()
        self.edit_confirm_feedback.setObjectName("editConfirmFeedback")
        self.edit_confirm_feedback.setPlaceholderText(FEEDBACK_HINT)
        self.edit_confirm_feedback.setMinimumHeight(30)
        self.edit_confirm_feedback.textChanged.connect(lambda t: self._card_comment("edit", t))
        # 在反馈框里按 Enter = 直接拒绝并把反馈带给 AI
        self.edit_confirm_feedback.returnPressed.connect(
            lambda: self._resolve_edit_confirm(False))
        v.addWidget(self.edit_confirm_feedback)

        # ── 按钮行（水平，右对齐）：1 接受并写入 / 2 拒绝 / 3 接受并信任此文件 ──
        def _make_btn(num, label, obj_name, on_click):
            btn = QPushButton(f"{num}  {label}")
            btn.setObjectName(obj_name)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(34)
            btn.clicked.connect(on_click)
            return btn

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(10)
        btn_row.addStretch(1)
        self._edit_allow_btn = _make_btn(
            "1", "接受并写入", "editConfirmAllowBtn",
            lambda: self._resolve_edit_confirm(True, remember=False))
        self._edit_deny_btn = _make_btn(
            "2", "拒绝", "editConfirmDenyBtn",
            lambda: self._resolve_edit_confirm(False))
        self._edit_trust_btn = _make_btn(
            "3", "接受所有", "editConfirmTrustBtn",
            lambda: self._resolve_edit_confirm(True, remember=True))
        btn_row.addWidget(self._edit_allow_btn)
        btn_row.addWidget(self._edit_deny_btn)
        btn_row.addWidget(self._edit_trust_btn)
        v.addLayout(btn_row)

        # 装事件过滤器接 1 / 2 / 3 / Esc 键
        bar.installEventFilter(self)
        bar.setFocusPolicy(Qt.StrongFocus)

        self.edit_confirm_bar = bar
        self._style_edit_confirm_bar()

    def _style_edit_confirm_bar(self):
        """diff 预览卡的主题配色——蓝色调，跟红色（命令）/橙色（AI）区分开。"""
        if not hasattr(self, "edit_confirm_bar"):
            return
        accent = self._t("user_label")  # 用户色调，跟工具调用强调色区分
        divider = self._t("input_border")
        text = self._t("text")
        text_dim = self._t("text_dim")
        hover_bg = self._t("history_hover_bg")

        primary = self._t("send_active_bg")
        primary_hover = self._t("send_active_hover")
        primary_text = self._t("send_text")
        warn = self._t("warn")
        deny_hover = self._t("del_btn_hover_bg")
        badge_bg = self._t("badge_warn_bg")
        badge_fg = self._t("badge_warn_text")
        badge_bd = self._t("badge_warn_border")

        self.edit_confirm_bar.setStyleSheet(
            f"QFrame#editConfirmBar {{"
            f"  background: {self._t('input_bg')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 12px;"
            f"}}"
            f"QLabel#editConfirmTitle {{"
            f"  color: {text}; font-size: 14px; font-weight: 600;"
            f"  background: transparent;"
            f"}}"
            f"QLabel#editConfirmBadge {{"
            f"  background: {badge_bg}; color: {badge_fg}; border: 1px solid {badge_bd};"
            f"  border-radius: 9px; padding: 1px 9px; font-size: 12px;"
            f"}}"
            f"QLabel#editConfirmPath {{"
            f"  color: {text_dim}; font-size: 12px;"
            f"  font-family: {MONO_CSS};"
            f"  background: transparent; padding: 0;"
            f"}}"
            f"QTextBrowser#editConfirmDiff {{"
            f"  background: {self._t('md_pre_bg')};"
            f"  color: {self._t('md_pre_text')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 8px; padding: 8px 10px;"
            f"}}"
            # 主按钮(接受并写入)：蓝填充
            f"QPushButton#editConfirmAllowBtn {{"
            f"  background: {primary}; color: {primary_text}; border: none;"
            f"  border-radius: 8px; padding: 6px 18px; font-size: 13px; font-weight: 600;"
            f"}}"
            f"QPushButton#editConfirmAllowBtn:hover {{ background: {primary_hover}; }}"
            # 拒绝：红描边
            f"QPushButton#editConfirmDenyBtn {{"
            f"  background: transparent; color: {warn}; border: 1px solid {warn};"
            f"  border-radius: 8px; padding: 6px 16px; font-size: 13px;"
            f"}}"
            f"QPushButton#editConfirmDenyBtn:hover {{ background: {deny_hover}; }}"
            # 接受所有(信任此文件)：素描边
            f"QPushButton#editConfirmTrustBtn {{"
            f"  background: transparent; color: {text_dim}; border: 1px solid {divider};"
            f"  border-radius: 8px; padding: 6px 16px; font-size: 13px;"
            f"}}"
            f"QPushButton#editConfirmTrustBtn:hover {{ background: {hover_bg}; color: {text}; }}"
            # 反馈输入框：跟 diff 预览框同底色，聚焦时强调色描边
            f"QLineEdit#editConfirmFeedback {{"
            f"  background: {self._t('md_pre_bg')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 6px; padding: 6px 9px;"
            f"  color: {text}; font-size: 12px;"
            f"  font-family: {MONO_CSS};"
            f"}}"
            f"QLineEdit#editConfirmFeedback:focus {{ border-color: {accent}; }}"
        )
        icon = self._svg_icon("edit_lucide.svg", accent)
        if icon.isNull():
            icon = self._svg_icon("file_text_lucide.svg", accent)
        if not icon.isNull():
            self._edit_confirm_icon.setPixmap(icon.pixmap(QSize(16, 16)))

    def _rewrite_notice_html(self, note: str) -> str:
        """确认卡顶上那段：参数已被钩子改写，列改动前后（琥珀色，纯文本转义）。没改写就是空串。"""
        if not note:
            return ""
        head, _, rest = note.partition("\n")
        return (f'<div style="color:{self._t("mv_orange")}; font-weight:600;">⚠ {_html.escape(head)}</div>'
                f'<pre style="{_PRE} margin: 2px 0 8px 0;">{_html.escape(rest)}</pre>')

    def _diff_html(self, segments) -> str:
        """差异上色：加号绿 / 减号红 / hunk 头靛蓝 / 文件头灰，颜色取当前主题。"""
        colors = {"add": "mv_ok", "del": "mv_bad", "hunk": "mv_indigo", "file": "mv_muted"}
        lines = [f'<span style="color:{self._t(colors[style])};">{_html.escape(line, quote=False)}</span>' if style
                 else _html.escape(line, quote=False) for style, line in segments]
        return f'<pre style="{_PRE} margin:0;">' + "\n".join(lines) + "</pre>"

    def _draw_edit_card(self, card):
        """把差异灌进改文件卡、显示、抢键盘焦点。"""
        view = describe(card)
        self._edit_confirm_title.setText(view["title"])
        self._edit_confirm_badge.setText(view["badge"])
        self._offer(self._edit_trust_btn, _button(view, "remember"))
        self.edit_confirm_path.setTextFormat(Qt.RichText)
        self.edit_confirm_path.setText(self._inline_svg_img(view["icon"], self._t("mv_indigo"), 14, view["title"])
                                       + " " + _html.escape(view["path"]))
        self.edit_confirm_diff.setHtml(self._rewrite_notice_html(view["rewrite"]) + self._diff_html(view["body"]))
        self.edit_confirm_bar.setVisible(True)
        self._give_keyboard(self.edit_confirm_bar)
        self.edit_confirm_feedback.setText(card.form.feedback)

    def _fold_edit_card(self):
        self.edit_confirm_bar.setVisible(False)
        self.edit_confirm_diff.clear()
        self.edit_confirm_path.setText("")
        self.edit_confirm_feedback.clear()

    # ══════════════════════════════════════
    # 静态辅助：判定在 permission_modes（无界面运行共用），这里留同名入口给测试用
    # ══════════════════════════════════════

    @staticmethod
    def _normalize_command(command: str) -> str:
        from ..permission_modes import normalize_command
        return normalize_command(command)

    @staticmethod
    def _extract_base_command(command: str) -> str:
        from ..permission_modes import base_command
        return base_command(command)

    @staticmethod
    def _is_destructive_command(command: str) -> bool:
        from ..permission_modes import is_destructive_command
        return is_destructive_command(command)

    # ══════════════════════════════════════
    # 键盘事件分发（被 ChatUI.eventFilter 调用）
    # ══════════════════════════════════════

    def _handle_confirm_bar_keys(self, obj, event) -> bool:
        """eventFilter 把确认条相关按键派发到这里。处理掉返回 True。

        - command confirm bar：1=允许 / 2=拒绝 / 3=允许并记住（这张卡给了才有） / Esc=拒绝
        - edit confirm bar：1=接受 / 2=拒绝 / 3=接受并信任此文件（这张卡给了才有） / Esc=拒绝
        """
        if (hasattr(self, 'command_confirm_bar')
                and obj == self.command_confirm_bar
                and event.type() == event.Type.KeyPress
                and self.command_confirm_bar.isVisible()):
            key = event.key()
            if key == Qt.Key_1:
                self._cmd_allow_btn.click()
                return True
            if key == Qt.Key_2:
                self._cmd_deny_btn.click()
                return True
            if key == Qt.Key_3 and self._cmd_remember_btn.isVisible():
                self._cmd_remember_btn.click()
                return True
            if key == Qt.Key_Escape:
                self._cmd_deny_btn.click()
                return True
        if (hasattr(self, 'edit_confirm_bar')
                and obj == self.edit_confirm_bar
                and event.type() == event.Type.KeyPress
                and self.edit_confirm_bar.isVisible()):
            key = event.key()
            if key == Qt.Key_1:
                self._edit_allow_btn.click()
                return True
            if key == Qt.Key_2:
                self._edit_deny_btn.click()
                return True
            # 藏起来的按钮按 3 不算数：删除 / 移动 / 项目外写入的卡上只有 1 和 2，
            # 不看可见性的话按一个不存在的选项等于同意
            if key == Qt.Key_3 and self._edit_trust_btn.isVisible():
                self._edit_trust_btn.click()
                return True
            if key == Qt.Key_Escape:
                self._edit_deny_btn.click()
                return True
        return False
