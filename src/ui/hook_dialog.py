"""「新建 / 编辑钩子」对话框（设计稿「钩子」③ 右边那张）。

什么时候跑（Claude Code 同名的九个时机 + 灵犀原来的五个）· 只对这些工具 / 文件 / 命令 · 名字 · 运行 ·
超时 · 脚本出错 / 超时时（拦不了的时机灰掉）· 存到。保存时直接写配置文件
（hooks.save_hook），不等设置的「保存」；出错（命令空、没打开项目却选了本项目）留在对话框里说原因。
"""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from . import dialogs
from ._base import BASE_DIR
from .fonts import MONO_CSS, UI_CSS
from .. import hooks
from ..control import edit_forms as ef

class HookDialog(dialogs.CardDialog):
    def __init__(self, parent=None, *, project=None, editing: hooks.Hook | None = None):
        title = "编辑钩子" if editing is not None else "新建钩子"
        super().__init__(parent, title=title, width=560,
                         hint=ef.HOOK_HINT)
        self.project = project
        self.editing = editing
        self.saved_path = ""
        t = dialogs.tok
        arrow = os.path.join(BASE_DIR, "icons", "chevron_down.svg").replace(os.sep, "/")
        self.body.setStyleSheet(
            "QLabel { background: transparent; }"
            f"QLabel#hookField {{ font-family: {UI_CSS}; font-size: 12px; color: {t('dlg_body')}; }}"
            f"QLineEdit#lxDlgInput {{ background: {t('dlg_input_bg')}; border: 1px solid {t('dlg_input_border')};"
            f" border-radius: 10px; color: {t('dlg_title')}; font-size: 13px; padding: 0 12px; min-height: 32px;"
            f" font-family: {UI_CSS}; }}"
            f"QLineEdit#lxDlgInput[mono=\"true\"] {{ font-family: {MONO_CSS}; }}"
            f"QLineEdit#lxDlgInput:focus {{ border: 1px solid {t('dlg_input_focus')}; }}"
            f"QLineEdit#lxDlgInput:disabled {{ color: {t('dlg_secondary_border')}; }}"
            f"QComboBox {{ background: {t('dlg_input_bg')}; border: 1px solid {t('dlg_input_border')};"
            f" border-radius: 10px; padding: 0 12px; min-height: 32px; color: {t('dlg_title')}; font-size: 13px; }}"
            f"QComboBox:focus {{ border: 1px solid {t('dlg_input_focus')}; }}"
            f"QComboBox::drop-down {{ border: none; width: 28px; }}"
            f"QComboBox::down-arrow {{ image: url({arrow}); width: 12px; height: 12px; }}"
            + dialogs.segment_qss("hookSeg") +
            f"QLabel#hookNote {{ color: {t('dlg_secondary_text')}; font-size: 12px; }}"
            f"QLabel#hookError {{ color: {t('dlg_err_fg')}; font-size: 12px; }}")
        col = QVBoxLayout(self.body)
        col.setContentsMargins(24, 16, 24, 12)
        col.setSpacing(6)

        def field(text):
            lab = QLabel(text)
            lab.setObjectName("hookField")
            col.addWidget(lab)
            return lab

        def line(text="", placeholder="", mono=False):
            e = QLineEdit(text)
            e.setObjectName("lxDlgInput")
            e.setPlaceholderText(placeholder)
            if mono:
                e.setProperty("mono", True)
            col.addWidget(e)
            return e

        words = ef.HOOK_WORDS
        field(words["event"])
        self.event_box = QComboBox()
        for text, ev in ef.HOOK_EVENTS:
            self.event_box.addItem(text, ev)
        col.addWidget(self.event_box)
        self.event_note = QLabel("")
        self.event_note.setObjectName("hookNote")
        self.event_note.setWordWrap(True)
        col.addWidget(self.event_note)
        self.match_label = field("")
        self.match_edit = line(mono=True)
        field(words["name"])
        self.name_edit = line(placeholder=words["name_hint"])
        field(words["run"])
        self.run_edit = line(mono=True)

        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel(words["timeout"])
        lab.setObjectName("hookField")
        row.addWidget(lab)
        self.timeout_edit = QLineEdit(str(hooks.DEFAULT_TIMEOUT))
        self.timeout_edit.setObjectName("lxDlgInput")
        self.timeout_edit.setFixedWidth(72)
        row.addWidget(self.timeout_edit)
        lab = QLabel(words["unit"])
        lab.setObjectName("hookField")
        row.addWidget(lab)
        row.addStretch(1)
        col.addLayout(row)

        self.err_label = field("脚本出错 / 超时时")
        self.err_allow, self.err_block = self._seg(col, (words["allow"], words["block"]))
        field(words["scope"])
        has_project = bool(hooks.project_path(project))
        self.scope_mine, self.scope_project = self._seg(
            col, ef.SCOPE_WORDS, note="" if has_project else ef.ONLY_MINE)
        self.scope_project.setEnabled(has_project)

        self.error = QLabel("")
        self.error.setObjectName("hookError")
        self.error.setWordWrap(True)
        col.addWidget(self.error)

        h = editing
        if h is not None:
            self.event_box.setCurrentIndex(hooks.EVENTS.index(h.event))
            self.match_edit.setText(" | ".join(h.match))
            self.name_edit.setText(h.name)
            self.run_edit.setText(h.run)
            self.timeout_edit.setText(str(h.timeout))
        (self.err_block if h is not None and h.on_error == hooks.ON_ERROR_BLOCK else self.err_allow).setChecked(True)
        in_project = (h.scope == hooks.SCOPE_PROJECT) if h is not None else True
        (self.scope_project if in_project and has_project else self.scope_mine).setChecked(True)
        self.event_box.currentIndexChanged.connect(lambda _i: self._sync_event())
        self._sync_event()

        self.add_button("取消", dialogs.SECONDARY, self.reject)
        self.add_button("保存", dialogs.PRIMARY, self._save, default=True)
        (self.run_edit if h is not None else self.event_box).setFocus()

    def _seg(self, col, labels, note=""):
        row = QHBoxLayout()
        row.setSpacing(0)
        group = QButtonGroup(self)
        btns = []
        for text in labels:
            b = QPushButton(text)
            b.setObjectName("hookSeg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            group.addButton(b)
            row.addWidget(b)
            btns.append(b)
        dialogs.mark_segments(btns)
        if note:
            row.addSpacing(10)
            lab = QLabel(note)
            lab.setObjectName("hookNote")
            row.addWidget(lab)
        row.addStretch(1)
        col.addLayout(row)
        return btns

    def current_event(self) -> str:      # 不叫 event：那会盖掉 QDialog.event，事件分发就坏了
        return self.event_box.currentData()

    def _sync_event(self):
        about = ef.hook_about(self.current_event())
        self.match_label.setText(about["match_label"])
        self.match_label.setWordWrap(True)
        self.match_edit.setPlaceholderText(about["match_hint"])
        self.match_edit.setEnabled(about["can_match"])
        self.run_edit.setPlaceholderText(about["run_hint"])
        self.event_note.setText(about["note"])
        for w in (self.err_allow, self.err_block):
            w.setEnabled(about["can_block"])
        self.err_label.setText(about["error_label"])

    def scope(self) -> str:
        return hooks.SCOPE_PROJECT if self.scope_project.isChecked() else hooks.SCOPE_MINE

    def build_hook(self) -> hooks.Hook:
        return ef.build_hook(
            event=self.current_event(), run=self.run_edit.text(), name=self.name_edit.text(), match=self.match_edit.text(),
            timeout=self.timeout_edit.text(), on_error=hooks.ON_ERROR_BLOCK if self.err_block.isChecked() else hooks.ON_ERROR_ALLOW,
            scope=self.scope(), enabled=self.editing.enabled if self.editing is not None else True)

    def _save(self):
        try:
            hook = self.build_hook()
            self.saved_path = hooks.save_hook(hook, self.scope(), self.project, replace=self.editing)
        except (ValueError, OSError) as e:
            self.error.setText(str(e))
            return
        self.accept()


def open_hook_dialog(parent, *, project=None, editing=None) -> str:
    """弹「新建 / 编辑钩子」；存好了返回写进的配置文件，取消返回空串。"""
    if dialogs.page is not None:
        return dialogs.page.settings.edit_hook(project=project, editing=editing)
    dlg = HookDialog(parent, project=project, editing=editing)
    ok = dlg.exec() == dialogs.QDialog.Accepted
    path = dlg.saved_path if ok else ""
    dlg.deleteLater()
    return path
