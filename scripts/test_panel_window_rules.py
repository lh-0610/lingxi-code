"""右侧三块（任务面板、文件面板的外壳、后台任务页）接在窗口上的样子：谁停靠、谁让位、各多宽，和它们发给网页写什么。

真窗口、假外壳，不起 Electron。规则本身在 test_panel_rules.py，开关和浮层在 test_task_panel_dock.py，标签页、浏览器、放大在 test_file_panel.py，
停命令在 test_background_panel.py，网页真画成什么样在 test_web_panels.py。
"""
import pytest

from src import background as bg
from src import session, verification
from src import tools as _tools
from src.prefs import _load_ui_prefs
from test_background_panel import Proc, detail, manager_env, panel, register  # noqa: F401 - 夹具
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture()
def w(ui):
    """面板都是刚启动的样子：任务面板开着、360 宽，文件面板没有标签、460 宽。"""
    from src.control.panels import FILE_DEFAULT, TASK_DEFAULT, RightPanels
    from src.ui.control_host import control_of
    panels = control_of(ui).panels

    def fresh():
        ui.file_panel.close_all()
        panels.__dict__.update(RightPanels().__dict__)
        ui.plan_panel.setFixedWidth(TASK_DEFAULT)
        ui.file_panel.setFixedWidth(FILE_DEFAULT)
        if ui.sidebar.isHidden():
            ui._toggle_sidebar()
    fresh()
    ui.resize(1440, 900)
    ui.arrange()
    yield ui
    fresh()
    ui.resize(1100, 760)


def drag(w, which, dx, *, drop=True):
    """在网页上按住左边缘往左拖 dx 像素。"""
    post(w, t="grabEdge", panel=which, x=1000)
    post(w, t="dragEdge", panel=which, x=1000 - dx)
    if drop:
        post(w, t="dropEdge", panel=which)


def told(w, name):
    """网页上这一样现在画着什么（没变的不会再发一遍，所以看上次发的）。"""
    return next(list(part._shown[name][1:]) for part in (w.web_panels, w.web_header) if name in part._shown)


class TestPlacement:
    """窗口多宽、侧栏开没开、开着什么 → 谁停靠、谁让位、各多宽。"""

    # (窗口宽, 侧栏, 任务面板的开关, 文件面板) → (停靠, 任务面板露着, 文件面板露着, 文件面板多宽, 两块各最多拖到多宽)
    @pytest.mark.parametrize("width,side,task,file,want", [
        (600, True, True, "", (False, False, False, 460, 480, 320)),
        (1211, True, True, "", (False, False, False, 460, 1091, 359)),
        (1212, True, True, "", (True, True, False, 460, 360, 320)),
        (951, False, True, "", (False, False, False, 460, 831, 359)),
        (952, False, True, "", (True, True, False, 460, 360, 320)),
        (1400, True, False, "", (True, False, False, 460, 548, 548)),
        # 开着文件：先给它留最窄一档（320），放不下时任务面板先让成浮层，再放不下文件面板藏起来
        (1171, True, True, "open", (False, False, False, 460, 1051, 320)),
        (1172, True, True, "open", (False, False, True, 320, 1052, 320)),
        (1400, True, True, "open", (False, False, True, 460, 1280, 548)),
        (1531, True, True, "open", (False, False, True, 460, 1411, 679)),
        (1532, True, True, "open", (True, True, True, 320, 360, 320)),
        (1600, True, True, "open", (True, True, True, 388, 428, 388)),
        (1800, True, True, "open", (True, True, True, 460, 628, 588)),
        (1400, False, True, "open", (True, True, True, 448, 488, 448)),
        (1532, True, False, "open", (True, False, True, 460, 360, 680)),
        # 用户收起来的不占地方，也不会自己弹回来
        (1212, True, True, "collapsed", (True, True, False, 360, 360, 320)),
        (1800, True, True, "collapsed", (True, True, False, 460, 948, 588)),
    ])
    def test_who_gets_the_room(self, w, width, side, task, file, want):
        w._task_panel_open = task
        if not side:
            w._toggle_sidebar()
        w.resize(width, 700)
        if file:
            w._on_task_panel_file_clicked("a.py")
        if file == "collapsed":
            w.file_panel.collapse()
        assert (w._task_panel_docked, w.plan_panel.isVisible(), w.file_panel.isVisible(), w.file_panel.width(),
                w._task_panel_max_width(), w._file_panel_max_width()) == want
        if w.file_panel.isVisible() or w._task_panel_docked:
            assert w.chat_area.width() >= 592

    @pytest.mark.parametrize("window_width,width", [(600, 300), (700, 320), (800, 360)])
    def test_the_overlay_never_covers_the_whole_chat(self, w, window_width, width):
        w.resize(window_width, 700)
        w._toggle_task_panel()
        assert (w.plan_panel.width(), w.plan_panel.x() + w.plan_panel.width()) == (width, window_width)

    def test_a_file_opened_from_the_overlay_puts_it_away(self, w):
        w.resize(1200, 700)
        w._toggle_task_panel()
        assert w.plan_panel.isVisible()
        w._on_task_panel_file_clicked("a.py")
        assert w.file_panel.isVisible() and not w.plan_panel.isVisible()

    def test_a_file_that_does_not_fit_says_so(self, w):
        w.resize(900, 700)
        w._on_task_panel_file_clicked("a.py")
        assert w.wire.told("toast") == ["窗口太窄，文件面板暂时放不下；拉宽窗口就能看到"] and not w.file_panel.isVisible()

    def test_jumping_to_a_step_puts_the_overlay_away(self, w, monkeypatch):
        w.resize(900, 700)
        w._toggle_task_panel()
        monkeypatch.setattr(w.chat_area, "scroll_to_step", lambda n, title: n == 1)
        w._on_task_panel_step_clicked(2, "没有这一步")
        assert w.plan_panel.isVisible(), "没跳成就留着"
        w._on_task_panel_step_clicked(1, "读懂")
        assert not w.plan_panel.isVisible() and not w._task_panel_overlay_open


class TestDragging:
    def test_the_file_panel_stops_at_its_limits_and_remembers(self, w):
        w.resize(1800, 800)
        w._on_task_panel_file_clicked("a.py")
        fp = w.file_panel
        drag(w, "file", 50)
        assert (fp.width(), _load_ui_prefs()["file_panel_width"], w._file_panel_wanted_width) == (510, 510, 510)
        drag(w, "file", 3000)
        assert fp.width() == 588, "对话区还要留 592"
        drag(w, "file", -3000)
        assert fp.width() == fp.MIN_WIDTH

    def test_nothing_moves_the_edge_while_it_is_held(self, w):
        """拖到一半别处又重算了一遍摆放：不能把宽度改回去，和手抢。"""
        w.resize(1800, 800)
        w._on_task_panel_file_clicked("a.py")
        drag(w, "file", 60, drop=False)
        assert w.file_panel.is_dragging()
        w._refresh_responsive_layout()
        assert w.file_panel.width() == 520 and _load_ui_prefs().get("file_panel_width") is None, "松手才记"
        post(w, t="dropEdge", panel="file")
        assert not w.file_panel.is_dragging() and w.file_panel.width() == 520

    def test_a_move_without_a_press_does_nothing(self, w):
        start = w.plan_panel.width()
        post(w, t="dragEdge", panel="task", x=500)
        post(w, t="dropEdge", panel="task")
        assert w.plan_panel.width() == start and _load_ui_prefs() == {}

    def test_the_overlay_can_be_wider_than_when_docked(self, w):
        w.resize(1000, 800)
        w._toggle_task_panel()
        drag(w, "task", 100)
        assert w.plan_panel.width() == 460 and _load_ui_prefs()["task_panel_width"] == 460
        assert w.plan_panel.x() + w.plan_panel.width() == 1000, "还是贴着右边"


@pytest.fixture
def task(w):
    """有计划、有要求的任务面板。返回 (重画并取网页上画着什么, 会话)。"""
    from langchain_core.messages import HumanMessage

    from src import task_state
    sess = session.get_active()
    msg = HumanMessage(content="修好 <b>登录</b>")
    task_state.tag_user_message(msg)
    sess.chat_history.append(msg)
    task_state.sync_user_requests(sess)
    _tools.update_plan.func("[x] 读懂 <i>登录</i>\n[~] 修复\n[ ] 补测试")

    def draw():
        w._render_plan_panel()
        return told(w, "taskPanel")[1]
    return draw, sess


class TestTaskPanel:
    def test_progress_steps_and_requests(self, task):
        draw, sess = task
        v, mid = draw(), sess.current_task["request_message_ids"][0]
        assert (v["progress"], v["percent"], v["limits"]) == ("1/3 完成", 33, [])
        assert [(s["text"], s["status"]) for s in v["steps"]] == [("读懂 <i>登录</i>", "done"), ("修复", "in_progress"), ("补测试", "pending")], "原样交过去，网页按纯文字画"
        assert [(r["label"], r["id"], r["text"]) for r in v["requests"]] == [("原始要求", mid[:10], "修好 <b>登录</b>")]

    def test_a_task_without_steps(self, task):
        draw, sess = task
        sess.current_plan = []
        v = draw()
        assert (v["progress"], v["percent"], v["steps"]) == ("准备中", None, [])

    def test_limits_are_listed_as_written(self, task):
        draw, sess = task
        sess.current_task["pinned_constraints"] = ["- 兼容 <Windows>", "* 不联网"]
        assert draw()["limits"] == ["- 兼容 <Windows>", "* 不联网"]

    @pytest.mark.parametrize("summary,reason", [("", ""), ("加了 1 步", "<需求变了>"), ("", "<需求变了>")])
    def test_why_the_plan_changed(self, task, summary, reason):
        draw, sess = task
        sess.current_task.update(last_plan_change_reason=reason, last_plan_change_summary=summary)
        assert draw()["change"] == {"summary": summary, "reason": reason}

    def test_the_switch_banner_belongs_to_the_task_on_screen(self, task):
        draw, sess = task
        sess.last_task_switch = {"new_task_id": sess.current_task["id"], "reason": ""}
        v = draw()
        assert v["switched"] == "已开始新任务（原因：未说明）" and v["undo"]
        sess.last_task_switch["new_task_id"] = "task-other"
        v = draw()
        assert (v["switched"], v["undo"]) == ("", "")

    def test_where_a_request_came_from(self, task):
        draw, sess = task
        sess.current_task["request_message_ids"].append("msg-gone")
        assert [(r["label"], r["note"]) for r in draw()["requests"]][1] == ("补充要求", "；原文已不在历史中")

    @pytest.mark.parametrize("status,text,color", [
        ({"gaps": [f"第 {i} 条\n" + "很长" * 60 for i in range(6)]}, "待完成的验证（6 项）：", "mv_orange"),
        ({"state": "failed", "failed": 2}, "最近的检查有 2 项未通过", "mv_bad"),
        ({"state": "checked", "passed": 3}, "已执行的检查通过（3 项）", "mv_ok"),
        ({"inconclusive": 1}, "已尝试 1 项检查，但没有得到通过结论（未执行、已取消或结果未知）", "mv_orange"),
        ({"stale": 2}, "跑过的 2 项检查都在之后的代码改动之前，已过期，需要重新跑", "mv_orange"),
        ({}, "尚未执行检查，没有验证证据", "mv_muted"),
    ])
    def test_verification_status(self, task, monkeypatch, status, text, color):
        from src import task_state
        draw, _sess = task
        monkeypatch.setattr(task_state, "verification_status", lambda _s: {
            "gaps": [], "state": "none", "failed": 0, "passed": 0, "inconclusive": 0, "stale": 0, **status})
        shown = draw()["status"]
        assert (shown["text"], shown["color"]) == (text, color)
        if status.get("gaps"):
            assert len(shown["items"]) == 4 and shown["more"] == "（另有 2 项）", "只列四条"
            assert all("\n" not in it and it.endswith("…") for it in shown["items"]), "每条一行"
        if status.get("passed"):
            assert "不代表所有要求都已满足" in shown["rest"]

    def test_evidence_lists_what_runs_now_first(self, w, task):
        draw, sess = task
        sess.current_session_id = "S1"
        for path, status in (("a.py", "passed"), ("b.py", "failed")):
            verification.record_evidence(sess.verification, kind="check", checker="ruff", path=path, status=status,
                                         exit_code=0, argv=["ruff", path], cwd="C:/p")
        register(command="npm run <dev>")
        draw()
        rows, _more = told(w, "taskEvidence")
        assert (rows[0]["name"], rows[0]["label"]) == ("npm run <dev>", "运行中 0 分 00 秒")
        assert [r["name"] for r in rows[1:]] == ["ruff b.py", "ruff a.py"], "在跑的在最上面，其余新的在上"
        sess.current_session_id = "S2"
        w.plan_panel._refresh()
        assert "npm run <dev>" not in [r["name"] for r in told(w, "taskEvidence")[0]], "别的会话的命令不列"

    def test_changed_files_say_how_much(self, w, task, monkeypatch):
        monkeypatch.setattr(w.plan_panel, "files_provider", lambda _s: [("src/a.py", 3, 1, False), ("new.py", 9, 0, True), ("bin.dat", None, None, False)])
        w.plan_panel._refresh()
        rows, total, more = told(w, "taskFiles")
        assert [(r["path"], r["added"], r["removed"], r["fresh"]) for r in rows] == [("src/a.py", 3, 1, False), ("new.py", 9, 0, True), ("bin.dat", None, None, False)]
        assert (total, more) == (3, "")
        monkeypatch.setattr(w.plan_panel, "files_provider", lambda _s: 1 / 0)
        w.plan_panel._refresh()
        assert told(w, "taskFiles") == [[], 0, ""], "查不出来就不列，不连累别的"

    def test_the_ring_turns_only_while_it_runs(self, w, task):
        p, sess = w.plan_panel, task[1]
        assert told(w, "taskRunning") == [False]
        try:
            sess.is_generating = True
            p._refresh()
            assert told(w, "taskRunning") == [True]
            p.set_collapsed(True)
            assert not p._timer.isActive(), "看不见就停"
            p.set_collapsed(False)
            assert p._timer.isActive()
        finally:
            sess.is_generating = False
        p._refresh()
        assert told(w, "taskRunning") == [False]

    def test_line_counts_are_asked_once_per_change(self, w, task, monkeypatch):
        from src import tools_git
        sess, asked = task[1], []
        monkeypatch.setattr(tools_git, "diff_numstat", lambda work, files: asked.append(list(files)) or {"a.py": (1, 0, False)})
        sess.verification.update(dirty_files=["a.py"], change_revision=5)
        for _ in range(3):
            assert w._task_panel_files(sess) == [("a.py", 1, 0, False)]
        sess.verification["change_revision"] = 6
        w._task_panel_files(sess)
        assert asked == [["a.py"], ["a.py"]]


class TestBackgroundPage:
    def test_counts(self, panel):
        seen = []
        panel.running_count_changed.connect(seen.append)
        register()
        register(Proc(0), command="done")

        class Unknown(Proc):
            def poll(self):
                raise OSError("?")
        register(Unknown(), command="lost")
        panel.refresh()
        panel.refresh()
        assert panel.page.drawn["bgPage"]["counts"] == "3 个任务    1 运行中    1 已退出    1 状态未知"
        assert seen == [1], "数变了才说"

    def test_nothing_to_show(self, panel):
        panel.refresh()
        assert panel.page.drawn["bgPage"]["note"] == "还没有后台任务。灵犀在后台跑的命令、派出去的子 Agent，都会列在这里。"
        panel._got_bgScope(True)
        assert panel.page.drawn["bgPage"]["note"] == "当前会话没有后台任务，可切换到“全部会话”查看其他来源。"
        assert detail(panel)["title"] == "选择任务以查看输出"

    def test_newest_on_top_and_what_a_row_says(self, panel):
        old = register(command="first\n  line")
        register(Proc(3), command="<b>second</b>")
        with bg._LOCK:
            bg._tasks[old].started_at -= 60
        panel.refresh()
        top, below = panel.page.drawn["bgPage"]["rows"]
        assert (top["command"], top["status"], top["elapsed"]) == ("<b>second</b>", "主进程异常退出", "0 s")
        assert below["command"] == "first line", "命令压成一行"
        assert "退出码：3" in top["tip"] and "退出码：—" in below["tip"] and "项目：frozen-project" in below["tip"]
        panel._got_bgPick(top["key"])
        assert panel.page.drawn["bgPage"]["current"] == top["key"] == detail(panel)["key"]

    def test_the_info_box(self, panel):
        sess = session.get_active()
        sess.current_session_id, sess.active_run_id = "S1", None
        bg_id = register(command="npm run dev")
        panel.refresh()
        panel._got_bgPick(panel.page.drawn["bgPage"]["rows"][0]["key"])
        assert not detail(panel)["expanded"] and detail(panel)["command"] == "npm run dev"
        panel._got_bgInfo(True)
        snap = bg.get_snapshot(bg_id)
        assert detail(panel)["expanded"] and detail(panel)["info"] == (
            "命令：npm run dev\n来源：会话 · S1（会话 id：S1）\n项目：frozen-project\n工作目录：frozen-cwd\n"
            f"开始：{snap['started_iso']}   后台 id：{bg_id}\n运行 id：未记录   任务 id：未建立")

    def test_a_long_receipt_is_cut(self, panel):
        bg_id = register()
        panel.refresh()
        panel._got_bgPick(panel.page.drawn["bgPage"]["rows"][0]["key"])
        whole = "尚未确认主进程退出，可刷新或重试。 " + "拒绝访问" * 60
        panel._stop_finished(bg_id, {"found": True, "confirmed": False, "stop_error": "拒绝访问" * 60})
        assert detail(panel)["feedback"] == whole[:160] + "…（悬停查看完整回执）" and detail(panel)["receipt"] == whole
        panel._stop_finished(bg_id, {"found": False})
        assert detail(panel)["feedback"] == "任务记录已不在管理器中，无法核对停止结果。"

    def test_choosing_another_forgets_where_the_last_one_was_scrolled(self, panel):
        """换一条：不带着上一条滚到哪了（跟随就在最底下，不跟随就从头看，由网页定）。"""
        register(command="a")
        register(command="b")
        panel.refresh()
        b, a = panel.page.drawn["bgPage"]["rows"]
        panel._got_bgPick(a["key"])
        panel.page.scrolled["bgOutput"] = 300
        panel._got_bgPick(a["key"])
        assert panel.page.scrolled == {"bgOutput": 300}, "还是同一条：不动"
        panel._got_bgPick(b["key"])
        assert panel.page.scrolled == {}


class TestShell:
    def _head(self, w):
        v = told(w, "fileShell")[0]
        return v["path"], v["hint"], v["body"]

    def test_path_and_note_belong_to_files_only(self, w):
        w.resize(1800, 800)
        fp = w.file_panel
        fp.open_file("src\\a.py", [(1, "ctx", "x")], hint="新文件")
        assert self._head(w) == ("src/a.py", "新文件", "diff")
        fp.open_file("b.py", [])
        assert self._head(w) == ("b.py", fp.DEFAULT_HINT, "diff")
        w._open_background_panel()
        assert self._head(w) == ("", "", "background") and fp.is_tab_current("lingxi:background")
        fp.close_file("lingxi:background")
        assert fp.paths() == ["src\\a.py", "b.py"] and self._head(w)[0] and fp.isVisible()

    def test_f12_opens_and_closes_the_debug_tab(self, w):
        w.resize(1800, 800)
        post(w, t="debug")
        assert w.file_panel.is_tab_current("lingxi:debug") and w._debug_inspector.isVisible()
        w.file_panel.open_file("a.py", [])
        post(w, t="debug")
        assert w.file_panel.is_tab_current("lingxi:debug"), "在看别的：先切过来"
        post(w, t="debug")
        assert w.file_panel.paths() == ["a.py"]
