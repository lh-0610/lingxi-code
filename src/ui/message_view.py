"""消息流：真 Qt 控件拼成的对话时间线（设计稿 A5「一线加任务面板」）。

每一轮（用户的一句话，加上这一轮里 AI 的回复、思考、工具调用、计划步骤和结果卡）
装在一个 _Round 里。_Round 左边留出 38px 的线槽，一条主题色竖线把这一轮串起来，
线上的节点标出：用户消息（空心圆）、思考与程序提示（小圆点）、工具调用（带点的圆环）、
计划步骤（带编号的圆）和结果卡（实心圆加勾 / 叉 / 感叹号）。

节点由各块登记，绘制时按块的当前位置现算：展开 / 收起、流式追加都不用另外维护坐标。
开新一轮时，上一轮的思考、工具和步骤收成一行"调用了 N 次工具　展开过程"，正文和结果卡保留。

配色全部取当前主题的 mv_* token（_P）；已经画出来的块不会自己变色，切主题后由 ChatUI 重绘。
"""
from contextlib import contextmanager
import re

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QIcon, QPixmap, QTextCursor,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .theme import color as theme_color

# ══════════════════════════════════════
# 消息流的各个部件（2026-12-14 起拆开）：mv_base 底层（配色 / 图标 / 基础控件 / 布局同步）、
# mv_tool_cards 工具调用与钩子行、mv_turns 一轮对话（用户 / 助手 / 思考 / 步骤）。
# 这里原样转出它们的名字：`from .message_view import X` 照常可用。
# **替换（monkeypatch）要替换到定义它的那个模块**（如 mv_base._render_icon）。
# ══════════════════════════════════════
from .mv_base import (  # noqa: F401  转出给外部 / 测试用
    _ViewRoot, _ThemePalette, _P, _SANS, _MONO, GUTTER, _ANSWER_DY, _CX, COLUMN_MAX, COLUMN_SIDE,
    mv_qss, _ICON_CACHE_MAX, _icon, _render_icon, _set_prop, _set_style_prop, _icon_label, _svg,
    SVG_CLIPBOARD, SVG_STAR, SVG_COPY, SVG_REFRESH, SVG_UNDO, SVG_FORK, SVG_TERMINAL, SVG_FILE,
    SVG_PEN, SVG_BOOKMARK, SVG_SEARCH, SVG_TOOL, SVG_CHEVRON_RIGHT, SVG_CHEVRON_DOWN,
    SVG_CHEVRON_UP, SVG_QUESTION, SVG_ANCHOR, SVG_GLOBE, _TOOL_ICONS, _tool_icon, _esc, _fmt_secs,
    _one_line, highlight_json, _ElidedLabel, _FitLabel, _FlatButton, _RESULT_TONE, _draw_node,
    _HfwCachedLabel, BodyText, link_tip, MetaLine, _hold_scroll, _settle_layout,
    _invalidate_sublayouts, _label_plain_text, _deleted,
)
from .mv_tool_cards import (  # noqa: F401  转出给外部 / 测试用
    _EDIT_TOOLS, _TOOL_VERBS, _KIND_OF, _tool_kind, _SCRIPT_LANGS, _script_language,
    _ScriptHighlighter, _tool_verb, _EXIT_RE, _FAIL_RE, _tool_outcome, _RowHead, _THUMB_W,
    _THUMB_H, _render_thumb, _Thumb, ToolCallCard, _HOOK_HEADS, _HOOK_ON_TOOL, _HOOK_BLOCKS_TOOL,
    hook_row_view, _HookHead, HookRow, _GroupHead, _ToolGroup,
)
from .mv_turns import (  # noqa: F401  转出给外部 / 测试用
    _Round, ThinkingChip, Notice, _notice_tone, StepHeader, _WAITING_LABEL, QUEUE_HINT_AFTER_S,
    QUEUE_HINT, waiting_phase, WaitingIndicator, _ProcessSummary, RecoveryNote,
    _split_recovery_text, _HoverButtons, UserTurn, _user_html, _PARA_SPLIT, _STREAM_PARA_GAP,
    _Block, AssistantTurn,
)


def _reveal(widget):
    """搜索命中在收起的地方时，把挡着它的那几层依次打开。"""
    w = widget.parentWidget()
    while w is not None and not isinstance(w, MessageView):
        if isinstance(w, ThinkingChip) and not w._open:
            w._toggle()
        elif isinstance(w, ToolCallCard) and not w.is_open():
            w.toggle()
        elif isinstance(w, _ToolGroup) and not w.is_open():
            w.toggle()
        elif isinstance(w, AssistantTurn) and w._summary is not None and not w._summary._open:
            w._summary._toggle()
        w = w.parentWidget()


class _Content(QWidget):
    """消息列表。尺寸由 MessageView.fit_content 定，sizeHint 直接报当前尺寸：默认实现会按
    「建议宽度」把整列排版高度再算一遍，滚动区每次缩放都要问它——布局只缓存一个宽度的高度，
    两个宽度来回算互相冲掉，长对话每次缩放白算几毫秒到几十毫秒。"""
    def sizeHint(self):
        return self.size()


class MessageView(_ViewRoot, QScrollArea):
    """消息流容器:QScrollArea + 纵向的轮次列表。对外 handle(text, tag) 镜像 show_message 协议,
    finalize_markdown(html) 对应 render_final_markdown,clear()/redraw 复位。"""

    image_clicked = Signal(QPixmap)   # 点击聊天区图片 → 宿主弹放大遮罩(传全分辨率原图)
    file_clicked = Signal(str)        # 点了命令卡上改动的文件 → 宿主在文件面板里打开
    file_link_clicked = Signal(str)   # 点了回复正文里的文件链接（href 原样转给宿主解析）
    # 用户气泡上的时间轴操作：参数是该用户消息在 chat_history 里的绝对下标
    user_edit_requested = Signal(int)     # 编辑这条消息并重发
    user_rewind_requested = Signal(int)   # 回退到这条之前（丢弃它及之后）
    user_fork_requested = Signal(int)     # 从这条之前分叉出新对话
    user_save_command_requested = Signal(int)   # 把这条消息存成斜杠命令
    quote_requested = Signal(str)         # 选中文字后点了浮条上的「引用」

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("messageView")
        self.setProperty("mvRoot", "true")      # mv_qss 的作用范围（objectName 会被宿主改掉）
        # 列表的宽高自己定（_fit_content），不用 widgetResizable：滚动区自己定高时按【视口宽度】
        # 算排版高度，可列表限了宽、比视口窄——算出来的高度差十几像素（下一轮再补，贴底时跳一下），
        # 而且每次都按两个宽度各排一遍，布局只缓存一个宽度的结果，互相冲掉，长对话一次十几毫秒
        self.setWidgetResizable(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._content = _Content()
        self._content.setObjectName("mvContent")
        self.apply_theme()
        self._col = QVBoxLayout(self._content)
        # 消息栏最多 COLUMN_MAX 宽、居中，窄时两侧留 COLUMN_SIDE：列表本身限宽，由滚动区居中摆放，
        # 不再按视口宽度改左右边距。侧栏开关、拖窗口时只要栏宽没变（窗口比栏宽就不变），
        # 列表只是平移、不用重排——原来改边距每次都把整列重排一遍，长对话一次几十毫秒
        self._col.setContentsMargins(COLUMN_SIDE, 28, COLUMN_SIDE, 28)
        self._col.setSpacing(0)
        self._col.addStretch(1)
        self.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.setWidget(self._content)
        self._content.installEventFilter(self)      # 内容变了（LayoutRequest）→ 重定高度
        self.viewport().installEventFilter(self)    # 滚动条出现 / 消失，视口变窄 → 重定宽度
        self._cur_user = None
        self._cur_assistant = None
        self._cur_round = None
        self._latest_actions = None     # 最新一条回答的复制 / 重新生成（常显）
        # 重绘历史时为 True：回复不是"正在进行"的，不起秒表、不标模式
        self.replaying = False
        # ChatUI 提供：当前会话的模式等（{"mode": "执行模式"}），新回复的那行小字用
        self.meta_provider = None
        # 贴底跟随：停在底部时，内容变高（流式追加、换行排版、结果卡）就跟着滚到新的底部。
        # 跟着滚动范围走，不靠追加后定时滚一次——标签和卡片的高度要再排几轮版才定下来，
        # 定时滚动会停在半路，之后"在不在底部"的判断也就一直是否，再也跟不上。
        self._follow = True
        sb = self.verticalScrollBar()
        sb.valueChanged.connect(self._on_scroll_value)
        sb.rangeChanged.connect(self._on_scroll_range)
        # 选中文字浮出「引用 · 复制」（设计稿「消息区：引用」①；由 context_menus 的过滤器叫出来）
        from . import context_menus
        from .quotes import SelectionBar
        self.selection_bar = SelectionBar(self)
        self.selection_bar.apply_theme(theme_color)
        self.selection_bar.quote_requested.connect(self.quote_requested)
        sb.valueChanged.connect(lambda _v: self.selection_bar.dismiss())
        context_menus.register_selection_bar(self.selection_bar)

    def _on_scroll_value(self, value):
        """滚动位置变了：停在底部附近就继续跟随，往上翻了就不跟。"""
        self._follow = value >= self.verticalScrollBar().maximum() - 40

    def _on_scroll_range(self, _lo, hi):
        if self._follow:
            self.verticalScrollBar().setValue(hi)

    def scroll_to_end(self):
        """滚到底并恢复贴底跟随（发消息、打开会话、点"回到底部"）。"""
        self._follow = True
        sb = self.verticalScrollBar()
        sb.setValue(sb.maximum())

    def hold_position(self):
        """用户点了展开 / 收起：停在原处，不因为内容变高被拽到底部。"""
        self._follow = False

    # —— 从任务面板定位到某一步 ——
    def scroll_to_step(self, n: int, title: str = "") -> bool:
        """滚到第 n 步的步骤分段（同一步出现过多次取最近的那次；步骤名对得上的优先），
        所在的那一轮收起了就先展开，落点短暂高亮。消息流里没有这一步的分段时返回 False。"""
        headers = [h for h in self._content.findChildren(StepHeader) if h.n == n and self._alive(h)]
        if title:
            headers = [h for h in headers if h.title == title] or headers
        if not headers:
            return False
        header = headers[-1]
        _reveal(header)
        self.hold_position()
        header.flash()
        # 展开后的高度要等布局排完才准，下一轮事件循环再滚
        QTimer.singleShot(0, self, lambda: self._scroll_to_widget(header))
        return True

    def _scroll_to_widget(self, w, margin: int = 24):
        if _deleted(w):
            return
        y = w.mapTo(self._content, QPoint(0, 0)).y()
        self.verticalScrollBar().setValue(max(0, y - margin))

    # —— 对话内搜索（Ctrl+F）——
    def find_text(self, text, backward=False):
        """在消息流里找文字（不分大小写）：选中下一处（或上一处）并滚过去，到头绕回。

        搜的是能选中的文字：用户消息、回复正文、程序提示、思考内容、工具参数，加上用户气泡里的
        引用块（ClampText 自己画字，不是 QLabel）和命令交进去的脚本（脚本框，QPlainTextEdit）。
        按在消息流里出现的先后排。
        命中在收起的过程 / 卡片 / 思考块里时先把它展开；在引用块收起的那几行里时，那一段临时
        展开到全文（跳到别处或关掉搜索收回）。返回 (第几处, 共几处)，没找到是 (0, 0)。"""
        from .quotes import ClampText
        needle = (text or "").strip().lower()
        hits = []
        if needle:
            # 工具参数要展开才生成（见 ToolCallCard）：参数里有要找的字、还没生成的先补建出来
            # 收着的思考块不往标签里填字（见 ThinkingChip）：内容里有要找的字就先填出来
            for chip in self._content.findChildren(ThinkingChip):
                if self._alive(chip) and needle in chip.text().lower():
                    chip.ensure_filled()
            for row in self._content.findChildren(ToolCallCard):
                if not self._alive(row):
                    continue
                if row._body is None and (
                        (row._args_needed and needle in row._detail.lower())
                        or needle in row.script_text().lower()):
                    row.ensure_body()
            # 一次遍历同时收 QLabel 和引用块：findChildren 是先序深度优先，顺序就是显示的先后
            alive_check = bool([g for g in getattr(self, "_gone", []) if not _deleted(g)])
            for lbl in self._content.findChildren(QWidget):
                if alive_check and not self._alive(lbl):
                    continue
                if isinstance(lbl, ClampText):
                    plain = lbl.text().lower()
                elif isinstance(lbl, QPlainTextEdit) and lbl.objectName() == "toolScript":
                    plain = lbl.toPlainText().lower()
                elif isinstance(lbl, QLabel) and lbl.textInteractionFlags() & Qt.TextSelectableByMouse:
                    plain = _label_plain_text(lbl).lower()
                else:
                    continue
                start = plain.find(needle)
                while start >= 0:
                    hits.append((lbl, start, len(plain)))
                    start = plain.find(needle, start + len(needle))
        self._clear_find_selection()
        if not hits:
            self._find_state = (needle, -1)
            return 0, 0
        last_needle, idx = getattr(self, "_find_state", ("", -1))
        if last_needle != needle:
            idx = len(hits) if backward else -1
        idx = (idx + (-1 if backward else 1)) % len(hits)
        self._find_state = (needle, idx)
        lbl, pos, total = hits[idx]
        _reveal(lbl)
        if isinstance(lbl, ClampText):
            was = lbl.is_expanded()
            lbl.show_hit(pos, len(needle))
            if lbl.is_expanded() != was:
                _settle_layout(lbl)   # 变高了：当场排版，别让下面的消息先叠一帧
        elif isinstance(lbl, QPlainTextEdit):
            # 脚本框自己会滚（长脚本只露 16 行）：选中后让框把命中滚进来
            cur = lbl.textCursor()
            cur.setPosition(pos)
            cur.setPosition(pos + len(needle), QTextCursor.KeepAnchor)
            lbl.setTextCursor(cur)
            lbl.ensureCursorVisible()
        else:
            lbl.setSelection(pos, len(needle))
        self._find_label = lbl
        self.hold_position()
        # 展开后的新高度要等布局排完才准，下一轮事件循环再滚
        QTimer.singleShot(0, self, lambda: self._scroll_to_hit(lbl, pos, total))
        return idx + 1, len(hits)

    def _alive(self, w) -> bool:
        """不在刚清掉、还没删完的旧会话里（见 clear）。"""
        gone = [g for g in getattr(self, "_gone", []) if not _deleted(g)]
        self._gone = gone
        return not any(g is w or g.isAncestorOf(w) for g in gone)

    def clear_find(self):
        self._clear_find_selection()
        self._find_state = ("", -1)

    def _clear_find_selection(self):
        from .quotes import ClampText
        lbl = getattr(self, "_find_label", None)
        self._find_label = None
        if lbl is not None and not _deleted(lbl):
            if isinstance(lbl, ClampText):
                was = lbl.is_expanded()
                lbl.clear_hit()
                if was:
                    _settle_layout(lbl)   # 收回三行
            elif isinstance(lbl, QPlainTextEdit):
                cur = lbl.textCursor()
                cur.clearSelection()
                lbl.setTextCursor(cur)
            else:
                lbl.setSelection(0, 0)

    def _scroll_to_hit(self, lbl, pos, total):
        """命中大致在标签里的哪一段就滚到哪：长回复里，滚到标签顶上会看不见命中。"""
        if _deleted(lbl):
            return
        y = lbl.mapTo(self._content, QPoint(0, 0)).y()
        if isinstance(lbl, QPlainTextEdit):
            # 框里已经滚到命中处：按命中在框里的位置算，不按全文比例
            y += lbl.cursorRect().center().y()
        else:
            y += int(lbl.height() * (pos / max(1, total)))
        sb = self.verticalScrollBar()
        sb.setValue(max(0, y - self.viewport().height() // 3))

    def apply_theme(self, extra_qss=""):
        """背景跟当前主题走。extra_qss 是宿主补充的滚动条等样式——setStyleSheet 会整体替换，
        所以必须和背景一起设，分开设的话后设的会把背景冲掉（深色下聊天区一直是白底就是这个原因）。
        已经画出来的消息块不会自己变色，切主题后由 ChatUI 重绘消息流。"""
        self.setStyleSheet(mv_qss() + extra_qss)
        bar = getattr(self, "selection_bar", None)
        if bar is not None:
            bar.apply_theme(theme_color)

    # 宽度变化：视口一变就当场 fit_content（下面的过滤器，滚动区缩放时视口的 Resize 同步送到），
    # 不改边距——原来先排版后改边距，中间那一帧内容按旧边距铺开：侧栏收起时整列铺到右边、
    # 打开时被挤成窄条（用户实测「闪一下」）
    def eventFilter(self, obj, event):
        t = event.type()
        if (obj is self._content and t == QEvent.LayoutRequest) or (
                obj is self.viewport() and t == QEvent.Resize):
            self.fit_content()
        return super().eventFilter(obj, event)

    def fit_content(self):
        """消息列表定宽定高：宽 = 视口宽，最多 COLUMN_MAX + 两侧留白（居中靠滚动区摆）；
        高 = 按这个宽度排版要的高度，至少铺满视口。当场改，不等下一轮事件——中间那帧
        尺寸不对就会闪：下面的回答被挤扁，或贴底时整片跳一下。"""
        vp = self.viewport()
        if vp.width() <= 0:
            return
        lay = self._col
        width = max(min(vp.width(), COLUMN_MAX + 2 * COLUMN_SIDE), lay.totalMinimumSize().width())
        h = (lay.totalHeightForWidth(width) if lay.hasHeightForWidth()
             else lay.totalSizeHint().height())
        h = max(h, vp.height())
        content = self._content
        if content.width() != width or content.height() != h:
            content.resize(width, h)

    def clear(self):
        # 藏起来再延后删：立即从显示上消失，删本身挪到下一轮事件循环（那时新会话已经画出来了）。
        # 以前先 setParent(None) 摘下来——Qt 把每一轮临时变成顶层窗口，长会话切过去光这一步就
        # 140ms（实测，挪到另一个藏着的父控件下也一样慢）。删之前它们还挂在 _content 下面，
        # 按类型找子控件的地方（搜索、定位步骤）用 _alive 跳过
        self._gone = [g for g in getattr(self, "_gone", []) if not _deleted(g)]
        while self._col.count() > 1:   # 留最后的 stretch
            it = self._col.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
                self._gone.append(w)
        self._cur_user = None
        self._cur_assistant = None
        self._cur_round = None
        self._latest_actions = None

    @contextmanager
    def batch(self):
        """一口气画很多轮（重画历史）：期间新加的每一轮先藏着，结束时一起显示。

        直接往显示着的列表里加，每个子控件的「显示」都排进事件队列、各自触发一遍排版，
        长会话里几千个控件逐个走一趟（还要过全局事件过滤器）。藏着建、最后一次显示出来，
        子控件随父控件同步显示、整列只排一次版。期间只用 isVisibleTo 判断显隐（相对本轮），
        收起过程等逻辑不受影响。可嵌套，最外层结束时才显示。"""
        self._batch_depth = getattr(self, "_batch_depth", 0) + 1
        if self._batch_depth == 1:
            self._batched = []
        try:
            yield
        finally:
            self._batch_depth -= 1
            if self._batch_depth == 0:
                pending, self._batched = self._batched, []
                for w in pending:
                    if not _deleted(w):
                        w.show()

    def _add_turn(self, w, top_gap=26):
        if getattr(self, "_batch_depth", 0):
            w.hide()
            self._batched.append(w)
        if self._col.count() > 1 and top_gap and not isinstance(w, _Round):
            self._col.insertSpacing(self._col.count() - 1, top_gap)
        elif self._col.count() > 1 and top_gap:
            # 轮与轮之间：留白 + 一条很淡的分隔线（设计稿「消息流整理」⑥），线从线槽右边起，
            # 一眼看出是新的一问；第二轮的空心圆不再像断开的半截线
            at = self._col.count() - 1          # 在 stretch 前插入
            self._col.insertSpacing(at, top_gap - 10)
            sep = QFrame()
            sep.setObjectName("roundSep")
            sep.setFixedHeight(1)
            sep.setAttribute(Qt.WA_StyledBackground, True)
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(GUTTER, 0, 0, 0)
            hl.addWidget(sep)
            self._col.insertWidget(at + 1, holder)
            self._col.insertSpacing(at + 2, top_gap)
            # 线上方少空一点：上一段回复末尾那排按钮（只在悬停时出现）照样占着位置
        self._col.insertWidget(self._col.count() - 1, w)

    def _round(self):
        if self._cur_round is None:
            self._cur_round = _Round()
            self._add_turn(self._cur_round)
        return self._cur_round

    def _assistant(self):
        """当前这段回复；还没有（比如程序提示先到）就起一段不带模型名的。"""
        if self._cur_assistant is None:
            r = self._round()
            self._cur_assistant = AssistantTurn(round_=r)
            self._cur_assistant.file_link_clicked.connect(self.file_link_clicked)
            r.add(self._cur_assistant, top_gap=12)
            r.assistant_turns.append(self._cur_assistant)
        return self._cur_assistant

    def add_user_turn(self, text=""):
        if self._cur_round is not None:
            self._cur_round.collapse_process()   # 新的一轮开始：上一轮的过程收起来
        self._cur_round = _Round()
        self._add_turn(self._cur_round)
        self._cur_user = UserTurn()
        self._cur_round.add(self._cur_user)
        # 节点对着气泡里第一行（有引用时是引用的第一行；只有引用时正文是藏着的，锚在正文上就没了）
        self._cur_round.add_node(self._cur_user.bubble, "user",
                                 dy=lambda b: b.layout().contentsMargins().top() + 11)
        if text:
            self._cur_user.append(text)
        self._cur_assistant = None
        return self._cur_user

    def append_user_html(self, html):
        if self._cur_user is None:
            self.add_user_turn()
        self._cur_user.set_html(html)

    def notice(self, text):
        """消息区里一行程序说明（斜杠命令 /help、/compact 的结果这类），挂在当前这段回复下面；
        还没有回复就起一段不带模型名的（_assistant）。"""
        self._assistant().notice(text)

    def append_user_command(self, label, full_text):
        """自定义斜杠命令发出去的那条：气泡里是小标签 + 可展开的全文（实时发送和重画历史共用）。"""
        if self._cur_user is None:
            self.add_user_turn()
        self._cur_user.set_command(label, full_text)

    def append_user_text(self, text):
        """用户原文（实时发送时用；重画历史走 handle("user_msg")，同一套渲染）：
        开头的引用画成引用块，@文件 靛蓝加粗。"""
        if self._cur_user is None:
            self.add_user_turn()
        self._cur_user.set_text(text)

    def add_user_actions(self, index):
        """用户气泡右边的时间轴操作按钮：编辑 / 回退 / 分叉（幽灵图标按钮，与回复末尾同款），
        鼠标移到这条消息上才出现。
        index 是该用户消息在 chat_history 里的绝对下标，点击时原样发信号给宿主解析。"""
        if self._cur_user is None or self._cur_round is None:
            return
        row = QWidget()
        row.setObjectName("userActions")
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        specs = [
            (SVG_PEN, "编辑并重发", self.user_edit_requested),
            (SVG_UNDO, "回退到这里（丢弃这一轮及之后）", self.user_rewind_requested),
            (SVG_FORK, "从这里分叉新对话", self.user_fork_requested),
            (SVG_BOOKMARK, "存成命令（以后打 / 就能再发）", self.user_save_command_requested),
        ]
        for svg, tip, sig in specs:
            b = QPushButton()
            b.setObjectName("msgAction")
            b.setFixedSize(28, 28)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setIcon(QIcon(_icon(svg, _P["muted"], 14)))
            b.setIconSize(QSize(14, 14))
            b.clicked.connect(lambda _checked=False, s=sig, i=index: s.emit(i))
            h.addWidget(b, 0, Qt.AlignVCenter)
        self._cur_user.set_actions(row, row.findChildren(QPushButton))

    def start_assistant(self, model_name=""):
        r = self._round()
        live = not self.replaying
        mode = ""
        if live and self.meta_provider is not None:
            try:
                mode = (self.meta_provider() or {}).get("mode", "")
            except Exception:
                mode = ""
        self._cur_assistant = AssistantTurn(model_name, mode=mode, live=live, round_=r)
        self._cur_assistant.file_link_clicked.connect(self.file_link_clicked)
        r.add(self._cur_assistant, top_gap=12)
        r.assistant_turns.append(self._cur_assistant)
        return self._cur_assistant

    def end_run(self):
        """这一轮运行结束（停止、失败也算）：回复的用时定格，开着的块收尾；
        有了最终回答就把过程连同中间回复收起来。"""
        if self._cur_round is not None:
            for turn in self._cur_round.assistant_turns:
                turn.finish()
        self.collapse_answered()

    def collapse_answered(self):
        """最后一轮已经以回答收尾：过程和中间的过渡回复收进「展开过程」，只留最终回答。
        运行结束、重绘历史后各调一次（前面的轮次在下一轮开始时就收了）。"""
        if self._cur_round is not None:
            self._cur_round.collapse_process(need_answer=True)

    def on_plan(self, items):
        """任务计划变了：当前步骤换了就在这一轮里插一个步骤分段，已有分段更新状态。"""
        r = self._cur_round
        if r is None or not items:
            return
        statuses = {i + 1: it.get("status") for i, it in enumerate(items)}
        for turn in r.assistant_turns:
            turn.update_steps(statuses)
        cur = next((i + 1 for i, it in enumerate(items) if it.get("status") == "in_progress"), None)
        if cur is not None:
            key = (cur, items[cur - 1].get("text") or "")
            if key != r.current_step:
                r.current_step = key
                self._assistant().step(cur, key[1], "in_progress")

    def finalize_markdown(self, html, md=None):
        self._assistant().finalize_markdown(html, md)

    def retire_message_actions(self):
        """该挂一排复制按钮、但它马上会被后面的块拿掉（重画历史时过渡回复后面紧跟工具卡）：
        不建，只做建了再拿掉会留下的效果——上一条回答的按钮不再常显、当前回复不留按钮。"""
        a = self._assistant()
        a.end_body()
        prev = self._latest_actions
        if prev is not None:
            prev.set_pinned(False)
        self._latest_actions = None
        a.actions = None

    def add_message_actions(self, on_copy=None, on_regen=None):
        """回复末尾的操作按钮:复制 / 重新生成(幽灵图标按钮)。"""
        a = self._assistant()
        a.end_body()
        row = QWidget()
        row.setObjectName("msgActions")   # 收起过程时跟着它上面那段回复一起收
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        specs = [(SVG_COPY, on_copy, "复制")]
        if on_regen is not None:
            specs.append((SVG_REFRESH, on_regen, "重新生成"))
        for svg, cb, tip in specs:
            b = QPushButton()
            b.setObjectName("msgAction")
            b.setFixedSize(28, 28)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setIcon(QIcon(_icon(svg, _P["muted"], 14)))
            b.setIconSize(QSize(14, 14))
            if cb is not None:
                b.clicked.connect(lambda _checked=False, c=cb: c())
            h.addWidget(b, 0, Qt.AlignVCenter)
        h.addStretch(1)
        a._add(row, top_gap=6)
        # 只有最新一条回答的按钮常显；之前那条改成鼠标移到它那段回复上才出现
        prev = self._latest_actions
        if prev is not None:
            prev.set_pinned(False)
        a.actions = self._latest_actions = _HoverButtons(row.findChildren(QPushButton), pinned=True)

    def handle(self, text, tag):
        """tag→控件分发。镜像 chat_window._append_html 的 tag 协议。"""
        # 滚动由贴底跟随负责（_on_scroll_range）：用户停在底部就跟到底，往上翻了就不动。
        # 用户刚发的消息例外——总是滚到底并恢复跟随。
        if tag == "user_label":
            self.add_user_turn()
        elif tag == "user_msg":
            if self._cur_user is None:
                self.add_user_turn()
            self._cur_user.append(text)
        elif tag in ("ai_label", "reply_header"):
            self.start_assistant(text.strip())
        elif tag == "ai_msg":
            self._assistant().append_body(text)
        elif tag == "think_header":
            self._assistant().think_start()
        elif tag == "think_msg":
            self._assistant().think_append(text)
        elif tag == "think_collapse":
            self._assistant().think_collapse()
        elif tag == "thinking_indicator":
            self._assistant().show_waiting(text)
        elif tag == "tool_tag":
            # 拒绝/错误类(⚠️/⛔/🔒)是独立提示,不建工具卡;其余是真工具调用 → 建卡
            if any(w in text for w in ("⚠️", "⛔", "🔒", "未知工具")):
                self._assistant().notice(text.strip())
            else:
                name, detail = _parse_tool_tag(text)
                row = self._assistant().tool_call(name, detail)
                row.file_clicked.connect(self.file_clicked)   # 改动的文件 / 改文件那一行的文件名
                row.image_clicked.connect(self._open_tool_image)   # 截图 / 读图的缩略图 → 原图
        elif tag == "recovery_note":
            self._assistant().recovery_note(text)
        elif tag == "tool_detail":
            self._assistant().tool_detail(text.strip())   # 工具参数 → 当前工具卡的摘要 / 展开内容
        elif tag == "tool_result":
            self._assistant().tool_output(text)
        elif tag == "tool_files":
            self._assistant().tool_files(text)
        elif tag == "tool_image":
            self._assistant().tool_image(text.strip())   # text = 这次看的图的本地路径
        elif tag == "tool_stat":
            self._assistant().tool_stat(text.strip())
        elif tag == "hook_row":
            view = hook_row_view(text)
            if view is not None:
                self._assistant().hook_row(view)
        elif tag == "ai_image":
            self.add_image(QPixmap(text.strip()))   # text = 图片本地路径
        elif tag == "reset_ai_reply":
            if self._cur_assistant is not None:
                self._cur_assistant.end_body()   # 工具调用结束,下一轮 ai_msg 另起正文块
                self._cur_assistant.end_tool()   # 之后到的输出不再算进这张卡
        elif tag == "spacer":
            pass   # 间距由布局给
        if tag in ("user_label", "user_msg") and not self.replaying:
            self.scroll_to_end()

    def _open_tool_image(self, path: str):
        pm = QPixmap(path)
        if not pm.isNull():                  # 图被删了就不弹空遮罩
            self.image_clicked.emit(pm)

    def remove_waiting(self):
        if self._cur_assistant is not None:
            self._cur_assistant.clear_waiting()

    def stop_tool_clock(self):
        """用户点了停止：当前工具卡不再显示「运行中」（不等工具真的返回）。"""
        if self._cur_assistant is not None:
            self._cur_assistant.stop_tool_clock()

    def update_waiting(self, text: str):
        """心跳报的阶段（等待响应 / 模型思考中 / 正在生成工具调用）；没有指示器就不管。"""
        if self._cur_assistant is not None:
            self._cur_assistant.update_waiting(text)

    def show_retry(self, error_msg, on_retry=None):
        """错误 + 重试按钮块。"""
        a = self._assistant()
        a.clear_waiting()
        a.end_body()
        card = QFrame()
        card.setAttribute(Qt.WA_StyledBackground, True)
        card.setObjectName("retryCard")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(14, 12, 14, 12)
        cv.setSpacing(8)
        msg = QLabel(str(error_msg or ""))
        msg.setTextFormat(Qt.PlainText)      # 错误原文照样显示，不转义也不当 HTML
        msg.setWordWrap(True)
        msg.setProperty("mv", "retryMsg")
        cv.addWidget(msg)
        btn = QPushButton("重试")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setIcon(QIcon(_icon(SVG_REFRESH, _P["err_text"], 14)))
        btn.setIconSize(QSize(14, 14))
        btn.setProperty("mv", "retryBtn")
        if on_retry is not None:
            btn.clicked.connect(lambda: on_retry())
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(btn, 0, Qt.AlignLeft)
        row.addStretch(1)
        cv.addLayout(row)
        a._add(card, top_gap=12, node="dot", color="bad", dy=20)

    def add_image(self, pixmap, max_w=320):
        """插入一张图片块（用户多模态消息 / 生成图）。接受 QPixmap 或 QImage。
        点击缩略图 → emit image_clicked(全分辨率原图),宿主弹放大遮罩。"""
        from PySide6.QtGui import QImage
        if pixmap is None:
            return
        if isinstance(pixmap, QImage):
            pixmap = QPixmap.fromImage(pixmap)
        if pixmap.isNull():
            return
        orig = pixmap                                   # 全分辨率原图,放大遮罩用
        shown = pixmap
        if shown.width() > max_w:
            shown = shown.scaledToWidth(max_w, Qt.SmoothTransformation)
        lbl = QLabel()
        lbl.setPixmap(shown)
        lbl.setCursor(Qt.PointingHandCursor)
        lbl.setToolTip("点击放大")
        lbl.mousePressEvent = lambda _e, p=orig: self.image_clicked.emit(p)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(0, 0, 0, 0)
        holder = QWidget()
        holder.setLayout(wrap)
        wrap.addWidget(lbl, 0, Qt.AlignLeft)
        wrap.addStretch(1)
        if self._cur_round is not None:
            self._cur_round.add(holder, top_gap=8)
        else:
            self._add_turn(holder, top_gap=8)

    def add_result_card(self, card):
        """把一张运行结果卡插到这一轮末尾（线上画结果节点），并返回它。

        结果卡是**应用状态**，不是模型说的话——所以它走独立控件插入，
        绝不为了显示它往 chat_history 里塞一条伪造的 AIMessage。
        """
        if card is None:
            return None
        # **直接加卡，不再套一层只为留白的 QWidget**：那种壳不向上传递 heightForWidth，
        # 卡片被算矮、底部按钮被整条切掉（实测差 300px 以上）。轮次 _Round 本身是带
        # 纵向布局的容器，和 AssistantTurn 装正文一样，高度能正确传上去。
        if self._cur_round is not None:
            self._cur_round.add(card, top_gap=14)
            tone = (getattr(card, "view", None) or {}).get("tone")
            # 节点对准那一行的中线（卡片收成一行之后，行高 40）
            self._cur_round.add_node(card, "result", tone=tone,
                                     dy=getattr(card, "header_center", 20))
        else:
            self._add_turn(card, top_gap=16)
        # 结果卡后面的内容（继续任务的说明等）另起一段，不追加到卡片**之前**的那段回复里。
        self._cur_assistant = None
        return card


def replay_plan_change(plan, name, args, result):
    """重绘历史时推演计划：只认被工具接受了的变化（结果里写着已更新）。

    推演出的计划只用来画消息流里的步骤分段；任务面板仍以会话保存的计划为准。
    返回新计划，这次调用没改计划时返回 None。"""
    if name not in ("update_plan", "set_step_status") or not result:
        return None
    if not any(k in result for k in ("计划已更新", "已开启新任务", "已把第", "计划已清空")):
        return None
    if name == "update_plan":
        from .. import state
        text = re.split(r"\s*\[(?:历史摘要|之前已有摘要|新增对话)\]\s*:?",
                        str(args.get("plan") or ""), maxsplit=1)[0]
        return state.parse_plan(text)
    from ..tools_plan import _auto_advance_plan, _normalize_step_status
    try:
        idx = int(args.get("step"))
    except (TypeError, ValueError):
        return None
    status = _normalize_step_status(args.get("status", ""))
    if status is None or not 1 <= idx <= len(plan):
        return None
    new_plan = [dict(it) for it in plan]
    new_plan[idx - 1]["status"] = status
    _auto_advance_plan(new_plan)
    return new_plan


def _parse_tool_tag(text):
    """从 tool_tag 文本里拆出工具名和（同一行带来的）参数摘要：去掉开头的 emoji 图标。

    普通工具的参数随后由 tool_detail 送来；Claude Code 模式把参数和名字放在同一行，
    中间隔两个空格。"""
    s = (text or "").strip()
    s = re.sub(r'^[\U0001F000-\U0001FAFF☀-➿️←-⇿\s]+', '', s)
    name, _, detail = s.partition("  ")
    return name.strip(), detail.strip()
