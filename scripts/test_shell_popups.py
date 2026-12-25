"""外壳里的弹窗、菜单、选文件画在网页里（src/ui/web_popups.py、shell_files.py）：真窗口、假的外壳那头，不起 Electron。

调用处照旧「叫了就等结果」。要紧的：**一定等得到**（页面没了、断线、要退出都马上返回，结果是取消），**弹窗开着时底下的点击不算**。
点的算不算数在 test_popups.py，网页那半在 web/src/popup/popup.test.tsx，弹窗开着时真退出在 test_shell_run.py，真 Electron 的在 test_shell_electron.py。
"""
import json
import threading
import time

import pytest

import gen_web_protocol
from card_helpers import ask_in_worker, show
from src import loop, paths, permission_modes, projects, session
from src.control import popups
from src.loop import Timer
from src.ui import context_menus as cm
from src.ui import dialogs as d
from src.ui import shell_clipboard, shell_files, web_popups, web_protocol
from src.ui.desktop import FileDialog
from test_shell_view import card_id, post, spin, ui, window  # noqa: F401


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch, request):
    """刚露出来那半秒在 test_popups.py 里测；这里除了点名的都不等。"""
    monkeypatch.setattr(popups, "SETTLE_S", 0)


class Answers:
    """等的时候替用户点：每弹出一个（页面上也画好了），叫下一步。没有下一步就是卡住了，都放掉并算失败。"""

    def __init__(self, w, steps):
        self.w, self.steps, self.seen, self.stuck, self.views, self.wrong = w, list(steps), set(), [], [], []
        self.timer = Timer(interval=5)
        self.timer.timeout.connect(self.look)
        self.timer.start()
        self.late = Timer(singleShot=True, interval=4000)
        self.late.timeout.connect(self.give_up)
        self.late.start()

    @property
    def desk(self):
        return self.w.chat_area.popups.desk

    def look(self):
        top = self.desk.top
        if top is None or top.id in self.seen or not self.steps:
            return
        if top.kind != "files" and not any(op[1]["id"] == top.id for op in self.w.wire.ops("popup")):
            return
        self.seen.add(top.id)
        self.views.append(top.view)
        try:
            self.steps.pop(0)(top)
        except BaseException as e:           # 在定时器的槽函数里跑，不接住的话 Qt 吞掉，断言没过也没人知道
            self.wrong.append(e)
            self.desk.release_all()

    def give_up(self):
        self.stuck += [p.view for p in self.desk.open]
        self.desk.release_all()


@pytest.fixture
def answer(ui):  # noqa: F811
    """answer(每一步…)：之后弹出来的一个个照着答。用完核对没有卡住的、该答的都答了。"""
    made = []

    def go(*steps):
        made.append(Answers(ui, steps))
        return made[-1]
    yield go
    for a in made:
        a.timer.stop()
        a.late.stop()
        if a.wrong:
            raise a.wrong[0]
        assert not a.stuck, f"停在那里没人答：{a.stuck}"
        assert not a.steps, "该弹的没弹出来"
    assert ui.chat_area.popups.desk.open == []


def click(w, words):
    """按写着 words 的按钮 / 菜单项。"""
    def go(p):
        found = [b["key"] for b in p.view.get("buttons", ()) if words in b["text"]] + [i["key"] for i in p.view.get("items", ()) if words in i["text"]]
        assert len(found) == 1, (words, p.view)
        post(w, t="popupPress", id=p.id, key=found[0], text=p.text)
    return go


def write(w, text, words):
    def go(p):
        post(w, t="popupPress", id=p.id, key=next(b["key"] for b in p.view["buttons"] if words in b["text"]), text=text)
    return go


def save(w, **values):
    """表单上点「保存」，交上动过的几项。"""
    return lambda p: post(w, t="formSave", id=p.id, values=values)


def close(w):
    return lambda p: post(w, t="popupClose", id=p.id)


def enter(w):
    return lambda p: post(w, t="popupEnter", id=p.id, on=p.view.get("focus", ""), text=p.text)


def picks(w, *paths):
    return lambda p: w.heard(json.dumps({"picked": p.id, "paths": list(paths)}))


def menu(w, *items):
    m, picked = cm.make_menu(), []
    for text in items:
        cm.add_item(m, text, lambda text=text: picked.append(text), enabled=text != "灰的") if text else m.addSeparator()
    got = m.exec()
    m.deleteLater()
    return got and got.text, picked


# ── 每一样都真能用，取消就是取消 ──

def everything(w):
    """名字 → (怎么叫, 取消时是什么, 怎么答应, 答应了是什么)。"""
    ctl = w._chat_control.ui
    forms = w.web_popups.settings

    def settings():
        w.wire.said.clear()
        w._open_settings_menu()
        return any(t.startswith("设置已保存") for t in w.wire.told("toast"))
    return {
        "删除会话": (lambda: ctl.confirm_delete_session("x"), False, click(w, "删除"), True),
        "移除项目": (lambda: ctl.confirm_remove_project("x", "D:/x"), False, click(w, "移除"), True),
        "改到别的目录": (lambda: ctl.confirm_relocate("why", "D:/x"), False, click(w, "仍要改到这里"), True),
        "跳过权限确认": (lambda: w._confirm_bypass_mode(), False, click(w, "仍要切换"), True),
        "重命名": (lambda: ctl.ask_session_title("旧名"), None, write(w, "新名", "确定"), "新名"),
        "编辑消息": (lambda: w._show_timeline_edit_dialog("旧的", note="图片不会保留"), None, write(w, " 新的 ", "重新发送"), "新的"),
        "回退对话": (lambda: w._confirm_rewind({"records": [{"path": "a.py"}]}), None, click(w, "回退对话和文件"), "both"),
        "暂时无法继续": (lambda: ctl.choose("t", "x", [("go", "重新选择", d.SECONDARY), ("no", "关闭", d.TEXT)], ["原目录：D:/x"]), None, click(w, "重新选择"), "go"),
        "一般确认": (lambda: d.question(w, "t", "x"), d.No, click(w, "确定"), d.Yes),
        "提示": (lambda: d.warning(w, "t", "x"), d.Ok, click(w, "确定"), d.Ok),
        "报错": (lambda: ctl.fail("t", "x", "Traceback"), None, click(w, "知道了"), None),
        "看全文": (lambda: w._show_text_dialog("t", "很长"), None, click(w, "关闭"), None),
        "菜单": (lambda: menu(w, "甲", "", "乙"), (None, []), click(w, "乙"), ("乙", ["乙"])),
        "选目录": (lambda: ctl.pick_directory("t"), "", picks(w, "D:\\a\\b"), "D:/a/b"),
        "选文件": (lambda: FileDialog.getOpenFileName(w, "t", "", "图片 (*.png)"), ("", ""), picks(w, "D:\\a.png"), ("D:/a.png", "")),
        "选几个文件": (lambda: FileDialog.getOpenFileNames(w, "t"), ([], ""), picks(w, "D:\\a", "D:\\b"), (["D:/a", "D:/b"], "")),
        "另存为": (lambda: FileDialog.getSaveFileName(w, "t", "D:/a.txt"), ("", ""), picks(w, "D:\\b.txt"), ("D:/b.txt", "")),
        "设置": (settings, False, save(w), True),
        "自定义模型": (lambda: forms.edit_model({"name": "a", "model_id": "b"}), None, save(w, name="c"), {
            "name": "c", "model_id": "b", "protocol": "openai", "api_key": "", "base_url": "", "supports_vision": False, "supports_thinking": False}),
        "自定义命令": (lambda: w._open_command_dialog(body="做这个"), "", save(w, name="review"), "review"),
        "钩子": (lambda: bool(forms.edit_hook()), False, save(w, run="pytest -q"), True),
    }


NAMES = ["删除会话", "移除项目", "改到别的目录", "跳过权限确认", "重命名", "编辑消息", "回退对话", "暂时无法继续", "一般确认", "提示", "报错", "看全文",
         "菜单", "选目录", "选文件", "选几个文件", "另存为", "设置", "自定义模型", "自定义命令", "钩子"]


def test_the_list_is_complete(ui):  # noqa: F811
    assert list(everything(ui)) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_yes_is_yes_and_no_is_no(ui, answer, name):  # noqa: F811
    ask, no, agree, yes = everything(ui)[name]
    answer(agree, picks(ui) if name.startswith(("选", "另")) else close(ui))
    assert (ask(), ask()) == (yes, no)
    assert ui.wire.told("blocked") == [], "不是当成「还没有」拦下的"


@pytest.mark.parametrize("name", ["删除会话", "跳过权限确认", "回退对话", "移除项目", "改到别的目录"])
def test_enter_on_what_loses_something_is_a_no(ui, answer, name):  # noqa: F811
    ask, no, _agree, _yes = everything(ui)[name]
    answer(enter(ui))
    assert ask() == no


# ── 没人能答了：马上返回 ──

def crash(w):
    w.heard(json.dumps({"gone": "crashed", "n": w.chat_area._page_id}))


def crash_for_good(w):
    """一分钟里已经崩过几次：这次不会自己再来。"""
    w.chat_area._crashes = [time.monotonic()] * 3
    crash(w)
    assert w.chat_area.lost


GONE = {"页面崩了": crash, "反复崩": crash_for_good, "换了一页": lambda w: w.chat_area._load(), "用户要求重新加载": lambda w: w.heard('{"reload": true}'),
        "关了窗口": lambda w: w.heard('{"quit": true}'), "管道断了": lambda w: w.close_down("外壳那头断开了"),
        "一直没画出来": lambda w: w.chat_area.popups._late.timeout.emit()}


@pytest.fixture
def quits(ui, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(loop, "quit_app", lambda *a: asked.append(1))
    yield asked
    ui.chat_area.popups.desk.closed = False


@pytest.mark.parametrize("how", GONE)
@pytest.mark.parametrize("name", ["删除会话", "重命名", "看全文", "菜单", "选目录"])
def test_with_nobody_there_it_comes_back_with_a_no(ui, answer, quits, name, how):  # noqa: F811
    ask, no, _agree, _yes = everything(ui)[name]
    if how == "一直没画出来" and name == "选目录":
        pytest.skip("系统的对话框，不用网页画")
    a = answer(lambda _p: GONE[how](ui))
    assert ask() == no and not a.stuck
    turned = []
    Timer.singleShot(0, lambda: turned.append(1))
    if how not in ("换了一页", "用户要求重新加载") or not ui.chat_area._ready:
        assert everything(ui)["重命名"][0]() is None and not turned, "之后来的当场算取消，不进嵌套的事件循环"


def test_the_page_comes_back_and_asks_again(ui, answer):  # noqa: F811
    answer(lambda _p: crash(ui), click(ui, "删除"))
    ctl = ui._chat_control.ui
    assert ctl.confirm_delete_session("x") is False
    spin(lambda: ui.wire.told("load"), what="重新加载")
    post(ui, t="ready")
    assert ctl.confirm_delete_session("x") is True


def test_a_slow_page_is_back_once_it_draws(ui, answer):  # noqa: F811
    old = []
    answer(lambda p: (old.append(p.id), ui.chat_area.popups._late.timeout.emit()), click(ui, "删除"))
    ctl = ui._chat_control.ui
    assert ctl.confirm_delete_session("x") is False and ctl.confirm_delete_session("x") is False, "画不出来，不等了"
    post(ui, t="popupDrawn", id=old[0])
    assert ctl.confirm_delete_session("x") is True


def test_a_drawn_one_is_waited_for_as_long_as_it_takes(ui, answer, monkeypatch):  # noqa: F811
    part = ui.chat_area.popups
    monkeypatch.setattr(part._late, "interval", lambda: 0)

    def drawn(p):
        assert part._late.isActive()
        post(ui, t="popupDrawn", id=p.id)
        assert not part._late.isActive()
        post(ui, t="popupClose", id=p.id)
    answer(drawn)
    assert ui._chat_control.ui.ask_session_title("x") is None
    assert not part._late.isActive()


def test_one_that_was_put_away_before_it_was_drawn_leaves_no_clock_running(ui, answer):  # noqa: F811
    answer(close(ui))
    d.warning(ui, "t", "x")
    assert not ui.chat_area.popups._late.isActive() and not ui.chat_area.popups._undrawn, "不然八秒以后会把后来的弹窗都取消掉"


def test_clearing_the_messages_does_not_drop_it(ui):  # noqa: F811
    """切会话会清消息区：排着没发出去的操作里，弹窗不能跟着丢，不然等的是一个没画出来的。"""
    desk = ui.chat_area.popups.desk
    popup = popups.Popup("menu", {"items": []}, {"m0": 1})
    desk.add(popup)
    ui.chat_area.clear()
    desk.release_all()
    ui.chat_area.clear()
    ui.chat_area._flush()
    assert [op[0] for m in ui.wire.said for op in m.get("ops", ()) if op[0].startswith("popup")] == ["popup", "popupGone"]


# ── 一层套一层 ──

def test_two_deep_and_the_window_closes(ui, answer, quits):  # noqa: F811
    """等着删除确认时后台又来一条报错，这时关窗口：两层都要返回，先里面的，再外面的。"""
    order, ctl = [], ui._chat_control.ui

    def another(_p):
        Timer.singleShot(0, ui, lambda: order.append(("里", d.critical(ui, "出错了", "x"))))
    answer(another, lambda _p: ui.heard('{"quit": true}'))
    order.append(("外", ctl.confirm_delete_session("x")))
    assert order == [("里", d.Ok), ("外", False)] and quits


def test_the_one_underneath_waits_for_its_own_answer(ui, answer):  # noqa: F811
    ctl, order = ui._chat_control.ui, []
    under = []

    def another(p):
        under.append(p)
        Timer.singleShot(0, ui, lambda: order.append(ctl.confirm_remove_project("x", "D:/x")))

    def answer_the_wrong_one(p):
        for key in under[0].keys:
            post(ui, t="popupPress", id=under[0].id, key=key, text="")
        post(ui, t="popupClose", id=under[0].id)
        assert not under[0].done and not p.done
        click(ui, "移除")(p)
        Timer.singleShot(20, ui, lambda: click(ui, "删除")(under[0]))
    answer(another, answer_the_wrong_one)
    assert ctl.confirm_delete_session("x") is True and order == [True]


# ── 开着的时候别的照跑，底下的点击不算 ──

def test_a_card_that_comes_while_it_is_open(ui, answer, isolated_memory):  # noqa: F811
    """等着改名时别的会话接着跑、当前会话来了确认卡：卡照样送到，但这时的「允许」不算；弹窗收起以后才能点。"""
    sess, got = session.get_active(), {}

    def meanwhile(p):
        got["holder"], got["done"] = show(ui, "command", sess)
        spin(lambda: ui.wire.ops("waitCards"), what="卡送到")
        post(ui, t="cardPress", id=card_id(ui, "command"), action="allow")
        post(ui, t="cardDrawn", id=card_id(ui, "command"))
        assert not got["done"].is_set()
        close(ui)(p)
    answer(meanwhile)
    assert ui._chat_control.ui.ask_session_title("x") is None and not got["done"].is_set()
    post(ui, t="cardPress", id=card_id(ui, "command"), action="allow")
    assert got["holder"]["allow"] is True


def test_a_worker_goes_on_meanwhile(ui, answer, isolated_memory):  # noqa: F811
    finished = threading.Event()

    def meanwhile(p):
        ask_in_worker(ui, session.Session(), str(isolated_memory), finished.set)
        spin(finished.is_set, what="后台的活")
        close(ui)(p)
    answer(meanwhile)
    d.warning(ui, "t", "x")
    assert finished.is_set()


HELD = set((
    "link file image user button card doc copy quote menu suggest openSettings escape pickWorkspace kbPick kbReindex newChat openBackground openSession sessionMenu foldGroup "
    "moreSessions groupMenu headerClick pickTab closeTab newWebTab expandBrowser collapsePanel taskUndo taskStep taskFile taskLimits taskMore bgScope bgRefresh bgPick bgInfo "
    "bgFollow bgStop bgOpen docTab docStep docScale docFile enter sendClick paste removeImage removeQuote askMenu pickMenu runCommand newCommand pickFile queueAction queueSave "
    "queueCancel queueResume cardPress planMode askPick askGo askNext projectMenu debug dbgPick dbgFollow dbgClear dbgCopy dbgWhole "
    "siteGo siteDo siteMore siteOpen siteHalt siteAnswer siteLogin siteSaved siteTools").split())


def test_every_event_is_either_a_report_or_held_back():
    """加了新事件要想清楚：弹窗开着时它迟到了，算不算数。"""
    P = web_protocol
    events = {n for cls in (P.HostEvents, P.SideEvents, P.HeaderEvents, P.PanelEvents, P.ComposerEvents, P.CardEvents, P.OuterEvents)
              for n, _fn in gen_web_protocol.members(cls)}
    assert events - web_popups.STILL == HELD and web_popups.STILL <= events


@pytest.mark.parametrize("kind", ["弹窗", "菜单", "选文件"])
def test_late_clicks_on_what_is_underneath(ui, answer, kind, monkeypatch):  # noqa: F811
    done = []
    for name in ("_new_chat", "_load_session", "_do_send", "_force_stop_generation", "_accept_local_files"):
        monkeypatch.setattr(ui, name, lambda *a, name=name: done.append(name))

    def meanwhile(p):
        for event in ({"t": "newChat"}, {"t": "enter"}, {"t": "sendClick"}, {"t": "escape"}, {"t": "openSession", "key": "s0"}):
            post(ui, **event)
        ui.heard('{"drop": ["C:/a.txt"]}')
        post(ui, t="typed", n=ui.entry._version if hasattr(ui.entry, "_version") else 0, text="打的字")
        assert not p.done
        ui.chat_area.popups.desk.release_all()
    answer(meanwhile)
    everything(ui)[{"弹窗": "删除会话", "菜单": "菜单", "选文件": "选目录"}[kind]][0]()
    assert done == []
    post(ui, t="newChat")
    assert done == ["_new_chat"], "收起以后照常"


# ── 菜单 ──

def test_what_a_menu_says(ui, answer):  # noqa: F811
    m = cm.make_menu()
    cm.add_item(m, "复制 <b>&x", shortcut="Ctrl+C", icon="copy_lucide.svg")
    m.addSeparator()
    cm.add_item(m, "删除", enabled=False, icon="trash_lucide.svg", danger=True, tip="先停下")
    cm.add_item(m, "开着", checked=True)

    def grey(p):
        post(ui, t="popupPress", id=p.id, key="m2", text="")
        assert not p.done, "灰着的不收"
        close(ui)(p)
    a = answer(grey)
    assert m.exec(ui.mapToGlobal(ui.rect().center())) is None
    v = a.views[0]
    assert (v["x"], v["y"], v["right"]) == (ui.rect().center().x(), ui.rect().center().y(), False)
    assert [(i["key"], i["text"], i["shortcut"], i["icon"], i["danger"], i["checked"], i["enabled"], i["tip"]) for i in v["items"]] == [
        ("m0", "复制 <b>&x", "Ctrl+C", "copy_lucide.svg", False, False, True, ""), ("", "", "", "", False, False, True, ""),
        ("m2", "删除", "", "trash_lucide.svg", True, False, False, "先停下"), ("m3", "开着", "", "", False, True, True, "")]


def test_an_empty_menu_is_not_opened(ui):  # noqa: F811
    assert cm.make_menu().exec() is None and ui.wire.ops("popup") == []


def test_every_icon_a_menu_names_is_sent_along(ui, answer, monkeypatch):  # noqa: F811
    from src.ui.web_message_view import _file_icons
    monkeypatch.setattr(projects, "list_projects", lambda: [{"name": "p", "path": "D:/p"}])
    monkeypatch.setattr(projects, "get_current", lambda: "D:/p")
    a = answer(*[close(ui)] * 4)
    ui._show_project_menu()
    ui._load_role_card(ui.mapToGlobal(ui.rect().center()))
    ui._session_row_menu("s", "t").exec()
    ui._project_header_menu("D:/p").exec()
    names = {i["icon"] for v in a.views for i in v["items"] if i["key"]}
    assert "" not in names and names <= set(_file_icons())


def test_session_menu_renames_and_deletes_the_one_it_was_opened_on(ui, answer, monkeypatch):  # noqa: F811
    done = []
    monkeypatch.setattr("src.agent.rename_session", lambda sid, text: done.append(("改名", sid, text)) or True)
    monkeypatch.setattr(ui, "_delete_session", lambda sid: done.append(("删除", sid)))
    side = ui.chat_area.sidebar
    side._rows = {"s1": {"id": "one", "title": "第一个"}, "s2": {"id": "two", "title": "第二个"}}

    def moved(p):                                            # 弹着的时候列表重排过
        side._rows = {"s1": {"id": "two", "title": "第二个"}}
        click(ui, "重命名")(p)
    a = answer(moved, write(ui, "新名", "确定"))
    post(ui, t="sessionMenu", key="s1", x=200, y=90)
    assert a.views[0]["right"] is True and (a.views[0]["x"], a.views[0]["y"]) == (200, 90)
    assert done and done[0][:2] == ("改名", "one")
    spin(lambda: ui.wire.ops("sideMenuClosed"), what="那一行不再悬停")
    side._rows = {"s1": {"id": "one", "title": "<b>第一个</b>"}}
    b = answer(click(ui, "删除会话"), click(ui, "删除"))
    post(ui, t="sessionMenu", key="s1", x=200, y=90)
    assert done[-1] == ("删除", "one") and "<b>第一个</b>" in b.views[1]["text"] and b.views[1]["danger"] is True


def test_role_and_project_menus(ui, answer, monkeypatch, tmp_path):  # noqa: F811
    done = []
    for name in ("_apply_role_card", "_reset_role_card", "_switch_project"):
        monkeypatch.setattr(ui, name, lambda *a, name=name: done.append((name, *a)))
    monkeypatch.setattr(projects, "list_projects", lambda: [{"name": "p", "path": "D:/p"}])
    ui.chat_area.header.refresh()
    a = answer(click(ui, "导入角色卡"), picks(ui, "D:\\r.md"), click(ui, "恢复默认角色"), click(ui, "p"))
    post(ui, t="headerClick", scene=ui.chat_area.header._scene, key="role", x=300, y=50)
    post(ui, t="headerClick", scene=ui.chat_area.header._scene, key="role", x=300, y=50)
    post(ui, t="projectMenu")
    assert done == [("_apply_role_card", "D:/r.md"), ("_reset_role_card",), ("_switch_project", "D:/p")]
    asked = ui.wire.told("pick")[0]
    assert asked["what"] == "open" and asked["title"] == "选择角色卡文件" and asked["filters"][0] == {"name": "Markdown 文件", "extensions": ["md"]}
    assert a.views[0]["x"] == 300 and a.views[0]["y"] == 50


def test_the_role_menu_lists_the_cards_in_my_data(ui, answer, monkeypatch, tmp_path):  # noqa: F811
    done = []
    monkeypatch.setattr(ui, "_apply_role_card", done.append)
    monkeypatch.setattr(paths, "APP_DIR", str(tmp_path))
    (tmp_path / "roles").mkdir()
    for name in ("example.md", "小夏.md"):
        (tmp_path / "roles" / name).write_text("x", encoding="utf-8")
    a = answer(click(ui, "小夏"))
    ui.chat_area.header.refresh()
    post(ui, t="headerClick", scene=ui.chat_area.header._scene, key="role", x=300, y=50)
    assert done == [str(tmp_path / "roles" / "小夏.md")] and "example" not in str(a.views[0]["items"]), "模板不算一张能用的卡"


def test_text_and_box_menus(ui, answer):  # noqa: F811
    answer(click(ui, "复制"), click(ui, "引用到输入框"), click(ui, "全选"), click(ui, "复制"), click(ui, "撤销"))
    post(ui, t="menu", x=1, y=2, text="选中的")
    assert ui.wire.told("clip") == ["选中的"]
    post(ui, t="textMenu", x=1, y=2, text="引用我")
    assert ui._pending_quotes and "引用我" in str(ui._pending_quotes)
    ui._clear_quotes()
    post(ui, t="inputMenu", x=1, y=2, selected=True, empty=False)
    post(ui, t="inputMenu", x=1, y=2, selected=True, empty=False)
    post(ui, t="inputMenu", x=1, y=2, selected=False, empty=False, undo=True)
    spin(lambda: len(ui.wire.ops("fieldDo")) == 3, what="交给页面做")
    assert ui.wire.ops("fieldDo") == [["fieldDo", "selectAll", ""], ["fieldDo", "copy", ""], ["fieldDo", "undo", ""]]
    post(ui, t="fieldCopied", text="从框里来的")
    assert ui.wire.told("clip")[-1] == "从框里来的"


def test_pasting_into_a_box_reads_the_system_only_when_asked(ui, answer, monkeypatch):  # noqa: F811
    pulled = []
    monkeypatch.setattr(shell_clipboard, "has_something", lambda: True)
    monkeypatch.setattr(shell_clipboard, "pull", lambda: pulled.append(1) or shell_clipboard.board.put("剪贴板里的"))
    answer(close(ui), click(ui, "粘贴"))
    post(ui, t="inputMenu", x=1, y=2, selected=False, empty=True)
    assert pulled == [], "只是弹菜单：不读"
    post(ui, t="inputMenu", x=1, y=2, selected=False, empty=True)
    spin(lambda: ui.wire.ops("fieldDo"), what="贴进去")
    assert pulled and ui.wire.ops("fieldDo") == [["fieldDo", "paste", "剪贴板里的"]]


# ── 弹窗里的几样 ──

def test_copy_takes_pythons_own_text(ui, answer):  # noqa: F811
    def copy(p):
        post(ui, t="popupCopy", id="别的")
        post(ui, t="popupCopy", id=p.id)
        close(ui)(p)
    answer(copy, copy)
    d.critical(ui, "t", "正文", detail="Traceback <x>")
    d.show_text(ui, "t", "一整段")
    assert ui.wire.told("clip") == ["Traceback <x>", "一整段"]


def test_limits_can_be_edited(ui, answer, monkeypatch):  # noqa: F811
    from src import task_state
    from src.ui.edit_limits import edit_constraints
    sess = session.get_active()
    monkeypatch.setattr(sess, "current_task", None)
    task = task_state.create_or_attach_task(sess)
    task["pinned_constraints"] = ["旧的"]

    def over(p):
        assert p.view["field"]["text"] == "旧的" and p.view["note"] == "2 / 1000 字"
        post(ui, t="popupText", id=p.id, text="字" * 1001)
        post(ui, t="popupPress", id=p.id, key="save", text="字" * 1001)
        assert not p.done and task["pinned_constraints"] == ["旧的"]
        post(ui, t="popupPress", id=p.id, key="save", text="第一条\n第二条")
    answer(over, close(ui))
    edit_constraints(ui.plan_panel)
    assert task["pinned_constraints"] == ["第一条", "第二条"]
    spin(lambda: ui.wire.ops("popupNote"), what="字数")
    assert ui.wire.ops("popupNote")[0][2:] == ["1001 / 1000 字", True, False] and ui.wire.ops("popupNote")[1][3:] == [True, True]
    edit_constraints(ui.plan_panel)
    assert task["pinned_constraints"] == ["第一条", "第二条"], "取消：不动"


def test_bypass_mode_from_the_menu(ui, answer):  # noqa: F811
    sess = session.get_active()
    answer(close(ui), click(ui, "仍要切换"))
    ui._choose_mode("bypass")
    assert permission_modes.current(sess) != "bypass"
    ui._choose_mode("bypass")
    assert permission_modes.current(sess) == "bypass"
    permission_modes.apply(sess, "manual")


@pytest.mark.parametrize("what", ["_on_user_edit", "_on_user_rewind"])
@pytest.mark.parametrize("how", ["没变", "换了会话", "又跑起来了"])
def test_the_conversation_moved_on_while_it_was_open(ui, answer, monkeypatch, what, how):  # noqa: F811
    """编辑、回退的对话框开着时换了会话、或者这段又跑起来了：不能把字发进另一段对话、截掉正在跑的历史。"""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
    here, other, sent = session.get_active(), session.Session(), []
    monkeypatch.setattr(ui, "_do_send", lambda text, *a: sent.append(text))
    monkeypatch.setattr(ui, "_timeline_busy", lambda sess: getattr(sess, "resume_pending", False))
    here_said, other.chat_history = ([SystemMessage(content="s"), HumanMessage(content=text), AIMessage(content="好")] for text in ("第一句", "别处的"))
    monkeypatch.setattr(here, "chat_history", here_said)
    agree = write(ui, "改过的", "重新发送") if what == "_on_user_edit" else click(ui, "回退")

    def meanwhile(p):
        if how == "换了会话":
            session.set_active(other)
        elif how == "又跑起来了":
            here.resume_pending = True
        agree(p)
    answer(meanwhile)
    try:
        getattr(ui, what)(1)
        assert len(other.chat_history) == 3 and len(here.chat_history) == (1 if how == "没变" else 3) and sent == (["改过的"] if how == "没变" and what == "_on_user_edit" else [])
    finally:
        here.resume_pending = False
        session.set_active(here)


# ── 选文件 ──

def test_the_answer_only_comes_from_the_shell(ui, answer):  # noqa: F811
    """页面冒充不了；编号对不上的、第二次来的都不算；夹在里面不是字的丢掉。"""
    def forged(p):
        post(ui, t="picked", picked=p.id, paths=["C:/evil"])
        ui.heard(json.dumps({"n": ui.chat_area._page_id, "post": json.dumps({"picked": p.id, "paths": ["C:/evil"]})}))
        post(ui, t="popupPress", id=p.id, key="", text="C:/evil")
        ui.heard(json.dumps({"picked": "别的", "paths": ["C:/evil"]}))
        assert not p.done
        ui.heard(json.dumps({"picked": p.id, "paths": [None, "", "D:\\真的"]}))
        ui.heard(json.dumps({"picked": p.id, "paths": ["C:/evil"]}))
    answer(forged)
    assert ui._chat_control.ui.pick_directory("选目录") == "D:/真的"
    assert ui.wire.told("pick")[0] | {"id": ""} == {"id": "", "kind": "files", "what": "folder", "title": "选目录", "at": "", "filters": []}


@pytest.mark.parametrize("text, got", [
    ("图片文件 (*.png *.jpg);;所有文件 (*)", [("图片文件", ["png", "jpg"]), ("所有文件", ["*"])]), ("", []), (None, []), ("文本 (*.txt)", [("文本", ["txt"])]), ("没有括号", [])])
def test_the_kinds_of_files(text, got):
    assert [(f["name"], f["extensions"]) for f in shell_files.filters(text)] == got


def test_everything_that_was_installed_goes_back():
    """以前是把 QFileDialog 的四个函数换掉、再放回去；现在 FileDialog 是自己的（调用处不变），装上、卸掉的是「由谁去问」。"""
    was = shell_files.pick, shell_files.opener
    try:
        shell_files.install(lambda **k: ["D:\\a"])
        assert FileDialog.getExistingDirectory(None, "t", "") == "D:/a"
        shell_files.uninstall()
        assert FileDialog.getExistingDirectory(None, "t", "") == "" and FileDialog.getOpenFileNames(None) == ([], ""), "没人能问：没选"
    finally:
        shell_files.install(*was)


# ── 底下那行 ──

def test_the_line_under_the_box(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(projects, "get_current", lambda: "D:/甲/乙")
    ui._refresh_project_indicator()
    ui._update_token_usage({"total": 1234, "input": 1000, "output": 234}, {})
    spin(lambda: ui.wire.ops("footer"), what="底下那行")
    _op, project, tip, usage, _tip = ui.wire.ops("footer")[-1]
    assert project == "当前项目 D:/甲/乙" and "点击切换" in tip and usage == ui.token_usage_label.text() != ""
    n = len(ui.wire.ops("footer"))
    ui._refresh_project_indicator()
    ui.chat_area._flush()
    assert len(ui.wire.ops("footer")) == n, "没变就不发"
    ui.chat_area._load()
    post(ui, t="ready")
    ui.chat_area.popups.restore()
    ui.chat_area._flush()
    assert len(ui.wire.ops("footer")) == n + 1, "页面重来照着再画"
