"""看布局里有什么：一律用这里的函数，别用 QLayout.itemAt()。

itemAt() 返回的布局项（QWidgetItem）不是 QObject。PySide 把它的 Python 包装挂在布局上，用完就丢也还留着；控件一删，
Qt 自己把布局项删掉，PySide 不知道，仍记着「这个地址是布局项」。之后新建的控件碰巧分到同一块内存，PySide 按地址
查到的是旧的布局项，进程当场访问违例退出。2026-11-26、12-15、12-18 三次闪退都是它（pyside6.abi3.dll 的
SignalManager::retrieveMetaObject，和复现出来的是同一条指令；新建控件的地方都可能崩，看着和布局无关）。
写脚本反复删、反复新建，几秒内就能崩（PySide 6.11.1）；实际用的时候看运气，这一轮越长越容易碰上。

addLayout(子布局) 也会给子布局里**已有的**控件留下同样的记录：先把子布局加上去再往里放控件，或者别单独删它里面的。
takeAt() 没这个问题：取下来的归 Python 管，包装没了布局项也跟着删。
"""
from PySide6.QtWidgets import QLayout, QWidget


def layout_widgets(lay) -> list:
    """直接放在这个布局里的控件，按布局里的顺序（不含弹簧、间距和嵌在里面的子布局）。"""
    parent = lay.parentWidget()
    placed = [(lay.indexOf(w), w) for w in parent.children() if isinstance(w, QWidget)] if parent is not None else []
    return [w for i, w in sorted(placed, key=lambda p: p[0]) if i >= 0]


def sub_layouts(lay) -> list:
    """直接嵌在这个布局里的子布局。"""
    return [c for c in lay.children() if isinstance(c, QLayout)]
