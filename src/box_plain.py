"""不靠 Qt 的「占着一块地方的东西」：多大、在哪、露没露着。自己不画，画都在网页里。名字和用法照 QWidget 的来（见 box.py）。

和 QWidget 一样的：
- 露着 = 自己没藏、主人也露着。主人藏了、露了，里面的跟着，各自的 `showEvent` / `hideEvent` 当场叫；挪了、变大变小叫 `moveEvent` / `resizeEvent`，
  没露着时攒着，露出来那一刻先说这两样。
- 没有主人的，说了 `show()` 才算露着。
- `Stack` 里只露一个，加进来的第一个就是它。

不一样、有意的：
- 事件里什么都不带（传的是 None）。
- 自己用的名字都以 `_box` / `_pile` 开头：子类是照 QWidget 写的，不知道这里有什么，随手起的 `_look` 会把这里的盖掉。
- 坐标都按窗口算：`mapToGlobal` 就是在窗口里的位置，窗口在屏幕哪儿只有外壳知道。
"""
from .loop_plain import Object


class Point:
    __slots__ = ("_x", "_y")

    def __init__(self, x=0, y=0):
        self._x, self._y = int(x), int(y)

    def x(self):
        return self._x

    def y(self):
        return self._y

    def __add__(self, other):
        return Point(self._x + other._x, self._y + other._y)

    def __sub__(self, other):
        return Point(self._x - other._x, self._y - other._y)

    def __eq__(self, other):
        return isinstance(other, Point) and (self._x, self._y) == (other._x, other._y)

    def __repr__(self):
        return f"Point({self._x}, {self._y})"

    __hash__ = None


class Size:
    __slots__ = ("_w", "_h")

    def __init__(self, w=-1, h=-1):
        self._w, self._h = int(w), int(h)

    def width(self):
        return self._w

    def height(self):
        return self._h

    def __eq__(self, other):
        return isinstance(other, Size) and (self._w, self._h) == (other._w, other._h)

    def __repr__(self):
        return f"Size({self._w}, {self._h})"

    __hash__ = None


class Rect:
    """四条边都算在里面：`right()` 是最右边那一列（同 QRect）。"""

    __slots__ = ("_x", "_y", "_w", "_h")

    def __init__(self, *at):
        if len(at) == 2:
            (where, size) = at
            at = where.x(), where.y(), size.width(), size.height()
        self._x, self._y, self._w, self._h = map(int, at or (0, 0, 0, 0))

    def x(self):
        return self._x

    def y(self):
        return self._y

    left, top = x, y

    def width(self):
        return self._w

    def height(self):
        return self._h

    def right(self):
        return self._x + self._w - 1

    def bottom(self):
        return self._y + self._h - 1

    def topLeft(self):
        return Point(self._x, self._y)

    def bottomLeft(self):
        return Point(self._x, self.bottom())

    def center(self):
        return Point((2 * self._x + self._w - 1) / 2, (2 * self._y + self._h - 1) / 2)          # Point 往零取整，同 QRect

    def size(self):
        return Size(self._w, self._h)

    def isValid(self) -> bool:
        return self._w > 0 and self._h > 0

    def isEmpty(self) -> bool:
        return not self.isValid()

    def contains(self, other) -> bool:
        if isinstance(other, Point):
            return self.isValid() and self._x <= other._x <= self.right() and self._y <= other._y <= self.bottom()
        return (self.isValid() and other.isValid() and self._x <= other._x and self._y <= other._y
                and other.right() <= self.right() and other.bottom() <= self.bottom())

    def __and__(self, other):
        x, y = max(self._x, other._x), max(self._y, other._y)
        w, h = min(self.right(), other.right()) - x + 1, min(self.bottom(), other.bottom()) - y + 1
        return Rect(x, y, w, h) if self.isValid() and other.isValid() and w > 0 and h > 0 else Rect()

    def __eq__(self, other):
        return isinstance(other, Rect) and (self._x, self._y, self._w, self._h) == (other._x, other._y, other._w, other._h)

    def __repr__(self):
        return f"Rect({self._x}, {self._y}, {self._w}, {self._h})"

    __hash__ = None


def _nothing(self, *_args):
    """看不见，画法上的事都不用做。"""


class Box(Object):
    scale = 1.0                      # 屏幕缩放，窗口那一个说了算

    def __init__(self, parent=None):
        self._box_on = None          # 自己要不要露：没说过是 None
        self._box_was = False        # 上次告诉自己和里面的：露没露着
        self._box_rect = Rect(0, 0, 100, 30)
        self._box_late = set()       # 还没说的：move / resize
        self._box_qss = ""
        super().__init__(parent)

    # ── 在谁里面 ──

    def setParent(self, parent):
        super().setParent(parent)
        self._box_look()

    def parentWidget(self):
        return self._parent if isinstance(self._parent, Box) else None

    def window(self):
        top = self
        while top.parentWidget() is not None:
            top = top.parentWidget()
        return top

    def _box_kids(self) -> list:
        return [kid for kid in self._kids if isinstance(kid, Box)]

    # ── 露没露着 ──

    def isHidden(self) -> bool:
        """自己藏着。主人藏着、自己没说要藏的不算。"""
        return self._box_on is False or self._box_on is None and self.parentWidget() is None

    def isVisible(self) -> bool:
        within = self.parentWidget()
        return not self.isHidden() and (within is None or within.isVisible())

    def setVisible(self, on):
        self._box_on = bool(on)
        self._box_look()

    def show(self):
        self.setVisible(True)

    def hide(self):
        self.setVisible(False)

    def _box_look(self):
        """露没露着变了的话，自己和里面的都知道一声。"""
        now = self.isVisible()
        if now == self._box_was:
            return
        self._box_was = now
        if now:
            self._box_tell()
        else:
            self.hideEvent(None)
        for kid in self._box_kids():
            kid._box_look()
        if now and self._box_was:            # 里面的把它又藏起来了就不用说了
            self.showEvent(None)

    # ── 多大、在哪 ──

    def x(self):
        return self._box_rect.x()

    def y(self):
        return self._box_rect.y()

    def width(self):
        return self._box_rect.width()

    def height(self):
        return self._box_rect.height()

    def pos(self):
        return self._box_rect.topLeft()

    def size(self):
        return self._box_rect.size()

    def geometry(self):
        return self._box_rect

    def rect(self):
        return Rect(0, 0, self.width(), self.height())

    def setGeometry(self, *at):
        old, self._box_rect = self._box_rect, at[0] if len(at) == 1 else Rect(*at)
        self._box_late |= {what for what, was, now in (("move", old.topLeft(), self._box_rect.topLeft()), ("resize", old.size(), self._box_rect.size())) if was != now}
        if self._box_was:
            self._box_tell()

    def _box_tell(self):
        """挪过、大小变过的说一声；没露着的时候攒着，到露出来再说。"""
        late, self._box_late = self._box_late, set()
        if "move" in late:
            self.moveEvent(None)
        if "resize" in late:
            self.resizeEvent(None)

    def move(self, *at):
        where = at[0] if len(at) == 1 else Point(*at)
        self.setGeometry(Rect(where, self.size()))

    def resize(self, *to):
        size = to[0] if len(to) == 1 else Size(*to)
        self.setGeometry(Rect(self.pos(), size))

    def setFixedWidth(self, width):
        self.resize(width, self.height())

    def setFixedHeight(self, height):
        self.resize(self.width(), height)

    setFixedSize = resize

    def mapTo(self, box, at) -> Point:
        """自己里面的一点在 box（在外面套着它的）里是哪儿。"""
        within = self
        while within is not None and within is not box:
            at, within = at + within.pos(), within.parentWidget()
        return at

    def mapToGlobal(self, at) -> Point:
        return self.mapTo(self.window(), at)

    def mapFromGlobal(self, at) -> Point:
        return at - self.mapTo(self.window(), Point(0, 0))

    def devicePixelRatioF(self) -> float:
        return self.window().scale

    # ── 子类接着的 ──

    showEvent = hideEvent = moveEvent = resizeEvent = _nothing

    # ── 只关画法的 ──

    setAttribute = setObjectName = setMouseTracking = setSizePolicy = setMinimumWidth = setMaximumWidth = setMask = clearMask = _nothing
    setFocusPolicy = setFocus = raise_ = lower = installEventFilter = _nothing

    def styleSheet(self) -> str:
        return self._box_qss

    def setStyleSheet(self, qss):
        self._box_qss = qss


class Stack(Box):
    """一叠，只露一个，都和它一样大。"""

    def __init__(self, parent=None):
        self._pile, self._pile_at = [], -1
        super().__init__(parent)

    def count(self):
        return len(self._pile)

    def widget(self, i):
        return self._pile[i] if 0 <= i < len(self._pile) else None

    def indexOf(self, box):
        return self._pile.index(box) if box in self._pile else -1

    def currentIndex(self):
        return self._pile_at

    def currentWidget(self):
        return self.widget(self._pile_at)

    def addWidget(self, box):
        return self.insertWidget(len(self._pile), box)

    def insertWidget(self, i, box):
        i = i if 0 <= i <= len(self._pile) else len(self._pile)
        self._pile.insert(i, box)
        box.hide()
        box.setParent(self)
        if self._pile_at < 0:
            self.setCurrentIndex(i)
        elif i <= self._pile_at:
            self._pile_at += 1       # 插在前面：露着的还是那一个
        return i

    def removeWidget(self, box):
        i = self.indexOf(box)
        if i < 0:
            return
        del self._pile[i]
        if i < self._pile_at:
            self._pile_at -= 1
        elif i == self._pile_at:
            self._pile_at = -1
            self.setCurrentIndex(min(i, len(self._pile) - 1))
        box.hide()

    def setCurrentIndex(self, i):
        box = self.widget(i)
        if box is None or i == self._pile_at:
            return
        was, self._pile_at = self.currentWidget(), i
        box.setGeometry(self.rect())
        box.show()
        if was is not None and was is not box:
            was.hide()

    def setCurrentWidget(self, box):
        self.setCurrentIndex(self.indexOf(box))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.currentWidget() is not None:
            self.currentWidget().setGeometry(self.rect())
