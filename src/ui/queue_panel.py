"""运行中输入队列面板（B09b）：本会话待发列表的可视化。

只做视图：数据源是 Session.input_queue（经 input_queue 模块归一的结构），
由 ChatUI 在主线程调用 render_queue() 重绘；所有按钮只发 Signal，
处置逻辑（持久化、派发、与 B09a 屏障的协调）都在 ChatUI 侧。

样子按设计稿 A5：一张卡，头上一行"排队 N 条 / 这一轮结束后发送"（暂停时是琥珀色的
横条和"继续发送"）；下面是带编号的待发列表，每行右边是文字按钮；已经发出去的收成
最后一行"已发送 N 条"，点开看。
"""
from datetime import datetime

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSizePolicy,
)

from .. import input_queue
from ..limits import QUEUE_EXCERPT_CHARS
from ._base import plain_tip
from .layouts import layout_widgets
from .quotes import _Bar, split_leading_quotes

_STATE_LABELS = {
    input_queue.QUEUED: "待处理",
    input_queue.HELD: "已暂停",
    input_queue.DISPATCHING: "等待上一轮结束",
    input_queue.ADMITTED: "运行中",
    input_queue.DONE: "已完成",
    input_queue.NEEDS_CHECK: "待核对",
}

_STATE_COLORS = {   # 主题色键名；画行时经 ChatUI 的取色函数按当前主题取值
    input_queue.QUEUED: "mv_indigo",
    input_queue.HELD: "mv_orange",
    input_queue.DISPATCHING: "mv_muted",
    input_queue.ADMITTED: "mv_ok",
    input_queue.DONE: "mv_muted",
    input_queue.NEEDS_CHECK: "mv_bad",
}

# 每种状态能做什么：(动作, 按钮文字, 是不是主要动作, 悬停说明)
_ACTIONS = {
    input_queue.QUEUED: (("process_now", "立即发送", True, "停下当前这一轮，马上发这一条"),
                         ("edit", "编辑", False, ""), ("delete", "删除", False, "")),
    input_queue.HELD: (("retry", "重试", True, ""), ("delete", "删除", False, "")),
    input_queue.NEEDS_CHECK: (("retry", "重新入队", True, ""), ("discard", "丢弃", False, "")),
}


def split_text(text, n_img):
    """一条排队消息分成（开头的引用, 正文摘录）。都没有时正文写「仅附件」。"""
    quotes, body = split_leading_quotes(text or "")
    body = input_queue.excerpt(body, QUEUE_EXCERPT_CHARS)
    if not quotes and not body:
        body = "（仅附件）"
    if n_img:
        body = (body + f"　图片 ×{n_img}").strip()
    return quotes, body


def describe(queue) -> dict | None:
    """面板上画什么：头上写什么、每条在什么状态、能点哪些按钮。Qt 面板和网页版画的是同一份；
    没有条目返回 None（面板藏起来）。"""
    items = (queue or {}).get("items") or []
    if not items:
        return None
    paused = bool(queue.get("paused"))
    pending = sum(1 for it in items if it.get("state") in (input_queue.QUEUED, input_queue.HELD))
    if paused:
        title, state = "已暂停", queue.get("pause_reason") or "排队的内容不会自动发出"
    else:
        title = f"排队 {pending} 条" if pending else "输入队列"
        state = "这一轮结束后按顺序发送" if pending else ""

    def row(it):
        st = it.get("state") or input_queue.QUEUED
        # 待发的不标状态（编号就是顺序）；其余状态如实标出
        label, tone = ("", "") if st == input_queue.QUEUED else (
            _STATE_LABELS.get(st, st), _STATE_COLORS.get(st, "mv_muted"))
        if st == input_queue.DONE:
            status = it.get("outcome_status") or ""
            result = "已发送" if status == "completed" else f"已发送，结果：{status}"
        else:
            result = ""
        return {"id": it["queue_item_id"], "text": it.get("text") or "", "images": len(it.get("images") or []),
                "label": label, "tone": tone, "result": result, "actions": _ACTIONS.get(st, ()),
                "note": it.get("hold_reason") or it.get("error") or ""}
    done = [it for it in items if it.get("state") == input_queue.DONE]
    return {"paused": paused, "title": title, "state": state,
            "rows": [row(it) for it in items if it.get("state") != input_queue.DONE], "done": [row(it) for it in done]}


_ROW_H = 38          # 一行的高度（有说明的行会高一些）
_QUOTE_SHARE = 0.4   # 带引用的一行里，引用最多占的宽度比例（设计稿「消息区 · 引用收尾」）


class _Elided(QLabel):
    """单行，放不下末尾省略。能压到任意窄（最小宽度报 0），宽度由 _QueueText 分配。"""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self._full = " ".join((text or "").split())
        self.setTextFormat(Qt.PlainText)     # 排队的是用户原话，写了 <div> 也照样显示
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setText(self._full)

    def full(self) -> str:
        return self._full

    def natural_width(self) -> int:
        return self.fontMetrics().horizontalAdvance(self._full) + 2

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, max(0, self.width() - 2)))


class _QueueText(QWidget):
    """排队一行的文字部分。消息开头的「> 」引用和正文分开写，同气泡：一条细线 + 次要色的引用，
    后面是正文。引用最多占这一行的四成（没写正文时占满），几段引用只写第一段 +「等 N 段」。
    以前整段压成一行，「>」露在外面，引用和问题连成一句。

    子控件自己摆（resizeEvent），不用布局：引用的宽度取决于这一行的宽度，放进 QHBoxLayout 时
    布局先按旧约束排完、resizeEvent 里再改宽度已经晚了，正文停在旧位置和引用叠在一起。"""

    _GAP = 8

    def __init__(self, text: str, n_img: int, bar_color: str, parent=None):
        super().__init__(parent)
        quotes, body = split_text(text, n_img)
        self.quotes = quotes
        self.bar = None
        self.quote_label = None
        self.more_label = None
        if quotes:
            self.bar = _Bar(2, bar_color, self)
            self.bar.setFixedHeight(14)
            self.quote_label = _Elided(quotes[0], self)
            self.quote_label.setObjectName("queueQuote")
            if len(quotes) > 1:
                self.more_label = QLabel(f"等 {len(quotes)} 段", self)
                self.more_label.setObjectName("queueQuoteMore")
        self.body_label = _Elided(body, self) if body else None
        self.setToolTip(plain_tip(text))
        self.setMinimumHeight(_ROW_H)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def minimumSizeHint(self):
        return QSize(0, _ROW_H)

    def sizeHint(self):
        w = 0
        for lbl in (self.quote_label, self.more_label, self.body_label):
            if lbl is not None:
                w += lbl.fontMetrics().horizontalAdvance(lbl.text()) + self._GAP
        return QSize(w + (10 if self.bar is not None else 0), _ROW_H)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def _place(self):
        W, H = self.width(), self.height()
        x = 0
        if self.bar is not None:
            self.bar.setGeometry(x, (H - 14) // 2, 2, 14)
            x += 2 + self._GAP
            cap = (W - x) if self.body_label is None else int(W * _QUOTE_SHARE)
            qw = max(0, min(self.quote_label.natural_width(), cap))
            self.quote_label.setGeometry(x, 0, qw, H)
            x += qw + self._GAP
            if self.more_label is not None:
                mw = self.more_label.sizeHint().width()
                self.more_label.setGeometry(x, 0, mw, H)
                x += mw + self._GAP
        if self.body_label is not None:
            self.body_label.setGeometry(x, 0, max(0, W - x), H)


_MAX_VISIBLE = 5     # 最多露出几行，再多在面板里滚动


class QueuePanel(QFrame):
    """本会话的待发输入列表。数据与处置都在 ChatUI，这里只画。"""

    edit_requested = Signal(str)
    delete_requested = Signal(str)
    process_now_requested = Signal(str)
    retry_requested = Signal(str)
    discard_requested = Signal(str)
    resume_requested = Signal()

    def __init__(self, color_getter):
        super().__init__()
        self._color = color_getter
        self._show_done = False
        self._last_queue = None
        self.setObjectName("queuePanel")
        self.setVisible(False)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 头：排队 N 条 + 说明；暂停时整条变琥珀色，右边"继续发送"
        self._header = QFrame()
        self._header.setObjectName("queueHeader")
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(14, 7, 10, 7)
        header_layout.setSpacing(10)
        self._title = QLabel("输入队列")
        self._title.setObjectName("queueTitle")
        header_layout.addWidget(self._title)
        self._state_label = QLabel("")
        self._state_label.setObjectName("queueState")
        self._state_label.setWordWrap(True)
        header_layout.addWidget(self._state_label, 1)
        self._resume_btn = QPushButton("继续发送")
        self._resume_btn.setObjectName("queueResume")
        self._resume_btn.setCursor(Qt.PointingHandCursor)
        self._resume_btn.setToolTip("从暂停处继续，按顺序发送排队的内容")
        self._resume_btn.clicked.connect(self.resume_requested.emit)
        header_layout.addWidget(self._resume_btn, 0, Qt.AlignVCenter)
        outer.addWidget(self._header)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setFixedHeight(0)     # 行数决定高度（见 _relayout）
        self._rows_host = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)
        self._scroll.setWidget(self._rows_host)
        outer.addWidget(self._scroll)

        # 尾：已发送的条目收成一行
        self._done_btn = QPushButton("")
        self._done_btn.setObjectName("queueDone")
        self._done_btn.setCursor(Qt.PointingHandCursor)
        self._done_btn.clicked.connect(self._toggle_done)
        self._done_btn.setVisible(False)
        outer.addWidget(self._done_btn, 0, Qt.AlignLeft)
        self.apply_theme()

    def apply_theme(self, paused=False):
        """整张卡跟主题走（深色下不能是系统的白底）。行内的状态色在 _build_row 里按当前主题取，
        切主题后由 ChatUI 重画一次队列。"""
        c = self._color
        head_bg = c("mv_header_bg")
        state_color = c("mv_text_sec")
        if paused:
            head_bg = c("mv_gate_bg")
            state_color = c("mv_gate_text")
        self.setStyleSheet(
            f"#queuePanel {{ background: {c('mv_card_bg')}; border: 1px solid {c('mv_card_border')}; "
            f"border-radius: 12px; }}"
            f"#queueHeader {{ background: {head_bg}; border: none; border-top-left-radius: 11px; "
            f"border-top-right-radius: 11px; }}"
            f"QLabel {{ color: {c('mv_text')}; background: transparent; font-size: 13px; }}"
            f"QLabel#queueTitle {{ font-weight: 600; }}"
            f"QLabel#queueState {{ color: {state_color}; }}"
            f"QLabel#queueNum {{ color: {c('mv_muted')}; }}"
            f"QLabel#queueQuote, QLabel#queueQuoteMore {{ color: {c('mv_quote_text')}; font-size: 12.5px; }}"
            f"QLabel#queueNote {{ color: {c('mv_err_text')}; font-size: 12px; }}"
            f"QFrame[class=\"queueRow\"] {{ background: transparent; border: none; "
            f"border-top: 1px solid {c('mv_result_border')}; }}"
            f"QPushButton#queueResume {{ background: {c('mv_indigo')}; color: {c('mv_view_bg')}; border: none; "
            f"border-radius: 7px; padding: 4px 12px; font-size: 12px; }}"
            f"QPushButton#queueAction {{ background: transparent; border: none; border-radius: 6px; "
            f"padding: 3px 8px; font-size: 12px; color: {c('mv_text3')}; }}"
            f"QPushButton#queueAction:hover {{ background: {c('mv_header_bg')}; }}"
            f"QPushButton#queueAction[primary=\"true\"] {{ color: {c('mv_indigo')}; }}"
            f"QPushButton#queueDone {{ background: transparent; border: none; padding: 6px 14px; "
            f"font-size: 12px; color: {c('mv_text_sec')}; text-align: left; }}"
            f"QPushButton#queueDone:hover {{ color: {c('mv_indigo')}; }}")
        for w in (self._scroll.viewport(), self._rows_host):
            w.setStyleSheet("background: transparent;")

    # ── 渲染 ──

    def render_queue(self, queue):
        """用会话的队列结构整幅重绘（条目量小，整建比差量简单可靠）。"""
        self._last_queue = queue
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        view = describe(queue)
        if view is None:
            self.setVisible(False)
            return
        self.setVisible(True)
        self.apply_theme(paused=view["paused"])
        self._title.setText(view["title"])
        self._state_label.setText(view["state"])
        self._resume_btn.setVisible(view["paused"])

        for n, row in enumerate(view["rows"] + (view["done"] if self._show_done else []), start=1):
            self._rows_layout.addWidget(self._build_row(row, n))
        if view["done"]:
            arrow = "收起" if self._show_done else "展开"
            self._done_btn.setText(f"已发送 {len(view['done'])} 条　{arrow}")
            self._done_btn.setVisible(True)
        else:
            self._done_btn.setVisible(False)
        self._relayout()

    def _toggle_done(self):
        self._show_done = not self._show_done
        self.render_queue(self._last_queue)

    def _relayout(self):
        heights = [max(_ROW_H, w.sizeHint().height()) for w in layout_widgets(self._rows_layout)]
        self._scroll.setFixedHeight(sum(heights[:_MAX_VISIBLE]))

    def _build_row(self, view, n):
        row = QFrame()
        row.setObjectName("queue-row-" + view["id"])   # 处置和测试都按它找行
        row.setProperty("class", "queueRow")
        row.setAccessibleName(f"排队第 {n} 条")
        holder = QVBoxLayout(row)
        holder.setContentsMargins(14, 0, 8, 0)
        holder.setSpacing(0)
        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(10)
        holder.addLayout(line)

        num = QLabel(str(n))
        num.setObjectName("queueNum")
        num.setFixedWidth(16)
        line.addWidget(num, 0, Qt.AlignVCenter)

        line.addWidget(_QueueText(view["text"], view["images"], self._color("mv_quote_bar")), 1)
        if view["label"]:
            chip = QLabel(view["label"])
            chip.setStyleSheet(f"color: {self._color(view['tone'])}; font-size: 12px;")
            line.addWidget(chip)
        for action, text, primary, tip in view["actions"]:
            signal = getattr(self, action + "_requested")
            line.addWidget(self._btn(text, lambda _=False, s=signal: s.emit(view["id"]), primary=primary, tip=tip))
        if view["result"]:
            done = QLabel(view["result"])
            done.setStyleSheet(f"color: {self._color('mv_muted')}; font-size: 12px;")
            line.addWidget(done)

        note = view["note"]
        if note:
            # 为什么停在这里：放在文字下面一行，原因写全（悬停看完整）
            note_lbl = QLabel(input_queue.excerpt(note, 80))
            note_lbl.setTextFormat(Qt.PlainText)
            note_lbl.setObjectName("queueNote")
            note_lbl.setToolTip(plain_tip(note))
            note_lbl.setWordWrap(True)
            note_lbl.setContentsMargins(26, 0, 0, 8)
            holder.addWidget(note_lbl)
        return row

    def _btn(self, text, on_click, primary=False, tip=""):
        btn = QPushButton(text)
        btn.setObjectName("queueAction")
        btn.setProperty("primary", "true" if primary else "false")
        btn.setCursor(Qt.PointingHandCursor)
        if tip:
            btn.setToolTip(tip)
        btn.clicked.connect(on_click)
        return btn


def format_created_at(iso):
    try:
        return datetime.fromisoformat(iso).strftime("%H:%M")
    except Exception:
        return ""
