"""「方案好了」卡（propose_plan）的 Qt 画法，设计稿「消息区 · Plan 方案好了，批准就开干」。

Plan 模式下模型把方案交上来：卡上是整份方案、执行时用哪个模式、可以写意见。
- 按这个做（Enter）：这个会话切到 Act（选的那个执行模式），工具回模型「已批准」，这一轮接着做；
- 按意见改方案（写了意见才能点，Enter 也变成它）：留在 Plan，意见交给模型；
- 先不做（Esc）：留在 Plan，这一轮停下。
点了以后怎么算在 control/cards.py 的 decide_plan；选的模式、写的意见在 control/card_forms.PlanForm。
"""
from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QTextBrowser,
    QVBoxLayout,
)

from .. import permission_modes as _pm
from ..control.card_view import PLAN_FEEDBACK_HINT, describe
from ..tools_ask import PLAN_EXEC_MODES


class PlanCardMixin:
    """ChatUI 混入。"""

    def _build_plan_bar(self):
        bar = QFrame()
        bar.setObjectName("planBar")
        bar.setVisible(False)
        bar.setFixedWidth(920)   # _resize_input_container 同步
        v = QVBoxLayout(bar)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self._plan_icon = QLabel()
        self._plan_icon.setFixedSize(16, 16)
        title = QLabel("方案好了，按这个做吗？")
        title.setObjectName("planTitle")
        badge = QLabel("等你批")
        badge.setObjectName("planBadge")
        title_row.addWidget(self._plan_icon)
        title_row.addWidget(title, 1)
        title_row.addWidget(badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        v.addLayout(title_row)

        self._plan_view = QTextBrowser()
        self._plan_view.setObjectName("planView")
        self._plan_view.setOpenExternalLinks(False)
        self._plan_view.setMinimumHeight(80)
        self._plan_view.setMaximumHeight(240)
        self._plan_view.setFocusPolicy(Qt.NoFocus)
        v.addWidget(self._plan_view)

        modes = QHBoxLayout()
        modes.setContentsMargins(0, 0, 0, 0)
        modes.setSpacing(6)
        lab = QLabel("执行时")
        lab.setObjectName("planDim")
        modes.addWidget(lab)
        self._plan_mode_group = QButtonGroup(bar)
        self._plan_mode_btns = {}
        for mode in PLAN_EXEC_MODES:
            b = QPushButton(_pm.name(mode))
            b.setObjectName("planMode")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(_pm.describe(mode))
            b.toggled.connect(lambda on, m=mode: on and self._plan_mode_changed(m))
            self._plan_mode_group.addButton(b)
            self._plan_mode_btns[mode] = b
            modes.addWidget(b)
        self._plan_mode_desc = QLabel()
        self._plan_mode_desc.setObjectName("planDim")
        modes.addWidget(self._plan_mode_desc, 1)
        v.addLayout(modes)

        self._plan_feedback = QLineEdit()
        self._plan_feedback.setObjectName("planFeedback")
        self._plan_feedback.setPlaceholderText(PLAN_FEEDBACK_HINT)
        self._plan_feedback.textChanged.connect(self._plan_comment)
        self._plan_feedback.returnPressed.connect(self._plan_primary)
        self._plan_feedback.installEventFilter(self)
        v.addWidget(self._plan_feedback)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(10)
        self._plan_hint = QLabel()
        self._plan_hint.setObjectName("planDim")
        self._plan_hint.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        btn_row.addWidget(self._plan_hint, 1)

        def _btn(text, name, slot):
            b = QPushButton(text)
            b.setObjectName(name)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(32)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            btn_row.addWidget(b)
            return b

        self._plan_cancel_btn = _btn("先不做", "planBtn", lambda: self._resolve_plan("cancel"))
        self._plan_revise_btn = _btn("按意见改方案", "planBtn", lambda: self._resolve_plan("revise"))
        self._plan_approve_btn = _btn("按这个做", "planPrimary", lambda: self._resolve_plan("approve"))
        v.addLayout(btn_row)

        bar.installEventFilter(self)
        bar.setFocusPolicy(Qt.StrongFocus)
        self.plan_bar = bar
        self._style_plan_bar()

    def _style_plan_bar(self):
        if not hasattr(self, "plan_bar"):
            return
        t = self._t
        accent = t("send_active_bg")
        border = t("input_border")
        text, dim = t("text"), t("text_dim")
        self.plan_bar.setStyleSheet(
            f"QFrame#planBar {{ background: {t('input_bg')}; border: 1px solid {border}; border-radius: 12px; }}"
            f"QLabel#planTitle {{ color: {text}; font-size: 14px; font-weight: 600; letter-spacing: 0.3px;"
            f"  background: transparent; }}"
            f"QLabel#planBadge {{ background: {t('badge_warn_bg')}; color: {t('badge_warn_text')};"
            f"  border: 1px solid {t('badge_warn_border')}; border-radius: 9px; padding: 1px 9px; font-size: 12px; }}"
            f"QTextBrowser#planView {{ background: {t('md_pre_bg')}; color: {text}; border: 1px solid {border};"
            f"  border-radius: 9px; padding: 6px 10px; font-size: 13px; }}"
            f"QLabel#planDim {{ color: {dim}; font-size: 12px; background: transparent; }}"
            f"QPushButton#planMode {{ background: {t('input_bg')}; color: {dim}; border: 1px solid {border};"
            f"  border-radius: 13px; padding: 0 11px; min-height: 24px; font-size: 12.5px; }}"
            f"QPushButton#planMode:checked {{ background: {t('ask_sel_bg')}; color: {accent};"
            f"  border-color: {accent}; font-weight: 600; }}"
            f"QLineEdit#planFeedback {{ background: transparent; color: {text}; border: 1px dashed {t('text_muted')};"
            f"  border-radius: 9px; padding: 6px 12px; font-size: 12.5px; }}"
            f"QLineEdit#planFeedback:focus {{ border: 1px solid {accent}; }}"
            f"QPushButton#planBtn {{ background: transparent; color: {dim}; border: 1px solid {border};"
            f"  border-radius: 8px; padding: 0 16px; font-size: 13px; }}"
            f"QPushButton#planBtn:hover {{ background: {t('history_hover_bg')}; color: {text}; }}"
            f"QPushButton#planBtn:disabled {{ color: {t('text_muted')}; }}"
            f"QPushButton#planPrimary {{ background: {accent}; color: {t('send_text')}; border: none;"
            f"  border-radius: 8px; padding: 0 18px; font-size: 13px; font-weight: 600; }}"
            f"QPushButton#planPrimary:hover {{ background: {t('send_active_hover')}; }}"
        )
        icon = self._svg_icon("clipboard-list.svg", t("ai_label"))
        if not icon.isNull():
            self._plan_icon.setPixmap(icon.pixmap(QSize(16, 16)))

    # ── 画 ──

    def _draw_plan_card(self, card):
        self._plan_view.setHtml(self._md_to_html(describe(card)["markdown"]))
        self._fit_plan_view()
        self._plan_mode_btns[card.form.mode].setChecked(True)
        self._plan_mode_changed(card.form.mode)
        self._plan_feedback.setText(card.form.feedback)
        self._plan_sync_buttons()
        self.plan_bar.setVisible(True)
        self._give_keyboard(self.plan_bar)

    def _fold_plan_card(self):
        self.plan_bar.setVisible(False)
        self._plan_feedback.clear()
        self._plan_view.clear()

    PLAN_VIEW_MAX = 240

    def _fit_plan_view(self):
        """方案框高度跟着内容走：短方案不留一大块空白，长的到 240 封顶、里面滚动。"""
        view = self._plan_view
        doc = view.document()
        width = max(200, self.plan_bar.width() - 36 - 24)      # 卡片左右边距 + 方案框内边距
        doc.setTextWidth(width)
        h = int(doc.size().height()) + 16
        view.setFixedHeight(max(60, min(h, self.PLAN_VIEW_MAX)))

    def _plan_mode_changed(self, mode):
        card = self._cards.open.get("plan")
        if card is not None:
            card.form.mode = mode
        self._plan_mode_desc.setText(_pm.describe(mode))

    def _plan_comment(self, text):
        self._card_comment("plan", text)
        self._plan_sync_buttons()

    def _plan_sync_buttons(self):
        card = self._cards.open.get("plan")
        if card is not None:
            view = describe(card)
            self._plan_revise_btn.setEnabled(any(b["key"] == "revise" and b["enabled"] for b in view["buttons"]))
            self._plan_hint.setText(view["hint"])

    def _plan_primary(self):
        """Enter：写了意见就是「按意见改方案」，否则「按这个做」。"""
        card = self._cards.open.get("plan")
        if card is not None:
            self._resolve_plan(card.form.primary())

    def _handle_plan_bar_keys(self, obj, event) -> bool:
        """卡片上 Enter 按这个做（写了意见是按意见改）、Esc 先不做；意见框里 Esc 回到卡片。"""
        bar = getattr(self, "plan_bar", None)
        if bar is None or event.type() != event.Type.KeyPress or not bar.isVisible():
            return False
        key = event.key()
        if obj is self._plan_feedback:
            if key == Qt.Key_Escape:
                bar.setFocus()
                return True
            return False
        if obj is not bar:
            return False
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._plan_primary()
            return True
        if key == Qt.Key_Escape:
            self._resolve_plan("cancel")
            return True
        return False
