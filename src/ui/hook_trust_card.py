"""「这个项目带了钩子，要运行吗？」卡的 Qt 画法（设计稿「钩子」②）。

项目里的 .lingxi/hooks.json 可能是别人写的（clone 下来的仓库），钩子会在你的电脑上直接运行命令，
所以第一次要用到时先问：
- 信任并运行：记在这个项目上（hooks.json 内容变了会再问一次）；
- 这次不运行（Esc）：只跳过这次会话，下次打开还会问；
- 查看 hooks.json：在右边的文件面板里打开，卡片留着。
和确认卡同一个位置、同一套样式；点了以后怎么算在 control/cards.py。不设 Enter 快捷键：信任要你看清楚再点。
"""
from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from ..control.card_view import describe
from .fonts import MONO_CSS


class HookTrustCardMixin:
    """ChatUI 混入。"""

    def _build_hook_trust_bar(self):
        bar = QFrame()
        bar.setObjectName("hookTrustBar")
        bar.setVisible(False)
        bar.setFixedWidth(920)   # _resize_input_container 同步
        v = QVBoxLayout(bar)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self._hook_trust_icon = QLabel()
        self._hook_trust_icon.setFixedSize(16, 16)
        self._hook_trust_title = QLabel()
        self._hook_trust_title.setObjectName("hookTrustTitle")
        badge = QLabel("需要确认")
        badge.setObjectName("hookTrustBadge")
        title_row.addWidget(self._hook_trust_icon)
        title_row.addWidget(self._hook_trust_title, 1)
        title_row.addWidget(badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        v.addLayout(title_row)

        sub = self._hook_trust_sub = QLabel()
        sub.setObjectName("hookTrustDim")
        sub.setWordWrap(True)
        v.addWidget(sub)

        self._hook_trust_list = QWidget()
        self._hook_trust_list_lay = QVBoxLayout(self._hook_trust_list)
        self._hook_trust_list_lay.setContentsMargins(0, 2, 0, 2)
        self._hook_trust_list_lay.setSpacing(6)
        v.addWidget(self._hook_trust_list)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(10)
        hint = self._hook_trust_hint = QLabel()
        hint.setObjectName("hookTrustDim")
        hint.setWordWrap(True)                   # 窄窗口里换行，不被按钮挤掉半句
        hint.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        btn_row.addWidget(hint, 1)

        def _btn(text, name, slot):
            b = QPushButton(text)
            b.setObjectName(name)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(32)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            btn_row.addWidget(b)
            return b

        self._hook_trust_view_btn = _btn("查看 hooks.json", "hookTrustBtn", lambda: self._cards.view_hooks_file())
        self._hook_trust_skip_btn = _btn("这次不运行", "hookTrustBtn", lambda: self._resolve_hook_trust("skip"))
        self._hook_trust_ok_btn = _btn("信任并运行", "hookTrustPrimary", lambda: self._resolve_hook_trust("trust"))
        v.addLayout(btn_row)

        bar.installEventFilter(self)
        bar.setFocusPolicy(Qt.StrongFocus)
        self.hook_trust_bar = bar
        self._style_hook_trust_bar()

    def _style_hook_trust_bar(self):
        if not hasattr(self, "hook_trust_bar"):
            return
        t = self._t
        accent = t("send_active_bg")
        border = t("input_border")
        text, dim = t("text"), t("text_dim")
        self.hook_trust_bar.setStyleSheet(
            f"QFrame#hookTrustBar {{ background: {t('input_bg')}; border: 1px solid {border}; border-radius: 12px; }}"
            f"QLabel#hookTrustTitle {{ color: {text}; font-size: 14px; font-weight: 600; background: transparent; }}"
            f"QLabel#hookTrustBadge {{ background: {t('badge_warn_bg')}; color: {t('badge_warn_text')};"
            f"  border: 1px solid {t('badge_warn_border')}; border-radius: 9px; padding: 1px 9px; font-size: 12px; }}"
            f"QLabel#hookTrustDim {{ color: {dim}; font-size: 12px; background: transparent; }}"
            f"QFrame#hookTrustRow {{ border: 1px solid {border}; border-radius: 8px; background: transparent; }}"
            f"QLabel#hookTrustEvent {{ color: {accent}; background: {t('ask_sel_bg')}; border-radius: 5px;"
            f"  padding: 0 6px; font-size: 11px; }}"
            f"QLabel#hookTrustName {{ color: {text}; font-size: 12.5px; background: transparent; }}"
            f"QLabel#hookTrustRun {{ color: {text}; font-family: {MONO_CSS}; font-size: 12px; background: transparent; }}"
            f"QPushButton#hookTrustBtn {{ background: transparent; color: {dim}; border: 1px solid {border};"
            f"  border-radius: 8px; padding: 0 16px; font-size: 13px; }}"
            f"QPushButton#hookTrustBtn:hover {{ background: {t('history_hover_bg')}; color: {text}; }}"
            f"QPushButton#hookTrustPrimary {{ background: {accent}; color: {t('send_text')}; border: none;"
            f"  border-radius: 8px; padding: 0 18px; font-size: 13px; font-weight: 600; }}"
            f"QPushButton#hookTrustPrimary:hover {{ background: {t('send_active_hover')}; }}"
        )
        icon = self._svg_icon("anchor.svg", t("badge_warn_text"))
        if not icon.isNull():
            self._hook_trust_icon.setPixmap(icon.pixmap(QSize(16, 16)))

    # ── 画 ──

    def _draw_hooks_trust_card(self, card):
        view = describe(card)
        self._hook_trust_title.setText(view["title"])
        self._hook_trust_sub.setText(view["desc"])
        self._hook_trust_hint.setText(view["hint"])
        self._fill_hook_trust_rows(view["rows"], view["more"])
        self.hook_trust_bar.setVisible(True)
        self._give_keyboard(self.hook_trust_bar)

    def _fold_hooks_trust_card(self):
        self.hook_trust_bar.setVisible(False)

    def _fill_hook_trust_rows(self, rows, more_text=""):
        lay = self._hook_trust_list_lay
        while lay.count():
            w = lay.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for item in rows:
            row = QFrame()
            row.setObjectName("hookTrustRow")
            h = QHBoxLayout(row)
            h.setContentsMargins(12, 6, 12, 6)
            h.setSpacing(10)
            # 名字和命令来自别人的仓库：默认的 AutoText 会把像 HTML 的内容当富文本画，命令写成
            # 「<title>nul 偷跑的 & rem </title>pytest -q」时卡上只剩 pytest -q，cmd 却照样执行前半截
            ev = QLabel(item.get("label", ""))
            ev.setTextFormat(Qt.PlainText)
            ev.setObjectName("hookTrustEvent")
            h.addWidget(ev, 0, Qt.AlignVCenter)
            name = QLabel(item.get("name", ""))
            name.setTextFormat(Qt.PlainText)
            name.setObjectName("hookTrustName")
            h.addWidget(name, 0, Qt.AlignVCenter)
            run = QLabel(item.get("run", ""))
            run.setTextFormat(Qt.PlainText)
            run.setObjectName("hookTrustRun")
            run.setWordWrap(True)
            run.setTextInteractionFlags(Qt.TextSelectableByMouse)
            h.addWidget(run, 1, Qt.AlignVCenter)
            lay.addWidget(row)
        if more_text:
            more = QLabel(more_text)
            more.setObjectName("hookTrustDim")
            lay.addWidget(more)

    def _handle_hook_trust_keys(self, obj, event) -> bool:
        """卡片上 Esc = 这次不运行。不设 Enter：信任要看清楚再点。"""
        bar = getattr(self, "hook_trust_bar", None)
        if bar is None or obj is not bar or event.type() != event.Type.KeyPress or not bar.isVisible():
            return False
        if event.key() == Qt.Key_Escape:
            self._resolve_hook_trust("skip")
            return True
        return False
