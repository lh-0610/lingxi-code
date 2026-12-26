"""「后台」那一页里的子 Agent（src/agent_watch.py + control/background_view.py）：在干什么、一路做了什么、单独停一个。"""
import threading
import time

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage, ToolMessage

from src import agent_watch as W
from src import background, session
from src.agent_result import AgentResult
from src.control.background_view import BackgroundDesk
from test_explore import fake_model, runtime  # noqa: F401


@pytest.fixture(autouse=True)
def alone(monkeypatch):
    monkeypatch.setattr(W, "_all", type(W._all)())
    monkeypatch.setattr(background, "_tasks", {})        # 同一页还列着后台命令：别的测试留下的不算


def child(*messages):
    s = session.Session()
    s.chat_history = [SystemMessage(content="s"), HumanMessage(content="要做的"), *messages]
    return s


def call(name, **args):
    return AIMessage(content="我看看", tool_calls=[{"name": name, "args": args, "id": "1"}])


def desk(**how):
    d = BackgroundDesk(lambda *a: None)
    for k, v in how.items():
        setattr(d, k, v)
    assert d.refresh()
    return d


def test_from_waiting_to_done():
    parent = session.Session()
    parent.current_session_title = "修登录"
    session.register(parent)
    s = child(call("read_file", path="src/a.py"), ToolMessage(content="一\n二", tool_call_id="1"))
    one = W.started(s, "子 Agent a1", "改 a.py\n里的登录", parent)
    try:
        (row,) = desk().rows()
        assert row["status"] == "排队中" and row["command"] == "[子 Agent a1] 改 a.py 里的登录" and "会话 · 修登录" in row["about"]
        W.running(one)
        d = desk(selected=one)
        assert d.rows()[0]["status"] == "第 2 轮 · read_file" and d.running() == 1 and "1 运行中" in d.counts()
        assert "src/a.py" in d.output() and "   一 二\n" in d.output() and d.output().startswith("我看看\n→ ")
        v = d.detail()
        assert v["can_stop"] and v["stop"] == "停止这个子 Agent" and not v["url"] and "派它的：会话 · 修登录" in v["info"]
        before = d.output()
        s.chat_history.append(AIMessage(content="改好了"))
        assert d.output() == before + "改好了\n", "只往后加"
        W.finished(one, AgentResult("completed", ""))
        s.chat_history.clear()
        d = desk(selected=one)
        assert d.rows()[0]["status"] == "跑完了" and "改好了" in d.output() and not d.detail()["can_stop"], "过程留着，会话放掉"
        assert W._all[one].sess is None
    finally:
        session.drop(parent.key)


@pytest.mark.parametrize("result, said, color", [(AgentResult("cancelled", "父任务停了"), "停下了：父任务停了", "text_dim"), (AgentResult("failed", "连不上"), "没跑成：连不上", "badge_warn_text"),
                                                 (AgentResult("limit_reached", "超过时限"), "到上限停下了：超过时限", "badge_warn_text"), (None, "没跑成", "badge_warn_text")])
def test_how_it_ended(result, said, color):
    one = W.started(child(), "x", "y", session.Session())
    W.finished(one, result)
    W.finished(one, AgentResult("completed", ""))
    row = desk().rows()[0]
    assert (row["status"], row["color"]) == (said, color)


def test_stopping_only_that_one():
    a, b = child(), child()
    first, second = W.started(a, "甲", "x", session.Session()), W.started(b, "乙", "y", session.Session())
    W.running(first)
    d = desk(selected=first)
    assert not d.stop(first), "状态变了，界面要重新取一遍"
    d.refresh()
    assert a.stop_flag and not b.stop_flag and d.detail()["feedback"].startswith("已请它停下") and not d.detail()["can_stop"]
    W.finished(first, AgentResult("cancelled", ""))
    assert not W.stop(first) and not W.stop("agent-没有")
    assert not W._all[second].asked_to_stop


def test_only_the_current_conversations_own(monkeypatch):
    mine, other = session.Session(), session.Session()
    W.started(child(), "甲", "x", mine)
    W.started(child(), "乙", "y", other)
    before = session.get_active()
    session.set_active(mine)
    try:
        assert [r["command"] for r in desk(mine=True).rows()] == ["[甲] x"] and len(desk().rows()) == 2
    finally:
        session.set_active(before)


def test_old_ones_make_room(monkeypatch):
    monkeypatch.setattr(W, "KEEP", 3)
    running = W.started(child(), "一直在跑", "x", session.Session())
    for n in range(6):
        W.finished(W.started(child(), str(n), "x", session.Session()), AgentResult("completed", ""))
    W.started(child(), "新的", "x", session.Session())
    assert running in W._all and len(W._all) <= 4


def test_a_very_long_one_is_cut(monkeypatch):
    monkeypatch.setattr(W, "MOST_CHARS", 100)
    one = W.started(child(*[AIMessage(content="长" * 30) for _ in range(9)]), "x", "y", session.Session())
    assert W.transcript(one).count("长" * 30) == 3 and "没有列出来" in W.transcript(one)


def test_a_real_one_shows_up_while_it_works(runtime, monkeypatch):  # noqa: F811
    agent, parent, _project = runtime
    gate = threading.Event()

    def slow():
        gate.wait(10)
        return [AIMessageChunk(content="app.py:1 报告")]
    model = fake_model(monkeypatch, agent, [[AIMessageChunk(content="", tool_calls=[{"name": "read_file", "args": {"path": "app.py"}, "id": "r1"}])], slow])
    monkeypatch.setattr(agent, "resolve_bound_llm", lambda sess: (model, model))
    from src.tools_explore import explore
    out = []

    def work():
        session.bind_thread(parent)
        out.append(explore.invoke({"question": "send 在哪", "thoroughness": "quick"}))
    t = threading.Thread(target=work)
    t.start()
    end = time.monotonic() + 15
    while model.calls < 2 and time.monotonic() < end:
        time.sleep(.02)
    (snap,) = W.snapshots()
    assert snap["running"] and "read_file" in snap["doing"] and snap["command"] == "[查代码] send 在哪" and snap["owner_id"] == parent.background_owner_id
    gate.set()
    t.join(15)
    assert "报告" in out[0] and W.snapshots()[0]["end"] == "跑完了" and "app.py:1 报告" in W.transcript(snap["bg_id"])


def test_a_wrong_kind_of_argument_does_not_leave_it_running(runtime, monkeypatch):  # noqa: F811
    """模型把 paths 写成 5：以前画工具那一行就抛，过程也写不出来，那一页一直是「在跑」。"""
    from src.tools_explore import explore
    agent, parent, _project = runtime
    fake_model(monkeypatch, agent, [[AIMessageChunk(content="", tool_call_chunks=[{"name": "read_files", "args": '{"paths": 5}', "id": "1", "index": 0}])], [AIMessageChunk(content="app.py:1 报告")]])
    assert "报告" in explore.invoke({"question": "看看", "thoroughness": "quick"})
    (snap,) = W.snapshots()
    assert not snap["running"] and snap["end"] == "跑完了" and "app.py:1 报告" in W.transcript(snap["bg_id"])


def test_any_arguments_can_be_described():
    from src import streaming, tools
    for name in tools.get_tool_map():
        for args in ({}, None, [], dict.fromkeys(("path", "paths", "pages", "changes", "parts", "agent", "steps", "cell", "text", "sql", "files", "refs", "tasks", "items", "command", "stdin"), 5)):
            shown, detail = streaming.describe_tool_call(name, args)
            assert isinstance(shown, str) and isinstance(detail, str | int), (name, args)


def test_done_is_done_even_when_it_cannot_be_written_down(monkeypatch):
    one = W.started(child(AIMessage(content="x")), "甲", "乙", session.Session())
    W.running(one)
    monkeypatch.setattr(W, "_written", lambda sess: (W.snapshots()[0]["running"] or pytest.fail("文字还没写好就说跑完了，那一页会闪一下空")) and 1 / 0)
    W.finished(one, AgentResult("completed", ""))
    assert not W.snapshots()[0]["running"] and W._all[one].sess is None and "没能写出来" in W.transcript(one)


def test_finishing_while_it_is_being_looked_at():
    class Sess:
        worktree, current_model_index, stop_flag = "", 0, False

        @property
        def chat_history(self):
            W._all[one].sess = None                      # 正看着，那边跑完放掉了
            return [SystemMessage(content="s"), HumanMessage(content="x"), AIMessage(content="一句")]
    one = W.started(Sess(), "甲", "乙", session.Session())
    W.running(one)
    held = W._all[one].sess
    assert W.snapshots()[0]["doing"] == "第 2 轮"
    W._all[one].sess = held
    assert W.transcript(one) == "一句\n"


def test_no_thread_to_run_on(runtime, monkeypatch):  # noqa: F811
    from src import subagent
    from src.tools_explore import explore
    agent, parent, project = runtime
    fake_model(monkeypatch, agent, [[AIMessageChunk(content="x")]])
    monkeypatch.setattr(threading.Thread, "start", lambda self: (_ for _ in ()).throw(RuntimeError("can't start new thread")))
    assert "没能开始" in explore.invoke({"question": "看看"})
    run = subagent._ChildRun(task="改", index=1, session=child(), child_id="c", ui=None, agent_id="a1")
    subagent._start(run, parent)
    assert run.finished and run.thread is None and "没能开始" in run.error
    assert [s["running"] for s in W.snapshots()] == [False, False] and all("没跑成" in s["end"] for s in W.snapshots())
