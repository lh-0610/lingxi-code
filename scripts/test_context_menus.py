"""右键菜单里有哪几项、点了做什么：对话正文、链接、文件正文这些只读的字。画和选都在网页里。

菜单怎么画、哪一下算数在 test_shell_popups.py，输入框的菜单在 test_web_composer.py，侧栏浏览器网页的菜单在 test_shell_site.py。
"""
import pytest

from src.loop import Timer
from src.ui import context_menus as cm
from src.ui import shell_clipboard
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture()
def right_click(ui, monkeypatch):
    """right_click(事件名, 点哪一项, …)：网页报来一次右键，返回菜单里有什么 [(文字, 能不能点)]，"-" 是分隔线。`.did` 是窗口被叫去做了什么。"""
    did, wrong = [], []
    for name in ("context_menu_quote", "context_menu_open_link", "open_link_in_panel", "open_link_in_system"):
        monkeypatch.setattr(ui, name, lambda what, name=name: did.append((name, what)), raising=False)

    def go(event, pick=None, **at):
        seen = []

        def look():
            try:
                spin(lambda: ui.web_popups.desk.top is not None, what="菜单")
                top = ui.web_popups.desk.top
                assert top.kind == "menu"
                seen.extend((i["text"], i["enabled"]) if i["key"] else "-" for i in top.view["items"])
                if pick is not None:
                    post(ui, t="popupPress", id=top.id, key=next(i["key"] for i in top.view["items"] if i["text"] == pick), text="")
            except BaseException as e:      # noqa: BLE001
                wrong.append(e)
            ui.web_popups.desk.release_all()
        Timer.singleShot(0, look)
        post(ui, t=event, x=5, y=5, **at)
        return seen
    go.did = did
    yield go
    if wrong:
        raise wrong[0]


def labels(items):
    return [i if i == "-" else i[0] for i in items]


def test_chat_text_copy_markdown_quote_and_link(ui, right_click):
    ui._render_markdown("已启动，地址是 http://localhost:5173/")
    try:
        body = next(reversed(ui.chat_area._md))
        at = {"text": "已启动", "href": "http://localhost:5173/", "label": "localhost:5173", "body": body}
        items = right_click("menu", "复制为 Markdown", **at)
        assert labels(items) == ["复制", "复制为 Markdown", "引用到输入框", "-",
                                 "在侧栏浏览器打开", "用系统浏览器打开", "-", "复制链接地址",
                                 "复制链接文字", "-", "全选这段回复"]
        assert shell_clipboard.board.text() == "已启动，地址是 http://localhost:5173/", "原文，不是渲染完的"
        for pick, text in (("复制", "已启动"), ("复制链接地址", "http://localhost:5173/"), ("复制链接文字", "localhost:5173")):
            right_click("menu", pick, **at)
            assert shell_clipboard.board.text() == text
        for pick in ("在侧栏浏览器打开", "用系统浏览器打开", "引用到输入框"):
            right_click("menu", pick, **at)
        assert right_click.did == [("open_link_in_panel", at["href"]), ("open_link_in_system", at["href"]), ("context_menu_quote", "已启动")]
        ui.wire.said.clear()
        right_click("menu", "全选这段回复", **at)
        ui.chat_area._flush()
        assert ui.wire.ops("selectBody") == [["selectBody", body]]
    finally:
        ui.chat_area.clear()


def test_nothing_picked_means_nothing_to_copy(right_click):
    assert right_click("menu") == [("复制", False)]
    assert right_click("textMenu", text="") == [("复制", False), "-", ("全选", True)]


def test_a_file_link_opens_the_usual_way(right_click):
    items = right_click("menu", "打开", href="lingxi-file:src/a.py:3", label="src/a.py:3")
    assert labels(items) == ["复制", "-", "打开", "复制链接地址", "复制链接文字"]
    assert right_click.did == [("context_menu_open_link", "lingxi-file:src/a.py:3")]


def test_read_only_text_only_copies(ui, right_click):
    items = right_click("textMenu", "引用到输入框", text="输出一行")
    assert labels(items) == ["复制", "引用到输入框", "-", "全选"]
    assert right_click.did == [("context_menu_quote", "输出一行")]


def test_quote_to_input_box(ui):
    """引用进输入框上方的卡片（设计稿「消息区：引用」），不往框里塞「> 」；
    发送时拼成 Markdown 引用。"""
    ui._clear_quotes()
    ui.entry.setPlainText("看看这个")
    try:
        ui.context_menu_quote("第一行\n\n第二行")
        assert ui.entry.toPlainText() == "看看这个"
        assert [q.text for q in ui._pending_quotes] == ["第一行\n\n第二行"]
        assert ui._compose_input() == "> 第一行\n>\n> 第二行\n\n看看这个"
        assert cm._host() is ui
    finally:
        ui._clear_quotes()
        ui.entry.clear()
