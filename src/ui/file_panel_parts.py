"""文件面板里只有 Qt 版才画的几个小控件：标签条、差异正文、浏览器标签上的字和图标（file_panel.py 用）。外壳的后台里没有 Qt，不导入这里。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QTabBar, QWidget

from .fonts import CAPTION, mono_font


class _TabBar(QTabBar):
    """标签条不占满整行（后面紧跟 + 按钮）时，宽度要跟着标签变。标签文字放在标签上的小控件里
    （见 _BrowserTabLabel），它们一变 QTabBar 只重排自己、不通知外层布局，外层还按旧宽度给——
    点 + 加了标签就被挤出滚动箭头、第一个标签被挤到左边看不见（用户实测）。"""
    def tabLayoutChange(self):
        super().tabLayoutChange()
        self.updateGeometry()


def _mix(color: str, base: str, ratio: float) -> QColor:
    """把 color 按 ratio 混进 base：给新增 / 删除行铺一层很淡的同色底。"""
    c, b = QColor(color), QColor(base)
    if not c.isValid() or not b.isValid():
        return QColor(color)
    return QColor(
        round(c.red() * ratio + b.red() * (1 - ratio)),
        round(c.green() * ratio + b.green() * (1 - ratio)),
        round(c.blue() * ratio + b.blue() * (1 - ratio)),
    )


class PaneView(QPlainTextEdit):
    """一个文件的差异正文：只读、不换行（代码行不折），配色由面板按当前主题刷进来。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("filePaneView")
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setFrameShape(QFrame.NoFrame)
        self.setFont(mono_font(CAPTION))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        # 只读浏览区不该抢走输入框的焦点：点了也能继续在对话里打字
        self.setFocusPolicy(Qt.NoFocus)
        # 从回复正文的带行号链接打开时要滚到的行（0 = 不滚）；重画内容后仍然滚到这里
        self.goto_line = 0

    def apply_theme(self, bg: str, fg: str):
        self.setStyleSheet(
            f"QPlainTextEdit#filePaneView {{ background: {bg}; color: {fg};"
            f" border: none; padding: 4px 0; }}"
            f"QScrollBar:horizontal, QScrollBar:vertical {{ background: transparent; }}"
        )


class _BrowserTabLabel(QWidget):
    """浏览器标签的左侧内容：页面图标 + 标题（过长省略）+ 模型操作中的小圆点。"""

    MAX_TITLE_PX = 150

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("browserTabLabel")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 0, 0)
        lay.setSpacing(6)
        self.icon = QLabel(self)
        self.icon.setFixedSize(14, 14)
        self.icon.setScaledContents(True)
        self.title = QLabel("新标签页", self)
        self.title.setTextFormat(Qt.PlainText)       # 标题是网页写的，当富文本会去加载里面的 <img>
        self.dot = QLabel(self)
        self.dot.setFixedSize(7, 7)
        self.dot.setVisible(False)
        lay.addWidget(self.icon)
        lay.addWidget(self.title)
        lay.addWidget(self.dot)
        self._full = "新标签页"

    def text(self) -> str:
        return self._full

    def set_state(self, title: str, icon, *, busy: bool, failed: bool):
        self._full = title or "新标签页"
        fm = self.title.fontMetrics()
        self.title.setText(fm.elidedText(self._full, Qt.ElideRight, self.MAX_TITLE_PX))
        if icon is not None and not icon.isNull():
            self.icon.setPixmap(icon.pixmap(28, 28))
        self.dot.setVisible(busy and not failed)
        self.adjustSize()

    def apply(self, qss: str, theme):
        self.title.setStyleSheet(qss)
        self.dot.setStyleSheet(f"background: {theme('dlg_input_focus')}; border-radius: 3px;")
        self.adjustSize()
