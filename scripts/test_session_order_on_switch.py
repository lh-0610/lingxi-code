"""切会话不改侧栏顺序（用户实测：点哪个会话，哪个就跑到第一个）。

根因：切会话前会把当前会话存一遍，而每次保存都把 updated 刷成现在——侧栏按 updated 倒序，
看过一眼的会话就被顶到最前。现在只有对话内容真的变了才刷新 updated。
"""
import json
import os
import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from fake_shell import one_window, ready
from src import memory, session as _session
from src.loop import loop
from src.paths import memory_dir, memory_index


def _save(title, text, sid):
    s = _session.Session()
    s.current_session_id = sid
    s.current_session_title = title
    s.chat_history = [SystemMessage(content="sys"), HumanMessage(content=text),
                      AIMessage(content="好的")]
    memory.save_session(session=s)
    return s


def _index_updated():
    with open(memory_index(), encoding="utf-8") as f:
        return {e["id"]: e["updated"] for e in json.load(f)}


def _body_updated(sid):
    with open(os.path.join(memory_dir(), f"{sid}.json"), encoding="utf-8") as f:
        return json.load(f)["updated"]


def test_unchanged_save_keeps_updated(isolated_memory):
    s = _save("A", "hi", "20261117_000000_000001")
    before_index, before_body = _index_updated()[s.current_session_id], _body_updated(s.current_session_id)
    time.sleep(0.01)
    memory.save_session(session=s)                 # 内容没变：切会话时的那次保存
    assert _index_updated()[s.current_session_id] == before_index
    assert _body_updated(s.current_session_id) == before_body


def test_regenerated_system_prompt_is_not_new_activity(isolated_memory):
    """切到会话时系统提示词按当前代码重新生成：跨天（「今天是 X 月 X 日」变了）或提示词改过
    之后，它和存盘时不一样。这不是对话内容，不能刷新 updated（用户实测：隔天点开会话又被顶到
    最前、显示「刚刚」）。"""
    s = _save("A", "hi", "20261117_000000_000003")
    before_index, before_body = _index_updated()[s.current_session_id], _body_updated(s.current_session_id)
    time.sleep(0.01)
    s.chat_history[0] = SystemMessage(content="sys\n\n# 当前日期\n今天是 2026年11月18日。")
    memory.save_session(session=s)
    assert _index_updated()[s.current_session_id] == before_index
    assert _body_updated(s.current_session_id) == before_body
    with open(os.path.join(memory_dir(), f"{s.current_session_id}.json"), encoding="utf-8") as f:
        assert "11月18日" in json.load(f)["messages"][0]["content"], "新提示词照样存下来"


def test_new_message_refreshes_updated(isolated_memory):
    s = _save("A", "hi", "20261117_000000_000002")
    before = _index_updated()[s.current_session_id]
    time.sleep(0.01)
    s.chat_history.append(HumanMessage(content="再问一句"))
    memory.save_session(session=s)
    assert _index_updated()[s.current_session_id] > before


def _as_old_versions_wrote_it(sid):
    """把会话文件改成早期版本存的样子：只有类型和内容，没有编号、来源、模型名这些后来才加的。"""
    path = os.path.join(memory_dir(), f"{sid}.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    keep = ("type", "content", "tool_calls", "tool_call_id")
    data["messages"] = [{k: m[k] for k in keep if k in m} for m in data["messages"]]
    for m in data["messages"]:
        for call in m.get("tool_calls", ()):
            call.pop("type", None)
    data = {k: data[k] for k in ("id", "title", "updated", "project", "messages")}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


@pytest.mark.parametrize("change", ["said", "answered", "called", "result", "dropped"])
def test_what_counts_as_new_activity(isolated_memory, change):
    """说的、答的、调的工具、工具的结果，变了哪样都算新活动。"""
    s = _save("A", "hi", "20261117_000000_000004")
    s.chat_history += [AIMessage(content="", tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "a.py"}}]),
                       ToolMessage(content="x = 1", tool_call_id="c1")]
    memory.save_session(session=s)
    before = _index_updated()[s.current_session_id]
    time.sleep(0.01)
    h = s.chat_history
    if change == "said":
        h[1] = HumanMessage(content="hello")
    elif change == "answered":
        h[2] = AIMessage(content="不好")
    elif change == "called":
        h[3] = AIMessage(content="", tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "b.py"}}])
    elif change == "result":
        h[4] = ToolMessage(content="x = 2", tool_call_id="c1")
    else:
        del h[3:]
    memory.save_session(session=s)
    assert _index_updated()[s.current_session_id] > before


@pytest.fixture()
def ui(isolated_memory):
    with one_window() as w:
        ready(w)
        yield w


def test_clicking_sessions_does_not_reorder_sidebar(ui):
    ids = []
    for i, title in enumerate(["最早", "中间", "最新"]):
        ids.append(_save(title, f"问题 {i}", f"20261117_00000{i}_000000").current_session_id)
        time.sleep(0.01)
    order = [e["id"] for e in memory.list_sessions("__all__")]
    for sid in (ids[0], ids[1], ids[2], ids[0]):   # 来回点
        ui._load_session(sid)
        loop.spin_once()
        time.sleep(0.01)
    ui._new_chat()                                  # 离开最后一个会话（又存一次）
    assert [e["id"] for e in memory.list_sessions("__all__")] == order


def test_opening_sessions_from_an_old_version_does_not_reorder_either(ui):
    """升级后第一次点开老会话：读进来会补上后来才有的字段（来源标记等），存回去和盘上不一样，但谁也没说话
    （用户实测：升级到 1.1.0，点一个跳一个，都变成「刚刚」）。"""
    ids = []
    for i, title in enumerate(["最早", "中间", "最新"]):
        s = _save(title, f"问题 {i}", f"20260527_00000{i}_000000")
        s.chat_history += [AIMessage(content="", tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "a.py"}}]),
                           ToolMessage(content="x = 1", tool_call_id="c1"), AIMessage(content="看完了")]
        memory.save_session(session=s)
        ids.append(s.current_session_id)
        time.sleep(0.01)
    for sid in ids:
        _session.drop(sid)                          # 关掉重开：从盘上读
        _as_old_versions_wrote_it(sid)
    before = _index_updated()
    for sid in (ids[0], ids[1], ids[2], ids[0]):
        ui._load_session(sid)
        loop.spin_once()
        time.sleep(0.01)
    ui._new_chat()
    assert _index_updated() == before
    with open(os.path.join(memory_dir(), f"{ids[0]}.json"), encoding="utf-8") as f:
        assert "legacy_unknown" in f.read(), "确实按新格式存回去了，不然没试到"
