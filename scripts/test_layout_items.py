"""失效的布局项会让进程当场退出（src/ui/layouts.py 说明里有来历）：守住「界面里不用 itemAt」，也守住实际不留失效记录。"""
import gc
import io
import tokenize
from pathlib import Path

import shiboken6
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLayout, QLayoutItem, QVBoxLayout, QWidget

from src.ui.layouts import layout_widgets, sub_layouts
from test_message_view import _pump, _round_with_reply, _tool, _view, qt_app  # noqa: F401  夹具按名字导入

UI = Path(__file__).resolve().parent.parent / "src" / "ui"


def _items() -> list:
    """现在还活着的、Qt 创建的布局项包装。"""
    return [o for o in gc.get_objects() if isinstance(o, QLayoutItem) and not isinstance(o, QObject)
            and shiboken6.isValid(o) and not shiboken6.ownedByPython(o)]


def _dead_items(root, before) -> int:
    """before 之后新出现的包装里，记着地址、但 root 底下哪个布局都没有这一项的有几个。

    只能用 itemAt 查，查完作废，不留下。只碰 root 自己的布局：把整个进程里的都翻一遍的话，别的用例留下的浏览器控件
    会让测试进程崩掉（2026-12-23 踩过）。"""
    items = [o for o in _items() if not any(o is b for b in before)]
    known, live = {id(o) for o in items}, set()
    for lay in root.findChildren(QLayout):
        for i in range(lay.count()):
            item = lay.itemAt(i)
            live.add(shiboken6.getCppPointer(item)[0])
            if id(item) not in known and not isinstance(item, QObject):
                shiboken6.invalidate(item)
    return sum(shiboken6.getCppPointer(o)[0] not in live for o in items)


def _delete(app, *widgets):
    for w in widgets:
        w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_widgets_come_in_layout_order(qt_app):  # noqa: F811
    host = QWidget()
    lay = QVBoxLayout(host)
    a, b, c, inner = (QLabel(t) for t in "abc里")
    lay.addWidget(a)
    lay.addSpacing(4)
    lay.addWidget(c)
    lay.insertWidget(1, b)                      # 后加的排在前面
    sub = QHBoxLayout()
    sub.addWidget(inner)
    lay.addLayout(sub)
    lay.addStretch(1)
    QLabel("没放进布局的", host)
    assert layout_widgets(lay) == [a, b, c] and layout_widgets(sub) == [inner]
    assert sub_layouts(lay) == [sub] and sub_layouts(sub) == []
    assert layout_widgets(QVBoxLayout()) == [], "还没装到控件上的布局"


def test_the_check_itself_works(qt_app):  # noqa: F811
    """先证明查得出来，不然下面的「0 个」没有意义；也说明 layout_widgets 不留东西。"""
    before, host = _items(), QWidget()
    lay = QVBoxLayout(host)
    for _ in range(6):
        lay.addWidget(QLabel("x"))
    _delete(qt_app, *layout_widgets(lay)[:2])
    assert _dead_items(host, before) == 0
    _delete(qt_app, *[lay.itemAt(i).widget() for i in range(3)])
    assert _dead_items(host, before) == 3


def test_a_long_turn_leaves_nothing_behind(qt_app):  # noqa: F811
    """模型连着干活：等待提示、过渡回复、工具一块块地加了又删，布局一直在——以前每一步都多一条失效记录。"""
    from src.ui.message_view import AssistantTurn
    before, mv = _items(), _view()
    mv.show()
    _round_with_reply(mv)
    for r in range(8):
        turn = mv.findChildren(AssistantTurn)[-1]
        turn.show_waiting("等待响应…")
        _pump(qt_app)
        mv.grab()                               # 画时间线时要看这一轮里有哪些块
        turn.clear_waiting()
        mv.handle(f"先看第 {r} 个文件。\n", "assistant")
        mv.finalize_markdown("<p>先看这个文件。</p>", "先看这个文件。")
        mv.add_message_actions(on_copy=lambda: None)
        mv.grab()
        _tool(mv, "📖 读取文件", f"src/a{r}.py", "x = 1\n")
        qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert _dead_items(mv, before) == 0
    mv.close()
    mv.deleteLater()


def test_the_ui_never_asks_layouts_for_items():
    found = []
    for path in sorted(UI.rglob("*.py")):
        for tok in tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline):
            if tok.type == tokenize.NAME and tok.string == "itemAt":
                found.append(f"{path.name}:{tok.start[0]}")
    assert not found, f"看布局里有什么用 layouts.layout_widgets / sub_layouts，itemAt 会留下失效记录、随机闪退：{found}"
