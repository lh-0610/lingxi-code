"""左侧栏重设计（设计稿「左侧栏：编码与知识库两个工作区」）里接在窗口上的几样：「⋯」菜单、分组标题上写什么、后台任务的数量。

每行右边只放一个标记、相对时间、知识库空列表的说明在 test_sidebar_view.py；悬停换成「⋯」、标题按宽度省略是网页的样式，
在 web/src/side/side.test.tsx 和 test_web_sidebar.py。
"""
from datetime import datetime

import pytest

from src import session as _session
from src.control.sidebar_view import relative_time
from test_shell_view import post, ui, window  # noqa: F401 - 夹具
from test_sidebar_load_more import _make_sessions, _register_project, group, listed, menu, w  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


def test_relative_time():
    now = datetime(2026, 11, 18, 15, 30)
    for iso, words in (("2026-11-18T15:29:40", "刚刚"), ("2026-11-18T15:18:00", "12 分钟前"), ("2026-11-18T09:05:00", "09:05"), ("2026-11-17T23:59:00", "昨天"),
                       ("2026-11-02T10:00:00", "11/2"), ("2025-12-31T10:00:00", "2025/12/31"), ("", ""), ("乱码", "")):
        assert relative_time(iso, now) == words


class TestSessionRow:
    @pytest.mark.parametrize("marks, state", [({"is_generating": True}, "generating"), ({"is_generating": True, "pending_confirm": ("command", "x", {}, None)}, "pending")])
    def test_delete_is_grey_while_it_runs(self, w, monkeypatch, marks, state):
        """要删先停。停在确认上时 worker 还没退：行上写「待确认」，删除照旧是灰的。"""
        busy, idle = _make_sessions(2, tag="mn")
        for name, value in marks.items():
            setattr(_session.get(busy), name, value)
        w._refresh_session_list()
        newest, oldest = group(w, "无项目")["rows"]
        assert (oldest["mark"], newest["mark"]) == (state, "")
        assert menu(w, monkeypatch, oldest) == {"重命名": True, "导出…": True, "删除会话": False}
        assert menu(w, monkeypatch, newest) == {"重命名": True, "导出…": True, "删除会话": True}

    def test_a_long_title_goes_out_whole(self, w):
        from langchain_core.messages import HumanMessage, SystemMessage

        from src import memory
        title = "在后台启动 python http.server 8765 并用浏览器打开验证首页能不能正常访问"
        s = _session.Session()
        s.current_session_id, s.current_session_title = "long-001", title
        s.chat_history = [SystemMessage(content="sys"), HumanMessage(content="x")]
        _session.register(s)
        memory.save_session_report(session=s)
        w._refresh_session_list()
        assert [r["title"] for r in group(w, "无项目")["rows"]] == [title], "不按字数硬截，网页按宽度省略"


class TestGroupHeader:
    def test_current_project_and_collapsed_count(self, w, tmp_path, monkeypatch):
        from src import projects as _projects
        from src import state
        cur = _register_project(tmp_path, "proj-cur")
        other = _register_project(tmp_path, "proj-other")
        _make_sessions(2, project=cur, tag="c")
        _make_sessions(3, project=other, tag="o")
        _projects.set_current(cur)
        monkeypatch.setattr(state, "current_project", cur)
        w._refresh_session_list()
        post(w, t="foldGroup", key=group(w, "proj-other")["key"])
        assert [(g["name"], g["current"], g["collapsed"], g["count"], g["listed"]) for g in listed(w)["groups"]] == [
            ("proj-cur", True, False, 2, True), ("proj-other", False, True, 3, True), ("无项目", False, False, 0, False)], "收起的分组显示会话数"
        post(w, t="foldGroup", key=group(w, "proj-other")["key"])
        assert len(group(w, "proj-other")["rows"]) == 3


def test_background_badge_counts_running_commands(w, monkeypatch):
    from src import background

    def shown():
        w._refresh_bg_badge()
        return w.web_sidebar._shown["running"][1:]
    with monkeypatch.context() as m:
        m.setattr(background, "list_snapshots", lambda **kw: [{"running": True}, {"running": True}, {"running": False}])
        assert shown()[0] == 2 and shown()[1].startswith("2 个后台命令运行中")
        m.setattr(background, "list_snapshots", lambda **kw: [{"running": False}])
        assert shown()[0] == 0
