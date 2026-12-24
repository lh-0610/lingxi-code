"""斜杠命令的界面（设计稿「输入框 · 斜杠命令与常用提示」）。

- SlashMenu：输入框开头打 / 时弹在输入框上方的列表，和 @ 文件补全同一种浮窗；
- CommandDialog：新建 / 编辑一个自己的命令（存成 .md 文件）；
什么时候弹、按键、执行内置命令、展开自定义命令发出去在 slash_input.py；命令本身（读文件、展开 $ARGUMENTS、存 / 删）在 src/slash_commands.py。
"""
import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from .. import slash_commands as sc
from . import dialogs
from .fonts import MONO_CSS, UI_CSS
from .slash_input import MAX_ROWS, MENU_WIDTH, NEW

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
