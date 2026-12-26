"""schedule_task（src/tools_schedule.py）：在对话里建、改、删定时任务。经过 streaming._execute_tool，和真的一样先弹卡。"""
from datetime import datetime, timedelta

import pytest

from src import permission_modes as pm
from src import run_records, schedules, session, state, streaming, tools, unattended
from src import tools_schedule as T
from src.control import card_view
from test_schedules import NOON, Still, apart, commit, repo  # noqa: F401
from test_tools_fs import workspace  # noqa: F401


class Card:
    """假的确认界面：判定走真的 check_command，看哪种模式会不问就过。"""
    def __init__(self, yes=True, meanwhile=None):
        self.yes, self.meanwhile, self.seen = yes, meanwhile, []

    def show_message(self, *a):
        pass

    def confirm_command(self, text, kind="", tool=""):
        if pm.check_command(session.current_session(), text, kind=kind, tool=tool).allowed:
            return True, ""
        self.seen.append(text)
        assert kind == pm.KIND_SCHEDULE and text, "空白的卡不能拿去问人"
        if self.meanwhile:
            self.meanwhile()
        return self.yes, "" if self.yes else "先不要"


@pytest.fixture
def do(workspace, apart, monkeypatch):  # noqa: F811
    """do(参数…) → (结果, 卡上写的)；卡是 do.card。"""
    monkeypatch.setattr(T, "datetime", Still)

    def go(**args):
        go.card.seen.clear()
        monkeypatch.setattr(state, "ui_ref", go.card)
        sess = session.current_session()
        sess.active_run_id = "run-schedule"
        streaming._execute_tool({"name": "schedule_task", "args": args, "id": "c1"}, go.card)
        return str(sess.chat_history[-1].content), go.card.seen[0] if go.card.seen else ""
    go.card = Card()
    return go


DAILY = {"action": "create", "name": "提交小结", "prompt": "看昨天的提交，写三句话小结。", "repeat": "daily", "at": "9:05"}


def test_made_in_a_chat(do, workspace):  # noqa: F811
    out, card = do(**DAILY)
    (t,) = schedules.listed()
    assert (t["name"], t["prompt"], t["when"], t["access"], t["project"], t["enabled"], t["late"]) == ("提交小结", "看昨天的提交，写三句话小结。", {"repeat": "daily", "at": "09:05"}, "read", str(workspace), True, False)
    for word in ("新建定时任务「提交小结」", "每天 09:05，下一次 2026-12-26 09:05", str(workspace), "只读——只看不动", "到点做什么：\n看昨天的提交，写三句话小结。", "下次打开灵犀时问你", "随时能在 设置 → 定时"):
        assert word in card, word
    assert "⚠️" not in card and "建好了" in out and t["id"] in out and "下次 2026-12-26 09:05" in out


@pytest.mark.parametrize("args, want, said", [
    ({"repeat": "weekly", "day": "5", "at": "18:00"}, {"repeat": "weekly", "at": "18:00", "weekday": 4}, "每周五 18:00"),
    ({"repeat": "weekly", "day": "周日", "at": "18:00"}, {"repeat": "weekly", "at": "18:00", "weekday": 6}, "每周日"), ({"repeat": "weekly", "day": "星期天", "at": "18:00"}, {"repeat": "weekly", "at": "18:00", "weekday": 6}, "每周日"),
    ({"repeat": "weekly", "day": "Monday", "at": "18:00"}, {"repeat": "weekly", "at": "18:00", "weekday": 0}, "每周一"),
    ({"repeat": "monthly", "day": "31", "at": "08:00"}, {"repeat": "monthly", "at": "08:00", "day": 31}, "每月 31 号"), ({"repeat": "weekdays", "at": "08:00"}, {"repeat": "weekdays", "at": "08:00"}, "周一到周五"),
    ({"repeat": "once", "day": "2026-12-25", "at": "14:00"}, {"repeat": "once", "at": "14:00", "date": "2026-12-25"}, "下一次 2026-12-25 14:00"),
])
def test_when(do, args, want, said):
    _out, card = do(action="create", name="甲", prompt="乙", **args)
    assert schedules.listed()[0]["when"] == want and said in card


def test_when_something_happens(do, workspace):  # noqa: F811
    (workspace / "收件").mkdir()
    _out, card = do(action="create", name="收发票", prompt="登记", repeat="files", folder="收件", match="*.pdf", access="edit")
    assert schedules.listed()[0]["when"] == {"repeat": "files", "folder": str(workspace / "收件"), "match": "*.pdf"}
    assert "「收件」里有新文件时（*.pdf）" in card and str(workspace / "收件") in card and "每跑一次都要花模型的钱" in card and "没有人看着" in card and "到点时没开着" not in card
    repo(workspace)
    commit(workspace)
    out, card = do(action="create", name="看提交", prompt="评审", repeat="commit")
    assert "有新提交时" in card and "有事时跑" in out


@pytest.mark.parametrize("args, said", [
    ({}, "repeat 没写"), ({"repeat": "daily"}, "几点要写成 09:00"), ({"repeat": "daily", "at": "25:00"}, "几点要写成"), ({"repeat": "weekly", "at": "9:00"}, "day 写 1 到 7"), ({"repeat": "weekly", "at": "9:00", "day": "8"}, "day 写 1 到 7"),
    ({"repeat": "monthly", "at": "9:00"}, "1 到 31"), ({"repeat": "once", "at": "9:00", "day": "明天"}, "2026-12-31 这样"), ({"repeat": "once", "at": "09:00", "day": "2026-12-25"}, "已经过了，现在是 2026-12-25 12:00"),
    ({"repeat": "files"}, "folder 没写"), ({"repeat": "files", "folder": "没有"}, "看不了"), ({"repeat": "commit"}, "不是 Git 仓库"), ({"repeat": "daily", "at": "9:00", "name": " "}, "名字和要做的事"),
])
def test_filled_in_wrong_is_not_asked_about(do, args, said):
    out, card = do(**{"action": "create", "name": "甲", "prompt": "乙", **args})
    assert said in out and card == "" and schedules.listed() == [], "填得不对让模型改，不拿去问用户"


def test_without_a_project(do, monkeypatch):
    monkeypatch.setattr(session, "current_project", lambda: None)
    _out, card = do(**DAILY)
    assert "无项目" in card and schedules.listed()[0]["project"] is None
    out, card = do(**{**DAILY, "access": "edit"})
    assert "得选一个项目" in out and card == ""


@pytest.mark.parametrize("prompt, file", [
    ("把文件名和日期登记到 台账.md 里", "台账.md"), ("在台账.md 中追加一行记录", "台账.md"), ("写一份周报，存成 docs/周报.md", "周报.md"), ("汇总到 销售.xlsx", "销售.xlsx"), ("更新 CHANGELOG.md", "CHANGELOG.md"),
    ("看 README.md 写了什么，写三句话小结", ""), ("看昨天的提交，写一份小结", ""), ("看 a.py 和 b.py 改了什么", ""), ("到 example.com 看有没有更新", ""), ("读 report.md，写三句话", ""), ("同步到 example.com", ""),
])
def test_read_only_cannot_write_a_file(do, prompt, file):
    """真模型跑出来的：要登记到 台账.md，却选了只读，到时候写不进去。"""
    card = do(**{**DAILY, "prompt": prompt})[1]
    assert (f"要往 {file} 里写，可是「只读」写不了" in card) if file else "写不了文件" not in card
    assert "写不了文件" not in do(**{**DAILY, "prompt": prompt, "access": "edit"})[1]


@pytest.mark.parametrize("prompt, warns", [("登记完以后删除这个 PDF", True), ("清空 out 文件夹", True), ("登记文件名，不要删除 PDF", False), ("看有没有人删过文件", False), ("别删掉原文件", False), ("then delete it", True)])
def test_deleting_is_pointed_out(do, prompt, warns):
    """真模型爱自己加一句「登记完删掉」：定时任务里删除做不成，也多半不是用户要的。"""
    assert ("里面写着要删东西" in do(**{**DAILY, "prompt": prompt})[1]) is warns


def test_no_nagging_when_only_switching(do, workspace):  # noqa: F811
    do(action="create", name="登记", prompt="登记到 台账.md，完了删除 PDF", repeat="files", folder=str(workspace), access="read")
    assert do.card.seen[0].count("⚠️") == 3
    task = schedules.listed()[0]["id"]
    assert "⚠️" not in do(action="update", task_id=task, enabled=False)[1] and "⚠️" not in do(action="update", task_id=task, name="改名")[1]
    assert do(action="update", task_id=task, access="edit")[1].count("⚠️") == 2


def test_saying_no(do):
    do.card.yes = False
    out, _card = do(**DAILY)
    assert "已拒绝" in out and "先不要" in out and schedules.listed() == []


@pytest.mark.parametrize("mode", ["manual", "accept_edits", "auto", "bypass"])
def test_asked_whatever_the_mode(do, mode):
    """建一次以后一直在跑：跳过权限确认的时候也问，也不能记住。"""
    sess = session.current_session()
    sess.permission_mode = mode
    _out, card = do(**DAILY)
    assert card and not pm.check_command(sess, card, kind=pm.KIND_SCHEDULE).remember_key
    holder = {"kind": pm.KIND_SCHEDULE, "remember_key": ""}
    assert card_view.remember_target("command", (card,), holder) is None


def test_what_is_changed_is_on_the_card(do):
    do(**DAILY)
    task = schedules.listed()[0]["id"]
    schedules.update(task, model="别的模型", last={"at": "2026-12-25T09:00", "status": "done", "note": "", "session": ""})
    out, card = do(action="update", task_id=task, at="18:30", access="edit")
    t = schedules.get(task)
    assert (t["when"], t["access"], t["name"], t["model"], t["last"]["status"]) == ({"repeat": "daily", "at": "18:30"}, "edit", "提交小结", "别的模型", "done"), "没说要改的都留着"
    assert "什么时候：每天 09:05\n    改成 → 每天 18:30" in card and "改成 → 可以改文件" in card and "没有人看着" in card and "名字：" not in card and "写三句话" not in card and "改好了" in out
    _out, card = do(action="update", task_id=task, prompt="改成写五句。")
    assert "到点做什么，改成：\n改成写五句。" in card and schedules.get(task)["prompt"] == "改成写五句。" and "没有人看着" in card, "能改文件的，要做的事变了也提醒"
    do(action="update", task_id=task, repeat="weekly", day="3")
    assert schedules.get(task)["when"] == {"repeat": "weekly", "at": "18:30", "weekday": 2}
    do(action="update", task_id=task, at="07:00")
    assert schedules.get(task)["when"] == {"repeat": "weekly", "at": "07:00", "weekday": 2}
    out, card = do(action="update", task_id=task, at="07:00")
    assert "和现在的一样" in out and card == ""


def test_changing_only_the_time_or_the_pattern(do, workspace):  # noqa: F811
    do(action="create", name="月报", prompt="写", repeat="monthly", day="15", at="08:00")
    (month,) = schedules.listed()
    do(action="update", task_id=month["id"], at="10:00")
    assert schedules.get(month["id"])["when"] == {"repeat": "monthly", "at": "10:00", "day": 15}
    do(action="create", name="收发票", prompt="登记", repeat="files", folder=str(workspace))
    files = schedules.listed()[1]["id"]
    do(action="update", task_id=files, match="*.pdf")
    assert schedules.get(files)["when"] == {"repeat": "files", "folder": str(workspace), "match": "*.pdf"}
    do(action="create", name="一次", prompt="看", repeat="once", day="2026-12-30", at="08:00")
    once = schedules.listed()[2]["id"]
    do(action="update", task_id=once, at="10:00")
    assert schedules.get(once)["when"] == {"repeat": "once", "at": "10:00", "date": "2026-12-30"}
    out, card = do(action="update", task_id=month["id"], repeat="files")
    assert "folder 没写" in out and card == "", "换了一种，原来的那几项不能混进来"


def test_switching_off_and_deleting(do):
    do(**{**DAILY, "repeat": "once", "day": "2026-12-25", "at": "14:00"})
    task = schedules.listed()[0]["id"]
    schedules.update(task, when={"repeat": "once", "at": "09:00", "date": "2026-12-01"})
    out, card = do(action="update", task_id=task, enabled=False)
    assert "开关：开着\n    改成 → 关着" in card and not schedules.get(task)["enabled"] and "现在关着" in out, "过了时间的也关得掉"
    out, card = do(action="update", task_id=task, enabled=True)
    assert "已经过了" in out and card == ""
    out, card = do(action="delete", task_id=task)
    assert "删除定时任务「提交小结」" in card and "看昨天的提交" in card and "以前跑过的对话还在" in card and "删掉了" in out and schedules.listed() == []
    out, card = do(action="delete", task_id=task)
    assert "没有编号是" in out and card == ""


def test_a_false_written_as_a_word(do):
    """真模型会写 "false"：卡上不能当成开着。"""
    do(**DAILY)
    task = schedules.listed()[0]["id"]
    _out, card = do(action="update", task_id=task, enabled="false")
    assert "开关：开着\n    改成 → 关着" in card and not schedules.get(task)["enabled"]
    out, card = do(action="update", task_id=task, enabled="也许")
    assert schedules.get(task)["enabled"] is False, "认不出来的什么都不做"


def test_only_what_was_given_is_passed_on():
    assert streaming._as_called("create_pr", {"title": "t", "body": "b", "draft": "false"}) == {"title": "t", "body": "b", "draft": False}
    assert streaming._as_called("schedule_task", {"action": "没有这个"}) == {"action": "没有这个"} and streaming._as_called("没有的工具", {"a": 1}) == {"a": 1}


def test_changed_in_settings_while_it_was_asked(do):
    do(**DAILY)
    task = schedules.listed()[0]["id"]
    do.card = Card(meanwhile=lambda: schedules.update(task, access="run"))
    out, _card = do(action="update", task_id=task, at="18:30")
    assert "和确认卡上写的不一样了" in out and schedules.get(task)["when"]["at"] == "09:05"
    do.card = Card(meanwhile=lambda: schedules.drop(task))
    out, _card = do(action="delete", task_id=task)
    assert "没有编号是" in out


def test_not_without_a_card(workspace, apart):  # noqa: F811
    """绕过确认卡直接叫它：不做。"""
    assert "没有做" in T.schedule_task.invoke(DAILY) and schedules.listed() == []
    assert T.confirmation(DAILY)[0] and T.confirmation({**DAILY, "at": "写错了"})[1]
    assert "没有做" in T.schedule_task.invoke(DAILY) and schedules.listed() == [], "后来那张没画出来，不能拿前一张顶"


def test_a_second_one_of_the_same_name(do):
    do(**DAILY)
    _out, card = do(**DAILY)
    assert "已经有一个同名的" in card and len(schedules.listed()) == 2


def test_what_there_is(do):
    out, card = do(action="list")
    assert "现在是 2026-12-25 12:00，周五" in out and "一个定时任务都没有" in out and card == ""
    do(**DAILY)
    task = schedules.listed()[0]["id"]
    schedules.update(task, last={"at": "2026-12-25T09:05", "status": "failed", "note": "", "session": ""})
    out, card = do(action="list")
    assert f"[{task}] 提交小结：每天 09:05" in out and "只读；开着；下次 2026-12-26 09:05；上次 2026-12-25 09:05 " in out and "到点做：看昨天的提交" in out and card == ""


def test_the_open_settings_page_follows(do, monkeypatch):
    told = []
    do.card.bridge = type("B", (), {"relist": type("R", (), {"emit": staticmethod(told.append)})})
    do(**DAILY)
    do(action="delete", task_id=schedules.listed()[0]["id"])
    assert told == ["schedules", "schedules"]


def test_a_full_disk_is_said(do, monkeypatch):
    monkeypatch.setattr(schedules, "_save", lambda tasks: (_ for _ in ()).throw(OSError(28, "满了")))
    assert "写不进去（满了）" in do(**DAILY)[0]


def test_nobody_to_ask(do, workspace, isolated_memory):  # noqa: F811
    child = session.Session()
    child.is_subagent = True
    session.bind_thread(child)
    try:
        assert "子 Agent 不能动定时任务" in streaming._no_one_to_ask("schedule_task", {"action": "create"}) and not streaming._no_one_to_ask("schedule_task", {"action": "list"})
    finally:
        session.unbind_thread()
    for access in schedules.ACCESS:
        assert "schedule_task" not in unattended.tools_for(access, list(tools.get_tool_map())), "半夜跑着的自己不能再建"
    assert "schedule_task" not in streaming.PLAN_MODE_READONLY_TOOLS and "schedule_task" not in streaming.PARALLEL_SAFE_TOOLS and run_records.needs_record("schedule_task") and "schedule_task" in tools.TOOL_DISPLAY_NAMES
    assert streaming.describe_tool_call("schedule_task", {"action": "create", "name": "周报"})[1] == "新建 周报"


def test_it_really_runs_when_the_time_comes(do):
    do(**DAILY)
    task = schedules.listed()[0]["id"]
    assert schedules.due(NOON) == ([], [])
    run, missed = schedules.due(datetime(2026, 12, 26, 9, 5) + timedelta(seconds=30))
    assert [t["id"] for t in run] == [task] and missed == [], "和在设置里建的一样到点就跑"
