"""/goal（src/goals.py、agent._goal_gate）：没通过就接着修。模型是假的，主循环、检查命令、窗口后台都是真的。"""
import sys
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage

from src import goals, hooks, models, session, state
from test_cli_headless import say, tool
from test_schedules import apart, desk  # noqa: F401
from test_shell_view import spin, ui, window  # noqa: F401


@pytest.mark.parametrize("typed, command, what", [("pytest -q", "pytest -q", ""), ("pytest -q\n把登录修好\n别动别的", "pytest -q", "把登录修好\n别动别的"), (" `npm test` \n\n x", "npm test", "x"), ("", "", ""), ("\n\n", "", "")])
def test_what_was_typed(typed, command, what):
    assert goals.parse(typed) == (command, what)


@pytest.fixture
def go(desk, monkeypatch):  # noqa: F811
    """go(脚本, 要做的事) → 会话。检查：app.py 里写着 value = 2。"""
    (desk.home / "check.py").write_text("import sys; t = open('app.py').read(); print('现在是', t.strip()); sys.exit('value = 2' not in t)\n", encoding="utf-8")
    monkeypatch.setattr(state, "current_project", str(desk.home))
    desk.w._new_chat()
    session.get_active().permission_mode = "accept_edits"
    session.get_active().current_model_index = next(i for i, m in enumerate(models.MODEL_LIST) if m[1] not in ("claude-code", "ollama"))

    def run(script, what="把 value 改成 2", command=f'"{sys.executable}" check.py'):
        go.model = desk.model(script)
        assert desk.w._run_builtin("goal", f"{command}\n{what}")
        sess = session.get_active()
        spin(lambda: not sess.is_generating, 60000, "跑完")
        return sess
    go = run
    return run


def edit(n, cid):
    return tool("write_file", {"path": "app.py", "content": f"value = {n}\n"}, cid)


def last(sess):
    return str(sess.chat_history[-1].content)


def handed_back(sess):
    return [str(m.content) for m in sess.chat_history if "[目标还没达到]" in str(m.content)]


def test_it_goes_on_until_the_check_passes(go, desk):  # noqa: F811
    sess = go([edit(5, "1"), say("改好了。"), edit(2, "2"), tool("git_diff", {}, "3"), say("这次对了。")])
    (back,) = handed_back(sess)
    assert "现在是 value = 5" in back and "第 1 / 10 次" in back
    assert "目标达到了" in last(sess) and "核对了 2 次" in last(sess) and "这次对了" in last(sess)
    assert any(str(m.content) == "改好了。" for m in sess.chat_history), "它说过什么留着，下一次才知道自己试过什么"
    first = next(m for m in sess.chat_history if type(m).__name__ == "HumanMessage")
    assert "把 value 改成 2" in first.content and "check.py" in first.content and first.additional_kwargs["lingxi_command"].startswith("/goal ")
    assert sess.goal is None and (desk.home / "app.py").read_text() == "value = 2\n"


def test_stuck_on_the_same_output_stops(go):
    sess = go([say("修不了。")])
    assert len(handed_back(sess)) == goals.SAME - 1 and "目标没达到" in last(sess) and "一模一样" in last(sess)
    assert sess.last_result["outcome"] == "unverified", "没达到不能算做完"


def test_there_is_an_end(go, monkeypatch):
    monkeypatch.setattr(goals, "LIMIT", 4)
    steps = []
    for n, word in enumerate(("one", "two", "three", "four", "five", "six")):
        steps += [tool("write_file", {"path": "app.py", "content": f"{word}\n"}, f"w{n}"), say(word)]
    sess = go(steps)
    assert len(handed_back(sess)) == 3 and "核对了 4 次都没达到" in last(sess)


def test_already_true_costs_nothing_more(go, desk):  # noqa: F811
    (desk.home / "app.py").write_text("value = 2\n", encoding="utf-8")
    sess = go([say("本来就是 2。")])
    assert handed_back(sess) == [] and "核对了 1 次" in last(sess)


def test_changed_again_after_passing_is_checked_again():
    from langchain_core.messages import AIMessage
    goal = goals.new("x")
    assert not goals.still_passed(goal, [])
    goal["passed_at"] = 0

    def said(name):
        return AIMessage(content="", tool_calls=[{"name": name, "args": {}, "id": "1"}])
    assert goals.still_passed(goal, [said("read_file"), said("git_diff")]) and not goals.still_passed(goal, [said("read_file"), said("edit_file")])


def test_only_times_do_not_make_an_output_new():
    same = goals._shape("1 failed in 2.31s at 0x7f\n2026-12-26 10:11:12,345 完 12ms 3 秒")
    assert same == goals._shape("1 failed in 19.8s at 0xab\n2026-12-27 01:01:02,999 完 7ms 40 秒") and same != goals._shape("2 failed in 2.31s at 0x7f\n2026-12-26 10:11:12,345 完 12ms 3 秒")
    a, b = ("[INFO] Finished at: 2026-12-26T10:11:12+08:00 /tmp/tmpab12/x port localhost:51234 pid 991 run 7f3a9c21", "[INFO] Finished at: 2026-12-26T10:19:02+08:00 /tmp/tmpzz98/x port localhost:49001 pid 17 run 0b77de90")
    assert goals._shape(a) == goals._shape(b), "Maven 的时间、临时文件夹、端口、进程号每次都不一样"
    for a, b in (("覆盖率 40%", "覆盖率 45%"), ("p95 = 180ms", "p95 = 105ms"), ("latency=2.5s", "latency=1.5s"), ("15 errors", "12 errors"), ("3 failed, 5 passed", "1 failed, 7 passed"), ("score 0.71", "score 0.74")):
        assert goals._shape(a) != goals._shape(b), "数字在变就是有进展"


def test_the_command_runs_as_typed(go, desk):  # noqa: F811
    (desk.home / "say.py").write_text("import sys; print('参数', sys.argv[1:], '输入', repr(sys.stdin.read())); sys.exit(1)\n", encoding="utf-8")
    sess = go([say("好了。")], command=f'"{sys.executable}" say.py {{file}}')
    assert "参数 ['{file}'] 输入 ''" in handed_back(sess)[0], "不是钩子：不换 {file}，也不塞一段 JSON 进去"


def test_too_slow_a_check_is_not_run_again(go, monkeypatch):
    monkeypatch.setattr(goals, "TIMEOUT_S", 1)
    sess = go([say("好了。")], command=f'"{sys.executable}" -c "import time; time.sleep(60)"')
    assert handed_back(sess) == [] and "没跑完，不再继续" in last(sess)


def test_never_more_than_the_limit(go, desk, monkeypatch):  # noqa: F811
    """最后一次通过了，又被别的检查交回去改过：次数用完就不再跑，照实说。"""
    from src import agent
    monkeypatch.setattr(goals, "LIMIT", 2)
    turns, ran, really = iter([True, True]), [], goals.check

    def back(_ui, result, text):
        again = next(turns, False)
        if again:
            state.chat_history.append(HumanMessage(content="还差一点，再改改"))
        return result, text, again, []
    monkeypatch.setattr(agent, "_finish_hooks_gate", back)
    monkeypatch.setattr(goals, "check", lambda *a: ran.append(1) or really(*a))
    sess = go([edit(5, "1"), say("一"), edit(2, "2"), say("二"), edit(3, "3"), say("三"), edit(4, "4"), say("四")])
    assert len(ran) == 2 and "目标没达到" in last(sess) and "之后又改过" in last(sess) and (desk.home / "app.py").read_text() == "value = 4\n"


def test_stopping_while_it_is_being_checked_keeps_the_goal(go, desk, monkeypatch):  # noqa: F811
    """核对最长一刻钟，正是最可能点停止的时候：接着干的时候还要核对。"""
    def stopped(goal, _history):
        goal["runs"], session.current_session().stop_flag = 1, True
        return SimpleNamespace(outcome=hooks.STOPPED)
    monkeypatch.setattr(goals, "check", stopped)
    sess = go([say("改好了。")])
    assert sess.goal and sess.goal["command"].endswith("check.py")


def test_editing_the_goal_message_sets_it_again(go, desk, monkeypatch):  # noqa: F811
    from src import agent
    sess = go([edit(2, "1"), say("好了。")])
    w, shown = desk.w, []
    assert sess.goal is None
    index = next(i for i, m in enumerate(sess.chat_history) if type(m).__name__ == "HumanMessage")
    command = f'"{sys.executable}" check.py'

    def box(answer):
        monkeypatch.setattr(w, "_show_timeline_edit_dialog", lambda text, note=None: shown.append(text) or answer)
    box("/goal")
    monkeypatch.setattr(agent, "truncate_history", lambda *a, **k: pytest.fail("还没问清楚就截断了"))
    w._on_user_edit(index)
    assert shown == [f"/goal {command}\n把 value 改成 2"], "给他看当初打的字，不是展开的那一大段"
    monkeypatch.undo()
    monkeypatch.setattr(state, "current_project", str(desk.home))
    model = desk.model([say("本来就对。")])
    monkeypatch.setattr(w, "_show_timeline_edit_dialog", lambda text, note=None: f"/goal {command}\n再看一遍")
    w._on_user_edit(index)
    spin(lambda: not sess.is_generating, 60000, "跑完")
    assert "目标达到了" in last(sess) and len(model.seen) == 1 and sum("再看一遍" in str(m.content) for m in sess.chat_history) == 1


def test_going_back_past_it_drops_it():
    from langchain_core.messages import AIMessage, SystemMessage

    from src import memory, task_state

    def asked(text, label=""):
        m = task_state.tag_user_message(HumanMessage(content=text))
        if label:
            m.additional_kwargs["lingxi_command"] = label
        return m
    sess = session.Session()
    sess.chat_history = [SystemMessage(content="s"), asked("早先问的"), AIMessage(content="答"), asked("全文", "/goal pytest"), AIMessage(content="改到一半")]
    sess.goal = goals.new("pytest")
    memory.truncate_history(sess, 4)
    assert sess.goal, "重新生成 /goal 那条的回答：目标还在"
    memory.truncate_history(sess, 2)
    assert sess.goal is None, "回到更早的问答：不能再缠着核对"


@pytest.mark.parametrize("command, what", [("pytest -q", "把登录修好\n别动别的"), ("pytest", "")])
def test_back_to_what_was_typed(command, what):
    text = goals.message(command, what)
    assert goals.parse(goals.typed(text).removeprefix("/goal ")) == (command, what) and goals.typed("随便一段话") == ""


def test_a_command_that_is_not_there(go):
    sess = go([say("好了。")], command="没有这个程序 x")
    assert "目标没达到" in last(sess)


def test_when_it_cannot_be_used(desk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(desk.w, "_do_send", lambda *a, **k: pytest.fail("不该发出去"))
    sess = session.get_active()
    assert not desk.w._run_builtin("goal", ""), "只打了 /goal：说用法，字留着"
    sess.current_model_index = next(i for i, m in enumerate(models.MODEL_LIST) if m[1] == "claude-code")
    assert not desk.w._run_builtin("goal", "pytest")
    sess.current_model_index = next(i for i, m in enumerate(models.MODEL_LIST) if m[1] != "claude-code")
    for change, back in (({"is_generating": True}, {"is_generating": False}), ({"agent_mode": "plan"}, {"agent_mode": "act"}), ({"rag_mode": True}, {"rag_mode": False})):
        for k, v in change.items():
            setattr(sess, k, v)
        assert not desk.w._run_builtin("goal", "pytest")
        for k, v in back.items():
            setattr(sess, k, v)


def test_another_message_drops_it(go, desk):  # noqa: F811
    sess = session.get_active()
    sess.goal = goals.new("永远不过")
    desk.model([say("你好。")])
    assert desk.w._do_send("你好")
    assert sess.goal is None
    spin(lambda: not sess.is_generating, 20000, "跑完")
    assert "目标" not in last(sess)
