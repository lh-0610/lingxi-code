"""侧栏会话列表：每组先露 30 条、点「加载更多」再露 30 条，点开、删除都落在点的那一条上。

真窗口、假外壳，会话真的落盘（正文 + 索引），看的是发给网页的那份。怎么分组、排什么序的规则在 test_sidebar_view.py，
网页真画出来、真点在 test_web_sidebar.py。
"""
import json
import os

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from src import memory, paths
from src import session as _session
from src.control.sidebar_view import SidebarState
from src.ui.control_host import control_of
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture()
def w(ui):
    """侧栏是刚启动的样子，会话登记表用完还原。"""
    before, side = dict(_session.sessions), control_of(ui).sidebar

    def fresh():
        side.__dict__.update(SidebarState().__dict__)
        side.collapsed_init = True            # 「除当前项目外默认收着」另有测试，这里都展开
        ui._refresh_session_list()
    fresh()
    yield ui
    _session.sessions.clear()
    _session.sessions.update(before)
    fresh()


def _register_project(tmp_path, name):
    """注册一个真实存在的项目目录，返回**存储用的归一化路径**（会话归属要用它）。"""
    from src import projects as _projects
    path = str(tmp_path / name)
    os.makedirs(path, exist_ok=True)
    assert _projects.add_project(path)
    normalized = os.path.normpath(path).replace("\\", "/")
    assert normalized in [p["path"] for p in _projects.list_projects()]
    return normalized


def _make_sessions(n, *, project=None, kind="code", tag="sess"):
    """真实落盘 n 个会话（正文 + 索引），id 确定性命名，返回 id 列表（旧→新）。"""
    ids = []
    for i in range(n):
        s = _session.Session()
        s.current_session_id = f"{tag}-{i:03d}"
        if project is not None:
            s.project = project
        if kind == "rag":
            s.session_kind = "rag"
            s.rag_kb_dir = "C:/kb"
        s.chat_history = [SystemMessage(content="sys"),
                          HumanMessage(content=f"{tag} {i:03d} 的对话正文")]
        _session.register(s)
        outcome = memory.save_session_report(session=s)
        assert outcome.body_written and outcome.index_written, outcome.error
        ids.append(s.current_session_id)
    return ids


def listed(w) -> dict:
    """网页上侧栏列着什么：{groups, note, found, empty}。"""
    w.chat_area._flush()
    return w.web_sidebar._shown["sessions"][1]


def group(w, name) -> dict:
    return next(g for g in listed(w)["groups"] if g["name"] == name)


def menu(w, monkeypatch, row, pick=None):
    """在一行上点「⋯」，返回菜单里有什么 {文字: 能不能点}；pick：点哪一项。"""
    from src.ui.web_popups import WebMenu
    seen = {}

    def choose(m, *_a, **_k):
        items = [i for i in m.items if i is not None]
        seen.update((i.text, i.enabled) for i in items)
        for i in items:
            if i.text == pick:
                assert i.enabled
                i.run()
    monkeypatch.setattr(WebMenu, "exec", choose)
    post(w, t="sessionMenu", key=row["key"], x=1, y=1)
    return seen


def test_group_shows_30_then_load_more(w, tmp_path):
    """每组初始 30 条 + 「加载更多」；点两次后全部可见、按钮消失。"""
    _make_sessions(75, project=_register_project(tmp_path, "proj-a"), tag="pa")
    w._refresh_session_list()
    for shown, hidden in ((30, 45), (60, 15), (75, 0)):
        g = group(w, "proj-a")
        assert (len(g["rows"]), g["hidden"], g["count"]) == (shown, hidden, 75)
        post(w, t="moreSessions", key=g["key"])
    # 旧会话找得到：第 31 条（pa-030）与最后一条（pa-074）都在已显示的行里
    titles = [r["title"] for r in group(w, "proj-a")["rows"]]
    assert any("030" in t for t in titles) and any("074" in t for t in titles)


def test_refresh_does_not_reset_expanded_count(w, tmp_path):
    """普通列表刷新不把用户已展开的数量重置回 30。"""
    _make_sessions(50, project=_register_project(tmp_path, "proj-r"), tag="pr")
    w._refresh_session_list()
    post(w, t="moreSessions", key=group(w, "proj-r")["key"])
    assert len(group(w, "proj-r")["rows"]) == 50
    w._refresh_session_list()                 # 保存 / 删除 / 切会话都会触发刷新
    assert len(group(w, "proj-r")["rows"]) == 50


def test_groups_expand_independently(w, tmp_path):
    """编码项目 / 无项目分组各自计数，展开其一不影响其他。"""
    _make_sessions(40, project=_register_project(tmp_path, "proj-x"), tag="px")
    _make_sessions(35, project=_register_project(tmp_path, "proj-y"), tag="py")
    _make_sessions(32, project=None, tag="np")
    w._refresh_session_list()

    def counts():
        return [(len(group(w, n)["rows"]), group(w, n)["hidden"]) for n in ("proj-x", "proj-y", "无项目")]
    assert counts() == [(30, 10), (30, 5), (30, 2)]
    post(w, t="moreSessions", key=group(w, "proj-x")["key"])
    assert counts() == [(40, 0), (30, 5), (30, 2)]


def test_rag_group_load_more_separate_from_no_project(w):
    """知识库分组与编码「无项目」都没有项目路径，展示数量必须各自独立。"""
    _make_sessions(33, project=None, kind="code", tag="np")
    _make_sessions(36, project=None, kind="rag", tag="rg")

    # 知识库工作区
    rag_sess = _session.get_active()
    rag_sess.session_kind = "rag"
    rag_sess.rag_kb_dir = "C:/kb"
    w._refresh_session_list()
    g = group(w, "知识库对话")
    assert (len(g["rows"]), g["hidden"]) == (30, 6)
    post(w, t="moreSessions", key=g["key"])
    assert len(group(w, "知识库对话")["rows"]) == 36

    # 切回编码工作区：无项目分组的展示数量仍是初始 30（两者互不串用），知识库的 36 条不算进来
    rag_sess.session_kind = "code"
    w._refresh_session_list()
    g = group(w, "无项目")
    assert (len(g["rows"]), g["hidden"]) == (30, 3)


@pytest.fixture()
def forty(w, tmp_path):
    """一个项目下 40 个会话，全都露出来了。返回 (窗口, 编号旧→新)。"""
    ids = _make_sessions(40, project=_register_project(tmp_path, "proj-l"), tag="pl")
    w._refresh_session_list()
    post(w, t="moreSessions", key=group(w, "proj-l")["key"])
    assert len(group(w, "proj-l")["rows"]) == 40
    return w, ids


def test_click_row_31_loads_that_session(forty):
    """点第 31 条会话行：会话被加载（当前会话切换、正文恢复）。"""
    from src import agent
    w, ids = forty
    # 展示按更新时间倒序（新→旧）：界面上的第 31 行是第 31 新的会话
    post(w, t="openSession", key=group(w, "proj-l")["rows"][30]["key"])
    active = _session.get_active()
    assert agent.current_session_id == active.current_session_id == ids[-1 - 30]
    assert any(getattr(m, "content", "") == "pl 009 的对话正文" for m in active.chat_history)
    assert [r["title"][:6] for r in group(w, "proj-l")["rows"] if r["current"]] == ["pl 009"]


def test_delete_asks_first_and_cancel_keeps_everything(w, tmp_path, monkeypatch):
    """「⋯」菜单 → 删除会话：先弹危险确认（写着是哪个会话）；点取消什么都不删。"""
    from src.ui import dialogs
    ids = _make_sessions(3, project=_register_project(tmp_path, "proj-c"), tag="pc")
    w._refresh_session_list()
    asked = []
    monkeypatch.setattr(dialogs, "confirm_danger", lambda *a, **k: asked.append((a, k)) or False)
    row = group(w, "proj-c")["rows"][0]
    menu(w, monkeypatch, row, "删除会话")
    assert len(asked) == 1 and "删除" in asked[0][0][1] and row["title"] in asked[0][0][2], asked
    assert os.path.exists(os.path.join(paths.memory_dir(), f"{ids[-1]}.json")) and group(w, "proj-c")["count"] == 3, "取消：什么都不删"


def test_delete_row_31_really_deletes(forty, monkeypatch):
    """第 31 条从「⋯」菜单删除：索引条目与正文一并删除，后续保存不复活。"""
    from src import agent
    from src.ui import dialogs
    monkeypatch.setattr(dialogs, "confirm_danger", lambda *a, **k: True)   # 确认框点了「删除」
    w, ids = forty
    victim = ids[-1 - 30]                      # 界面第 31 行（展示为新→旧）
    body = os.path.join(paths.memory_dir(), f"{victim}.json")
    assert os.path.exists(body)
    menu(w, monkeypatch, group(w, "proj-l")["rows"][30], "删除会话")

    assert not os.path.exists(body)
    assert victim not in {e["id"] for e in memory.list_sessions("__all__")}
    g = group(w, "proj-l")
    assert (len(g["rows"]), g["hidden"]) == (39, 0)

    # 后续保存别的会话（索引重写）不复活被删会话
    _make_sessions(1, tag="pd-new")
    assert victim not in {e["id"] for e in memory.list_sessions("__all__")}
    assert agent.current_session_id != victim


def test_equal_timestamps_have_stable_order(w, tmp_path):
    """updated 相同的会话按 id 倒序稳定展示，刷新不换位。"""
    _make_sessions(10, project=_register_project(tmp_path, "proj-t"), tag="st")
    # 手工把同组全部条目的 updated 改成同一时刻
    with memory._LOCK:
        with open(memory.memory_index(), "r", encoding="utf-8") as f:
            index = json.load(f)
        for item in index:
            item["updated"] = "2026-01-01T00:00:00"
        memory._atomic_write_json(memory.memory_index(), index)
    for _ in range(2):
        w._refresh_session_list()
        # 稳定顺序 = id 倒序（同刻创建越晚的越靠前）。标题取首条用户消息（"st 00N 的对话正文"）
        assert [r["title"][:6] for r in group(w, "proj-t")["rows"]] == [f"st {i:03d}" for i in range(9, -1, -1)]
