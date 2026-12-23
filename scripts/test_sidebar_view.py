"""侧栏、顶栏、知识库卡片画什么（src/control/ 的 sidebar_view / header_view / kb_view）：不起窗口，直接看算出来的数据。

Qt 版和网页版画的是同一份。换会话的先后规则在 test_session_window_rules.py（真窗口）和本文件后半（假界面）。
"""
import json
from datetime import datetime

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from src import agent, config, file_history, input_queue, memory, session, state
from src.control import header_view, kb_view, sidebar_view
from src.control.sidebar_view import RAG_FOLD_KEY, SidebarState
from src.paths import memory_index
from test_chat_control import pushed, runs, ui  # noqa: F401 - 假界面的夹具


def put(*rows):
    """直接写索引：[(编号, 标题, 项目, 更新时间, 分类), …]，后三样可省。"""
    out = []
    for row in rows:
        sid, title, project, updated, kind = (*row, *(None, None, None, "", "code")[len(row):])
        out.append({"id": sid, "title": title, "project": project, "updated": updated, "session_kind": kind or "code"})
    with open(memory_index(), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)


def live(sid, **marks):
    s = session.Session()
    s.key = s.current_session_id = sid
    session.sessions[sid] = s
    for k, v in marks.items():
        setattr(s, k, v)
    return s


@pytest.fixture(autouse=True)
def _clean(isolated_memory):
    before = dict(session.sessions)
    yield
    session.sessions.clear()
    session.sessions.update(before)


@pytest.fixture
def side():
    return SidebarState()


def names(view):
    return [(g["name"], [r["id"] for r in g["rows"]]) for g in view["groups"]]


class TestGroups:
    def test_listed_projects_then_leftovers_then_no_project(self, side):
        with open(projects_file(), "w", encoding="utf-8") as f:
            json.dump({"projects": [{"path": "C:/b", "name": "B"}, {"path": "C:/a", "name": "A"}], "current": "C:/a"}, f)
        put(("1", "没项目", None, "2026-01-01"), ("2", "在 A", "C:/a", "2026-01-02"),
            ("3", "项目已移除", "C:/旧的/走了", "2026-01-03"), ("4", "知识库", None, "2026-01-04", "rag"))
        side.collapsed_init = True
        view = sidebar_view.describe(side)
        assert names(view) == [("B", []), ("A", ["2"]), ("走了", ["3"]), ("无项目", ["1"])]
        b, a, gone, none = view["groups"]
        assert (a["active"], a["current"], b["active"]) == (True, True, False)
        assert (a["listed"], gone["listed"], none["listed"]) == (True, False, False), "只有登记过的能从列表移除"
        assert (gone["tip"], none["tip"]) == ("C:/旧的/走了", "无项目（全局工作区）")
        assert none["current"] is False

    def test_newest_first_and_ties_by_id(self, side):
        put(("a1", "", None, "2026-01-01T10:00"), ("a3", "", None, "2026-01-01T10:00"), ("a2", "", None, "2026-01-02T10:00"))
        assert names(sidebar_view.describe(side)) == [("无项目", ["a2", "a3", "a1"])]

    def test_only_the_first_time_others_start_folded(self, side):
        with open(projects_file(), "w", encoding="utf-8") as f:
            json.dump({"projects": [{"path": "C:/a", "name": "A"}, {"path": "C:/b", "name": "B"}], "current": "C:/a"}, f)
        put(("1", "", "C:/a"), ("2", "", "C:/b"), ("3", "", None))
        folded = {g["name"]: g["collapsed"] for g in sidebar_view.describe(side)["groups"]}
        assert folded == {"A": False, "B": True, "无项目": False}
        b = sidebar_view.describe(side)["groups"][1]
        assert (b["rows"], b["count"], b["hidden"]) == ([], 1, 0), "收着的组只说有几个"
        side.toggle("C:/b")
        side.toggle("C:/a")
        folded = {g["name"]: g["collapsed"] for g in sidebar_view.describe(side)["groups"]}
        assert folded == {"A": True, "B": False, "无项目": False}

    def test_each_group_counts_its_own_pages(self, side):
        put(*[(f"n{i:03}", "", None, f"2026-01-01T{i:03}") for i in range(65)],
            *[(f"k{i:03}", "", None, f"2026-01-01T{i:03}", "rag") for i in range(65)])
        none = sidebar_view.describe(side)["groups"][0]
        assert (len(none["rows"]), none["hidden"], none["count"]) == (30, 35, 65)
        side.show_more(none["key"])
        assert len(sidebar_view.describe(side)["groups"][0]["rows"]) == 60
        session.get_active().session_kind = "rag"
        kb = sidebar_view.describe(side)["groups"][0]
        assert (kb["key"], kb["section"], len(kb["rows"])) == (RAG_FOLD_KEY, True, 30)
        side.toggle(None)
        assert sidebar_view.describe(side)["groups"][0]["collapsed"] is False, "知识库对话不跟着「无项目」折叠"

    def test_knowledge_base_only_lists_its_own(self, side):
        put(("1", "编码", None), ("2", "知识库", None, "", "rag"))
        assert names(sidebar_view.describe(side)) == [("无项目", ["1"])]
        session.get_active().session_kind = "rag"
        view = sidebar_view.describe(side)
        assert view["kind"] == "rag" and names(view) == [("知识库对话", ["2"])]


class TestRows:
    def test_one_mark_each(self, side):
        put(*[(k, k, None) for k in "abcde"])
        live("a", is_generating=True, pending_confirm=("command",), needs_redraw=True)
        live("b", pending_confirm=("command",), needs_redraw=True)
        live("c", needs_redraw=True)
        session.set_active(live("d"))
        rows = {r["id"]: r for r in sidebar_view.describe(side)["groups"][0]["rows"]}
        assert {k: r["state"] for k, r in rows.items()} == {"a": "pending", "b": "pending", "c": "done", "d": "", "e": ""}, \
            "等着确认的 worker 也还算在生成：要看得出它在等你，不能只是转圈"
        assert [k for k, r in rows.items() if r["busy"]] == ["a"], "等着确认也是在跑：不能删"
        assert [k for k, r in rows.items() if r["current"]] == ["d"]
        assert rows["a"]["started"] is not None and rows["b"]["started"] is None

    def test_the_clock_keeps_its_start(self, side):
        put(("a", "", None))
        s = live("a", is_generating=True)

        def started():
            return sidebar_view.describe(side)["groups"][0]["rows"][0]["started"]
        first = started()
        assert started() == first
        s.pending_confirm = ("command",)
        started()
        s.pending_confirm = None
        assert started() == first, "中间停下来等过确认，用时接着算"
        s.is_generating = False
        assert started() is None and side.gen_started == {}

    def test_titles_and_names_come_through_untouched(self, side):
        put(("1", "<b>x</b> & \n", "C:/<i>项目</i>"))
        side.collapsed_init = True
        g = sidebar_view.describe(side)["groups"][0]
        assert (g["name"], g["rows"][0]["title"]) == ("i>", "<b>x</b> & \n")

    def test_time(self):
        now = datetime(2026, 11, 18, 15, 30)
        assert sidebar_view.relative_time("2026-11-18T15:18:00", now) == "12 分钟前"
        assert sidebar_view.relative_time(None, now) == "" == sidebar_view.relative_time("坏的", now)


class TestSearch:
    def test_searching_nothing_and_found(self, side):
        put(("1", "甲", None))
        side.query, side.pending = "词", True
        side.results = [{"id": "旧", "title": "上一次的"}]
        view = sidebar_view.describe(side)
        assert view["groups"] == [] and view["search"] == {"note": "搜索中…", "rows": []}, "上一次的结果不留在屏幕上"
        side.pending, side.results = False, []
        assert sidebar_view.describe(side)["search"]["note"] == "无匹配会话"
        side.results = [{"id": "1", "title": "", "project": "C:/x/项目", "snippet": "…<b>命中</b>…"},
                        {"id": "2", "title": "乙", "project": None, "snippet": "", "match_in_title": True},
                        {"id": "3", "title": "丙", "project": None}]
        search = sidebar_view.describe(side)["search"]
        assert search["note"] == ""
        assert [(r["title"], r["sub"], r["sub_tip"]) for r in search["rows"]] == [
            ("新对话", "项目 · …<b>命中</b>…", "…<b>命中</b>…"), ("乙", "无项目 · 标题命中", "标题命中"), ("丙", "无项目", "丙")]

    def test_a_late_result_never_covers_a_newer_word(self, ui):  # noqa: F811
        c = ui.control
        c.sidebar.query, c.sidebar.pending = "新词", True
        c.on_session_search_done("旧词", [{"id": "1"}])
        assert c.sidebar.pending and c.sidebar.results == []
        c.on_session_search_done("新词", None)
        assert not c.sidebar.pending and c.sidebar.results == []

    def test_it_runs_off_the_ui_thread_in_the_right_workspace(self, ui, monkeypatch):  # noqa: F811
        import threading
        asked, root = [], []

        def search(text, kind=None):
            from src import paths
            asked.append((text, kind, threading.current_thread() is threading.main_thread()))
            root.append(paths.get_data_dir())
            return [{"id": "1"}]
        monkeypatch.setattr(agent, "search_sessions", search)
        monkeypatch.setattr(ui, "handle", lambda event, args: ui.control.on_session_search_done(*args)
                            if event == "sessions_found" else None)
        session.get_active().session_kind = "rag"
        from src import paths
        ui.control.start_sidebar_search("  词 ")
        assert ui.control.sidebar.pending and ("refresh_sessions",) in ui.calls, "先显示「搜索中…」"
        assert ui.until(lambda: not ui.control.sidebar.pending)
        assert asked == [("词", "rag", False)] and root == [paths.get_data_dir()], "数据根是线程本地的，要带过去"
        ui.control.start_sidebar_search("  ")
        assert ui.control.sidebar.query == "" and ui.control.sidebar.results == [] and len(asked) == 1

    def test_clearing_it(self, ui):  # noqa: F811
        c = ui.control
        c.sidebar.query, c.sidebar.pending, c.sidebar.results = "词", True, [{"id": "1"}]
        c.clear_sidebar_search()
        assert (c.sidebar.query, c.sidebar.pending, c.sidebar.results) == ("", False, []) and ("clear_search_box",) in ui.calls


def projects_file():
    import os

    from src.paths import memory_dir
    return os.path.join(memory_dir(), "projects.json")


class TestHeader:
    @pytest.mark.parametrize("width,texts", [
        (560, ("撤销", "隔离", "一个名字特别长的…")), (559, ("", "", "一个名字…")), (430, ("", "", "一个名字…")), (429, ("", "", ""))])
    def test_text_goes_away_as_it_narrows(self, monkeypatch, width, texts):
        monkeypatch.setattr(agent, "get_current_role_name", lambda: "一个名字特别长的角色卡")
        v = header_view.describe(width, "light", False, False)
        assert (v["undo"].text, v["isolation"].text, v["role"].text) == texts
        assert "一个名字特别长的角色卡" in v["role"].tip and v["role"].on
        assert list(v) == ["sidebar", "undo", "isolation", "role", "search", "theme", "browser", "task_panel"]

    def test_the_knowledge_base_has_no_coding_buttons(self, monkeypatch):
        monkeypatch.setattr(state, "current_project", "C:/p")
        shown = lambda: {k for k, b in header_view.describe(900, "dark", True, True).items() if b.shown}  # noqa: E731
        assert {"undo", "isolation", "role"} <= shown()
        session.get_active().session_kind = "rag"
        assert shown() == {"sidebar", "search", "theme", "browser", "task_panel"}

    def test_isolation_needs_a_project_and_says_which_way(self, monkeypatch):
        monkeypatch.setattr(state, "current_project", None)
        assert header_view.isolation().shown is False
        monkeypatch.setattr(state, "current_project", "C:/p")
        assert (header_view.isolation().shown, header_view.isolation().on, header_view.isolation().text) == (True, False, "隔离")
        session.get_active().worktree = "C:/wt"
        assert (header_view.isolation().on, header_view.isolation().text, header_view.isolation().icon) == (True, "恢复", "unlock.svg")

    def test_undo_follows_this_session_and_never_raises(self, monkeypatch):
        assert header_view.undo().enabled is False, "还没存过盘的会话没有可撤销的"
        session.get_active().current_session_id = "s1"
        monkeypatch.setattr(file_history, "latest_undoable", lambda sid, root: {"tool": "write_file", "path": "C:\\p\\a.py"} if sid == "s1" else None)
        assert header_view.undo().enabled and "上次：write_file → a.py" in header_view.undo().tip

        def boom(*a):
            raise OSError("读不了")
        monkeypatch.setattr(file_history, "latest_undoable", boom)
        assert header_view.undo().enabled is False

    def test_switches(self):
        light, dark = header_view.theme("light"), header_view.theme("dark")
        assert (light.icon, light.tip, dark.icon, dark.tip) == ("moon.svg", "切到深色", "sun.svg", "切到浅色")
        assert header_view.browser(True).on and "收起" in header_view.browser(True).tip and not header_view.browser(False).on
        assert header_view.task_panel(True).on and header_view.task_panel(False).tip.startswith("展开任务面板")


class TestKnowledgeCard:
    @pytest.fixture(autouse=True)
    def _dir(self, monkeypatch):
        monkeypatch.setattr(config, "RAG_KB_DIR", "C:/资料/产品库/")

    @pytest.mark.parametrize("state_,word,reindex,main,pick", [
        ("ok", "就绪", "重建索引", False, False), ("reading", "读取中…", "重建索引", False, False),
        ("indexing", "索引中…", "重建索引", False, False), ("stale", "需要重建", "重建索引", True, False),
        ("error", "出错了", "重试", False, False), ("none", "", "", False, True)])
    def test_six_looks(self, state_, word, reindex, main, pick):
        v = kb_view.describe(state_, "说明")
        assert (v["word"], v["reindex"], v["reindex_main"], v["pick_main"]) == (word, reindex, main, pick)
        assert v["busy"] is (state_ == "indexing") and v["tip"] == "说明"
        assert (v["name"], bool(v["icon"])) == (("还没选知识库目录", False) if state_ == "none" else ("产品库", True))

    def test_what_the_index_says(self):
        ok = kb_view.of_index("C:/kb", {"ok": True, "chunks": 12, "categories": ["甲", "乙"], "reason": ""})
        assert ok == {"state": "ok", "text": "12 块 · 2 个分域：甲、乙", "tip": "C:/kb\n分域：甲、乙"}
        assert kb_view.of_index("C:/kb", {"ok": True, "chunks": 1, "categories": ["甲"]})["text"] == "1 块"
        assert kb_view.of_index("C:/kb", {"ok": False, "reason": "换了目录"})["state"] == "stale"
        assert kb_view.of_index("C:/kb", "RuntimeError: 坏")["word"] == "读取失败"

    def test_where_answers_come_from(self, monkeypatch):
        assert "从 产品库 里检索" in kb_view.empty_note()
        monkeypatch.setattr(config, "RAG_KB_DIR", "")
        assert kb_view.empty_note() == "先在上面选好知识库目录，再新建对话。"


# ══════════════════════════════════════════════════════════════
# 换会话的先后顺序：假界面，看它让界面按什么次序做
# ══════════════════════════════════════════════════════════════

def stored(text="开场"):
    s = session.Session()
    s.chat_history = [SystemMessage(content="s"), HumanMessage(content=text)]
    session.register(s)
    memory.save_session(session=s)
    return s


class TestSwitchingWithoutAWindow:
    def test_the_view_is_cleared_then_drawn_then_the_list(self, ui):  # noqa: F811
        a, b = stored("甲"), stored("乙")
        session.set_active(a)
        input_queue.enqueue(a.input_queue, input_queue.new_queue_item("接着做", []))
        ui.calls.clear()
        ui.control.load_session(b.current_session_id)
        order = [c[0] for c in ui.calls]
        assert session.get_active() is b and a.input_queue["paused"]
        assert order.index("reset_view") < order.index("refresh_sessions") < order.index("refresh_project")
        assert ("append_user_text", "乙\n\n") in ui.messages.calls or any("乙" in str(c) for c in ui.messages.calls)

    def test_deleting_the_open_one_never_leaves_it_listed(self, ui):  # noqa: F811
        a = stored()
        session.set_active(a)
        ui.control.delete_session(a.current_session_id)
        assert session.get_active() is not a and ("show_empty_state",) in ui.messages.calls
        assert sidebar_view.describe(ui.control.sidebar)["groups"][-1]["count"] == 0

    def test_saying_no_to_the_confirmation_deletes_nothing(self, ui, monkeypatch):  # noqa: F811
        a = stored()
        monkeypatch.setattr(type(ui), "confirm_delete_session", lambda self, name: False)
        ui.control.confirm_delete_session(a.current_session_id, "甲")
        assert [e["id"] for e in memory.list_sessions("__all__")] == [a.current_session_id]
