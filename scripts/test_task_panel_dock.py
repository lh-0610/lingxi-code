"""右侧任务面板的停靠布局：默认打开并记住开关，窗口窄时变浮层，来了新计划临时打开。

真窗口、假外壳，不起 Electron，偏好落在 isolated_memory 里。各多宽、谁让位在 test_panel_window_rules.py。
"""
import pytest

from src import session, tools
from src.prefs import _load_ui_prefs
from test_file_panel import git_project  # noqa: F401 - 夹具
from test_panel_window_rules import drag, told, w  # noqa: F401 - 夹具
from test_shell_view import post, ui, window  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811

PLAN = "[x] 读懂登录\n[~] 修复\n[ ] 补测试"


def pressed(w):
    """顶栏那个开关按下着没有。"""
    return next(b for b in told(w, "header")[1] if b["key"] == "task_panel")["on"]


def test_open_by_default_and_shows_an_empty_state(w):
    assert w.plan_panel.isVisible() and w._task_panel_docked, "宽窗口默认打开、停靠在右边"
    assert pressed(w)
    w._render_plan_panel()
    assert w.web_panels._shown["taskPanel"][2] is None, "没有任务也在，网页画空状态说明"


def test_toggle_is_remembered(w):
    w._toggle_task_panel()
    assert not w.plan_panel.isVisible() and not pressed(w)
    assert _load_ui_prefs().get("task_panel_collapsed") is True
    w._toggle_task_panel()
    assert w.plan_panel.isVisible() and pressed(w)
    assert _load_ui_prefs().get("task_panel_collapsed") is False


def test_narrow_window_opens_it_as_an_overlay(w):
    w.resize(1000, 800)
    panel = w.plan_panel
    assert not w._task_panel_docked and not panel.isVisible(), "放不下：默认收起，不挤对话区"
    chat_width = w.chat_area.width()

    w._toggle_task_panel()
    assert panel.isVisible() and pressed(w)
    assert panel.x() + panel.width() == 1000, "浮层贴在窗口最右边"
    assert panel.y() == w._header_bar.height() and panel.y() + panel.height() == 800, \
        "从顶栏下面开始到窗口底：顶栏上开关面板的按钮不能被盖住"
    assert w.chat_area.width() == chat_width, "浮层盖在对话区上，不改变对话区宽度"
    assert _load_ui_prefs().get("task_panel_collapsed") is None, "浮层只是这一次打开，不改偏好"

    post(w, t="escape")
    assert not panel.isVisible(), "Esc 收起浮层"

    w.resize(1440, 900)
    assert w._task_panel_docked and panel.isVisible(), "放得下了：回到停靠，按偏好显示"


def test_drag_left_edge_to_resize_with_a_limit(w):
    panel, start = w.plan_panel, w.plan_panel.width()
    drag(w, "task", 100)
    assert panel.width() == start + 100, "往左拖变宽"
    assert _load_ui_prefs().get("task_panel_width") == panel.width(), "宽度记住"
    drag(w, "task", 3000)
    assert panel.width() <= panel.MAX_WIDTH
    assert w.width() - w.sidebar.width() - panel.width() >= w._TASK_PANEL_MIN_CHAT, \
        "停靠时不能把对话栏挤到放不下顶栏"


# ── 点步骤定位、改动的文件 ──────────────────────────────────

def test_clicking_a_plan_step_reports_its_number(w, monkeypatch):
    tools.update_plan.func(PLAN)
    got = []
    monkeypatch.setattr(w.chat_area, "scroll_to_step", lambda n, t: got.append((n, t)) or True)
    steps = told(w, "taskPanel")[1]["steps"]
    assert len(steps) == 3
    post(w, t="taskStep", key=steps[1]["key"])
    assert got == [(2, "修复")]


def test_step_without_a_segment_explains_why(w):
    tools.update_plan.func(PLAN)
    w.wire.said.clear()
    w._on_task_panel_step_clicked(3, "补测试")
    w._on_task_panel_step_clicked(1, "读懂登录")
    toasts = w.wire.told("toast")
    assert toasts[0] == "第 3 步还没开始"
    assert "没有这一步的分段" in toasts[1], "做过的步骤在这次对话里没有分段时如实说"


def test_changed_files_list_counts_and_opens_the_diff(w, git_project):
    (git_project / "app.py").write_text("a = 2\nb = 3\n", encoding="utf-8")
    (git_project / "new.py").write_text("x = 1\n", encoding="utf-8")
    sess = session.get_active()
    sess.project = str(git_project)
    sess.verification["dirty_files"] = ["app.py", "new.py"]
    sess.verification["change_revision"] = 7

    assert w._task_panel_files(sess) == [("app.py", 2, 1, False), ("new.py", 1, 0, True)]
    w._render_plan_panel()
    rows, total, _more = told(w, "taskFiles")
    assert total == 2 and [r["path"] for r in rows] == ["app.py", "new.py"], "没列计划、直接改了文件也看得到"

    post(w, t="taskFile", key=rows[0]["key"])
    assert w.file_panel.isVisible(), "点改动的文件：在停靠的文件面板里打开，不再弹模态窗口"
    assert w.file_panel.paths() == ["app.py"]
    assert sess.verification.get("diff_reviewed") is not True, "看一眼不替模型记已审阅"


def test_long_changed_file_lists_fold(w, monkeypatch):
    from src.control.task_view import FILES_MAX
    monkeypatch.setattr(w.plan_panel, "files_provider", lambda _s: [(f"src/f{i}.py", 1, 0, False) for i in range(11)])
    w.plan_panel.render_session(session.get_active())

    def listed():
        rows, total, more = told(w, "taskFiles")
        assert total == 11
        return len(rows), more
    assert listed() == (FILES_MAX, "展开全部（还有 3 个）")
    post(w, t="taskMore", what="files")
    assert listed() == (11, "收起")
    w.plan_panel._refresh()                     # 之后每 2 秒的刷新不能把它收回去
    assert listed() == (11, "收起")
    post(w, t="taskMore", what="files")
    assert listed() == (FILES_MAX, "展开全部（还有 3 个）")


# ── 新计划临时打开面板（不改用户的开关）──────────────────────

@pytest.fixture()
def closed(w):
    """用户手动收起了面板：偏好记住 collapsed=True。"""
    session.get_active().current_plan = []
    w._render_plan_panel()
    w._toggle_task_panel()
    assert not w.plan_panel.isVisible()
    assert _load_ui_prefs().get("task_panel_collapsed") is True
    yield w
    assert _load_ui_prefs().get("task_panel_collapsed") is True, "临时打开、再关掉，都不改我记住的开关"


def test_new_plan_reopens_the_collapsed_panel_without_touching_the_pref(closed):
    tools.update_plan.func(PLAN)
    assert closed.plan_panel.isVisible() and closed._task_panel_docked, "出了新计划：面板临时打开"
    assert pressed(closed), "顶栏按钮跟着显示打开态"


def test_manual_close_sticks_until_the_next_new_plan(closed):
    tools.update_plan.func(PLAN)
    assert closed.plan_panel.isVisible()
    closed._toggle_task_panel()                 # 临时打开的那次被我关掉
    assert not closed.plan_panel.isVisible() and not pressed(closed)

    for step in (2, 3):                         # 同一份计划继续推进：勾掉一步 / 换到下一步不再弹
        tools.set_step_status.func(step, "完成")
        assert not closed.plan_panel.isVisible()

    # 下一份新计划（步骤标题变了）才重新出现
    tools.update_plan.func("[~] 加一步验证\n[ ] 补文档", explanation="需求追加了一项")
    assert closed.plan_panel.isVisible()


def test_narrow_window_does_not_auto_open_as_an_overlay(closed):
    closed.resize(1000, 800)
    assert not closed._task_panel_docked, "窗口太窄：面板只能以浮层打开"
    tools.update_plan.func("[~] 读懂登录\n[ ] 修复")
    assert not closed.plan_panel.isVisible(), "浮层会盖住对话，不自动弹"
    assert not closed._task_panel_overlay_open and not pressed(closed)


def test_other_rerenders_do_not_reopen_a_collapsed_panel(closed):
    """切会话 / 换主题这类重渲染只是对齐快照，不是"收到新计划"，不能自己冒出来。"""
    session.get_active().current_plan = [{"text": "别处的计划", "status": "in_progress"}]
    closed._render_plan_panel()
    closed._apply_theme()
    assert not closed.plan_panel.isVisible()
