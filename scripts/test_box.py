"""占着一块地方的东西（src/box.py）：Qt 的控件和自己的（src/box_plain.py）照同一套用法走一遍，露没露着、多大、听到了什么都一样。

网页那半的代码两边都能跑，靠的就是这个。自己的那套不认 Qt 才有的讲究（样式、焦点），那些方法叫了什么都不做。
"""
import pytest
from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtWidgets import QApplication, QStackedWidget, QWidget

from src import box_plain


class _Qt:
    Box, Stack, Point, Rect, Size = QWidget, QStackedWidget, QPoint, QRect, QSize


class _Plain:
    Box, Stack, Point, Rect, Size = box_plain.Box, box_plain.Stack, box_plain.Point, box_plain.Rect, box_plain.Size


@pytest.fixture(params=[_Qt, _Plain], ids=["Qt 的", "自己的"])
def kit(request):
    app = QApplication.instance() or QApplication(["x", "-platform", "offscreen"])
    assert app.platformName() == "offscreen"
    return request.param


def listening(kit, base=None):
    """记下听到了什么的一块。"""
    class Ear(base or kit.Box):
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


def test_shown_means_everything_around_it_is_shown_too(kit):
    Ear = listening(kit)
    top = kit.Box()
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
    kid.take()                               # 主人藏着时再说一次「藏」，Qt 会多叫一声，自己的不叫：听的人都不怕多听
    mid.show()
    assert mid.isVisible() and kid.isHidden() and kid.take() == [], "自己藏着的不跟着露"
    kid.setVisible(True)
    kid.setVisible(True)
    assert kid.take() == ["露"], "没变就不再说"
    top.hide()
    assert kid.take() == ["藏"]


def test_where_it_is(kit):
    Ear = listening(kit)
    top = kit.Box()
    top.resize(500, 400)
    top.show()
    mid, kid = Ear(top), None
    mid.setGeometry(kit.Rect(100, 50, 300, 200))
    kid = Ear(mid)
    kid.setGeometry(10, 20, 30, 40)
    for b in (mid, kid):
        b.show()
        b.take()
    assert kid.mapTo(top, kit.Point(1, 2)) == kit.Point(111, 72)
    kid.setFixedWidth(33)
    assert (kid.width(), kid.height(), kid.take()) == (33, 40, [("大", 33, 40)])
    kid.move(kit.Point(5, 6))
    kid.move(kit.Point(5, 6))
    assert kid.take() == [("挪", 5, 6)] and kid.geometry() == kit.Rect(5, 6, 33, 40) and kid.rect() == kit.Rect(0, 0, 33, 40)
    assert kid.size() == kit.Size(33, 40) and kid.window() is top
    top.hide()


@pytest.mark.parametrize("a, b", [((0, 0, 100, 50), (20, 10, 200, 20)), ((0, 0, 10, 10), (10, 0, 5, 5)), ((5, 5, 10, 10), (0, 0, 30, 30)), ((0, 0, 0, 20), (0, 0, 5, 5))])
def test_sums_with_rectangles(a, b):
    """四条边怎么算、交出来的是哪块、谁包着谁：和 QRect 一样。"""
    def facts(kit):
        x, y = kit.Rect(*a), kit.Rect(*b)
        both = x & y

        def tell(r):
            return r.x(), r.y(), r.width(), r.height()
        return [tell(both), both.isValid(), both.isEmpty(), x.contains(y), y.contains(x), x.right(), x.bottom(), (x.center().x(), x.center().y()),
                (x.topLeft() - kit.Point(1, 1)) == kit.Point(a[0] - 1, a[1] - 1), tell(kit.Rect(x.topLeft(), kit.Size(0, 7))), tell(kit.Rect())]
    assert facts(_Plain) == facts(_Qt)


def test_a_stack_shows_one(kit):
    Ear = listening(kit)
    top = kit.Box()
    top.resize(300, 200)
    pile = kit.Stack(top)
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


def test_the_page_in_front_is_as_big_as_the_stack(kit):
    top = kit.Box()
    pile = kit.Stack(top)
    pile.setGeometry(0, 0, 300, 200)
    a, b = kit.Box(), kit.Box()
    pile.addWidget(a)
    pile.addWidget(b)
    top.resize(300, 200)
    top.show()
    pile.setCurrentWidget(b)
    assert (b.width(), b.height()) == (300, 200)
    pile.resize(100, 90)
    assert (b.width(), b.height()) == (100, 90)
    top.hide()
