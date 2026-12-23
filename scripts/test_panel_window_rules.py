"""右侧三块（任务面板、文件面板的外壳、后台任务页）现在的行为，在真窗口上看（2026-12-24，搬进 src/control/ 之前先写下来）。

已经有测试守着的不重复：开关和浮层见 test_task_panel_dock.py，标签页、浏览器、放大见 test_file_panel.py，停命令见
test_background_panel.py，任务面板的状态行见 test_b05_review_fixes.py。
"""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QWidget

from src import background as bg
from src import session, verification
from src import tools as _tools
from src.ui.prefs import _load_ui_prefs
from test_background_panel import Proc, manager_env, panel, register, select  # noqa: F401 - 夹具
from test_task_panel_dock import _pump, qapp, ui  # noqa: F401 - 夹具

CLICK = Qt.LeftButton


def drag(widget, dx, app, *, drop=True):
    """按住左边缘往左拖 dx 像素。"""
    QTest.mousePress(widget, CLICK, pos=QPoint(2, 300))
    QTest.mouseMove(widget, QPoint(2 - dx, 300))
    if drop:
        QTest.mouseRelease(widget, CLICK, pos=QPoint(2 - dx, 300))
    _pump(app)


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
    def test_who_gets_the_room(self, ui, qapp, width, side, task, file, want):  # noqa: F811
        ui._task_panel_open = task
        if not side:
            ui._toggle_sidebar()
        ui.resize(width, 700)
        QTest.qWait(150)
        if file:
            ui._on_task_panel_file_clicked("a.py")
            QTest.qWait(60)
        if file == "collapsed":
            ui.file_panel.collapse()
            QTest.qWait(60)
        assert (ui._task_panel_docked, ui.plan_panel.isVisible(), ui.file_panel.isVisible(), ui.file_panel.width(),
                ui._task_panel_max_width(), ui._file_panel_max_width()) == want
        if ui.file_panel.isVisible() or ui._task_panel_docked:
            assert ui.chat_area.width() >= 592

    @pytest.mark.parametrize("window,width", [(600, 300), (700, 320), (800, 360)])
    def test_the_overlay_never_covers_the_whole_chat(self, ui, qapp, window, width):  # noqa: F811
        ui.resize(window, 700)
        QTest.qWait(60)
        ui._toggle_task_panel()
        _pump(qapp)
        host = ui.plan_panel.parentWidget()
        assert (ui.plan_panel.width(), ui.plan_panel.geometry().right()) == (width, host.width() - 1)

    def test_a_file_opened_from_the_overlay_puts_it_away(self, ui, qapp):  # noqa: F811
        ui.resize(1200, 700)
        QTest.qWait(60)
        ui._toggle_task_panel()
        assert ui.plan_panel.isVisible()
        ui._on_task_panel_file_clicked("a.py")
        _pump(qapp)
        assert ui.file_panel.isVisible() and not ui.plan_panel.isVisible()

    def test_a_file_that_does_not_fit_says_so(self, ui, qapp, monkeypatch):  # noqa: F811
        said = []
        monkeypatch.setattr(ui, "_show_toast", lambda text, *a: said.append(text))
        ui.resize(900, 700)
        QTest.qWait(60)
        ui._on_task_panel_file_clicked("a.py")
        assert said == ["窗口太窄，文件面板暂时放不下；拉宽窗口就能看到"] and not ui.file_panel.isVisible()

    def test_jumping_to_a_step_puts_the_overlay_away(self, ui, qapp, monkeypatch):  # noqa: F811
        ui.resize(900, 700)
        QTest.qWait(60)
        ui._toggle_task_panel()
        monkeypatch.setattr(ui.chat_area, "scroll_to_step", lambda n, title: n == 1)
        monkeypatch.setattr(ui, "_show_toast", lambda *a: None)
        ui._on_task_panel_step_clicked(2, "没有这一步")
        assert ui.plan_panel.isVisible(), "没跳成就留着"
        ui._on_task_panel_step_clicked(1, "读懂")
        assert not ui.plan_panel.isVisible() and not ui._task_panel_overlay_open


class TestDragging:
    def test_the_file_panel_stops_at_its_limits_and_remembers(self, ui, qapp):  # noqa: F811
        ui.resize(1800, 800)
        ui._on_task_panel_file_clicked("a.py")
        QTest.qWait(60)
        panel = ui.file_panel  # noqa: F811
        drag(panel, 50, qapp)
        assert (panel.width(), _load_ui_prefs()["file_panel_width"], ui._file_panel_wanted_width) == (510, 510, 510)
        drag(panel, 3000, qapp)
        assert panel.width() == 588, "对话区还要留 592"
        drag(panel, -3000, qapp)
        assert panel.width() == panel.MIN_WIDTH

    def test_nothing_moves_the_edge_while_it_is_held(self, ui, qapp):  # noqa: F811
        """拖到一半别处又重算了一遍摆放：不能把宽度改回去，和手抢。"""
        ui.resize(1800, 800)
        ui._on_task_panel_file_clicked("a.py")
        QTest.qWait(60)
        drag(ui.file_panel, 60, qapp, drop=False)
        assert ui.file_panel.is_dragging()
        ui._refresh_responsive_layout()
        assert ui.file_panel.width() == 520 and _load_ui_prefs().get("file_panel_width") is None, "松手才记"
        QTest.mouseRelease(ui.file_panel, CLICK, pos=QPoint(2, 300))
        assert not ui.file_panel.is_dragging()

    def test_only_the_edge_drags(self, ui, qapp):  # noqa: F811
        start = ui.plan_panel.width()
        QTest.mousePress(ui.plan_panel, CLICK, pos=QPoint(8, 300))
        QTest.mouseMove(ui.plan_panel, QPoint(-60, 300))
        QTest.mouseRelease(ui.plan_panel, CLICK, pos=QPoint(-60, 300))
        assert ui.plan_panel.width() == start

    def test_the_overlay_can_be_wider_than_when_docked(self, ui, qapp):  # noqa: F811
        ui.resize(1000, 800)
        QTest.qWait(60)
        ui._toggle_task_panel()
        _pump(qapp)
        drag(ui.plan_panel, 100, qapp)
        QTest.qWait(60)
        assert ui.plan_panel.width() == 460 and _load_ui_prefs()["task_panel_width"] == 460
        assert ui.plan_panel.geometry().right() == ui.plan_panel.parentWidget().width() - 1, "还是贴着右边"


def rows_of(panel, name):  # noqa: F811
    """面板里这种行的全部文字，逐行。"""
    out = []
    for row in panel.findChildren(QWidget, name):
        out.append([label.text() for label in row.findChildren(QLabel)])
    return out


@pytest.fixture
def task(ui, qapp):  # noqa: F811
    """有计划、有要求的任务面板。"""
    from langchain_core.messages import HumanMessage

    from src import task_state
    sess = session.get_active()
    msg = HumanMessage(content="修好 <b>登录</b>")
    task_state.tag_user_message(msg)
    sess.chat_history.append(msg)
    task_state.sync_user_requests(sess)
    _tools.update_plan.func("[x] 读懂 <i>登录</i>\n[~] 修复\n[ ] 补测试")
    ui._render_plan_panel()
    _pump(qapp)
    return ui.plan_panel, sess


class TestTaskPanel:
    def test_progress_steps_and_requests(self, task):  # noqa: F811
        p, sess = task
        mid = sess.current_task["request_message_ids"][0]
        assert (p.plan_count.text(), p.plan_progress.value(), p.plan_progress.isVisible()) == ("1/3 完成", 33, True)
        assert rows_of(p, "planRow") == [["读懂 <i>登录</i>"], ["修复"], ["补测试"]], "步骤按纯文字画"
        assert p.requests_label.text() == f"<b>原始要求</b>（<span style='color:{p._t('mv_muted')};'>{mid[:10]}</span>）：修好 &lt;b&gt;登录&lt;/b&gt;"
        assert "暂无固定限制（点击上方编辑添加）" in p.constraints_label.text()
        tips = [r.toolTip() for r in p.findChildren(QWidget, "planRow")]
        assert tips == ["在对话里找到这一步", "在对话里找到这一步", "这一步还没开始"]

    def test_a_task_without_steps(self, task):
        p, sess = task
        sess.current_plan = []
        p.render_session(sess)
        assert (p.plan_count.text(), p.plan_progress.isVisible(), p.sec2_frame.isVisible()) == ("准备中", False, False)

    def test_limits_are_listed_as_written(self, task):
        p, sess = task
        sess.current_task["pinned_constraints"] = ["- 兼容 <Windows>", "* 不联网"]
        p.render_session(sess)
        assert p.constraints_label.text() == "<b>固定限制</b>（严格遵守）：<br>• - 兼容 &lt;Windows&gt;<br>• * 不联网"

    def test_why_the_plan_changed(self, task):
        p, sess = task
        sess.current_task.update(last_plan_change_reason="", last_plan_change_summary="")
        p.render_session(sess)
        assert not p.plan_change_note.isVisible()
        sess.current_task.update(last_plan_change_reason="<需求变了>", last_plan_change_summary="加了 1 步")
        p.render_session(sess)
        assert p.plan_change_note.text() == "<b>变化</b>：加了 1 步；<b>原因</b>：&lt;需求变了&gt;"
        sess.current_task["last_plan_change_summary"] = ""
        p.render_session(sess)
        assert p.plan_change_note.text() == "<b>原因</b>：&lt;需求变了&gt;"

    def test_the_switch_banner_belongs_to_the_task_on_screen(self, task):
        p, sess = task
        sess.last_task_switch = {"new_task_id": sess.current_task["id"], "reason": ""}
        p.render_session(sess)
        assert p.banner_text.text() == "已开始新任务（原因：未说明）" and p.switch_banner.isVisible()
        sess.last_task_switch["new_task_id"] = "task-other"
        p.render_session(sess)
        assert not p.switch_banner.isVisible()

    def test_where_a_request_came_from(self, task):
        p, sess = task
        sess.current_task["request_message_ids"].append("msg-gone")
        p.render_session(sess)
        assert "补充要求" in p.requests_label.text() and "；原文已不在历史中" in p.requests_label.text()

    @pytest.mark.parametrize("status,text", [
        ({"gaps": [f"第 {i} 条\n" + "很长" * 60 for i in range(6)]}, "待完成的验证（6 项）："),
        ({"state": "failed", "failed": 2}, "最近的检查有 2 项未通过"),
        ({"state": "checked", "passed": 3}, "已执行的检查通过（3 项）</span>"),
        ({"inconclusive": 1}, "已尝试 1 项检查，但没有得到通过结论（未执行、已取消或结果未知）"),
        ({"stale": 2}, "跑过的 2 项检查都在之后的代码改动之前，已过期，需要重新跑"),
        ({}, "尚未执行检查，没有验证证据"),
    ])
    def test_verification_status(self, task, monkeypatch, status, text):
        from src import task_state
        p, sess = task
        monkeypatch.setattr(task_state, "verification_status", lambda _s: {
            "gaps": [], "state": "none", "failed": 0, "passed": 0, "inconclusive": 0, "stale": 0, **status})
        p.render_session(sess)
        shown = p.verification_status_label.text()
        assert text in shown
        if status.get("gaps"):
            assert shown.count("•") == 4 and "（另有 2 项）" in shown and "…" in shown, "只列四条、每条一行"

    def test_evidence_lists_what_runs_now_first(self, task):
        p, sess = task
        sess.current_session_id = "S1"
        for path, status in (("a.py", "passed"), ("b.py", "failed")):
            verification.record_evidence(sess.verification, kind="check", checker="ruff", path=path, status=status,
                                         exit_code=0, argv=["ruff", path], cwd="C:/p")
        register(command="npm run <dev>")
        p.render_session(sess)
        html = p.evidence_label.text()
        assert "npm run &lt;dev&gt;" in html and "运行中 0 分 00 秒" in html
        assert html.index("npm run") < html.index("b.py") < html.index("a.py"), "在跑的在最上面，其余新的在上"
        sess.current_session_id = "S2"
        p._refresh_evidence()
        assert "npm run" not in p.evidence_label.text(), "别的会话的命令不列"

    def test_changed_files_say_how_much(self, task):
        p, _sess = task
        p.files_provider = lambda _s: [("src/a.py", 3, 1, False), ("new.py", 9, 0, True), ("bin.dat", None, None, False)]
        p._refresh_evidence()
        ok, bad, muted = p._t("mv_ok"), p._t("mv_bad"), p._t("mv_muted")
        assert rows_of(p, "fileRow") == [
            ["src/a.py", f"<span style='color:{ok};'>+3</span>&nbsp;<span style='color:{bad};'>−1</span>"],
            ["new.py", f"<span style='color:{muted};'>新文件</span>&nbsp;<span style='color:{ok};'>+9</span>"], ["bin.dat", ""]]
        assert p.files_count.text() == "3 个"
        p.files_provider = lambda _s: 1 / 0
        p._refresh_evidence()
        assert not p.files_frame.isVisible(), "查不出来就不列，不连累别的"

    def test_the_ring_turns_only_while_it_runs(self, task):
        p, sess = task
        assert not p._plan_spinner_timer.isActive()
        sess.is_generating = True
        p._refresh_evidence()
        assert p._plan_spinner_timer.isActive()
        p.set_collapsed(True)
        assert not p._plan_spinner_timer.isActive() and not p._evidence_timer.isActive(), "看不见就都停"
        p.set_collapsed(False)
        assert p._plan_spinner_timer.isActive() and p._evidence_timer.isActive()
        sess.is_generating = False
        p._refresh_evidence()
        assert not p._plan_spinner_timer.isActive()

    def test_line_counts_are_asked_once_per_change(self, ui, task, monkeypatch):  # noqa: F811
        from src import tools_git
        _p, sess = task
        asked = []
        monkeypatch.setattr(tools_git, "diff_numstat", lambda work, files: asked.append(list(files)) or {"a.py": (1, 0, False)})
        sess.verification.update(dirty_files=["a.py"], change_revision=5)
        for _ in range(3):
            assert ui._task_panel_files(sess) == [("a.py", 1, 0, False)]
        sess.verification["change_revision"] = 6
        ui._task_panel_files(sess)
        assert asked == [["a.py"], ["a.py"]]


class TestBackgroundPage:
    def test_counts(self, panel):  # noqa: F811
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
        assert panel.count_label.text() == "3 个任务    1 运行中    1 已退出    1 状态未知"
        assert seen == [1], "数变了才说"

    def test_nothing_to_show(self, panel):  # noqa: F811
        panel.refresh()
        assert panel.list_note.text() == "还没有后台任务。让灵犀在后台运行命令后，即可在这里查看。"
        panel.scope_combo.setCurrentIndex(1)
        assert panel.list_note.text() == "当前会话没有后台任务，可切换到“全部会话”查看其他来源。"
        assert panel.detail_title.text() == "选择任务以查看输出"

    def test_newest_on_top_and_what_a_row_says(self, panel):  # noqa: F811
        old, new = register(command="first\n  line"), register(Proc(3), command="<b>second</b>")
        with bg._LOCK:
            bg._tasks[old].started_at -= 60
        panel.refresh()
        rows = [[panel.tree.topLevelItem(i).text(c) for c in range(5)] for i in range(2)]
        assert [r[0] for r in rows] == ["<b>second</b>", "first line"]
        assert rows[0][1:] == ["主进程异常退出", rows[0][2], "0 s", "3"] and rows[1][4] == "—"
        assert rows[1][2].endswith(" / frozen-project")
        select(panel, new)
        assert panel.tree.topLevelItem(0).isSelected()

    def test_the_info_box(self, panel):  # noqa: F811
        sess = session.get_active()
        sess.current_session_id, sess.active_run_id = "S1", None
        bg_id = register(command="npm run dev")
        select(panel, bg_id)
        assert not panel.metadata.isVisible() and panel.command_view.toPlainText() == "npm run dev"
        panel.info_btn.click()
        assert panel.metadata.isVisible() and panel.info_btn.text() == "收起信息"
        snap = bg.get_snapshot(bg_id)
        assert panel.metadata.toPlainText() == (
            "命令：npm run dev\n来源：会话 · S1（会话 id：S1）\n项目：frozen-project\n工作目录：frozen-cwd\n"
            f"开始：{snap['started_iso']}   后台 id：{bg_id}\n运行 id：未记录   任务 id：未建立")

    def test_a_long_receipt_is_cut(self, panel):  # noqa: F811
        bg_id = register()
        select(panel, bg_id)
        panel._stop_finished(bg_id, {"found": True, "confirmed": False, "stop_error": "拒绝访问" * 60})
        assert panel.stop_note.text() == ("尚未确认主进程退出，可刷新或重试。 " + "拒绝访问" * 60)[:160] + "…（悬停查看完整回执）"
        panel._stop_finished(bg_id, {"found": False})
        assert panel.stop_note.text() == "任务记录已不在管理器中，无法核对停止结果。"

    def test_choosing_another_starts_at_the_end_or_the_top(self, panel, qapp):  # noqa: F811
        a, b = register(command="a"), register(command="b")
        with bg._LOCK:
            for i in (a, b):
                bg._append_output_locked(bg._tasks[i], "\n".join(f"{i} {n}" for n in range(200)))
        select(panel, a)
        qapp.processEvents()
        bar = panel.output.verticalScrollBar()
        assert bar.value() == bar.maximum()
        panel.follow_box.setChecked(False)
        select(panel, b)
        assert bar.value() == 0, "不跟随：换一个从头看"


class TestShell:
    def test_path_and_note_belong_to_files_only(self, ui, qapp):  # noqa: F811
        ui.resize(1800, 800)
        fp = ui.file_panel
        fp.open_file("src\\a.py", [(1, "ctx", "x")], hint="新文件")
        _pump(qapp)
        assert fp.file_header.isVisible() and fp.path_label.text() == "src/a.py" and fp.hint_label.text() == "新文件"
        fp.open_file("b.py", [])
        assert fp.hint_label.text() == fp.DEFAULT_HINT
        ui._open_background_panel()
        _pump(qapp)
        assert not fp.file_header.isVisible() and fp.is_tab_current("lingxi:background")
        fp.close_file("lingxi:background")
        _pump(qapp)
        assert fp.paths() == ["src\\a.py", "b.py"] and fp.file_header.isVisible() and fp.isVisible()

    def test_the_running_count_sits_on_the_tab(self, ui, qapp):  # noqa: F811
        register()
        ui._open_background_panel()
        entry = ui.file_panel._widget_tabs["lingxi:background"]
        assert entry["label"].text() == "后台 1"
        ui.file_panel.set_tab_badge("lingxi:background", 0)
        assert entry["label"].text() == "后台"
        assert ui._background_panel is entry["widget"]
        ui.file_panel.close_file("lingxi:background")
        _pump(qapp)
        assert not ui._background_panel.isVisible(), "关标签只是收起来"
        ui._open_background_panel()
        assert ui.file_panel._widget_tabs["lingxi:background"]["widget"] is ui._background_panel

    def test_f12_opens_and_closes_the_debug_tab(self, ui, qapp):  # noqa: F811
        ui.resize(1800, 800)
        QTest.keyClick(ui, Qt.Key_F12)
        _pump(qapp)
        assert ui.file_panel.is_tab_current("lingxi:debug") and ui._debug_inspector.isVisible()
        ui.file_panel.open_file("a.py", [])
        QTest.keyClick(ui, Qt.Key_F12)
        assert ui.file_panel.is_tab_current("lingxi:debug"), "在看别的：先切过来"
        QTest.keyClick(ui, Qt.Key_F12)
        assert ui.file_panel.paths() == ["a.py"]
