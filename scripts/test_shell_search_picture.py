"""外壳里的对话内搜索和看大图（src/ui/shell_view.py、web_popups.py、web_thumbs.py）：真窗口、假的外壳那头，不起 Electron。

搜索整个在网页里（web/src/messages/SearchBar.test.tsx）；真键盘鼠标走一遍在 test_shell_electron.py。
"""
import base64
import os
import threading

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PIL import Image
from PySide6.QtGui import QColor, QImage

from src import session
from src.ui import web_thumbs
from test_card_window_rules import show
from test_shell_view import card_id, post, spin, ui, window  # noqa: F401


def picture(path, w, h, fmt="PNG", color="#336699"):
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor(color))
    if path is not None:
        assert img.save(str(path), fmt)
        return str(path)
    data = QBuffer()
    data.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(data, "PNG")
    return bytes(data.data())


def opened(w, source, key="i1"):
    """点了一张图。返回 (弹出来的那个, 补上来的图)。"""
    view = w.chat_area
    view._images[key] = source
    before = len(w.wire.ops("popupPicture"))
    post(w, t="image", key=key)
    top = view.popups.desk.top
    assert top is not None and top.kind == "picture"
    spin(lambda: len(w.wire.ops("popupPicture")) > before, what="图画好")
    return top, w.wire.ops("popupPicture")[-1]


def decoded(src) -> QImage:
    head, _, body = src.partition(",")
    assert head in ("data:image/png;base64", "data:image/jpeg;base64")
    return QImage.fromData(QByteArray(base64.b64decode(body)))


def close(w):
    top = w.chat_area.popups.desk.top
    post(w, t="popupDrawn", id=top.id)
    post(w, t="popupClose", id=top.id)
    assert w.chat_area.popups.desk.top is None
    spin(lambda: ["popupGone", top.id] in w.wire.ops("popupGone"), what="收起")


def test_a_large_picture_is_shrunk_to_the_window(ui, tmp_path):  # noqa: F811
    top, (_op, id, src, wide, high) = opened(ui, picture(tmp_path / "a.png", 4000, 1000))
    ratio = ui.chat_area.devicePixelRatioF()
    assert id == top.id and (wide, high) == (round(ui.width() * 0.85), round(ui.width() * 0.85 / 4))
    img = decoded(src)
    assert (img.width(), img.height()) == (round(wide * ratio), round(high * ratio)) and img.pixelColor(5, 5) == QColor("#336699")
    close(ui)


def test_a_small_png_is_handed_over_as_it_is(ui, tmp_path):  # noqa: F811
    """不放大，也不解开再压一遍。"""
    path = picture(tmp_path / "a.png", 300, 200)
    _top, (_op, _id, src, wide, high) = opened(ui, path)
    with open(path, "rb") as f:
        assert (wide, high) == (300, 200) and base64.b64decode(src.partition(",")[2]) == f.read()
    close(ui)


@pytest.mark.parametrize("fmt", ["JPG", "BMP"])
def test_other_formats_and_pictures_in_memory(ui, tmp_path, fmt):  # noqa: F811
    for source in (picture(tmp_path / f"a.{fmt.lower()}", 300, 200, fmt), picture(None, 300, 200)):
        _top, (_op, _id, src, wide, high) = opened(ui, source)
        assert (wide, high) == (300, 200) and decoded(src).width() == 300
        close(ui)


@pytest.mark.parametrize("what", ["不在了", "不是图"])
def test_one_that_cannot_be_opened_says_so(ui, tmp_path, what):  # noqa: F811
    path = tmp_path / "a.png"
    if what == "不是图":
        path.write_bytes(b"not a picture")
    _top, op = opened(ui, str(path))
    assert op[2:] == ["", 0, 0]
    close(ui)


def test_a_picture_that_breaks_while_being_read_says_so(ui, tmp_path):  # noqa: F811
    """文件头是好的（知道多大），后面坏了。"""
    path = picture(tmp_path / "a.jpg", 3000, 3000, "JPG")
    with open(path, "rb") as f:
        head = f.read(700)
    with open(path, "wb") as f:
        f.write(head)
    _top, op = opened(ui, path)
    assert op[2] == "" or decoded(op[2]).width() > 0
    close(ui)


def test_an_unknown_picture_opens_nothing(ui):  # noqa: F811
    for key in ("nope", "", None, "../../config.json"):
        post(ui, t="image", key=key)
    assert ui.chat_area.popups.desk.top is None and ui.wire.ops("popup") == []


def test_one_closed_before_it_was_ready_is_not_sent(ui, tmp_path, monkeypatch):  # noqa: F811
    go, done, real = threading.Event(), [], web_thumbs._big

    def slow(*args):
        assert go.wait(5)
        done.append(real(*args))
        return done[-1]
    monkeypatch.setattr(web_thumbs, "_big", slow)
    ui.chat_area._images["i1"] = picture(tmp_path / "a.png", 300, 200)
    try:
        post(ui, t="image", key="i1")
        close(ui)
        ui.chat_area._images["i2"] = picture(tmp_path / "b.png", 100, 50)
        post(ui, t="image", key="i2")
        second = ui.chat_area.popups.desk.top.id
    finally:
        go.set()
    spin(lambda: ui.wire.ops("popupPicture"), what="第二张")
    spin(lambda: len(done) == 2, what="两张都画完")
    assert [(op[1], op[3:]) for op in ui.wire.ops("popupPicture")] == [(second, [100, 50])]
    assert ui.chat_area.popups._pictures == {}
    close(ui)


def test_a_card_under_it_waits(ui, tmp_path):  # noqa: F811
    """大图开着时来了确认：压在底下看不见，点不到，也不算回答；收起来以后照常。"""
    opened(ui, picture(tmp_path / "a.png", 300, 200))
    holder, done = show(ui, "command", session.get_active())
    post(ui, t="cardPress", id=card_id(ui, "command"), action="allow")
    assert not done.is_set() and not holder.get("allow")
    close(ui)
    post(ui, t="cardPress", id=card_id(ui, "command"), action="allow")
    assert done.is_set() and holder["allow"] is True


def test_thumbnails_still_arrive_while_a_picture_is_open(ui, tmp_path, monkeypatch):  # noqa: F811
    view, sent = ui.chat_area, []
    number, _src = web_thumbs.want(picture(tmp_path / "t.png", 640, 480), 1.0)
    view._thumbs[number] = ("tool", "key")
    opened(ui, picture(tmp_path / "a.png", 300, 200))
    spin(lambda: number not in view._thumbs, what="缩略图")
    sent = ui.wire.ops("toolThumb")
    assert [op[1:3] for op in sent] == [["tool", "key"]] and sent[0][3].startswith("data:image/")
    close(ui)


def test_the_page_going_away_closes_it(ui, tmp_path):  # noqa: F811
    opened(ui, picture(tmp_path / "a.png", 300, 200))
    ui.chat_area._load()
    assert ui.chat_area.popups.desk.open == []


def test_big_pictures_are_not_kept(ui, tmp_path):  # noqa: F811
    opened(ui, picture(tmp_path / "a.png", 4000, 1000))
    assert None not in web_thumbs._made and not any(len(src) > 100_000 for src in web_thumbs._made.values())
    close(ui)


def test_noise_is_stored_as_jpeg(tmp_path):
    img = Image.frombytes("RGB", (1400, 1400), os.urandom(1400 * 1400 * 3))
    assert web_thumbs._big(img, 5000, 5000).startswith("data:image/jpeg;base64,")


def test_the_search_button_only_tells_the_page(ui):  # noqa: F811
    ui._toggle_search()
    spin(lambda: ui.wire.ops("searchBar"), what="说一声")
    assert ui.wire.ops("searchBar") == [["searchBar"]] and ui._search_widget is None


def test_f12_reaches_the_window(ui, monkeypatch):  # noqa: F811
    called = []
    monkeypatch.setattr(ui, "_toggle_debug_inspector", lambda: called.append(1))
    post(ui, t="debug")
    assert called == [1]
