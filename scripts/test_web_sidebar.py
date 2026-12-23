"""网页版侧栏和顶栏（src/ui/web_sidebar.py、web_header.py + web/src/side、web/src/header）：真主窗口、真网页。

列什么、按钮什么样在 test_sidebar_view.py，换会话的先后规则在 test_session_window_rules.py；这里看画得对不对、
点击落在谁身上。最要紧的是点击：列表刷新过、换过会话以后才到的，不能落到别的会话上。
"""
import json
import time

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QInputMethodEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QMenu, QPushButton

from src import agent, background, config, file_history, memory, projects, session, state, task_state
from src.paths import memory_dir, memory_index
from src.ui import dialogs
from src.ui import titlebar as tb
from test_web_composer import click, js, press, spin, typing, value
from test_web_composer import texts as _texts
from test_web_composer import window as _window

LEFT, NONE = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
K = Qt.Key


@pytest.fixture(scope="module")
def framed():
    """带自绘窗口按钮的窗口：平时离屏测试不挂，这里要看顶栏给它们让的地方、哪儿能拖。"""
    mp = pytest.MonkeyPatch()
    mp.setattr(tb, "enabled", lambda: True)
    yield
    mp.undo()


@pytest.fixture(scope="module")
def window(framed):
    yield from _window.__wrapped__()


def put(*rows):
    """直接写会话：[(编号, 标题, 项目, 更新时间, 分类), …]，后三样可省。"""
    index = []
    for row in rows:
        sid, title, project, updated, kind = (*row, *(None, None, None, "2026-01-01T00:00:00", "code")[len(row):])
        if len(rows) < 10:                   # 真存一次：之后切走再存时，内容没变就不该算新活动
            s, was = session.Session(), state.current_project
            s.session_kind, s.current_session_id, s.current_session_title = kind, sid, title
            s.chat_history = [SystemMessage(content="s"), HumanMessage(content=f"{title} 的问题")]
            task_state.tag_user_message(s.chat_history[1])       # 真发出去的消息都带着身份
            state.current_project = project
            memory.save_session(session=s)
            state.current_project = was
            session.drop(s.key)
            with open(f"{memory_dir()}/{sid}.json", encoding="utf-8") as f:
                body = json.load(f) | {"updated": updated, "title": title}
            with open(f"{memory_dir()}/{sid}.json", "w", encoding="utf-8") as f:
                json.dump(body, f, ensure_ascii=False)
            index.append({k: body.get(k) for k in ("id", "title", "project", "session_kind", "updated")})
            continue
        body = {"id": sid, "title": title, "project": project, "updated": updated, "session_kind": kind, "schema_version": 1, "rag_kb_dir": "",
                "messages": [memory._msg_to_dict(m) for m in (SystemMessage(content="s"), HumanMessage(content=f"{title} 的问题"))]}
        with open(f"{memory_dir()}/{sid}.json", "w", encoding="utf-8") as f:
            json.dump(body, f, ensure_ascii=False)
        index.append({k: body[k] for k in ("id", "title", "project", "session_kind", "updated")})
    with open(memory_index(), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False)


@pytest.fixture()
def ui(window, monkeypatch, isolated_memory):
    w, before = window, dict(session.sessions)
    state.ui_ref, state.current_project = w, None
    session.get_active().chat_history = [SystemMessage(content="s")]
    side = w._chat_control.sidebar
    side.collapsed, side.collapsed_init, side.visible, side.gen_started = set(), True, {}, {}
    monkeypatch.setattr(agent, "agent_loop", lambda *a, **k: pytest.fail("这里不开新一轮"))
    w._clear_sidebar_search()
    w._refresh_session_list()
    w._sync_header_from_session()
    w.toasts.clear()
    w.entry.clear()
    w.entry.setFocus()
    js(w, "1")
    yield w
    w._sidebar_search_timer.stop()
    session.set_active(session.Session())
    session.sessions.clear()
    session.sessions.update(before)
    js(w, "1")


def texts(w, selector):
    return [t.strip() for t in _texts(w, selector)]        # 图标是内联的 SVG，前后带着空白


def show(w, *rows):
    put(*rows)
    w._refresh_session_list()
    js(w, "1")


def titles(w):
    return texts(w, "#side .srow .sopen")


def row(title):
    """这个标题的那一行。"""
    return f"[...document.querySelectorAll('#side .srow')].find(e => e.querySelector('.sopen').textContent === {json.dumps(title)})"


def click_js(w, expr):
    js(w, f"(e => {{ const o = {{bubbles: true, cancelable: true, button: 0}}; if (e.dispatchEvent(new MouseEvent('mousedown', o))) e.focus(); e.dispatchEvent(new MouseEvent('mouseup', o)); e.click(); return 1; }})({expr})")
    js(w, "1")


def key_of(w, sid):
    return next(k for k, r in w.web_sidebar._rows.items() if r["id"] == sid)


def ids():
    return [e["id"] for e in memory.list_sessions("__all__")]


def live(sid, **marks):
    s = session.Session()
    s.key = s.current_session_id = sid
    s.current_session_title = marks.pop("title", None)
    s.chat_history = [SystemMessage(content="s"), HumanMessage(content="问")]
    session.sessions[sid] = s
    for k, v in marks.items():
        setattr(s, k, v)
    return s


@pytest.fixture()
def menu(monkeypatch):
    """菜单弹出来时记下里面有什么、弹在哪，再点 pick 那一项（没有就当点了别处）。"""
    from src.ui import context_menus, header
    seen = {"pick": None, "during": lambda: None}

    class Menu(QMenu):
        def exec(self, at=None):
            seen["items"] = [(a.text(), a.isEnabled()) for a in self.actions() if a.text()]
            seen["at"], seen["width"] = at, self.sizeHint().width()
            seen["during"]()
            act = next((a for a in self.actions() if a.text() == seen["pick"] and a.isEnabled()), None)
            if act is not None:
                act.trigger()
            return act
    monkeypatch.setattr(context_menus, "QMenu", Menu)
    monkeypatch.setattr(header, "QMenu", Menu)
    return seen


@pytest.fixture()
def confirm(monkeypatch):
    asked = {"answer": True, "text": [], "during": lambda: None}

    def ask(parent, title, text, button, **k):
        asked["text"].append(text)
        asked["during"]()
        return asked["answer"]
    monkeypatch.setattr(dialogs, "confirm_danger", ask)
    return asked


# ── 列表画得对不对 ──

class TestList:
    def test_groups_in_order_with_the_current_project_first_open(self, ui, tmp_path):
        with open(f"{memory_dir()}/projects.json", "w", encoding="utf-8") as f:
            json.dump({"projects": [{"path": "C:/甲", "name": "甲"}, {"path": "C:/乙", "name": "乙"}], "current": "C:/甲"}, f)
        ui._chat_control.sidebar.collapsed_init = False
        show(ui, ("1", "甲一", "C:/甲"), ("2", "乙一", "C:/乙"), ("3", "乙二", "C:/乙"), ("4", "散的", None))
        assert texts(ui, "#side .sname") == ["甲", "乙", "无项目"]
        assert titles(ui) == ["甲一", "散的"], "别的项目默认收着"
        assert texts(ui, "#side .sfold em") == ["当前"] and texts(ui, "#side .sfold small") == ["2"]
        assert js(ui, "[...document.querySelectorAll('.sfold')].map(e => e.getAttribute('aria-expanded'))") == ["true", "false", "true"]

    def test_names_from_outside_are_plain_text(self, ui):
        bad = '<img src=x onerror="window.pwned=1"><b>粗</b>'
        show(ui, ("1", bad, "C:/<i>项目</i>"), ("2", "a\nb   c", None))
        assert titles(ui)[0] == bad and texts(ui, "#side .sname")[0] == "i>"
        side = ui._chat_control.sidebar
        side.query, side.results = "粗", [{"id": "1", "title": bad, "project": f"C:/{bad}", "snippet": bad}]
        ui._refresh_session_list()
        assert titles(ui) == [bad] and bad in texts(ui, "#side .ssub")[0]
        assert js(ui, "document.querySelectorAll('#side img:not(.brand img), #side .slist b, #side .slist i').length") == 0
        assert js(ui, "window.pwned || 0") == 0

    def test_one_mark_on_each_row(self, ui):
        show(ui, *[(k, k, None, f"2025-03-0{9 - i}T08:00:00") for i, k in enumerate("abcde")])
        live("a", is_generating=True)
        live("b", pending_confirm=("command", "x", {}, None))
        live("c", needs_redraw=True)
        session.set_active(live("d"))
        ui._refresh_session_list()
        assert js(ui, "[...document.querySelectorAll('#side .srow')].map(e => [...e.children].map(c => c.className).filter(c => !['sopen', 'smore'].includes(c)).join())") == [
            "srun", "spend", "sdone", "stime", "stime"]
        assert js(ui, "document.querySelector('#side .srow.cur .sopen').textContent") == "d"
        assert js(ui, f"{row('e')}.querySelector('.stime').textContent") == "2025/3/5"

    def test_waiting_for_your_ok_shows_even_though_it_is_still_running(self, ui, menu):
        show(ui, ("a", "甲", None))
        live("a", is_generating=True, pending_confirm=("command", "x", {}, None))
        ui._refresh_session_list()
        assert texts(ui, ".spend") == ["待确认"] and js(ui, "document.querySelectorAll('.srun').length") == 0
        ui.web_sidebar._got_sessionMenu(key_of(ui, "a"), 100, 100)
        assert ("删除会话", False) in menu["items"]

    def test_how_long_it_has_been_running(self, ui):
        show(ui, ("a", "a", None))
        live("a", is_generating=True)
        ui._chat_control.sidebar.gen_started["a"] = time.monotonic() - 65
        ui._refresh_session_list()
        assert js(ui, "document.querySelector('.srun').title") in ("生成中 01:05", "生成中 01:06")

    def test_folding_and_older_ones(self, ui):
        show(ui, *[(f"s{i:03}", f"第 {i}", None, f"2025-01-01T{i // 60:02}:{i % 60:02}:00") for i in range(65)])
        assert len(titles(ui)) == 30 and texts(ui, ".sall") == ["显示更早的 35 条"]
        click(ui, ".sall")
        assert len(titles(ui)) == 60 and texts(ui, ".sall") == ["显示更早的 5 条"]
        ui._refresh_session_list()
        assert len(titles(ui)) == 60, "刷新不收回去"
        click(ui, ".sfold")
        assert titles(ui) == [] and texts(ui, ".sfold small") == ["65"]
        click(ui, ".sfold")
        assert len(titles(ui)) == 60

    def test_an_empty_knowledge_base_says_where_answers_come_from(self, ui, monkeypatch):
        monkeypatch.setattr(config, "RAG_KB_DIR", "C:/资料/<产品>库")
        put()
        session.get_active().session_kind = "rag"
        ui._refresh_session_list()
        assert texts(ui, ".sempty") == ["还没有知识库对话新建一个，回答会从 <产品>库 里检索资料，并标出出处。"]

    def test_refreshing_an_unchanged_list_sends_nothing(self, ui, monkeypatch):
        show(ui, ("1", "甲", None))
        sent = []
        real = ui.chat_area._send
        monkeypatch.setattr(ui.chat_area, "_send", lambda *op: (sent.append(op[0]), real(*op)))
        for _ in range(3):
            ui._refresh_session_list()
            ui._refresh_header_compactness()
        assert sent == []


# ── 点一个会话 ──

class TestOpening:
    def test_a_click_opens_it_and_you_can_type_right_away(self, ui):
        show(ui, ("1", "甲", None), ("2", "乙", None))
        click_js(ui, f"{row('乙')}.querySelector('.sopen')")
        assert session.get_active().current_session_id == "2"
        assert js(ui, "document.querySelector('#side .srow.cur .sopen').textContent") == "乙"
        assert "乙 的问题" in js(ui, "document.getElementById('col').textContent")
        typing(ui, "hi")
        assert value(ui) == "hi", "键盘还在输入框里"

    def test_clicking_around_does_not_reorder(self, ui):
        show(ui, *[(str(i), f"第 {i}", None, f"2025-01-0{i}T00:00:00") for i in range(1, 6)])
        order = titles(ui)
        for t in ("第 1", "第 4", "第 1"):
            click_js(ui, f"{row(t)}.querySelector('.sopen')")
            assert titles(ui) == order

    def test_a_late_click_still_means_the_same_session(self, ui):
        """点的时候列表刚好重排：编号是会话自己的，不是第几行。"""
        show(ui, ("1", "甲", None, "2025-01-02T00:00:00"), ("2", "乙", None, "2025-01-01T00:00:00"))
        first = key_of(ui, "1")
        put(("1", "甲", None, "2025-01-02T00:00:00"), ("2", "乙", None, "2025-01-03T00:00:00"))
        ui._refresh_session_list()
        assert titles(ui) == ["乙", "甲"]
        ui.web_sidebar._got_openSession(first)
        assert session.get_active().current_session_id == "1"

    def test_a_late_click_on_one_that_is_gone_does_nothing(self, ui):
        show(ui, ("1", "甲", None), ("2", "乙", None))
        gone, was = key_of(ui, "1"), session.get_active()
        ui._delete_session("1")
        ui.web_sidebar._got_openSession(gone)
        ui.web_sidebar._got_openSession("s999")
        assert session.get_active() is was
        put(("3", "丙", None), ("2", "乙", None))
        ui._refresh_session_list()
        assert key_of(ui, "3") != gone, "编号不给别人用"

    def test_switching_away_from_a_running_one_and_back(self, ui):
        show(ui, ("1", "甲", None), ("2", "乙", None))
        a = live("1", is_generating=True, title="甲")
        session.set_active(a)
        ui._refresh_session_list()
        click_js(ui, f"{row('乙')}.querySelector('.sopen')")
        assert a.is_generating and js(ui, f"!!{row('甲')}.querySelector('.srun')")
        assert js(ui, "document.getElementById('send').className") == "disabled"
        click_js(ui, f"{row('甲')}.querySelector('.sopen')")
        assert session.get_active() is a and js(ui, "document.getElementById('send').className") == "stop"
        a.is_generating = False


# ── 菜单、改名、删除 ──

class TestMenu:
    def test_what_is_in_it_and_where_it_opens(self, ui, menu):
        show(ui, ("1", "甲", None), ("2", "乙", None))
        live("2", is_generating=True)
        ui._refresh_session_list()
        menu["during"] = lambda: menu.update(held=js(ui, "document.querySelector('.srow.held .sopen')?.textContent"))
        click_js(ui, f"{row('甲')}.querySelector('.smore')")
        assert menu["items"] == [("重命名", True), ("删除会话", True)] and menu["held"] == "甲", "弹着的时候这一行保持悬停的样子"
        right, bottom = js(ui, f"(r => [r.right, r.bottom])({row('甲')}.getBoundingClientRect())")
        corner = ui.chat_area.view.mapFromGlobal(menu["at"] + QPoint(menu["width"], 0))
        assert abs(corner.x() - right) <= 1 and abs(corner.y() - bottom) <= 1, "右上角贴着这一行"
        assert js(ui, "!document.querySelector('.held')")
        js(ui, f"({row('乙')}.dispatchEvent(new MouseEvent('contextmenu', {{bubbles: true, cancelable: true}})), 1)")
        js(ui, "1")
        assert menu["items"] == [("重命名", True), ("删除会话", False)], "右键是同一个菜单；生成中要先停再删"

    def test_renaming(self, ui, menu, monkeypatch):
        show(ui, ("1", "甲", None))
        monkeypatch.setattr(dialogs, "get_text", lambda parent, title, label, old: ("新名字", old == "甲"))
        menu["pick"] = "重命名"
        click_js(ui, f"{row('甲')}.querySelector('.smore')")
        assert titles(ui) == ["新名字"]

    def test_deleting_asks_first(self, ui, menu, confirm):
        show(ui, ("1", "甲", None), ("2", "乙", None))
        menu["pick"], confirm["answer"] = "删除会话", False
        click_js(ui, f"{row('乙')}.querySelector('.smore')")
        assert confirm["text"] == ["确认删除「乙」？"] and sorted(ids()) == ["1", "2"]
        confirm["answer"] = True
        click_js(ui, f"{row('乙')}.querySelector('.smore')")
        assert ids() == ["1"] and titles(ui) == ["甲"]

    def test_the_list_changing_under_the_menu_never_changes_who_gets_deleted(self, ui, menu, confirm):
        """弹着菜单、弹着确认框的时候，别的会话跑完顶到最前面：删的还是问的那一个。"""
        show(ui, ("1", "甲", None, "2025-01-03T00:00:00"), ("2", "乙", None, "2025-01-02T00:00:00"), ("3", "丙", None, "2025-01-01T00:00:00"))

        def shuffle(*order):
            put(*[(sid, name, None, f"2025-02-0{9 - i}T00:00:00") for i, (sid, name) in enumerate(order)])
            ui._refresh_session_list()
            js(ui, "1")
        menu["pick"], menu["during"] = "删除会话", lambda: shuffle(("3", "丙"), ("1", "甲"), ("2", "乙"))
        confirm["during"] = lambda: shuffle(("2", "乙"), ("3", "丙"), ("1", "甲"))
        click_js(ui, f"{row('甲')}.querySelector('.smore')")
        assert confirm["text"] == ["确认删除「甲」？"] and sorted(ids()) == ["2", "3"]

    def test_a_late_menu_click_on_one_that_is_gone_opens_nothing(self, ui, menu, confirm):
        show(ui, ("1", "甲", None), ("2", "乙", None))
        gone = key_of(ui, "1")
        ui._delete_session("1")
        menu["pick"] = "删除会话"
        ui.web_sidebar._got_sessionMenu(gone, 10, 10)
        assert "items" not in menu and confirm["text"] == [] and ids() == ["2"]

    def test_removing_a_project(self, ui, menu, monkeypatch):
        with open(f"{memory_dir()}/projects.json", "w", encoding="utf-8") as f:
            json.dump({"projects": [{"path": "C:/甲", "name": "甲"}], "current": None}, f)
        show(ui, ("1", "一", "C:/甲"), ("2", "二", "C:/没登记"))
        assert js(ui, "[...document.querySelectorAll('.sgroup')].map(e => !!e.querySelector('.smore'))") == [True, False, False]
        monkeypatch.setattr(dialogs, "question", lambda *a, **k: dialogs.Yes)
        menu["pick"] = "从列表移除此项目"
        click(ui, ".sgroup .smore")
        assert menu["items"] == [("从列表移除此项目", True)] and projects.list_projects() == []
        assert texts(ui, ".sname") == ["没登记", "无项目"] and "一" in titles(ui)


# ── 搜索 ──

class TestSearch:
    @pytest.fixture()
    def box(self, ui, monkeypatch):
        asked = []

        def search(text, kind=None):
            asked.append(text)
            return [{"id": "1", "title": f"{text} 的结果", "project": None, "snippet": "…命中…"}]
        monkeypatch.setattr(agent, "search_sessions", search)
        ui.asked = asked
        show(ui, ("2", "甲", None), ("1", "乙", None))
        js(ui, "(document.querySelector('.ssearch input').focus(), 1)")
        ui.chat_area.view.setFocus()
        return ui

    def test_it_waits_until_you_stop_typing(self, box):
        typing(box, "abc")
        assert box.asked == [] and titles(box) == ["甲", "乙"]
        spin(lambda: titles(box) == ["abc 的结果"], 3000, "停手以后搜")
        assert box.asked == ["abc"] and texts(box, ".ssub") == ["无项目 · …命中…"] and value(box) == ""

    def test_enter_does_not_wait(self, box, monkeypatch):
        monkeypatch.setattr(box._sidebar_search_timer, "start", lambda *a: None)
        typing(box, "abc")
        press(box, K.Key_Return, "\r")
        spin(lambda: titles(box) == ["abc 的结果"], 3000, "回车立刻搜")

    def test_an_old_result_never_covers_a_newer_one(self, box, monkeypatch):
        import threading
        gate = threading.Event()

        def slow(text, kind=None):
            if text == "ab":
                gate.wait(5)
            return [{"id": "1", "title": f"{text} 的结果"}]
        monkeypatch.setattr(agent, "search_sessions", slow)
        typing(box, "ab")
        press(box, K.Key_Return, "\r")
        js(box, "1")
        assert texts(box, ".snote") == ["搜索中…"]
        typing(box, "c")
        assert js(box, "document.querySelector('.ssearch input').value") == "abc", "后台在搜，打字不卡"
        press(box, K.Key_Return, "\r")
        spin(lambda: titles(box) == ["abc 的结果"], 3000, "新的词")
        gate.set()
        time.sleep(0.05)
        js(box, "1")
        js(box, "1")
        assert titles(box) == ["abc 的结果"]

    def test_opening_a_result_and_clearing(self, box):
        typing(box, "x")
        press(box, K.Key_Return, "\r")
        spin(lambda: titles(box) == ["x 的结果"], 3000, "结果")
        click(box, ".srow .sopen")
        assert session.get_active().current_session_id == "1"
        click(box, ".sclear")
        spin(lambda: titles(box) == ["甲", "乙"], 3000, "清空就恢复分组")
        assert js(box, "!document.querySelector('.sclear')")

    def test_words_still_being_chosen_are_not_searched(self, box, monkeypatch):
        reported = []
        monkeypatch.setattr(box.web_sidebar, "_got_searchSessions", lambda n, text, now: reported.append(text))
        target = box.chat_area.view.focusProxy()
        QApplication.sendEvent(target, QInputMethodEvent("deng", []))
        js(box, "1")
        assert reported == []
        e = QInputMethodEvent("", [])
        e.setCommitString("登")
        QApplication.sendEvent(target, e)
        js(box, "1")
        assert set(reported) == {"登"}

    def test_changing_workspace_clears_it_and_late_words_are_dropped(self, box):
        typing(box, "abc")
        n = box.web_sidebar._search_n
        box._set_ui_mode("kb")
        assert js(box, "document.querySelector('.ssearch input').value") == ""
        box.web_sidebar._got_searchSessions(n, "abcd", True)
        assert box._sidebar_search_query == "" and box.asked == []


# ── 上半截和底栏 ──

class TestAround:
    def test_workspaces(self, ui, monkeypatch):
        monkeypatch.setattr(config, "RAG_KB_DIR", "")
        a = session.get_active()
        session.register(a)
        click(ui, ".seg button:last-child")
        assert session.get_active().session_kind == "rag" and texts(ui, ".newchat") == ["新知识库对话"]
        assert js(ui, "[...document.querySelectorAll('.seg button')].map(b => b.getAttribute('aria-pressed'))") == ["false", "true"]
        assert texts(ui, ".kbhead b") == ["还没选知识库目录"] and texts(ui, ".kbbtns button") == ["选择目录"]
        assert js(ui, "document.getElementById('plus').disabled")
        click(ui, ".seg button:first-child")
        assert session.get_active() is a and texts(ui, ".newchat") == ["新对话"] and not texts(ui, ".kb")

    def test_not_while_a_reply_is_being_written(self, ui):
        session.get_active().is_generating = True
        click(ui, ".seg button:last-child")
        session.get_active().is_generating = False
        assert ui.toasts == ["生成中不能切换编码/知识库工作区，请先停止"]
        assert js(ui, "document.querySelector('.seg button').getAttribute('aria-pressed')") == "true", "选中的还是编码"

    def test_the_knowledge_card(self, ui, monkeypatch):
        monkeypatch.setattr(config, "RAG_KB_DIR", "C:/资料/产品库")
        monkeypatch.setattr(ui, "_read_kb_status_async", lambda *a: None)
        ui._kb_status_cache = None
        ui._apply_rag_mode_to_ui(True)
        card = lambda: js(ui, "(c => [c.className, ...['.kbhead b', '.kbhead span:last-child', '.kbtext'].map(s => c.querySelector(s).textContent), [...c.querySelectorAll('button')].map(b => [b.textContent, b.className, b.disabled])])(document.querySelector('.kb'))")  # noqa: E731
        assert card()[:4] == ["kb reading", "产品库", "读取中…", "正在读取索引…"]
        ui._apply_kb_status("C:/资料/产品库", {"ok": False, "reason": "目录换过了"})
        assert card() == ["kb stale", "产品库", "需要重建", "目录换过了。", [["选择目录", "", False], ["重建索引", "main", False]]]
        ui._kb_reindexing = True
        ui._set_kb_status("indexing", "切走也不会中断，完成后会提示。")
        assert card()[4] == [["选择目录", "", True], ["重建索引", "", True]] and js(ui, "!!document.querySelector('.kbbusy')")
        ui._on_kb_status("error", "重建失败: <b>坏了</b>", True)
        assert card() == ["kb error", "产品库", "重建失败", "<b>坏了</b>", [["选择目录", "", False], ["重试", "", False]]]
        called = []
        monkeypatch.setattr(ui, "_kb_reindex", lambda: called.append("重建"))
        monkeypatch.setattr(ui, "_kb_pick_dir", lambda: called.append("选目录"))
        click(ui, ".kbbtns button:last-child")
        click(ui, ".kbbtns button:first-child")
        assert called == ["重建", "选目录"]
        ui._apply_rag_mode_to_ui(False)

    def test_new_chat_settings_and_background_tasks(self, ui, monkeypatch):
        called = []
        monkeypatch.setattr(ui, "_open_background_panel", lambda: called.append("后台"))
        ui.chat_area.settings_requested.disconnect()
        ui.chat_area.settings_requested.connect(lambda: called.append("设置"))
        a = session.get_active()
        click(ui, ".newchat")
        assert session.get_active() is not a
        click(ui, ".gear")
        click(ui, ".tasks")
        assert called == ["设置", "后台"]
        ui.chat_area.settings_requested.disconnect()
        ui.chat_area.settings_requested.connect(ui._open_settings_menu)
        monkeypatch.setattr(background, "list_snapshots", lambda **k: [{"running": True}, {"running": True}, {"running": False}])
        ui._refresh_bg_badge()
        assert texts(ui, ".tasks em") == ["2"] and js(ui, "document.querySelector('.tasks').title").startswith("2 个后台命令运行中")
        monkeypatch.setattr(background, "list_snapshots", lambda **k: [])
        ui._refresh_bg_badge()
        assert texts(ui, ".tasks em") == []

    def test_a_page_that_starts_over_looks_the_same(self, ui):
        show(ui, ("1", "甲", None), ("2", "乙", None))
        click(ui, "#h-theme")
        look = "[document.getElementById('side').innerText, [...document.querySelectorAll('#top button')].map(b => [b.id, b.textContent, b.disabled, b.title])]"
        before = js(ui, look)
        ui.chat_area._crashes.clear()
        ui.chat_area._recover()
        spin(lambda: ui.chat_area._ready, 30000, "页面重新加载")
        assert js(ui, look) == before
        click_js(ui, f"{row('乙')}.querySelector('.sopen')")
        assert session.get_active().current_session_id == "2"
        ui._toggle_theme()


# ── 顶栏 ──

def header(w):
    return js(w, "Object.fromEntries([...document.querySelectorAll('#top button')].map(b => [b.id.slice(2), [b.textContent.trim(), b.getAttribute('aria-pressed') === 'true', !b.disabled]]))")


class TestHeader:
    def test_it_says_what_the_shared_view_says(self, ui, monkeypatch):
        assert header(ui)["undo"] == ["撤销", False, False] and "isolation" not in header(ui)
        monkeypatch.setattr(state, "current_project", "C:/p")
        s = session.get_active()
        s.worktree, s.current_session_id = "C:/wt", "x"
        monkeypatch.setattr(file_history, "latest_undoable", lambda *a: {"tool": "write_file", "path": "a.py", "checkpoint_id": "1"})
        ui._sync_header_from_session()
        assert header(ui)["undo"] == ["撤销", False, True] and header(ui)["isolation"] == ["恢复", True, True]
        s.session_kind = "rag"
        ui._sync_header_from_session()
        assert set(header(ui)) == {"sidebar", "search", "theme", "browser", "task_panel"}
        s.session_kind, s.current_session_id = "code", None

    def test_every_button_does_its_job(self, ui, monkeypatch):
        monkeypatch.setattr(state, "current_project", "C:/p")
        session.get_active().current_session_id = "x"
        monkeypatch.setattr(file_history, "latest_undoable", lambda *a: {"tool": "t", "path": "a", "checkpoint_id": "1"})
        ui._sync_header_from_session()
        jobs = {"sidebar": "_toggle_sidebar", "undo": "_on_undo_click", "isolation": "_toggle_isolation", "role": "_load_role_card",
                "search": "_toggle_search", "theme": "_toggle_theme", "browser": "_open_browser_from_header", "task_panel": "_toggle_task_panel"}
        done = []
        for key, name in jobs.items():
            monkeypatch.setattr(ui, name, lambda *a, key=key: done.append(key))
        for key in jobs:
            click(ui, f"#h-{key}")
        assert done == list(jobs)
        session.get_active().current_session_id = None

    def test_a_grey_undo_cannot_be_pressed(self, ui, monkeypatch):
        monkeypatch.setattr(ui, "_on_undo_click", lambda: pytest.fail("灰的点不动"))
        ui.web_header._got_headerClick(ui.web_header._scene, "undo", 0, 0)
        ui.web_header._got_headerClick(ui.web_header._scene, "isolation", 0, 0)       # 没露出来的也不算

    def test_a_late_undo_never_lands_on_another_session(self, ui, monkeypatch):
        """按下「撤销」的那一刻会话换了：不能把刚换过来的那个会话的改动撤掉。"""
        undone = []
        monkeypatch.setattr(ui, "_on_undo_click", lambda: undone.append(session.get_active().current_session_id))
        monkeypatch.setattr(file_history, "latest_undoable", lambda *a: {"tool": "t", "path": "a", "checkpoint_id": "1"})
        show(ui, ("1", "甲", None), ("2", "乙", None))
        ui._load_session("1")
        scene = ui.web_header._scene
        ui._load_session("2")
        ui.web_header._got_headerClick(scene, "undo", 0, 0)
        assert undone == []
        click(ui, "#h-undo")
        assert undone == ["2"]

    def test_the_role_menu_hangs_under_its_button(self, ui, menu):
        click(ui, "#h-role")
        left, bottom = js(ui, "(r => [r.left, r.bottom])(document.getElementById('h-role').getBoundingClientRect())")
        at = ui.chat_area.view.mapFromGlobal(menu["at"])
        assert abs(at.x() - left) <= 1 and abs(at.y() - bottom) <= 1 and ("导入角色卡 (.md)", True) in menu["items"]

    def test_panels_and_search(self, ui):
        assert header(ui)["task_panel"][1] is ui.plan_panel.isVisible()
        was = ui.plan_panel.isVisible()
        click(ui, "#h-task_panel")
        assert ui.plan_panel.isVisible() is not was and header(ui)["task_panel"][1] is not was
        click(ui, "#h-task_panel")
        click(ui, "#h-search")
        assert ui._search_widget.isVisible()
        ui._toggle_search()

    def test_collapsing_the_sidebar(self, ui):
        click(ui, "#h-sidebar")
        assert not ui.sidebar.isVisible()
        assert js(ui, "[getComputedStyle(document.getElementById('side')).display, document.getElementById('top').getBoundingClientRect().left, document.getElementById('chat').getBoundingClientRect().left]") == ["none", 0, 0]
        click(ui, "#h-sidebar")
        assert js(ui, "document.getElementById('chat').getBoundingClientRect().left") == 260

    def test_words_go_away_as_it_narrows_and_nothing_overlaps(self, ui, monkeypatch):
        monkeypatch.setattr(state, "current_project", "C:/p")
        monkeypatch.setattr(agent, "get_current_role_name", lambda: "一个名字特别长的角色卡")
        try:
            for width, words in ((1100, ("撤销", "隔离", "一个名字特别长的…")), (760, ("", "", "一个名字…")), (600, ("", "", ""))):
                ui.resize(width, 700)
                spin(lambda: js(ui, "innerWidth") == width, 3000, "变窄")
                ui._refresh_header_compactness()
                got = header(ui)
                assert (got["undo"][0], got["isolation"][0], got["role"][0]) == words, width
                edges = js(ui, "[...document.querySelectorAll('#top button')].map(b => { const r = b.getBoundingClientRect(); return [r.left, r.right]; })")
                assert all(a[1] <= b[0] for a, b in zip(edges, edges[1:])), edges
                assert edges[-1][1] <= width - ui._frameless.buttons.width(), "不伸到窗口按钮底下"
        finally:
            ui.resize(1100, 760)
            spin(lambda: js(ui, "innerWidth") == 1100, 3000)


# ── 拖窗口：哪儿能点、哪儿能拖 ──

class TestDragging:
    @staticmethod
    def hit(w, x, y, maximized=False):
        return tb.hit_test(w, QPoint(int(x), int(y)), maximized=maximized, buttons=w._frameless.buttons)

    @staticmethod
    def middle(w, selector):
        return js(w, f"(r => [r.left + r.width / 2, r.top + r.height / 2])(document.querySelector({selector!r}).getBoundingClientRect())")

    def test_blank_places_drag_and_buttons_click(self, ui):
        js(ui, "1")
        buttons = js(ui, "[...document.querySelectorAll('#top button')].map(b => b.id)")
        for b in buttons:
            assert self.hit(ui, *self.middle(ui, f"#{b}")) == tb.HTCLIENT, b
            r = js(ui, f"(r => [r.left, r.right, r.top + 1])(document.getElementById('{b}').getBoundingClientRect())")
            assert self.hit(ui, r[0], r[2]) == tb.HTCLIENT and self.hit(ui, r[1] - 1, r[2]) == tb.HTCLIENT, "边上也算按钮"
        left, right = (self.middle(ui, s)[0] for s in ("#h-sidebar", "#h-undo"))
        assert self.hit(ui, (left + right) / 2, 28) == tb.HTCAPTION, "顶栏中间空着的地方"
        assert self.hit(ui, 120, 30) == tb.HTCAPTION, "侧栏顶上的品牌区也能拖"
        assert self.hit(ui, 400, tb.CAPTION_HEIGHT + 20) == tb.HTCLIENT
        close, top = ui._frameless.buttons.close_btn, ui._frameless.buttons.max_btn
        assert self.hit(ui, *close.mapTo(ui, close.rect().center()).toTuple()) == tb.HTCLIENT
        assert self.hit(ui, *top.mapTo(ui, top.rect().center()).toTuple()) == tb.HTMAXBUTTON
        assert self.hit(ui, 1, 300) == tb.HTLEFT and self.hit(ui, 300, 1) == tb.HTTOP

    def test_the_window_buttons_stay_qt_in_the_corner_above_the_page(self, ui):
        b = ui._frameless.buttons
        at = b.mapTo(ui, QPoint(0, 0))
        assert at.x() + b.width() == ui.width() and at.y() == 0 and b.isVisible()
        assert ui.childAt(at + QPoint(b.width() - 10, 20)) is b.close_btn

    def test_when_in_doubt_it_is_clickable(self, ui):
        js(ui, "1")
        blank = (sum(self.middle(ui, s)[0] for s in ("#h-sidebar", "#h-undo")) / 2, 28)
        assert self.hit(ui, *blank) == tb.HTCAPTION
        ui.chat_area.strip += 1                      # 刚动过这一条，网页还没重新量
        assert self.hit(ui, *blank) == tb.HTCLIENT
        ui.chat_area.strip -= 1
        n, width, rects = ui.web_header._blank
        ui.web_header._blank = (n, width - 1, rects)  # 按别的宽度量的
        assert self.hit(ui, *blank) == tb.HTCLIENT
        ui.web_header._blank = (n, width, rects)
        ui.chat_area._ready = False                   # 页面正在加载
        assert self.hit(ui, *blank) == tb.HTCLIENT
        ui.chat_area.lost = True                      # 页面没了：上面什么都没有，窗口总得能挪走
        assert self.hit(ui, *blank) == tb.HTCAPTION
        ui.chat_area._ready, ui.chat_area.lost = True, False
        assert self.hit(ui, *blank) == tb.HTCAPTION

    def test_it_is_measured_again_when_things_move(self, ui, monkeypatch):
        monkeypatch.setattr(state, "current_project", None)
        ui._sync_header_from_session()
        js(ui, "1")
        n = ui.web_header._blank[0]
        assert n == ui.chat_area.strip
        spot = self.middle(ui, "#h-role")
        monkeypatch.setattr(agent, "get_current_role_name", lambda: "名")
        ui._restore_role_card_ui()                    # 字短了，左边的按钮往右挪
        js(ui, "1")
        assert ui.web_header._blank[0] == ui.chat_area.strip > n
        for b in ("undo", "role", "search"):
            assert self.hit(ui, *self.middle(ui, f"#h-{b}")) == tb.HTCLIENT
        assert self.hit(ui, spot[0] - 60, 28) in (tb.HTCAPTION, tb.HTCLIENT)

    def test_a_dialog_over_the_page_still_wins(self, ui):
        from PySide6.QtWidgets import QWidget
        veil = QWidget(ui)
        veil.setProperty("lxOverlay", True)
        veil.setGeometry(ui.rect())
        veil.show()
        try:
            assert self.hit(ui, *self.middle(ui, "#h-theme")) == tb.HTCAPTION, "遮罩盖着，底下的按钮点不到"
        finally:
            veil.deleteLater()

    def test_leaving_for_the_blank_part_clears_the_hover(self, ui):
        """空白处归系统管，网页收不到鼠标移动；Qt 会发一个离开，按钮的底色不能卡住。"""
        x, y = self.middle(ui, "#h-theme")
        at = QPointF(x, y)
        QApplication.sendEvent(ui.windowHandle(), QMouseEvent(QEvent.Type.MouseMove, at, QPointF(ui.mapToGlobal(at.toPoint())),
                                                              Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, NONE))
        spin(lambda: js(ui, "document.getElementById('h-theme').matches(':hover')"), 2000, "悬停")
        QApplication.sendEvent(ui.windowHandle(), QEvent(QEvent.Type.Leave))
        spin(lambda: not js(ui, "document.getElementById('h-theme').matches(':hover')"), 2000, "离开")


# ── 放大浏览器：对话区盖在底下 ──

class TestHiddenChat:
    @pytest.fixture()
    def expanded(self, ui, monkeypatch):
        ui.resize(1500, 800)
        monkeypatch.setattr(ui.file_panel, "has_browser", lambda: True)
        ui.file_panel.open_file("a.py", [(1, "ctx", "x = 1")])
        ui._settle_file_panel()
        js(ui, "1")
        yield ui
        ui._set_browser_expanded(False)
        ui._cards.release_all()
        ui.file_panel.close_all()
        ui.resize(1100, 760)

    def test_nothing_in_it_takes_the_keyboard(self, expanded):
        """看不见的确认卡不能被盲按一下就放行，打的字也不能落进看不见的输入框。"""
        import threading
        ui = expanded
        typing(ui, "a")
        ui._set_browser_expanded(True)
        js(ui, "1")
        typing(ui, "b")
        assert value(ui) == "a"
        holder, done = {"_session": session.get_active(), "kind": "command", "remember_key": "git"}, threading.Event()
        ui._on_confirm_request("git status", holder, done)
        time.sleep(0.6)
        for key, ch in ((K.Key_1, "1"), (K.Key_Return, "\r"), (K.Key_3, "3")):
            press(ui, key, ch)
        js(ui, "1")
        assert not done.is_set() and "allow" not in holder
        ui._set_browser_expanded(False)
        js(ui, "1")
        click(ui, ".gate .cbtn")
        assert not done.is_set(), "刚露出来的半秒里点击不算"
        spin(lambda: js(ui, "!document.querySelector('.settling')"), 3000, "过了半秒")
        click(ui, ".gate .cbtn")
        assert done.is_set() and holder["allow"] is True

    def test_a_card_nobody_can_see_does_not_ask_for_the_keyboard(self, expanded):
        """Python 这边也不把键盘交给网页：两道都要有，网页那道没来得及生效时靠这一道。"""
        import threading
        ui = expanded
        ui._set_browser_expanded(True)
        holding = next(b for b in ui.file_panel.findChildren(QPushButton) if b.isVisible())
        holding.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        holding.setFocus()
        assert ui.focusWidget() is holding
        ui._on_confirm_request("git status", {"_session": session.get_active(), "kind": "command"}, threading.Event())
        assert ui.focusWidget() is holding

    def test_the_sidebar_keeps_working(self, expanded):
        ui = expanded
        show(ui, ("1", "甲", None), ("2", "乙", None))
        ui._set_browser_expanded(True)
        js(ui, "1")
        ui._toggle_sidebar()
        assert js(ui, "getComputedStyle(document.getElementById('side')).display") == "none"
        ui._toggle_sidebar()
        assert js(ui, "getComputedStyle(document.getElementById('side')).display") == "flex"
        click_js(ui, f"{row('乙')}.querySelector('.sopen')")
        assert session.get_active().current_session_id == "2" and not ui._browser_expanded, "换会话就回到停靠"


# ── 几百个会话 ──

def test_hundreds_of_sessions_stay_quick(ui):
    show(ui, *[(f"s{i:04}", f"第 {i} 个会话，标题长一点看看省略", None, f"2025-01-01T{i // 60 % 24:02}:{i % 60:02}:00") for i in range(600)])
    for _ in range(19):
        ui._chat_control.sidebar.show_more(None)
    ui._refresh_session_list()
    assert len(titles(ui)) == 600
    live("s0300")
    took = []
    for sid in ("s0300", "s0100", "s0300", "s0100", "s0300"):
        t0 = time.perf_counter()
        ui._load_session(sid)
        js(ui, "1")
        took.append(time.perf_counter() - t0)
    assert js(ui, "document.querySelectorAll('.srow.cur').length") == 1
    assert sorted(took)[2] < 0.6, f"切会话到画完：{took}"


def test_ai_messages_do_not_redraw_the_list(ui):
    """来一段回复不重画侧栏：两块各画各的。"""
    show(ui, *[(f"s{i}", f"第 {i}", None) for i in range(30)])
    js(ui, "(window.changes = 0, new MutationObserver(m => { changes += m.length; }).observe(document.getElementById('side'), {subtree: true, childList: true, attributes: true, characterData: true}), 1)")
    ui.chat_area.handle("m\n", "ai_label")
    for i in range(20):
        ui.chat_area.handle(f"一段 {i} ", "ai_msg")
    ui.chat_area.end_run()
    typing(ui, "hello")
    assert js(ui, "changes") == 0
