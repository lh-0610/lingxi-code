"""斜杠命令：命令文件、覆盖规则、$ARGUMENTS 展开、存 / 删、/compact 的强制摘要、小标签存盘，和从输入框打到执行。

列表什么时候弹、方向键 Tab Esc 怎么走在网页里（web/src/composer/lists.test.ts），真键盘走一遍在 test_web_composer.py。"""
import os
import threading
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from src import session, slash_commands as sc, state
from src.loop import Timer
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


def _write(directory, name, text):
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
        f.write(text)


@pytest.fixture
def dirs(isolated_memory, tmp_path, monkeypatch):
    project = str(tmp_path / "proj")
    os.makedirs(project)
    monkeypatch.setattr(state, "current_project", project)
    return sc.mine_dir(), sc.project_dir(project), project


# ── 文件格式 ──

@pytest.mark.parametrize("text,expect", [
    ("---\ndescription: 检查改动\n---\n检查 $ARGUMENTS", ("检查改动", "检查 $ARGUMENTS")),
    ("\ufeff---\r\ndescription: 'x'\r\nother: y\r\n---\r\nbody\r\n", ("x", "body")),
    ("没有头\n第二行\n", ("", "没有头\n第二行")),
    ("---\nfoo: bar\n---\nbody", ("", "body")),
])
def test_parse_file(text, expect):
    assert sc.parse_file(text) == expect


def test_render_and_parse_round_trip():
    text = sc.render_file("一句  话\n说明", "第一行\n第二行\n")
    assert sc.parse_file(text) == ("一句 话 说明", "第一行\n第二行")
    assert sc.parse_file(sc.render_file("", "只有内容")) == ("", "只有内容")


# ── 读命令 ──

def test_project_overrides_mine_and_builtins_cannot_be_overridden(dirs):
    mine, proj, project = dirs
    _write(mine, "review.md", "---\ndescription: 我的\n---\nmine body")
    _write(proj, "review.md", "---\ndescription: 项目的\n---\nproject body")
    _write(mine, "compact.md", "想盖掉内置")
    _write(mine, "commit-msg.md", "写提交说明")
    cmds = {c.name: c for c in sc.custom_commands(project)}
    assert cmds["review"].source == sc.SOURCE_PROJECT and cmds["review"].body == "project body"
    assert "compact" not in cmds
    assert cmds["commit-msg"].source == sc.SOURCE_MINE
    assert sc.find("compact", project).source == sc.SOURCE_BUILTIN


def test_project_command_shadows_mine_case_insensitively(dirs):
    mine, proj, project = dirs
    _write(mine, "Review.md", "mine")
    _write(proj, "review.md", "project")
    assert [c.body for c in sc.custom_commands(project)] == ["project"]


@pytest.mark.parametrize("fn,text", [
    ("notes.txt", "不是 md"),
    ("-bad.md", "名字开头是符号"),
    ("has space.md", "名字有空格"),
    ("empty.md", "---\ndescription: 只有头\n---\n"),
])
def test_files_that_are_not_commands_are_skipped(dirs, fn, text):
    mine, _proj, project = dirs
    _write(mine, fn, text)
    assert sc.custom_commands(project) == []


def test_oversized_file_is_skipped(dirs):
    mine, _proj, project = dirs
    _write(mine, "big.md", "x" * (sc.MAX_FILE_BYTES + 1))
    assert sc.custom_commands(project) == []


def test_no_project_reads_only_mine(isolated_memory, monkeypatch):
    monkeypatch.setattr(state, "current_project", None)
    _write(sc.mine_dir(), "a.md", "body")
    assert sc.project_dir() == ""
    assert [c.name for c in sc.custom_commands()] == ["a"]


def test_matching_is_by_prefix_and_ordered(dirs):
    mine, proj, project = dirs
    _write(mine, "commit-msg.md", "x")
    _write(proj, "check-api.md", "x")
    names = [c.name for c in sc.matching("C", project)]
    assert names == ["compact", "clear", "context", "check-api", "commit-msg"]
    assert [c.name for c in sc.matching("", project)][:len(sc.BUILTINS)] == [c.name for c in sc.BUILTINS]
    assert sc.matching("zzz", project) == []


# ── 输入 → 命令 ──

@pytest.mark.parametrize("text,expect", [
    ("/review src/a.py", ("review", "src/a.py")),
    ("/review", ("review", "")),
    ("/review   多个  参数 ", ("review", "多个  参数")),
    ("/review 第一行\n第二行", ("review", "第一行\n第二行")),
    ("/usr/bin/python", None),
    ("看一下 /review", None),
    ("/", None),
    ("/ review", None),
    ("", None),
])
def test_split_input(text, expect):
    assert sc.split_input(text) == expect


@pytest.mark.parametrize("body,args,expect", [
    ("检查 $ARGUMENTS 的改动", "src/a.py", "检查 src/a.py 的改动"),
    ("$ARGUMENTS 和 $ARGUMENTS", "x", "x 和 x"),
    ("检查 $ARGUMENTS", "", "检查"),
    ("写提交说明", "", "写提交说明"),
    ("写提交说明", "只写英文", "写提交说明\n\n只写英文"),
])
def test_expand(body, args, expect):
    assert sc.expand(sc.Command("x", "", sc.SOURCE_MINE, body), args) == expect


def test_display_label():
    assert sc.display_label("review", "src/a.py") == "/review src/a.py"
    assert sc.display_label("review", "") == "/review"


# ── 存 / 删 ──

@pytest.mark.parametrize("name,needle", [
    ("", "不能为空"),
    ("has space", "只能用"),
    ("-x", "只能用"),
    ("a" * 41, "只能用"),
    ("Compact", "内置命令"),
])
def test_bad_names_are_refused(name, needle):
    assert needle in sc.validate_name(name)


def test_chinese_names_are_fine():
    assert sc.validate_name("周报") == ""


def test_save_new_refuses_to_overwrite(dirs):
    _mine, _proj, project = dirs
    path = sc.save("review", "说明", "检查 $ARGUMENTS", sc.SOURCE_MINE, project=project)
    assert os.path.isfile(path)
    assert sc.find("review", project).description == "说明"
    with pytest.raises(ValueError, match="已经有一个 /review"):
        sc.save("review", "", "别的", sc.SOURCE_MINE, project=project)
    assert sc.find("review", project).body == "检查 $ARGUMENTS"


def test_editing_keeps_or_renames_the_file(dirs):
    _mine, _proj, project = dirs
    sc.save("review", "a", "body1", sc.SOURCE_MINE, project=project)
    old = sc.find("review", project)
    sc.save("review", "b", "body2", sc.SOURCE_MINE, project=project, replace=old)
    assert sc.find("review", project).body == "body2"
    sc.save("check", "c", "body3", sc.SOURCE_PROJECT, project=project, replace=sc.find("review", project))
    assert sc.find("review", project).body == next(c.body for c in sc.SHIPPED if c.name == "review"), "自己那份改名走了，露出自带的"
    moved = sc.find("check", project)
    assert moved.source == sc.SOURCE_PROJECT and not os.path.exists(old.path)


def test_editing_into_an_existing_name_is_refused(dirs):
    _mine, _proj, project = dirs
    sc.save("a", "", "x", sc.SOURCE_MINE, project=project)
    sc.save("b", "", "y", sc.SOURCE_MINE, project=project)
    with pytest.raises(ValueError, match="已经有一个 /b"):
        sc.save("b", "", "z", sc.SOURCE_MINE, project=project, replace=sc.find("a", project))
    assert sc.find("a", project) is not None and sc.find("b", project).body == "y"


@pytest.mark.parametrize("kwargs,needle", [
    ({"body": " "}, "内容不能为空"),
    ({"source": "elsewhere"}, "存到哪里"),
])
def test_save_checks_content_and_place(dirs, kwargs, needle):
    _mine, _proj, project = dirs
    args = {"name": "x", "description": "", "body": "b", "source": sc.SOURCE_MINE, **kwargs}
    with pytest.raises(ValueError, match=needle):
        sc.save(project=project, **args)


def test_project_scope_needs_a_project(isolated_memory, monkeypatch):
    monkeypatch.setattr(state, "current_project", None)
    with pytest.raises(ValueError, match="没有打开项目"):
        sc.save("x", "", "b", sc.SOURCE_PROJECT)


def test_delete(dirs):
    _mine, _proj, project = dirs
    sc.save("x", "", "b", sc.SOURCE_MINE, project=project)
    sc.delete(sc.find("x", project))
    assert sc.find("x", project) is None
    with pytest.raises(ValueError):
        sc.delete(sc.find("help", project))


def test_help_lists_builtins_custom_and_where(dirs):
    _mine, _proj, project = dirs
    sc.save("review", "检查改动", "b", sc.SOURCE_PROJECT, project=project)
    text = sc.help_text(project)
    assert "/compact" in text and "/review（本项目）　检查改动" in text
    assert sc.mine_dir() in text and sc.project_dir(project) in text


def test_mine_dir_follows_the_data_root(isolated_memory):
    from src import paths
    assert sc.mine_dir() == os.path.join(paths.memory_dir(), "commands")


# ── /compact：压完之后没超预算也用摘要 ──

def _history(n_turns):
    msgs = [SystemMessage(content="sys")]
    for i in range(n_turns):
        msgs += [HumanMessage(content=f"问题 {i}"), AIMessage(content=f"回答 {i}")]
    return msgs


@pytest.fixture
def fresh_compaction(monkeypatch):
    monkeypatch.setattr(state, "compaction", {"summary": "", "covered_upto": 0})
    llm = Mock()
    llm.invoke.return_value = AIMessage(content="前面聊了 X")
    monkeypatch.setattr(state, "llm", llm)
    return llm


def test_compact_now_marks_the_summary_as_forced(fresh_compaction):
    from src import streaming
    msgs = _history(20)
    dropped, before, after = streaming.compact_now(msgs, keep_recent=6)
    cut = len(msgs) - 6
    assert dropped == cut - 1 and after < before
    assert state.compaction["forced_upto"] == cut and state.compaction["forced_fresh"] is True


def test_under_budget_rounds_reuse_the_forced_summary_without_calling_the_model(fresh_compaction):
    from src import streaming
    msgs = _history(20)
    streaming.compact_now(msgs, keep_recent=6)
    calls = fresh_compaction.invoke.call_count
    later = msgs + [HumanMessage(content="新问题"), AIMessage(content="新回答")]
    out, dropped = streaming._compact_history(later, budget=10 ** 9, keep_recent=6)
    cut = len(msgs) - 6
    assert fresh_compaction.invoke.call_count == calls          # 没再调模型
    assert dropped == 0                                         # 不是「这一轮超长才压」
    assert out[0] is later[0] and out[1].content == "[历史摘要]:\n前面聊了 X"
    assert out[2:] == later[cut:]


def test_without_compact_now_under_budget_is_untouched(fresh_compaction):
    from src import streaming
    msgs = _history(20)
    assert streaming._compact_history(msgs, budget=10 ** 9, keep_recent=6) == (msgs, 0)


def test_failed_compaction_is_not_forced(fresh_compaction):
    from src import streaming
    fresh_compaction.invoke.side_effect = RuntimeError("down")
    msgs = _history(20)
    assert streaming.compact_now(msgs, keep_recent=6)[0] == 0
    assert "forced_upto" not in state.compaction


def test_short_history_is_not_compacted(fresh_compaction):
    from src import streaming
    assert streaming.compact_now(_history(2), keep_recent=6)[0] == 0
    fresh_compaction.invoke.assert_not_called()


def test_forced_summary_beyond_the_history_is_ignored(fresh_compaction):
    from src import streaming
    state.compaction.update(summary="s", forced_upto=50, covered_upto=50)
    msgs = _history(3)
    assert streaming._compact_history(msgs, budget=10 ** 9) == (msgs, 0)


def test_first_send_after_compact_is_recorded_as_compaction(fresh_compaction, monkeypatch):
    from src import streaming
    from src.subagent import HeadlessUI
    streaming.compact_now(_history(20), keep_recent=6)
    seen = []
    monkeypatch.setattr(streaming, "_record_prefix_fingerprint",
                        lambda hist, *, evicted, compacted: seen.append(compacted))
    monkeypatch.setattr(state, "chat_history", _history(20))
    streaming._prepare_stream_history(HeadlessUI())
    streaming._prepare_stream_history(HeadlessUI())
    assert seen == [True, False]


# ── 小标签存盘 ──

def test_command_label_survives_save_and_load():
    from src import memory
    msg = HumanMessage(content="检查 src/a.py", additional_kwargs={"lingxi_command": "/review src/a.py"})
    back = memory._dict_to_msg(memory._msg_to_dict(msg))
    assert back.additional_kwargs["lingxi_command"] == "/review src/a.py"


@pytest.mark.parametrize("msg", [
    HumanMessage(content="x", additional_kwargs={"lingxi_command": "不是斜杠开头"}),
    HumanMessage(content="x", additional_kwargs={"lingxi_command": 123}),
    AIMessage(content="x", additional_kwargs={"lingxi_command": "/review"}),
])
def test_only_slash_labels_on_user_messages_are_kept(msg):
    from src import memory
    assert "lingxi_command" not in memory._msg_to_dict(msg)


def test_command_label_is_not_part_of_the_cache_fingerprint():
    from src.cache_fingerprints import fingerprint_history
    a = HumanMessage(content="x")
    b = HumanMessage(content="x", additional_kwargs={"lingxi_command": "/review"})
    assert fingerprint_history([a], []) == fingerprint_history([b], [])


# ── 接在窗口上（真窗口、假外壳，不起 Electron）──

@pytest.fixture
def w(ui, monkeypatch):
    """没有项目、输入框空着；`.sent` 记下发出去的（不真起一轮）。"""
    from src.control import ChatControl
    monkeypatch.setattr(state, "current_project", None)
    ui.sent = []
    monkeypatch.setattr(ChatControl, "do_send", lambda self, text, images=None, message_id=None, command=None, goal=None: (ui.sent.append((text, command)), True)[1])
    monkeypatch.setattr(ChatControl, "gate_new_run_request", lambda *a, **k: "start")
    sess = session.get_active()
    sess.agent_mode, sess.permission_mode = "act", "manual"
    ui._compacting.clear()
    ui.entry.clear()
    ui.chat_area.clear()
    ui.wire.said.clear()
    yield ui
    sess.is_generating = False
    ui._compacting.clear()
    ui.entry.clear()
    ui.chat_area.clear()


def _said(w, name):
    w.chat_area._flush()
    return w.wire.ops(name)


def _listed(w, prefix):
    """打到「/prefix」时列表里有哪几条。"""
    post(w, t="askCommands", prefix=prefix)
    _op, about, rows, _more = _said(w, "commands")[-1]
    assert about == prefix
    return [r["name"] for r in rows]


def _enter(w, text):
    """输入框里打好 text，按 Enter 发送。"""
    w.entry.setPlainText(text)
    post(w, t="enter")


def _notices(w):
    """消息区里真画出来的程序说明行。"""
    return [op[1] for op in _said(w, "notice")]


def _during(w, act):
    """弹窗出来以后做 act(那个弹窗)；做错了也收起来，错误留到外面再报。"""
    wrong = []

    def go():
        try:
            spin(lambda: w.web_popups.desk.top is not None, what="弹窗")
            act(w.web_popups.desk.top)
        except BaseException as e:      # noqa: BLE001
            wrong.append(e)
        w.web_popups.desk.release_all()
    Timer.singleShot(0, go)
    return wrong


def test_the_list_follows_what_was_typed(w):
    sc.save("review", "看改动", "x", sc.SOURCE_MINE)
    assert _listed(w, "c") == ["compact", "clear", "context"] and _listed(w, "rev") == ["review"] and _listed(w, "zzz") == []
    assert {"name": "review", "desc": "看改动", "source": "mine"} in _said(w, "commands")[1][2]


def test_the_list_says_how_many_more(w):
    from src.ui.slash_input import MAX_ROWS
    for i in range(MAX_ROWS + 3):
        sc.save(f"zz{i}", "", "x", sc.SOURCE_MINE)
    assert len(_listed(w, "zz")) == MAX_ROWS and _said(w, "commands")[-1][3] == 3


def test_help_runs_locally_and_clears_the_input(w):
    before = list(state.chat_history)
    post(w, t="runCommand", name="help")                  # 从列表里选的
    _enter(w, "/help")                                    # 整个打出来的
    w.entry.setPlainText("/help")
    post(w, t="sendClick")                                # 点发送键
    assert len(_notices(w)) == 3 and all("/compact" in n for n in _notices(w))
    assert w.entry.toPlainText() == "" and w.sent == [] and list(state.chat_history) == before


def test_doctor_checks_in_the_background_and_says_what_it_found(w, monkeypatch):
    """/doctor：不发给模型；要起 git、翻注册表，不在界面线程里查；查不成也回一句，不能一直「正在检查」。"""
    import threading
    from src import doctor
    where = []
    monkeypatch.setattr(doctor, "report", lambda project=None: where.append(threading.current_thread() is threading.main_thread()) or "环境自检：1 项都正常。")
    before = list(state.chat_history)
    _enter(w, "/doctor")
    spin(lambda: any("环境自检：1 项都正常" in n for n in _notices(w)), what="自检结果")
    assert where == [False] and w.entry.toPlainText() == "" and w.sent == [] and list(state.chat_history) == before
    monkeypatch.setattr(doctor, "report", lambda project=None: 1 / 0)
    post(w, t="runCommand", name="doctor")
    spin(lambda: any("环境自检没做完：ZeroDivisionError" in n for n in _notices(w)), what="没做完也回一句")
    assert [c.name for c in sc.matching("doc")] == ["doctor"] and "/doctor　环境自检" in sc.help_text()


def test_context_says_what_fills_the_conversation(w, monkeypatch):
    """/context：在本机算，不发给模型，不动对话。"""
    monkeypatch.setattr(state, "chat_history", [SystemMessage(content="系统提示" * 50), HumanMessage(content="看看 a.py"),
                                              AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"path": "a.py"}, "id": "c1"}])])
    before = list(state.chat_history)
    _enter(w, "/context")
    [said] = [n for n in _notices(w) if "上下文（估算）" in n]
    assert "系统提示" in said and "工具说明" in said and "你说的" in said and w.entry.toPlainText() == "" and w.sent == [] and list(state.chat_history) == before


def test_doctor_asked_twice_checks_once_and_a_stuck_one_is_given_up(w, monkeypatch):
    """连点两次只查一次；查了一分钟还没回来的不再等，重新查，它迟到的结果不要了。"""
    import threading
    from src import doctor
    go, calls = threading.Event(), []

    def slow(project=None):
        calls.append(len(calls) + 1)
        mine = calls[-1]
        go.wait(20)
        return f"环境自检：第 {mine} 次的结果。"
    monkeypatch.setattr(doctor, "report", slow)
    _enter(w, "/doctor")
    spin(lambda: calls == [1], what="开始查")
    _enter(w, "/doctor")
    post(w, t="runCommand", name="doctor")
    assert calls == [1] and not [n for n in _notices(w) if "环境自检" in n]
    w._doctoring -= 61                                   # 过了一分钟还没回来
    _enter(w, "/doctor")
    spin(lambda: calls == [1, 2], what="重新查")
    go.set()
    spin(lambda: any("第 2 次的结果" in n for n in _notices(w)), what="第二次的结果")
    assert not any("第 1 次的结果" in n for n in _notices(w)) and len([n for n in _notices(w) if "环境自检" in n]) == 1
    monkeypatch.setattr(doctor, "report", lambda project=None: "环境自检：第 3 次的结果。")
    _enter(w, "/doctor")
    spin(lambda: any("第 3 次的结果" in n for n in _notices(w)), what="查完以后可以再查")


@pytest.mark.parametrize("name,mode", [("plan", "plan"), ("act", "act")])
def test_plan_and_act_switch_the_mode(w, name, mode):
    sess = session.get_active()
    sess.agent_mode = "act" if mode == "plan" else "plan"
    _enter(w, f"/{name} ")
    assert sess.agent_mode == mode and w.entry.toPlainText() == ""


def test_act_returns_to_the_previous_execution_mode(w):
    sess = session.get_active()
    sess.permission_mode = "auto"
    sess.agent_mode = "plan"
    w._run_builtin("act")
    from src import permission_modes as pm
    assert pm.current(sess) == "auto"


def test_clear_starts_a_new_chat(w, monkeypatch):
    called = []
    monkeypatch.setattr(w, "_new_chat", lambda: called.append(True), raising=False)
    _enter(w, "/clear ")
    assert called == [True]


def test_compact_waits_while_a_run_is_going(w):
    session.get_active().is_generating = True
    _enter(w, "/compact ")
    assert w.entry.toPlainText() == "/compact "          # 没执行，字留着
    assert "做完再 /compact" in w.wire.told("toast")[-1]


def test_compact_on_a_short_chat_says_so(w):
    w._run_builtin("compact")
    assert "还很短" in w.wire.told("toast")[-1]


def test_compact_runs_in_the_background_and_reports(w, monkeypatch):
    from src import streaming
    sess = session.get_active()
    monkeypatch.setattr(sess, "chat_history", _history(20))
    on = []
    monkeypatch.setattr(streaming, "compact_now", lambda hist: (on.append(threading.current_thread()), (33, 9000, 2100))[1])
    assert w._run_builtin("compact") is True
    assert sess in w._compacting
    spin(lambda: _notices(w), what="压好了")
    assert on and on[0] is not threading.main_thread()
    assert _notices(w) == ["已压缩：前 33 条 → 摘要（约 9.0k → 2.1k token）。之后发给模型的是摘要加后面的对话，界面上的记录不变。"]
    assert sess not in w._compacting


def test_sending_is_held_while_compacting(w):
    w._compacting.add(session.get_active())
    _enter(w, "hello")
    assert w.sent == [] and "压完再发" in w.wire.told("toast")[-1]
    assert w.entry.toPlainText() == "hello"


def test_failed_compaction_says_nothing_changed(w):
    w._on_compact_done(session.get_active(), (0, 100, 100))
    assert "没成功" in w.wire.told("toast")[-1]


def test_custom_command_is_expanded_and_tagged(w):
    sc.save("review", "", "check $ARGUMENTS please", sc.SOURCE_MINE)
    _enter(w, "/review src/a.py")
    assert w.sent == [("check src/a.py please", "/review src/a.py")]


def test_picking_a_command_that_takes_arguments_waits_for_them(w):
    sc.save("review", "", "check $ARGUMENTS", sc.SOURCE_MINE)
    post(w, t="runCommand", name="review")
    assert w.entry.toPlainText() == "/review " and w.sent == []


def test_picking_a_command_without_arguments_sends_it(w):
    sc.save("commit-msg", "", "write the commit message", sc.SOURCE_MINE)
    post(w, t="runCommand", name="commit-msg")
    assert w.sent == [("write the commit message", "/commit-msg")]


def test_picking_one_that_was_just_deleted_sends_nothing(w):
    w.entry.setPlainText("/my")
    post(w, t="runCommand", name="mycmd")
    assert w.sent == [] and "已经不在了" in w.wire.told("toast")[-1]


def test_unknown_command_is_sent_as_typed(w):
    _enter(w, "/zzz")
    assert w.sent == [("/zzz", None)]


@pytest.mark.parametrize("typed, name", [("mine", "mine"), ("不 行", ""), ("compact", "")])
def test_new_command_row_opens_the_dialog(w, monkeypatch, typed, name):
    """已经打的那几个字能当名字就先填上。"""
    opened = []
    monkeypatch.setattr(w.web_popups.settings, "edit_command", lambda **kw: opened.append(kw) or "")
    post(w, t="newCommand", prefix=typed)
    assert opened == [{"name": name, "project": None}]


def test_save_message_as_command_prefills_the_text(w, monkeypatch):
    monkeypatch.setattr(state, "chat_history", [SystemMessage(content="s"),
                                                HumanMessage(content="检查 src/a.py 的改动")])
    opened = []
    monkeypatch.setattr(w.web_popups.settings, "edit_command", lambda **kw: opened.append(kw) or "")
    post(w, t="user", action="save", index=1)
    assert opened[0]["body"] == "检查 src/a.py 的改动"


def test_history_redraw_shows_the_tag(w, monkeypatch):
    """气泡里是小标签，全文收着（展开收起见 test_web_message_view.py）。"""
    monkeypatch.setattr(state, "chat_history", [
        SystemMessage(content="s"),
        HumanMessage(content="检查 src/a.py", additional_kwargs={"lingxi_command": "/review src/a.py"}),
        AIMessage(content="好"),
    ])
    w._redraw_chat()
    assert _said(w, "userCommand") == [["userCommand", "/review", "src/a.py", "检查 src/a.py"]]


def test_real_send_tags_the_history_message(ui, monkeypatch):
    """不替换 do_send：真走一遍发送，看历史里那条消息带不带标签、气泡是不是小标签。"""
    from src import agent
    monkeypatch.setattr(state, "current_project", None)
    monkeypatch.setattr(ui, "_spawn_worker_thread", lambda *a, **k: True, raising=False)
    monkeypatch.setattr(ui, "_gate_new_run_request", lambda *a, **k: "start", raising=False)
    sc.save("review", "", "check $ARGUMENTS", sc.SOURCE_MINE)
    try:
        _enter(ui, "/review src/a.py")
        msg = agent.chat_history[-1]
        assert msg.content == "check src/a.py"
        assert msg.additional_kwargs["lingxi_command"] == "/review src/a.py"
        assert _said(ui, "userCommand")[-1][1:] == ["/review", "src/a.py", "check src/a.py"]
    finally:
        session.get_active().is_generating = False
        ui.chat_area.clear()


def test_command_dialog_keeps_errors_inside(w):
    sc.save("review", "", "x", sc.SOURCE_MINE)

    def act(popup):
        popup.since -= 1              # 当作已经露了一阵：刚弹出来那半秒里点了不算
        post(w, t="formSave", id=popup.id, values={})
        assert w.web_popups.desk.top is popup, "没存成：框还开着，填的都在"
        assert _said(w, "popupNote")[-1][:2] == ["popupNote", popup.id] and "已经有一个 /review" in _said(w, "popupNote")[-1][2]
        post(w, t="formSave", id=popup.id, values={"name": "review2"})
    wrong = _during(w, act)
    assert (w._open_command_dialog(name="review", body="y"), wrong) == ("review2", [])
    assert sc.find("review").body == "x" and sc.find("review2").body == "y"


def test_command_dialog_without_project_only_allows_mine(w):
    from src.control.edit_forms import command_fields
    scope = next(f for f in command_fields(source=sc.SOURCE_PROJECT, project=None) if f["key"] == "source")
    assert scope["value"] == sc.SOURCE_MINE and [o["enabled"] for o in scope["options"]] == [True, False]


# ── 自带的几段话 ──

def test_shipped_ones_go_to_the_model_and_mine_win(dirs):
    mine, proj, project = dirs
    kind, full, label = sc.resolve("/security-review src/登录")
    assert (kind, label) == ("custom", "/security-review src/登录") and "要看的：src/登录\n" in full and "「查安全」" in full and sc.ARGS_TOKEN not in full
    assert sc.resolve("/Review")[2] == "/review" and "要看的：\n（上面空着" in sc.resolve("/review")[1]
    assert [c.name for c in sc.matching("re", project)] == ["review"] and [c.name for c in sc.all_commands(project)][len(sc.BUILTINS):][:2] == ["review", "security-review"]
    assert sc.validate_name("review") == "", "名字没占着：自己可以存一个"
    _write(mine, "review.md", "我的审法")
    assert sc.find("review", project).body == "我的审法" and [c.name for c in sc.all_commands(project)].count("review") == 1
    assert "/review　派一个" in sc.help_text(project) and "/review（我的）" in sc.help_text(project)


def test_shipped_ones_name_agents_that_exist(dirs):
    import re
    from src import agent_defs
    for c in sc.SHIPPED:
        if "agent 写" not in c.body:
            continue
        [name] = set(re.findall(r"agent 写「(.+?)」", c.body))
        assert agent_defs.find(name).source == agent_defs.BUILTIN


def test_shipped_ones_only_name_tools_that_exist(dirs):
    """自带的几段话里点名的工具都得真有：工具改了名、去掉了，这里的话就成了让模型去调一个没有的东西。"""
    import re
    from src.tools import ALL_TOOLS
    have = {t.name for t in ALL_TOOLS} | {"explore"}
    for c in sc.SHIPPED:
        named = set(re.findall(r"(?<![\w./-])[a-z]+(?:_[a-z]+)+(?![\w.-])", c.body))
        assert named <= have, (c.name, named - have)
    assert {"get_project_instructions", "code_map"} <= set(re.findall(r"[a-z_]+", sc.find("init").body))


def test_init_writes_the_project_guide(dirs):
    """/init：没有项目说明就新建 AGENTS.md，有就在那一份上改；后面带的话是特别要写进去的。"""
    mine, proj, project = dirs
    kind, full, label = sc.resolve("/init 重点写怎么跑测试")
    assert (kind, label) == ("custom", "/init 重点写怎么跑测试") and "特别要写进去的：重点写怎么跑测试\n" in full and sc.ARGS_TOKEN not in full
    assert "AGENTS.md" in full and "CLAUDE.md" in full and ".lingxirules" in full and "不另起一份" in full
    assert "特别要写进去的：\n（上面空着" in sc.resolve("/init")[1]
    assert "没有打开项目就先告诉我" in full, "写在项目外面的说明，以后的对话带不上"
    assert "/init　读一遍这个项目" in sc.help_text(project)


def test_mcp_shows_the_services_and_signs_in_off_the_ui_thread(w, monkeypatch):
    """/mcp：看 MCP 服务的状态。/mcp login 名字：开系统浏览器登录——要等用户在浏览器里点同意，不在界面线程里等；
    登录完用 config_apply.restart_mcp 重连（模型按新的工具重新绑定）。都不发给模型、不动对话。"""
    from src import config_apply, mcp_client
    from src.ui import shell_files
    calls = []

    def login(name, open_browser, reconnect=None):
        calls.append(("login", name, open_browser is shell_files.open_url, reconnect is config_apply.restart_mcp,
                      threading.current_thread() is threading.main_thread()))
        return f"「{name}」登录好了，已经连上（3 个工具）。"

    def logout(name, reconnect=None):
        calls.append(("logout", name, reconnect is config_apply.restart_mcp, threading.current_thread() is threading.main_thread()))
        return 1 / 0

    def again(name="", reconnect=None):
        calls.append(("reconnect", name, reconnect is config_apply.restart_mcp, threading.current_thread() is threading.main_thread()))
        return f"「{name}」重连好了（3 个工具）。" if name else "MCP 服务：\n  全部重连过了"

    monkeypatch.setattr(mcp_client, "overview", lambda: "MCP 服务：\n  slack　https://mcp.slack.com/mcp　要登录")
    monkeypatch.setattr(mcp_client, "login", login)
    monkeypatch.setattr(mcp_client, "logout", logout)
    monkeypatch.setattr(mcp_client, "reconnect_one", again)
    before = list(state.chat_history)
    _enter(w, "/mcp")
    assert any("slack　https://mcp.slack.com/mcp　要登录" in n for n in _notices(w)) and calls == []
    _enter(w, "/mcp login slack")
    spin(lambda: any("「slack」登录好了，已经连上（3 个工具）" in n for n in _notices(w)), what="登录的结果")
    assert calls == [("login", "slack", True, True, False)] and w.entry.toPlainText() == ""
    _enter(w, "/mcp logout slack")                       # 出了什么事都回一句，不一直占着
    spin(lambda: any("没做成：ZeroDivisionError" in n for n in _notices(w)), what="没做成也回一句")
    assert calls[-1] == ("logout", "slack", True, False) and not w._mcp_busy
    for wrong in ("/mcp login", "/mcp logout  ", "/mcp restart slack"):
        _enter(w, wrong)
    assert sum("用法：/mcp（看状态）" in n for n in _notices(w)) == 3 and len(calls) == 2
    _enter(w, "/mcp login my  team slack")               # 名字里有空格的
    spin(lambda: any("「my team slack」登录好了" in n for n in _notices(w)), what="名字里有空格")
    _enter(w, "/mcp reconnect slack")                    # 配置没变也重连这一个（本机起的服务改了程序、连接半死不活的时候）
    spin(lambda: any("「slack」重连好了（3 个工具）" in n for n in _notices(w)), what="重连一个")
    assert calls[-1] == ("reconnect", "slack", True, False)
    _enter(w, "/mcp reconnect")                          # 不写名字是全部
    spin(lambda: any("全部重连过了" in n for n in _notices(w)), what="重连全部")
    assert calls[-1] == ("reconnect", "", True, False) and not w._mcp_busy
    assert w.sent == [] and list(state.chat_history) == before
    assert [c.name for c in sc.matching("mc")] == ["mcp"] and "/mcp　MCP 服务的状态" in sc.help_text() and "/mcp reconnect 名字 重连" in sc.help_text()


def test_mcp_login_waits_for_the_round_to_finish(w, monkeypatch):
    """登录、退出以后全部 MCP 服务要重连，正在调的会断：灵犀正在干活时不做，输入框里的字留着。看状态不受影响。"""
    from src import mcp_client
    calls = []
    monkeypatch.setattr(mcp_client, "login", lambda *a, **k: calls.append(a) or "x")
    monkeypatch.setattr(mcp_client, "overview", lambda: "MCP 服务：（看状态）")
    monkeypatch.setattr(session.get_active(), "is_generating", True, raising=False)
    w._run_builtin("mcp", "login slack")
    assert w._run_builtin("mcp", "login slack") is False and calls == [] and not getattr(w, "_mcp_busy", False)
    assert w._run_builtin("mcp", "") is True and any("（看状态）" in n for n in _notices(w))
