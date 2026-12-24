"""界面上占着一块地方的东西用哪一套：Qt 的控件，还是自己的（box_plain.py）。和 loop.py 同一个办法：名字一样，两边都能跑，
外壳选了自己的界面线程就跟着用自己的。Qt 版界面删掉以后，这个文件和 Qt 那一支一起删。
"""
from .loop import PLAIN

if PLAIN:
    from .box_plain import Box as Widget
    from .box_plain import Point, Rect, Size, Stack

    def see_through(_widget):
        """鼠标穿过去。看不见的东西本来就接不着鼠标。"""
else:
    from PySide6.QtCore import QPoint as Point
    from PySide6.QtCore import QRect as Rect
    from PySide6.QtCore import QSize as Size
    from PySide6.QtCore import Qt as _Qt
    from PySide6.QtWidgets import QStackedWidget as Stack
    from PySide6.QtWidgets import QWidget as Widget

    def see_through(widget):
        """鼠标穿过去：只在布局里占个地方，点击归底下的网页。"""
        widget.setAttribute(_Qt.WidgetAttribute.WA_TransparentForMouseEvents)

__all__ = ["Point", "Rect", "Size", "Stack", "Widget", "see_through"]
