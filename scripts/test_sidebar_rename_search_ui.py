"""侧栏会话重命名 / 跨会话搜索接在窗口上：对话框→后端→刷新、搜索框→worker→结果、点结果跳转、过期结果丢弃、切工作区清空。

真窗口、假外壳，后端 rename / search 走真实实现。搜索时列什么在 test_sidebar_view.py。
"""
import json
import os

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from src import memory, state
from src import session as sm
from src.ui import dialogs
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具
from test_sidebar_load_more import group, listed, menu, w  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


def _save(title, *said, kind="code"):
    s = sm.Session()
    s.session_kind = kind
    s.current_session_title = title
    s.chat_history = [SystemMessage(content="sys")] + [m for text in said for m in (HumanMessage(content=text), AIMessage(content="好"))]
    memory.save_session(session=s)
    return s


# ── 重命名 ───────────────────────────────────────────────

class TestRename:
    @pytest.fixture()
    def answer(self, monkeypatch):
        """重命名对话框里填了什么、点没点确定。"""
        got = {"now": ("新名字", True), "asked": []}
        monkeypatch.setattr(dialogs, "get_text", lambda _p, title, label, text="", **k: got["asked"].append(text) or got["now"])
        return got

    def _title(self, s):
        with open(os.path.join(memory.memory_dir(), f"{s.current_session_id}.json"), encoding="utf-8") as f:
            return json.load(f)["title"]

    def test_from_the_menu_to_the_disk_and_back_to_the_list(self, w, project_dir, answer, monkeypatch):
        s = _save("旧标题", "hi")
        w._refresh_session_list()
        row = next(r for g in listed(w)["groups"] for r in g["rows"] if r["title"] == "旧标题")
        menu(w, monkeypatch, row, "重命名")
        assert answer["asked"] == ["旧标题"] and self._title(s) == "新名字"
        assert [r["title"] for g in listed(w)["groups"] for r in g["rows"]] == ["新名字"]

    @pytest.mark.parametrize("now, toast", [(("   ", True), True), (("随便", False), False)])
    def test_empty_is_refused_and_cancel_changes_nothing(self, w, project_dir, answer, now, toast):
        s = _save("旧", "hi")
        answer["now"] = now
        w._rename_session_dialog(s.current_session_id, "旧")
        assert self._title(s) == "旧" and bool(w.wire.told("toast")) is toast

    def test_rename_current_session_syncs_state(self, w, project_dir, answer):
        s = sm.get_active()
        s.chat_history = [SystemMessage(content="sys"), HumanMessage(content="hi"), AIMessage(content="yo")]
        memory.save_session(session=s)
        w._rename_session_dialog(s.current_session_id, "新对话")
        assert state.current_session_title == "新名字"


# ── 搜索 ─────────────────────────────────────────────────

class TestSearch:
    @pytest.fixture(autouse=True)
    def _empty_box(self, w):
        yield
        w._clear_sidebar_search()

    def search(self, w, text, wait=True):
        """在搜索框里打字、回车。"""
        w.chat_area._flush()
        post(w, t="searchSessions", n=w.web_sidebar._search_n, text=text, now=True)
        if wait:
            spin(lambda: not w._sidebar_search_pending, what="搜完")

    def test_pending_then_the_results_take_the_place_of_the_groups(self, w, project_dir):
        _save("登录重构", "修复登录超时")
        _save("别的", "无关")
        self.search(w, "登录", wait=False)
        assert w._sidebar_search_query == "登录" and w._sidebar_search_pending is True
        assert (listed(w)["note"], listed(w)["groups"], listed(w)["found"]) == ("搜索中…", [], [])
        spin(lambda: not w._sidebar_search_pending, what="搜完")
        assert [r["title"] for r in listed(w)["found"]] == ["登录重构"] and listed(w)["note"] == ""

    def test_empty_search_restores_groups(self, w, project_dir):
        _save("甲", "共同词")
        self.search(w, "共同词")
        self.search(w, "")
        assert w._sidebar_search_query == "" and listed(w)["found"] is None and listed(w)["groups"], "恢复分组视图"

    def test_nothing_found_says_so(self, w, project_dir):
        self.search(w, "没有这个词")
        assert listed(w)["note"] == "无匹配会话" and listed(w)["found"] == []

    def test_stale_search_done_ignored(self, w):
        w._sidebar_search_query, w._sidebar_search_results = "新词", []
        w._on_session_search_done("旧词", [{"id": "x", "title": "t"}])
        assert w._sidebar_search_results == [], "过期结果被丢弃"

    def test_result_click_loads_session(self, w, project_dir):
        s = _save("可跳转", "独特关键词")
        self.search(w, "独特关键词")
        (row,) = listed(w)["found"]
        post(w, t="openSession", key=row["key"])
        assert sm.get_active().current_session_id == s.current_session_id

    def test_workspace_switch_clears_search(self, w, project_dir):
        self.search(w, "词")
        n = w.web_sidebar._search_n
        w.switch_workspace("rag")
        try:
            assert (w._sidebar_search_query, w._sidebar_search_results, w._sidebar_search_pending) == ("", [], False)
            assert w.web_sidebar._shown["searchBox"][1:] == (n + 1, ""), "搜索框也清空"
            post(w, t="searchSessions", n=n, text="迟到的字", now=True)
            assert w._sidebar_search_query == "", "清空之前打的、现在才到：不算"
        finally:
            w.switch_workspace("code")
