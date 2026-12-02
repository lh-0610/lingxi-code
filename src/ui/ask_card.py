"""选择卡（ask_user）：模型要用户拍板时弹在输入框上方，和确认卡同一个位置、同一套样式。

设计稿「消息区 · 灵犀问你」：
- 一道题选一个：数字键选，推荐项排第一并默认选中，Enter 提交；
- 可多选的题：左边方框，勾上的打对号；
- 几道题一起问（最多 4 道）：上面一排标签切题，答过的打勾，最后一题的按钮变「提交」，
  有没答的题提醒一次，再按就提交（没答的算跳过）；
- 每题最后一行「其他」：自己写。单选题里写了字就不算选了上面哪项，清空又回到原来选的；
- 「跳过，你看着办」/ Esc：整张卡都跳过，模型按自己的判断继续。

worker 线程调 `ask_user(questions)` 阻塞等待；主线程的卡片把答案写进 holder["answers"] 再唤醒。
停止 / 关窗时 `_release_pending_ask` 不写答案直接唤醒，工具回「没等到回答」。
"""
import html
import threading

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)


def _drop(widget):
    """立刻摘掉一个控件：只 deleteLater 的话，删除前它还挂在原父控件上、画在原位（切题时叠影）。"""
    widget.hide()
    widget.setParent(None)
    widget.deleteLater()


def _repolish(*widgets):
    """改了动态属性（on / state）后让样式表按新属性重新套一遍。"""
    for w in widgets:
        w.style().unpolish(w)
        w.style().polish(w)
        w.update()


class _AskOption(QFrame):
    """一个选项：左边数字键（单选）或方框（多选），中间选项和说明，单选选中时右边一个对号。"""
    clicked = Signal()

    def __init__(self, number: int, option: dict, multi: bool):
        super().__init__()
        self.setObjectName("askOpt")
        self.setCursor(Qt.PointingHandCursor)
        self.multi = multi
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 8, 12, 8)
        h.setSpacing(10)
        self.mark = QLabel("" if multi else str(number))
        self.mark.setObjectName("askCk" if multi else "askNum")
        self.mark.setAlignment(Qt.AlignCenter)
        self.mark.setFixedSize(QSize(14, 14) if multi else QSize(20, 20))
        h.addWidget(self.mark, 0, Qt.AlignTop)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.label = QLabel(option["label"])
        self.label.setObjectName("askOptLabel")
        top.addWidget(self.label)
        if option.get("recommended"):
            rec = QLabel("推荐")
            rec.setObjectName("askRec")
            top.addWidget(rec, 0, Qt.AlignVCenter)
        top.addStretch(1)
        col.addLayout(top)
        if option.get("description"):
            desc = QLabel(option["description"])
            desc.setObjectName("askOptDesc")
            desc.setWordWrap(True)
            col.addWidget(desc)
        h.addLayout(col, 1)

        self.tick = QLabel()
        self.tick.setFixedSize(16, 16)
        h.addWidget(self.tick, 0, Qt.AlignTop)
        self.on = False

    def set_on(self, on: bool, tick_pixmap=None, check_pixmap=None):
        self.on = on
        self.setProperty("on", on)
        self.mark.setProperty("on", on)
        if self.multi:
            self.mark.setPixmap(check_pixmap if on and check_pixmap is not None else _empty_pixmap())
        else:
            self.tick.setPixmap(tick_pixmap if on and tick_pixmap is not None else _empty_pixmap())
        _repolish(self, self.mark)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


def _empty_pixmap():
    from PySide6.QtGui import QPixmap
    return QPixmap()


class _AskOther(QFrame):
    """「其他」那一行：虚线框 + 输入框，点框任意处都把焦点给输入框。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("askOther")
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 6, 12, 6)
        h.setSpacing(10)
        self.mark = QLabel()
        self.mark.setObjectName("askOtherMark")
        self.mark.setAlignment(Qt.AlignCenter)
        h.addWidget(self.mark, 0, Qt.AlignVCenter)
        self.input = QLineEdit()
        self.input.setObjectName("askOtherInput")
        self.input.setPlaceholderText("其他：自己写")
        h.addWidget(self.input, 1)

    def set_marker(self, number: int, multi: bool):
        self.mark.setText("" if multi else str(number))
        self.mark.setFixedSize(QSize(14, 14) if multi else QSize(20, 20))
        self.mark.setProperty("multi", multi)
        _repolish(self.mark)

    def mousePressEvent(self, event):
        self.input.setFocus()
        super().mousePressEvent(event)


class AskCardMixin:
    """选择卡的界面、状态和 worker 同步。ChatUI 混入。"""

    # ══════════════════════════════════════
    # 构建 + 配色
    # ══════════════════════════════════════

    def _build_ask_user_bar(self):
        bar = QFrame()
        bar.setObjectName("askUserBar")
        bar.setVisible(False)
        bar.setFixedWidth(920)   # _resize_input_container 同步
        v = QVBoxLayout(bar)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self._ask_icon = QLabel()
        self._ask_icon.setFixedSize(16, 16)
        title = QLabel("灵犀想问你")
        title.setObjectName("askTitle")
        self._ask_badge = QLabel("等你选")
        self._ask_badge.setObjectName("askBadge")
        title_row.addWidget(self._ask_icon)
        title_row.addWidget(title, 1)
        title_row.addWidget(self._ask_badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        v.addLayout(title_row)

        # 题目标签（多题时才显示）
        self._ask_tabs = QWidget()
        self._ask_tabs_layout = QHBoxLayout(self._ask_tabs)
        self._ask_tabs_layout.setContentsMargins(0, 0, 0, 0)
        self._ask_tabs_layout.setSpacing(6)
        v.addWidget(self._ask_tabs)

        self._ask_question = QLabel()
        self._ask_question.setObjectName("askQuestion")
        self._ask_question.setWordWrap(True)
        self._ask_question.setTextFormat(Qt.RichText)
        v.addWidget(self._ask_question)

        self._ask_opts_box = QWidget()
        self._ask_opts_layout = QVBoxLayout(self._ask_opts_box)
        self._ask_opts_layout.setContentsMargins(0, 0, 0, 0)
        self._ask_opts_layout.setSpacing(6)
        v.addWidget(self._ask_opts_box)

        self._ask_other_row = _AskOther()
        self._ask_other_row.input.textEdited.connect(self._ask_on_other_edited)
        self._ask_other_row.input.returnPressed.connect(self._ask_primary)
        self._ask_other_row.input.installEventFilter(self)
        v.addWidget(self._ask_other_row)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(10)
        self._ask_hint = QLabel()
        self._ask_hint.setObjectName("askHint")
        self._ask_hint.setWordWrap(True)
        self._ask_hint.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        btn_row.addWidget(self._ask_hint, 1)

        def _btn(text, name, slot):
            b = QPushButton(text)
            b.setObjectName(name)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(32)
            b.setFocusPolicy(Qt.NoFocus)    # 焦点留在卡片上，数字键 / Enter / Esc 才接得到
            b.clicked.connect(slot)
            btn_row.addWidget(b)
            return b

        self._ask_skip_btn = _btn("跳过，你看着办", "askBtn", lambda: self._resolve_ask(skipped=True))
        self._ask_prev_btn = _btn("上一题", "askBtn", lambda: self._ask_go(self._ask_idx - 1))
        self._ask_primary_btn = _btn("提交", "askPrimary", self._ask_primary)
        v.addLayout(btn_row)

        self._ask_questions = []
        self._ask_holder = None
        self._ask_done = None
        self._ask_idx = 0
        self._ask_picked = []       # 每题选中的选项下标
        self._ask_other = []        # 每题「其他」里写的字
        self._ask_saved_pick = []   # 单选题：写「其他」前选的那项，清空时还原
        self._ask_warned = False    # 有没答的题时提醒过一次
        self._ask_option_rows = []

        bar.installEventFilter(self)
        bar.setFocusPolicy(Qt.StrongFocus)
        self.ask_user_bar = bar
        self._style_ask_user_bar()

    def _style_ask_user_bar(self):
        if not hasattr(self, "ask_user_bar"):
            return
        t = self._t
        accent = t("send_active_bg")
        border = t("input_border")
        text, dim = t("text"), t("text_dim")
        self.ask_user_bar.setStyleSheet(
            f"QFrame#askUserBar {{ background: {t('input_bg')}; border: 1px solid {border};"
            f"  border-radius: 12px; }}"
            f"QLabel#askTitle {{ color: {text}; font-size: 14px; font-weight: 600;"
            f"  letter-spacing: 0.3px; background: transparent; }}"
            f"QLabel#askBadge {{ background: {t('badge_warn_bg')}; color: {t('badge_warn_text')};"
            f"  border: 1px solid {t('badge_warn_border')}; border-radius: 9px; padding: 1px 9px;"
            f"  font-size: 12px; }}"
            f"QLabel#askQuestion {{ color: {text}; font-size: 13.5px; font-weight: 600;"
            f"  background: transparent; }}"
            # 选项行
            f"QFrame#askOpt {{ background: {t('input_bg')}; border: 1px solid {border};"
            f"  border-radius: 9px; }}"
            f"QFrame#askOpt[on=\"true\"] {{ background: {t('ask_sel_bg')}; border-color: {accent}; }}"
            f"QLabel#askNum {{ background: {t('ask_num_bg')}; color: {dim}; border-radius: 6px;"
            f"  font-size: 11.5px; font-weight: 600; }}"
            f"QLabel#askNum[on=\"true\"] {{ background: {accent}; color: #ffffff; }}"
            f"QLabel#askCk {{ background: transparent; border: 1.5px solid {t('text_muted')};"
            f"  border-radius: 3px; }}"
            f"QLabel#askCk[on=\"true\"] {{ background: {accent}; border-color: {accent}; }}"
            f"QLabel#askOptLabel {{ color: {text}; font-size: 13px; background: transparent; }}"
            f"QLabel#askOptDesc {{ color: {dim}; font-size: 12px; background: transparent; }}"
            f"QLabel#askRec {{ background: {t('ask_rec_bg')}; color: {t('ask_rec_text')};"
            f"  border: 1px solid {t('ask_rec_border')}; border-radius: 5px; padding: 0 5px;"
            f"  font-size: 11px; }}"
            # 其他
            f"QFrame#askOther {{ background: transparent; border: 1px dashed {t('text_muted')};"
            f"  border-radius: 9px; }}"
            f"QFrame#askOther[on=\"true\"] {{ border: 1px solid {accent}; background: {t('ask_sel_bg')}; }}"
            f"QLabel#askOtherMark {{ background: transparent; color: {dim}; font-size: 11.5px;"
            f"  font-weight: 600; border: 1px dashed {t('text_muted')}; border-radius: 6px; }}"
            f"QLabel#askOtherMark[multi=\"true\"] {{ border-radius: 3px; }}"
            f"QLineEdit#askOtherInput {{ background: transparent; border: none; color: {text};"
            f"  font-size: 12.5px; padding: 2px 0; }}"
            # 题目标签
            f"QPushButton#askTab {{ background: {t('input_bg')}; color: {dim}; border: 1px solid {border};"
            f"  border-radius: 12px; padding: 0 10px; min-height: 22px; font-size: 12px; }}"
            f"QPushButton#askTab[state=\"cur\"] {{ background: {t('ask_sel_bg')}; color: {accent};"
            f"  border-color: {accent}; font-weight: 600; }}"
            f"QPushButton#askTab[state=\"done\"] {{ background: {t('badge_done_bg')};"
            f"  color: {t('badge_done_text')}; border-color: {t('badge_done_border')}; }}"
            # 提示 + 按钮
            f"QLabel#askHint {{ color: {dim}; font-size: 11.5px; background: transparent; }}"
            f"QLabel#askHint[warn=\"true\"] {{ color: {t('badge_warn_text')}; }}"
            f"QPushButton#askBtn {{ background: transparent; color: {dim}; border: 1px solid {border};"
            f"  border-radius: 8px; padding: 0 16px; font-size: 13px; }}"
            f"QPushButton#askBtn:hover {{ background: {t('history_hover_bg')}; color: {text}; }}"
            f"QPushButton#askPrimary {{ background: {accent}; color: {t('send_text')}; border: none;"
            f"  border-radius: 8px; padding: 0 18px; font-size: 13px; font-weight: 600; }}"
            f"QPushButton#askPrimary:hover {{ background: {t('send_active_hover')}; }}"
        )
        icon = self._svg_icon("circle-help.svg", t("ai_label"))
        if not icon.isNull():
            self._ask_icon.setPixmap(icon.pixmap(QSize(16, 16)))
        if self._ask_questions:
            self._ask_refresh()

    # ══════════════════════════════════════
    # worker 入口 + 主线程槽
    # ══════════════════════════════════════

    def ask_user(self, questions: list) -> dict:
        """worker 线程调：发信号让主线程弹卡，阻塞到用户答完 / 跳过 / 停止。
        返回 holder：答了有 "answers"（每题 {"picked": [...], "other": str} 或 None），停止了没有。"""
        from .. import session as _session
        holder = {"_session": _session.current_session()}
        done = threading.Event()
        self.bridge.ask_user_request.emit(questions, holder, done)
        done.wait()
        return holder

    def _on_ask_user_request(self, questions, holder, done):
        if not hasattr(self, "ask_user_bar"):
            done.set()
            return
        # 后台会话问的：存到那个会话，切过去再弹（和确认卡一样）
        from .. import session as _session
        origin = holder.get("_session")
        self._desktop_notify(origin or _session.get_active(), "ask",
                             questions[0]["question"] if questions else "")
        if origin is not None and origin is not _session.get_active():
            origin.pending_confirm = ("ask", questions, holder, done)
            self._refresh_session_list()
            return
        self._release_pending_ask()      # 还挂着旧的就先放掉（不写答案）

        self.show()
        self.raise_()
        self.activateWindow()
        self._ask_questions = list(questions)
        self._ask_holder = holder
        self._ask_done = done
        n = len(questions)
        # 推荐项默认选中（normalize 已把它排到第一）：直接 Enter 就是同意推荐
        self._ask_picked = [[i for i, o in enumerate(q["options"]) if o.get("recommended")]
                            for q in questions]
        self._ask_other = [""] * n
        self._ask_saved_pick = [None] * n
        self._ask_warned = False
        self._ask_go(0)
        self.ask_user_bar.setVisible(True)
        self.ask_user_bar.setFocus()

    # ══════════════════════════════════════
    # 渲染
    # ══════════════════════════════════════

    def _ask_answered(self, i: int) -> bool:
        return bool(self._ask_picked[i]) or bool(self._ask_other[i].strip())

    def _ask_go(self, idx: int):
        """切到第 idx 题：重建选项行，「其他」框填回这题写过的字。"""
        if not self._ask_questions or not 0 <= idx < len(self._ask_questions):
            return
        self._ask_idx = idx
        q = self._ask_questions[idx]
        multi = q.get("multi_select", False)
        note = (f'<span style="font-weight:400; color:{self._t("text_dim")}; font-size:12.5px">'
                '（可多选）</span>') if multi else ""
        self._ask_question.setText(html.escape(q["question"]) + note)

        for row in self._ask_option_rows:
            _drop(row)
        self._ask_option_rows = []
        for k, opt in enumerate(q["options"]):
            row = _AskOption(k + 1, opt, multi)
            row.clicked.connect(lambda k=k: self._ask_pick(k))
            self._ask_opts_layout.addWidget(row)
            self._ask_option_rows.append(row)
        self._ask_other_row.set_marker(len(q["options"]) + 1, multi)
        self._ask_other_row.input.setText(self._ask_other[idx])
        self._ask_refresh()

    def _ask_refresh(self):
        """按当前状态刷选中态、标签、徽章、提示和按钮（不重建控件）。"""
        if not self._ask_questions:
            return
        idx, n = self._ask_idx, len(self._ask_questions)
        q = self._ask_questions[idx]
        multi = q.get("multi_select", False)
        accent = self._t("send_active_bg")
        tick = self._svg_icon("check.svg", accent).pixmap(QSize(16, 16))
        white = self._svg_icon("check.svg", "#ffffff").pixmap(QSize(10, 10))
        for k, row in enumerate(self._ask_option_rows):
            row.set_on(k in self._ask_picked[idx], tick, white)
        self._ask_other_row.setProperty("on", bool(self._ask_other[idx].strip()))
        _repolish(self._ask_other_row)

        # 多题：标签一排，答过的打勾
        while self._ask_tabs_layout.count():
            item = self._ask_tabs_layout.takeAt(0)
            if item.widget():
                _drop(item.widget())
        self._ask_tabs.setVisible(n > 1)
        if n > 1:
            green = self._svg_icon("check.svg", self._t("badge_done_text"))
            for i, qq in enumerate(self._ask_questions):
                tab = QPushButton(qq["header"])
                tab.setObjectName("askTab")
                tab.setCursor(Qt.PointingHandCursor)
                tab.setFocusPolicy(Qt.NoFocus)
                state = "cur" if i == idx else ("done" if self._ask_answered(i) else "")
                tab.setProperty("state", state)
                if state == "done":
                    tab.setIcon(green)
                    tab.setIconSize(QSize(11, 11))
                tab.clicked.connect(lambda _=False, i=i: self._ask_go(i))
                self._ask_tabs_layout.addWidget(tab)
            self._ask_tabs_layout.addStretch(1)
        self._ask_badge.setText(f"{idx + 1} / {n}" if n > 1 else "等你选")

        last = idx == n - 1
        self._ask_primary_btn.setText("提交" if last else "下一题")
        self._ask_prev_btn.setVisible(n > 1 and idx > 0)
        if not self._ask_warned:
            keys = len(q["options"]) + 1
            parts = [f"按 1–{keys} {'勾选' if multi else '选'}"]
            if n > 1:
                parts.append("← → 切题")
            parts.append("Enter " + ("提交" if last else "下一题"))
            parts.append("Esc 跳过")
            self._ask_set_hint("　".join(parts), warn=False)

    def _ask_set_hint(self, text: str, warn: bool):
        self._ask_hint.setText(text)
        self._ask_hint.setProperty("warn", warn)
        _repolish(self._ask_hint)

    # ══════════════════════════════════════
    # 交互
    # ══════════════════════════════════════

    def _ask_pick(self, k: int):
        """点 / 按数字选第 k 项：单选换成它（并清掉「其他」），多选勾上 / 取消。"""
        if not self._ask_questions:
            return
        idx = self._ask_idx
        if not 0 <= k < len(self._ask_questions[idx]["options"]):
            return
        if self._ask_questions[idx].get("multi_select"):
            picked = self._ask_picked[idx]
            if k in picked:
                picked.remove(k)
            else:
                picked.append(k)
                picked.sort()
        else:
            self._ask_picked[idx] = [k]
            self._ask_saved_pick[idx] = None
            if self._ask_other[idx]:
                self._ask_other[idx] = ""
                self._ask_other_row.input.clear()
        self._ask_refresh()
        self.ask_user_bar.setFocus()

    def _ask_on_other_edited(self, text: str):
        """单选题写了「其他」就不算选了上面哪项；删空了回到原来选的。"""
        if not self._ask_questions:
            return
        idx = self._ask_idx
        had = bool(self._ask_other[idx].strip())
        self._ask_other[idx] = text
        if not self._ask_questions[idx].get("multi_select"):
            if text.strip() and not had:
                self._ask_saved_pick[idx] = self._ask_picked[idx]
                self._ask_picked[idx] = []
            elif not text.strip() and had:
                self._ask_picked[idx] = self._ask_saved_pick[idx] or []
                self._ask_saved_pick[idx] = None
        self._ask_refresh()

    def _ask_primary(self):
        """「下一题」/「提交」。提交时还有没答的题：先跳到那题提醒一次，再按才交。"""
        if not self._ask_questions:
            return
        n = len(self._ask_questions)
        if self._ask_idx < n - 1:
            self._ask_go(self._ask_idx + 1)
            self.ask_user_bar.setFocus()
            return
        missing = [i for i in range(n) if not self._ask_answered(i)]
        if missing and not self._ask_warned:
            self._ask_warned = True
            if n > 1:
                self._ask_go(missing[0])
                msg = "还有题没答（标签没打勾的）：再按一次提交，没答的算跳过，让灵犀自己判断"
            else:
                msg = "还没选：再按一次提交就算跳过，让灵犀自己判断"
            self._ask_set_hint(msg, warn=True)
            self.ask_user_bar.setFocus()
            return
        self._resolve_ask(skipped=False)

    def _resolve_ask(self, skipped: bool):
        """写答案、唤醒 worker、收卡。skipped=True 是整张卡跳过（每题都是 None）。"""
        if self._ask_done is None:
            return
        answers = []
        for i, q in enumerate(self._ask_questions):
            if skipped or not self._ask_answered(i):
                answers.append(None)
                continue
            answers.append({"picked": [q["options"][k]["label"] for k in self._ask_picked[i]],
                            "other": self._ask_other[i].strip()})
        self._ask_holder["answers"] = answers
        self._ask_done.set()
        self._ask_clear()

    def _release_pending_ask(self):
        """停止 / 关窗 / 被新请求取代：不写答案直接唤醒 worker（工具回「没等到回答」）。"""
        done = getattr(self, "_ask_done", None)
        if done is None:
            return
        try:
            done.set()
        except Exception:
            pass
        self._ask_clear()

    def _ask_clear(self):
        self._ask_holder = None
        self._ask_done = None
        self._ask_questions = []
        self._ask_picked = []
        self._ask_other = []
        self._ask_saved_pick = []
        self._ask_warned = False
        if hasattr(self, "ask_user_bar"):
            self.ask_user_bar.setVisible(False)
            self._ask_other_row.input.clear()
            for row in self._ask_option_rows:
                _drop(row)
            self._ask_option_rows = []

    def _handle_ask_bar_keys(self, obj, event) -> bool:
        """卡片上：数字键选 / 勾、最后一个数字进「其他」、Enter 下一题或提交、Esc 跳过、← → 切题。
        「其他」输入框里：Esc 回到卡片（不丢字），Enter 由 returnPressed 接。"""
        bar = getattr(self, "ask_user_bar", None)
        if bar is None or event.type() != event.Type.KeyPress or not bar.isVisible():
            return False
        key = event.key()
        if obj is self._ask_other_row.input:
            if key == Qt.Key_Escape:
                bar.setFocus()
                return True
            return False
        if obj is not bar or not self._ask_questions:
            return False
        nopts = len(self._ask_questions[self._ask_idx]["options"])
        if Qt.Key_1 <= key <= Qt.Key_9:
            k = key - Qt.Key_1
            if k < nopts:
                self._ask_pick(k)
            elif k == nopts:
                self._ask_other_row.input.setFocus()
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._ask_primary()
            return True
        if key == Qt.Key_Escape:
            self._resolve_ask(skipped=True)
            return True
        if key == Qt.Key_Left:
            self._ask_go(self._ask_idx - 1)
            return True
        if key == Qt.Key_Right:
            self._ask_go(self._ask_idx + 1)
            return True
        return False
