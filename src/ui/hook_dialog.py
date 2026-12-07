"""「新建 / 编辑钩子」对话框（设计稿「钩子」③ 右边那张）。

什么时候跑 · 只对这些文件 / 命令 · 名字 · 运行 · 超时 · 脚本出错 / 超时时 · 存到。保存时直接写配置文件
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

_MATCH_LABELS = {
    hooks.AFTER_EDIT: ("只对这些文件（留空 = 全部；多个用 | 隔开）", "*.py"),
    hooks.BEFORE_COMMAND: ("只对这些命令（留空 = 全部；写命令开头，多个用 | 隔开）", "pip install*"),
}
_RUN_PLACEHOLDERS = {
    hooks.AFTER_EDIT: "ruff format {file}",
    hooks.BEFORE_COMMAND: "python .lingxi/hooks/no_global_pip.py",
    hooks.BEFORE_FINISH: "pytest -q",
    hooks.BEFORE_SEND: "git status --short",
    hooks.AFTER_TURN: "python ~/bin/notify.py",
}


class HookDialog(dialogs.CardDialog):
    def __init__(self, parent=None, *, project=None, editing: hooks.Hook | None = None):
        title = "编辑钩子" if editing is not None else "新建钩子"
        super().__init__(parent, title=title, width=540,
                         hint="退出码 0 通过、2 拦下（错误输出当原因）；{file} 换成改的那个文件")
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
            f"QPushButton#hookSeg {{ background: {t('dlg_secondary_bg')}; color: {t('dlg_body')};"
            f" border: 1px solid {t('dlg_secondary_border')}; padding: 4px 12px; font-size: 12.5px; }}"
            f"QPushButton#hookSeg:checked {{ background: {t('dlg_nav_active_bg')};"
            f" color: {t('dlg_nav_active_text')}; font-weight: 600; }}"
            f"QPushButton#hookSeg:disabled {{ color: {t('dlg_secondary_border')}; }}"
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

        field("什么时候跑")
        self.event_box = QComboBox()
        for ev in hooks.EVENTS:
            self.event_box.addItem(hooks.EVENT_LABELS[ev], ev)
        col.addWidget(self.event_box)
        self.match_label = field("")
        self.match_edit = line(mono=True)
        field("名字（列表里显示）")
        self.name_edit = line(placeholder="格式化")
        field("运行")
        self.run_edit = line(mono=True)

        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel("超时")
        lab.setObjectName("hookField")
        row.addWidget(lab)
        self.timeout_edit = QLineEdit(str(hooks.DEFAULT_TIMEOUT))
        self.timeout_edit.setObjectName("lxDlgInput")
        self.timeout_edit.setFixedWidth(72)
        row.addWidget(self.timeout_edit)
        lab = QLabel("秒")
        lab.setObjectName("hookField")
        row.addWidget(lab)
        row.addStretch(1)
        col.addLayout(row)

        field("脚本出错 / 超时时")
        self.err_allow, self.err_block = self._seg(col, ("放行并提示", "拦下"))
        field("存到")
        self.scope_mine, self.scope_project = self._seg(col, ("我的（所有项目）", "本项目"))
        has_project = bool(hooks.project_path(project))
        self.scope_project.setEnabled(has_project)
        if not has_project:
            self.scope_project.setToolTip("现在没有打开项目")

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

    def _seg(self, col, labels):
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
        row.addStretch(1)
        col.addLayout(row)
        return btns

    def current_event(self) -> str:      # 不叫 event：那会盖掉 QDialog.event，事件分发就坏了
        return self.event_box.currentData()

    def _sync_event(self):
        ev = self.current_event()
        label, placeholder = _MATCH_LABELS.get(ev, ("这个时机没有匹配：每次都跑", ""))
        self.match_label.setText(label)
        self.match_edit.setPlaceholderText(placeholder)
        self.match_edit.setEnabled(ev in hooks.MATCH_EVENTS)
        self.run_edit.setPlaceholderText(_RUN_PLACEHOLDERS.get(ev, ""))

    def scope(self) -> str:
        return hooks.SCOPE_PROJECT if self.scope_project.isChecked() else hooks.SCOPE_MINE

    def build_hook(self) -> hooks.Hook:
        ev = self.current_event()
        text = self.timeout_edit.text().strip()
        if not text.isdigit() or not 1 <= int(text) <= hooks.MAX_TIMEOUT:
            raise ValueError(f"超时要写 1 到 {hooks.MAX_TIMEOUT} 之间的秒数")
        match = hooks._parse_match(self.match_edit.text()) if ev in hooks.MATCH_EVENTS else ()
        return hooks.Hook(
            event=ev, run=self.run_edit.text().strip(), name=self.name_edit.text().strip()[:hooks.NAME_MAX],
            match=match, timeout=int(text),
            on_error=hooks.ON_ERROR_BLOCK if self.err_block.isChecked() else hooks.ON_ERROR_ALLOW,
            enabled=self.editing.enabled if self.editing is not None else True,
            scope=self.scope())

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
    dlg = HookDialog(parent, project=project, editing=editing)
    ok = dlg.exec() == dialogs.QDialog.Accepted
    path = dlg.saved_path if ok else ""
    dlg.deleteLater()
    return path
