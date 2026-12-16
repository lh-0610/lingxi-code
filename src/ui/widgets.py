"""自定义 Qt 控件 + 线程通信桥。

- SignalBridge：worker 线程通过它把渲染请求 emit 到 UI 线程
- DragDropTextBrowser / DragDropTextEdit：把拖拽事件转发给主窗口（避免子控件吞掉）
- HistoryRow：侧栏会话条容器（删除按钮通过布局排在标题右侧）
- QuitConfirmDialog：还有对话 / 后台命令在跑时退出软件前的确认框
"""
import os

from PySide6.QtCore import Qt, Signal, QObject, QTimer, QSize, QRectF
from PySide6.QtGui import QPainter, QFont, QFontMetrics, QColor, QPalette
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMenu, QPushButton, QTextBrowser,
    QTextEdit, QVBoxLayout, QWidget, QStyle, QStyledItemDelegate,
)

from .dialogs import ThemedDialog


class SignalBridge(QObject):
    append_signal = Signal(str, str)       # (text, tag)
    remove_thinking = Signal()
    update_thinking = Signal(str)          # 更新等待指示器文
    render_md = Signal(str)                # 渲染 Markdown 替换最后的纯文
    show_retry = Signal(str)               # 显示重试按钮 + 错误信息
    # (finished_session, worker_token) 完成生成的会话对象 + 该 worker 的身份令牌。
    # 带令牌是必须的：旧 worker 的迟到 finished 不能把新一轮正在用的按钮恢复成可发送。
    finished = Signal(object, object)
    # (来源 Session, run_id, 结果快照 dict) —— B06 结果卡。快照与可变 Session 状态隔离，
    # 排队期间下一轮改了状态也不会让这条信号读到新数据。
    run_result = Signal(object, str, object)
    token_usage = Signal(dict, dict)   # (session_usage, round_usage)
    sessions_refresh = Signal()        # 异步标题生成完后刷新侧栏会话列表
    session_search_done = Signal(str, object)  # 跨会话搜索 worker 完成：(查询词, 结果列表)
    # 让 worker 线程能阻塞式请求 UI 弹确认框：发 (命令文本, 用于回传结果的 dict,
    # threading.Event)。槽运行在 UI 主线程，问完用户后写 dict + 唤醒 Event
    confirm_request = Signal(str, object, object)
    # edit_file 之前弹 diff 预览：发 (path, diff_text, result_dict, event)
    edit_confirm_request = Signal(str, str, object, object)
    # ask_user 弹选择卡：发 (整理好的问题列表, 回传答案的 dict, event)
    ask_user_request = Signal(object, object, object)
    # propose_plan 弹「方案好了」卡：发 ({title, plan, mode}, 回传结果的 dict, event)
    plan_request = Signal(object, object, object)
    hooks_trust_request = Signal(object, object, object)   # 项目钩子要不要信任（payload, holder, done）
    # /compact 在后台线程里压完：(会话, (压掉几条, 压前 token, 压后 token) 或异常)
    slash_compact_done = Signal(object, object)
    remote_submit = Signal(str)        # Telegram 遥控消息注入（跨线程 → 主线程）
    # 手机端点完确认后，让主线程隐藏可能还挂着的 PC 确认卡（仅 UI，result/done 已由远程写好）
    dismiss_confirm = Signal()
    show_plan = Signal(object, object)  # (来源 Session, list[{text,status}])
    kb_status = Signal(str, str, bool)  # 知识库重建进度：(状态键 ok/stale/error, 文本, 是否已结束)
    # 知识库状态读取结果（后台线程读 index_status → 主线程）：(请求序号, kb 目录, 结果 dict 或异常文本)
    kb_status_read = Signal(int, str, object)


class DragDropTextBrowser(QTextBrowser):
    """QTextBrowser: forward file drag/drop to parent window"""

    def dragEnterEvent(self, event):
        if event.mimeData().hasImage() or event.mimeData().hasUrls():
            self.window().dragEnterEvent(event)
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasImage() or event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasImage() or event.mimeData().hasUrls():
            self.window().dropEvent(event)
        else:
            super().dropEvent(event)


class DragDropTextEdit(QTextEdit):
    """QTextEdit: forward file drag/drop to parent window。

    同时强制粘贴为纯文本——否则粘进带样式的富文本（如带红底的字）后，
    光标会继承那段格式，后续打字全是那个样式。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setAcceptRichText(False)

    def insertFromMimeData(self, source):
        # 右键菜单「粘贴」等不经过 Ctrl+V 拦截的粘贴：复制来的文件交给窗口按文件处理，
        # 不然插进去的是剪贴板附带的 "file:///..." 网址
        accept = getattr(self.window(), "_accept_local_files", None)
        if accept is not None:
            from .image_input import local_paths_of
            if accept(local_paths_of(source), at_cursor=True):
                return
        # 只取纯文本，丢弃所有富文本格式（颜色 / 背景 / 字体等）
        if source.hasText():
            self.insertPlainText(source.text())
        else:
            super().insertFromMimeData(source)

    def dragEnterEvent(self, event):
        if event.mimeData().hasImage() or event.mimeData().hasUrls():
            self.window().dragEnterEvent(event)
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasImage() or event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasImage() or event.mimeData().hasUrls():
            self.window().dropEvent(event)
        else:
            super().dropEvent(event)


# delegate 数据角色：QListWidgetItem 存储相对路径 & 匹配位置
_ROLE_PATH = Qt.UserRole
_ROLE_POS = Qt.UserRole + 1
_ROLE_ISDIR = Qt.UserRole + 2


class _FileItemDelegate(QStyledItemDelegate):
    """自绘文件补全项：basename 高亮匹配 + dirname 灰字。"""

    # 外部通过 _apply_completer_theme 设置
    highlight_color = "#4fc3f7"
    sel_bg = None       # 选中背景；None → 用 Qt 默认 highlight
    text_color = None   # 非选中文字色（主题色）；None → 回退 palette.Text
    folder_icon = None  # 文件夹图标 QPixmap（_apply_completer_theme 设）
    file_icon = None    # 文件图标 QPixmap

    def initStyleOption(self, option, index):
        # 清空默认文本：item 的 DisplayRole 是 basename，全部交给 paint 自绘。
        # 必须在这里清，不能在 paint 里——QStyledItemDelegate.paint 内部会重新调
        # self.initStyleOption(option, index) 填回 text，paint 里改 opt.text 会被覆盖、依旧重影。
        super().initStyleOption(option, index)
        option.text = ""

    def paint(self, painter, option, index):
        # ① 背景（selected/hover）：text 已被 initStyleOption 清空，super 只画背景不画文字
        painter.save()
        super().paint(painter, option, index)
        painter.restore()

        # ② 选中覆盖（QSS 未定义 selected 色，手动绘制）
        if option.state & QStyle.State_Selected and self.sel_bg:
            painter.save()
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(self.sel_bg))
            painter.drawRoundedRect(option.rect.adjusted(4, 2, -4, -2), 6, 6)
            painter.restore()

        # ③ 提取数据
        path_str = index.data(_ROLE_PATH) or ""
        positions = set(index.data(_ROLE_POS) or [])
        basename = os.path.basename(path_str)
        dirname = os.path.dirname(path_str)
        path_len = len(os.path.dirname(path_str)) + (1 if dirname else 0)

        painter.save()
        font = option.font
        font.setPixelSize(13)
        painter.setFont(font)
        fm = QFontMetrics(font)

        mx = 12
        # 单行（逐层浏览时只有名字）在行内竖直居中；带目录的两行从顶上排
        my = 8 if dirname else max(0, (option.rect.height() - fm.height()) // 2)
        x0 = option.rect.x() + mx
        y_base = option.rect.y() + my + fm.ascent()

        is_sel = bool(option.state & QStyle.State_Selected)
        if self.text_color:
            # 选中/非选中都用主题文字色，只靠 sel_bg 背景区分——避免选中时用系统
            # HighlightedText（白）落在浅色 sel_bg 上看不清
            norm_color = QColor(self.text_color)
        else:
            norm_color = option.palette.color(
                QPalette.HighlightedText if is_sel else QPalette.Text)
        muted_color = QColor("#aaa") if is_sel else QColor("#888")
        hl_color = QColor(self.highlight_color)

        # ── 文件夹 / 文件图标（Lucide SVG，由 _apply_completer_theme 设置） ──
        icon = self.folder_icon if index.data(_ROLE_ISDIR) else self.file_icon
        if icon is not None and not icon.isNull():
            iy = option.rect.y() + my + (fm.height() - 16) // 2
            painter.drawPixmap(int(x0), int(iy), 16, 16, icon)
        x0 += 24

        # ── 第一行：basename ──
        for i, ch in enumerate(basename):
            global_i = path_len + i
            if global_i in positions:
                painter.setPen(hl_color)
                f = painter.font()
                f.setBold(True)
                painter.setFont(f)
            else:
                painter.setPen(norm_color)
                f = painter.font()
                f.setBold(False)
                painter.setFont(f)
            painter.drawText(QRectF(x0, y_base - fm.ascent(),
                                    fm.horizontalAdvance(ch), fm.height()),
                             Qt.AlignLeft | Qt.AlignTop, ch)
            x0 += fm.horizontalAdvance(ch)

        # ── 第二行：dirname ──
        if dirname:
            dn_font = QFont(font)
            dn_font.setPixelSize(11)
            painter.setFont(dn_font)
            dn_fm = QFontMetrics(dn_font)
            y_dn = (option.rect.y() + my + fm.height() + 2
                    + dn_fm.ascent())
            painter.setPen(muted_color)
            painter.drawText(QRectF(option.rect.x() + mx, y_dn - dn_fm.ascent(),
                                    option.rect.width() - mx * 2, dn_fm.height()),
                             Qt.AlignLeft | Qt.AlignTop | Qt.TextSingleLine,
                             dirname)

        painter.restore()

    def sizeHint(self, option, index):
        path_str = index.data(_ROLE_PATH) or ""
        has_dirname = bool(os.path.dirname(path_str))
        fm = QFontMetrics(option.font)
        h = 8 + fm.height() + (fm.height() - 2 if has_dirname else 0) + 8
        return QSize(-1, max(h, 52 if has_dirname else 32))


class DescribedMenuItem(QWidget):
    """菜单里带一行说明的项：图标 + 标题 + 灰色说明（设计稿里 + 菜单的样子）。
    点一下、或键盘移过来按 Enter / 空格就触发；QMenu 本身的 QAction 画不了两行字。

    icon 可以不给（模式菜单没有图标）；trailing 是右边的灰字（数字键提示），
    checked 时右边再打一个勾（当前选中的那一项）。"""

    def __init__(self, icon, title, desc, *, text, sub, hover, trailing="", checked=False,
                 accent=None, parent=None):
        super().__init__(parent)
        self.setObjectName("describedItem")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(title)
        self.setStyleSheet(
            "#describedItem { background: transparent; border-radius: 8px; }"
            f"#describedItem:hover, #describedItem:focus {{ background: {hover}; }}"
            f"QLabel#itemTitle {{ color: {text}; font-size: 13px; background: transparent; }}"
            f"QLabel#itemDesc {{ color: {sub}; font-size: 12px; background: transparent; }}"
            f"QLabel#itemTrailing {{ color: {sub}; font-size: 13px; background: transparent; }}"
            f"QLabel#itemCheck {{ color: {accent or text}; font-size: 15px; background: transparent; }}")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 8, 16, 8)
        row.setSpacing(10)
        if icon is not None:
            ic = QLabel()
            ic.setFixedSize(16, 16)
            ic.setPixmap(icon.pixmap(16, 16))
            ic.setStyleSheet("background: transparent;")
            row.addWidget(ic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("itemTitle")
        d = QLabel(desc)
        d.setObjectName("itemDesc")
        col.addWidget(t)
        col.addWidget(d)
        row.addLayout(col, 1)
        if checked:
            mark = QLabel("✓")
            mark.setObjectName("itemCheck")
            row.addWidget(mark, 0, Qt.AlignVCenter)
        if trailing:
            num = QLabel(trailing)
            num.setObjectName("itemTrailing")
            num.setFixedWidth(14)
            num.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row.addWidget(num, 0, Qt.AlignVCenter)
        self.action = None

    @staticmethod
    def add_to(menu, icon, title, desc, slot, **options):
        from PySide6.QtWidgets import QWidgetAction
        act = QWidgetAction(menu)
        item = DescribedMenuItem(icon, title, desc, **options)
        item.action = act
        act.setDefaultWidget(item)
        act.triggered.connect(lambda _=False: slot())
        menu.addAction(act)
        return act

    def _fire(self):
        menu = self.action.parent() if self.action is not None else None
        if isinstance(menu, QMenu):
            menu.close()          # 先收起菜单，再执行（选图片会弹文件对话框）
        if self.action is not None:
            self.action.trigger()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self._fire()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._fire()
            return
        super().keyPressEvent(event)


class NumberedMenu(QMenu):
    """菜单打开时按数字键直接选第 N 项（输入框底栏的模式菜单，和 Claude Code 一样）。

    numbered 里按顺序登记能用数字选的 QAction。焦点在某一项上时按键先到那一项，
    它不处理数字键，事件会冒泡到菜单这里。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.numbered = []

    def keyPressEvent(self, event):
        n = event.key() - Qt.Key_1
        if 0 <= n < min(len(self.numbered), 9) and not (event.modifiers() & ~Qt.KeypadModifier):
            act = self.numbered[n]
            self.close()
            act.trigger()
            return
        super().keyPressEvent(event)


class FileCompleter(QWidget):
    """@文件名补全浮窗。

    在输入框中键入 "@" 后弹出，列出项目根下的文件。
    支持键盘上下移动、Enter/Tab 选中、Esc 关闭。
    """

    item_selected = Signal(str)  # 选中时发射完整相对路径

    def __init__(self, parent=None):
        # 主窗口子控件（不用 Qt.ToolTip 顶层窗口——否则切到别的应用时浮窗还悬在桌面最上层）。
        # 定位用相对主窗口的本地坐标 + raise_ 盖住聊天区。
        super().__init__(parent)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        # 自定义 QWidget 子类必须设这个，否则 QSS 的 background/border 不绘制 → 透明底
        self.setAttribute(Qt.WA_StyledBackground, True)

        from PySide6.QtWidgets import QVBoxLayout as _VL, QListWidget as _LW
        layout = _VL(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.list_widget = _LW()
        self.list_widget.setFocusPolicy(Qt.NoFocus)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_widget.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.list_widget.setItemDelegate(_FileItemDelegate(self.list_widget))
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self.list_widget)

        # 底部一行操作提示
        self.hint = QLabel("上下键选择，Enter 插入，Esc 关闭")
        self.hint.setObjectName("completerHint")
        layout.addWidget(self.hint)

        self._all_items = []   # 兼容旧字段（逐层浏览已不用）
        self._colorized = False
        self._current_dir = ""  # 逐层浏览的当前目录（相对项目根，"" = 根）
        self.lister = None      # 回调 lister(rel_dir) -> [(name, is_dir)]，列单层子项
        self.reposition = None  # 回调：项数/高度变化后让宿主重新定位（底部对齐输入框）

    # ── 样式 ──
    def apply_theme(self, bg, border, text, sel_bg=None, sel_text=None,
                    hover_bg=None, hover_text=None):
        """按当前主题调色。由 ChatUI 在初始化和切主题时调用。"""
        self._colorized = True
        # 存储颜色供 delegate 使用
        self._sel_bg = sel_bg
        self._sel_text = sel_text
        self._text = text
        dlg = self.list_widget.itemDelegate()
        if isinstance(dlg, _FileItemDelegate):
            dlg.sel_bg = sel_bg
        sel_qss = (f"QListWidget::item:selected {{ background: {sel_bg}; "
                   f"color: {sel_text}; }}" if sel_bg and sel_text else "")
        hover_qss = (f"QListWidget::item:hover {{ background: {hover_bg}; "
                     f"color: {hover_text}; }}" if hover_bg and hover_text else "")
        self.setStyleSheet(
            f"FileCompleter {{ background: {bg}; border: 1px solid {border}; "
            f"border-radius: 8px; }}"
            f"QListWidget {{ background: transparent; border: none; "
            f"outline: none; color: {text}; font-size: 13px; "
            f"padding: 4px 0; }}"
            f"QListWidget::item {{ padding: 6px 14px; border-radius: 4px; }}"
            f"{sel_qss}{hover_qss}"
        )

    # ── 显示 / 过滤 ──
    def set_files(self, files: list):
        """设置全量候选列表（相对路径列表）。"""
        self._all_items = files
        self.filter_and_show("")

    def open_root(self):
        """打 @ 时调用：回到项目根（实际列表由随后的 filter_and_show 刷新）。"""
        self._current_dir = ""

    def filter_and_show(self, query: str):
        """列【当前目录】(_current_dir) 的直接子项，query 做子序列过滤 + 高亮。
        逐层浏览：选文件夹进入下一层、选文件插入完整路径、.. 返回上级。"""
        from PySide6.QtWidgets import QListWidgetItem as _LI
        self.list_widget.clear()
        rows = []
        if self._current_dir:
            rows.append(("..", True, []))          # 返回上一级
        entries = self.lister(self._current_dir) if self.lister else []
        q = (query or "").lower()
        for name, is_dir in entries:
            if q:
                score, positions = self.fuzzy_match_positions(q, name)
                if score < 0:
                    continue
            else:
                positions = []
            rows.append((name, is_dir, positions))

        if not rows:
            self.hide()
            return

        for name, is_dir, positions in rows:
            item = _LI(name)
            item.setData(_ROLE_PATH, name)         # 单层名（delegate 显示用）
            item.setData(_ROLE_POS, positions)
            item.setData(_ROLE_ISDIR, is_dir)
            self.list_widget.addItem(item)

        self.list_widget.setCurrentRow(0)
        self._adjust_size()
        self.show()
        if self.reposition:        # 项数变→高度变，重新定位让底部继续贴着输入框
            self.reposition()

    def _activate(self, item):
        """.. 返回上级 / 文件夹进入下一层 / 文件 emit 完整相对路径。"""
        if item is None:
            return
        name = item.data(_ROLE_PATH) or item.text()
        is_dir = bool(item.data(_ROLE_ISDIR))
        if name == "..":
            self._current_dir = os.path.dirname(self._current_dir)
            self.filter_and_show("")
        elif is_dir:
            self._current_dir = (self._current_dir + "/" + name).strip("/")
            self.filter_and_show("")
        else:
            full = (self._current_dir + "/" + name).strip("/")
            self.item_selected.emit(full)
            self.hide()

    def _adjust_size(self):
        """按当前各行的实际高度（delegate 的 sizeHint）定浮窗高度，最多约十行，再多在列表里滚。"""
        rows = sum(self.list_widget.sizeHintForRow(i) for i in range(self.list_widget.count()))
        h = min(rows, 340) + 10 + self.hint.sizeHint().height()
        self.setFixedHeight(h)

    # ── 键盘导航 ──
    def navigate_up(self):
        row = self.list_widget.currentRow()
        if row > 0:
            self.list_widget.setCurrentRow(row - 1)

    def navigate_down(self):
        row = self.list_widget.currentRow()
        if row < self.list_widget.count() - 1:
            self.list_widget.setCurrentRow(row + 1)

    def confirm_selection(self):
        """确认当前选中项：.. 返回 / 文件夹进入 / 文件选定。"""
        self._activate(self.list_widget.currentItem())

    # ── 信号槽 ──
    def _on_item_clicked(self, item):
        self._activate(item)

    # ── 失焦关闭 ──
    def focusOutEvent(self, event):
        # 延迟关闭，让 click 事件有时间触发
        QTimer.singleShot(150, self, self._close_if_no_focus)
        super().focusOutEvent(event)

    def _close_if_no_focus(self):
        from PySide6.QtWidgets import QApplication
        focused = QApplication.focusWidget()
        # 如果焦点还在 entry 或 list_widget 上，不关
        if focused == self.list_widget or (self.parent() and
                hasattr(self.parent(), 'entry') and focused == self.parent().entry):
            return
        self.hide()

    # ── 排序支持 ──
    @staticmethod
    def fuzzy_score(query: str, text: str) -> int:
        """简单的子序列模糊匹配得分，用于后续排序（阶段2预置接口）。"""
        qi = 0
        score = 0
        prev_match = False
        for ch in text.lower():
            if qi < len(query) and ch == query[qi]:
                score += 10 if prev_match else 5  # 连续匹配加分
                # 路径分隔符后匹配额外加分（更像文件名匹配）
                if not prev_match and score > 5:
                    score += 2
                prev_match = True
                qi += 1
            else:
                prev_match = False
        return score if qi == len(query) else -1

    @staticmethod
    def fuzzy_match_positions(query: str, text: str):
        """子序列匹配，返回 (score, positions)。

        positions: query 各字符在 text.lower() 中命中的下标列表；
        未完全匹配时返回 (-1, [])。
        """
        q = query.lower()
        t = text.lower()
        qi = 0
        score = 0
        prev_match = False
        positions = []
        for i, ch in enumerate(t):
            if qi < len(q) and ch == q[qi]:
                score += 10 if prev_match else 5
                if not prev_match and score > 5:
                    score += 2
                prev_match = True
                positions.append(i)
                qi += 1
            else:
                prev_match = False
        return (score, positions) if qi == len(q) else (-1, [])


class ElidedButton(QPushButton):
    """按实际宽度在末尾省略的按钮（侧栏会话标题 / 分组名）。

    早先按字数截成 12 字 + "..."：宽侧栏浪费、窄侧栏照样被挤，中英文混排时长短也不一。
    full_text() 是完整文字，text() 是当前显示的（可能带 …）。"""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full = text or ""
        self.setText(self._full)

    def full_text(self) -> str:
        return self._full

    def set_full_text(self, text):
        self._full = text or ""
        self._elide()

    def _elide(self):
        avail = self.contentsRect().width()
        try:
            # 样式表里的左右内边距不在 contentsRect 里，按样式算出的内容区为准
            from PySide6.QtWidgets import QStyleOptionButton
            opt = QStyleOptionButton()
            self.initStyleOption(opt)
            r = self.style().subElementRect(QStyle.SE_PushButtonContents, opt, self)
            if r.width() > 0:
                avail = r.width()
            if not self.icon().isNull():
                avail -= self.iconSize().width() + 6
        except Exception:
            pass
        if avail <= 8:
            super().setText(self._full)
            return
        super().setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, avail))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())


class _HoverRevealMixin:
    """悬停时把一组控件换成另一组：平时显示 rest（时间 / 数量），悬停显示 hover（「⋯」）。
    弹出菜单期间鼠标离开行不算离开——菜单关掉后再按鼠标实际位置收起。"""

    def _init_hover_reveal(self):
        self._hover_show = []
        self._hover_hide = []
        self._menu_open = False
        self.setAttribute(Qt.WA_Hover, True)

    def set_hover_widgets(self, show_on_hover=(), hide_on_hover=()):
        self._hover_show = [w for w in show_on_hover if w is not None]
        self._hover_hide = [w for w in hide_on_hover if w is not None]
        self._apply_hover(False)

    def _apply_hover(self, hovered):
        for w in self._hover_show:
            w.setVisible(hovered)
        for w in self._hover_hide:
            w.setVisible(not hovered)

    def set_menu_open(self, open_):
        """菜单弹出期间菜单抢着鼠标：点别处关掉菜单时，这一行和「⋯」都收不到 Leave，
        Qt 还当鼠标在上面（WA_UnderMouse 不清）——QSS 的 :hover 底色卡住、「⋯」的悬停底框
        留在原地（实测：点「⋯」再点对话区，行左边一块灰、时间外面一个框）。关菜单时按
        鼠标实际位置把悬停状态纠正过来，重新套样式并重画。"""
        self._menu_open = open_
        if open_:
            return
        from PySide6.QtGui import QCursor
        inside = self.rect().contains(self.mapFromGlobal(QCursor.pos()))
        self._apply_hover(inside)
        for w in [self] + self.findChildren(QWidget):
            if not inside or not w.rect().contains(w.mapFromGlobal(QCursor.pos())):
                w.setAttribute(Qt.WA_UnderMouse, False)
            w.style().unpolish(w)
            w.style().polish(w)
            w.update()

    def enterEvent(self, event):
        self._apply_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self._menu_open:
            self._apply_hover(False)
        super().leaveEvent(event)


class HistoryRow(_HoverRevealMixin, QWidget):
    """侧栏会话行：标题（按宽度省略）+ 右侧一个状态（转圈 / 待确认 / 绿点 / 时间）。
    悬停时出现「⋯」（重命名 / 删除），平时不挂删除按钮。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        # 纯 QWidget 默认不画样式表背景；要让 #historyRow[rowstate]/[current] 的整行底色
        # 真正绘制出来，必须开 WA_StyledBackground（否则属性选择器只生效在能自绘背景的控件上）。
        self.setAttribute(Qt.WA_StyledBackground, True)
        # WA_Hover：让 #historyRow:hover 整行底色在鼠标移入(含移到内部标题按钮/⋯ 上)时也生效。
        self._init_hover_reveal()

    def watch_hover(self, widget):
        # 兼容旧调用，无操作
        pass


class GroupHeader(_HoverRevealMixin, ElidedButton):
    """侧栏分组标题：折叠箭头 + 名字（省略）+ 右侧「当前」/ 数量；注册项目悬停出「⋯」。
    右侧小件用布局挂在按钮里，标题省略时给它们让出宽度。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._init_hover_reveal()
        self._right = QHBoxLayout(self)
        self._right.setContentsMargins(0, 0, 4, 0)
        self._right.setSpacing(4)
        self._right.addStretch(1)
        self._right_width = 0

    def add_right(self, widget):
        self._right.addWidget(widget, 0, Qt.AlignVCenter)
        widget.setAttribute(Qt.WA_TransparentForMouseEvents,
                            not isinstance(widget, QPushButton))
        self._elide()

    def _elide(self):
        reserve = 0
        for i in range(self._right.count() if hasattr(self, "_right") else 0):
            w = self._right.itemAt(i).widget()
            if w is not None and not w.isHidden():
                reserve += w.sizeHint().width() + 4
        if not reserve:
            super()._elide()
            return
        full = self.full_text()
        avail = self.width() - reserve - 34          # 左侧箭头 + 内边距
        if avail <= 8:
            QPushButton.setText(self, full)
            return
        QPushButton.setText(self, self.fontMetrics().elidedText(full, Qt.ElideRight, avail))

    def _apply_hover(self, hovered):
        super()._apply_hover(hovered)
        self._elide()


class LoadingSpinner(QWidget):
    """旋转的缺口圆环 loading 指示（侧栏会话"生成中"用）。

    QPainter 自绘一段 270° 圆弧 + QTimer 转角度——比字符 spinner（◐◓◑◒）更像
    网页那种转圈，且不依赖字体里有没有那些几何字符的 glyph。
    """

    def __init__(self, size=16, color="#3b82f6", parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._color = QColor(color)
        self._timer = QTimer(self)   # parent=self → 控件被 deleteLater 时一并回收
        self._timer.timeout.connect(self._rotate)
        self._timer.start(50)

    def _rotate(self):
        self._angle = (self._angle + 30) % 360
        self.update()

    def paintEvent(self, event):
        from PySide6.QtGui import QPen
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        m = 2.0
        rect = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)
        pen = QPen(self._color)
        pen.setWidthF(2.0)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        # Qt drawArc 角度单位 = 1/16 度；负号让它顺时针转，270° 留个缺口
        painter.drawArc(rect, int(-self._angle * 16), int(270 * 16))


class GeneratingBadge(QWidget):
    """侧栏会话"生成中"徽章：转圈 + 自走秒表「生成中 MM:SS」。

    compact=True 只留转圈，秒表放进悬停提示——侧栏窄时文字药丸会把标题挤掉。
    自带 QTimer 每秒刷新文字；控件随会话行重建被 deleteLater 时，timer 一并回收。
    start_ts 用 time.monotonic()（不受系统时钟回拨影响）。"""

    def __init__(self, start_ts, spin_color="#3b82f6", text_color="#3b82f6",
                 show_spinner=True, bg="transparent", border="transparent", compact=False,
                 parent=None):
        super().__init__(parent)
        self._start_ts = start_ts
        if compact:
            show_spinner = True
        lay = QHBoxLayout(self)
        # 紧凑时 4+14+4=22，和会话行的删除按钮同宽，转圈落在同一列
        lay.setContentsMargins(*((4, 0, 4, 0) if compact else (0, 0, 0, 0)))
        lay.setSpacing(5)
        if show_spinner:
            self._spin = LoadingSpinner(size=14, color=spin_color)
            lay.addWidget(self._spin, 0, Qt.AlignVCenter)
        self._label = QLabel()
        # 有 bg 时做成药丸徽章（设计稿:无边框白色药丸 radius6/padding3·7/11px·500;
        # border 传 transparent/none 即省掉描边——dark 主题仍传色保留描边）,否则纯文字
        if bg != "transparent":
            _bd = (f"border:1px solid {border};"
                   if border not in ("transparent", "none", "") else "border:none;")
            self._label.setStyleSheet(
                f"color:{text_color}; font-size:12px; font-weight:500; background:{bg}; "
                f"{_bd} border-radius:6px; padding:3px 7px;"
            )
        else:
            self._label.setStyleSheet(
                f"color:{text_color}; font-size:12px; background:transparent; border:none;"
            )
        lay.addWidget(self._label, 0, Qt.AlignVCenter)
        self._label.setVisible(not compact)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)
        self._tick()

    def _tick(self):
        import time
        elapsed = max(0, int(time.monotonic() - self._start_ts))
        mm, ss = divmod(elapsed, 60)
        text = f"生成中 {mm:02d}:{ss:02d}"
        self._label.setText(text)
        self.setToolTip(text)


class QuitConfirmDialog(ThemedDialog):
    """退出软件前的确认，只在还有对话或后台命令在跑时弹。

    危险样式的主题弹窗：默认聚焦「取消」，Enter / Esc 都不会把正在跑的任务杀掉，
    只有点「仍然退出」才 Accepted。托盘里退出时主窗口是隐藏的，弹窗就只开卡片、屏幕居中。
    """

    def __init__(self, busy: str, parent=None):
        from .dialogs import DANGER, SECONDARY, Action
        super().__init__(
            parent, title="还有任务在运行，确定退出？",
            text=f"{busy}，退出会中断它们。",
            informative="只想关掉窗口的话点右上角 ×，任务会在后台继续。",
            actions=[Action("cancel", "取消", SECONDARY), Action("quit", "仍然退出", DANGER)],
            tone="warning", glyph="warning", danger=True, escape="cancel")
