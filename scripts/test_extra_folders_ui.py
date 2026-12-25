"""附加目录在界面上：项目菜单里那一项、管理名单的小框、底下那行的 +N、@ 列表、回复里的路径、右边看改动。真窗口、假的外壳那头，不起 Electron。
算不算「项目内」、绕不绕得过去在 test_extra_folders.py；小框在网页里怎么画在 web/src/popup/settings.test.tsx。
"""
import os
import subprocess

import pytest

from src import projects, session, state
from src.control import input_text, popups
from src.tools_git import diff_numstat, file_diff_lines, place_of
from src.ui import markdown_render as mr
from src.ui.web_composer import _Files
from test_shell_popups import GONE, answer, click, close, picks, quits  # noqa: F401
from test_shell_settings import back, later, then
from test_shell_view import card_id, post, ui, window  # noqa: F401


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """刚露出来那半秒点了不算，在 test_popups.py 里测。"""
    monkeypatch.setattr(popups, "SETTLE_S", 0)


def real(path):
    return os.path.realpath(path)


@pytest.fixture
def places(ui, isolated_memory, tmp_path):  # noqa: F811
    """当前项目 web，旁边有个 api（还没加）。"""
    web, api = tmp_path / "web", tmp_path / "api"
    for at in (web, api):
        at.mkdir()
        (at / "app.py").write_text("x = 1\n", encoding="utf-8")
    projects.add_project(str(web))
    path = projects.list_projects()[0]["path"]
    projects.set_current(path)
    session.get_active().project = state.current_project = path
    ui._refresh_project_indicator()
    yield path, api
    state.current_project = None


def rows(view):
    table = next(b["table"] for b in view["blocks"] if b["kind"] == "list")
    return table, [r for g in table["groups"] for r in g["rows"]]


def latest(w):
    return w.wire.ops("settingsList")[-1][2]


def press(w, what, row=0):
    def go(p):
        tables = [op[2] for op in w.wire.ops("settingsList") if op[1] == p.id] or [rows(p.view)[0]]
        found = [r for g in tables[-1]["groups"] for r in g["rows"]]
        post(w, t="settingsDo", id=p.id, what=what, key=found[row]["key"] if what == "dropFolder" else "")
        w.chat_area._flush()
    return later(w, go)


def footer(w):
    w.chat_area._flush()
    return w.wire.ops("footer")[-1][1:3]


def test_adding_and_removing_from_the_menu(ui, answer, places):  # noqa: F811
    path, api = places
    a = answer(click(ui, "附加目录"), press(ui, "addFolder"), then(picks(ui, str(api)), back(ui, close(ui))))
    ui._show_project_menu()
    item = next(i for i in a.views[0]["items"] if "附加目录" in i["text"])
    assert item["text"] == "附加目录..." and item["icon"] == "folder_plus_lucide.svg"
    box = a.views[1]
    assert box["title"] == "附加目录" and "「web」" in box["blocks"][0]["text"] and rows(box)[0]["empty"] == "（还没有附加目录）" and [b["text"] for b in box["buttons"]] == ["完成"]
    assert projects.extra_roots(path) == [real(api)]
    new = latest(ui)["groups"][0]["rows"][0]
    assert (new["name"], new["text"], new["state"], [b["text"] for b in new["buttons"]]) == ("api", real(api), "", ["移除"])
    said, tip = footer(ui)
    assert said.endswith("　+1") and f"附加目录：{real(api)}" in tip

    b = answer(click(ui, "附加目录（1）"), then(press(ui, "dropFolder"), back(ui, close(ui))))
    ui._show_project_menu()
    assert len(rows(b.views[1])[1]) == 1 and projects.extra_dirs(path) == [] and api.is_dir()
    assert latest(ui)["empty"] and "+" not in footer(ui)[0] and "附加目录" not in footer(ui)[1]


def test_a_folder_that_cannot_be_added_says_why(ui, answer, places):  # noqa: F811
    path, _api = places
    a = answer(press(ui, "addFolder"), picks(ui, os.environ["SystemRoot"]), then(click(ui, "确定"), back(ui, close(ui))))
    ui.web_popups.settings.edit_folders(path, "web")
    assert "系统或程序的文件夹" in a.views[2]["text"] and os.path.samefile(a.views[2]["detail"], os.environ["SystemRoot"])
    assert projects.extra_dirs(path) == []


def test_the_page_can_only_say_add_not_which(ui, answer, places):  # noqa: F811
    """网页说「点了添加」，加哪个是用户在系统的对话框里选的；没开着这个小框时说了也没用。"""
    path, api = places

    def try_it(p):
        for key in (str(api), "d1"):
            post(ui, t="settingsDo", id=p.id, what="dropFolder", key=key)
            post(ui, t="settingsDo", id="没有这个", what="addFolder", key=str(api))
        post(ui, t="settingsDo", id=p.id, what="newHook", key="")
        close(ui)(p)
    answer(try_it)
    ui.web_popups.settings.edit_folders(path, "web")
    post(ui, t="settingsDo", id="s", what="addFolder", key=str(api))
    assert projects.extra_dirs(path) == [] and ui.wire.told("pick") == []


def test_choosing_nothing_changes_nothing(ui, answer, places):  # noqa: F811
    path, _api = places
    answer(press(ui, "addFolder"), then(picks(ui), back(ui, close(ui))))
    ui.web_popups.settings.edit_folders(path, "web")
    assert projects.extra_dirs(path) == []


def test_one_that_is_gone_is_shown_as_gone(ui, answer, places):  # noqa: F811
    path, api = places
    projects.add_extra_dir(path, str(api))
    (api / "app.py").unlink()
    api.rmdir()
    a = answer(close(ui))
    ui.web_popups.settings.edit_folders(path, "web")
    row = rows(a.views[0])[1][0]
    assert row["state"] == "找不到了" and row["bad"] is True
    ui._refresh_project_indicator()
    assert "+" not in footer(ui)[0], "用不了的不算数"


@pytest.mark.parametrize("how", sorted(GONE))
def test_the_page_going_away_closes_it(ui, answer, quits, places, how):  # noqa: F811
    path, _api = places
    answer(lambda p: GONE[how](ui))
    ui.web_popups.settings.edit_folders(path, "web")
    assert projects.extra_dirs(path) == [] and ui.web_popups.settings._open == {}


def test_a_late_press_does_not_land_on_another_row(ui, answer, places, tmp_path):  # noqa: F811
    path, api = places
    other = tmp_path / "types"
    other.mkdir()
    for at in (api, other):
        projects.add_extra_dir(path, str(at))
    keys = []

    def twice(p):
        keys.append(rows(p.view)[1][0]["key"])
        for _ in range(2):                          # 手快点了两下，第二下时第一行已经是另一个了
            post(ui, t="settingsDo", id=p.id, what="dropFolder", key=keys[0])
        for key in ("", "没有这个", keys[0]):
            post(ui, t="settingsDo", id=p.id, what="dropFolder", key=key)
        close(ui)(p)
    answer(twice)
    ui.web_popups.settings.edit_folders(path, "web")
    assert projects.extra_roots(path) == [real(other)]


def test_the_menu_on_the_project_title(ui, answer, places, tmp_path):  # noqa: F811
    """侧栏里别的项目的标题：管的是那个项目的，不是当前项目的。没登记的项目没有。"""
    path, api = places
    other = tmp_path / "另一个"
    other.mkdir()
    projects.add_project(str(other))
    there = projects.list_projects()[1]["path"]
    answer(click(ui, "附加目录"), press(ui, "addFolder"), then(picks(ui, str(api)), back(ui, close(ui))))
    ui._project_header_menu(there).exec()
    assert projects.extra_roots(there) == [real(api)] and projects.extra_dirs(path) == [] and ui._project_header_menu("D:/没登记") is None


def test_no_project_has_no_such_item(ui, answer, places):  # noqa: F811
    for current in (None, "D:/没登记在列表里的"):
        projects.set_current(current)
        a = answer(close(ui))
        ui._show_project_menu()
        assert not any("附加目录" in i["text"] for i in a.views[0]["items"]), current


def test_isolation_hides_the_count(ui, places, tmp_path):  # noqa: F811
    path, api = places
    projects.add_extra_dir(path, str(api))
    ui._refresh_project_indicator()
    assert footer(ui)[0].endswith("+1")
    session.get_active().worktree = str(tmp_path)
    try:
        ui._refresh_project_indicator()
        assert "+1" not in footer(ui)[0]
    finally:
        session.get_active().worktree = None


# ── @ ──

def test_mentioning_a_file_there(ui, places):  # noqa: F811
    path, api = places
    (api / "svc").mkdir()
    (api / "svc" / "pay.py").write_text("x")
    projects.add_extra_dir(path, str(api))
    files, top = _Files(ui._list_project_dir), real(api).replace("\\", "/")
    assert {"name": top, "folder": True, "hits": []} in files.rows("") and files.pick(top) == "" and files.dir == top
    assert files.pick("svc") == "" and files.pick("pay.py") == f"{top}/svc/pay.py"
    assert files.pick("..") == "" and files.dir == top and files.pick("..") == "" and files.dir == "", "再往上是项目根，不是它外面"
    said = input_text.expand_file_mentions(f"看 @{top}/svc/pay.py")
    assert f"{top}/svc/pay.py（文件）→ 用 read_file" in said
    projects.remove_extra_dir(path, projects.extra_dirs(path)[0])
    assert files.pick(top) is None


def test_a_folder_with_a_space_is_not_offered(ui, places, tmp_path):  # noqa: F811
    path, _api = places
    (tmp_path / "有 空格").mkdir()
    projects.add_extra_dir(path, str(tmp_path / "有 空格"))
    assert len(session.extra_roots()) == 1 and not any("空格" in r["name"] for r in _Files(ui._list_project_dir).rows(""))


# ── 回复里的路径、右边看改动 ──

def test_paths_in_a_reply_open_only_from_there(ui, places, tmp_path, monkeypatch):  # noqa: F811
    path, api = places
    opened = []
    monkeypatch.setattr(ui.file_panel, "open_file", lambda rel, rows, line=0, **k: opened.append((rel, line)))
    secret = tmp_path / "别处.txt"
    secret.write_text("x")
    full = str(api / "app.py")
    assert mr._file_link_target(f"{full}:1", path) is None, "还没加进来"
    ui._on_file_link_clicked(mr.file_link_href(full, 1))
    projects.add_extra_dir(path, str(api))
    for text in (f"{full}:1", full.replace("\\", "/") + ":1"):
        assert mr._file_link_target(text, path) == (full.replace("\\", "/"), 1)
    for text in (str(secret), str(api / "没有.py"), f"{api}\\..\\别处.txt", str(api)):
        assert mr._file_link_target(text, path) is None, text
    for href in (str(secret), f"{api}\\..\\别处.txt", full):
        ui._on_file_link_clicked(mr.file_link_href(href, 1))
    assert opened == [(full, 1)], "页面报上来的也要再核对一遍"


def test_changes_elsewhere_do_not_hide_everyone_elses_numbers(tmp_path, places):
    """一个文件在别的仓库里，整条 git 都会报错：以前所有文件的增删行数一起没了。"""
    path, api = places
    for at in (path, str(api)):
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", *args], cwd=at, check=True, stdin=subprocess.DEVNULL)
        with open(os.path.join(at, "app.py"), "a", encoding="utf-8") as f:
            f.write("y = 2\n")
    (api / "new.py").write_text("a\nb\n", encoding="utf-8")
    loose = tmp_path / "不在仓库里.txt"
    loose.write_text("x")
    there, fresh = (str(api / n).replace("\\", "/") for n in ("app.py", "new.py"))
    got = diff_numstat(path, ["app.py", there, fresh, str(loose)])
    assert got == {"app.py": (1, 0, False), there: (1, 0, False), fresh: (2, 0, True)}
    assert any(kind == "add" and text == "+y = 2" for _no, kind, text in file_diff_lines(path, there))
    assert place_of(path, os.path.join(path, "a", "b.py")) == (path, "a/b.py") and place_of(path, "a.py") == (path, "a.py")
