"""UI 杂项工具：图标生成、HTML 转义。

这些都是 UI 模块内部的无状态 helper，与 ChatUI 解耦，可以被任何 ui/ 子模块复用。
"""
from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import (
    QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygon,
)

from ..control.message_text import strip_emoji, strip_leading_emoji  # noqa: F401 - 别处从这里拿


def _make_button_icon(arrow=True):
    """程序化绘制发送（上箭头）/ 停止（圆角方块）图标，白色，透明背景"""
    size = 30
    px = QPixmap(size, size)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#ffffff"))
    if arrow:
        # 上箭头：三角 + 矩形
        tri = QPolygon([QPoint(15, 4), QPoint(6, 15), QPoint(24, 15)])
        p.drawPolygon(tri)
        p.drawRect(12, 14, 6, 12)
    else:
        # 停止：圆角方块（按下就结束这一轮，不是可以继续的暂停）
        p.drawRoundedRect(8, 8, 14, 14, 3, 3)
    p.end()
    return QIcon(px)


def _make_upload_icon(color="#888888"):
    """绘制上传文件图标（文档轮廓+上传箭头），单色，可适配主题"""
    size = 30
    px = QPixmap(size, size)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    c = QColor(color)

    # 文档轮廓（带右上折角）
    p.setPen(QPen(c, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    doc = QPainterPath()
    doc.moveTo(8, 4)
    doc.lineTo(18, 4)
    doc.lineTo(22, 8)
    doc.lineTo(22, 26)
    doc.lineTo(8, 26)
    doc.lineTo(8, 4)
    p.drawPath(doc)
    # 折角小三角
    fold = QPainterPath()
    fold.moveTo(18, 4)
    fold.lineTo(18, 8)
    fold.lineTo(22, 8)
    p.drawPath(fold)

    # 上传箭头（竖线 + V形）
    p.setPen(QPen(c, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawLine(QPoint(15, 24), QPoint(15, 15))
    p.drawLine(QPoint(11, 18), QPoint(15, 14))
    p.drawLine(QPoint(19, 18), QPoint(15, 14))

    p.end()
    return QIcon(px)


def open_with_default_app(path):
    """用系统里关联的程序打开一个文件。"""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    from .. import office_host
    if not office_host.open_apart(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def reveal_in_folder(path):
    """打开文件所在的文件夹；Windows 上顺便选中它。"""
    import os
    import subprocess
    import sys
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)], stdin=subprocess.DEVNULL)
    else:
        open_with_default_app(os.path.dirname(path))


def _escape(text):
    """HTML 转义"""
    return (text
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br>")
            .replace(" ", "&nbsp;"))
