"""对话区右边的停靠文件面板：点改动文件开标签页（不弹模态）、关掉后对话区恢复原来的宽度，浏览器标签跟着浏览器走。

真窗口、假外壳，不起 Electron，看的是标签怎么开关、发给网页什么。网页画成什么样在 test_web_files.py / test_web_panels.py，
差异的颜色和语法高亮在 test_syntax_highlight.py，一个网页标签自己的界面在 test_shell_site.py，网页露在哪在 test_shell_site_spot.py，
放大、拖宽在 test_shell_window.py。
"""
import subprocess

import pytest

from src.browser import page
from src.loop import loop as thread
from src.ui import file_panel
from src.ui.file_panel import BROWSER_KEY, browser_key, is_browser_key
from test_shell_site_spot import browsing, report  # noqa: F401 - 夹具
from test_shell_view import post, spin, ui, window  # noqa: F401 - 夹具
from test_shell_window import kept  # noqa: F401 - 夹具

# 用例参数与导入同名是 pytest 夹具的正常写法
# ruff: noqa: F811


@pytest.fixture()
def wide(ui, kept):
    """窗口够宽，三栏都放得下；偏好不落盘。"""
    ui.resize(1440, 900)
    yield ui
    ui.file_panel.close_all()


def shell(w) -> dict:
    """网页上文件面板的外壳现在画着什么。"""
    thread.spin_once()
    w.chat_area._flush()
    return w.wire.ops("fileShell")[-1][1]


def names(w):
    return [t["text"] for t in shell(w)["tabs"]]


def press_tab(w, text, event="pickTab"):
    """在网页上点一个标签（event="closeTab"：点它的 ×）。"""
    post(w, t=event, key=next(t["key"] for t in shell(w)["tabs"] if t["text"] == text))


def text_of(w, path):
    """这个标签里最后一次发给网页的正文。"""
    w.chat_area._flush()
    key = w.file_panel._panes[path].key
    return "".join(run["text"] for run in [op for op in w.wire.ops("diff") if op[1] == key][-1][2]["runs"])


def globe(w) -> bool:
    """顶栏地球按钮按下着没有。"""
    thread.spin_once()
    w.chat_area._flush()
    return next(b for b in w.wire.ops("header")[-1][2] if b["key"] == "browser")["on"]


@pytest.fixture()
def git_project(tmp_path):
    import shutil
    import subprocess
    if not shutil.which("git"):
        pytest.skip("git 未安装")
    repo = tmp_path / "proj"
    repo.mkdir()
    for args in (["init"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, stdin=subprocess.DEVNULL)
    (repo / "app.py").write_text("a = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True, stdin=subprocess.DEVNULL)
    return repo


# ── tools_git：逐行差异 ──────────────────────────────────────

def test_diff_lines_carry_new_file_line_numbers(git_project):
    from src.tools_git import file_diff_lines
    (git_project / "app.py").write_text("a = 2\nb = 3\n", encoding="utf-8")
    rows = file_diff_lines(str(git_project), "app.py")
    kinds = [kind for _no, kind, _text in rows]
    assert "add" in kinds and "del" in kinds
    adds = [(no, text) for no, kind, text in rows if kind == "add"]
    assert adds == [(1, "+a = 2"), (2, "+b = 3")], "新增行带新文件一侧的行号"
    dels = [text for _no, kind, text in rows if kind == "del"]
    assert dels == ["-a = 1"], "删除行没有新行号"


def test_untracked_file_body_is_numbered_additions(git_project):
    from src.tools_git import file_diff_lines
    (git_project / "new.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    rows = file_diff_lines(str(git_project), "new.py")
    assert rows[0][1] == "note" and "新文件" in rows[0][2]
    assert [(no, kind, text) for no, kind, text in rows[1:]] == [
        (1, "add", "x = 1"), (2, "add", "y = 2")], "新文件正文按新增行逐行编号"


def test_clean_file_shows_current_content_instead_of_one_line(git_project):
    """和上次提交没有差异：说明一行加当前全文，逐行编号、按普通上下文行。

    点回复里的文件多半是这种情况——只写一句没有差异等于什么都没看到。
    """
    from src.tools_git import file_diff_lines
    rows = file_diff_lines(str(git_project), "app.py")
    assert rows[0][1] == "note" and "没有差异" in rows[0][2]
    assert [(no, kind, text) for no, kind, text in rows[1:]] == [
        (1, "ctx", "a = 1")], "没有差异时也给出当前全文，按普通上下文行逐行编号"


def _commit_file(repo, name, data: bytes):
    import subprocess
    (repo / name).write_bytes(data)
    for args in (["add", name], ["commit", "-qm", name]):
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True,
                       stdin=subprocess.DEVNULL)


def test_clean_long_file_is_not_cut_at_the_diff_limit(git_project):
    """大文件（比如 chat_window.py）全文不能按差异的 20000 字截：回复里 `xxx.py:835` 要滚得到。"""
    from src.tools_git import file_diff_lines
    _commit_file(git_project, "big.py", "".join(f"x_{i} = {i}\n" for i in range(3000)).encode())
    rows = file_diff_lines(str(git_project), "big.py")
    assert (2000, "ctx", "x_1999 = 1999") in rows


def test_clean_huge_file_says_it_was_cut(git_project, monkeypatch):
    from src import tools_git
    monkeypatch.setattr(tools_git, "_FULL_TEXT_MAX_CHARS", 50)
    _commit_file(git_project, "big.py", "".join(f"x_{i} = {i}\n" for i in range(100)).encode())
    rows = tools_git.file_diff_lines(str(git_project), "big.py", max_chars=10)
    assert rows[-1][1] == "note" and "文件太长" in rows[-1][2], "截断了要写明，不能看起来像文件就这么长"


def test_clean_binary_file_is_not_shown_as_text(git_project):
    from src.tools_git import file_diff_lines
    _commit_file(git_project, "logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00binary")
    rows = file_diff_lines(str(git_project), "logo.png")
    assert len(rows) == 1 and rows[0][1] == "note" and "二进制" in rows[0][2]


# ── 标签 ─────────────────────────────────────────────────

def test_same_file_opens_one_tab_and_switches_back(wide):
    panel = wide.file_panel
    panel.open_file("a.py", [(1, "add", "+x")])
    panel.open_file("b.py", [(1, "add", "+y")])
    assert panel.paths() == ["a.py", "b.py"]
    assert panel.current_path() == "b.py"

    panel.open_file("a.py", [(1, "add", "+x2")])
    assert panel.paths() == ["a.py", "b.py"], "同一个文件不再开一个标签"
    assert panel.current_path() == "a.py", "再点就切过去"
    assert "x2" in text_of(wide, "a.py"), "切过去时内容刷成最新"

    panel.open_file("src\\c.py", [])
    panel.open_file("src/c.py", [])
    assert panel.paths().count("src\\c.py") == 1, "反斜杠 / 正斜杠算同一个文件"


def test_closing_the_last_tab_hides_the_panel(wide):
    panel = wide.file_panel
    panel.open_file("a.py", [])
    panel.open_file("b.py", [])
    closed = []
    panel.closed.connect(lambda: closed.append(True))
    press_tab(wide, "b.py", "closeTab")
    assert panel.paths() == ["a.py"], "关掉的是它自己那个标签"
    assert not closed
    press_tab(wide, "a.py", "closeTab")
    assert panel.paths() == [] and not panel.isVisible()
    assert closed == [True], "面板自己收起，通知主窗口重算宽度"


def test_rows_are_numbered(wide):
    wide.file_panel.open_file("a.py", [(1, "ctx", " a = 1"), (2, "add", "+b = 2"), (None, "del", "-c = 3")])
    wide.chat_area._flush()
    runs = wide.wire.ops("diff")[-1][2]["runs"]
    assert [(r["numbers"] + r["text"]) for r in runs] == ["  1 │ \n a = 1\n", "  2 │ \n+b = 2\n", "    │ \n-c = 3\n"], "删除行没有新行号，留空位对齐"


# ── 接在窗口上 ────────────────────────────────────────────

def test_clicking_a_changed_file_docks_the_panel(wide, git_project):
    from src import session
    (git_project / "app.py").write_text("a = 2\nb = 3\n", encoding="utf-8")
    sess = session.get_active()
    sess.project = str(git_project)
    sess.verification["dirty_files"] = ["app.py"]
    sess.verification["change_revision"] = 3
    if not wide.plan_panel.isVisible():
        wide._toggle_task_panel()
    wide._render_plan_panel()
    thread.spin_once()
    wide.chat_area._flush()
    (row,) = wide.wire.ops("taskFiles")[-1][1]

    chat_width = wide.chat_area.width() + wide.plan_panel.width() * wide.plan_panel.isVisible()
    for _ in range(2):                    # 再点一次同一个文件：还是只有一个标签
        post(wide, t="taskFile", key=row["key"])
        panel = wide.file_panel
        assert panel.isVisible() and panel.paths() == ["app.py"]
    assert shell(wide)["path"] == "app.py", "面板顶部显示文件路径"
    assert wide.chat_area.isVisible() and wide.chat_area.width() < chat_width, "面板占的是右边一条，不挡对话"
    assert "+a = 2" in text_of(wide, "app.py")

    panel.close_all()
    assert not panel.isVisible()
    assert wide.chat_area.width() + wide.plan_panel.width() * wide.plan_panel.isVisible() == chat_width, "关掉面板：对话区恢复原来的宽度"


def test_panel_width_is_remembered(wide):
    from src.control import panels
    wide._on_task_panel_file_clicked("whatever.py")
    wide.file_panel.width_changed.emit(520)
    assert panels._load_ui_prefs().get("file_panel_width") == 520
    assert wide._file_panel_wanted_width == 520 == wide.file_panel.width()


def test_narrow_window_hides_the_panel_but_keeps_its_tabs(wide):
    wide._on_task_panel_file_clicked("a.py")
    assert wide.file_panel.isVisible()
    wide.resize(900, 700)
    assert not wide.file_panel.isVisible(), "放不下时先藏起来，不把对话挤没"
    assert wide.file_panel.paths() == ["a.py"], "标签页留着"
    wide.resize(1440, 900)
    assert wide.file_panel.isVisible(), "窗口宽回来：面板回来，文件还在"


def test_task_panel_yields_to_the_file_panel_when_space_is_short(wide):
    """侧栏 + 任务面板 + 文件面板三栏挤不下时，任务面板先让成浮层，对话栏还留得下顶栏；
    关掉文件面板，任务面板自己停靠回来。"""
    from src.control.panels import MIN_CHAT
    wide._task_panel_open = True
    wide.arrange()
    assert wide._task_panel_docked and wide.plan_panel.isVisible()

    wide._on_task_panel_file_clicked("a.py")
    assert wide.file_panel.isVisible()
    assert not wide._task_panel_docked and not wide.plan_panel.isVisible()
    assert wide.width() - wide.sidebar.width() - wide.file_panel.width() >= MIN_CHAT, "对话栏不窄于顶栏最窄一档，按钮不会叠在一起"

    wide.file_panel.close_all()
    assert wide._task_panel_docked and wide.plan_panel.isVisible()


def test_collapse_keeps_file_tabs_and_open_file_restores(wide):
    """收起：标签保留、窗口变宽也不自动弹回；再点文件恢复面板。"""
    fp = wide.file_panel
    fp.open_file("a.py", [(1, "ctx", "x = 1")])
    wide.arrange()
    post(wide, t="collapsePanel")
    assert not fp.isVisible() and fp.paths() == ["a.py"] and fp.is_user_collapsed()
    wide.resize(1700, 900)
    assert not fp.isVisible()
    wide._on_task_panel_file_clicked("b.py")
    assert fp.isVisible(), "显式开文件要能恢复面板"
    assert fp.paths() == ["a.py", "b.py"]


# ── 结果卡的「查看改动」：也是在同一个文件面板里开标签页 ────────────────

def _git(repo, *args):
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, stdin=subprocess.DEVNULL)


def _toasts(w):
    return w.wire.told("toast")


def test_result_card_opens_one_tab_per_changed_file(wide, git_project):
    from src import session
    for name in ("a.py", "b.py"):
        (git_project / name).write_text("a = 2\n", encoding="utf-8")
    _git(git_project, "add", ".")
    _git(git_project, "commit", "-qm", "init")
    (git_project / "a.py").write_text("a = 3\n", encoding="utf-8")
    (git_project / "b.py").write_text("b = 2\n", encoding="utf-8")
    session.get_active().project = str(git_project)

    wide._on_result_view_diff({"work_dir": str(git_project), "project": str(git_project),
                               "files": ["a.py", "b.py", "a.py", "src\\c.py"]})
    panel = wide.file_panel
    assert panel.isVisible(), "结果卡的查看改动走右侧停靠面板，不弹模态窗口"
    assert panel.paths() == ["a.py", "b.py", "src\\c.py"], "一个文件一个标签页，重复路径只开一个"
    assert "a = 3" in text_of(wide, "a.py"), "差异按这个文件的当前状态取"
    assert _toasts(wide) == [], "没超过上限就不用提示"


def test_result_card_opens_at_most_eight_tabs_and_says_how_many_are_left(wide, git_project):
    from src import session
    session.get_active().project = str(git_project)
    files = [f"f{i}.py" for i in range(11)]
    for name in files:
        (git_project / name).write_text("x = 1\n", encoding="utf-8")
    wide._on_result_view_diff({"work_dir": str(git_project), "project": str(git_project),
                               "files": files})
    assert wide.file_panel.paths() == files[:8], "最多开 8 个标签页"
    assert _toasts(wide), "超出的文件要提示"
    assert "3" in _toasts(wide)[-1] and "8" in _toasts(wide)[-1], f"要说清还剩几个没开：{_toasts(wide)[-1]}"


def test_result_card_diffs_the_runs_own_work_dir(wide, git_project, tmp_path):
    """worktree 里跑的那一轮：改动在隔离区，主会话的项目目录里根本没有它。"""
    from src import session
    wt = tmp_path / "wt"
    wt.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"]):
        _git(wt, *args)
    (wt / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(wt, "add", ".")
    _git(wt, "commit", "-qm", "init")
    (wt / "app.py").write_text("x = 987654\n", encoding="utf-8")
    session.get_active().project = str(git_project)     # 主会话的工作区里改的是别的文件

    wide._on_result_view_diff({"work_dir": str(wt), "project": str(git_project), "files": ["app.py"]})
    assert "987654" in text_of(wide, "app.py"), "拿主会话的项目目录去 diff，隔离区的改动就看不见了"
    assert "没有差异" not in text_of(wide, "app.py")


def test_result_card_diff_view_is_read_only(wide, git_project):
    """只读查看：不开标签页当"已审阅"，验证状态一个字段都不动。"""
    from src import session
    (git_project / "app.py").write_text("a = 2\n", encoding="utf-8")
    sess = session.get_active()
    sess.project = str(git_project)
    sess.verification["dirty_files"] = ["app.py"]
    before = {k: (list(v) if isinstance(v, list) else v)
              for k, v in sess.verification.items() if k != "change_revision"}

    wide._on_result_view_diff({"work_dir": str(git_project), "project": str(git_project),
                               "files": ["app.py"]})
    assert "app.py" in wide.file_panel.paths(), "先确认真的开了标签页"
    after = {k: (list(v) if isinstance(v, list) else v)
             for k, v in sess.verification.items() if k != "change_revision"}
    assert after == before, "看 diff 不能替模型记「已审阅」"
    assert sess.verification.get("diff_reviewed") is False


# ── 浏览器标签：每个网页一个，跟着外壳报来的走 ─────────────────

def shut(w):
    """说给外壳的：关掉所有网页，几次。"""
    return len([m for m in w.wire.told("site") if m.get("shut")])


def test_browser_tab_lifecycle(browsing):
    """与文件标签并存；切走不关；关标签才关；能重开。"""
    w, fp = browsing, browsing.file_panel
    assert is_browser_key(fp.current_path()) and names(w) == ["第 1 页"]
    fp.open_file("a.py", [(1, "ctx", "x = 1")])
    assert names(w) == ["第 1 页", "a.py"] and page.is_browser_open(), "切走只是隐藏，不关网页"
    press_tab(w, "第 1 页")
    assert fp.current_path() == browser_key(1)
    fp.close_file(BROWSER_KEY)
    assert not page.is_browser_open() and shut(w) == 1, "关标签就真关"
    assert names(w) == ["a.py"] and not fp.has_browser()
    report(w, 5, current=5)
    assert page.is_browser_open() and names(w) == ["a.py", "第 5 页"], "关了还能重开"
    fp.close_all()
    assert not page.is_browser_open() and shut(w) == 2 and not fp.isVisible()


def test_nothing_opens_the_browser_by_itself(ui):
    assert not page.is_browser_open() and not ui.file_panel.has_browser(), "建窗口、开文件面板不该拉起浏览器"
    ui._on_file_link_clicked("https://example.com/article")
    assert not ui.file_panel.has_browser() and [m for m in ui.wire.told("site") if m.get("drive") or m.get("op")] == [], "公网链接不进侧栏浏览器"


def test_opening_a_local_page_for_a_session_trusts_its_origin(ui):
    """灵犀自己起的服务，人点「打开」= 信任这个来源；没说是哪个会话的不算。"""
    from src import session
    sess = session.get_active()
    sess.browser_origin_allowlist.clear()
    ui._open_browser_in_panel("http://localhost:5173/app")
    assert sess.browser_origin_allowlist == set()
    ui._open_browser_in_panel("http://localhost:5173/app", sess)
    assert sess.browser_origin_allowlist == {"http://localhost:5173"}
    assert [m["url"] for m in ui.wire.told("site") if m.get("drive") == "go"] == ["http://localhost:5173/app"] * 2


def test_collapsing_keeps_the_browser_and_the_globe_brings_it_back(browsing):
    """收起 × 只隐藏面板：网页、标签都保留；窗口变宽不自动弹回；地球按钮恢复时还是原来那页，不导航。"""
    w, fp = browsing, browsing.file_panel
    fp.open_file("a.py", [(1, "ctx", "x = 1")])
    post(w, t="collapsePanel")
    assert not fp.isVisible() and page.is_browser_open() and names(w) == ["第 1 页", "a.py"]
    w.resize(1600, 900)
    assert not fp.isVisible(), "用户收起后窗口变宽也不自动弹回"
    w.wire.said.clear()
    w._open_browser_from_header()
    assert fp.isVisible() and fp.current_path() == browser_key(1)
    assert [m for m in w.wire.told("site") if m.get("drive") or m.get("op") or m.get("shut")] == [], "恢复时还是原来那页，不导航"


@pytest.mark.parametrize("how", ["原来的标签", "新标签"])
def test_the_model_opening_a_page_brings_a_collapsed_panel_back(browsing, how):
    """收起后模型又要开网页：不弹回来的话它在看不见的页面上操作，用户也看不见。"""
    w, fp = browsing, browsing.file_panel
    fp.collapse()
    if how == "新标签":
        report(w, 1, 2, current=2)
        assert names(w) == ["第 1 页", "第 2 页"] and fp.current_path() == browser_key(2)
    else:
        page._notifier.model_opening.emit()
        assert names(w) == ["第 1 页"], "还是原来那个标签"
    assert fp.isVisible() and not fp.is_user_collapsed(), "面板弹回来"


def test_each_page_gets_its_own_panel_tab_kept_in_sync(browsing):
    """多标签：每个网页一个面板标签，和文件标签不混着排。模型开了新标签，面板多一个并切过去；用户点回原来的
    面板标签，模型的当前标签跟着变；关一个面板标签只关那一页。"""
    w, fp = browsing, browsing.file_panel
    fp.open_file("a.py", [])
    report(w, 1, 2, current=2)
    assert names(w) == ["第 1 页", "第 2 页", "a.py"], "网页标签挨在一起"
    assert fp.current_path() == browser_key(2), "模型开的新标签：面板切过去"
    press_tab(w, "第 1 页")
    assert page.current_tab_id() == 1, "用户点回原来的网页：模型之后的操作作用于它"
    press_tab(w, "第 2 页", "closeTab")
    assert list(page.get_browser().tabs) == [1] and names(w) == ["第 1 页", "a.py"]


def test_the_model_closing_the_browser_removes_the_tabs(browsing):
    w = browsing
    w.file_panel.open_file("a.py", [])
    report(w, current=None)
    assert not page.is_browser_open() and names(w) == ["a.py"] and not w.file_panel.has_browser()


def test_new_tab_and_expand_buttons_need_a_page(browsing):
    """标签条上的「+」和放大键：有网页标签才有。"""
    w, fp = browsing, browsing.file_panel
    fp.open_file("a.py", [])
    assert shell(w)["web"] is True
    fp.close_file(BROWSER_KEY)
    assert shell(w)["web"] is False, "网页都关了：只看文件时没有"
    w.wire.said.clear()
    post(w, t="newWebTab")
    assert w.wire.told("site") == [], "迟到的一下不算"


def test_globe_button_shows_the_browser_is_open_and_collapses_it(browsing):
    """顶栏地球按钮：浏览器开着（面板显示、当前是网页标签）时按下态，再点收起；
    收起 ×、切到文件标签、模型拉起浏览器都要跟上（用户实测：浏览器开着时地球不亮）。"""
    w, fp = browsing, browsing.file_panel
    assert globe(w), "不是点地球打开的，也要按下"
    w._open_browser_from_header()                 # 再点 = 收起
    assert not fp.isVisible() and not globe(w)
    assert fp.is_user_collapsed(), "和「收起 ×」一样：只藏起来、标签和网页都保留"
    w._open_browser_from_header()
    assert globe(w)
    post(w, t="collapsePanel")
    assert not globe(w), "用收起 × 藏起来，地球也要弹起"
    w._open_browser_from_header()
    w._open_background_panel()                    # 面板切到「后台」标签：浏览器不在眼前
    assert fp.isVisible() and not globe(w)
    w._open_browser_from_header()                 # 这时点地球是切回浏览器，不是收起面板
    assert fp.isVisible() and globe(w)


# ── 放大浏览器（设计稿「浏览器面板 · 放大与还原」）──────────────

def banner(w):
    got = shell(w)
    return got["banner"], got["said"]


def test_while_expanded_the_panel_says_when_lingxi_needs_you(browsing, monkeypatch):
    """放大时对话区看不见：要你确认时面板顶上提示（优先，不自己变回布局），回复完了也提示
    （8 秒后自己收起）；点「回到对话」= 还原。没放大时不出提示。"""
    from card_helpers import show
    from src import session
    w, fp = browsing, browsing.file_panel
    fp.show_banner("done", "灵犀回复完了")
    assert banner(w) == ("", ""), "没放大：对话区看得见，不用提示"
    post(w, t="expandBrowser", on=True)
    assert fp.is_expanded() and not w.chat_area.isVisible()

    w._on_finished_sess(session.get_active())      # 这一轮回复完了
    assert banner(w)[0] == "done" and "回复完了" in banner(w)[1]
    fp.hide_banner()

    show(w, "command", session.get_active())       # 灵犀要你确认（对话区藏着也算）
    assert banner(w)[0] == "confirm" and "等你确认" in banner(w)[1]
    assert fp.is_expanded(), "不自己把布局变回去"
    fp.show_banner("done", "灵犀回复完了")
    assert banner(w)[0] == "confirm", "等确认的那条优先"
    w._cards.release_all()                         # 确认处理掉了
    assert banner(w) == ("", "")

    monkeypatch.setattr(file_panel, "_DONE_BANNER_MS", 50)
    fp.show_banner("done", "灵犀回复完了")
    assert banner(w)[0] == "done"
    spin(lambda: fp.banner_kind() == "", 3000, "自己收起")

    fp.show_banner("done", "灵犀回复完了")
    post(w, t="expandBrowser", on=False)           # 回到对话 = 还原
    assert w.chat_area.isVisible() and not fp.is_expanded() and banner(w) == ("", "")


def test_expanded_goes_back_to_docked_when_collapsed_switched_or_closed(browsing):
    """放大不记住：点「收起 ×」先还原再收起（下次打开是停靠的）；换对话回到停靠；网页都关了也还原。"""
    from src import session
    w, fp = browsing, browsing.file_panel
    docked = fp.width()

    def docked_again():
        return w.chat_area.isVisible() and not fp.is_expanded() and not w._browser_expanded
    w._set_browser_expanded(True)
    post(w, t="collapsePanel")
    assert not fp.isVisible() and docked_again()
    fp.open_last_browser()
    w._settle_file_panel()
    assert fp.isVisible() and fp.width() == docked and docked_again()

    w._set_browser_expanded(True)
    session.set_active(session.Session())          # 换到别的对话
    w._reset_render_state()
    assert docked_again()

    fp.open_file("a.py", [(1, "add", "+x")])       # 开着文件和网页、只把网页关了：没有可放大的了
    press_tab(w, "第 1 页")
    w._set_browser_expanded(True)
    assert fp.is_expanded()
    page.close_tab(1)
    assert fp.isVisible() and names(w) == ["a.py"] and docked_again()

    report(w, 3, current=3)
    w._set_browser_expanded(True)
    assert fp.is_expanded()
    fp.close_all()                                 # 标签都关了
    assert not fp.isVisible() and docked_again()


def test_the_panel_follows_the_conversation_you_are_looking_at(browsing, monkeypatch):
    """两个对话同时用浏览器：面板显示你正看着的那个对话的标签，后台对话开标签、操作都不让面板跳
    （2026-12-01 实测面板跟着两边来回窜）；换对话面板跟过去。动作进行中你在面板上点标签只换显示，
    不改动作正用着的标签。"""
    from src import session
    from src import tools_browser as tb
    w, fp = browsing, browsing.file_panel
    here, back = session.get_active(), session.Session()
    monkeypatch.setitem(tb._session_tabs, tb._session_token(here), 1)
    monkeypatch.setattr(page, "_follow_display", False)       # 后台那个对话的动作正在跑
    report(w, 1, 2, current=2)
    monkeypatch.setitem(tb._session_tabs, tb._session_token(back), 2)
    assert names(w) == ["第 1 页", "第 2 页"] and fp.current_path() == browser_key(1), "后台对话开的标签：面板不跳过去"
    report(w, 1, 2, current=1)
    report(w, 1, 2, current=2)
    assert fp.current_path() == browser_key(1), "后台对话切标签：面板不跳"
    monkeypatch.setattr(page, "_follow_display", True)

    for sess, tab in ((back, 2), (here, 1)):                  # 换到哪个对话，面板跟过去
        session.set_active(sess)
        w._reset_render_state()
        assert fp.current_path() == browser_key(tab)

    page.set_current_tab(1)
    page.set_automation_busy(True)
    try:
        press_tab(w, "第 2 页")
        assert fp.current_path() == browser_key(2) and page.current_tab_id() == 1, "动作进行中：只换显示"
    finally:
        page.set_automation_busy(False)
    press_tab(w, "第 1 页")
    press_tab(w, "第 2 页")
    assert page.current_tab_id() == 2, "没有动作在跑：照常双向同步"
