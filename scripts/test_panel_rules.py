"""右侧面板的规则（src/control/ 的 panels、task_view、background_view），不开窗口。

两版界面画的都是这里算出来的。真窗口上的样子见 test_panel_window_rules.py（Qt 版）和 test_web_panels.py（网页版）。
"""
import threading

import pytest

from src import background as bg
from src import session, task_state, verification
from src.control import background_view, panels, task_view
from src.control.background_view import BackgroundDesk
from src.control.panels import RightPanels, Space
from src.prefs import _load_ui_prefs
from test_background_panel import Proc, manager_env, register  # noqa: F401 - 夹具


def space(window, side=260, task=360, *, shown=True, file=False):
    return Space(window, side, task, shown, file)


class TestPlacement:
    @pytest.mark.parametrize("s,docked", [
        (space(1212), True), (space(1211), False), (space(952, side=0), True), (space(951, side=0), False),
        (space(1532, file=True), True), (space(1531, file=True), False), (space(1412, task=560), True), (space(1411, task=560), False),
    ])
    def test_it_docks_only_when_the_chat_keeps_its_room(self, s, docked):
        p = RightPanels()
        p.docked = not docked
        assert p.dock(s) and p.docked is docked
        assert not p.dock(s), "没变就说没变"

    def test_docking_again_drops_the_overlay(self):
        p = RightPanels()
        p.dock(space(900))
        p.toggle_task(space(900))
        assert p.overlay_open and p.task_shown(space(900))
        p.dock(space(1400))
        assert not p.overlay_open
        p.dock(space(900))
        assert not p.task_shown(space(900)), "再变窄：不自己冒出来盖住对话"

    @pytest.mark.parametrize("s,docked,wanted,width", [
        (space(1800), True, 460, 460), (space(1600), True, 460, 388), (space(1532), True, 460, 320), (space(1531), True, 460, None),
        (space(1531), False, 460, 460), (space(1172), False, 460, 320), (space(1171), False, 460, None),
        (space(1532, shown=False), True, 680, 680), (space(3000), True, 100, 320),
    ])
    def test_how_wide_the_file_panel_gets(self, s, docked, wanted, width):
        p = RightPanels()
        p.docked, p.file_wanted = docked, wanted
        assert p.file_width(s) == width
        assert p.file_max(s) == max(320, p.file_room(s))

    def test_how_far_an_edge_can_be_dragged(self):
        assert panels.dragged(360, 1000, 940, 300, 560) == 420, "往左拖变宽"
        assert panels.dragged(360, 1000, 1500, 300, 560) == 300 and panels.dragged(360, 1000, 0, 300, 560) == 560
        assert panels.dragged(320, 1000, 900, 320, 280) == 320, "放不下时不会比最窄的还窄"
        p = RightPanels()
        assert p.task_max(space(1400)) == 548 and p.task_max(space(1400, file=True)) == 228
        p.docked = False
        assert p.task_max(space(1000)) == 880, "浮层只要不超出窗口"

    @pytest.mark.parametrize("width,host,want", [(360, 1000, 360), (360, 440, 320), (360, 340, 300), (560, 600, 480)])
    def test_the_overlay_leaves_some_chat_uncovered(self, width, host, want):
        assert RightPanels.overlay_width(width, host) == want


class TestSwitches:
    def test_only_a_docked_choice_is_remembered(self, isolated_memory):
        p, wide, tight = RightPanels(), space(1400), space(900)
        p.toggle_task(wide)
        assert not p.task_open and _load_ui_prefs() == {"task_panel_collapsed": True}
        p.toggle_task(tight)
        assert p.overlay_open and _load_ui_prefs() == {"task_panel_collapsed": True}
        p.toggle_task(wide)
        assert p.task_open and _load_ui_prefs() == {"task_panel_collapsed": False}

    def test_what_was_remembered_comes_back(self, isolated_memory):
        p = RightPanels()
        p.toggle_task(space(1400))
        p.task_dragged(410)
        p.file_dragged(9999)
        q = RightPanels()
        assert (q.load(), q.task_open, q.file_wanted) == (410, False, 680)

    @pytest.mark.parametrize("saved,want", [("x", (360, 460)), (None, (360, 460)), (9999, (560, 680)), (-5, (300, 320))])
    def test_a_strange_saved_width(self, isolated_memory, saved, want):
        from src.prefs import _save_ui_prefs
        _save_ui_prefs({"task_panel_width": saved, "file_panel_width": saved})
        p = RightPanels()
        assert (p.load(), p.file_wanted) == want

    def test_a_new_plan_opens_a_closed_panel_once(self, isolated_memory):
        p, wide = RightPanels(), space(1400)
        p.task_open = False
        assert p.saw_plan([{"text": "甲"}, {"text": "乙"}]) and p.new_plan(("甲", "乙"), wide) and p.task_shown(wide)
        assert not p.saw_plan([{"text": "甲", "status": "done"}, {"text": "乙"}]), "往下推进不算新计划"
        p.toggle_task(wide)
        assert not p.task_shown(wide) and not p.task_open and _load_ui_prefs() == {}, "收起临时打开的那次，不动记住的开关"

    def test_a_new_plan_stays_put_when_it_would_cover_the_chat(self):
        p = RightPanels()
        p.task_open = False
        assert not p.new_plan(("甲",), space(900)) and not p.plan_open
        assert not p.new_plan((), space(1400)), "清空计划不算"
        p.task_open = True
        assert not p.new_plan(("甲",), space(1400)) and not p.plan_open, "本来就开着"

    def test_closing_the_overlay(self):
        p = RightPanels()
        p.dock(space(900))
        assert not p.close_overlay()
        p.toggle_task(space(900))
        assert p.close_overlay() and not p.overlay_open
        p.docked = p.overlay_open = True
        assert not p.close_overlay() and p.overlay_open, "停靠着就不是浮层"


@pytest.fixture
def sess(isolated_memory):
    s = session.get_active()
    s.current_session_id = "S1"
    return s


class TestTaskView:
    def test_a_plain_chat_shows_nothing(self, sess):
        assert task_view.describe(sess) is None

    def test_a_plan_without_a_task(self, sess):
        sess.current_plan = [{"text": "甲", "status": "done"}, {"text": "乙", "status": "pending"}, {"text": None}]
        v = task_view.describe(sess)
        assert (v["progress"], v["percent"], v["requests"], v["limits"], v["switched"]) == ("1/3 完成", 33, [], [], "")
        assert v["steps"][2] == {"text": "", "status": None}

    def test_long_requests_are_cut_but_kept_whole(self, sess, monkeypatch):
        sess.current_task = {"id": "task-1"}
        long = "字" * 130
        monkeypatch.setattr(task_state, "task_requests", lambda *_a: [
            {"id": "msg-0123456789", "text": long, "is_initial": True, "kind": "user_input"},
            {"id": "msg-2", "text": "短", "kind": "legacy_unknown"}])
        first, second = task_view.describe(sess)["requests"]
        assert first == {"label": "原始要求", "id": "msg-012345", "note": "", "full": long, "text": "字" * 120 + "…"}
        assert second == {"label": "补充要求", "id": "msg-2", "note": "；来源未确认", "full": "短", "text": "短"}

    def test_only_what_the_evidence_shows(self, sess):
        for path, status in (("a.py", "passed"), ("b.py", "timeout"), ("c.py", "error")):
            verification.record_evidence(sess.verification, kind="check", checker="ruff", path=path, status=status,
                                         exit_code=0, argv=["ruff", path], cwd="C:/p")
        assert [(r["name"], r["color"]) for r in task_view.evidence(sess)] == [
            ("ruff c.py", "mv_bad"), ("ruff b.py", "mv_orange"), ("ruff a.py", "mv_ok")]
        verification.bump_change_revision(sess.verification)
        assert {r["color"] for r in task_view.evidence(sess)} == {"mv_muted"}
        assert all(r["label"].endswith("（已过期）") for r in task_view.evidence(sess))

    def test_changed_files_ask_git_once_per_change(self, sess, monkeypatch):
        from src import tools_git
        asked = []
        monkeypatch.setattr(tools_git, "diff_numstat", lambda work, files: asked.append((work, files)) or {"a.py": (2, 1, False)})
        files = task_view.ChangedFiles()
        assert files.rows(sess, "C:/p") == [] and asked == []
        sess.verification.update(dirty_files=["a.py", "b.py"], change_revision=1)
        assert files.rows(sess, "C:/p") == files.rows(sess, "C:/p") == [("a.py", 2, 1, False), ("b.py", None, None, False)]
        assert len(asked) == 1
        files.rows(sess, "C:/other")
        assert len(asked) == 2, "换了工作区要重新问"

    def test_a_step_that_is_not_in_the_chat(self, sess):
        sess.current_plan = [{"text": "甲", "status": "done"}, {"text": "乙", "status": "pending"}]
        assert task_view.missing_step(sess, 2)[0] == "第 2 步还没开始"
        for n in (0, 1, 3):
            assert "没有这一步的分段" in task_view.missing_step(sess, n)[0]


class Receipts:
    """代替界面：停完的回执先攒着，由测试决定什么时候交回去。"""

    def __init__(self):
        self.got, self.arrived = [], threading.Event()

    def __call__(self, bg_id, result):
        self.got.append((bg_id, result))
        self.arrived.set()


@pytest.fixture
def desk():
    receipts = Receipts()
    d = BackgroundDesk(receipts)
    d.receipts = receipts
    return d


class TestStopping:
    """停命令：点下去那一刻定了是哪一条，之后怎么变都是它。"""

    def test_the_one_that_was_clicked_whatever_is_chosen_later(self, desk):
        a, b = register(command="a"), register(command="b")
        desk.refresh()
        desk.selected = a
        assert desk.stop(a) and desk.busy == {a}
        desk.selected = b
        desk.mine = True
        session.set_active(session.Session())
        desk.refresh()
        assert desk.receipts.arrived.wait(5)
        assert (bg.get_snapshot(a)["running"], bg.get_snapshot(b)["running"]) == (False, True)
        desk.stopped(*desk.receipts.got[0])
        assert desk.busy == set() and b not in desk.feedback, "回执只记在它自己名下"

    def test_a_second_click_while_it_is_stopping(self, desk, monkeypatch):
        a, gate, calls = register(), threading.Event(), []
        monkeypatch.setattr(bg, "stop", lambda bg_id, **_k: calls.append(bg_id) or gate.wait(5) and {"found": True, "confirmed": True})
        desk.refresh()
        desk.stop(a)
        desk.stop(a)
        gate.set()
        assert desk.receipts.arrived.wait(5) and calls == [a]

    @pytest.mark.parametrize("why", ["exited", "gone", "stopping"])
    def test_what_changed_since_the_last_look_is_checked_again(self, desk, monkeypatch, why):
        proc = Proc()
        a = register(proc)
        desk.refresh()
        monkeypatch.setattr(bg, "stop", lambda *a, **k: pytest.fail("不该请求停止"))
        with bg._LOCK:
            if why == "exited":
                proc.code = 0
            elif why == "gone":
                bg._tasks.pop(a)
            else:
                bg._tasks[a].stop_in_progress = True
        assert desk.stop(a) is False and not desk.busy, "界面重新取一遍快照"

    def test_no_stopping_from_a_stale_list(self, desk, monkeypatch):
        a = register()
        desk.refresh()
        desk.selected = a
        monkeypatch.setattr(bg, "list_snapshots", lambda **_k: 1 / 0)
        assert not desk.refresh() and desk.error.startswith("刷新失败，以下为旧数据：ZeroDivisionError")
        assert set(desk.snapshots) == {a} and not desk.detail()["can_stop"], "旧数据还看得到，不能停"
        monkeypatch.setattr(bg, "get_snapshot", lambda *_a: pytest.fail("不该往下走"))
        desk.stop(a)
        assert not desk.busy

    def test_when_the_page_is_gone_the_stop_still_happens(self, monkeypatch):
        a, done, crashed = register(), threading.Event(), []

        def gone(*_a):
            done.set()
            raise RuntimeError("Signal source has been deleted")
        monkeypatch.setattr(threading, "excepthook", lambda args: crashed.append(args.exc_value))
        desk = BackgroundDesk(gone)
        desk.refresh()
        desk.stop(a)
        assert done.wait(5)
        for t in threading.enumerate():
            if t.name == f"bg-stop-{a}":
                t.join(5)
        assert bg.get_snapshot(a)["running"] is False and crashed == []

    def test_receipts_do_not_pile_up(self, desk):
        a, b = register(command="a"), register(command="b")
        desk.refresh()
        desk.selected = b
        desk.feedback.update({a: "甲", b: "乙", "old": "丙"})
        with bg._LOCK:
            bg._tasks.pop(b)
        desk.refresh()
        assert desk.feedback == {a: "甲", b: "乙"}, "还列着的、正选着的留下"


class TestBackgroundView:
    def test_nothing_chosen_and_chosen_but_gone(self, desk):
        v = desk.detail()
        assert (v["id"], v["title"], v["note"], v["can_stop"], v["url"]) == ("", "选择任务以查看输出", "", False, "")
        desk.selected = "bg-gone"
        desk.feedback["bg-gone"] = "停止请求发出过"
        v = desk.detail()
        assert (v["id"], v["title"], v["can_stop"], v["feedback"]) == ("", "该任务不在当前列表中", False, "停止请求发出过")
        assert "不能据此判断进程是否退出" in v["note"]

    @pytest.mark.parametrize("fields,button,can", [
        ({}, "停止此任务", True), ({"stop_requested": True}, "重试停止", True), ({"stop_in_progress": True}, "停止中…", False),
        ({"stop_requested": True, "stop_in_progress": True}, "停止中…", False)])
    def test_what_the_stop_button_says(self, desk, fields, button, can):
        a = register()
        with bg._LOCK:
            for k, v in fields.items():
                setattr(bg._tasks[a], k, v)
        desk.refresh()
        desk.selected = a
        assert (desk.detail()["stop"], desk.detail()["can_stop"]) == (button, can)

    def test_whose_command_it_is(self):
        s = session.get_active()
        s.current_session_id, s.current_session_title = "S1", None
        from langchain_core.messages import HumanMessage, SystemMessage
        s.chat_history = [SystemMessage(content="s"), HumanMessage(content="跑 一下\n构建")]
        a = register(sess=s)
        assert background_view.source(bg.get_snapshot(a)) == "会话 · 跑 一下 构建"
        s.current_session_title = "构建"
        assert background_view.source(bg.get_snapshot(a)) == "会话 · 构建"
        s.background_owner_id = "another"            # 这个对象装了别的对话
        assert background_view.source(bg.get_snapshot(a)) == "会话 · S1"
