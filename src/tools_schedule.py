"""schedule_task：在对话里建、改、删定时任务。跑的规矩在 schedules.py / unattended.py，这里只管把一句话变成一条、先给用户看。

- **每次都弹卡，跳过权限确认的模式也问，不能记住**：建一次，以后没人看着的时候一直在跑。卡上写全：什么时候、在哪个项目、准它做到哪一步、到点做的事原文。
- **做的就是卡上写的**：弹卡的时候算好记着（`_cards`），点了允许再算一遍，对不上（用户同时在设置里改了它）就不做。
- 填得不对不弹卡，直接告诉模型。
- 定时任务自己、子 Agent 不能用（unattended._NEVER、streaming._no_one_to_ask）：半夜没人点头，也不能越建越多。
"""
from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from typing import Literal

from langchain_core.tools import tool

from . import schedules, state, watches
from .paths import logger

_cards, _lock = {}, threading.Lock()             # 会话 → 卡上写的那份（_plan 的结果）
_DAYS = {**{w: i for i, w in enumerate(schedules.WEEK)}, "天": 6, **{str(i + 1): i for i in range(7)},
         **{w: i for i, w in enumerate("mon tue wed thu fri sat sun".split())}}
_CHANGES = ("name", "prompt", "when", "access", "late", "enabled")
_LABELS = {"name": "名字", "when": "什么时候", "access": "准它做什么", "late": "到点时没开着", "enabled": "开关"}
_ACCESS = {schedules.READ: "只读", schedules.EDIT: "可以改文件", schedules.RUN: "还可以跑命令"}


def _weekday(text) -> int:
    word = text.strip().lower().removeprefix("星期").removeprefix("周").removeprefix("礼拜")
    got = _DAYS.get(word, _DAYS.get(word[:3]))
    if got is None:
        raise ValueError("每周几？day 写 1 到 7（1 是周一）")
    return got


def _when(args, old) -> dict:
    """参数 → 什么时候。改的时候没给的照原来的。"""
    repeat = args.get("repeat") or old.get("repeat")
    if not repeat:
        raise ValueError("多久一次？repeat 没写")
    same = repeat == old.get("repeat")
    day = str(args.get("day") or "").strip()
    folder = str(args.get("folder") or "").strip()
    if folder and not os.path.isabs(folder):
        from . import session
        folder = os.path.join(session.current_project() or "", folder)
    if repeat == schedules.WEEKLY:
        weekday = _weekday(day) if day or not same else old["weekday"]
    else:
        weekday = 0
    if repeat == watches.FILES and not (folder or same):
        raise ValueError("看哪个文件夹？folder 没写")
    return schedules.make_when(repeat, str(args.get("at") or old.get("at") or ""), weekday=weekday, day=day or (str(old.get("day") or old.get("date") or "") if same else ""),
                               folder=folder or (old.get("folder", "") if same else ""), match=str(args.get("match") or (old.get("match", "") if same else "")))


def _plan(args) -> tuple:
    """(做什么, 编号, 原来的样子, 要变成的样子)。填得不对抛 ValueError，话直接给模型看。"""
    from . import session
    action, task_id = args.get("action"), str(args.get("task_id") or "").strip()
    if action == "create":
        when = _when(args, {})
        access = args.get("access") or schedules.READ
        new = {"name": str(args.get("name") or ""), "prompt": str(args.get("prompt") or ""), "when": when, "access": access, "late": bool(args.get("late")), "enabled": True,
               "project": session.current_project() or None, "model": ""}
        schedules.check(**_rest(new))
        return action, "", None, new
    if action not in ("update", "delete"):
        raise ValueError(f"action 写错了：{action!r}")
    old = schedules.get(task_id) if task_id else None
    if old is None:
        raise ValueError(f"没有编号是 {task_id!r} 的定时任务，先用 action=\"list\" 看有哪些")
    old = {k: old.get(k) for k in (*_CHANGES, "project", "model")}
    if action == "delete":
        return action, task_id, old, None
    new = {**old, **{k: args[k] for k in ("name", "prompt", "access") if args.get(k)}, **{k: bool(args[k]) for k in ("late", "enabled") if args.get(k) is not None}}
    if any(args.get(k) for k in ("repeat", "at", "day", "folder", "match")):
        new["when"] = _when(args, old["when"])
    if new == old:
        raise ValueError("和现在的一样，没有要改的")
    if _rest(new) != _rest(old) or new["enabled"]:       # 只是关掉一个过了时间的，不用管时间
        schedules.check(**_rest(new))
    return action, task_id, old, new


def _rest(values) -> dict:
    return {k: v for k, v in values.items() if k != "enabled"}


# ── 确认卡 ────────────────────────────────────────────

def _said(key, value) -> str:
    if key == "when":
        return schedules.words(value) + (f"（{value['folder']}）" if value.get("folder") else "")
    if key == "access":
        return f"{_ACCESS[value]}——{schedules.ACCESS_NOTES[value]}"
    if key == "late":
        return "下次打开灵犀时直接补跑一次" if value else "下次打开灵犀时问你要不要补跑"
    return ("开着" if value else "关着") if key == "enabled" else str(value)


def _place(project) -> str:
    return f"{os.path.basename(project.rstrip(chr(92) + '/')) or project}（{project}）" if project else "无项目"


def confirmation(args) -> tuple[str, str]:
    """(卡上写的, 弹不了的原因)。"""
    from . import session
    key = id(session.current_session())
    with _lock:
        _cards.pop(key, None)
    try:
        action, _id, old, new = made = _plan(args)
    except (ValueError, schedules.Unreadable) as e:
        return "", f"没有做：{e}"
    shown = new or old
    head = {"create": "新建", "update": "修改", "delete": "删除"}[action]
    lines = [f"将{head}定时任务「{' '.join(str((old or new)['name']).split())}」\n"]
    if action == "update":
        lines += [f"{_LABELS[k]}：{_said(k, old[k])}\n    改成 → {_said(k, new[k])}" for k in _CHANGES if k != "prompt" and new[k] != old[k]]
        lines.append(f"在哪个项目里：{_place(shown['project'])}")
    else:
        lines += [f"什么时候：{_said('when', shown['when'])}{_next(shown['when']) if action == 'create' else ''}", f"在哪个项目里：{_place(shown['project'])}", f"准它做什么：{_said('access', shown['access'])}"]
        if action == "create" and shown["when"]["repeat"] in schedules.CLOCKS:
            lines.append(f"到点时没开着：{_said('late', shown['late'])}")
    if action != "update" or new["prompt"] != old["prompt"]:
        lines.append(f"\n{'到点做什么' if action != 'update' else '到点做什么，改成'}：\n{shown['prompt'].strip()}")
    warn = []
    if action == "create" and any(t["name"] == " ".join(new["name"].split()) for t in schedules.listed()):
        warn.append("已经有一个同名的定时任务，这是再建一个")
    touched = new and (old is None or new["access"] != old["access"] or new["prompt"] != old["prompt"])          # 只是开关一下、改个时间，不重复提醒
    if touched and new["access"] == schedules.READ and (file := _writes(new["prompt"])):
        warn.append(f"看着是要往 {file} 里写，可是「只读」写不了文件。要写的话点拒绝，让它改成「可以改文件」")
    if touched and re.search(r"(?<![不别勿])(?<![不别勿]要)(?<![不别勿]能)(?:删除|删掉|删了|清空|移走|\bdelete\b|\bremove\b)", new["prompt"], re.I):
        warn.append("里面写着要删东西。没人看着的时候删除一律不让，做不成；不是你要的就点拒绝，让它去掉")
    if touched and new["access"] != schedules.READ:
        warn.append("到时候没有人看着，它做的事不会再一步一步问你")
    if new and new["when"]["repeat"] in watches.KINDS and (old is None or new["when"] != old["when"]):
        warn.append("有事就跑，两次之间至少隔 5 分钟，每跑一次都要花模型的钱")
    if warn:
        lines.append("\n" + "\n".join(f"⚠️ {w}" for w in warn))
    lines.append("\n" + ("以前跑过的对话还在。" if action == "delete" else "灵犀开着才跑，收在托盘里也算。随时能在 设置 → 定时 里改、关掉。") + "是否允许？")
    with _lock:
        _cards[key] = made
    return "\n".join(lines), ""


_FILE = r"[\w\-（）()]*[\w）)]\.(?!com\b|cn\b|org\b)[A-Za-z]{2,5}\b"
_WRITES = re.compile(rf"(?:写|存|保存|记|记录|登记|追加|添加|导出|汇总|更新|同步)(?:到|进|入|成|为)\s*[^，。；\n]{{0,12}}?({_FILE})|(?:生成|新建|修改|更新)\s*({_FILE})|(?<![\w\-（）()])({_FILE})\s*(?:(?:里|中|的末尾|末尾|后面)\s*)?(?:追加|添加|登记|写入|加一行|记一行)")


def _writes(prompt) -> str:
    """要做的事里像是要往哪个文件里写。没有是空串。"""
    m = _WRITES.search(prompt)
    return next((g for g in m.groups() if g), "").lstrip("在往到把向给") if m else ""


def _next(when) -> str:
    at = schedules.next_after(when, datetime.now()) if when["repeat"] in schedules.CLOCKS else None
    return f"，下一次 {at:%Y-%m-%d %H:%M}" if at else ""


# ── 工具 ──────────────────────────────────────────────

def _list() -> str:
    now = datetime.now()
    lines = [f"现在是 {now:%Y-%m-%d %H:%M}，周{schedules.WEEK[now.weekday()]}。" + ("定时任务：" if (tasks := schedules.listed()) else "一个定时任务都没有。")]
    for t in tasks:
        last = t.get("last") or {}
        lines.append(f"- [{t['id']}] {t['name']}：{_said('when', t['when'])}；{_place(t.get('project'))}；{_ACCESS[t['access']]}；{'开着' if t.get('enabled') else '关着'}"
                     + (f"；下次 {t['next'].replace('T', ' ')}" if t.get("enabled") and t.get("next") else "") + (f"；上次 {last['at'].replace('T', ' ')} {schedules.SAID.get(last['status'], '')}" if last else "；没跑过"))
        lines.append(f"  到点做：{' '.join(t['prompt'].split())[:200]}")
    return "\n".join(lines)


def _changed() -> None:
    bridge = getattr(getattr(state, "ui_ref", None), "bridge", None)
    if bridge is not None and hasattr(bridge, "relist"):
        bridge.relist.emit("schedules")          # 设置正开着的话，那张列表跟着变


@tool(parse_docstring=True)
def schedule_task(action: Literal["list", "create", "update", "delete"], task_id: str = "", name: str = "", prompt: str = "",
                  repeat: Literal["", "daily", "weekdays", "weekly", "monthly", "once", "commit", "files"] = "", at: str = "", day: str = "",
                  folder: str = "", match: str = "", access: Literal["", "read", "edit", "run"] = "", late: bool | None = None, enabled: bool | None = None) -> str:
    """看、建、改、删灵犀的定时任务：到点（或项目有新提交、文件夹里有新文件时）自动开一个新对话去做，做完通知用户。用户说「每天 / 每周 / 几点帮我……」「有新文件就……」时用。建、改、删会弹确认卡。

    Args:
        action: list 看有哪些（也告诉你现在几点）；create 新建；update 只改给了的几项；delete 删掉就没了。用户说「先关掉、停一停」是 update 加 enabled=false，不是 delete。
        task_id: 改、删哪一个，用 list 里的编号。
        name: 名字，几个字。
        prompt: 到点做什么。那时候看不到这次对话、没有人能回答，要写完整：看什么、做到什么程度、结果写成什么样。只写用户要的，别自己加删除、发送这类事；别写死今天的日期，写「前一天」「这一周」。
        repeat: 多久一次。commit 是当前项目有新提交时，files 是 folder 里有新文件时。
        at: 几点，24 小时制，如 "09:00"。
        day: weekly 写 1 到 7（1 是周一）；monthly 写几号；once 写日期，如 "2026-12-31"。
        folder: repeat 是 files 时看哪个文件夹。
        match: 只看哪些文件，如 "*.pdf | *.xlsx"，留空是全部。
        access: 准它做到哪一步，用够用的最低一档：read 只看不动，结果写在回复里（默认）；edit 能改当前项目里的文件，要往文件里记一行也得是它；run 再加跑命令。
        late: 到点时灵犀没开着，true 是下次打开直接补跑，不写是到时候问用户。
        enabled: 改的时候用：true 打开，false 关掉。
    """
    from . import session
    args = {"action": action, "task_id": task_id, "name": name, "prompt": prompt, "repeat": repeat, "at": at, "day": day, "folder": folder, "match": match, "access": access, "late": late, "enabled": enabled}
    try:
        if action == "list":
            return _list()
        with _lock:
            shown = _cards.pop(id(session.current_session()), None)
        made = _plan(args)
        if shown != made:
            return "没有做：和确认卡上写的不一样了（用户刚才在设置里改过它？）。先用 action=\"list\" 看现在的样子，再来一次"
        _action, task_id, old, new = made
        if action == "delete":
            schedules.drop(task_id)
            _changed()
            return f"删掉了：{old['name']}"
        got = schedules.put(**_rest(new), editing=task_id or None) if old is None or _rest(new) != _rest(old) else task_id
        if action == "update" and new["enabled"] != bool(schedules.get(got)["enabled"]):
            schedules.switch(got, new["enabled"])
        _changed()
        t = schedules.get(got)
        when = f"下次 {t['next'].replace('T', ' ')}" if t["enabled"] and t.get("next") else "有事时跑" if t["enabled"] else "现在关着"
        return f"{'建好了' if action == 'create' else '改好了'}：「{t['name']}」，{_said('when', t['when'])}，{_ACCESS[t['access']]}，{when}。编号 {got}。\n灵犀开着才跑（收在托盘里也算）；用户可以在 设置 → 定时 里看结果、改、关掉。"
    except (ValueError, schedules.Unreadable) as e:
        return f"没有做：{e}"
    except OSError as e:
        logger.warning("定时任务没存上", exc_info=True)
        return f"没有做：定时任务的文件写不进去（{e.strerror or e}）"
