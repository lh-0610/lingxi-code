"""后台子 Agent：派出不等、看进度收回、运行中发消息、结束后续跑、停掉；主 Agent 结束前收回。

对标 Codex（spawn_agent / send_message / wait_agent / stop_agent）、Qwen Code（agent /
send_message / list_agents）、Cline 团队工具。灵犀原来的 spawn_agents 只能一次性等全部跑完，
没跑完的隔离区留着却没法接着做。

要钉住的：
- wait=False 立刻返回编号，子 Agent 在后台跑；agent_status 收回时才合并，合并照旧作废父会话验证；
- 运行中的消息在子 Agent 下一次调用模型前交给它；它正要结束时来的消息也不丢；
- 没合并的（未验证 / 失败 / 停掉 / 超时）可以带着原上下文在原隔离区续跑；合并过的不能；
- 主 Agent 想结束时还有没收回的：先提醒一次，再结束就停掉、不合并、记 unverified；
- 卡在工具里不理停止的子 Agent，wait=True 也不会让主 Agent 一直等。
"""
import threading
import time
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from src.agent_result import AgentResult
from test_agent_outcomes import model_stream, repo, runtime  # noqa: F401  夹具按名字导入才生效


def _until(cond, seconds=10):
    deadline = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < deadline, "等太久了"
        time.sleep(0.02)


def _parent(runtime):
    _agent, parent, _ui = runtime
    parent.is_subagent = False          # runtime 夹具为别的用例把父会话设成了子 Agent
    return parent


def _blocking_loop(release, write="value = 2\n", outcome="completed"):
    """子 Agent 的假循环：写一处改动，等 release（或被停止），再交回结果。"""
    from src import session

    def loop(ui):
        sess = session.current_session()
        Path(sess.worktree, "app.py").write_text(write, encoding="utf-8")
        while not release.is_set():
            if sess.stop_flag:
                return AgentResult("cancelled", "stopped")
            time.sleep(0.02)
        return AgentResult(outcome) if isinstance(outcome, str) else outcome
    return loop


class TestBackground:
    def test_spawn_without_waiting_returns_ids_and_status_collects_later(
            self, runtime, repo, monkeypatch):
        from src import subagent
        parent = _parent(runtime)
        release = threading.Event()
        monkeypatch.setattr(subagent, "_run_agent_loop", _blocking_loop(release))
        t0 = time.monotonic()
        out = subagent.spawn(["改 app.py"], str(repo), wait=False)
        assert time.monotonic() - t0 < 5 and out[0]["agent_id"] == "a1" and out[0]["status"] == "running"
        _until(lambda: subagent.status(parent)[0]["status"] == "running")
        assert (repo / "app.py").read_text() == "value = 1\n"       # 没收回就不合并
        release.set()
        done = subagent.status(parent, ["a1"], wait_seconds=10)[0]
        assert done["status"] == "completed" and done["merge"] == "ok", done
        assert (repo / "app.py").read_text() == "value = 2\n"
        assert "app.py" in parent.verification["dirty_files"]       # 合并后旧验证作废
        assert subagent.status(parent)[0]["status"] == "collected"

    def test_parent_stop_stops_background_children(self, runtime, repo, monkeypatch):
        from src import subagent
        parent = _parent(runtime)
        monkeypatch.setattr(subagent, "_run_agent_loop", _blocking_loop(threading.Event()))
        subagent.spawn(["改"], str(repo), wait=False)
        _until(lambda: subagent.status(parent)[0]["status"] == "running")
        parent.stop_flag = True
        done = subagent.status(parent, wait_seconds=10)[0]
        assert done["status"] == "cancelled" and done["merge"] == "skipped"
        assert (repo / "app.py").read_text() == "value = 1\n"

    def test_a_child_past_its_time_limit_is_stopped_and_not_merged(self, runtime, repo, monkeypatch):
        from src import subagent
        parent = _parent(runtime)
        monkeypatch.setattr(subagent, "_TIMEOUT_SECONDS", 1)
        monkeypatch.setattr(subagent, "_run_agent_loop", _blocking_loop(threading.Event()))
        subagent.spawn(["改"], str(repo), wait=False)
        done = subagent.status(parent, wait_seconds=10)[0]
        assert done["status"] == "limit_reached" and done["merge"] == "timeout"
        assert done["resumable"] and (repo / "app.py").read_text() == "value = 1\n"

    def test_waiting_spawn_does_not_hang_on_a_child_that_ignores_stop(self, runtime, repo, monkeypatch):
        from src import session, subagent
        _parent(runtime)
        monkeypatch.setattr(subagent, "_TIMEOUT_SECONDS", 1)
        monkeypatch.setattr(subagent, "_STUCK_GRACE", 1)
        hold = threading.Event()

        def stuck(ui):
            Path(session.current_session().worktree, "app.py").write_text("x\n", encoding="utf-8")
            hold.wait(20)                       # 卡在工具里，不看 stop_flag
            return AgentResult("completed")

        monkeypatch.setattr(subagent, "_run_agent_loop", stuck)
        t0 = time.monotonic()
        result = subagent.spawn(["改"], str(repo))[0]
        hold.set()
        assert time.monotonic() - t0 < 8
        assert result["status"] == "limit_reached" and result["merge"] == "timeout"
        assert (repo / "app.py").read_text() == "value = 1\n"


    def test_a_child_still_queued_behind_a_stuck_one_counts_as_timed_out(
            self, runtime, repo, monkeypatch):
        """名额被卡住的子 Agent 占着，排队的那个一直没开跑、没有时限可算：
        到点也要按超时收回（不合并），不能报成"没返回结果"的失败。"""
        from src import session, subagent
        _parent(runtime)
        monkeypatch.setattr(subagent, "_TIMEOUT_SECONDS", 1)
        monkeypatch.setattr(subagent, "_STUCK_GRACE", 1)
        monkeypatch.setattr(subagent, "_MAX_CONCURRENT", 1)
        monkeypatch.setattr(subagent, "_SEMAPHORE", threading.Semaphore(1))
        hold = threading.Event()

        def stuck(ui):
            Path(session.current_session().worktree, "app.py").write_text("x\n", encoding="utf-8")
            hold.wait(20)
            return AgentResult("completed")

        monkeypatch.setattr(subagent, "_run_agent_loop", stuck)
        results = subagent.spawn(["卡住的", "排队的"], str(repo))
        hold.set()
        assert [r["status"] for r in results] == ["limit_reached", "limit_reached"], results
        assert (repo / "app.py").read_text() == "value = 1\n"


class TestMessagesAndResume:
    def test_message_to_a_running_child_goes_to_its_inbox(self, runtime, repo, monkeypatch):
        from src import subagent
        parent = _parent(runtime)
        release = threading.Event()
        monkeypatch.setattr(subagent, "_run_agent_loop", _blocking_loop(release))
        subagent.spawn(["改"], str(repo), wait=False)
        reply = subagent.send(parent, "a1", "顺便把注释也改掉")
        assert "下一次调用模型前" in reply
        run = parent.child_agents["a1"]
        assert list(run.session.parent_inbox) == ["顺便把注释也改掉"]
        assert subagent.status(parent)[0]["inbox"] == 1
        release.set()
        subagent.status(parent, wait_seconds=10)

    def test_the_child_loop_reads_the_message_before_its_next_model_call(self, runtime, monkeypatch):
        """真 agent_loop：消息在调用模型前进历史；正要结束时到的消息，回答留下、接着处理。"""
        from src import session
        agent, parent, ui = runtime
        child = parent                       # runtime 的会话本来就是子 Agent，直接拿来跑
        child.parent_inbox.append("先看 README")
        seen = []

        def first():
            seen.append([m.content for m in child.chat_history if isinstance(m, HumanMessage)])
            child.parent_inbox.append("再加一条测试")       # 模型说话期间又来一条
            return [AIMessageChunk(content="做完了")]

        def second():
            seen.append([m.content for m in child.chat_history if isinstance(m, HumanMessage)])
            return [AIMessageChunk(content="测试也加了")]

        model = model_stream(monkeypatch, agent, [first, second])
        session.bind_thread(child)
        result = agent.agent_loop(ui)
        assert model.calls == 2, result
        assert any("先看 README" in c for c in seen[0])
        assert any("再加一条测试" in c for c in seen[1])
        ai_texts = [m.content for m in child.chat_history if isinstance(m, AIMessage)]
        assert "做完了" in ai_texts and "测试也加了" in ai_texts   # 第一段回答没被吞

    def test_an_unmerged_child_resumes_with_its_context_in_the_same_worktree(
            self, runtime, repo, monkeypatch):
        from src import session, subagent
        parent = _parent(runtime)
        calls = []

        def loop(ui):
            sess = session.current_session()
            calls.append([str(m.content) for m in sess.chat_history])
            if len(calls) == 1:
                Path(sess.worktree, "app.py").write_text("value = 2\n", encoding="utf-8")
                return AgentResult("unverified", "没跑测试")
            assert Path(sess.worktree, "app.py").read_text() == "value = 2\n"   # 同一个隔离区
            Path(sess.worktree, "app.py").write_text("value = 3\n", encoding="utf-8")
            return AgentResult("completed")

        monkeypatch.setattr(subagent, "_run_agent_loop", loop)
        first = subagent.spawn(["改 app.py"], str(repo))[0]
        assert first["status"] == "unverified" and first["resumable"]
        assert "已在原来的隔离区里接着做" in subagent.send(parent, "a1", "补上测试再交")
        done = subagent.status(parent, ["a1"], wait_seconds=10)[0]
        assert done["status"] == "completed" and done["merge"] == "ok", done
        assert (repo / "app.py").read_text() == "value = 3\n"
        assert "改 app.py" in calls[1][1] and "补上测试再交" in calls[1][-1]   # 带着原上下文

    def test_merged_unknown_and_broken_children_cannot_resume(self, runtime, repo, monkeypatch):
        from src import subagent
        parent = _parent(runtime)
        monkeypatch.setattr(subagent, "_run_agent_loop", _blocking_loop(_set_event()))
        subagent.spawn(["改"], str(repo))
        assert "已经合并回项目" in subagent.send(parent, "a1", "再改改")
        assert "没有编号" in subagent.send(parent, "a9", "x")
        assert "不能为空" in subagent.send(parent, "a1", "  ")

    def test_stop_keeps_the_worktree_and_allows_resuming(self, runtime, repo, monkeypatch):
        from src import subagent
        parent = _parent(runtime)
        monkeypatch.setattr(subagent, "_run_agent_loop", _blocking_loop(threading.Event()))
        subagent.spawn(["改"], str(repo), wait=False)
        _until(lambda: subagent.status(parent)[0]["status"] == "running")
        assert "已请求 a1 停止" in subagent.stop(parent, "a1")
        done = subagent.status(parent, wait_seconds=10)[0]
        assert done["status"] == "cancelled" and done["resumable"]
        assert (repo / "app.py").read_text() == "value = 1\n"


def _set_event():
    e = threading.Event()
    e.set()
    return e


class TestParentGate:
    def test_ending_with_children_out_reminds_once_then_stops_them_unmerged(
            self, runtime, repo, monkeypatch):
        from src import session, subagent
        agent, parent, ui = runtime
        parent = _parent(runtime)
        session.bind_thread(parent)
        monkeypatch.setattr(subagent, "_run_agent_loop", _blocking_loop(threading.Event()))
        subagent.spawn(["改"], str(repo), wait=False)
        text, rerun, result = agent._child_agents_gate(ui, "都做完了")
        assert rerun and result is None
        assert "agent_status" in str(parent.chat_history[-1].content)
        text, rerun, result = agent._child_agents_gate(ui, "都做完了")
        assert not rerun and result.status == "unverified"
        assert text.startswith("有子 Agent 没收回") and "都做完了" in text
        _until(lambda: parent.child_agents["a1"].finished)
        assert (repo / "app.py").read_text() == "value = 1\n"
        # 已收回（放弃）的不再挡下一次结束
        assert agent._child_agents_gate(ui, "好")[1] is False

    def test_no_children_no_gate(self, runtime):
        agent, parent, ui = runtime
        _parent(runtime)
        assert agent._child_agents_gate(ui, "好") == ("好", False, None)


class TestTools:
    def test_subagents_cannot_manage_subagents(self, runtime):
        from src import tools
        _agent, parent, _ui = runtime                 # runtime 的会话是子 Agent
        for fn, args in ((tools.agent_status, {}), (tools.message_agent, {"agent_id": "a1", "message": "x"}),
                         (tools.stop_agent, {"agent_id": "a1"})):
            assert "子 Agent 不能管理" in fn.invoke(args)

    def test_status_tool_reports_progress_and_resumability(self, runtime, repo, monkeypatch):
        from src import subagent, tools
        _parent(runtime)
        monkeypatch.setattr(subagent, "_run_agent_loop", _blocking_loop(
            _set_event(), outcome=AgentResult("unverified", "没跑测试")))
        subagent.spawn(["改"], str(repo), wait=False)
        text = tools.agent_status.invoke({"wait_seconds": 10})
        assert "[a1] 状态=unverified" in text and "message_agent" in text

    def test_plan_mode_lets_stop_through_but_not_status(self):
        from src.streaming import PLAN_MODE_READONLY_TOOLS
        assert "stop_agent" in PLAN_MODE_READONLY_TOOLS
        assert "agent_status" not in PLAN_MODE_READONLY_TOOLS     # 收回时会合并、写项目
        assert "message_agent" not in PLAN_MODE_READONLY_TOOLS
