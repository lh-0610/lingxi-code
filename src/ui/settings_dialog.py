"""设置弹窗（窗内卡片：左侧分类导航 + 右侧可滚动表单 + 底部取消 / 保存）。

有哪些页哪些项、怎么读、怎么核对、怎么存，都在 control/settings_form.py（列表在 settings_lists.py，编辑框的规则在 edit_forms.py），
和画在网页里的那版（web_settings.py）共用；这里只管用 Qt 控件画出来。保存后当场生效（config_apply 热更新；只有标题栏要重启）。
外框是 dialogs.CardDialog（设计稿「设置对话框 · 应用内外框」），表单样式设在 self.body 上，配色全取当前主题。
"""
import os
import sys

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QTabWidget, QTextEdit,
    QVBoxLayout, QWidget,
)

from ._base import BASE_DIR, CONFIG_PATH
from ..control import settings_form as form, settings_lists as lists
from . import dialogs
from .fonts import MONO_CSS
from .theme import color as theme_color


def _settings_palette() -> dict:
    """设置相关对话框的配色：全部取当前主题的 token，深浅色跟主窗口一致。"""
    return {
        "bg": theme_color("dlg_bg"),          # 和卡片底色一致（深色下卡片比主窗口亮一档）
        "fg": theme_color("mv_text"),
        "muted": theme_color("mv_text_sec"),
        "border": theme_color("mv_chip_border"),
        "accent": theme_color("mv_indigo"),
        "accent_hover": theme_color("mv_indigo"),
        "on_accent": theme_color("mv_view_bg"),
        "input_bg": theme_color("mv_header_bg"),
        "input_focus_bg": theme_color("mv_card_bg"),
    }

class _NoScrollComboBox(QComboBox):
    """禁止鼠标滚轮改变选择：忽略 wheel 事件并交给父级（让设置页继续滚动），
    避免滚动页面时经过下拉框误改选中项。必须类级重写 wheelEvent——PySide6 的
    C++ 虚函数调不到实例属性覆盖。"""

    def wheelEvent(self, event):
        event.ignore()


class _ResizableTextEdit(QTextEdit):
    """右下角可垂直拖拽改高度，类似 HTML <textarea>。

    鼠标移到右下角 → 光标变上下箭头；按住上下拖 → 改高度（不小于 min_height）。
    坐标用 viewport 尺寸判断（QAbstractScrollArea 的鼠标事件坐标相对 viewport）。
    """
    _GRIP = 16  # 右下角可拖拽区域边长（px）

    def __init__(self, min_height=70, parent=None):
        super().__init__(parent)
        self._min_h = min_height
        self.setFixedHeight(min_height)
        self._resizing = False
        self._start_y = 0
        self._start_h = 0

    def _in_grip(self, pos):
        vp = self.viewport()
        return (pos.x() >= vp.width() - self._GRIP
                and pos.y() >= vp.height() - self._GRIP)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._in_grip(event.position().toPoint()):
            self._resizing = True
            self._start_y = event.globalPosition().toPoint().y()
            self._start_h = self.height()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing:
            dy = event.globalPosition().toPoint().y() - self._start_y
            self.setFixedHeight(max(self._min_h, self._start_h + dy))
            event.accept()
            return
        # 不拖拽时：在 grip 区显示"上下拉伸"光标，其余区域正常文本光标
        cursor = Qt.SizeVerCursor if self._in_grip(event.position().toPoint()) else Qt.IBeamCursor
        self.viewport().setCursor(cursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._resizing:
            self._resizing = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        # 右下角画三条斜纹，提示可拖拽（像 HTML textarea 的手柄）
        from PySide6.QtGui import QColor, QPen
        vp = self.viewport()
        p = QPainter(vp)
        p.setPen(QPen(QColor(140, 140, 140, 150), 1))
        w, h = vp.width(), vp.height()
        for off in (4, 8, 12):
            p.drawLine(w - off, h - 3, w - 3, h - off)
        p.end()


class SettingsDialog(dialogs.CardDialog):
    """直接在 UI 里编辑 config.json。保存后写回文件并热更新（见 config_apply）。

    布局（窗内卡片 800×620）：
      设置                                              ×
      ┌────────┬──────────────────────────────────────┐
      │ 模型   │ 滚动表单（当前分类）                   │
      │ 远程   │                                      │
      │ 知识库 │                                      │
      │ 权限   │                                      │
      │ 高级   │                                      │
      │ roles / logs / config / 关于                  │
      └────────┴──────────────────────────────────────┘
      保存后立即生效                              [取消] [保存]
    """

    def __init__(self, parent=None):
        super().__init__(parent, title="设置", width=800, height=620,
                         hint=form.HINT)
        self._parent_window = parent

        self.config = form.read_disk(CONFIG_PATH)[1] or {}

        self.fields = {}

        root = QHBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 左侧分类导航（设计稿）：页面本身仍放在 QTabWidget 里，只把标签栏藏起来
        nav = QWidget(self.body)
        nav.setObjectName("settingsNav")
        nav.setAttribute(Qt.WA_StyledBackground, True)
        nav.setFixedWidth(168)
        nav_lay = QVBoxLayout(nav)
        nav_lay.setContentsMargins(10, 14, 10, 14)
        nav_lay.setSpacing(2)
        root.addWidget(nav)

        tabs = QTabWidget()
        tabs.setObjectName("settingsTabs")
        tabs.setDocumentMode(True)
        tabs.tabBar().hide()
        self.tabs = tabs

        for page in form.PAGES:
            scroll, layout = self._make_tab()
            self._fill_page(layout, page.blocks)
            layout.addStretch()
            tabs.addTab(scroll, self._settings_icon(page.icon), page.title)

        root.addWidget(tabs, 1)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self.nav_buttons = []
        for i in range(tabs.count()):
            item = QPushButton(tabs.tabText(i), nav)
            item.setObjectName("settingsNavItem")
            item.setCheckable(True)
            item.setCursor(Qt.PointingHandCursor)
            item.setIcon(tabs.tabIcon(i))
            item.setIconSize(QSize(16, 16))
            item.setFixedHeight(36)
            item.setAccessibleName(f"设置分类：{tabs.tabText(i)}")
            item.clicked.connect(lambda _=False, idx=i: self.tabs.setCurrentIndex(idx))
            self._nav_group.addButton(item, i)
            self.nav_buttons.append(item)
            nav_lay.addWidget(item)
        tabs.currentChanged.connect(lambda idx: self.nav_buttons[idx].setChecked(True)
                                    if 0 <= idx < len(self.nav_buttons) else None)
        if self.nav_buttons:
            self.nav_buttons[tabs.currentIndex()].setChecked(True)
        nav_lay.addStretch(1)

        # 目录直达和「关于」不是设置项，收在导航底部，做成安静的小链接
        for what, text, icon, tip in form.LINKS:
            link = QPushButton(text)
            link.setObjectName("settingsNavLink")
            link.setIcon(self._settings_icon(icon))
            link.setIconSize(QSize(14, 14))
            link.setFixedHeight(28)
            if tip:
                link.setToolTip(tip)
            link.setCursor(Qt.PointingHandCursor)
            link.clicked.connect(self._about if what == "about" else lambda _=False, what=what: self._open_path(form.folder(what)))
            nav_lay.addWidget(link)

        self.cancel_btn = self.add_button("取消", dialogs.SECONDARY, self.reject)
        self.save_btn = self.add_button("保存", dialogs.PRIMARY, self._save, default=True)

        self._apply_dialog_style()

    def _fill_page(self, layout, blocks):
        """照 control/settings_form 的清单画一页。"""
        for b in blocks:
            if isinstance(b, form.Title):
                self._add_section(layout, b.text)
            elif isinstance(b, form.Note):
                self._add_hint(layout, b.text)
            elif isinstance(b, form.Card):
                self._add_provider_card(layout, b)
            elif isinstance(b, form.Part):
                {"models": self._add_custom_models_section, "rules": self._add_permission_section, "commands": self._add_commands_section,
                 "hooks": self._add_hooks_section}[b.name](layout)
            else:
                self._add_item(layout, b)

    def _add_item(self, layout, item):
        if item.kind == "bool":
            self._add_bool(layout, item.key, item.label, default=item.default)
        elif item.kind == "pick":
            self._add_combo(layout, item.key, item.label, item.options)
        elif item.kind == "lines":
            self._add_textarea(layout, item.key, item.label, item.hint, min_height=item.height)
        elif item.kind == "folder":
            self._add_path_picker(layout, item.key, item.label, placeholder=item.hint)
        elif item.kind == "vision":
            self._add_vision_model_picker(layout, item)
        else:
            self._add_text(layout, item.key, item.label, item.hint, password=item.kind == "secret", default=item.default)

    @staticmethod
    def _add_hint(layout, text):
        hint = QLabel(text)
        hint.setObjectName("providerCardHint")
        hint.setWordWrap(True)      # 不折行的话长提示会把整页撑出横向滚动条
        layout.addWidget(hint)

    # ── 表单原子 ──

    def _settings_icon(self, filename):
        """渲染设置弹窗底部按钮的单色线性图标。"""
        svg_path = os.path.join(BASE_DIR, "icons", filename)
        if not os.path.exists(svg_path):
            return QIcon()

        normal = theme_color("mv_text_sec")
        active = theme_color("mv_indigo")

        from PySide6.QtSvg import QSvgRenderer

        def _render(color, size=20):
            with open(svg_path, "r", encoding="utf-8") as f:
                svg = f.read().replace("currentColor", color)
            renderer = QSvgRenderer(svg.encode("utf-8"))
            dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
            px = QPixmap(int(size * dpr), int(size * dpr))
            px.fill(Qt.transparent)
            painter = QPainter(px)
            renderer.render(painter)
            painter.end()
            px.setDevicePixelRatio(dpr)
            return px

        icon = QIcon()
        icon.addPixmap(_render(normal), QIcon.Normal)
        icon.addPixmap(_render(active), QIcon.Active)
        # 选中的导航项（checkable 按钮 On 态）用导航高亮色
        on = theme_color("dlg_nav_active_text")
        icon.addPixmap(_render(on), QIcon.Normal, QIcon.On)
        icon.addPixmap(_render(on), QIcon.Active, QIcon.On)
        return icon

    # ── 斜杠命令（设计稿「输入框 · 斜杠命令」④）──────────────────

    def _add_commands_section(self, layout):
        from .. import slash_commands as sc
        bar = QHBoxLayout()
        bar.setSpacing(8)
        new_btn = QPushButton("＋ 新建命令")
        new_btn.setObjectName("ruleRevokeBtn")
        new_btn.setCursor(Qt.PointingHandCursor)
        new_btn.clicked.connect(lambda: self._edit_command(None))
        bar.addWidget(new_btn)
        for text, source in (("打开我的命令文件夹", sc.SOURCE_MINE), ("打开本项目命令文件夹", sc.SOURCE_PROJECT)):
            b = QPushButton(text)
            b.setObjectName("ruleRevokeBtn")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, s=source: self._open_commands_dir(s))
            if source == sc.SOURCE_PROJECT and not sc.project_dir(self._commands_project()):
                b.setEnabled(False)
                b.setToolTip(lists.NO_PROJECT)
            bar.addWidget(b)
        bar.addStretch(1)
        layout.addLayout(bar)
        self._commands_container = QWidget()
        self._commands_layout = QVBoxLayout(self._commands_container)
        self._commands_layout.setContentsMargins(0, 0, 0, 0)
        self._commands_layout.setSpacing(8)
        layout.addWidget(self._commands_container)
        self._refresh_commands_ui()

    @staticmethod
    def _commands_project():
        return lists.current_project()

    def _refresh_commands_ui(self):
        from .. import slash_commands as sc
        while self._commands_layout.count():
            w = self._commands_layout.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        cmds = sc.custom_commands(self._commands_project())
        if not cmds:
            self._add_hint(self._commands_layout, lists.EMPTY["commands"])
            return
        for cmd in cmds:
            self._commands_layout.addWidget(self._build_command_row(cmd))

    def _build_command_row(self, cmd):
        row = QFrame()
        row.setObjectName("providerCard")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)
        name = QLabel(f"/{cmd.name}")
        name.setObjectName("providerCardTitle")
        name.setStyleSheet(f"font-family: {MONO_CSS};")
        name.setMinimumWidth(110)
        lay.addWidget(name)
        desc = QLabel(cmd.description or "（没写说明）")
        desc.setObjectName("providerCardHint")
        desc.setWordWrap(True)
        desc.setToolTip(cmd.path)
        lay.addWidget(desc, 1)
        where = QLabel(lists.where(cmd.source))
        where.setObjectName("providerCardHint")
        lay.addWidget(where)
        for text, slot in (("编辑", lambda _=False, c=cmd: self._edit_command(c)),
                           ("删除", lambda _=False, c=cmd: self._delete_command(c))):
            b = QPushButton(text)
            b.setObjectName("ruleRevokeBtn")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(slot)
            lay.addWidget(b)
        return row

    def _edit_command(self, cmd):
        from .slash_menu import open_command_dialog
        if cmd is None:
            open_command_dialog(self, project=self._commands_project())
        else:
            open_command_dialog(self, name=cmd.name, description=cmd.description, body=cmd.body,
                                source=cmd.source, project=self._commands_project(), editing=cmd)
        self._refresh_commands_ui()

    def _delete_command(self, cmd):
        from .. import slash_commands as sc
        if not dialogs.confirm_danger(self, confirm_text="删除", glyph="trash", **lists.delete_words("commands", cmd)):
            return
        try:
            sc.delete(cmd)
        except (OSError, ValueError) as e:
            dialogs.critical(self, "没删掉", str(e))
        self._refresh_commands_ui()

    def _open_commands_dir(self, source):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        d = lists.make_commands_dir(source, self._commands_project())
        if d:
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    # ── 钩子（设计稿「钩子」③）──────────────────────────────

    def _add_hooks_section(self, layout):
        from .. import hooks
        bar = QHBoxLayout()
        bar.setSpacing(8)
        new_btn = QPushButton("＋ 新建钩子")
        new_btn.setObjectName("ruleRevokeBtn")
        new_btn.setCursor(Qt.PointingHandCursor)
        new_btn.clicked.connect(lambda: self._edit_hook(None))
        bar.addWidget(new_btn)
        for text, scope in (("打开我的配置文件", hooks.SCOPE_MINE), ("打开本项目配置文件", hooks.SCOPE_PROJECT)):
            b = QPushButton(text)
            b.setObjectName("ruleRevokeBtn")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, sc=scope: self._open_hooks_file(sc))
            if scope == hooks.SCOPE_PROJECT and not hooks.project_path(self._commands_project()):
                b.setEnabled(False)
                b.setToolTip(lists.NO_PROJECT)
            bar.addWidget(b)
        bar.addStretch(1)
        layout.addLayout(bar)
        self._hooks_container = QWidget()
        self._hooks_layout = QVBoxLayout(self._hooks_container)
        self._hooks_layout.setContentsMargins(0, 0, 0, 0)
        self._hooks_layout.setSpacing(8)
        layout.addWidget(self._hooks_container)
        self._refresh_hooks_ui()

    def _refresh_hooks_ui(self):
        while self._hooks_layout.count():
            w = self._hooks_layout.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        groups, errors = lists.hook_groups(self._commands_project())
        for problem in errors:
            err = QLabel(f"⚠ {problem}")
            err.setObjectName("providerCardHint")
            err.setStyleSheet(f"color: {theme_color('mv_bad')};")
            err.setWordWrap(True)
            self._hooks_layout.addWidget(err)
        if not groups:
            self._add_hint(self._hooks_layout, lists.EMPTY["hooks"])
        for title, group in groups:
            head = QLabel(title)
            head.setObjectName("providerCardHint")
            self._hooks_layout.addWidget(head)
            for hook in group:
                self._hooks_layout.addWidget(self._build_hook_row(hook))

    def _build_hook_row(self, hook):
        row = QFrame()
        row.setObjectName("providerCard")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)
        switch = QCheckBox()
        switch.setChecked(hook.enabled)
        switch.setCursor(Qt.PointingHandCursor)
        switch.setToolTip(lists.SWITCH_TIP)
        switch.toggled.connect(lambda on, h=hook: self._toggle_hook(h, on))
        lay.addWidget(switch)
        name = QLabel(hook.label)
        name.setObjectName("providerCardTitle")
        name.setMinimumWidth(72)
        lay.addWidget(name)
        run = QLabel(lists.hook_command(hook))
        run.setObjectName("providerCardHint")
        run.setStyleSheet(f"font-family: {MONO_CSS};")
        run.setWordWrap(True)
        run.setToolTip(hook.path)
        lay.addWidget(run, 1)
        where = QLabel(lists.where(hook.scope))
        where.setObjectName("providerCardHint")
        lay.addWidget(where)
        text, failed = lists.hook_last(hook)
        last = QLabel(text)
        last.setObjectName("providerCardHint")
        if failed:
            last.setStyleSheet(f"color: {theme_color('mv_bad')};")
        lay.addWidget(last)
        for label, slot in (("编辑", lambda _=False, h=hook: self._edit_hook(h)),
                            ("删除", lambda _=False, h=hook: self._delete_hook(h))):
            b = QPushButton(label)
            b.setObjectName("ruleRevokeBtn")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(slot)
            lay.addWidget(b)
        return row

    def _toggle_hook(self, hook, on):
        try:
            lists.switch_hook(hook, on)
        except (ValueError, OSError) as e:
            dialogs.critical(self, "没改成", str(e))
            self._refresh_hooks_ui()

    def _edit_hook(self, hook):
        from .hook_dialog import open_hook_dialog
        open_hook_dialog(self, project=self._commands_project(), editing=hook)
        self._refresh_hooks_ui()

    def _delete_hook(self, hook):
        from .. import hooks
        if not dialogs.confirm_danger(self, confirm_text="删除", glyph="trash", **lists.delete_words("hooks", hook)):
            return
        try:
            hooks.delete_hook(hook)
        except (ValueError, OSError) as e:
            dialogs.critical(self, "没删掉", str(e))
        self._refresh_hooks_ui()

    def _open_hooks_file(self, scope):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        try:
            path = lists.make_hooks_file(scope, self._commands_project())
        except OSError as e:
            dialogs.critical(self, "没建好配置文件", str(e))
            return
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ── 权限规则（确认卡上「允许并记住」落盘的那层）──────────────────

    def _add_permission_section(self, layout):
        """列出记住的权限规则，每条可撤销；撤销立即生效，不用重启。"""
        self._rules_container = QWidget()
        self._rules_layout = QVBoxLayout(self._rules_container)
        self._rules_layout.setContentsMargins(0, 0, 0, 0)
        self._rules_layout.setSpacing(8)
        layout.addWidget(self._rules_container)

        self._refresh_rules_ui()

    def _refresh_rules_ui(self):
        from .. import permission_rules as _rules
        while self._rules_layout.count():
            item = self._rules_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        rules = _rules.list_rules()
        if not rules:
            self._add_hint(self._rules_layout, lists.EMPTY["rules"])
            return
        for rule in rules:
            self._rules_layout.addWidget(self._build_rule_row(rule))

    def _build_rule_row(self, rule):
        words = lists.rule_row(rule)
        row = QFrame()
        row.setObjectName("providerCard")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)

        badge = QLabel(words["badge"])
        badge.setObjectName("providerCardHint")
        badge.setFixedWidth(32)
        lay.addWidget(badge)

        value = QLabel(words["value"])
        value.setObjectName("providerCardTitle")
        value.setWordWrap(True)
        value.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(value, 1)

        scope_lbl = QLabel(words["scope"])
        scope_lbl.setObjectName("providerCardHint")
        scope_lbl.setToolTip(words["tip"])
        lay.addWidget(scope_lbl)

        btn = QPushButton("撤销")
        btn.setObjectName("ruleRevokeBtn")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip(lists.REVOKE_TIP)
        btn.clicked.connect(lambda _=False, rid=rule["id"]: self._on_revoke_rule(rid))
        lay.addWidget(btn)
        return row

    def _on_revoke_rule(self, rule_id):
        lists.revoke(rule_id)
        self._refresh_rules_ui()

    def _make_tab(self):
        """建一个可滚动的 tab 页，返回 (外层 scroll widget, 内容 layout)。"""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setObjectName("settingsViewport")   # 背景跟主题（见 _apply_dialog_style）
        page = QWidget()
        page.setObjectName("settingsPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 20, 28, 20)
        layout.setSpacing(18)
        scroll.setWidget(page)
        return scroll, layout

    def _get_nested(self, dotted_key, default=""):
        return form.get_nested(self.config, dotted_key, default)

    def _set_nested(self, dotted_key, value):
        form.set_nested(self.config, dotted_key, value)

    def _add_section(self, layout, title):
        lbl = QLabel(title)
        lbl.setObjectName("settingsSection")
        layout.addWidget(lbl)

    def _add_provider_card(self, layout, block):
        """一家服务商一张卡片：标题 + 说明 + 几项。"""
        card = QFrame()
        card.setObjectName("providerCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)
        title = QLabel(block.title)
        title.setObjectName("providerCardTitle")
        v.addWidget(title)
        if block.hint:
            self._add_hint(v, block.hint)
        for item in block.items:
            self._add_item(v, item)
        if block.note:
            self._add_hint(v, block.note)
        layout.addWidget(card)

    def _add_custom_models_section(self, layout):
        """自定义模型区：列出现有条目 + 添加按钮。

        数据存到 self._custom_models（list of dict），保存时整体写回 config.json
        的 custom_models 字段。保存后热更新，模型菜单里马上就有。
        """
        from .. import config as _cfg
        # 拷贝出来本地编辑，避免直接改 config 模块全局
        self._custom_models = [dict(cm) for cm in (_cfg.CUSTOM_MODELS or [])]

        # 容器：动态摆放每个 model 卡片
        self._custom_container = QWidget()
        self._custom_container_layout = QVBoxLayout(self._custom_container)
        self._custom_container_layout.setContentsMargins(0, 0, 0, 0)
        self._custom_container_layout.setSpacing(8)
        layout.addWidget(self._custom_container)

        # 添加按钮
        add_btn = QPushButton("+ 添加自定义模型")
        add_btn.setObjectName("customModelAddBtn")
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.setMinimumHeight(34)
        add_btn.clicked.connect(self._on_add_custom_model)
        layout.addWidget(add_btn)

        tip = QLabel(form.MODEL_TIP)
        tip.setObjectName("customModelTip")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        self._refresh_custom_models_ui()

    def _refresh_custom_models_ui(self):
        """重新摆放自定义模型卡片到容器里。"""
        # 清空
        while self._custom_container_layout.count():
            item = self._custom_container_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not self._custom_models:
            empty = QLabel(lists.EMPTY["models"])
            empty.setObjectName("providerCardHint")
            empty.setAlignment(Qt.AlignCenter)
            self._custom_container_layout.addWidget(empty)
            return

        for i, cm in enumerate(self._custom_models):
            self._custom_container_layout.addWidget(self._build_custom_model_card(i, cm))

    def _build_custom_model_card(self, index, cm):
        """单个自定义模型的可视化卡片：摘要 + 编辑/删除按钮。"""
        card = QFrame()
        card.setObjectName("providerCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 10, 14, 10)
        v.setSpacing(4)

        # 标题行
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        title = QLabel(cm.get('name', cm.get('model_id', '?')))
        title.setObjectName("providerCardTitle")
        head.addWidget(title, 1)

        edit_btn = QPushButton("编辑")
        edit_btn.setCursor(Qt.PointingHandCursor)
        edit_btn.setFixedHeight(28)
        edit_btn.clicked.connect(lambda _=False, i=index: self._on_edit_custom_model(i))
        head.addWidget(edit_btn)

        del_btn = QPushButton("删除")
        del_btn.setCursor(Qt.PointingHandCursor)
        del_btn.setFixedHeight(28)
        del_btn.clicked.connect(lambda _=False, i=index: self._on_delete_custom_model(i))
        head.addWidget(del_btn)
        v.addLayout(head)

        # 摘要
        info = " · ".join(f"{head}: <code>{word}</code>" if head else word for head, word in lists.model_parts(cm))
        info = f"<span style='color:#888;'>{info}</span>"
        info_lbl = QLabel(info)
        info_lbl.setObjectName("providerCardHint")
        info_lbl.setTextFormat(Qt.RichText)
        info_lbl.setWordWrap(True)
        v.addWidget(info_lbl)

        return card

    def _on_add_custom_model(self):
        cm = self._open_custom_model_editor({})
        if cm:
            self._custom_models.append(cm)
            self._refresh_custom_models_ui()

    def _on_edit_custom_model(self, index):
        if not (0 <= index < len(self._custom_models)):
            return
        cm = self._open_custom_model_editor(self._custom_models[index])
        if cm:
            self._custom_models[index] = cm
            self._refresh_custom_models_ui()

    def _on_delete_custom_model(self, index):
        if not (0 <= index < len(self._custom_models)):
            return
        if dialogs.confirm_danger(self, confirm_text="删除", glyph="trash", **lists.delete_words("models", self._custom_models[index])):
            del self._custom_models[index]
            self._refresh_custom_models_ui()

    def _open_custom_model_editor(self, initial: dict):
        """弹一个小对话框编辑单个自定义模型。返回完整 dict（成功）或 None（取消）。"""
        dlg = _CustomModelEditor(self, initial)
        if dlg.exec() == QDialog.Accepted:
            return dlg.result_data
        return None

    def _add_text(self, layout, key, label_text, placeholder="", password=False, default=""):
        wrapper = QWidget()
        wl = QVBoxLayout(wrapper)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(5)

        lbl = QLabel(label_text)
        lbl.setObjectName("settingsLabel")
        wl.addWidget(lbl)

        edit = QLineEdit()
        # default：config 缺失或为空串时回填的有效默认值。避免用户没填的关键项
        # （如 default_model_id）被空白覆盖保存后跑去吃 config 兜底逻辑
        edit.setText(form.text_of(self.config, key, default))
        edit.setPlaceholderText(placeholder)
        edit.setObjectName("settingsInput")
        edit.setMinimumHeight(32)

        if password:
            edit.setEchoMode(QLineEdit.Password)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            row.addWidget(edit, 1)

            eye = QPushButton("show")
            eye.setObjectName("settingsEye")
            eye.setFixedSize(48, 32)
            eye.setCursor(Qt.PointingHandCursor)
            eye.setCheckable(True)
            eye.setToolTip("显示 / 隐藏")

            def _toggle_eye(checked, e=edit, b=eye):
                e.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
                b.setText("hide" if checked else "show")
            eye.toggled.connect(_toggle_eye)

            row.addWidget(eye)

            row_wrap = QWidget()
            row_wrap.setLayout(row)
            wl.addWidget(row_wrap)
        else:
            wl.addWidget(edit)

        layout.addWidget(wrapper)
        self.fields[key] = edit

    def _add_bool(self, layout, key, label_text, default=False):
        cb = QCheckBox(label_text)
        cb.setObjectName("settingsCheck")
        cb.setChecked(form.bool_of(self.config, key, default))
        cb.setCursor(Qt.PointingHandCursor)
        layout.addWidget(cb)
        self.fields[key] = cb

    def _add_path_picker(self, layout, key, label_text, placeholder="",
                         file_dialog=False, file_filter="所有文件 (*)"):
        """带"浏览"按钮的路径输入。file_dialog=False 选目录，True 选文件。"""
        wrapper = QWidget()
        wl = QVBoxLayout(wrapper)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(5)

        lbl = QLabel(label_text)
        lbl.setObjectName("settingsLabel")
        wl.addWidget(lbl)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        edit = QLineEdit()
        edit.setText(str(self.config.get(key, "")))
        edit.setPlaceholderText(placeholder)
        edit.setObjectName("settingsInput")
        edit.setMinimumHeight(32)
        row.addWidget(edit, 1)

        browse = QPushButton("浏览...")
        browse.setFixedHeight(32)
        browse.setCursor(Qt.PointingHandCursor)

        def _on_browse():
            if file_dialog:
                path, _ = QFileDialog.getOpenFileName(self, label_text, edit.text(), file_filter)
            else:
                path = QFileDialog.getExistingDirectory(self, label_text, edit.text())
            if path:
                edit.setText(path)
        browse.clicked.connect(_on_browse)

        row.addWidget(browse)

        row_wrap = QWidget()
        row_wrap.setLayout(row)
        wl.addWidget(row_wrap)

        layout.addWidget(wrapper)
        self.fields[key] = edit

    def _add_textarea(self, layout, key, label_text, placeholder="", min_height=70):
        wrapper = QWidget()
        wl = QVBoxLayout(wrapper)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(5)

        lbl = QLabel(label_text)
        lbl.setObjectName("settingsLabel")
        wl.addWidget(lbl)

        edit = _ResizableTextEdit(min_height=min_height)
        edit.setPlainText(form.lines_of(self.config, key))
        edit.setPlaceholderText(placeholder)
        edit.setObjectName("settingsInput")
        # 初始高度 + 可拖拽下限都在 _ResizableTextEdit 内部用 min_height 处理了
        wl.addWidget(edit)

        layout.addWidget(wrapper)
        self.fields[key] = edit  # 注意：QTextEdit，保存时要用 toPlainText()

    def _add_vision_model_picker(self, layout, item):
        """图片识别模型下拉：发图时若当前对话模型不是它，会先用它把图转成文字。"""
        wrapper = QWidget()
        wl = QVBoxLayout(wrapper)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(5)

        lbl = QLabel(item.label)
        lbl.setObjectName("settingsLabel")
        wl.addWidget(lbl)

        combo = _NoScrollComboBox()
        combo.setObjectName("settingsInput")
        combo.setMinimumHeight(32)
        for text, value in form.vision_options():
            combo.addItem(text, value)
        combo.setCurrentIndex(max(0, combo.findData(form.vision_of(self.config))))
        wl.addWidget(combo)
        self._add_hint(wl, item.note)

        layout.addWidget(wrapper)
        self.fields["vision_model_id"] = combo

    def _add_combo(self, layout, key, label_text, options):
        """通用下拉框：options = [(显示文字, 值), ...]。嵌套 key 自动走 _get_nested。"""
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(5)

        lbl = QLabel(label_text)
        lbl.setObjectName("settingsLabel")
        wl.addWidget(lbl)

        combo = _NoScrollComboBox()
        combo.setObjectName("settingsInput")
        combo.setMinimumHeight(32)
        for text, val in options:
            combo.addItem(text, val)
        cur = form.raw_of(self.config, key, options[0][1])
        idx = combo.findData(cur)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        wl.addWidget(combo)

        layout.addWidget(wrap)
        self.fields[key] = combo  # _save 里 QComboBox 取 currentData()

    # ── 操作 ──

    def _save(self):
        # 数字先全部核对一遍，填错就停下来说清楚，什么都不写
        numbers, bad = form.numbers({key: self.fields[key].text() for key in form.NUMBERS if key in self.fields})
        if bad:
            dialogs.warning(self, form.BAD_TITLE, form.BAD_TEXT, detail="\n".join(line for _key, line in bad), detail_label=form.BAD_LABEL)
            return

        changes = {}
        for key, widget in self.fields.items():
            if key in numbers:
                changes[key] = numbers[key]
            elif isinstance(widget, QCheckBox):
                changes[key] = widget.isChecked()
            elif isinstance(widget, QComboBox):
                # currentData() 返回我们用 addItem(..., data) 存的值
                changes[key] = widget.currentData() or ""
            elif isinstance(widget, QTextEdit):
                changes[key] = form.split_lines(widget.toPlainText())
            else:
                changes[key] = widget.text().strip()

        def change(data):
            form.put(data, changes)
            data["custom_models"] = [form.clean_model(cm) for cm in self._custom_models]

        # 磁盘上那份没了、读不出来（被占用、正写到一半、手改坏了）：退回打开时读到的那份
        try:
            self.config = form.update(CONFIG_PATH, change, missing=self.config, broken=self.config)
        except Exception as e:
            dialogs.critical(self, "保存失败", "配置没能写入 config.json，请检查文件权限。",
                             detail=str(e))
            return

        self.applied_result = form.apply_now(self.config)
        res = self.applied_result
        if res is None or not res.restart_needed:
            self.accept()   # 主窗口按 applied_result 刷新模型按钮、给个「已生效」的提示
            return
        # 只剩系统标题栏要重启：窗口建的时候就定了
        reply = dialogs.success(
            self, "已保存", "其它改动已经生效。标题栏的改动要重启应用才生效。",
            dialogs.Yes | dialogs.No, dialogs.Yes,
            labels={dialogs.Yes: "立即重启", dialogs.No: "稍后"})
        self.accept()
        if reply == dialogs.Yes:
            import sys
            from PySide6.QtCore import QProcess
            from PySide6.QtWidgets import QApplication
            from .. import single_instance
            # 先让出单实例的名字：新进程起来时旧的还没退，不让出的话它会以为已经开着一个，自己退掉
            single_instance.release()
            try:
                args = [] if getattr(sys, "frozen", False) else list(sys.argv)
                if QProcess.startDetached(sys.executable, args):
                    QApplication.quit()
                    return
            except Exception:
                pass  # 重启失败 → 维持现状，用户手动重启即可
            single_instance.reacquire()

    def _open_path(self, path):
        import subprocess
        if not os.path.exists(path):
            dialogs.warning(self, "找不到", "路径不存在。", detail=path, detail_label="路径")
            return
        try:
            if sys.platform == "win32":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.run(["open", path], check=False, stdin=subprocess.DEVNULL)
            else:
                subprocess.run(["xdg-open", path], check=False,
                               stdin=subprocess.DEVNULL)
        except Exception as e:
            dialogs.critical(self, "打开失败", "没能打开这个路径。", detail=str(e))

    def _about(self):
        from .. import __version__ as _ver
        dialogs.information(
            self, "灵犀 AI 助手",
            "<p style='margin:0 0 10px 0'>多模型 AI 桌面客户端</p>"
            f"<p><b>版本</b>：{_ver}</p>"
            + "".join(f"<p><b>{head}</b>：{text}</p>" for head, text in form.ABOUT) +
            f"<p style='margin-top:12px'><a href='{form.SOURCE_URL}'>GitHub 源码</a></p>",
            rich_text=True, single_ok_label="知道了",
        )

    # ── 样式 ──

    def _apply_dialog_style(self):
        # 配色取当前主题（和主窗口同一套 token）；重启提示用"需要你处理"的琥珀色
        p = _settings_palette()
        bg, fg, muted, border = p["bg"], p["fg"], p["muted"], p["border"]
        accent, accent_hover, on_accent = p["accent"], p["accent_hover"], p["on_accent"]
        input_bg, input_focus_bg = p["input_bg"], p["input_focus_bg"]
        nav_bg = theme_color("dlg_nav_bg")
        nav_active_bg = theme_color("dlg_nav_active_bg")
        nav_active_fg = theme_color("dlg_nav_active_text")
        hover_bg = theme_color("dlg_hover_bg")
        from .fonts import UI_CSS
        check_icon = os.path.join(BASE_DIR, "icons", "check_white.svg").replace("\\", "/")
        arrow_icon = os.path.join(BASE_DIR, "icons", "chevron_down.svg").replace("\\", "/")

        self.body.setStyleSheet(
            f"#lxSheetBody {{ background: transparent; color: {fg}; }}\n"
            f"#settingsNav {{ background: {nav_bg}; border-right: 1px solid {theme_color('dlg_border')};"
            f" border-bottom-left-radius: 15px; }}\n"
            f"#settingsNavItem {{ background: transparent; border: none; border-radius: 8px;"
            f" padding: 0 10px; text-align: left; color: {muted}; font-family: {UI_CSS};"
            f" font-size: 13px; }}\n"
            f"#settingsNavItem:hover {{ background: {hover_bg}; color: {fg}; }}\n"
            f"#settingsNavItem:checked {{ background: {nav_active_bg}; color: {nav_active_fg};"
            f" font-weight: 600; }}\n"
            f"#settingsNavLink {{ background: transparent; border: none; border-radius: 6px;"
            f" padding: 0 8px; text-align: left; color: {muted}; font-family: {UI_CSS};"
            f" font-size: 12px; }}\n"
            f"#settingsNavLink:hover {{ background: {hover_bg}; color: {nav_active_fg}; }}\n"
            f"#settingsSection {{ color: {muted}; font-size: 12px; font-weight: 600;"
            f" letter-spacing: 1px; padding: 6px 0 0 0; }}\n"
            f"#settingsLabel {{ color: {fg}; font-size: 13px; font-weight: 500; }}\n"
            f"#settingsInput {{ background: {input_bg}; border: 1px solid {border};"
            f" border-radius: 6px; padding: 6px 10px; color: {fg}; font-size: 13px;"
            f" font-family: {MONO_CSS}; }}\n"
            f"#settingsInput:focus {{ border-color: {accent}; background: {input_focus_bg}; }}\n"
            # QComboBox（如图片识别模型下拉）的箭头：去掉 Win11 系统默认那个突兀的，
            # 换成跟顶栏模型下拉一致的 chevron_down.svg
            f"QComboBox::drop-down {{ border: none; width: 28px;"
            f" subcontrol-origin: padding; subcontrol-position: top right; }}\n"
            f"QComboBox::down-arrow {{ image: url({arrow_icon});"
            f" width: 14px; height: 14px; margin-right: 8px; }}\n"
            f"QComboBox QAbstractItemView {{ background: {input_focus_bg}; color: {fg};"
            f" border: 1px solid {border}; selection-background-color: {accent};"
            f" selection-color: {on_accent}; outline: none; }}\n"
            f"#settingsEye {{ background: {input_bg}; border: 1px solid {border};"
            f" border-radius: 6px; color: {muted}; font-size: 12px; }}\n"
            f"#settingsEye:checked {{ color: {accent}; }}\n"
            f"#settingsEye:hover {{ border-color: {accent}; }}\n"
            f"#settingsCheck {{ color: {fg}; font-size: 13px; spacing: 8px; }}\n"
            f"#settingsCheck::indicator {{ width: 16px; height: 16px;"
            f" border-radius: 4px; border: 1px solid {border}; background: {input_focus_bg}; }}\n"
            f"#settingsCheck::indicator:hover {{ border-color: {accent}; }}\n"
            f"#settingsCheck::indicator:checked {{ background: {accent}; border-color: {accent};"
            f" image: url(\"{check_icon}\"); }}\n"
            f"#settingsCheck::indicator:checked:hover {{ background: {accent_hover};"
            f" border-color: {accent_hover}; }}\n"
            # ── provider 卡片 + 自定义模型卡片样式 ──
            f"#providerCard {{ background: {input_bg}; border: 1px solid {border};"
            f" border-radius: 8px; }}\n"
            f"#providerCardTitle {{ color: {fg}; font-size: 13px; font-weight: 600;"
            f" background: transparent; padding: 0; }}\n"
            f"#providerCardHint {{ color: {muted}; font-size: 12px;"
            f" background: transparent; padding: 0; }}\n"
            f"#customModelAddBtn {{ background: transparent; border: 1.5px dashed {border};"
            f" border-radius: 8px; padding: 8px; color: {muted}; font-size: 13px; }}\n"
            f"#customModelAddBtn:hover {{ border-color: {accent}; color: {accent};"
            f" background: {input_bg}; }}\n"
            f"#customModelTip {{ color: {muted}; font-size: 12px;"
            f" background: transparent; padding: 4px 2px; }}\n"
            f"#ruleRevokeBtn {{ background: transparent; border: 1px solid {border};"
            f" border-radius: 6px; padding: 5px 12px; color: {muted}; font-size: 12px; }}\n"
            f"#ruleRevokeBtn:hover {{ border-color: {accent}; color: {accent};"
            f" background: {input_bg}; }}\n"
            f"QScrollArea {{ background: {bg}; border: none; }}\n"
            f"#settingsViewport, #settingsPage {{ background: {bg}; }}\n"
            f"QScrollBar:vertical {{ width: 8px; background: transparent; }}\n"
            f"QScrollBar::handle:vertical {{ background: {border};"
            f" border-radius: 4px; min-height: 32px; }}\n"
            f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}\n"
            # 标签栏藏起来了（导航在左边），页面区不要框
            f"QTabWidget#settingsTabs::pane {{ border: none; background: {bg}; }}\n"
        )


class _CustomModelEditor(dialogs.CardDialog):
    """编辑单个自定义模型的小对话框。

    必填：display_name / model_id / protocol
    可选：api_key / base_url / supports_vision / supports_thinking
    取消返回，结果存放在 `result_data`（成功后是完整 dict）。
    """
    def __init__(self, parent, initial: dict):
        super().__init__(parent, title="自定义模型", width=520)
        self.result_data = None
        self._initial = dict(initial or {})     # 编辑器里没有的字段（context_window 等）要原样带回去
        self._parent_window = parent

        root = QVBoxLayout(self.body)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        # 字段
        self.f_name = self._add_row(root, "显示名（顶栏下拉看到的）",
                                    initial.get("name", ""), "GPT-4 Turbo / 我的私有部署")
        self.f_model_id = self._add_row(root, "Model ID（API 调用时的 model 字段）",
                                        initial.get("model_id", ""),
                                        "gpt-4-turbo / claude-sonnet-4 / deepseek-chat ...")

        # protocol 下拉
        proto_wrap = QWidget()
        pwl = QVBoxLayout(proto_wrap)
        pwl.setContentsMargins(0, 0, 0, 0)
        pwl.setSpacing(5)
        pwl.addWidget(self._mk_label("API 协议"))
        self.f_protocol = _NoScrollComboBox()
        for text, value in form.PROTOCOLS:
            self.f_protocol.addItem(text, value)
        # 设当前值
        protocol_val = (initial.get("protocol") or "openai").lower()
        idx = self.f_protocol.findData(protocol_val)
        if idx >= 0:
            self.f_protocol.setCurrentIndex(idx)
        pwl.addWidget(self.f_protocol)
        root.addWidget(proto_wrap)

        self.f_api_key = self._add_row(root, "API Key", initial.get("api_key", ""),
                                       "sk-...", password=True)
        self.f_base_url = self._add_row(root, "Base URL（可选）",
                                        initial.get("base_url", ""),
                                        "https://api.openai.com/v1 / 留空 = 用 SDK 默认")

        # 能力 flags
        flags_wrap = QWidget()
        fwl = QHBoxLayout(flags_wrap)
        fwl.setContentsMargins(0, 0, 0, 0)
        fwl.setSpacing(20)
        self.f_vision = QCheckBox("支持图片输入（视觉）")
        self.f_vision.setChecked(bool(initial.get("supports_vision", False)))
        self.f_thinking = QCheckBox("支持思考模式（reasoning）")
        self.f_thinking.setChecked(bool(initial.get("supports_thinking", False)))
        fwl.addWidget(self.f_vision)
        fwl.addWidget(self.f_thinking)
        fwl.addStretch()
        root.addWidget(flags_wrap)

        root.addStretch()

        self.cancel_btn = self.add_button("取消", dialogs.SECONDARY, self.reject)
        self.save_btn = self.add_button("保存", dialogs.PRIMARY, self._on_save, default=True)

        self._apply_style()

    def _add_row(self, parent_layout, label_text, value, placeholder, password=False):
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(5)
        wl.addWidget(self._mk_label(label_text))
        edit = QLineEdit()
        edit.setText(str(value or ""))
        edit.setPlaceholderText(placeholder)
        edit.setObjectName("settingsInput")
        edit.setMinimumHeight(32)
        if password:
            edit.setEchoMode(QLineEdit.Password)
        wl.addWidget(edit)
        parent_layout.addWidget(wrap)
        return edit

    @staticmethod
    def _mk_label(text):
        lbl = QLabel(text)
        lbl.setObjectName("settingsLabel")
        return lbl

    def _on_save(self):
        try:
            self.result_data = form.build_model(
                self._initial, name=self.f_name.text(), model_id=self.f_model_id.text(), protocol=self.f_protocol.currentData(),
                api_key=self.f_api_key.text(), base_url=self.f_base_url.text(),
                supports_vision=self.f_vision.isChecked(), supports_thinking=self.f_thinking.isChecked())
        except ValueError as e:
            dialogs.warning(self, "缺字段", str(e))
            return
        self.accept()

    def _apply_style(self):
        # 和设置对话框同一套配色
        p = _settings_palette()
        fg, border, accent = p["fg"], p["border"], p["accent"]
        input_bg, input_focus_bg = p["input_bg"], p["input_focus_bg"]
        self.body.setStyleSheet(
            f"#lxSheetBody {{ background: transparent; color: {fg}; }}\n"
            f"#settingsLabel {{ color: {fg}; font-size: 13px; font-weight: 500; }}\n"
            f"#settingsInput {{ background: {input_bg}; border: 1px solid {border};"
            f" border-radius: 6px; padding: 6px 10px; color: {fg}; font-size: 13px;"
            f" font-family: {MONO_CSS}; }}\n"
            f"#settingsInput:focus {{ border-color: {accent}; background: {input_focus_bg}; }}\n"
            f"QComboBox {{ background: {input_bg}; border: 1px solid {border};"
            f" border-radius: 6px; padding: 6px 10px; color: {fg}; font-size: 13px; min-height: 20px; }}\n"
            f"QComboBox:hover {{ border-color: {accent}; }}\n"
            f"QCheckBox {{ color: {fg}; font-size: 13px; spacing: 6px; }}\n"
        )
