"""消息流里的一轮对话：圆角卡 _Round、用户回合 UserTurn、助手回合 AssistantTurn、思考块 ThinkingChip、
步骤头、等待提示、恢复说明、过程摘要。

从 message_view.py 拆出（2026-12-14）。
"""
import re
import time

from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFontMetricsF, QIcon, QPainter, QPen,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from .helpers import strip_leading_emoji
from .fonts import BODY, MONO_CSS, ui_font
from .mv_base import (
    _ANSWER_DY, _CX, _deleted, _draw_node, _esc, _FitLabel, _fmt_secs, _HfwCachedLabel,
    _hold_scroll, _icon, _P, _settle_layout, BodyText, GUTTER, MetaLine, SVG_CHEVRON_DOWN,
    SVG_CHEVRON_RIGHT, SVG_REFRESH, SVG_STAR,
)
from .mv_tool_cards import (
    _HOOK_ON_TOOL, _ToolGroup, HookRow, ToolCallCard,
)



class _Round(QWidget):
    """一轮对话：左边线槽里画竖线和节点，右边纵向排这一轮的各块。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._v = QVBoxLayout(self)
        self._v.setContentsMargins(GUTTER, 0, 0, 0)
        self._v.setSpacing(0)
        self._nodes = []              # [(widget, kind, info)]
        self.assistant_turns = []
        self.current_step = None      # (步号, 步骤名)：流里最近插过的计划步骤分段

    def add(self, w, top_gap=0):
        if top_gap and self._v.count():
            self._v.addSpacing(top_gap)
        self._v.addWidget(w)
        return w

    def add_node(self, widget, kind, **info):
        self._nodes.append((widget, kind, info))
        self.update()

    def collapse_process(self, *, need_answer=False):
        for turn in self.assistant_turns:
            turn.collapse_process(need_answer=need_answer)

    def event(self, e):
        handled = super().event(e)
        if e.type() == QEvent.LayoutRequest:
            self.update()    # 子块高度变了（展开、流式追加）：节点位置跟着重画
        return handled

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.update()

    def answer_body(self):
        """这一轮的最终回答（最后一段回复的最后一个正文块），线上给它一个实心圆点；
        这一轮不是以回答收尾（停在工具上、报了错、后面还有提示）时返回 None——
        那时最后一段正文只是过渡回复，标成回答会误导。"""
        turn = self.assistant_turns[-1] if self.assistant_turns else None
        if turn is None or _deleted(turn) or not turn.isVisibleTo(self):
            return None
        for j in range(turn._v.count() - 1, -1, -1):
            b = turn._v.itemAt(j).widget()
            if b is None or not b.isVisibleTo(self):
                continue
            if isinstance(b, _Block) and b.inner.objectName() == "msgActions":
                continue
            return b.inner if isinstance(b, _Block) and isinstance(b.inner, BodyText) else None
        return None

    def _content_bottom(self) -> int:
        """这一轮里用户消息之后的内容画到哪（本控件坐标）：回答末尾那排复制 / 重新生成不算
        （藏着也占位，算进去线会伸进空白里）；只有用户消息时返回 0（不往下拖一截）。"""
        bottom = 0
        for i in range(self._v.count()):
            w = self._v.itemAt(i).widget()
            if w is None or isinstance(w, UserTurn) or not w.isVisibleTo(self):
                continue
            target = w
            if isinstance(w, AssistantTurn):
                blocks = [w._v.itemAt(j).widget() for j in range(w._v.count())]
                blocks = [b for b in blocks if b is not None and b.isVisibleTo(self)
                          and not (isinstance(b, _Block) and b.inner.objectName() == "msgActions")]
                if not blocks:
                    continue
                target = blocks[-1]
            try:
                y = target.mapTo(self, QPoint(0, 0)).y() + target.height()
            except RuntimeError:
                continue
            bottom = max(bottom, y)
        return bottom - 4 if bottom else 0

    def paintEvent(self, e):
        pts = []
        for w, kind, info in self._nodes:
            try:
                if not w.isVisibleTo(self):
                    continue
                dy = info.get("dy", 10)
                y = w.mapTo(self, QPoint(0, 0)).y() + (dy(w) if callable(dy) else dy)
            except RuntimeError:   # 块已被删除
                continue
            pts.append((y, w, kind, info))
        answer = self.answer_body()
        if answer is not None and pts:
            try:
                y = answer.mapTo(self, QPoint(0, 0)).y() + _ANSWER_DY
                pts.append((y, answer, "answer", {}))
            except RuntimeError:
                pass
        if not pts:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        thread = QColor(_P["indigo"])
        ys = [pt[0] for pt in pts]
        # 竖线从第一个节点一直画到这一轮内容的底（回答最后一行），不停在最后一个节点上——
        # 收起过程后最后一个节点是那行摘要，下面整段回答旁边是空的；只有一个节点的轮也画
        end = max(max(ys), self._content_bottom())
        if end > min(ys):
            pen = QPen(thread, 2)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(_CX, min(ys)), QPointF(_CX, end))
            if end - max(ys) >= 24:
                # 线的底端收一个小空心圆：这一轮到这里结束（离最后一个节点太近就不画，免得挤在一起）
                p.setBrush(QColor(_P["view_bg"]))
                p.drawEllipse(QPointF(_CX, end), 4, 4)
        for y, w, kind, info in pts:
            _draw_node(p, kind, QPointF(_CX, y), w, info)
        p.end()


class ThinkingChip(QWidget):
    """思考块：一个小按钮（思考中… / 思考了 N 秒），点开看思考内容。

    思考常有几千字，以前每来一小段就把整段重新 setText：展开着时每次都要重排全文，2026-12-08
    在长会话里实测排版吃掉主线程七成（每次 4ms、最长 45ms，每秒只画得出 46 帧）。现在：
    - 收着时不往标签里填字，点开（或 Ctrl+F 搜到它）时才填（_fill）；
    - 展开着、还在写：内容按换行切成几块（每块到 _BLOCK_CHARS 字左右就在换行处封住），封住的块
      不再动，每次只改最后一块——排版量不随思考长度增长；新来的字攒一下，最多每 _FLUSH_MS 刷一次
      （每秒来几十段，每段都重排一次富文本折行太贵；思考不用逐字跟上）；
    - 写完（set_live(False) 之后 AssistantTurn._close_think 交一次全文，走 update_content 的
      不在写那一支）合回一整块，跨段选中、复制和以前一样。"""

    _BLOCK_CHARS = 300
    _FLUSH_MS = 66

    def __init__(self, char_count: int = 0, content: str = "", parent=None):
        super().__init__(parent)
        self._open = False
        self._live = False
        self._content = content
        self._char_count = char_count
        self._t0 = time.monotonic()
        self._secs = None
        self._blocks = []            # 正文标签：写完 / 没在写时一块，写的过程中按换行切成几块
        self._sealed = 0             # 前面几块已经封住，共占 _content 的前 _sealed_len 个字
        self._sealed_len = 0
        self._filled = False         # 标签里的字是不是跟 _content 对得上（收着时不填）
        self._flush_pending = False  # 展开着在写：攒着的字等定时刷
        self._label_state = None
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)

        # 用 QPushButton 原生 icon+text（不要往按钮里塞 QLabel 布局——真机上子 label 常不绘制）；
        # 从右往左排，箭头就在文字右边
        self.btn = QPushButton()
        self.btn.setObjectName("thinkChip")
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setLayoutDirection(Qt.RightToLeft)
        self.btn.setIconSize(QSize(12, 12))
        chip_wrap = QHBoxLayout()
        chip_wrap.setContentsMargins(0, 0, 0, 0)
        chip_wrap.addWidget(self.btn, 0, Qt.AlignLeft)
        chip_wrap.addStretch(1)
        v.addLayout(chip_wrap)

        # 底色 + 左边那条线在容器上，字在里面的标签上（QSS 的内边距对容器不起作用，用布局边距）
        self.panel = QWidget()
        self.panel.setObjectName("thinkPanel")
        self.panel.setAttribute(Qt.WA_StyledBackground, True)
        self._pv = QVBoxLayout(self.panel)
        self._pv.setContentsMargins(14, 12, 14, 12)
        self._pv.setSpacing(0)
        self.panel.setVisible(False)
        v.addWidget(self.panel)

        self._refresh_label()
        self.btn.clicked.connect(self._toggle)

    # —— 正文标签 ——
    def _new_block(self) -> QLabel:
        lbl = _HfwCachedLabel()
        lbl.setProperty("mv", "thinkText")
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.RichText)
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._pv.addWidget(lbl)
        self._blocks.append(lbl)
        return lbl

    @staticmethod
    def _html(text: str) -> str:
        return _esc(text).replace("\n", "<br>")

    def _reset_blocks(self):
        for lbl in self._blocks[1:]:
            self._pv.removeWidget(lbl)
            lbl.setParent(None)
            lbl.deleteLater()
        self._blocks = self._blocks[:1]
        if not self._blocks:
            self._new_block()
        self._sealed = 0
        self._sealed_len = 0

    def _fill(self):
        """把 _content 填进标签：写完了是一整块；还在写就从头按块切好。"""
        self._reset_blocks()
        if self._live:
            self._sealed_len = 0
            self._blocks[0].setText("")
            self._stream_tail()
        else:
            self._blocks[0].setText(self._html(self._content))
        self._filled = True

    def _stream_tail(self):
        """还在写：没封住的那一截放在最后一块里；够长了就在换行处封住、另起一块。"""
        while True:
            tail = self._content[self._sealed_len:]
            cut = -1
            if len(tail) > self._BLOCK_CHARS:
                # 在 _BLOCK_CHARS 字以内最后一个换行处封；这一截里没有换行就用它之后的第一个换行
                # （一次攒了好几百字再刷时，不能整段塞进一块）
                cut = tail.rfind("\n", 0, self._BLOCK_CHARS + 1)
                if cut <= 0:
                    cut = tail.find("\n", self._BLOCK_CHARS)
                if cut >= len(tail) - 1:
                    cut = -1                     # 换行就在末尾：等后面的字来了再封
            if cut <= 0:
                html = self._html(tail)
                last = self._blocks[-1]
                if last.text() != html:
                    last.setText(html)
                return
            # 换行留在这一块的末尾之后（下一块从新的一行开始），和一整块时的换行一样
            self._blocks[-1].setText(self._html(tail[:cut]))
            self._sealed_len += cut + 1
            self._new_block()

    def ensure_filled(self):
        """搜索要搜到收着的思考内容时用：标签还没填就先填上（保持收着）。"""
        if not self._filled:
            self._fill()

    def text(self) -> str:
        return self._content

    def _refresh_label(self):
        if self._live:
            text = "思考中…"
        elif self._secs is not None:
            text = f"思考了 {_fmt_secs(self._secs)}"
        else:
            n = self._char_count if self._content == "" else len(self._content)
            text = f"思考过程 {n} 字"
        state = (text, self._open)
        if state == self._label_state:          # 流式时每段都会来一次：没变就别重设按钮
            return
        self._label_state = state
        self.btn.setText(text)
        chevron = SVG_CHEVRON_DOWN if self._open else SVG_CHEVRON_RIGHT
        self.btn.setIcon(QIcon(_icon(chevron, _P["text_sec"], 12)))

    def set_live(self, live: bool):
        if self._live and not live and self._secs is None:
            self._secs = max(1, round(time.monotonic() - self._t0))
        self._live = live
        self._refresh_label()

    def _flush(self):
        self._flush_pending = False
        if self._open and self._filled and self._live:
            self._stream_tail()

    def update_content(self, content: str):
        self._content = content
        if self._open and self._filled and self._live:
            if not self._flush_pending:
                self._flush_pending = True
                QTimer.singleShot(self._FLUSH_MS, self, self._flush)
        elif self._open:
            self._fill()
        else:
            self._filled = False
        self._refresh_label()

    def _toggle(self):
        _hold_scroll(self)
        self._open = not self._open
        if self._open and not self._filled:
            self._fill()
        self.panel.setVisible(self._open)
        self._refresh_label()
        _settle_layout(self)


class Notice(QLabel):
    """程序提示（自动重试、拒绝调用、恢复说明……）：不是工具输出，也不是模型说的话。"""
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("notice")
        self.setWordWrap(True)
        self.setTextFormat(Qt.PlainText)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setText(text)


def _notice_tone(text: str) -> str:
    s = (text or "").lstrip()
    if s.startswith(("❌", "⛔")):
        return "bad"
    if s.startswith(("⚠", "🔒", "⏱", "⏹")):
        return "orange"
    return "muted2"


class StepHeader(QWidget):
    """计划步骤分段：线上一个带编号的圆（完成 / 进行中 / 待办），右边是步骤名。

    步骤来自任务计划本身（模型调用计划工具后程序记下的状态），不是从回复文字里猜的。"""
    _NOTES = {"in_progress": "进行中", "done": "已完成"}

    def __init__(self, n: int, title: str, status: str = "in_progress", parent=None):
        super().__init__(parent)
        self.n = n
        self.status = status
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 4, 0, 4)
        h.setSpacing(12)
        self._title = QLabel(title)
        self._title.setTextFormat(Qt.PlainText)      # 步骤名是模型写的，「把 <title> 改成中文」要原样显示
        self._title.setWordWrap(True)
        self._title.setProperty("mv", "stepTitle")
        h.addWidget(self._title, 1)
        self._note = QLabel()
        self._note.setProperty("mv", "secondary12")
        h.addWidget(self._note, 0, Qt.AlignTop)
        self.set_status(status)

    def set_status(self, status: str):
        self.status = status
        self._note.setText(self._NOTES.get(status, ""))
        self.update()
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, _Round):
            parent = parent.parentWidget()
        if parent is not None:
            parent.update()

    @property
    def title(self) -> str:
        return self._title.text()

    def flash(self, ms: int = 1400):
        """从任务面板点过来时短暂高亮，看得出落在了哪儿。"""
        self.setObjectName("stepHeader")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(f"#stepHeader {{ background:{_P['indigo_soft']}; border-radius:6px; }}")
        QTimer.singleShot(ms, self, lambda: self.setStyleSheet(""))


_WAITING_LABEL = "等待响应"
# 一个 chunk 都没收到超过这么久，多半是服务商在排队（DeepSeek 高峰期会让请求排到 10 分钟）
QUEUE_HINT_AFTER_S = 30
QUEUE_HINT = "服务商可能在排队，高峰期常见。可以先停止，过会儿再继续。"


def waiting_phase(text: str) -> tuple[str, bool]:
    """streaming 发来的指示器整句 → (标签, 是不是还没收到任何东西)。

    整句形如「等待响应... (12s)」「模型思考中... (12s)」「🔧 正在生成工具调用 write_file... (3s)」，
    秒数由指示器自己走，这里只取前面的标签。只有「等待响应」才可能是服务商在排队：
    后两种说明 chunk 已经在来了，只是还没有正文。
    """
    label = strip_leading_emoji((text or "").strip())
    label = re.sub(r"(\.\.\.|…)?\s*(\(\d+s\))?$", "", label).strip() or _WAITING_LABEL
    return label, label == _WAITING_LABEL


class WaitingIndicator(QWidget):
    """等待模型响应：转圈 + 「等待响应 N 秒」（自走秒表）。

    一直没收到 chunk 超过 QUEUE_HINT_AFTER_S 秒，下面多一行说服务商可能在排队——
    不然看着像灵犀卡了。思考中 / 生成工具调用阶段 chunk 一直在来，不提示。
    """
    def __init__(self, start_elapsed: int = 0, parent=None, text: str = ""):
        super().__init__(parent)
        self._elapsed = start_elapsed
        self._label, self._may_queue = waiting_phase(text)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        from .widgets import LoadingSpinner
        row.addWidget(LoadingSpinner(size=14, color=_P["indigo"]), 0, Qt.AlignVCenter)
        self._lbl = QLabel()
        self._lbl.setProperty("mv", "secondary13")
        row.addWidget(self._lbl, 0, Qt.AlignVCenter)
        row.addStretch(1)
        v.addLayout(row)
        self._hint = QLabel(QUEUE_HINT)
        self._hint.setWordWrap(True)
        self._hint.setContentsMargins(22, 0, 0, 0)   # 和上面的文字对齐（转圈 14 + 间距 8）
        self._hint.setProperty("mv", "secondary12")
        self._hint.hide()
        v.addWidget(self._hint)
        self._tick()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._bump)
        self._timer.start(1000)

    def set_phase(self, text: str):
        """后台心跳每秒报一次当前阶段；从「等待响应」进到「模型思考中」就收起排队提示。"""
        label, may_queue = waiting_phase(text)
        if (label, may_queue) != (self._label, self._may_queue):
            self._label, self._may_queue = label, may_queue
            self._tick()

    def hint_visible(self) -> bool:
        return not self._hint.isHidden()

    def _tick(self):
        self._lbl.setText(f"{self._label} {self._elapsed} 秒")
        self._hint.setVisible(self._may_queue and self._elapsed >= QUEUE_HINT_AFTER_S)

    def _bump(self):
        self._elapsed += 1
        self._tick()


class _ProcessSummary(QPushButton):
    """收起后的一行：调用了 N 次工具，思考 M 次 ›。整行可点，行尾箭头朝右 = 收着、朝下 = 开着
    （设计稿「消息流整理」③：原来的「展开过程」文字按钮换成箭头）。"""
    def __init__(self, text: str, on_toggle, parent=None):
        super().__init__(parent)
        self.setObjectName("procSummary")
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self._open = False
        self._on_toggle = on_toggle
        self.btn = self              # 兼容旧引用（summary.btn.click()）
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 2, 6, 2)
        h.setSpacing(6)
        self.label = QLabel(text)
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        h.addWidget(self.label, 0, Qt.AlignVCenter)
        self._chev = QLabel()
        self._chev.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._chev.setFixedSize(12, 12)
        h.addWidget(self._chev, 0, Qt.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.clicked.connect(self._toggle)
        self._sync()

    def sizeHint(self):
        return self.layout().sizeHint()

    def minimumSizeHint(self):
        return self.layout().minimumSize()

    def is_open(self) -> bool:
        return self._open

    def _sync(self):
        self._chev.setPixmap(_icon(SVG_CHEVRON_DOWN if self._open else SVG_CHEVRON_RIGHT,
                                   _P["muted2"], 12))
        tip = "收起过程" if self._open else "展开过程"
        self.setToolTip(tip)
        self.setAccessibleName(f"{self.label.text()}，{tip}")

    def _toggle(self):
        _hold_scroll(self)
        self._open = not self._open
        self._sync()
        self._on_toggle(self._open)
        _settle_layout(self)


class RecoveryNote(QWidget):
    """继续任务 / 中断恢复的说明（设计稿「消息流整理」②）：线上一个小圆点 + 一行灰字；
    现场变化、结果未知的操作这些细节收在「详情」里，点了才显示。

    以前整段画成通栏灰底的程序提示，比用户自己的消息还显眼。"""
    def __init__(self, title: str, details=(), parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        icon = QLabel()
        icon.setPixmap(_icon(SVG_REFRESH, _P["muted2"], 13))
        icon.setFixedSize(13, 13)
        head.addWidget(icon, 0, Qt.AlignVCenter)
        self.title = QLabel(title)
        self.title.setProperty("mv", "recTitle")
        self.title.setTextFormat(Qt.PlainText)
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        head.addWidget(self.title, 0, Qt.AlignVCenter)
        self.link = QPushButton("详情")
        self.link.setProperty("mv", "recLink")
        self.link.setCursor(Qt.PointingHandCursor)
        self.link.clicked.connect(self.toggle)
        head.addWidget(self.link, 0, Qt.AlignVCenter)
        head.addStretch(1)
        v.addLayout(head)
        self.detail = QLabel()
        self.detail.setProperty("mv", "recDetail")
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail.setContentsMargins(19, 0, 0, 0)
        v.addWidget(self.detail)
        self._details = []
        self._open = False
        self.add_details(details)

    def add_details(self, lines):
        self._details.extend(ln for ln in lines if ln)
        self.detail.setText("\n".join(self._details))
        self.link.setVisible(bool(self._details))
        self.detail.setVisible(self._open and bool(self._details))

    def is_open(self) -> bool:
        return self._open

    def toggle(self):
        _hold_scroll(self)
        self._open = not self._open
        self.link.setText("收起" if self._open else "详情")
        self.detail.setVisible(self._open and bool(self._details))
        _settle_layout(self)


def _split_recovery_text(text: str):
    """恢复说明 → (标题, 细节行)：第一行去掉开头的表情是标题，其余是细节。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return "", []
    return strip_leading_emoji(lines[0]).strip(), lines[1:]


class _HoverButtons:
    """一排幽灵按钮的显隐（设计稿「消息流整理」①⑤）：pinned 时常显，否则鼠标移到宿主
    （用户消息 / 那段回复）上才出现。藏起来也占着位置——显隐时旁边的文字不重排、
    下面的内容不跳。"""
    def __init__(self, buttons, pinned=False):
        self.buttons = list(buttons)
        self.pinned = pinned
        self.hovered = False
        for b in self.buttons:
            sp = b.sizePolicy()
            sp.setRetainSizeWhenHidden(True)
            b.setSizePolicy(sp)
        self.apply()

    def apply(self):
        on = self.pinned or self.hovered
        for b in self.buttons:
            if not _deleted(b):
                b.setVisible(on)

    def set_hovered(self, hovered):
        if hovered != self.hovered:
            self.hovered = hovered
            self.apply()

    def set_pinned(self, pinned):
        if pinned != self.pinned:
            self.pinned = pinned
            self.apply()


class UserTurn(QWidget):
    """用户的一句话：线上一个空心圆，右边是浅靛蓝底的气泡（宽度贴合文字，不再另加"你"标签）。
    只放原文时和 AI 的正文、过程说明长得一样，一轮里分不出哪句是用户说的。"""
    _LINE_HEIGHT = 1.6

    def __init__(self, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.bubble = QFrame()
        self.bubble.setObjectName("userBubble")
        self.bubble.setAttribute(Qt.WA_StyledBackground, True)
        v = QVBoxLayout(self.bubble)
        # 行高放大多出来的那截，Qt 加在每一行下面，最后一行也一样：照常上下各留 8 的话，
        # 底下比顶上多白一截，文字看着偏上。把这截从底部挪到顶部，文字上下就对称了。
        # （线上的空心圆对的是正文第一行，add_node 锚在 body 上，不受影响。）
        extra = round((self._LINE_HEIGHT - 1) * QFontMetricsF(ui_font(BODY)).height())
        bottom = max(0, 8 - extra)
        v.setContentsMargins(14, bottom + extra, 14, bottom)
        v.setSpacing(0)
        # 引用（设计稿「消息区：引用」）：开头连续的「> 」行画成小一号的引用块，在正文上面
        self._quotes_box = QVBoxLayout()
        self._quotes_box.setContentsMargins(0, 0, 0, 0)
        self._quotes_box.setSpacing(6)
        v.addLayout(self._quotes_box)
        self._quotes = []
        self.body = _FitLabel()
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.RichText)
        self.body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.body.setProperty("mv", "userBody")
        v.addWidget(self.body)
        row.addWidget(self.bubble, 0)
        row.addStretch(1)
        self._row = row
        self._text = ""
        self.actions = None          # _HoverButtons：编辑 / 回退 / 分叉 / 存成命令，悬停才出现
        self._cmd_toggle = None      # 斜杠命令：「展开看发出去的全文」
        self._cmd_full = None

    def set_actions(self, widget, buttons):
        """操作按钮放在气泡右边同一行、贴底（不另占一行），鼠标移到这条消息上才出现。"""
        self._row.insertWidget(1, widget, 0, Qt.AlignBottom)
        self.actions = _HoverButtons(buttons)
        self.actions.set_hovered(self.underMouse())

    def enterEvent(self, event):
        if self.actions is not None:
            self.actions.set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self.actions is not None:
            self.actions.set_hovered(False)
        super().leaveEvent(event)

    def append(self, text):
        self._text += text
        self.set_text(self._text)

    def set_text(self, text):
        """用户原文：开头的引用拆成引用块，其余是正文（@文件 靛蓝加粗）。"""
        from .quotes import split_leading_quotes
        self._text = text or ""
        quotes, rest = split_leading_quotes(self._text)
        self._set_quotes(quotes)
        self.body.setVisible(bool(rest.strip()) or not quotes)
        self.set_html(_user_html(rest))

    def set_command(self, label: str, full_text: str):
        """自定义斜杠命令（设计稿「输入框 · 斜杠命令」②）：气泡里只放「/review src/tools.py」这个
        小标签，下面「展开看发出去的全文」——模型收到的是全文。"""
        name, _sep, args = (label or "").partition(" ")
        html = (f'<span style="color:{_P["indigo"]}; font-family:{MONO_CSS}; font-weight:600;">'
                f'{_esc(name)}</span>')
        if args:
            html += f' <span style="color:{_P["text_sec"]};">{_esc(args)}</span>'
        self._text = label or ""
        self._set_quotes([])
        self.body.setVisible(True)
        self.set_html(html)
        if self._cmd_toggle is None:
            box = self.bubble.layout()
            self._cmd_toggle = QLabel()
            self._cmd_toggle.setObjectName("userCmdToggle")
            self._cmd_toggle.setTextFormat(Qt.RichText)
            self._cmd_toggle.setCursor(Qt.PointingHandCursor)
            self._cmd_toggle.linkActivated.connect(lambda _href: self._toggle_command_text())
            box.addWidget(self._cmd_toggle)
            self._cmd_full = QLabel()
            self._cmd_full.setObjectName("userCmdFull")
            self._cmd_full.setWordWrap(True)
            self._cmd_full.setTextFormat(Qt.PlainText)
            self._cmd_full.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self._cmd_full.setStyleSheet(
                f"QLabel#userCmdFull {{ color: {_P['text']}; background: {_P['card_bg']};"
                f" border: 1px solid {_P['chip_border']}; border-radius: 8px; padding: 8px 10px;"
                f" margin-top: 4px; font-family: {MONO_CSS}; font-size: 12px; }}")
            box.addWidget(self._cmd_full)
        self._cmd_full.setText(full_text or "")
        self._cmd_full.setVisible(False)
        self._sync_command_toggle()

    def _toggle_command_text(self):
        if self._cmd_full is not None:
            self._cmd_full.setVisible(not self._cmd_full.isVisible())
            self._sync_command_toggle()

    def _sync_command_toggle(self):
        shown = self._cmd_full is not None and not self._cmd_full.isHidden()
        word = "收起发出去的全文" if shown else "展开看发出去的全文"
        self._cmd_toggle.setText(
            f'<a href="#toggle" style="color:{_P["text_sec"]}; text-decoration:none; font-size:12px;">'
            f'{"▾" if shown else "▸"} {word}</a>')

    def command_full_text(self) -> str:
        return self._cmd_full.text() if self._cmd_full is not None else ""

    def quotes(self) -> list:
        return list(self._quotes)

    def _set_quotes(self, quotes):
        if quotes == self._quotes:
            return
        from .quotes import QuoteBlock
        while self._quotes_box.count():
            w = self._quotes_box.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._quotes = list(quotes)
        font = ui_font(13)
        for q in quotes:
            self._quotes_box.addWidget(QuoteBlock(q, bar=_P["quote_bar"], color=_P["quote_text"],
                                                  font=font))
        # 引用和下面的正文之间空一点（只有引用时不留）
        self._quotes_box.setContentsMargins(0, 0, 0, 6 if quotes else 0)

    def set_html(self, html):
        # 发送时文本末尾带着换行（旧分隔约定）：去掉，不然用户消息下面空出两行
        html = re.sub(r"^(?:\s*<br\s*/?>)+|(?:<br\s*/?>\s*)+$", "", (html or "").strip())
        self.body.setText(
            f'<p style="margin:0; line-height:{round(self._LINE_HEIGHT * 100)}%;">{html}</p>')


def _user_html(text: str) -> str:
    """用户正文 → 气泡里的富文本：@文件引用靛蓝加粗，其余转义，换行变 <br>。"""
    parts, pos = [], 0
    for m in re.finditer(r'(?<!\S)@[^\s@]+', text or ""):
        if m.start() > pos:
            parts.append(_esc(text[pos:m.start()]))
        parts.append(f'<b style="color:{_P["indigo"]};">{_esc(m.group(0))}</b>')
        pos = m.end()
    parts.append(_esc((text or "")[pos:]))
    return "".join(parts).replace("\n", "<br>")


# 流式时按空行拆段落（见 AssistantTurn.append_body）；拆开的段落之间留的空白约等于原来的一个空行
_PARA_SPLIT = re.compile(r"\n[ \t]*\n+")
_STREAM_PARA_GAP = 14


class _Block(QWidget):
    """块外面的一层：带上方间距。收起过程时整块藏起来，间距一起走，不留空洞。"""
    def __init__(self, inner: QWidget, top_gap: int):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, top_gap, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(inner)
        self.inner = inner


class AssistantTurn(QWidget):
    """AI 的一段回复：顶上一行模型 / 模式 / 用时，下面依次是思考、正文、工具卡、步骤分段……
    流式期间各 show_message tag 往这里追加 / 更新块。"""

    file_link_clicked = Signal(str)   # 点了正文里的文件链接（href 原样转给宿主）

    def __init__(self, model_name="", parent=None, *, mode="", live=False, round_=None):
        super().__init__(parent)
        self._v = QVBoxLayout(self)
        self._v.setContentsMargins(0, 0, 0, 0)
        self._v.setSpacing(0)
        self._round = round_
        self._live = live
        self.meta = None
        if model_name or mode or live:
            self.meta = MetaLine(model_name, mode, live)
            self._v.addWidget(self.meta)
        # 当前流式状态
        self._cur_body = None          # 正在流式的正文 BodyText（累加纯文本）
        self._cur_body_text = ""
        self._stream_parts = []        # 流式时第二段起的段落各占一个 BodyText（见 append_body）
        self._stream_paras = 0         # 上一次更新时有几段：在它之前的段落不会再变
        self._cur_think = None         # 当前 ThinkingChip（流式累加）
        self._cur_think_text = ""
        self._cur_tool = None          # 当前工具行（还在接收输出）
        self._cur_group = None         # 正在收工具行的组（来了别的块就结束）
        self._waiting = None           # WaitingIndicator
        self._process = []             # 可收起的过程块（思考、工具、步骤分段）
        self._steps = {}               # 步号 → StepHeader
        self._summary = None
        self.actions = None            # _HoverButtons：复制 / 重新生成（不是最新一条时悬停才出现）

    def enterEvent(self, event):
        if self.actions is not None:
            self.actions.set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self.actions is not None:
            self.actions.set_hovered(False)
        super().leaveEvent(event)

    def _add(self, w, top_gap=14, node=None, process=False, **info):
        if not isinstance(w, _ToolGroup):
            self._close_group()          # 来了别的块：这一组工具调用结束
        if w.objectName() != "msgActions":
            self._drop_dangling_actions()
        if self._v.count() == 0:
            top_gap = 0
        blk = _Block(w, top_gap)
        self._v.addWidget(blk)
        if node and self._round is not None:
            self._round.add_node(w, node, **info)
        if process:
            self._process.append(blk)
        return w

    def _drop_dangling_actions(self):
        """上一段回复后面又来了别的块（工具调用、思考、提示……）：它只是过渡回复，不是最终
        回答，底下那排复制 / 重新生成拿掉。

        这排按钮不是最新一条时平时藏着、但照样占着位置（免得悬停显示时内容往下跳），
        挂在过渡回复底下就成了一块看不见的空白——中间回复和工具行之间空出一大截（用户实测）。
        实时（中间轮也走 render_final_markdown）和重绘历史都会给每段文字挂按钮，在这里统一收。"""
        if self._v.count() == 0:
            return
        last = self._v.itemAt(self._v.count() - 1).widget()
        if not (isinstance(last, _Block) and last.inner.objectName() == "msgActions"):
            return
        self._v.removeWidget(last)
        last.setParent(None)
        last.deleteLater()
        self.actions = None

    # —— 块级操作 ——
    def _close_group(self):
        if self._cur_group is not None:
            self._cur_group.finish()
            self._cur_group = None

    def end_body(self):
        self._cur_body = None
        self._cur_body_text = ""
        self._stream_parts = []        # 被工具调用等打断的过渡回复：分段留着照样能看
        self._stream_paras = 0

    def _drop_stream_parts(self):
        """流式时拆出来的段落块拿掉：正文合回第一块，换成渲染好的 markdown。"""
        for part in self._stream_parts:
            blk = part.parentWidget()
            if blk is not None and not _deleted(blk):
                self._v.removeWidget(blk)
                blk.setParent(None)
                blk.deleteLater()
        self._stream_parts = []
        self._stream_paras = 0

    def _merge_stream_parts(self):
        """回复没走 finalize 就结束了（停止 / 报错 / Claude Code 模式从不 finalize）：拆开的段落
        合回第一块。不合的话收起过程时只认最后一块是回答，前几段被当成过渡回复收进「展开过程」，
        回答节点也画在最后一段上。"""
        if self._cur_body is None or not self._stream_parts:
            return
        shown = self._cur_body_text.strip("\r\n")
        html = "<br><br>".join(_esc(p).replace("\n", "<br>") for p in _PARA_SPLIT.split(shown))
        self._drop_stream_parts()
        self._cur_body.setText(html)

    def end_tool(self):
        self.stop_tool_clock()
        self._cur_tool = None

    def stop_tool_clock(self):
        if self._cur_tool is not None:
            self._cur_tool.stop_clock()

    def _new_body(self):
        """新起一个正文块，并把里面的文件链接转发给宿主。"""
        body = self._add(BodyText(""), top_gap=12)
        body.link_clicked.connect(self.file_link_clicked)
        return body

    def append_body(self, text):
        self.clear_waiting()
        self._close_think()
        self.end_tool()
        if self._cur_body is None:
            self._cur_body = self._new_body()
        self._cur_body_text += text
        # 首尾的换行不画：模型常写「我来查一下：\n\n」再调工具，两个换行变成两行 <br>，
        # 这段过渡回复和下面那行工具之间平白空出两行（中间的换行照常保留）
        shown = self._cur_body_text.strip("\r\n")
        # 按段落拆开，每段一个 BodyText，只改最后一段（和刚写完的那段）。以前整段回复塞进一个
        # QLabel，每来几个字就把全文重新排版好几遍：九千字时每段要 140ms，越写越卡（实测）。
        # 回复结束（finalize_markdown）再合回一个渲染好的 markdown 块
        paras = _PARA_SPLIT.split(shown)
        labels = [self._cur_body] + self._stream_parts
        while len(labels) < len(paras):
            part = self._add(BodyText(""), top_gap=_STREAM_PARA_GAP)
            part.link_clicked.connect(self.file_link_clicked)
            self._stream_parts.append(part)
            labels.append(part)
        # 从上一次的最后一段改起：文字只会往后追加，在它之前的段落不会再变。一次来好几段时
        # （Claude Code 模式整块送来、一个片段跨两段）中间的段落也要填上——以前只改最后两段，
        # 第一段一直是空的
        start = max(0, min(self._stream_paras, len(paras)) - 1)
        for label, para in zip(labels[start:len(paras)], paras[start:]):
            html = _esc(para).replace("\n", "<br>")
            if label.text() != html:
                label.setText(html)
        self._stream_paras = len(paras)

    def finalize_markdown(self, html, md=None):
        """流式结束:把当前正文替换成渲染好的 markdown 富文本（md 是源文，右键「复制为 Markdown」用）。"""
        self._close_think()
        if self._cur_body is None:
            self._cur_body = self._new_body()
        self._drop_stream_parts()
        self._cur_body.setText(html)
        if md:
            self._cur_body.setProperty("lx_markdown", md)
        self.end_body()

    def think_start(self):
        self.clear_waiting()
        self.end_body()
        self._close_think()
        self.stop_tool_clock()   # Claude Code 模式工具结果之后不发 reset_ai_reply：又开始思考，工具就跑完了
        self._cur_think_text = ""
        self._cur_think = self._add(ThinkingChip(0, ""), top_gap=12, node="dot", process=True, dy=13)
        self._cur_think.set_live(True)

    def think_append(self, text):
        if self._cur_think is None:
            self.think_start()
        self._cur_think_text += text
        self._cur_think.update_content(self._cur_think_text)

    def think_collapse(self):
        self._close_think()

    def _close_think(self):
        if self._cur_think is not None:
            self._cur_think.set_live(False)
            self._cur_think.update_content(self._cur_think_text)
        self._cur_think = None

    def tool_call(self, name, code_text="", icon_svg=None, icon_color=None):
        self.clear_waiting()
        self.end_body()
        self._close_think()
        self.end_tool()        # 上一张卡（Claude Code 模式不发 reset_ai_reply）不再走秒
        # 步骤类工具用橙星，其余按工具种类取图标
        if icon_svg is None and any(k in name for k in ("步骤", "step")):
            icon_svg, icon_color = SVG_STAR, _P["orange"]
        row = ToolCallCard(name, code_text, icon_svg, icon_color)
        if self._live:
            row.start_clock()
        if row.stands_alone():
            # 改文件单独一行，不进组：改了什么要一眼看得到
            self._cur_tool = self._add(row, top_gap=6, node="tool", process=True, dy=row.header_center)
            return self._cur_tool
        if self._cur_group is None:
            group = _ToolGroup(live=self._live)
            self._add(group, top_gap=6, node="tool", process=True, dy=group.header_center)
            self._cur_group = group
        self._cur_group.add_row(row)
        self._cur_tool = row
        return row

    def tool_stat(self, text):
        """改文件的增删行数（tool_stat）：进当前工具行。"""
        if self._cur_tool is not None:
            self._cur_tool.set_stats(text)

    def tool_detail(self, text):
        """工具参数到位：填进当前工具卡；没有当前卡则退化成一条提示。"""
        if self._cur_tool is not None:
            self._cur_tool.set_body(text)
        else:
            self.notice(text)

    def tool_output(self, text):
        """工具输出：进当前工具卡；工具已结束（或根本没有）时是程序提示。"""
        if self._cur_tool is not None:
            self._cur_tool.append_output(text)
        elif (text or "").strip():
            self.notice(text.strip())

    def tool_image(self, path):
        """工具这次看的图（截图、读图）：进当前工具行；没有当前行就不画（不凭空冒一张图）。"""
        if self._cur_tool is not None and path:
            self._cur_tool.add_image(path)

    def hook_row(self, view: dict):
        """钩子跑了一次：改完文件后 / 执行命令前的挂在当前工具行下面，其余（完成前检查……）单独一行。"""
        self.clear_waiting()
        if view.get("event") in _HOOK_ON_TOOL and self._cur_tool is not None:
            return self._cur_tool.add_hook_row(view)
        self.end_body()
        return self._add(HookRow(view), top_gap=8, node="dot", process=True,
                         color="bad" if view.get("failed") else "muted2", dy=13)

    def tool_files(self, text):
        """命令改动的文件（每行一个路径）：进当前工具卡；返回那张卡，没有当前卡返回 None。"""
        if self._cur_tool is None:
            return None
        self._cur_tool.set_changed_files([ln.strip() for ln in (text or "").splitlines()])
        return self._cur_tool

    def notice(self, text):
        self.clear_waiting()
        self.end_body()
        tone = _notice_tone(text)
        self._add(Notice(strip_leading_emoji(text.strip())), top_gap=10, node="dot", color=tone, dy=15)

    # 兼容旧名：一段独立的说明文字
    result_block = notice

    def recovery_note(self, text):
        """继续任务 / 中断恢复的说明：一行小字，细节收进「详情」。

        实时继续时先到一行「继续任务 · 使用模型…」，紧接着是恢复检查的说明（第一行又是
        「继续任务」）：并进上一条，标题不重复，细节接在后面。"""
        self.clear_waiting()
        self.end_body()
        title, details = _split_recovery_text(text)
        if not title:
            return None
        last = self._v.itemAt(self._v.count() - 1).widget() if self._v.count() else None
        prev = last.inner if isinstance(last, _Block) and isinstance(last.inner, RecoveryNote) else None
        if prev is not None:
            if not prev.title.text().startswith(title):
                details = [title] + details
            prev.add_details(details)
            return prev
        return self._add(RecoveryNote(title, details), top_gap=10, node="dot", color="muted3", dy=8)

    def step(self, n, title, status="in_progress"):
        """插入（或更新）一个计划步骤分段。"""
        self.end_body()
        self._close_think()
        hdr = self._steps.get(n)
        if hdr is not None and hdr.isVisibleTo(self):
            hdr.set_status(status)
            return hdr
        hdr = self._add(StepHeader(n, title, status), top_gap=14, node="step", process=True, dy=13)
        self._steps[n] = hdr
        return hdr

    # 兼容旧名
    def step_header(self, n, title):
        return self.step(n, title)

    def update_steps(self, statuses: dict):
        for n, hdr in self._steps.items():
            st = statuses.get(n)
            if st and st != hdr.status:
                hdr.set_status(st)

    def show_waiting(self, text: str = ""):
        self.clear_waiting()
        self._waiting = self._add(WaitingIndicator(0, text=text), top_gap=14)

    def update_waiting(self, text: str):
        if self._waiting is not None:
            self._waiting.set_phase(text)

    def clear_waiting(self):
        if self._waiting is not None:
            blk = self._waiting.parentWidget()
            target = blk if isinstance(blk, _Block) else self._waiting
            target.setParent(None)
            target.deleteLater()
            self._waiting = None

    def finish(self):
        """这一轮结束：用时定格，还开着的思考 / 工具 / 等待都收尾；没定稿的正文分段合回一块。"""
        if self.meta is not None:
            self.meta.finish()
        self._merge_stream_parts()
        self._close_think()
        self.clear_waiting()
        self.end_tool()

    def _answer_blocks(self, blocks):
        """最后一段回复（最终回答）和它下面那排复制 / 重新生成按钮。"""
        bodies = [i for i, b in enumerate(blocks) if isinstance(b.inner, BodyText)]
        if not bodies:
            return []
        i = bodies[-1]
        answer = [blocks[i]]
        if i + 1 < len(blocks) and blocks[i + 1].inner.objectName() == "msgActions":
            answer.append(blocks[i + 1])
        return answer

    def collapse_process(self, *, need_answer=False):
        """把思考、工具、步骤分段和中间的过渡回复收成一行摘要，只露最后一段回复（最终回答）；
        提示和结果卡照常显示。

        need_answer：最后一块是回答才收——运行结束时用；停在工具上或报了错的那一轮先不收，
        要看得到停在了哪。"""
        if self._summary is not None:
            return
        layout = [self._v.itemAt(i).widget() for i in range(self._v.count())]
        layout = [b for b in layout if isinstance(b, _Block) and not _deleted(b)]
        answer = self._answer_blocks(layout)
        if need_answer and (not layout or layout[-1] not in answer):
            return
        process = [b for b in self._process if not _deleted(b)]
        tools = sum(len(b.inner.rows) if isinstance(b.inner, _ToolGroup) else
                    int(isinstance(b.inner, ToolCallCard)) for b in process)
        thinks = sum(isinstance(b.inner, ThinkingChip) for b in process)
        if not tools and not thinks:
            return
        between = [b for b in layout if b not in answer and b not in process
                   and (isinstance(b.inner, BodyText) or b.inner.objectName() == "msgActions")]
        blocks = sorted(process + between, key=self._v.indexOf)
        parts = []
        if tools:
            parts.append(f"调用了 {tools} 次工具")
        if thinks:
            parts.append(f"思考 {thinks} 次")

        def show(open_):
            for b in blocks:
                b.setVisible(open_)

        summary = _ProcessSummary("，".join(parts), show)
        idx = self._v.indexOf(blocks[0])
        blk = _Block(summary, 0 if idx == 0 else 10)
        self._v.insertWidget(idx, blk)
        if self._round is not None:
            self._round.add_node(summary, "dot", color="muted2",
                                 dy=lambda w: w.height() // 2)
        self._summary = summary
        show(False)
