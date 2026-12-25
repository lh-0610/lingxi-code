"""占着一块地方的东西（src/box.py）：露没露着、多大、听到了什么。期望值都是照 Qt 的控件走同样几步得来的（2026-12-25 前两边一起跑）。"""
import pytest

from src.box import Box, Point, Rect, Size, Stack


def listening():
    """记下听到了什么的一块。"""
    class Ear(Box):
        def __init__(self, *a):
            self.heard = []
            super().__init__(*a)

        def showEvent(self, event):
            super().showEvent(event)
            self.heard.append("露")

        def hideEvent(self, event):
            super().hideEvent(event)
            self.heard.append("藏")

        def moveEvent(self, event):
            super().moveEvent(event)
            self.heard.append(("挪", self.x(), self.y()))

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.heard.append(("大", self.width(), self.height()))

        def take(self):
            got, self.heard = self.heard, []
            return got
    return Ear


def test_shown_means_everything_around_it_is_shown_too():
    Ear = listening()
    top = Box()
    top.resize(400, 300)
    mid, kid = Ear(top), None
    kid = Ear(mid)
    kid.setGeometry(1, 2, 30, 40)
    assert not kid.isVisible() and not mid.isVisible() and kid.take() == [], "没露着：攒着"
    top.show()
    assert top.isVisible() and mid.isVisible() and kid.isVisible()
    assert kid.take() == [("挪", 1, 2), ("大", 30, 40), "露"]
    mid.hide()
    assert not kid.isVisible() and not kid.isHidden() and mid.isHidden(), "主人藏了，它自己没说要藏"
    assert kid.take() == ["藏"]
    kid.hide()
    assert kid.take() == [], "主人藏着时它本来就没露着：自己再藏不多叫"
    mid.show()
    assert mid.isVisible() and kid.isHidden() and kid.take() == [], "自己藏着的不跟着露"
    kid.setVisible(True)
    kid.setVisible(True)
    assert kid.take() == ["露"], "没变就不再说"
    top.hide()
    assert kid.take() == ["藏"]


def test_where_it_is():
    Ear = listening()
    top = Box()
    top.resize(500, 400)
    top.show()
    mid, kid = Ear(top), None
    mid.setGeometry(Rect(100, 50, 300, 200))
    kid = Ear(mid)
    kid.setGeometry(10, 20, 30, 40)
    for b in (mid, kid):
        b.show()
        b.take()
    assert kid.mapTo(top, Point(1, 2)) == Point(111, 72)
    kid.setFixedWidth(33)
    assert (kid.width(), kid.height(), kid.take()) == (33, 40, [("大", 33, 40)])
    kid.move(Point(5, 6))
    kid.move(Point(5, 6))
    assert kid.take() == [("挪", 5, 6)] and kid.geometry() == Rect(5, 6, 33, 40) and kid.rect() == Rect(0, 0, 33, 40)
    assert kid.size() == Size(33, 40) and kid.window() is top
    top.hide()


@pytest.mark.parametrize("a, b, both, inside, corner, middle", [
    ((0, 0, 100, 50), (20, 10, 200, 20), (20, 10, 80, 20), (False, False), (99, 49), (49, 24)),
    ((0, 0, 10, 10), (10, 0, 5, 5), None, (False, False), (9, 9), (4, 4)),
    ((5, 5, 10, 10), (0, 0, 30, 30), (5, 5, 10, 10), (False, True), (14, 14), (9, 9)),
    ((0, 0, 0, 20), (0, 0, 5, 5), None, (False, False), (-1, 19), (0, 9))])
def test_sums_with_rectangles(a, b, both, inside, corner, middle):
    """四条边怎么算、交出来的是哪块、谁包着谁：数都是 Qt 的 QRect 算出来的，一个不差。"""
    x, y = Rect(*a), Rect(*b)
    shared = x & y
    assert shared == (Rect(*both) if both else Rect()) and shared.isValid() == bool(both) and shared.isEmpty() != bool(both)
    assert (x.contains(y), y.contains(x)) == inside and (x.right(), x.bottom()) == corner
    assert (x.center().x(), x.center().y()) == middle and x.topLeft() - Point(1, 1) == Point(a[0] - 1, a[1] - 1)
    assert Rect(x.topLeft(), Size(0, 7)) == Rect(a[0], a[1], 0, 7) and Rect() == Rect(0, 0, 0, 0)


def test_a_stack_shows_one():
    Ear = listening()
    top = Box()
    top.resize(300, 200)
    pile = Stack(top)
    pile.setGeometry(0, 0, 300, 200)
    top.show()
    a, b, c = Ear(), Ear(), Ear()
    said = []

    def now():
        said.append((pile.count(), pile.currentIndex(), [w.isVisible() for w in (a, b, c)]))
    pile.addWidget(a)
    now()
    pile.addWidget(b)
    pile.insertWidget(0, c)
    now()
    pile.setCurrentIndex(2)
    now()
    pile.removeWidget(c)
    now()
    pile.removeWidget(b)
    b.hide()
    now()
    pile.removeWidget(a)
    a.hide()
    now()
    assert said == [(1, 0, [True, False, False]), (3, 1, [True, False, False]), (3, 2, [False, True, False]), (2, 1, [False, True, False]),
                    (1, 0, [True, False, False]), (0, -1, [False, False, False])]
    top.hide()


def test_the_page_in_front_is_as_big_as_the_stack():
    top = Box()
    pile = Stack(top)
    pile.setGeometry(0, 0, 300, 200)
    a, b = Box(), Box()
    pile.addWidget(a)
    pile.addWidget(b)
    top.resize(300, 200)
    top.show()
    pile.setCurrentWidget(b)
    assert (b.width(), b.height()) == (300, 200)
    pile.resize(100, 90)
    assert (b.width(), b.height()) == (100, 90)
    top.hide()
