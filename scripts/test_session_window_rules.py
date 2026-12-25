"""换会话 / 换项目 / 换工作区 / 撤销隔离 / 重试的先后规则，在真窗口上看（假外壳，不起 Electron）。

已经有测试守着的不重复：切走停靠确认卡、暂停队列、换角色见 test_review_ui_flow.py；删会话等 worker 退出、
准入闸见 test_b09_exit_barrier.py；撤销文件改动见 test_b11a_undo_button.py；切会话不改顺序见
test_session_order_on_switch.py。
"""
import os
import threading

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from fake_shell import post
from src import agent, config, input_queue, memory, projects, session, state
from src.roles import RAG_SYSTEM_PROMPT
from test_confirmation_ownership import confirmation_ui  # noqa: F401 - 夹具


@pytest.fixture
def win(confirmation_ui):  # noqa: F811
    """窗口 + 建会话 + 提示记下来。"""
    ui, new_session, _start, pump = confirmation_ui
    ui.toasts = []
    ui._show_toast = lambda text, duration=1500: ui.toasts.append(str(text))
    ui.new_session, ui.pump = new_session, pump
    state.current_project = None
    projects.set_current(None)
    return ui


def saved(text="问", *, kind="code", project=None, sid=None):
    """只在磁盘上、内存里没打开的会话。"""
    s, was = session.Session(), state.current_project
    s.session_kind, s.current_session_id = kind, sid
    s.chat_history = [SystemMessage(content="s"), HumanMessage(content=text), AIMessage(content="答")]
    state.current_project = project          # 第一次存盘时归到当时的项目
    memory.save_session(session=s)
    state.current_project = was
    session.drop(s.key)
    return s.current_session_id


def said(sess):
    return [m.content for m in sess.chat_history if isinstance(m, HumanMessage)]


def button(win, key):
    """顶栏上这个按钮此刻的样子；没露着是 None。"""
    win.chat_area._flush()
    return next((b for b in win.wire.ops("header")[-1][2] if b["key"] == key), None)


def project(tmp_path, name):
    path = tmp_path / name
    path.mkdir()
    path = str(path).replace("\\", "/")
    assert projects.add_project(path)
    return path


# ── 点一个会话 ──

class TestOpeningASession:
    def test_one_from_disk_starts_with_the_current_model(self, win, monkeypatch):
        """用哪个模型、想多深不跟着会话存盘；模式存了，用它自己的。"""
        monkeypatch.setattr(agent, "MODEL_LIST", [("甲", "cloud", "a", True), ("乙", "cloud", "b", True)])
        a, sid = win.new_session(), saved("旧问题")
        session.set_active(a)
        a.current_model_index, a.reasoning_effort, a.agent_mode = 1, "high", "plan"
        win._load_session(sid)
        now = session.get_active()
        assert now is not a and said(now) == ["旧问题"] and session.get(sid) is now
        assert (now.current_model_index, now.reasoning_effort, now.agent_mode) == (1, "high", "act")

    def test_one_already_open_is_never_read_again(self, win):
        a, b = win.new_session(), win.new_session()
        session.set_active(a)
        b.chat_history.append(AIMessage(content="还没存盘的半截"))
        win._load_session(b.current_session_id)
        assert session.get_active() is b and b.chat_history[-1].content == "还没存盘的半截"

    def test_a_recycled_object_is_read_again(self, win):
        """恢复默认之类会把会话对象清成空白、却还以旧编号留在册上：认编号，不能显示成空白。"""
        a, sid = win.new_session(), saved("旧问题")
        session.set_active(a)
        stale = session.Session()
        stale.key = sid
        session.sessions[sid] = stale
        win._load_session(sid)
        assert session.get_active() is not stale and said(session.get_active()) == ["旧问题"]

    def test_one_that_cannot_be_read_changes_nothing(self, win, monkeypatch):
        a = win.new_session()
        session.set_active(a)
        monkeypatch.setattr(agent, "load_session", lambda *x, **k: False)
        win._load_session("没有这个会话")
        assert session.get_active() is a and session.get("没有这个会话") is None

    def test_the_one_being_left_is_saved_first(self, win):
        a, b = win.new_session(), win.new_session()
        session.set_active(a)
        a.chat_history.append(AIMessage(content="刚写完"))
        win._load_session(b.current_session_id)
        again = session.Session()
        assert memory.load_session(a.current_session_id, session=again)
        assert again.chat_history[-1].content == "刚写完"

    def test_the_message_waiting_to_go_out_is_cancelled_at_once(self, win):
        """旧 worker 还没退出、消息登记着等它：切走当场取消并说一声，不等到要发的时候才发现。"""
        a, b, gate = win.new_session(), win.new_session(), threading.Event()
        session.set_active(a)
        a.last_worker = threading.Thread(target=gate.wait, args=(10,), daemon=True)
        a.last_worker.start()
        try:
            assert win._gate_new_run_request(a, "send", text="等着") == "queued"
            win._load_session(b.current_session_id)
            assert win._pending_run_for(a) is None
            assert "已切换到其它会话，待发送的消息已取消（输入保留在输入框）" in win.toasts
        finally:
            gate.set()
            a.last_worker.join(5)

    def test_the_project_follows_the_session(self, win, tmp_path):
        p, q = project(tmp_path, "p"), project(tmp_path, "q")
        projects.set_current(p)
        state.current_project = p
        a, sid = win.new_session(), saved(project=q)
        session.set_active(a)
        win._load_session(sid)
        assert projects.get_current() == q and state.current_project == q
        assert q in win.project_btn.toolTip()

    def test_a_knowledge_session_leaves_the_project_alone_and_avoids_the_cli_model(self, win, tmp_path, monkeypatch):
        monkeypatch.setattr(agent, "MODEL_LIST", [("CC", "claude-code", "claude", False), ("甲", "cloud", "a", False)])
        p = project(tmp_path, "p")
        projects.set_current(p)
        state.current_project = p
        a, sid = win.new_session(), saved(kind="rag")
        session.set_active(a)
        a.current_model_index = 0
        win._load_session(sid)
        now = session.get_active()
        assert now.session_kind == "rag" and now.current_model_index == 1
        assert projects.get_current() == p and state.current_project == p

    def test_its_unread_mark_goes_away_and_the_button_follows_its_run(self, win, monkeypatch):
        a, b = win.new_session(), win.new_session()
        session.set_active(a)
        b.needs_redraw, b.is_generating = True, True
        shown = []
        monkeypatch.setattr(win, "_update_btn_state", shown.append)
        win._load_session(b.current_session_id)
        assert not b.needs_redraw and shown[-1] == "stop"
        b.is_generating = False
        win._load_session(a.current_session_id)
        assert shown[-1] == "disabled"

    @pytest.mark.parametrize("broken", [False, True])
    def test_live_events_wait_only_while_it_is_being_redrawn(self, win, monkeypatch, broken):
        """重画完之前 worker 到的事件只记下来；画的时候出错也要恢复，不然以后一直不实时显示。"""
        a, b = win.new_session(), win.new_session()
        session.set_active(a)
        during = []

        def redraw(sess=None):
            during.append((session.get_active(), b.replay_pending))
            if broken:
                raise RuntimeError("画不出来")
        monkeypatch.setattr(win, "_redraw_chat_live", redraw)
        if broken:
            with pytest.raises(RuntimeError):
                win._load_session(b.current_session_id)
        else:
            win._load_session(b.current_session_id)
        assert during == [(b, True)] and b.replay_pending is False


# ── 新对话、换项目 ──

class TestNewSession:
    @pytest.mark.parametrize("kind", ["code", "rag"])
    def test_a_new_chat_stays_in_the_workspace(self, win, kind, monkeypatch, tmp_path):
        monkeypatch.setattr(config, "RAG_KB_DIR", str(tmp_path) if kind == "rag" else "")
        a = win.new_session()
        a.session_kind = kind
        session.set_active(a)
        win._new_chat()
        now = session.get_active()
        assert now is not a and now.session_kind == kind and now.rag_mode is (kind == "rag")
        assert len(now.chat_history) == 1 and now.current_session_id is None and session.get(now.key) is now
        assert session.get(a.current_session_id) is a, "原来那个还开着"

    @pytest.mark.parametrize("how", ["/clear", "新对话", "第一次进知识库"])
    def test_the_chat_being_left_lets_go_of_what_was_waiting(self, win, how):
        """和点别的会话一样：等旧 worker 退出再发的那条取消，排队的留着、暂停。"""
        a, gate = win.new_session(), threading.Event()
        session.set_active(a)
        input_queue.enqueue(a.input_queue, input_queue.new_queue_item("接着做", []))
        a.last_worker = threading.Thread(target=gate.wait, args=(10,), daemon=True)
        a.last_worker.start()
        try:
            assert win._gate_new_run_request(a, "send", text="等着") == "queued"
            {"/clear": lambda: win._run_builtin("clear"), "新对话": lambda: post(win, t="newChat"),
             "第一次进知识库": lambda: win._set_ui_mode("kb")}[how]()
            assert session.get_active() is not a and win._pending_run_for(a) is None
            assert "已切换到其它会话，待发送的消息已取消（输入保留在输入框）" in win.toasts
            assert a.input_queue["paused"] and [it["text"] for it in a.input_queue["items"]] == ["接着做"]
        finally:
            gate.set()
            a.last_worker.join(5)

    def test_building_one_does_not_bring_it_to_the_front(self, win, monkeypatch, tmp_path):
        monkeypatch.setattr(config, "RAG_KB_DIR", str(tmp_path))
        a = win.new_session()
        session.set_active(a)
        kb = win.create_session_for_kind("rag")
        assert session.get_active() is a and session.current_session() is a
        assert kb.chat_history[0].content.startswith(RAG_SYSTEM_PROMPT[:40]), "提示词按它自己的工作区来"
        assert not win.create_session_for_kind("code").chat_history[0].content.startswith(RAG_SYSTEM_PROMPT[:40])

    def test_a_deleted_chat_is_not_written_back_by_pausing_its_queue(self, win):
        a = win.new_session()
        session.set_active(a)
        input_queue.enqueue(a.input_queue, input_queue.new_queue_item("接着做", []))
        sid = a.current_session_id
        win._delete_session(sid)
        assert not os.path.exists(os.path.join(memory.memory_dir(), f"{sid}.json")) and memory.list_sessions("__all__") == []

    def test_changing_project_opens_an_empty_chat_in_it(self, win, tmp_path, monkeypatch):
        monkeypatch.setattr(agent, "MODEL_LIST", [("甲", "cloud", "a", True), ("乙", "cloud", "b", True)])
        p, q = project(tmp_path, "p"), project(tmp_path, "q")
        projects.set_current(p)
        state.current_project = p
        a = win.new_session()
        a.current_model_index, a.reasoning_effort, a.rag_mode = 1, "low", True
        session.set_active(a)
        a.chat_history.append(AIMessage(content="刚写完"))
        input_queue.enqueue(a.input_queue, input_queue.new_queue_item("接着做", []))
        win._collapsed_projects = {p, q}
        win._switch_project(q)
        now = session.get_active()
        assert now is not a and now.session_kind == "code" and now.rag_mode is False
        assert (now.current_model_index, now.reasoning_effort) == (1, "low") and len(now.chat_history) == 1
        assert projects.get_current() == q and state.current_project == q
        assert win._collapsed_projects == {p}, "切到的项目自动展开"
        assert a.input_queue["paused"]
        entry = next(e for e in memory.list_sessions("__all__") if e["id"] == a.current_session_id)
        assert entry["project"] == p, "旧会话还归旧项目"

    def test_changing_project_cancels_the_message_waiting_to_go_out(self, win, tmp_path):
        q = project(tmp_path, "q")
        a, gate = win.new_session(), threading.Event()
        session.set_active(a)
        a.last_worker = threading.Thread(target=gate.wait, args=(10,), daemon=True)
        a.last_worker.start()
        try:
            assert win._gate_new_run_request(a, "send", text="等着") == "queued"
            win._switch_project(q)
            assert win._pending_run_for(a) is None
            assert "已切换项目，待发送的消息已取消（输入保留在输入框）" in win.toasts
        finally:
            gate.set()
            a.last_worker.join(5)

    def test_a_project_change_that_cannot_be_saved_warns_and_still_changes(self, win, tmp_path, monkeypatch):
        from src.ui import dialogs
        q = project(tmp_path, "q")
        a, warned = win.new_session(), []
        session.set_active(a)
        monkeypatch.setattr(projects, "set_current", lambda path: False)
        monkeypatch.setattr(dialogs, "warning", lambda parent, title, text, *x, **k: warned.append(title))
        win._switch_project(q)
        assert warned == ["项目切换"] and state.current_project == q and session.get_active() is not a


class TestRemovingAProject:
    @pytest.fixture
    def two(self, win, tmp_path, monkeypatch):
        from src.ui import dialogs
        p, q = project(tmp_path, "p"), project(tmp_path, "q")
        projects.set_current(p)
        state.current_project = p
        win.answer, win.warned = dialogs.Yes, []
        monkeypatch.setattr(dialogs, "question", lambda *a, **k: win.answer)
        monkeypatch.setattr(dialogs, "warning", lambda parent, title, text, *x, **k: win.warned.append(text))
        a = win.new_session()
        session.set_active(a)
        return win, a, p, q

    @staticmethod
    def owner(sess):
        return next(e.get("project") for e in memory.list_sessions("__all__") if e["id"] == sess.current_session_id)

    def test_saying_no_keeps_it(self, two):
        from src.ui import dialogs
        win, a, p, _q = two
        win.answer = dialogs.No
        win._remove_current_project()
        assert projects.get_current() == p and self.owner(a) == p and session.get_active() is a

    def test_its_sessions_move_to_no_project(self, two):
        win, a, p, q = two
        win._remove_current_project()
        assert [x["path"] for x in projects.list_projects()] == [q] and projects.get_current() is None
        assert self.owner(a) is None and session.get_active() is not a and state.current_project is None

    def test_a_remove_that_cannot_be_saved_moves_nothing(self, two, monkeypatch):
        """顺序反过来的话：会话已经归到无项目、项目却还在列表里。"""
        win, a, p, _q = two
        monkeypatch.setattr(projects, "remove_project", lambda path: False)
        win._remove_current_project()
        assert self.owner(a) == p and session.get_active() is a
        assert win.warned == ["移除未能保存（磁盘 / 权限问题），项目保持不变，请稍后重试。"]

    def test_a_session_file_that_cannot_be_rewritten_is_said(self, two, monkeypatch):
        win, a, _p, _q = two

        def boom(path):
            raise OSError("占用")
        monkeypatch.setattr(agent, "move_sessions_to_no_project", boom)
        win._remove_current_project()
        assert len(win.warned) == 1 and "个别会话的归类文件未能即时写入" in win.warned[0]
        assert projects.get_current() is None

    def test_removing_another_one_from_its_title_keeps_this_chat_open(self, two):
        win, a, p, q = two
        folders, _line, item = win._project_header_menu(q).items
        assert folders.text == "附加目录..." and item.text == "从列表移除此项目" and item.danger and not folders.danger
        item.run()
        assert [x["path"] for x in projects.list_projects()] == [p]
        assert projects.get_current() == p and session.get_active() is a

    def test_a_project_that_is_not_in_the_list_has_no_menu(self, two, tmp_path):
        assert two[0]._project_header_menu(str(tmp_path / "没登记过")) is None


# ── 编码 / 知识库 ──

class TestWorkspaces:
    def test_switching_back_returns_to_the_same_chat(self, win):
        a = win.new_session()
        session.set_active(a)
        win._set_ui_mode("kb")
        kb = session.get_active()
        assert kb.session_kind == "rag" and win.toasts[-1] == "知识库工作区"
        win._set_ui_mode("code")
        assert session.get_active() is a and win.toasts[-1] == "编码工作区"
        win._set_ui_mode("kb")
        assert session.get_active() is kb, "没存过盘的空会话也找得回来"

    def test_the_first_time_it_opens_the_latest_one(self, win):
        saved("早", kind="rag", sid="20260101_000000_000001")
        late = saved("晚", kind="rag", sid="20260101_000000_000002")
        session.set_active(win.new_session())
        win._set_ui_mode("kb")
        assert session.get_active().current_session_id == late

    def test_not_while_a_reply_is_being_written(self, win):
        a = win.new_session()
        session.set_active(a)
        a.is_generating = True
        win._set_ui_mode("kb")
        a.is_generating = False
        assert session.get_active() is a and win.toasts == ["生成中不能切换编码/知识库工作区，请先停止"]


# ── 删除 ──

class TestDeleting:
    def test_the_open_one_is_replaced_by_a_fresh_object(self, win, monkeypatch):
        """清一清接着用的话，计划、任务、排队消息会跟着进下一段对话、发给模型。"""
        from src import hooks, worktree
        ended, finished = [], []
        monkeypatch.setattr(hooks, "session_end", lambda sess, why: ended.append((sess, why)))
        monkeypatch.setattr(worktree, "finish", lambda sess, apply_changes: finished.append((sess, apply_changes)))
        a = win.new_session()
        session.set_active(a)
        a.current_plan, a.worktree = [{"text": "一", "status": "pending"}], "C:/wt"
        sid = a.current_session_id
        win._delete_session(sid)
        now = session.get_active()
        assert now is not a and now.current_plan in (None, []) and len(now.chat_history) == 1
        assert ended == [(a, "delete")] and finished == [(a, False)], "隔离区丢掉，不往项目里合"
        assert a.ephemeral, "排着队的收尾不能把它又存回来"
        assert sid not in [e["id"] for e in memory.list_sessions("__all__")]
        assert not os.path.exists(os.path.join(memory.memory_dir(), f"{sid}.json"))

    def test_another_one_does_not_touch_the_open_chat(self, win, monkeypatch):
        a, b = win.new_session(), win.new_session()
        session.set_active(a)
        monkeypatch.setattr(win, "_activate_session", lambda sess: pytest.fail("前台没换"))
        win._delete_session(b.current_session_id)
        assert session.get_active() is a and [e["id"] for e in memory.list_sessions("__all__")] == [a.current_session_id]

    def test_one_that_is_only_on_disk(self, win):
        a, sid = win.new_session(), saved()
        session.set_active(a)
        win._delete_session(sid)
        assert session.get_active() is a and sid not in [e["id"] for e in memory.list_sessions("__all__")]

    def test_asking_first(self, win, monkeypatch):
        from src.ui import dialogs
        a, b = win.new_session(), win.new_session()
        session.set_active(a)
        asked, answer = [], [False]
        monkeypatch.setattr(dialogs, "confirm_danger", lambda parent, title, text, button, **k: asked.append((title, text, button)) or answer[0])
        win._confirm_delete_session(b.current_session_id, " 标题 ")
        assert asked == [("删除会话？", "确认删除「标题」？", "删除")] and len(memory.list_sessions("__all__")) == 2
        answer[0] = True
        win._confirm_delete_session(b.current_session_id, "")
        assert asked[-1][1] == "确认删除「新对话」？" and len(memory.list_sessions("__all__")) == 1


# ── 隔离 ──

class TestIsolation:
    @pytest.fixture
    def iso(self, win, tmp_path, monkeypatch):
        from src import worktree
        p = project(tmp_path, "p")
        projects.set_current(p)
        state.current_project = p
        a = win.new_session()
        session.set_active(a)
        win._refresh_project_indicator()
        win.dirty, win.made, win.done = False, "C:/wt", (True, "")

        def create(sess, path, session_id=None):
            assert path == p and session_id == a.current_session_id
            sess.worktree = win.made
            return win.made

        def finish(sess, apply_changes):
            assert apply_changes, "点「恢复」要把改动合回项目"
            if win.done[0]:
                sess.worktree = None
            return win.done
        monkeypatch.setattr(worktree, "has_uncommitted_changes", lambda path: win.dirty)
        monkeypatch.setattr(worktree, "create", create)
        monkeypatch.setattr(worktree, "finish", finish)
        return win, a

    def test_on_and_back(self, iso):
        win, a = iso
        assert button(win, "isolation")["on"] is False
        win._toggle_isolation()
        assert a.worktree == "C:/wt" and button(win, "isolation")["on"] is True
        assert win.toasts == ["隔离模式已开启，worktree: C:/wt"] and "隔离模式" in win.project_btn.toolTip()
        win._toggle_isolation()
        assert a.worktree is None and button(win, "isolation")["on"] is False
        assert win.toasts[-1] == "✓ 隔离区改动已恢复到主项目"

    def test_uncommitted_changes_are_mentioned_first(self, iso):
        win, _a = iso
        win.dirty = True
        win._toggle_isolation()
        assert "主工作区有未提交改动" in win.toasts[0] and "已开启" in win.toasts[1]

    def test_changes_that_do_not_apply_stay_isolated(self, iso):
        win, a = iso
        win._toggle_isolation()
        win.done = (False, "合不回去：a.py 冲突")
        win._toggle_isolation()
        assert a.worktree == "C:/wt" and button(win, "isolation")["on"] is True and win.toasts[-1] == "合不回去：a.py 冲突"

    def test_not_a_repository(self, iso):
        win, a = iso
        win.made = None
        win._toggle_isolation()
        assert not a.worktree and win.toasts == ["无法创建隔离环境（非 git 仓库？）"]

    def test_not_while_running_and_not_without_a_project(self, iso):
        win, a = iso
        a.is_generating = True
        win._toggle_isolation()
        a.is_generating = False
        assert not a.worktree and win.toasts == ["生成中不能切换隔离模式"]
        state.current_project = None
        win._toggle_isolation()
        assert not a.worktree and len(win.toasts) == 1
        win._refresh_project_indicator()
        assert button(win, "isolation") is None, "没有项目：没有这个按钮"


# ── 重试 ──

class TestRetry:
    @pytest.fixture
    def failed(self, win, monkeypatch):
        a = win.new_session()
        session.set_active(a)
        win.spawned, win.starts = [], True
        monkeypatch.setattr(win, "_spawn_worker_thread",
                            lambda sess, target, args=(), kwargs=None: win.spawned.append((sess, args)) or win.starts)
        yield win, a
        a.is_generating = False

    @pytest.mark.parametrize("content", ["", "  \n", [], [{"type": "thinking", "thinking": "想"}]])
    def test_the_empty_reply_is_dropped(self, failed, content):
        win, a = failed
        a.chat_history.append(AIMessage(content=content))
        win._on_retry()
        assert not isinstance(a.chat_history[-1], AIMessage) and win.spawned == [(a, (a,))] and a.is_generating

    @pytest.mark.parametrize("content", ["写了一半", [{"type": "output_text", "text": "写了一半"}]])
    def test_a_reply_with_words_is_kept(self, failed, content):
        win, a = failed
        a.chat_history.append(AIMessage(content=content))
        a.stop_flag = True
        win._on_retry()
        assert a.chat_history[-1].content == content and not a.stop_flag

    def test_no_thread(self, failed):
        win, _a = failed
        win.starts = False
        win._on_retry()
        assert win.toasts == ["重试失败：无法创建工作线程，请稍后再试"]

    def test_not_while_running(self, failed):
        win, a = failed
        a.is_generating = True
        a.chat_history.append(AIMessage(content=""))
        win._on_retry()
        assert win.spawned == [] and isinstance(a.chat_history[-1], AIMessage)


# ── 角色卡 ──

class TestRoleCard:
    @pytest.fixture
    def pick(self, win, monkeypatch):
        """点开角色菜单，选文字是 choice 的那一项。"""
        from src.ui.web_popups import WebMenu

        def go(choice):
            seen = []

            def pick_one(menu, *_a, **_k):
                items = [x for x in menu.items if x is not None]
                seen.extend((x.text, bool(x.checked), x.enabled) for x in items)
                return next((x for x in items if x.text == choice), None)
            monkeypatch.setattr(WebMenu, "exec", pick_one)
            win._sync_header_from_session()
            post(win, t="headerClick", scene=win.web_header._scene, key="role", x=1, y=1)
            return seen
        session.set_active(win.new_session())
        yield win, go
        agent.clear_role_card()

    def test_import_then_back_to_the_default(self, pick, tmp_path, monkeypatch):
        from src.ui import header
        win, go = pick
        a = session.get_active()
        card = tmp_path / "严格的审稿人.md"
        card.write_text("你很严格", encoding="utf-8")
        monkeypatch.setattr(header.FileDialog, "getOpenFileName", staticmethod(lambda *x, **k: (str(card), "")))
        go("导入角色卡 (.md)")
        b = session.get_active()
        assert b is not a and agent.get_current_role_name() == "严格的审稿人"
        assert button(win, "role")["on"] is True and "严格的审稿人" in button(win, "role")["tip"]
        assert ("当前: 严格的审稿人", False, False) in go("恢复默认角色")
        assert session.get_active() is not b and not agent.get_current_role_name()
        assert button(win, "role")["on"] is False and button(win, "role")["text"] == "默认助手"

    def test_a_card_that_cannot_be_read_keeps_this_chat(self, pick, tmp_path, monkeypatch):
        from src.ui import dialogs, header
        win, go = pick
        a, said_ = session.get_active(), []
        monkeypatch.setattr(header.FileDialog, "getOpenFileName", staticmethod(lambda *x, **k: (str(tmp_path / "没有.md"), "")))
        monkeypatch.setattr(dialogs, "critical", lambda parent, title, text, **k: said_.append(title))
        go("导入角色卡 (.md)")
        assert said_ == ["读取角色卡失败"] and session.get_active() is a
