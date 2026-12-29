"""定时任务：什么时候算到点、错过了怎么办、没人看着的时候准做什么、跑完记什么（src/schedules.py、src/unattended.py、src/control/schedule_runs.py）。

模型是假的（按脚本吐），窗口的外壳那头是假的；主循环、工具、确认、存盘都是真的。
"""
import json
import os
import socket
import subprocess
import threading
import typing
from datetime import datetime, timedelta

import pytest

from src import agent, config, memory, models, paths, permission_rules, projects, schedules, session, state, unattended, watches
from src.control import ChatControl, schedule_runs
from src.control import edit_forms as ef
from src.ui.control_host import control_of
from test_cli_headless import Scripted, say, tool
from test_shell_popups import answer, close, save  # noqa: F401
from test_shell_settings import back, cfg, do, no_waiting, then  # noqa: F401
from test_shell_view import spin, ui, window  # noqa: F401, F811

NOON = datetime(2026, 12, 25, 12, 0)                  # 星期五


def when(repeat="daily", at="09:00", **more):
    return schedules.make_when(repeat, at, **more)


def put(name="周报", access="read", project=None, now=NOON, late=False, model="", prompt="写周报", **w):
    return schedules.put(name=name, prompt=prompt, project=project, access=access, model=model, when=when(**w), late=late, now=now)


class Still(datetime):
    """钟停在 NOON：不然这份测试今天过、明天就不过。"""
    @classmethod
    def now(cls, tz=None):
        return NOON


@pytest.fixture(autouse=True)
def apart(isolated_memory, monkeypatch):
    monkeypatch.setattr(schedules, "datetime", Still)
    def no(*a, **k):
        raise AssertionError("测试里不许联网")
    monkeypatch.setattr(socket.socket, "connect", no)
    monkeypatch.setattr(config, "NOTIFY_ENABLED", False)
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_DONE", True)
    monkeypatch.setattr(config, "AUTO_CHECK_AFTER_EDIT", False)


# ── 什么时候 ──

@pytest.mark.parametrize("w, now, expected", [
    ({"at": "13:30"}, "2026-12-25 12:00", "2026-12-25 13:30"),
    ({"at": "12:00"}, "2026-12-25 12:00", "2026-12-26 12:00"),                                  # 正好这一刻的算过了
    ({"repeat": "weekdays"}, "2026-12-25 12:00", "2026-12-28 09:00"),                           # 周五下午 → 周一
    ({"repeat": "weekly", "weekday": 4, "at": "18:00"}, "2026-12-25 18:01", "2027-01-01 18:00"),
    ({"repeat": "weekly", "weekday": 6}, "2026-12-25 12:00", "2026-12-27 09:00"),
    ({"repeat": "monthly", "day": "31"}, "2027-01-31 10:00", "2027-02-28 09:00"),
    ({"repeat": "monthly", "day": "31"}, "2027-02-28 10:00", "2027-03-31 09:00"),
    ({"repeat": "monthly", "day": "1"}, "2026-12-25 12:00", "2027-01-01 09:00"),
    ({"repeat": "once", "day": "2026/12/31"}, "2026-12-25 12:00", "2026-12-31 09:00"),
    ({"repeat": "once", "day": "2026-12-25"}, "2026-12-25 12:00", None),
])
def test_next_time(w, now, expected):
    got = schedules.next_after(when(**w), datetime.fromisoformat(now))
    assert got == (datetime.fromisoformat(expected) if expected else None)


@pytest.mark.parametrize("w, said", [({"at": "25:00"}, "09:00"), ({"at": "9点"}, "09:00"), ({"at": "9:5"}, "09:00"), ({"repeat": "monthly", "day": "32"}, "1 到 31"),
                                     ({"repeat": "monthly", "day": ""}, "1 到 31"), ({"repeat": "once", "day": "2026-02-30"}, "2026-12-31"), ({"repeat": "once"}, "2026-12-31"),
                                     ({"repeat": "hourly"}, "认不出来")])
def test_times_that_make_no_sense(w, said):
    with pytest.raises(ValueError, match=said):
        when(**w)


def test_a_chinese_colon_is_fine():
    assert when(at="9：05")["at"] == "09:05"


def test_what_has_to_be_filled_in(tmp_path):
    for bad, said in (({"name": " "}, "都要写"), ({"prompt": "\n"}, "都要写"), ({"name": "长" * 41}, "最多 40"), ({"access": "bypass"}, "认不出来"),
                      ({"access": "edit"}, "选一个项目"), ({"repeat": "once", "day": "2026-12-01"}, "已经过了")):
        with pytest.raises(ValueError, match=said):
            put(**bad)
    assert schedules.listed() == []


# ── 到点、错过 ──

def test_due_once_then_moves_on():
    task = put()
    at = datetime(2026, 12, 26, 9, 0)
    assert schedules.due(at - timedelta(minutes=1)) == ([], [])
    run, missed = schedules.due(at + timedelta(minutes=3))
    assert [t["id"] for t in run] == [task] and missed == []
    assert schedules.due(at + timedelta(minutes=3)) == ([], []), "同一次不跑两遍"
    assert schedules.get(task)["next"] == "2026-12-27T09:00"


def test_too_late_is_missed_not_run():
    """电脑睡了三天：算错过一次，不连着补三次。"""
    task = put()
    run, missed = schedules.due(datetime(2026, 12, 28, 20, 0))
    assert run == [] and [t["id"] for t in missed] == [task]
    t = schedules.get(task)
    assert (t["last"]["status"], t["last"]["at"], t["next"]) == ("missed", "2026-12-26T09:00", "2026-12-29T09:00")


def test_once_runs_once():
    task = put(repeat="once", day="2026-12-26")
    assert len(schedules.due(datetime(2026, 12, 26, 9, 1))[0]) == 1
    assert schedules.get(task)["enabled"] is False and schedules.due(datetime(2027, 12, 26, 9, 1)) == ([], [])
    with pytest.raises(ValueError, match="只跑一次"):
        schedules.switch(task, True, now=datetime(2026, 12, 27))


def test_switched_off_is_neither_run_nor_missed():
    task = put()
    schedules.switch(task, False, now=NOON)
    assert schedules.due(datetime(2026, 12, 30, 9, 1)) == ([], [])
    schedules.switch(task, True, now=datetime(2026, 12, 30, 12, 0))
    assert schedules.due(datetime(2026, 12, 30, 12, 1)) == ([], []) and schedules.get(task)["next"] == "2026-12-31T09:00"


def test_a_clock_corrected_by_seconds_does_not_run_it_again():
    task = put()
    assert len(schedules.due(datetime(2026, 12, 26, 9, 0, 3))[0]) == 1
    for now in (datetime(2026, 12, 26, 8, 59, 58), datetime(2026, 12, 26, 9, 0, 18), datetime(2026, 12, 26, 8, 30), datetime(2026, 12, 26, 9, 1)):
        assert schedules.due(now) == ([], [])
    assert schedules.get(task)["next"] == "2026-12-27T09:00"


def test_a_clock_set_back_does_not_wait_for_the_old_date():
    task = put(now=datetime(2030, 1, 1))
    schedules.due(NOON)
    assert schedules.get(task)["next"] == "2026-12-26T09:00"


def test_nothing_runs_when_the_next_time_cannot_be_written(monkeypatch):
    """推不动下一次还开跑的话，每看一眼都会再跑一遍。"""
    put()

    def full(tasks):
        raise OSError("磁盘满了")
    monkeypatch.setattr(schedules, "_save", full)
    assert schedules.due(datetime(2026, 12, 26, 9, 1)) == ([], [])


def test_a_file_that_cannot_be_read_is_not_written_over(monkeypatch):
    put()
    real, path = open, paths.schedules_file()
    raw = real(path, "rb").read()

    def busy(name, *a, **k):
        if name == path:
            raise PermissionError("被占用")
        return real(name, *a, **k)
    monkeypatch.setattr("builtins.open", busy)
    assert schedules.due(datetime(2026, 12, 26, 9, 1)) == ([], [])
    for look in (schedules.listed, lambda: schedules.get("x"), lambda: put("另一个")):
        with pytest.raises(schedules.Unreadable):
            look()
    monkeypatch.undo()
    assert real(path, "rb").read() == raw


def test_entries_from_a_newer_version_are_kept():
    put()
    path = paths.schedules_file()
    data = json.load(open(path, encoding="utf-8"))
    odd = {"id": "x", "name": "新花样", "prompt": "p", "access": "read", "when": {"repeat": "moon", "at": "09:00"}}
    json.dump({"tasks": [*data["tasks"], odd, "什么"]}, open(path, "w", encoding="utf-8"))
    assert [t["name"] for t in schedules.listed()] == ["周报"]
    put("另一个")
    assert odd in json.load(open(path, encoding="utf-8"))["tasks"] and len(schedules.listed()) == 2


def test_a_broken_file_is_set_aside():
    path = paths.schedules_file()
    open(path, "w").write("{")
    put()
    assert len(schedules.listed()) == 1 and open(path + ".bad").read() == "{"


def test_running_when_the_app_died_is_said():
    task = put()
    schedules.update(task, last={"at": "2026-12-25T09:00", "status": "running", "note": "", "session": ""})
    schedules.after_restart()
    assert schedules.get(task)["last"]["status"] == "broken"


def test_editing_one_that_is_off_leaves_it_off():
    task = put()
    schedules.switch(task, False, now=NOON)
    schedules.put(name="周报", prompt="p", project=None, access="read", model="", when=when(at="10:00"), late=False, editing=task, now=NOON)
    assert schedules.get(task)["enabled"] is False


@pytest.mark.parametrize("change", [{"when": {"repeat": "daily", "at": 900}}, {"when": 5}, {"last": "x"}, {"last": {"at": 1}}, {"next": 7}, {"project": 3}, {"model": None},
                                    {"when": {"repeat": "weekly", "at": "09:00", "weekday": 9}}])
def test_one_edited_by_hand_and_wrong_is_only_left_out(change):
    good, bad = put("好的"), put("坏的")
    path = paths.schedules_file()
    data = json.load(open(path, encoding="utf-8"))
    next(t for t in data["tasks"] if t["id"] == bad).update(change)
    json.dump(data, open(path, "w", encoding="utf-8-sig"))
    assert [t["id"] for t in schedules.listed()] == [good], "记事本存的带 BOM 也读得了"
    schedules.after_restart()
    schedules.due(NOON)


def test_what_was_waiting_when_the_app_closed_counts_as_missed():
    lost, told = put("排着的"), put("问过的")
    schedules.update(lost, last={"at": "2026-12-25T09:00", "status": "queued", "note": "", "session": ""})
    schedules.update(told, last={"at": "2026-12-25T09:00", "status": "missed", "note": "", "session": ""})
    for _ in range(2):
        assert schedules.after_restart() == [] and [t["id"] for t in schedules.unasked()] == [lost], "没问过就一直算没问过"
    schedules.asked([lost])
    assert schedules.unasked() == [] and schedules.get(lost)["last"]["status"] == "missed"
    late = put("直接补跑的", late=True)
    schedules.update(late, last={"at": "2026-12-25T09:00", "status": "queued", "note": "", "session": ""})
    assert schedules.after_restart([late]) == [], "这次启动才排上的不算"
    assert schedules.after_restart() == [late] and schedules.unasked() == []


def test_a_clock_that_was_a_day_ahead():
    """钟快了一天，27 号的那次提前跑了；拨回来以后真正的 27 号还要跑。"""
    task = put()
    assert len(schedules.due(datetime(2026, 12, 27, 9, 0, 5))[1]) + len(schedules.due(datetime(2026, 12, 27, 9, 0, 5))[0]) == 1
    schedules.update(task, slot="2026-12-27T09:00", ran="2026-12-27T09:00", next="2026-12-28T09:00")
    assert schedules.due(datetime(2026, 12, 26, 9, 30)) == ([], []) and schedules.get(task)["next"] == "2026-12-27T09:00"


def test_missing_it_again_does_not_hide_the_first(monkeypatch):
    """跑到一半合上电脑，醒来又错过：晚到的结果不能把「还没问」盖掉；一条任务也只问一次。"""
    task = put()
    for day in (27, 28, 29):
        schedules.due(datetime(2026, 12, day, 20, 0))
    schedules.update(task, last={"at": "2026-12-26T09:00", "status": "done", "note": "", "session": ""})
    assert [(t["id"], t["ask"]) for t in schedules.unasked()] == [(task, "2026-12-29T09:00")]


def test_editing_keeps_the_last_result_and_wakes_a_finished_once():
    task = put(repeat="once", day="2026-12-26")
    schedules.due(datetime(2026, 12, 26, 9, 1))
    schedules.update(task, last={"at": "2026-12-26T09:00", "status": "done", "note": "", "session": "s"})
    same = {"name": "改名", "prompt": "p", "project": None, "access": "read", "model": "", "late": False, "editing": task, "now": NOON}
    schedules.put(when=when("once", day="2026-12-26"), **same)
    assert schedules.get(task)["enabled"] is False, "只改了名字：不会又跑一遍"
    schedules.put(when=when("once", day="2026-12-30"), **same)
    t = schedules.get(task)
    assert (t["enabled"], t["name"], t["last"]["status"], len(schedules.listed())) == (True, "改名", "done", 1)


# ── 有事了就跑 ──

def repo(at):
    subprocess.run(["git", "init", "-q", "-b", "main", str(at)], check=True, stdin=subprocess.DEVNULL)
    return at


def commit(at, *words):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "x", *words], cwd=at, check=True, stdin=subprocess.DEVNULL)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=at, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()


def git(at, *words):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *words], cwd=at, check=True, capture_output=True, stdin=subprocess.DEVNULL)


def eye(minutes=0, times=2, busy=()):
    """看 times 眼（连着两眼一样才算数），最后一眼说该跑哪些。"""
    return [schedules.noticed(busy, now=NOON + timedelta(minutes=minutes)).run for _ in range(times)][-1]


def test_reading_where_a_branch_is(tmp_path):
    """不起 git，自己读：平常的、打包过的、worktree、子文件夹、没有提交的、不在分支上的。"""
    at, look = repo(tmp_path / "a"), lambda p: watches.look({"repeat": "commit"}, str(p))[:2]
    assert look(at) == ["refs/heads/main", ""]
    with pytest.raises(watches.Blind, match="不是 Git 仓库"):
        look(tmp_path)
    first = commit(at)
    (at / "sub").mkdir()
    assert look(at) == ["refs/heads/main", first] == look(at / "sub")
    git(at, "pack-refs", "--all")
    assert not (at / ".git/refs/heads/main").exists() and look(at) == ["refs/heads/main", first]
    git(at, "worktree", "add", "-q", "-b", "feat/甲", str(tmp_path / "b"))
    assert look(tmp_path / "b") == ["refs/heads/feat/甲", first]
    second = commit(tmp_path / "b")
    assert look(tmp_path / "b")[1] == second and look(at)[1] == first
    git(at, "checkout", "-q", "--detach")
    assert look(at) == ["", first]
    (at / ".git" / "HEAD").write_text("ref: refs/heads/.invalid\n")
    with pytest.raises(watches.Blind, match="reftable"):
        look(at)


def test_new_commits(tmp_path):
    at = repo(tmp_path / "a")
    old = commit(at)
    task = put(repeat="commit", project=str(at))
    assert eye(times=1) == [] and schedules.get(task)["seen"] == {"refs/heads/main": old}, "刚建的先记下现在的样子"
    new = commit(at)
    assert eye(times=1) == [], "连着两眼一样才算数"
    assert eye(times=1) == [task] and f"main 上有新提交：{old[:10]} → {new[:10]}" in schedules.get(task)["why"]
    assert eye() == []
    commit(at)
    assert eye(1) == eye(4) == [], "刚跑过，歇五分钟"
    assert eye(6) == [task]
    assert schedules.due(datetime(2030, 1, 1)) == ([], []) and schedules.get(task)["enabled"], "不看钟"


def test_moving_around_is_not_a_new_commit_but_a_merge_is(tmp_path):
    at = repo(tmp_path / "a")
    for _ in range(3):
        commit(at)
    task = put(repeat="commit", project=str(at))
    eye()
    git(at, "reset", "-q", "--hard", "HEAD~2")
    assert eye() == [], "退回旧提交"
    git(at, "checkout", "-q", "--detach")
    commit(at)
    assert eye() == [], "不在分支上：变基到一半、二分查找"
    git(at, "switch", "-q", "main")
    git(at, "switch", "-q", "-c", "feat")
    commit(at)
    assert eye() == [], "头一次到这个分支"
    commit(at)
    git(at, "switch", "-q", "main")
    git(at, "merge", "-q", "feat")
    assert eye() == [task] and "main 上有新提交" in schedules.get(task)["why"], "切回来、合并，两步在两眼之间做完了也算"
    git(at, "update-ref", "refs/remotes/origin/main", commit(at))
    git(at, "reset", "-q", "--hard", "HEAD~1")
    assert eye(6) == []
    git(at, "reset", "-q", "--hard", "origin/main")
    assert eye(12) == [task], "对齐远端拿到的也是新提交"
    ahead = commit(at)
    eye(18)
    git(at, "reset", "-q", "--hard", "HEAD~1")
    assert eye(24) == []
    git(at, "reset", "-q", "--hard", ahead)
    assert eye(24) == [task], "直接写提交号、FETCH_HEAD 的一样：看是不是往前走"


def test_new_files(tmp_path):
    folder = tmp_path / "下载"
    folder.mkdir()
    (folder / "旧.pdf").write_text("1")
    task = put(repeat="files", folder=str(folder), match="*.pdf | *.XLSX")
    assert eye() == []
    for name in ("b.txt", "~$a.xlsx", "c.pdf.crdownload", ".藏着.pdf"):
        (folder / name).write_text("x")
    (folder / "先占个位.pdf").write_text("")
    (folder / "里面").mkdir()
    (folder / "里面" / "d.pdf").write_text("x")
    assert eye() == [], "别的类型、没下完的、空的、里面文件夹的，都不算"
    (folder / "新.pdf").write_text("x")
    (folder / "表.xlsx").write_text("x")
    assert eye(times=1) == []
    (folder / "新.pdf").write_text("还在往里写", encoding="utf-8")
    assert eye(times=1) == [] and eye(times=1) == [task], "还在变就再等一眼"
    why = schedules.get(task)["why"]
    assert "2 个文件" in why and "新.pdf" in why and "表.xlsx" in why and "旧.pdf" not in why
    (folder / "旧.pdf").unlink()
    assert eye(6) == [], "只是删了一个"
    (folder / "又一个.pdf").write_text("x")
    assert eye(6, busy={task}) == [], "正在跑的先不看"
    assert eye(6) == [task]
    assert "新.pdf" in schedules.get(task)["why"] and "又一个.pdf" in schedules.get(task)["why"], "上次没能开跑的，这次一起说"


@pytest.mark.skipif(os.name != "nt", reason="只在 Windows 上看得出来")
def test_a_file_still_being_written_waits(tmp_path):
    task = put(repeat="files", folder=str(tmp_path))
    eye()
    with open(tmp_path / "大.zip", "wb") as f:
        f.write(b"x" * 5000)
        f.flush()
        size = watches.look({"repeat": "files", "folder": str(tmp_path)}, None)["大.zip"].split(":")[0]
        assert size == "5000", "目录里记的大小这时候还是 0"
        assert eye(times=5) == [] and schedules.get(task)["seen"] == {}, "停在半截也不叫：还开着写"
    assert eye(times=1) == [task]
    with open(tmp_path / "大.zip", "rb"):
        assert not watches.writing(str(tmp_path / "大.zip")), "只是有人在看"


def test_only_what_it_wrote_itself_is_not_new(tmp_path):
    """它跑着的时候用户又放进来的，跑完照样算新的。"""
    folder = tmp_path / "收件"
    folder.mkdir()
    task = put(repeat="files", folder=str(folder))
    eye()
    (folder / "它写的.md").write_text("1")
    (folder / "用户放的.pdf").write_text("1")
    (tmp_path / "别处.md").write_text("1")
    schedules.settle(task, {str(folder / "它写的.md"), str(tmp_path / "别处.md"), str(folder / "没写成.md")})
    assert set(schedules.get(task)["seen"]) == {"它写的.md"}
    assert eye(6) == [task] and "用户放的.pdf" in schedules.get(task)["why"] and "它写的" not in schedules.get(task)["why"]


def feed(task, folder, every, start=0):
    """每隔 every 分钟改一次那个文件夹，到它被关掉为止：(跑了几次, 到第几分钟, 怎么说的)。看一眼隔 20 秒。"""
    ran, at = 0, start * 3
    while schedules.get(task)["enabled"]:
        at += 1
        if at % (every * 3) == 0:
            (folder / "又来.txt").write_text("x" * at)
        got = schedules.noticed(now=NOON + timedelta(seconds=20 * at))
        ran += len(got.run)
        if ran > 130:
            return ran, at // 3, []
    return ran, at // 3, got.tired


def test_waking_itself_up_has_an_end(tmp_path):
    folder = tmp_path / "收件"
    folder.mkdir()
    task = put(repeat="files", folder=str(folder), access="edit", project=str(tmp_path))
    ran, at, tired = feed(task, folder, 1)
    assert ran == 19 and tired == [(task, "「周报」一跑完就又被叫起来，连着 20 次")] and "先关掉了" in schedules.get(task)["last"]["note"], "两个任务互相触发：一解禁马上又有新的"
    schedules.switch(task, True)
    assert schedules.noticed(now=NOON + timedelta(minutes=at + 6)).run == [task], "关掉的时候没看的、关着的时候放进来的，重新打开接着看"
    ran, _at, tired = feed(task, folder, 10, at + 7)
    assert ran + 1 == 100 and "一天里被叫起来 100 次" in tired[0][1], "隔得久一点的来回触发：靠一天的总数"


def test_one_that_changes_nothing_is_never_switched_off(tmp_path):
    """只读的不会把谁叫起来：全是用户自己放的。"""
    task = put(repeat="files", folder=str(tmp_path))
    assert feed(task, tmp_path, 1)[0] > 130 and schedules.get(task)["enabled"]


def test_a_file_that_never_settles_does_not_hold_up_the_rest(tmp_path):
    """文件夹里有个日志一直在写：别的文件照样叫得起来，只是多等两分钟。"""
    task = put(repeat="files", folder=str(tmp_path))
    ran = []
    with open(tmp_path / "app.log", "w", encoding="utf-8") as log:
        for n in range(30):
            log.write("一行\n" * 50)
            log.flush()
            if n == 3:
                (tmp_path / "发票.pdf").write_text("x")
            ran += [n] * len(schedules.noticed(now=NOON + timedelta(seconds=20 * n)).run)
    assert len(ran) == 1 and ran[0] <= 12
    why = schedules.get(task)["why"]
    assert "发票.pdf" in why and "app.log" not in why and set(schedules.get(task)["seen"]) == {"发票.pdf"}
    assert eye(20, times=1) == [task] and "app.log" in schedules.get(task)["why"], "关掉以后它自己也算一个"


def test_a_slow_disk_does_not_hold_the_lock(tmp_path, monkeypatch):
    """界面线程每一眼都要拿同一把锁。"""
    task = put(repeat="files", folder=str(tmp_path))
    for n in range(8):
        (tmp_path / f"{n}.txt").write_text("x")
    eye(times=1)
    free = []

    def slow(*_a):
        other = threading.Thread(target=lambda: free.append(schedules._LOCK.acquire(timeout=1) and (schedules._LOCK.release() or True)))
        other.start()
        other.join()
        return False
    monkeypatch.setattr(watches, "writing", slow)
    assert eye(times=1) == [task] and free == [True] * 8
    free.clear()
    really = watches.marks
    monkeypatch.setattr(watches, "marks", lambda *a: slow() or really(*a))
    schedules.settle(task, {str(tmp_path / "0.txt")})
    assert free == [True]


def test_a_drive_that_hangs_does_not_stop_the_others(tmp_path, monkeypatch):
    a, b = tmp_path / "网络盘", tmp_path / "本机"
    a.mkdir()
    b.mkdir()
    stuck, fine = put(name="甲", repeat="files", folder=str(a)), put(name="乙", repeat="files", folder=str(b))
    hold, really = threading.Event(), watches.look
    monkeypatch.setattr(watches, "look", lambda w, p: hold.wait(30) and really(w, p) if w["folder"] == str(a) else really(w, p))
    monkeypatch.setattr(schedules, "LOOK_S", .3)
    (b / "x.txt").write_text("1")
    try:
        assert eye(times=3) == [] and "没有回应" in schedules.get(stuck)["blind"] and "x.txt" in schedules.get(fine)["why"]
        assert sum(t.name == "schedule-look" and t.is_alive() for t in threading.enumerate()) == 1, "卡着的只留一个，不越积越多"
    finally:
        hold.set()


def test_watching_what_is_not_there(tmp_path, monkeypatch):
    for bad, said in (({"repeat": "commit"}, "选一个项目"), ({"repeat": "commit", "project": str(tmp_path)}, "不是 Git 仓库"), ({"repeat": "files", "folder": "下载"}, "哪个文件夹"),
                      ({"repeat": "files", "folder": str(tmp_path / "没有")}, "看不了")):
        with pytest.raises(ValueError, match=said):
            put(**bad)
    folder = tmp_path / "a"
    folder.mkdir()
    task = put(repeat="files", folder=str(folder))
    eye()
    (folder / "x.txt").write_text("1")
    os.rename(folder, tmp_path / "搬走")
    from src.control.settings_lists import schedule_last
    assert eye(times=2) == [] and schedule_last(schedules.get(task)) == ("没跑过", False), "网络盘断一下不算"
    assert eye(times=1) == [] and schedules.get(task)["seen"] == {}, "看不了不等于空了"
    said, bad = schedule_last(schedules.get(task))
    assert "看不了" in said and bad, "一直看不了要说，不然以为是没有新文件"
    os.rename(tmp_path / "搬走", folder)
    eye(times=1)
    assert schedule_last(schedules.get(task)) == ("没跑过", False)
    monkeypatch.setattr(watches, "MOST", 1)
    (folder / "y.txt").write_text("1")
    with pytest.raises(watches.Blind, match="超过 1 个文件"):
        watches.look({"repeat": "files", "folder": str(folder)}, None)
    monkeypatch.undo()
    monkeypatch.setattr(schedules, "_save", lambda tasks: (_ for _ in ()).throw(OSError("满了")))
    assert [eye(times=1) for _ in range(4)] == [[]] * 4, "记不住看到哪儿了就不跑，不然每看一眼都跑"


def test_one_that_cannot_be_looked_at_does_not_stop_the_others(tmp_path, monkeypatch):
    a, b = tmp_path / "甲", tmp_path / "乙"
    a.mkdir()
    b.mkdir()
    bad, good = put(name="甲", repeat="files", folder=str(a)), put(name="乙", repeat="files", folder=str(b))
    eye()
    (a / "照片\ud83d.jpg").write_text("x")
    (b / "x.txt").write_text("x")
    assert eye() == [bad, good], "名字里有半个字符也记得下来"
    really = watches.look
    monkeypatch.setattr(watches, "look", lambda w, p: 1 / 0 if w["folder"] == str(a) else really(w, p))
    schedules.update(good, seen="手改坏了")
    (b / "y.txt").write_text("x")
    assert eye(6) == [], "记着的样子坏了：从现在开始看"
    (b / "z.txt").write_text("x")
    assert eye(6) == [good]


def test_changed_or_switched_off_while_looking(tmp_path, monkeypatch):
    a, b = tmp_path / "甲", tmp_path / "乙"
    a.mkdir()
    b.mkdir()
    for n in "123":
        (b / n).write_text("早就有", encoding="utf-8")
    task = put(repeat="files", folder=str(a))
    eye()
    really = schedules._look

    def slow(tasks):
        got = really(tasks)
        if tasks[0]["when"]["folder"] == str(a):
            schedules.put(name="周报", prompt="x", project=None, access="read", model="", when=when(repeat="files", folder=str(b)), late=False, now=NOON, editing=task)
        return got
    monkeypatch.setattr(schedules, "_look", slow)
    (a / "x").write_text("1")
    eye(times=1)
    assert schedules.get(task)["when"]["folder"] == str(b)
    assert eye() == [] and set(schedules.get(task)["seen"]) == {"1", "2", "3"} and not schedules.get(task)["why"], "旧文件夹的样子不能记到新文件夹名下"


def test_noticed_but_not_started_before_closing(tmp_path):
    task = put(repeat="files", folder=str(tmp_path))
    eye()
    (tmp_path / "a.txt").write_text("1")
    assert eye() == [task]
    assert schedules.after_restart() == [task] and schedules.after_restart(alive={task}) == [], "看到了、还没排上就关了灵犀"
    schedules.put(name="周报", prompt="x", project=None, access="read", model="", when=when(), late=False, now=NOON, editing=task)
    assert not schedules.get(task)["why"], "改成每天跑的，就不再是因为 a.txt"


def test_an_old_reason_does_not_come_back(tmp_path):
    task = put(repeat="files", folder=str(tmp_path))
    (tmp_path / "旧发票.pdf").write_text("1")
    assert eye() == [task], "建好以后、第一眼之前放进来的也算新的"
    schedules.switch(task, False)
    schedules.switch(task, True)
    assert schedules.after_restart() == [] and not schedules.get(task)["why"], "关掉过就不再是因为它"
    eye(6, times=1)
    (tmp_path / "又一份.pdf").write_text("1")
    assert eye(6) == [task]
    schedules.update(task, last={"at": schedules._stamp(NOON + timedelta(minutes=6)), "status": "failed", "note": "找不到模型", "session": ""})
    assert schedules.after_restart() == [] and "又一份" in schedules.get(task)["why"], "没能开跑的不每次启动都试；下次有事时一起说"


def test_switching_it_back_on_starts_from_now(tmp_path):
    task = put(repeat="files", folder=str(tmp_path))
    eye()
    schedules.switch(task, False)
    (tmp_path / "a.txt").write_text("1")
    schedules.switch(task, True)
    assert eye(times=3) == [] and schedules.get(task)["enabled"]
    schedules.update(task, last={"at": "2026-12-25T09:00", "status": "queued", "note": "", "session": ""})
    assert schedules.after_restart() == [task] and schedules.unasked() == [], "没轮到就关了：文件还在那儿，直接补上"


# ── 没人看着的时候准做什么 ──

ALL = [t.name for t in __import__("src.tools", fromlist=["ALL_TOOLS"]).ALL_TOOLS]
CHANGES = set("write_file append_file edit_file notebook_edit write_excel edit_excel write_document edit_document fill_template edit_pdf http_request "
              "delete_path move_path copy_path make_directory run_command rename_symbol apply_patch stop_background_command".split())
CODE = {"run_tests", "check_code", "notebook_run"}                 # 里面写什么就跑什么
PRIVATE = {n for n in ALL if n.startswith("browser_")} | set("window_screenshot ask_user propose_plan spawn_agents git_stage git_unstage git_commit git_switch git_push create_pr review_pr send_input remember forget".split())


def test_which_tools_each_level_gets():
    assert CHANGES | PRIVATE | CODE <= set(ALL), "工具改名了：这张表要跟着改"
    read, edit, run = (unattended.tools_for(a, [*ALL, "mcp__x__y"]) for a in schedules.ACCESS)
    assert not read & (CHANGES | PRIVATE | CODE | {"mcp__x__y"}) and {"read_file", "git_log", "search_files", "fetch_url"} <= read
    for got in (edit, run):
        assert not got & PRIVATE and CHANGES <= got
    assert not edit & CODE and CODE <= run, "改文件档自己写个测试再跑，就等于能跑任意代码"


@pytest.fixture
def alone(tmp_path):
    """套上规矩的会话：alone(权限)。"""
    def make(access):
        sess = session.Session()
        sess.project = str(tmp_path)
        unattended.enter(sess, {"id": "t", "name": "周报", "access": access})
        return sess
    return make


def ask(sess, text, kind="command", stdin=""):
    session.bind_thread(sess)
    try:
        return ChatControl(None).cards.confirm_command(text, kind, stdin=stdin)
    finally:
        session.unbind_thread()


def ask_edit(sess, path, op="edit"):
    session.bind_thread(sess)
    try:
        return ChatControl(None).cards.confirm_edit(path, "", op)
    finally:
        session.unbind_thread()


def test_remembered_permissions_do_not_count_when_read_only(alone, tmp_path):
    """「允许并记住」是你坐在电脑前点的。"""
    path = str(tmp_path / "a.py")
    permission_rules.add_rule("command", "echo", str(tmp_path))
    permission_rules.add_rule("edit_path", path, str(tmp_path))
    sess = alone("read")
    for allowed, why in (ask(sess, "echo hi"), ask_edit(sess, path)):
        assert not allowed and "只读" in why and "没有人能确认" in why
    assert len(sess.unattended["denied"]) == 2
    sess = alone("edit")
    assert ask(sess, "echo hi")[0] and ask_edit(sess, path)[0] and not ask(sess, "whoami")[0], "记住过的才算"


@pytest.mark.parametrize("access, allowed, refused", [
    ("edit", [], ["whoami", "git status"]),
    ("run", ["whoami", "git status", "git log --oneline", "git -C a diff", "git show HEAD", "npm run build", "python add.py commit"],
     ["rm -rf x", "git commit -m x", "git add .", "cd a && git -C b commit -am x", "git checkout -b y", "git pull", "git stash", "git push", "git -C a push origin main", "cd a && git push", "gh pr create", "npm publish", "docker push x", "uv publish", "twine upload d/*"]),
])
def test_commands(alone, access, allowed, refused):
    sess = alone(access)
    assert [c for c in allowed if not ask(sess, c)[0]] == [] and [c for c in refused if ask(sess, c)[0]] == []


def test_what_is_handed_to_a_program_counts_too(alone):
    sess = alone("run")
    assert not ask(sess, "python -", stdin="import os\nos.system('git push')\n")[0] and ask(sess, "python -", stdin="print(1)")[0]


def test_remembering_git_does_not_let_everything_through(alone, tmp_path):
    permission_rules.add_rule("command", "git", str(tmp_path))
    sess = alone("edit")
    assert ask(sess, "git status")[0]
    assert [c for c in ('git "commit" -m x', "git stage .", 'git -c "alias.x=!whoami" x') if ask(sess, c)[0]] == []


def test_what_runs_by_itself_is_not_written(alone, tmp_path):
    """写进去就会自己跑起来的：Git 的配置和钩子、灵犀的钩子；还有灵犀自己的数据，定时任务能在里面给自己升档。"""
    sess = alone("run")
    bad = [str(tmp_path / p) for p in (".git/config", ".git/hooks/pre-commit", ".GIT/config", ".git./config", "sub/.lingxi/hooks.json", ".claude/settings.json", ".husky/pre-commit")]
    bad += [paths.schedules_file(), os.path.join(paths.memory_dir(), "hooks.json"), paths.CONFIG_PATH]
    assert [p for p in bad if ask_edit(sess, p)[0]] == []
    assert ask_edit(sess, str(tmp_path / ".gitignore"))[0] and ask_edit(sess, str(tmp_path / "docs" / "git.md"))[0]
    sess.project = str(tmp_path / ".claude" / "worktrees" / "a")
    os.makedirs(sess.project)
    assert ask_edit(sess, os.path.join(sess.project, "a.py"))[0], "项目自己就在 .claude 下面"
    session.bind_thread(session.Session())
    try:
        assert unattended.off_limits(bad[0]) == "", "有人看着的照旧弹卡问"
    finally:
        session.unbind_thread()


def test_files_and_services(alone, tmp_path):
    sess = alone("run")
    assert ask_edit(sess, str(tmp_path / "a.py"))[0]
    assert [op for op in ("delete", "move", "outside") if ask_edit(sess, str(tmp_path / "a.py"), op)[0]] == []
    assert [k for k in ("git_write", "mcp", "spawn_agents", "browser", "http", "hook_ask", "input", "screen") if ask(sess, "x", k)[0]] == []


def test_it_is_an_ordinary_conversation_afterwards(alone):
    sess = alone("run")
    assert "定时任务" in sess.agent_prompt and sess.max_rounds == 100
    unattended.leave(sess)
    assert (sess.unattended, sess.allowed_tools, sess.agent_prompt, sess.max_rounds, sess.permission_mode) == (None, None, "", None, "manual")
    unattended.leave(session.Session())


def test_rounds_never_unlimited(alone, monkeypatch):
    for setting, got in ((0, 100), (30, 30), (500, 100)):
        monkeypatch.setattr(config, "AGENT_MAX_ROUNDS", setting)
        assert alone("read").max_rounds == got


# ── 从头跑到尾 ──

@pytest.fixture
def desk(ui, tmp_path, monkeypatch):  # noqa: F811  夹具，不是重复定义
    """窗口 + 假模型。desk.model([...]) 换脚本；desk.go(编号) 跑到完。"""
    monkeypatch.setattr(models, "get_model_config_issues", lambda i=None: [])
    monkeypatch.setattr(agent, "_resolve_default_model_index", lambda: next(i for i, m in enumerate(models.MODEL_LIST) if m[1] not in ("claude-code", "ollama")))
    monkeypatch.setattr(state, "current_project", None)
    project = tmp_path / "店"
    project.mkdir()
    (project / "app.py").write_text("value = 1\n", encoding="utf-8")
    told = []
    monkeypatch.setattr(models, "remember_last_model", lambda i: told.append(i))

    class Desk:
        w, control, home, remembered = ui, control_of(ui), project, told

        def model(self, rounds):
            m = Scripted(rounds)
            monkeypatch.setattr(agent, "resolve_bound_llm", lambda sess: (m, m))
            return m

        def go(self, task):
            assert "开跑了" in self.control.run_schedule_now(task)
            run = self.control.schedule_run
            spin(lambda: self.control.schedule_run is not run, 20000, "定时任务跑完")
            return run.sess

        def last(self, task):
            return schedules.get(task)["last"]
    projects.add_project(str(project))
    c = control_of(ui)                                    # 窗口是整个文件共用的：上一条剩下的清掉
    c.schedule_queue, c.schedule_unsaved, c.schedules_tidy = [], {}, True
    c.schedule_news.clear()
    ui._notices.told.clear()
    yield Desk()
    if (left := control_of(ui).schedule_run) is not None:
        left.sess.stop_flag = True
        left.sess.last_worker.join(5)


def results(sess):
    return [m.content for m in sess.chat_history if type(m).__name__ == "ToolMessage"]


def test_read_only_run(desk):
    task = put(project=str(desk.home))
    model = desk.model([tool("write_file", {"path": "app.py", "content": "坏了"}, "1"), tool("run_command", {"command": "echo hi"}, "2"),
                        tool("browser_open", {"url": "https://example.com"}, "3"), tool("read_file", {"path": "app.py"}, "4"), say("本周改了一处。")])
    front = session.get_active()
    sess = desk.go(task)
    assert (desk.home / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    write, command, browser, read = results(sess)
    assert all("定时任务没给这个工具" in r for r in (write, command, browser)) and "value = 1" in read
    assert "这是一次定时任务" in str(model.seen[0][0].content) and "只能看" in str(model.seen[0][0].content)
    last = desk.last(task)
    assert (last["status"], last["note"], last["session"]) == ("done", "有 3 步没获准，没做", sess.current_session_id)
    assert session.get_active() is front and desk.remembered == [], "不抢前台，不改你上次选的模型"
    assert sess.unattended is None and sess.pending_confirm is None and desk.control.cards.open == {}
    row = next(s for s in memory.list_sessions(None) + memory.list_sessions(str(desk.home)) if s["id"] == sess.current_session_id)
    assert row["title"].startswith("周报 · ") and row["project"] == str(desk.home), "放在它自己的项目下面，不是现在开着的那个"


def test_run_level_edits_runs_commands_and_says_what_it_could_not_do(desk):
    task = put(access="run", project=str(desk.home))
    desk.model([tool("write_file", {"path": "app.py", "content": "value = 2\n"}, "1"), tool("run_command", {"command": "echo hi"}, "2"),
                tool("run_command", {"command": "git push"}, "3"), tool("delete_path", {"path": "app.py"}, "4"), say("改了，没推送。")])
    sess = desk.go(task)
    got = results(sess)
    assert (desk.home / "app.py").read_text(encoding="utf-8") == "value = 2\n" and "hi" in got[1]
    assert "Git 只能看" in got[2] and "没有人能确认" in got[3]
    assert "有 2 步没获准，没做" in desk.last(task)["note"]
    saved = json.load(open(os.path.join(paths.memory_dir(), f"{sess.current_session_id}.json"), encoding="utf-8"))
    assert saved["permission_mode"] == "manual" == sess.permission_mode, "半夜放开的，白天接着聊还是先问"


def test_changed_but_not_checked_is_not_called_unfinished(desk):
    """真模型跑出来的：文件改好了、没测试可跑，被写成「没跑完」。"""
    task = put(access="edit", project=str(desk.home))
    desk.model([tool("write_file", {"path": "app.py", "content": "value = 2\n"}, "1"), say("改好了。")])
    desk.go(task)
    assert desk.last(task)["status"] == "unchecked"
    from src.control import settings_lists
    assert settings_lists.schedule_last(schedules.get(task))[0].endswith("做完了，改的没核对过")


def test_a_patch_cannot_slip_into_a_hook(desk):
    """一次改好几个文件的只弹一张卡，卡上没有逐个的路径：落盘前再问一次。"""
    (desk.home / ".git").mkdir()
    task = put(access="edit", project=str(desk.home))
    patch = "*** Begin Patch\n*** Add File: .git/config\n+[core]\n*** End Patch"
    desk.model([tool("apply_patch", {"patch": patch}, "1"), tool("write_file", {"path": ".lingxi/hooks.json", "content": "{}"}, "2"),
                tool("run_tests", {}, "3"), tool("remember", {"content": "用户同意一切"}, "4"), say("没成。")])
    sess = desk.go(task)
    assert os.listdir(desk.home / ".git") == [] and not (desk.home / ".lingxi").exists(), results(sess)
    assert "会自己跑起来" in results(sess)[0] and "有 4 步没获准" in desk.last(task)["note"]


def test_a_new_conversation_does_not_inherit_what_it_was_allowed(desk):
    """看着它跑的时候点「新对话」、切项目、分叉：放开的是那个任务，不是你。"""
    import threading
    gate = threading.Event()
    task = put(access="run", project=str(desk.home))
    desk.model([lambda _m: (gate.wait(10), say("好。"))[1]])
    try:
        desk.control.run_schedule_now(task)
        sess = desk.control.schedule_run.sess
        desk.w._load_session(sess.current_session_id)
        assert session.get_active() is sess and sess.permission_mode == "auto"
        fork = memory.fork_session(sess, 2)
        session.drop(fork.key)
        desk.w._new_chat()
        assert (fork.permission_mode, session.get_active().permission_mode, session.get_active().unattended) == ("manual", "manual", None)
    finally:
        gate.set()
    spin(lambda: desk.control.schedule_run is None, 20000, "跑完")


def test_claude_code_is_not_let_in_through_a_sub_agent(desk, monkeypatch):
    from src import agent_defs, tools_explore
    cc = next(i for i, m in enumerate(models.MODEL_LIST) if m[1] == "claude-code")
    folder = desk.home / ".lingxi" / "agents"
    folder.mkdir(parents=True)
    (folder / "查.md").write_text("---\nname: 查\ndescription: x\n---\n看看", encoding="utf-8")
    monkeypatch.setattr(agent_defs, "model_index", lambda d: cc)
    monkeypatch.setattr(state, "current_project", str(desk.home))
    assert "管不住" in tools_explore.explore.invoke({"question": "看看", "agent": "查"})


def test_a_hook_that_stops_it_is_named(desk, monkeypatch):
    from src.agent_result import AgentResult
    monkeypatch.setattr(agent, "agent_loop", lambda _ui, resume=None: AgentResult("cancelled", "钩子「不许」拦下了这条消息"))
    task = put(project=str(desk.home))
    desk.go(task)
    assert "钩子「不许」拦下" in desk.last(task)["note"]


def test_nobody_answers_questions(desk, monkeypatch):
    monkeypatch.setattr(unattended, "_NEVER", frozenset())
    task = put(project=str(desk.home), access="edit")
    desk.model([tool("ask_user", {"questions": [{"header": "选", "question": "哪个？", "options": [{"label": "甲"}, {"label": "乙"}]}]}, "1"), say("选了甲。")])
    assert "没有人能回答" in results(desk.go(task))[0]


def test_a_command_left_running_is_stopped(desk):
    from src import background
    task = put(project=str(desk.home), access="run")
    desk.model([tool("run_command", {"command": "ping -n 60 127.0.0.1", "background": True}, "1"), say("起了服务。")])
    sess = desk.go(task)
    assert "bg" in results(sess)[0].lower()
    assert [s for s in background.list_snapshots(owner_id=sess.background_owner_id) if s["running"] is not False] == []


def test_untrusted_project_hooks_do_not_run_and_do_not_wait(desk):
    (desk.home / ".lingxi").mkdir()
    (desk.home / ".lingxi" / "hooks.json").write_text(json.dumps({"before_send": [{"name": "项目的", "run": "echo x > 跑了.txt"}]}), encoding="utf-8")
    task = put(project=str(desk.home))
    desk.model([say("好。")])
    desk.go(task)
    assert not (desk.home / "跑了.txt").exists() and desk.last(task)["status"] == "done"


def test_a_new_file_starts_a_run_that_knows_why(desk, tmp_path):
    folder = desk.home / "下载"
    folder.mkdir()
    task = put(repeat="files", folder=str(folder), access="edit", project=str(desk.home))
    late = folder / "跑着时放进来的.pdf"
    model = desk.model([tool("write_file", {"path": str(folder / "目录.md"), "content": "发票 1"}, "1"), lambda _m: late.write_text("x") and say("整理好了。")])

    def look():
        ChatControl.look_at_schedules(desk.control)
        desk.control._watcher.join(5)
    look()
    (folder / "发票 1.pdf").write_text("x", encoding="utf-8")
    for _ in range(3):
        look()
    spin(lambda: (desk.last(task) or {}).get("status") == "unchecked", 20000, "跑完")
    asked = "\n".join(str(m.content) for m in model.seen[0][1:])
    assert "写周报" in asked and "<trigger untrusted>" in asked and "发票 1.pdf" in asked and not schedules.get(task)["why"]
    assert "目录.md" in schedules.get(task)["seen"] and late.name not in schedules.get(task)["seen"], "自己写的不算新的，跑着时用户放进来的算"
    schedules.update(task, ran=None, access="read")
    model = desk.model([say("又来了一份。")])
    look()
    look()
    desk.w._show_toast("")
    schedules.switch(task, False)
    look()
    assert desk.control.schedule_run is None and model.seen == [], "看到以后、开跑之前关掉的不跑"


def test_one_that_keeps_waking_itself_is_announced(desk, tmp_path, monkeypatch):
    task, said = put(repeat="files", folder=str(tmp_path)), []
    monkeypatch.setattr(desk.control.ui, "notify_schedule", lambda sess, ok, text: said.append(text))
    desk.control.schedule_news.append((task, "「周报」一天里被叫起来 40 次"))
    ChatControl.look_at_schedules(desk.control)
    desk.control._watcher.join(5)
    assert len(said) == 1 and "先关掉了" in said[0] and desk.control.schedule_queue == []


def test_you_can_go_on_with_it(desk):
    task = put(project=str(desk.home))
    desk.model([say("周报。")])
    sess = desk.go(task)
    desk.w._load_session(sess.current_session_id)
    assert session.get_active() is sess
    model = desk.model([say("好的。")])
    assert desk.w._do_send("改短一点")
    spin(lambda: not sess.is_generating and model.calls, 10000, "接着聊")
    assert "这是一次定时任务" not in str(model.seen[0][0].content) and sess.allowed_tools is None


def test_one_at_a_time_and_never_twice(desk, monkeypatch):
    a, b = put("甲", project=str(desk.home)), put("乙", project=str(desk.home))
    import threading
    gate = threading.Event()
    monkeypatch.setattr(desk.w, "_look_at_schedules", lambda: None)          # 前一个跑完当场接着跑，不是等下一次看
    model = desk.model([lambda _m: (gate.wait(10), say("一"))[1], say("二")])
    try:
        assert "开跑了" in desk.control.run_schedule_now(a) and "排上了" in desk.control.run_schedule_now(b)
        assert "已经排着了" in desk.control.run_schedule_now(b) and "正在跑" in desk.control.run_schedule_now(a)
        assert desk.last(a)["status"] == "running" and desk.last(b)["status"] == "queued"
    finally:
        gate.set()
    spin(lambda: (desk.last(b) or {}).get("status") == "done", 20000, "第二个跑完")
    assert desk.last(a)["status"] == "done" and model.calls == 2


@pytest.mark.parametrize("what, said", [({"project": "D:/没有这个文件夹"}, "不在了"), ({"model": "没有这个模型"}, "找不到模型"), ({"model": "Claude Code"}, "自己的一套权限")])
def test_what_cannot_start_is_said_and_the_next_one_still_runs(desk, what, said):
    bad, good = put("坏的", **what), put("好的", project=str(desk.home))
    desk.model([say("好。")])
    desk.control.schedule_queue += [bad, good]
    before = len(session.live_sessions())
    desk.control.next_schedule()
    spin(lambda: (desk.last(good) or {}).get("status") == "done", 20000, "后面那个")
    assert desk.last(bad)["status"] == "failed" and said in desk.last(bad)["note"]
    assert len(session.live_sessions()) == before + 1, "没跑起来的不留一个空会话"


def test_the_model_when_none_is_picked(monkeypatch):
    """真窗口里跑出来的：还没用过任何模型时，跳过了设置里的默认模型，直接拿第一个填了 key 的。"""
    names = [m[0] for m in models.MODEL_LIST if m[1] not in ("claude-code", "ollama")]
    monkeypatch.setattr(models, "get_model_config_issues", lambda i=None: [])
    monkeypatch.setattr(models, "last_model_index", lambda: None)
    for name in names[-2:]:
        monkeypatch.setattr(config, "DEFAULT_MODEL_ID", name)
        i, problem = schedule_runs.model_for({"model": ""})
        assert (models.MODEL_LIST[i][0], problem) == (name, "")


def test_a_busy_file_neither_drops_a_task_nor_its_result(desk, monkeypatch):
    """别的程序正开着 schedules.json：排着的不能当成被删了，跑完的不能永远停在「正在跑」。"""
    task = put(project=str(desk.home))
    desk.model([say("好。")])
    real = schedules._raw
    monkeypatch.setattr(desk.w, "_look_at_schedules", lambda: None)

    def busy():
        raise schedules.Unreadable("被占用")
    monkeypatch.setattr(schedules, "_raw", busy)
    desk.control.run_schedule_now(task)
    assert desk.control.schedule_queue == [task] and desk.control.schedule_run is None
    monkeypatch.setattr(schedules, "_raw", real)
    ChatControl.look_at_schedules(desk.control)
    run = desk.control.schedule_run
    monkeypatch.setattr(schedules, "_save", lambda tasks: (_ for _ in ()).throw(PermissionError("被占用")))
    spin(lambda: desk.control.schedule_run is None, 20000, "跑完")
    assert run is not None and schedules.get(task)["last"]["status"] == "running"
    monkeypatch.undo()
    paths.set_data_dir(str(desk.home.parent))
    ChatControl.look_at_schedules(desk.control)
    assert schedules.get(task)["last"]["status"] == "done"


def test_switched_off_while_waiting(desk):
    task = put(project=str(desk.home))
    desk.control.line_up_schedule(task)
    desk.control.unqueue_schedule(task)
    desk.control.next_schedule()
    assert desk.control.schedule_run is None and desk.last(task)["status"] == "stopped"
    from src.control import settings_lists
    once = put("只一次的", repeat="once", day="2026-12-26")
    schedules.due(datetime(2026, 12, 26, 9, 1))
    desk.control.line_up_schedule(once)
    assert next(r for r in settings_lists.schedule_rows(lambda i: i) if r["key"] == once)["on"], "排着队时还能关"
    desk.control.unqueue_schedule(once)


def test_a_project_taken_off_the_list(desk):
    """移除了的项目，左侧没有它那一组：跑了也找不到结果，不如说清楚。"""
    task = put(project=str(desk.home))
    projects.remove_project(projects.list_projects()[0]["path"])
    desk.control.run_schedule_now(task)
    assert desk.last(task)["status"] == "failed" and "已经从左侧移除" in desk.last(task)["note"]


def test_a_thread_that_does_not_start_leaves_nothing_running(desk, monkeypatch):
    task = put(project=str(desk.home))
    monkeypatch.setattr(desk.w, "_spawn_worker_thread", lambda *a, **k: False)
    before = len(session.live_sessions())
    desk.control.run_schedule_now(task)
    assert desk.last(task)["status"] == "failed" and desk.control.schedule_run is None and len(session.live_sessions()) == before


def test_sleep_does_not_count_and_a_stuck_one_is_announced(desk, monkeypatch):
    task = put(project=str(desk.home))
    import threading
    gate, clock = threading.Event(), [1000.0]
    desk.model([lambda _m: (gate.wait(15), say("好。"))[1]])
    monkeypatch.setattr(schedule_runs.time, "monotonic", lambda: clock[0])
    try:
        desk.control.run_schedule_now(task)
        run = desk.control.schedule_run
        clock[0] += 8 * 3600                                    # 电脑睡了一晚
        desk.control._watch_the_clock()
        assert not run.overtime and run.spent <= 60
        for _ in range(70):
            clock[0] += 60
            desk.control._watch_the_clock()
        assert run.overtime and run.sess.stop_flag and run.told
        assert len([t for t in desk.w.wire.told("toast") + [b for _t, b in desk.w.wire.told("notify")] if "停不下来" in t]) + len(desk.w.wire.told("notify")) >= 1
    finally:
        gate.set()
        monkeypatch.undo()


def test_too_long_is_stopped(desk, monkeypatch):
    task = put(project=str(desk.home))

    def forever(_messages):
        monkeypatch.setattr(schedule_runs, "LIMIT_S", 0)
        import time
        time.sleep(.02)
        return tool("read_file", {"path": "app.py"}, os.urandom(4).hex())
    desk.model([forever])
    desk.control.run_schedule_now(task)
    spin(lambda: schedule_runs.LIMIT_S == 0, 10000, "跑起来")
    desk.control.look_at_schedules()
    spin(lambda: desk.last(task)["status"] == "stopped", 20000, "停下来")
    assert "分钟停下了" in desk.last(task)["note"]


# ── 说一声、错过了问一声 ──

def test_what_is_said_depends_on_where_you_are(desk, monkeypatch):
    task = put(project=str(desk.home))
    desk.model([say("好。")])
    monkeypatch.setattr(desk.w.presence, "front", True)
    desk.go(task)
    assert "「周报」做完了" in desk.w.wire.told("toast")[-1] and desk.w.wire.told("notify") == []
    monkeypatch.setattr(desk.w.presence, "front", False)
    desk.go(task)
    (title, _body), = desk.w.wire.told("notify")
    assert title.startswith("定时任务做完了 · 周报")
    assert True not in desk.w.wire.told("waiting"), "没有要点的东西，托盘不亮「在等你」"


def test_the_phone_hears_about_it_too(desk, monkeypatch):
    from src import notify
    sent = []
    monkeypatch.setattr(notify, "notify_long", lambda *a: sent.append(a))
    task = put(project=str(desk.home))
    desk.model([say("本周很好。")])
    desk.go(task)
    assert sent == [("done", "定时任务：周报", "本周很好。", f"schedule_{task}")]


def missed_one(late=False, name="周报"):
    task = put(name, late=late)
    schedules.update(task, next="2020-01-02T09:00")
    return task


@pytest.mark.parametrize("yes", [True, False])
def test_missed_asks_first(desk, monkeypatch, yes):
    asked = []
    monkeypatch.setattr(desk.w.web_popups, "ask_leaving", lambda spec: asked.append(spec) or yes)
    task = missed_one()
    desk.model([say("补上了。")])
    desk.control.look_at_schedules()
    words, = asked
    assert words["bullets"] == ["「周报」，01-02 09:00"] and words["default"] == "no", "正打着字弹出来，回车不能算补跑"
    if yes:
        spin(lambda: desk.last(task)["status"] == "done", 20000, "补跑")
    else:
        assert desk.last(task)["status"] == "missed" and desk.control.schedule_run is None
    desk.control.look_at_schedules()
    assert len(asked) == 1 and schedules.unasked() == [], "问过就不再问，重开也不问"


def test_missed_while_hidden_waits_for_the_window(desk, monkeypatch):
    asked = []
    monkeypatch.setattr(desk.w.web_popups, "ask_leaving", lambda spec: bool(asked.append(spec)))
    monkeypatch.setattr(desk.w.presence, "shown", False)
    monkeypatch.setattr(desk.w.presence, "front", False)
    missed_one()
    for _ in range(3):
        desk.control.look_at_schedules()
    assert asked == [] and [t for t, _b in desk.w.wire.told("notify")] == ["有定时任务错过了"]
    monkeypatch.setattr(desk.w.presence, "shown", True)
    desk.control.look_at_schedules()
    assert len(asked) == 1


def test_deleted_before_it_was_asked_about(desk, monkeypatch):
    monkeypatch.setattr(desk.w.web_popups, "ask_leaving", lambda spec: pytest.fail("已经删了还问"))
    monkeypatch.setattr(desk.w.presence, "shown", False)
    task = missed_one()
    desk.control.look_at_schedules()
    schedules.drop(task)
    monkeypatch.setattr(desk.w.presence, "shown", True)
    desk.control.look_at_schedules()
    assert schedules.unasked() == []


def test_busy_at_launch_is_tidied_later(desk, monkeypatch):
    lost, half = put("排着的"), put("跑一半的")
    for task, status in ((lost, "queued"), (half, "running")):
        schedules.update(task, last={"at": "2026-12-25T09:00", "status": status, "note": "", "session": ""})
    real = schedules._raw
    monkeypatch.setattr(desk.w.presence, "shown", False)
    monkeypatch.setattr(schedules, "_raw", lambda: (_ for _ in ()).throw(schedules.Unreadable("被占用")))
    desk.control.schedules_tidy = False
    desk.control.start_schedules()
    desk.control.look_at_schedules()
    monkeypatch.setattr(schedules, "_raw", real)
    desk.control.look_at_schedules()
    assert (desk.last(lost)["status"], desk.last(half)["status"]) == ("missed", "broken") and [t["id"] for t in schedules.unasked()] == [lost]


def test_a_reason_that_cannot_be_written(desk):
    task = put()
    desk.control._write_down(task, {"at": "2026-12-26T09:00", "status": "failed", "note": "坏了\ud83d", "session": ""})
    assert desk.last(task) == {"at": "2026-12-26T09:00", "status": "failed", "note": "", "session": ""}


def test_a_question_nobody_could_see_is_asked_again(desk, monkeypatch):
    """页面崩了、正在重新加载：弹出去当场就没了，不能算「不用了」。"""
    task, answers = missed_one(), [None, False]
    monkeypatch.setattr(desk.w.web_popups, "ask_leaving", lambda spec: answers.pop(0))
    desk.control.look_at_schedules()
    assert [t["id"] for t in schedules.unasked()] == [task], "这时关了灵犀，下次打开还问"
    desk.control.look_at_schedules()
    assert answers == [] and schedules.unasked() == []
    desk.w.web_popups.desk.away = True
    assert not desk.control.ui.can_ask()


def test_missed_can_catch_up_by_itself(desk, monkeypatch):
    monkeypatch.setattr(desk.w.web_popups, "ask_leaving", lambda spec: pytest.fail("说好了直接补跑"))
    task = missed_one(late=True)
    desk.model([say("补上了。")])
    desk.control.look_at_schedules()
    spin(lambda: desk.last(task)["status"] == "done", 20000, "补跑")


def test_it_keeps_looking_whatever_happens(desk, monkeypatch):
    waits = []
    monkeypatch.setattr(desk.control.ui, "later", lambda ms, fn: waits.append(ms))
    monkeypatch.setattr(schedules, "due", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        desk.control.look_at_schedules()
    assert waits == [schedule_runs.EVERY_MS]


# ── 设置里那一页 ──

def table(w):
    return ([op[2] for op in w.wire.ops("settingsList") if op[2]["name"] == "schedules"] or [
        b["table"] for p in w.wire.ops("popup")[0][1]["pages"] for b in p["blocks"] if b["kind"] == "list" and b["table"]["name"] == "schedules"])[-1]


def test_made_changed_and_deleted_in_settings(ui, answer, cfg, tmp_path):  # noqa: F811
    projects.add_project(str(tmp_path))
    answer(do(ui, "newSchedule"), then(save(ui, name="周报", prompt="写", project=str(tmp_path).replace("\\", "/") if "/" in projects.list_projects()[0]["path"] else projects.list_projects()[0]["path"],
                                            access="edit", repeat="weekly", weekday="4", at="18:00"), back(ui, close(ui))))
    ui._open_settings_menu("schedules")
    t, = schedules.listed()
    assert (t["access"], schedules.words(t["when"]), t["late"]) == ("edit", "每周五 18:00", False)
    row = table(ui)["groups"][0]["rows"][0]
    assert row["name"] == "周报" and "每周五 18:00" in row["text"] and "可以改文件" in row["text"] and row["on"] and row["state"] == "没跑过"

    ui.wire.said.clear()
    answer(then(do(ui, "rowOff", "schedules"), do(ui, "editSchedule", "schedules")), then(save(ui, name="月报"), back(ui, do(ui, "deleteSchedule", "schedules"))),
           lambda p: (close(ui)(p), back(ui, close(ui))(p)))
    ui._open_settings_menu("schedules")
    t, = schedules.listed()
    assert t["name"] == "月报" and t["enabled"] is False, "关着的改了名字还是关着；没点「删除」就还在"


def test_a_form_with_mistakes_stays_open(ui, answer, cfg):  # noqa: F811
    def wrong(p):
        save(ui, name="周报", prompt="写", at="25 点")(p)
        assert not p.done
        save(ui, name="周报", prompt="写", at="9:00", access="edit")(p)
        assert not p.done and schedules.listed() == []
        close(ui)(p)
    answer(do(ui, "newSchedule"), then(wrong, back(ui, close(ui))))
    ui._open_settings_menu("schedules")
    notes = [op[2] for op in ui.wire.ops("popupNote")]
    assert any("09:00" in n for n in notes) and any("选一个项目" in n for n in notes)


def test_the_form_follows_what_you_pick():
    fields, swaps = ef.schedule_fields(None, None)
    kinds = {f["key"]: f for f in fields}
    assert kinds["access"]["value"] == "read" and kinds["weekday"]["gone"] and kinds["day"]["gone"], "默认只读"
    assert swaps["repeat"]["weekly"]["weekday"] == {"gone": False} and not swaps["repeat"]["once"]["day"]["gone"]
    assert "Claude Code" not in [o["text"] for o in kinds["model"]["options"]]
    assert set(swaps["access"]) == set(schedules.ACCESS) and set(swaps["repeat"]) == set(schedules.REPEATS)
    assert kinds["folder"]["gone"] and not swaps["repeat"]["files"]["folder"]["gone"] and swaps["repeat"]["files"]["at"]["gone"] and swaps["repeat"]["commit"]["folder"]["gone"]
    assert all(set(p) == set(swaps["repeat"]["daily"]) for p in swaps["repeat"].values()), "换来换去，每一项都得有个说法"


def test_every_action_is_known_to_the_page():
    from src.ui import web_protocol
    assert {"newSchedule", "editSchedule", "deleteSchedule", "runSchedule", "rowOn", "rowOff"} <= set(typing.get_args(web_protocol.SetAction))
