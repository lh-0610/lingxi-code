"""斜杠命令的界面（设计稿「输入框 · 斜杠命令与常用提示」）。

- SlashMenu：输入框开头打 / 时弹在输入框上方的列表，和 @ 文件补全同一种浮窗；
- CommandDialog：新建 / 编辑一个自己的命令（存成 .md 文件）；
- SlashCommandsMixin：ChatUI 混入——什么时候弹、按键、执行内置命令、展开自定义命令发出去。

命令本身（读文件、展开 $ARGUMENTS、存 / 删）在 src/slash_commands.py。
"""
import html
import threading

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from .. import slash_commands as sc
from . import dialogs
from .fonts import MONO_CSS, UI_CSS

MENU_WIDTH = 460
MAX_ROWS = 9               # 列表最多列这么多条，再多让你接着打字筛
NEW = "new"                # 「新建命令…」那一行
_TAG = {sc.SOURCE_BUILTIN: "内置", sc.SOURCE_PROJECT: "本项目", sc.SOURCE_MINE: "我的"}
_GROUP = {sc.SOURCE_BUILTIN: "内置", sc.SOURCE_PROJECT: "本项目（.lingxi/commands）",
          sc.SOURCE_MINE: "我的命令"}


def _repolish(w):
    w.style().unpolish(w)
    w.style().polish(w)


class _Row(QFrame):
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("slashRow")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(32)

    def set_sel(self, on: bool):
        self.setProperty("sel", on)
        _repolish(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class SlashMenu(QWidget):
    """命令列表浮窗。activated 发出 Command / NEW / None（没有这个命令：照原样发出去）。"""
    activated = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("slashMenu")
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(MENU_WIDTH)
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 4, 4, 4)
        v.setSpacing(0)
        self._rows_box = QVBoxLayout()
        self._rows_box.setContentsMargins(0, 0, 0, 0)
        self._rows_box.setSpacing(0)
        v.addLayout(self._rows_box)
        self.hint = QLabel("↑ ↓ 选择　Enter 执行　Tab 补全名字　Esc 关闭")
        self.hint.setObjectName("slashHint")
        v.addWidget(self.hint)
        self._entries = []          # 能选的行：[(payload, row)]
        self._sel = 0
        self._palette = {}
        self.prefix = ""

    def apply_palette(self, pal: dict):
        self._palette = dict(pal)
        p = self._palette
        self.setStyleSheet(
            f"QWidget#slashMenu {{ background: {p['bg']}; border: 1px solid {p['border']};"
            f" border-radius: 10px; }}"
            f"QFrame#slashRow {{ background: transparent; border-radius: 6px; }}"
            f"QFrame#slashRow:hover {{ background: {p['hover']}; }}"
            f"QFrame#slashRow[sel=\"true\"] {{ background: {p['sel']}; }}"
            f"QLabel {{ background: transparent; }}"
            f"QLabel#slashName {{ color: {p['text']}; font-family: {MONO_CSS}; font-size: 13px;"
            f" font-weight: 600; }}"
            f"QLabel#slashDesc {{ color: {p['dim']}; font-family: {UI_CSS}; font-size: 12.5px; }}"
            f"QLabel#slashGroup {{ color: {p['muted']}; font-size: 11px; padding: 6px 10px 2px 10px; }}"
            f"QLabel#slashTag {{ font-size: 11px; border-radius: 5px; padding: 0 6px;"
            f" color: {p['dim']}; background: {p['hover']}; border: 1px solid {p['border']}; }}"
            f"QLabel#slashTag[src=\"project\"] {{ color: {p['proj_text']}; background: {p['proj_bg']};"
            f" border-color: {p['proj_border']}; }}"
            f"QLabel#slashTag[src=\"mine\"] {{ color: {p['accent']}; background: {p['sel']};"
            f" border-color: {p['border']}; }}"
            f"QLabel#slashNew {{ color: {p['accent']}; font-size: 12.5px; }}"
            f"QLabel#slashNone {{ color: {p['dim']}; font-size: 12.5px; padding: 6px 10px; }}"
            f"QLabel#slashHint {{ color: {p['dim']}; font-size: 12px; border-top: 1px solid {p['line']};"
            f" padding: 6px 10px 2px 10px; margin-top: 4px; }}")

    # ── 内容 ──

    def set_items(self, prefix: str, commands: list):
        self.prefix = prefix
        while self._rows_box.count():
            item = self._rows_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._entries = []
        shown = commands[:MAX_ROWS]
        group = None
        for cmd in shown:
            if cmd.source != group:
                group = cmd.source
                g = QLabel(_GROUP[group])
                g.setObjectName("slashGroup")
                self._add_row_widget(g)
            self._add_command_row(cmd, prefix)
        if len(commands) > len(shown):
            more = QLabel(f"还有 {len(commands) - len(shown)} 个，接着打字筛")
            more.setObjectName("slashGroup")
            self._add_row_widget(more)
        if not commands:
            none = QLabel(f"没有叫 /{prefix} 的命令，Enter 照原样发出去")
            none.setObjectName("slashNone")
            self._add_row_widget(none)
        row = _Row()
        h = QHBoxLayout(row)
        h.setContentsMargins(10, 0, 10, 0)
        new = QLabel("＋ 新建命令…")
        new.setObjectName("slashNew")
        h.addWidget(new)
        row.clicked.connect(lambda: self.activated.emit(NEW))
        self._add_row_widget(row)
        self._entries.append((NEW, row))
        # 一个都没匹配上：哪行都不选——Enter 是照原样发出去，选在「新建」上会让人以为 Enter 是新建
        self._sel = 0 if commands else -1
        self._sync_sel()
        self.adjustSize()

    def _add_row_widget(self, w):
        """加进列表并立刻显示：可见的父控件里新加的子控件要等下一轮事件才显示，期间布局把它算成 0 高，
        浮窗按 sizeHint 定高就只剩一条缝、行叠在一起（实测）。"""
        self._rows_box.addWidget(w)
        w.show()

    def _add_command_row(self, cmd, prefix):
        row = _Row()
        h = QHBoxLayout(row)
        h.setContentsMargins(10, 0, 10, 0)
        h.setSpacing(10)
        n = len(prefix)
        accent = self._palette.get("accent", "#5b6cf0")
        name = QLabel(f"/<span style=\"color:{accent}\">{html.escape(cmd.name[:n])}</span>"
                      f"{html.escape(cmd.name[n:])}")
        name.setObjectName("slashName")
        name.setTextFormat(Qt.RichText)
        name.setMinimumWidth(92)
        h.addWidget(name)
        desc = QLabel()
        desc.setObjectName("slashDesc")
        desc.setText(desc.fontMetrics().elidedText(cmd.description or "", Qt.ElideRight, 250))
        desc.setToolTip(cmd.description or "")
        h.addWidget(desc, 1)
        tag = QLabel(_TAG[cmd.source])
        tag.setObjectName("slashTag")
        tag.setProperty("src", cmd.source)
        tag.setFixedHeight(19)
        h.addWidget(tag, 0, Qt.AlignVCenter)
        row.clicked.connect(lambda c=cmd: self.activated.emit(c))
        self._add_row_widget(row)
        self._entries.append((cmd, row))

    # ── 选择 ──

    def _sync_sel(self):
        for i, (_payload, row) in enumerate(self._entries):
            row.set_sel(i == self._sel)

    def move_sel(self, delta: int):
        if self._entries:
            start = self._sel if self._sel >= 0 else (-1 if delta > 0 else 0)
            self._sel = (start + delta) % len(self._entries)
            self._sync_sel()

    def current(self):
        """选中的那一项；一个命令都没匹配上时是 None（照原样发出去），选在「新建」上是 NEW。"""
        if not self._entries or self._sel < 0:
            return None
        return self._entries[self._sel][0]

    def command_count(self) -> int:
        return sum(1 for p, _r in self._entries if p != NEW)


class CommandDialog(dialogs.CardDialog):
    """新建 / 编辑一个自己的命令。保存时出错（名字重复、不合格）留在对话框里说原因。"""

    def __init__(self, parent=None, *, name="", description="", body="", source=sc.SOURCE_MINE,
                 project=None, editing=None):
        title = "编辑命令" if editing is not None else "新建命令"
        super().__init__(parent, title=title, width=560,
                         hint="内容里写 $ARGUMENTS，会换成命令后面打的字")
        self.project = project
        self.editing = editing
        self.saved_path = ""
        t = dialogs.tok
        self.body.setStyleSheet(
            "QLabel { background: transparent; }"
            f"QLabel#cmdField {{ font-family: {UI_CSS}; font-size: 12px; color: {t('dlg_body')}; }}"
            f"QLineEdit#lxDlgInput, QPlainTextEdit#lxDlgInput {{ background: {t('dlg_input_bg')};"
            f" border: 1px solid {t('dlg_input_border')}; border-radius: 10px; color: {t('dlg_title')};"
            f" font-size: 13px; }}"
            f"QLineEdit#lxDlgInput {{ padding: 0 12px; min-height: 32px; font-family: {UI_CSS}; }}"
            f"QLineEdit#lxDlgInput[cmd=\"true\"] {{ font-family: {MONO_CSS}; }}"
            f"QPlainTextEdit#lxDlgInput {{ padding: 8px 10px; font-family: {MONO_CSS}; }}"
            f"QLineEdit#lxDlgInput:focus, QPlainTextEdit#lxDlgInput:focus {{"
            f" border: 1px solid {t('dlg_input_focus')}; }}"
            + dialogs.segment_qss("cmdScope") +
            f"QLabel#cmdNote {{ color: {t('dlg_secondary_text')}; font-size: 12px; }}"
            f"QLabel#cmdError {{ color: {t('dlg_err_fg')}; font-size: 12px; }}")
        col = QVBoxLayout(self.body)
        col.setContentsMargins(24, 16, 24, 12)
        col.setSpacing(6)

        def field(text):
            lab = QLabel(text)
            lab.setObjectName("cmdField")
            col.addWidget(lab)

        field("名字（打 / 后面那段）")
        self.name_edit = QLineEdit(name)
        self.name_edit.setObjectName("lxDlgInput")
        self.name_edit.setProperty("cmd", True)
        self.name_edit.setPlaceholderText("review")
        col.addWidget(self.name_edit)
        field("一句话说明（列表里显示）")
        self.desc_edit = QLineEdit(description)
        self.desc_edit.setObjectName("lxDlgInput")
        self.desc_edit.setPlaceholderText("检查改动，只列问题不改代码")
        col.addWidget(self.desc_edit)
        field("发出去的内容")
        self.body_edit = QPlainTextEdit(body)
        self.body_edit.setObjectName("lxDlgInput")
        self.body_edit.setMinimumHeight(140)
        self.body_edit.setPlaceholderText("检查 $ARGUMENTS 这次的改动：……")
        col.addWidget(self.body_edit)

        scope_row = QHBoxLayout()
        scope_row.setSpacing(0)
        lab = QLabel("存到　")
        lab.setObjectName("cmdField")
        scope_row.addWidget(lab)
        self.scope_mine = QPushButton("我的（所有项目）")
        self.scope_project = QPushButton("本项目")
        self._scope = QButtonGroup(self)
        for b in (self.scope_mine, self.scope_project):
            b.setObjectName("cmdScope")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self._scope.addButton(b)
            scope_row.addWidget(b)
        dialogs.mark_segments([self.scope_mine, self.scope_project])
        has_project = bool(sc.project_dir(project))
        self.scope_project.setEnabled(has_project)
        if not has_project:
            scope_row.addSpacing(10)
            note = QLabel("现在没有打开项目，只能存到我的")
            note.setObjectName("cmdNote")
            scope_row.addWidget(note)
        scope_row.addStretch(1)
        (self.scope_project if source == sc.SOURCE_PROJECT and has_project else self.scope_mine).setChecked(True)
        col.addLayout(scope_row)
        self.error = QLabel("")
        self.error.setObjectName("cmdError")
        self.error.setWordWrap(True)
        col.addWidget(self.error)

        self.add_button("取消", dialogs.SECONDARY, self.reject)
        self.add_button("保存", dialogs.PRIMARY, self._save, default=True)
        (self.body_edit if name else self.name_edit).setFocus()

    def source(self) -> str:
        return sc.SOURCE_PROJECT if self.scope_project.isChecked() else sc.SOURCE_MINE

    def _save(self):
        try:
            self.saved_path = sc.save(self.name_edit.text(), self.desc_edit.text(),
                                      self.body_edit.toPlainText(), self.source(),
                                      project=self.project, replace=self.editing)
        except (ValueError, OSError) as e:
            self.error.setText(str(e))
            return
        self.accept()

    def saved_name(self) -> str:
        return self.name_edit.text().strip()


def open_command_dialog(parent, **kwargs) -> str:
    """弹「新建 / 编辑命令」；存好了返回命令名，取消返回空串。"""
    dlg = CommandDialog(parent, **kwargs)
    ok = dlg.exec() == dialogs.QDialog.Accepted
    name = dlg.saved_name() if ok else ""
    dlg.deleteLater()
    return name


class SlashCommandsMixin:
    """ChatUI 混入：输入框开头打 / 弹列表、执行内置命令、展开自定义命令。"""

    # ── 浮窗 ──

    def _build_slash_menu(self):
        self._slash_menu = SlashMenu(self)
        self._slash_menu.activated.connect(self._slash_activate)
        self._slash_menu.hide()
        self._compacting = set()            # 正在 /compact 的会话
        self.bridge.slash_compact_done.connect(self._on_compact_done)
        self._style_slash_menu()

    def _style_slash_menu(self):
        if not hasattr(self, "_slash_menu"):
            return
        t = self._t
        self._slash_menu.apply_palette({
            "bg": t("mv_card_bg"), "border": t("mv_chip_border"), "hover": t("mv_header_bg"),
            "sel": t("mv_indigo_soft"), "text": t("mv_text"), "dim": t("mv_text_sec"),
            "muted": t("text_muted") if self.theme == "dark" else t("mv_text_sec"),
            "accent": t("mv_indigo"), "line": t("mv_card_border"),
            "proj_text": t("badge_done_text"), "proj_bg": t("badge_done_bg"),
            "proj_border": t("badge_done_border"),
        })

    def _slash_prefix(self):
        """光标还在开头那个 /名字 里时返回已经打的名字（可能是空串），否则 None。"""
        text = self.entry.toPlainText()
        pos = self.entry.textCursor().position()
        if not text.startswith("/") or pos < 1:
            return None
        typed = text[1:pos]
        if any(ch.isspace() for ch in typed) or "/" in typed:
            return None
        return typed

    def _check_slash_command(self):
        if not hasattr(self, "_slash_menu"):
            return
        prefix = self._slash_prefix()
        if prefix is None:
            self._slash_menu.hide()
            return
        self._slash_menu.set_items(prefix, sc.matching(prefix))
        self._slash_menu.show()
        self._position_slash_menu()
        # 输入框高度跟着字数变、窗口刚出来时布局还没定：下一轮事件里再对齐一次
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, self, self._reposition_slash_menu)

    def _reposition_slash_menu(self):
        if getattr(self, "_slash_menu", None) is not None and self._slash_menu.isVisible():
            self._position_slash_menu()

    def _position_slash_menu(self):
        menu = self._slash_menu
        frame = getattr(self, "input_container", self.entry)
        width = min(MENU_WIDTH, frame.width())
        menu.setFixedWidth(width)
        # 刚换完行、还没排过版：先让布局算一遍，它会把浮窗定成内容要的高度（变多变少都跟着），
        # 下面才能按真实高度贴着输入框上沿放
        menu.layout().activate()
        top_left = frame.mapTo(self, QPoint(0, 0))
        y = top_left.y() - menu.height() - 6
        menu.move(top_left.x(), max(0, y))
        menu.raise_()

    def _handle_slash_keys(self, event) -> bool:
        """输入框按键：列表开着时 ↑ ↓ / Tab / Enter / Esc 归列表。处理掉返回 True。"""
        menu = getattr(self, "_slash_menu", None)
        if menu is None or not menu.isVisible():
            return False
        key = event.key()
        if key == Qt.Key_Up:
            menu.move_sel(-1)
            return True
        if key == Qt.Key_Down:
            menu.move_sel(1)
            return True
        if key == Qt.Key_Escape:
            menu.hide()
            return True
        if key == Qt.Key_Tab:
            cur = menu.current()
            if isinstance(cur, sc.Command):
                self._set_entry_text(f"/{cur.name} ")
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers() & Qt.ShiftModifier:
            self._slash_activate(menu.current())
            return True
        return False

    def _set_entry_text(self, text):
        from PySide6.QtGui import QTextCursor
        self.entry.setPlainText(text)
        cur = self.entry.textCursor()
        cur.movePosition(QTextCursor.End)
        self.entry.setTextCursor(cur)

    def _slash_activate(self, payload):
        """列表里选了一项：内置命令直接执行；要参数的自定义命令补成「/名字 」等你接着打；
        其余发出去。没匹配上（None）照原样发。"""
        self._slash_menu.hide()
        if payload == NEW:
            prefix = self._slash_menu.prefix
            self._open_command_dialog(name=prefix if not sc.validate_name(prefix) else "")
            return
        if isinstance(payload, sc.Command):
            if payload.source != sc.SOURCE_BUILTIN and sc.ARGS_TOKEN in payload.body:
                self._set_entry_text(f"/{payload.name} ")
                return
            self._set_entry_text(f"/{payload.name}")
        self._send_message()

    # ── 发送前：认出命令 ──

    def _resolve_slash_input(self, text: str):
        """发送前看输入是不是命令。内置：("builtin", 名字, 参数)；自定义：("custom", 展开后的全文,
        气泡标签)；不是命令（或没这个命令）返回 None，照原样发。"""
        parts = sc.split_input(text)
        if parts is None:
            return None
        cmd = sc.find(parts[0])
        if cmd is None:
            return None
        if cmd.source == sc.SOURCE_BUILTIN:
            return "builtin", cmd.name, parts[1]
        return "custom", sc.expand(cmd, parts[1]), sc.display_label(cmd.name, parts[1])

    # ── 内置命令 ──

    def _run_builtin(self, name: str, args: str = "") -> bool:
        """执行内置命令。执行了返回 True（输入框清掉）；没执行（比如正在干活不能压）返回 False。"""
        from .. import session as _session
        from .. import permission_modes as _pm
        sess = _session.get_active()
        if name == "compact":
            return self._compact_now(sess)
        if name == "clear":
            self._new_chat()
            return True
        if name == "plan":
            self._choose_mode(_pm.PLAN)
            return True
        if name == "act":
            self._choose_mode(_pm.normalize(getattr(sess, "permission_mode", _pm.DEFAULT)))
            return True
        if name == "help":
            self._clear_empty_state()
            self.chat_area.notice(sc.help_text())
            self._scroll_to_bottom()
            return True
        return False

    def _compact_now(self, sess) -> bool:
        from ..streaming import HISTORY_KEEP_RECENT
        if getattr(sess, "is_generating", False):
            self._show_toast("灵犀正在干活，这一轮做完再 /compact", 2500)
            return False
        if sess in self._compacting:
            self._show_toast("正在压缩上下文，稍等一下", 2000)
            return False
        history = list(sess.chat_history)
        if len(history) - HISTORY_KEEP_RECENT <= 1:
            self._show_toast("对话还很短，没什么可压的", 2500)
            return True
        self._compacting.add(sess)
        self._show_toast("正在压缩上下文…", 2500)
        from .. import paths as _paths
        from .. import session as _session
        root = _paths.get_data_dir()

        def work():
            _paths.set_data_dir(root)
            _session.bind_thread(sess)
            try:
                from ..streaming import compact_now
                result = compact_now(history)
            except Exception as e:          # noqa: BLE001  结果交回主线程如实说
                result = e
            finally:
                _session.unbind_thread()
                _paths.set_data_dir(None)
            self.bridge.slash_compact_done.emit(sess, result)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _on_compact_done(self, sess, result):
        self._compacting.discard(sess)
        from .. import session as _session
        stopped = getattr(sess, "hook_stop", None)
        if stopped and not getattr(sess, "is_generating", False):
            # 压缩上下文前的钩子 {"continue": false}：这次 /compact 取消了
            sess.hook_stop = None
            from .. import hooks as _hooks
            self._show_toast(f"压缩取消了：{_hooks.stop_text(stopped)}", 4000)
            return
        if isinstance(result, Exception) or not result or not result[0]:
            self._show_toast("压缩没成功（模型没返回摘要），对话没动", 3500)
            return
        dropped, before, after = result
        if sess is _session.get_active():
            self.chat_area.notice(
                f"已压缩：前 {dropped} 条 → 摘要（约 {before / 1000:.1f}k → {after / 1000:.1f}k token）。"
                "之后发给模型的是摘要加后面的对话，界面上的记录不变。")
            self._scroll_to_bottom()
        else:
            self._show_toast("后台那个对话的上下文压缩好了", 2500)

    # ── 新建 / 存成命令 ──

    def _open_command_dialog(self, **kwargs) -> str:
        from .. import session as _session
        name = open_command_dialog(self, project=_session.current_project() or None, **kwargs)
        if name:
            self._show_toast(f"已存成 /{name}，打 / 就能用", 2500)
        return name

    def _on_user_save_command(self, index):
        """消息气泡上「存成命令」：内容填好（这条消息原文），起个名字就行。"""
        msg = self._human_at(index)
        if msg is None:
            return
        self._open_command_dialog(body=self._user_message_text(msg))
