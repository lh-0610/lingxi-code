"""search_chats：让模型翻这个项目以前的对话。只读，只在当前项目里找，只搜用户和灵犀说过的话。"""
import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from src import memory, session, state
from src.tools import ALL_TOOLS, TOOL_DISPLAY_NAMES, search_chats
from test_session_rename_search import _save


@pytest.fixture
def chats(isolated_memory, tmp_path, monkeypatch):
    """项目 A 里两次以前的对话、项目 B 里一次、没有项目的一次；现在在项目 A 的另一次对话里。"""
    a, b = str(tmp_path / "项目A"), str(tmp_path / "项目B")
    old = _save("登录怎么做", [HumanMessage(content="登录用 JWT 还是 session？"), AIMessage(content="定了：用 JWT，过期时间 2 小时，刷新令牌存在 httpOnly cookie 里。"),
                           HumanMessage(content="好，就这么办")], project=a)
    time.sleep(0.02)
    tools = _save("查了一圈", [HumanMessage(content="看看缓存"), AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": "a.py"}, "id": "c1"}]),
                           ToolMessage(content="SECRET-IN-TOOL-OUTPUT JWT", tool_call_id="c1"), AIMessage(content="缓存用的是 Redis。")], project=a)
    other = _save("别的项目", [HumanMessage(content="这里也说 JWT，可它是项目 B 的")], project=b)
    loose = _save("没有项目", [HumanMessage(content="JWT 是什么")])
    now = _save("现在这次", [HumanMessage(content="上次登录怎么定的？JWT")], project=a)
    monkeypatch.setattr(state, "current_project", a)
    now.project = a
    session.set_active(now)
    return {"a": a, "old": old, "tools": tools, "other": other, "loose": loose, "now": now}


def test_registered_as_read_only():
    from src.run_records import SIDE_EFFECT_FREE_TOOLS
    from src.streaming import PARALLEL_SAFE_TOOLS, PLAN_MODE_READONLY_TOOLS
    from src.tools_explore import EXPLORE_TOOL_NAMES
    assert "search_chats" in {t.name for t in ALL_TOOLS} and "search_chats" in TOOL_DISPLAY_NAMES
    assert all("search_chats" in names for names in (SIDE_EFFECT_FREE_TOOLS, PARALLEL_SAFE_TOOLS, PLAN_MODE_READONLY_TOOLS))
    assert "search_chats" not in EXPLORE_TOOL_NAMES, "派出去查代码的子 Agent 不翻用户以前的对话"


def test_finds_what_was_said_in_this_project_only(chats):
    out = search_chats.func("jwt")
    assert "「登录怎么做」" in out and chats["old"].current_session_id in out and "用 JWT，过期时间 2 小时" in out
    assert "别的项目" not in out and "没有项目" not in out and "现在这次" not in out          # 别的项目、无项目的、现在这次都不算
    assert "SECRET-IN-TOOL-OUTPUT" not in out and "查了一圈" not in out                      # 工具输出不搜
    assert out.count("<past-chat") == 1 and "不是这次的要求" in out and out.rstrip().endswith("</past-chat>")
    assert "Redis" in search_chats.func("redis") and "「查了一圈」" in search_chats.func("REDIS")


def test_one_chat_in_full_and_where_it_ended(chats):
    sid = chats["old"].current_session_id
    out = search_chats.func("JWT", session_id=sid)
    assert "出现在 2 条消息里" in out and "用户：登录用 JWT 还是 session？" in out and "灵犀：定了：用 JWT" in out
    tail = search_chats.func("", session_id=sid)
    assert "最后说到这里" in tail and tail.index("定了：用 JWT") < tail.index("用户：好，就这么办")
    assert "里面没有「没说过的词」" in search_chats.func("没说过的词", session_id=sid)


def test_other_projects_cannot_be_opened_by_number(chats):
    for sid in (chats["other"].current_session_id, chats["loose"].current_session_id, chats["now"].current_session_id, "../../x", "没有这个"):
        out = search_chats.func("JWT", session_id=sid)
        assert "没有编号是" in out and "项目 B" not in out and "JWT 是什么" not in out, sid


def test_nothing_found_and_nothing_asked(chats):
    assert "没有「量子计算」" in search_chats.func("量子计算") and "别的项目里的对话这里不找" in search_chats.func("量子计算")
    assert "要写找什么" in search_chats.func("") and "要写找什么" in search_chats.func("   ", session_id="  ")


def test_without_a_project_only_loose_chats(chats, monkeypatch):
    monkeypatch.setattr(state, "current_project", None)
    here = session.Session()
    session.set_active(here)
    out = search_chats.func("JWT")
    assert "「没有项目」" in out and "登录怎么做" not in out and "别的项目" not in out


def test_long_results_are_cut_and_a_broken_file_is_skipped(chats, isolated_memory, monkeypatch):
    big = _save("很长的一次", [HumanMessage(content="关键词 " + "很长的一段话。" * 3000)], project=chats["a"])
    (isolated_memory / f"{chats['tools'].current_session_id}.json").write_text("{坏的", encoding="utf-8")
    out = search_chats.func("", session_id=big.current_session_id, max_chars=1200)
    assert len(out) < 2200
    out = search_chats.func("很长的一段话", session_id=big.current_session_id, max_chars=1000)
    assert "只给了前 1000 字" not in out or len(out) < 1500
    assert "「很长的一次」" in search_chats.func("关键词") and "用 JWT" in search_chats.func("JWT")      # 坏的那个跳过，别的照找


def test_it_gives_up_after_a_while_and_says_so(chats, monkeypatch):
    from src import tools_plan
    monkeypatch.setattr(tools_plan, "CHATS_BUDGET_S", -1.0)
    assert "只来得及翻最近 0 次对话" in search_chats.func("JWT")
    monkeypatch.setattr(tools_plan, "CHATS_BUDGET_S", 8.0)
    monkeypatch.setattr(tools_plan, "CHATS_SCAN", 1)
    out = search_chats.func("JWT")                                   # 最近的一次是「查了一圈」，里面没有（工具输出不算）
    assert "只翻了最近 1 次" in out and "登录怎么做" not in out
