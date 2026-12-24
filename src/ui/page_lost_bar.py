"""网页版（--web-chat）对话页面没了的时候顶上的那一条。备用的 Qt 卡显示在它下面，见 card_host._use_spare_cards。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton


class PageLostBar(QFrame):
    """对话页面没了的时候顶上的一条：说清楚怎么回事，能重新加载、能停止。Qt 卡显示在它下面。"""

    def __init__(self, t, on_reload, on_stop):
        super().__init__()
        self.setObjectName("pageLostBar")
        self._t = t
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 8, 8, 8)
        row.setSpacing(8)
        self.text = QLabel("对话页面没有响应。要你确认的先在这里点，正在跑的可以停止。")
        self.text.setWordWrap(True)
        row.addWidget(self.text, 1)
        self.reload_btn, self.stop_btn = QPushButton("重新加载"), QPushButton("停止")
        for btn, run in ((self.reload_btn, on_reload), (self.stop_btn, on_stop)):
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setMinimumHeight(28)
            btn.clicked.connect(lambda _=False, run=run: run())
            row.addWidget(btn)
        self.apply_theme()

    def apply_theme(self):
        t = self._t
        self.setStyleSheet(
            f"QFrame#pageLostBar {{ background: {t('badge_warn_bg')}; border: 1px solid {t('badge_warn_border')};"
            f"  border-radius: 10px; }}"
            f"QLabel {{ color: {t('badge_warn_text')}; font-size: 12.5px; background: transparent; }}"
            f"QPushButton {{ background: {t('input_bg')}; color: {t('text')}; border: 1px solid {t('input_border')};"
            f"  border-radius: 7px; padding: 0 12px; font-size: 12.5px; }}"
            f"QPushButton:hover {{ background: {t('history_hover_bg')}; }}")
