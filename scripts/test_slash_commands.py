"""斜杠命令：命令文件、覆盖规则、$ARGUMENTS 展开、存 / 删、/compact 的强制摘要、小标签存盘，以及真实 Qt 界面。"""
import os
import socket
import threading
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from src import config, session, slash_commands as sc, state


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
    assert names == ["compact", "clear", "check-api", "commit-msg"]
    assert [c.name for c in sc.matching("", project)][:5] == [c.name for c in sc.BUILTINS]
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
    assert sc.find("review", project) is None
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


# ── 真实 Qt 界面 ──

def _forbidden(*args, **kwargs):
    raise AssertionError("测试里不许联网 / 调模型")



def _destroy_window(w, app):
    """真把窗口销毁：只 deleteLater + processEvents 不会执行延迟删除，窗口和它的定时器一直活着；
    一个 worker 里跑完几十个用例就攒下几十个窗口，后面别的测试文件的事件循环被拖慢（实测：
    test_confirmation_ownership 等确认卡等过 5 秒）。顺序同 test_sidebar_load_more._destroy_ui_cleanly。"""
    import gc
    import shiboken6
    from PySide6.QtCore import QEvent
    if not shiboken6.isValid(w):
        return
    if state.ui_ref is w:
        state.ui_ref = None
    w.close()                      # 真实 closeEvent：放掉挂着的确认 / 选择 / 方案卡
    app.processEvents()
    app.processEvents()
    w.deleteLater()
    gc.collect()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


@pytest.fixture
def ui(monkeypatch, isolated_memory):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    from src import models, mcp_client, tools, agent
    fake_llm = Mock()
    fake_llm.bind_tools.return_value = fake_llm
    fake_llm.invoke.side_effect = _forbidden
    fake_llm.stream.side_effect = _forbidden
    monkeypatch.setattr(models, "_create_llm", lambda *args: fake_llm)
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: None)
    monkeypatch.setattr(tools, "get_mcp_tools", lambda: [])
    from src.ui.chat_window import ChatUI
    from PySide6.QtWidgets import QApplication
    monkeypatch.setattr(agent, "_create_llm", lambda *args: fake_llm)
    monkeypatch.setattr(agent, "_BOUND_LLM_CACHE", {})
    monkeypatch.setattr(state, "llm", state.llm)
    monkeypatch.setattr(state, "llm_with_tools", state.llm_with_tools)
    monkeypatch.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    monkeypatch.setattr(config, "REMOTE_TELEGRAM_CONFIRM", False)
    monkeypatch.setattr(state, "current_project", None)
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(state, "ui_ref", None)
    w = ChatUI()
    w.resize(1180, 820)
    w.show()
    app.processEvents()
    w.toasts = []
    monkeypatch.setattr(w, "_show_toast", lambda text, duration=1500: w.toasts.append(text))
    w.sent = []
    monkeypatch.setattr(w, "_do_send", lambda text, images=None, message_id=None, command=None:
                        (w.sent.append((text, command)), True)[1])
    monkeypatch.setattr(w, "_gate_new_run_request", lambda *a, **k: "start")
    try:
        yield w, app
    finally:
        _destroy_window(w, app)


def _type(w, app, text):
    """模拟打字。QTest.keyClicks 遇到中文、换行这类字符会让 PySide6 进程直接崩（0xC0000409），
    这些情况改成直接放进输入框、光标移到末尾再检查一次。"""
    from PySide6.QtTest import QTest
    w.entry.setFocus()
    w.entry.setPlainText("")
    if text.isascii() and text.isprintable():
        QTest.keyClicks(w.entry, text)
    else:
        w._set_entry_text(text)
        w._check_slash_command()
    app.processEvents()


def _key(w, key):
    from PySide6.QtTest import QTest
    QTest.keyClick(w.entry, key)


def _menu_names(w):
    return [p.name for p, _row in w._slash_menu._entries if isinstance(p, sc.Command)]


def test_slash_at_the_start_opens_the_list(ui):
    w, app = ui
    _type(w, app, "/c")
    assert w._slash_menu.isVisible() and _menu_names(w) == ["compact", "clear"]
    assert w._slash_menu.height() > 100                  # 行都排开了（第一次弹出曾经只有一条缝）


@pytest.mark.parametrize("text", ["abc", "hi /c", "/c x", "/usr/b", "a\n/c"])
def test_no_list_unless_the_cursor_is_in_the_leading_name(ui, text):
    w, app = ui
    _type(w, app, text)
    assert not w._slash_menu.isVisible()


def _check_now(w, text):
    """不跑事件循环：弹出来的第一帧就得是对的（不先闪一条缝、不先盖住输入框）。"""
    w._set_entry_text(text)
    w._check_slash_command()


def _bottom_gap(w):
    from PySide6.QtCore import QPoint
    top = w.input_container.mapTo(w, QPoint(0, 0)).y()
    return top - w._slash_menu.geometry().bottom() - 1


def test_first_frame_is_already_laid_out(ui):
    w, app = ui
    _check_now(w, "/")
    w.entry.insertPlainText("c")            # 列表开着时接着打字（setPlainText 会先把它关掉，测不到这条路）
    m = w._slash_menu
    assert m.isVisible() and len(_menu_names(w)) == 2
    assert m.height() == m.sizeHint().height() > 100
    assert _bottom_gap(w) == 6


def test_list_shrinks_when_fewer_commands_match(ui):
    w, app = ui
    _check_now(w, "/")
    tall = w._slash_menu.height()
    w.entry.insertPlainText("zzz")
    assert w._slash_menu.isVisible() and _menu_names(w) == []
    assert w._slash_menu.height() < tall and _bottom_gap(w) == 6
    app.processEvents()
    assert _bottom_gap(w) == 6


def test_escape_closes_the_list_and_keeps_the_text(ui):
    from PySide6.QtCore import Qt
    w, app = ui
    _type(w, app, "/c")
    _key(w, Qt.Key_Escape)
    assert not w._slash_menu.isVisible() and w.entry.toPlainText() == "/c"


def test_arrow_keys_and_tab_complete_the_name(ui):
    from PySide6.QtCore import Qt
    w, app = ui
    _type(w, app, "/c")
    _key(w, Qt.Key_Down)
    _key(w, Qt.Key_Tab)
    assert w.entry.toPlainText() == "/clear "


def _notices(w):
    """消息区里真画出来的程序说明行（不替换 chat_area.notice：以前替换掉了，没发现 MessageView 根本
    没有这个方法，实测 /help 一回车就抛异常、什么都不发生）。"""
    from PySide6.QtWidgets import QLabel
    return [n.text() for n in w.chat_area.findChildren(QLabel) if n.objectName() == "notice"]


def test_help_runs_locally_and_clears_the_input(ui):
    from PySide6.QtCore import Qt
    w, app = ui
    before = list(state.chat_history)
    _type(w, app, "/he")
    _key(w, Qt.Key_Return)
    assert any("/compact" in n for n in _notices(w))
    assert w.entry.toPlainText() == "" and w.sent == [] and list(state.chat_history) == before


def test_help_typed_out_and_sent_with_the_button(ui):
    w, app = ui
    _type(w, app, "/help")
    w.send_btn.click()
    app.processEvents()
    assert any("/compact" in n for n in _notices(w)) and w.entry.toPlainText() == ""


@pytest.mark.parametrize("name,mode", [("plan", "plan"), ("act", "act")])
def test_plan_and_act_switch_the_mode(ui, name, mode):
    w, app = ui
    sess = session.get_active()
    sess.agent_mode = "act" if mode == "plan" else "plan"
    _type(w, app, f"/{name} ")
    w._send_message()
    assert sess.agent_mode == mode and w.entry.toPlainText() == ""


def test_act_returns_to_the_previous_execution_mode(ui):
    w, app = ui
    sess = session.get_active()
    sess.permission_mode = "auto"
    sess.agent_mode = "plan"
    w._run_builtin("act")
    from src import permission_modes as pm
    assert pm.current(sess) == "auto"


def test_clear_starts_a_new_chat(ui, monkeypatch):
    w, app = ui
    called = []
    monkeypatch.setattr(w, "_new_chat", lambda: called.append(True))
    _type(w, app, "/clear ")
    w._send_message()
    assert called == [True]


def test_compact_waits_while_a_run_is_going(ui):
    w, app = ui
    sess = session.get_active()
    sess.is_generating = True
    try:
        _type(w, app, "/compact ")
        w._send_message()
        assert w.entry.toPlainText() == "/compact "          # 没执行，字留着
        assert "做完再 /compact" in w.toasts[-1]
    finally:
        sess.is_generating = False


def test_compact_on_a_short_chat_says_so(ui):
    w, app = ui
    w._run_builtin("compact")
    assert "还很短" in w.toasts[-1]


def test_compact_runs_in_the_background_and_reports(ui, monkeypatch):
    w, app = ui
    from src import streaming
    sess = session.get_active()
    monkeypatch.setattr(sess, "chat_history", _history(20))
    done = threading.Event()
    monkeypatch.setattr(streaming, "compact_now", lambda hist: (done.set(), (33, 9000, 2100))[1])
    assert w._run_builtin("compact") is True
    assert sess in w._compacting
    done.wait(5)
    import time
    deadline = time.monotonic() + 5
    while not _notices(w) and time.monotonic() < deadline:
        app.processEvents()
    assert _notices(w) == ["已压缩：前 33 条 → 摘要（约 9.0k → 2.1k token）。之后发给模型的是摘要加后面的对话，界面上的记录不变。"]
    assert sess not in w._compacting


def test_sending_is_held_while_compacting(ui):
    w, app = ui
    w._compacting.add(session.get_active())
    _type(w, app, "hello")
    w._send_message()
    assert w.sent == [] and "压完再发" in w.toasts[-1]


def test_failed_compaction_says_nothing_changed(ui):
    w, app = ui
    w._on_compact_done(session.get_active(), (0, 100, 100))
    assert "没成功" in w.toasts[-1]


def test_custom_command_is_expanded_and_tagged(ui):
    w, app = ui
    sc.save("review", "", "check $ARGUMENTS please", sc.SOURCE_MINE)
    _type(w, app, "/review src/a.py")
    w._send_message()
    assert w.sent == [("check src/a.py please", "/review src/a.py")]


def test_picking_a_command_that_takes_arguments_waits_for_them(ui):
    from PySide6.QtCore import Qt
    w, app = ui
    sc.save("review", "", "check $ARGUMENTS", sc.SOURCE_MINE)
    _type(w, app, "/rev")
    _key(w, Qt.Key_Return)
    assert w.entry.toPlainText() == "/review " and w.sent == [] and not w._slash_menu.isVisible()


def test_picking_a_command_without_arguments_sends_it(ui):
    from PySide6.QtCore import Qt
    w, app = ui
    sc.save("commit-msg", "", "write the commit message", sc.SOURCE_MINE)
    _type(w, app, "/commit")
    _key(w, Qt.Key_Return)
    assert w.sent == [("write the commit message", "/commit-msg")]


def test_unknown_command_is_sent_as_typed(ui):
    from PySide6.QtCore import Qt
    w, app = ui
    _type(w, app, "/zzz")
    assert _menu_names(w) == [] and w._slash_menu.current() is None
    _key(w, Qt.Key_Return)
    assert w.sent == [("/zzz", None)]


def test_new_command_row_opens_the_dialog(ui, monkeypatch):
    from PySide6.QtCore import Qt
    from src.ui import slash_menu
    w, app = ui
    opened = []
    monkeypatch.setattr(slash_menu, "open_command_dialog", lambda parent, **kw: opened.append(kw) or "")
    _type(w, app, "/mine")
    _key(w, Qt.Key_Down)                                  # 没匹配上时谁都没选，↓ 选到「新建」
    _key(w, Qt.Key_Return)
    assert opened and opened[0]["name"] == "mine"


def test_save_message_as_command_prefills_the_text(ui, monkeypatch):
    from src.ui import slash_menu
    w, app = ui
    monkeypatch.setattr(state, "chat_history", [SystemMessage(content="s"),
                                                HumanMessage(content="检查 src/a.py 的改动")])
    opened = []
    monkeypatch.setattr(slash_menu, "open_command_dialog", lambda parent, **kw: opened.append(kw) or "")
    w._on_user_save_command(1)
    assert opened[0]["body"] == "检查 src/a.py 的改动"


def test_bubble_shows_the_tag_and_folds_the_full_text(ui):
    w, app = ui
    w.chat_area.add_user_turn()
    w.chat_area.append_user_command("/review src/a.py", "检查 src/a.py")
    turn = w.chat_area._cur_user
    assert "/review" in turn.body.text() and "src/a.py" in turn.body.text()
    assert turn._cmd_full.isHidden() and turn.command_full_text() == "检查 src/a.py"
    turn._toggle_command_text()
    assert not turn._cmd_full.isHidden() and "收起" in turn._cmd_toggle.text()


def test_history_redraw_shows_the_tag(ui, monkeypatch):
    w, app = ui
    monkeypatch.setattr(state, "chat_history", [
        SystemMessage(content="s"),
        HumanMessage(content="检查 src/a.py", additional_kwargs={"lingxi_command": "/review src/a.py"}),
        AIMessage(content="好"),
    ])
    w._redraw_chat()
    from src.ui.message_view import UserTurn
    turn = w.chat_area.findChildren(UserTurn)[-1]
    assert turn._text == "/review src/a.py" and turn.command_full_text() == "检查 src/a.py"


def test_real_send_tags_the_history_message(monkeypatch, isolated_memory):
    """不替换 _do_send：真走一遍发送，看历史里那条消息带不带标签、气泡是不是小标签。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from src import models, mcp_client, tools, agent
    fake_llm = Mock()
    fake_llm.bind_tools.return_value = fake_llm
    monkeypatch.setattr(models, "_create_llm", lambda *args: fake_llm)
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: None)
    monkeypatch.setattr(tools, "get_mcp_tools", lambda: [])
    from src.ui.chat_window import ChatUI
    from PySide6.QtWidgets import QApplication
    monkeypatch.setattr(agent, "_create_llm", lambda *args: fake_llm)
    monkeypatch.setattr(ChatUI, "_show_current_model_config_warning", lambda self: None)
    monkeypatch.setattr(state, "ui_ref", None)
    monkeypatch.setattr(state, "current_project", None)
    app = QApplication.instance() or QApplication([])
    w = ChatUI()
    monkeypatch.setattr(w, "_spawn_worker_thread", lambda *a, **k: True)
    monkeypatch.setattr(w, "_gate_new_run_request", lambda *a, **k: "start")
    try:
        sc.save("review", "", "check $ARGUMENTS", sc.SOURCE_MINE)
        w.entry.setPlainText("/review src/a.py")
        w._send_message()
        msg = agent.chat_history[-1]
        assert msg.content == "check src/a.py"
        assert msg.additional_kwargs["lingxi_command"] == "/review src/a.py"
        assert w.chat_area._cur_user._text == "/review src/a.py"
    finally:
        session.get_active().is_generating = False
        _destroy_window(w, app)


def test_command_dialog_keeps_errors_inside(ui):
    from src.ui.slash_menu import CommandDialog
    w, app = ui
    sc.save("review", "", "x", sc.SOURCE_MINE)
    dlg = CommandDialog(w, name="review", body="y")
    dlg._save()
    assert "已经有一个 /review" in dlg.error.text() and dlg.result() == 0
    dlg.name_edit.setText("review2")
    dlg._save()
    assert dlg.result() == 1 and sc.find("review2").body == "y"
    dlg.deleteLater()


def test_command_dialog_without_project_only_allows_mine(ui):
    from src.ui.slash_menu import CommandDialog
    w, app = ui
    dlg = CommandDialog(w, source=sc.SOURCE_PROJECT, project=None)
    assert not dlg.scope_project.isEnabled() and dlg.source() == sc.SOURCE_MINE
    dlg.deleteLater()


def test_settings_tab_lists_edits_and_deletes(ui, monkeypatch):
    from src.ui import dialogs, slash_menu
    from src.ui.settings_dialog import SettingsDialog
    w, app = ui
    sc.save("review", "检查改动", "x", sc.SOURCE_MINE)
    sd = SettingsDialog(w)
    try:
        rows = sd._commands_layout.count()
        assert rows == 1
        monkeypatch.setattr(dialogs, "confirm_danger", lambda *a, **k: False)
        sd._delete_command(sc.find("review"))
        assert sc.find("review") is not None                 # 取消了不删
        monkeypatch.setattr(dialogs, "confirm_danger", lambda *a, **k: True)
        sd._delete_command(sc.find("review"))
        assert sc.find("review") is None
        app.processEvents()
        assert sd._commands_layout.count() == 1              # 只剩「还没有自己的命令」那一行
        edited = []
        monkeypatch.setattr(slash_menu, "open_command_dialog", lambda parent, **kw: edited.append(kw) or "")
        sd._edit_command(None)
        assert edited and "editing" not in edited[0]
    finally:
        sd.deleteLater()
        app.processEvents()
