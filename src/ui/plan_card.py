"""「方案好了」卡（propose_plan，设计稿「消息区 · Plan 方案好了，批准就开干」）。

Plan 模式下模型把方案交上来：卡上是整份方案、执行时用哪个模式、可以写意见。
- 按这个做（Enter）：这个会话切到 Act（选的那个执行模式），工具回模型「已批准」，这一轮接着做；
- 按意见改方案（写了意见才能点，Enter 也变成它）：留在 Plan，意见交给模型；
- 先不做（Esc）：留在 Plan，这一轮停下。
和确认卡、选择卡同一个位置、同一套样式，worker 同步方式也一样（holder + Event）。
"""
import threading

from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QTextBrowser,
    QVBoxLayout,
)

from .. import permission_modes as _pm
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
        self._plan_feedback.setPlaceholderText("要改的话写在这：比如「别动 config，用环境变量」")
        self._plan_feedback.textChanged.connect(lambda _t: self._plan_sync_buttons())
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

        self._plan_holder = None
        self._plan_done = None
        self._plan_mode = "manual"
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

    # ── worker 入口 + 主线程槽 ──

    def propose_plan(self, title: str, plan: str, mode: str) -> dict:
        """worker 线程调：弹卡、阻塞到用户选完 / 停止。返回 holder：
        decision = approve / revise / cancel（停止了没有这个键），approve 带 mode，revise 带 feedback。"""
        from .. import session as _session
        holder = {"_session": _session.current_session()}
        done = threading.Event()
        self.bridge.plan_request.emit({"title": title, "plan": plan, "mode": mode}, holder, done)
        done.wait()
        return holder

    def _on_plan_request(self, payload, holder, done):
        if not hasattr(self, "plan_bar"):
            done.set()
            return
        from .. import session as _session
        origin = holder.get("_session")
        self._desktop_notify(origin or _session.get_active(), "confirm", payload.get("title", ""))
        if origin is not None and origin is not _session.get_active():
            origin.pending_confirm = ("plan", payload, holder, done)
            self._refresh_session_list()
            return
        self._release_pending_plan()

        self.show()
        self.raise_()
        self.activateWindow()
        self._plan_holder = holder
        self._plan_done = done
        md = f"**{payload.get('title', '')}**\n\n{payload.get('plan', '')}"
        self._plan_view.setHtml(self._md_to_html(md))
        self._fit_plan_view()
        mode = payload.get("mode") if payload.get("mode") in PLAN_EXEC_MODES else "manual"
        self._plan_mode_btns[mode].setChecked(True)
        self._plan_mode_changed(mode)
        self._plan_sync_buttons()                 # 意见框在上一张卡收起时已清空（_plan_clear）
        self.plan_bar.setVisible(True)
        self.plan_bar.setFocus()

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
        self._plan_mode = mode
        self._plan_mode_desc.setText(_pm.describe(mode))

    def _plan_sync_buttons(self):
        has_feedback = bool(self._plan_feedback.text().strip())
        self._plan_revise_btn.setEnabled(has_feedback)
        self._plan_hint.setText("Enter 按意见改方案　Esc 先不做" if has_feedback
                                else "Enter 按这个做　Esc 先不做")

    def _plan_primary(self):
        """Enter：写了意见就是「按意见改方案」，否则「按这个做」。"""
        self._resolve_plan("revise" if self._plan_feedback.text().strip() else "approve")

    def _resolve_plan(self, decision: str):
        if self._plan_done is None:
            return
        holder = self._plan_holder
        feedback = self._plan_feedback.text().strip()
        if decision == "revise" and not feedback:
            return
        origin = holder.get("_session")
        if decision == "approve":
            from .. import session as _session
            sess = origin or _session.get_active()
            _pm.apply(sess, self._plan_mode)             # 切到 Act：Plan 的限制在执行时才拦，下一步就放行
            holder["mode"] = self._plan_mode
            if sess is _session.get_active():
                self._refresh_mode_btn()
        elif decision == "revise":
            holder["feedback"] = feedback
        elif origin is not None:
            origin.stop_flag = True                      # 先不做：这一轮停下
        holder["decision"] = decision
        self._plan_done.set()
        self._plan_clear()

    def _release_pending_plan(self):
        """停止 / 关窗 / 被新请求取代：不写结果直接唤醒 worker（工具回「没等到回答」）。"""
        done = getattr(self, "_plan_done", None)
        if done is None:
            return
        try:
            done.set()
        except Exception:
            pass
        self._plan_clear()

    def _plan_clear(self):
        self._plan_holder = None
        self._plan_done = None
        if hasattr(self, "plan_bar"):
            self.plan_bar.setVisible(False)
            self._plan_feedback.clear()
            self._plan_view.clear()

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
