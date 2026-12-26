"""四个编辑框：钩子、自己的命令、自定义模型、定时任务。有哪些框、选了这个那个怎么变、填的怎么变成一条。

存命令、存钩子的规矩在 slash_commands.save / hooks.save_hook，出错的原因留在框里说。
"""
import os
from datetime import datetime

from .. import hooks, models, projects, schedules, watches
from .. import slash_commands as sc
from . import form_view as fv
from .settings_form import PROTOCOLS, build_model

ONLY_MINE = "现在没有打开项目，只能存到我的"
SCOPE_WORDS = ("我的（所有项目）", "本项目")


def _scope(key, label, mine, project_value, chosen, has_project) -> dict:
    """存到我的还是本项目。没有打开项目时「本项目」灰着，交上来也不收。"""
    f = fv.pick(key, label, chosen, list(zip(SCOPE_WORDS, (mine, project_value))), "parts", note="" if has_project else ONLY_MINE)
    f["options"][1]["enabled"] = has_project
    return f


# ── 钩子 ─────────────────────────────────────────────────

_TOOL_MATCH = ("只对这些工具（留空 = 全部；多个用 | 隔开，Bash、Edit 这类 Claude Code 工具名和"
               " mcp__服务__工具 也认）", "run_command|mcp__github__.*")
_MATCH_LABELS = {
    hooks.PRE_TOOL_USE: _TOOL_MATCH,
    hooks.POST_TOOL_USE: _TOOL_MATCH,
    hooks.SESSION_START: ("只在这些时候（留空 = 都跑；startup 新会话、resume 接着以前的）", "startup"),
    hooks.SESSION_END: ("只在这些时候（留空 = 都跑；delete 删掉会话、exit 退出灵犀）", "exit"),
    hooks.PRE_COMPACT: ("只在这些时候（留空 = 都跑；auto 超长自动压、manual 用 /compact）", "manual"),
    hooks.AFTER_EDIT: ("只对这些文件（留空 = 全部；多个用 | 隔开）", "*.py"),
    hooks.BEFORE_COMMAND: ("只对这些命令（留空 = 全部；写命令开头，多个用 | 隔开）", "pip install*"),
}
# 每个时机一句：脚本怎么影响灵犀（选时机时显示在下面）
_EVENT_NOTES = {
    hooks.SESSION_START: "这次启动后会话第一次发消息时跑；打印的内容整个会话都给模型看",
    hooks.USER_PROMPT_SUBMIT: "退出码 2 拦下这条消息（不发给模型）；打印的内容这一轮给模型看",
    hooks.PRE_TOOL_USE: "退出码 2 = 不让调用（原因交给模型）；JSON 可回 allow / deny / ask，allow 不免确认卡",
    hooks.POST_TOOL_USE: "退出码 2 的错误输出、JSON 里的 additionalContext 追加到工具结果给模型看",
    hooks.PRE_COMPACT: "调模型写摘要之前跑，只做事（比如备份对话）",
    hooks.SUBAGENT_START: "打印的内容补进子 Agent 的任务",
    hooks.SUBAGENT_STOP: "退出码 2 让子 Agent 接着做（原因交给它），最多 2 次",
    hooks.STOP: "退出码 2 让灵犀接着做（原因交给它），最多 2 次",
    hooks.SESSION_END: "删掉会话、退出灵犀时跑，只做事",
    hooks.AFTER_EDIT: "旧写法：非 0 都算没通过，输出追加到工具结果；{file} 换成改的那个文件",
    hooks.BEFORE_COMMAND: "旧写法：退出码 2 拦下命令，在「调用工具前」之后跑",
    hooks.BEFORE_FINISH: "旧写法：这一轮改过文件才跑，非 0 都算没通过，交回修最多 2 次",
    hooks.BEFORE_SEND: "每次发给模型之前跑，打印的内容这次带给模型",
    hooks.AFTER_TURN: "旧写法：一轮结束后在后台跑，只做事",
}
_RUN_HINTS = {
    hooks.SESSION_START: "git status --short",
    hooks.USER_PROMPT_SUBMIT: "python .lingxi/hooks/check_prompt.py",
    hooks.PRE_TOOL_USE: "python .lingxi/hooks/guard.py",
    hooks.POST_TOOL_USE: "python .lingxi/hooks/after_tool.py",
    hooks.PRE_COMPACT: "python .lingxi/hooks/backup.py",
    hooks.SUBAGENT_START: "python .lingxi/hooks/subagent_rules.py",
    hooks.SUBAGENT_STOP: "pytest -q",
    hooks.STOP: "python .lingxi/hooks/still_todo.py",
    hooks.SESSION_END: "python ~/bin/notify.py",
    hooks.AFTER_EDIT: "ruff format {file}",
    hooks.BEFORE_COMMAND: "python .lingxi/hooks/no_global_pip.py",
    hooks.BEFORE_FINISH: "pytest -q",
    hooks.BEFORE_SEND: "git status --short",
    hooks.AFTER_TURN: "python ~/bin/notify.py",
}
HOOK_HINT = "脚本从标准输入拿到一段 JSON（和 Claude Code 一样）；退出码 0 通过、2 拦下（错误输出当原因）"
HOOK_EVENTS = [(f"{hooks.EVENT_LABELS[ev]}　{ev}", ev) for ev in hooks.EVENTS]
HOOK_WORDS = {"event": "什么时候跑", "name": "名字（列表里显示）", "name_hint": "格式化", "run": "运行", "timeout": "超时", "unit": "秒", "scope": "存到",
              "allow": "放行并提示", "block": "拦下"}


def hook_about(event) -> dict:
    """选了这个时机，别的框怎么变。拦不了的时机出错只记一行、照常往下走，「出错时拦下」对它没有意义。"""
    label, hint = _MATCH_LABELS.get(event, ("这个时机没有匹配：每次都跑", ""))
    can_block = event in hooks.ON_ERROR_EVENTS
    return {"note": _EVENT_NOTES.get(event, ""), "match_label": label, "match_hint": hint, "can_match": event in hooks.MATCH_EVENTS,
            "run_hint": _RUN_HINTS.get(event, ""), "can_block": can_block,
            "error_label": "脚本出错 / 超时时" if can_block else "脚本出错 / 超时时（这个时机拦不了，出错只记一行）"}


def build_hook(*, event, run, name, match, timeout, on_error, scope, enabled) -> hooks.Hook:
    """填的 → 一个钩子。超时不对抛 ValueError；命令空着、没有项目由 hooks.save_hook 说。"""
    text = timeout.strip()
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text[:9]) <= hooks.MAX_TIMEOUT:
        raise ValueError(f"超时要写 1 到 {hooks.MAX_TIMEOUT} 之间的秒数")
    return hooks.Hook(event=event, run=run.strip(), name=name.strip()[:hooks.NAME_MAX],
                      match=hooks._parse_match(match) if event in hooks.MATCH_EVENTS else (), timeout=int(text),
                      on_error=hooks.ON_ERROR_BLOCK if on_error == hooks.ON_ERROR_BLOCK and event in hooks.ON_ERROR_EVENTS else hooks.ON_ERROR_ALLOW,
                      enabled=enabled, scope=scope)


def hook_fields(project, editing) -> tuple[list, dict]:
    """(有哪些框, 选了哪个时机别的框怎么变)。"""
    h, w = editing, HOOK_WORDS
    has_project = bool(hooks.project_path(project))
    event = h.event if h else hooks.EVENTS[0]
    now = hook_about(event)
    in_project = has_project and (h is None or h.scope == hooks.SCOPE_PROJECT)
    fields = [
        fv.pick("event", w["event"], event, HOOK_EVENTS, note=now["note"]),
        fv.text("match", now["match_label"], " | ".join(h.match) if h else "", now["match_hint"], mono=True, off=not now["can_match"]),
        fv.text("name", w["name"], h.name if h else "", w["name_hint"]),
        fv.text("run", w["run"], h.run if h else "", now["run_hint"], mono=True),
        fv.text("timeout", w["timeout"], str(h.timeout if h else hooks.DEFAULT_TIMEOUT), unit=w["unit"]),
        fv.pick("on_error", now["error_label"], h.on_error if h else hooks.ON_ERROR_ALLOW,
                [(w["allow"], hooks.ON_ERROR_ALLOW), (w["block"], hooks.ON_ERROR_BLOCK)], "parts", off=not now["can_block"]),
        _scope("scope", w["scope"], hooks.SCOPE_MINE, hooks.SCOPE_PROJECT, hooks.SCOPE_PROJECT if in_project else hooks.SCOPE_MINE, has_project),
    ]
    swaps = {}
    for ev in hooks.EVENTS:
        a = hook_about(ev)
        swaps[ev] = {"event": {"note": a["note"]}, "match": {"label": a["match_label"], "hint": a["match_hint"], "off": not a["can_match"]},
                     "run": {"hint": a["run_hint"]}, "on_error": {"label": a["error_label"], "off": not a["can_block"]}}
    return fields, {"event": swaps}


def save_hook(values, project, editing) -> str:
    hook = build_hook(**values, enabled=editing.enabled if editing is not None else True)
    return hooks.save_hook(hook, values["scope"], project, replace=editing)


# ── 命令 ─────────────────────────────────────────────────

COMMAND_HINT = "内容里写 $ARGUMENTS，会换成命令后面打的字"


def command_fields(*, name="", description="", body="", source=sc.SOURCE_MINE, project=None) -> list:
    has_project = bool(sc.project_dir(project))
    return [
        fv.text("name", "名字（打 / 后面那段）", name, "review", mono=True),
        fv.text("description", "一句话说明（列表里显示）", description, "检查改动，只列问题不改代码"),
        fv.lines("body", "发出去的内容", body, "检查 $ARGUMENTS 这次的改动：……", 190, mono=True),
        _scope("source", "存到", sc.SOURCE_MINE, sc.SOURCE_PROJECT, sc.SOURCE_PROJECT if source == sc.SOURCE_PROJECT and has_project else sc.SOURCE_MINE, has_project),
    ]


# ── 定时任务 ──────────────────────────────────────────────

SCHEDULE_HINT = "灵犀开着才跑，收在托盘里也算"
_ACCESS_NOTES = {
    schedules.READ: "只看不动：读文件、查 Git 记录、搜网页。记住过的权限也不算，只有核对依赖漏洞例外",
    schedules.EDIT: "能改这个项目里的文件，命令只能跑你记住过的，不跑测试。删除、移动、改项目外的不行",
    schedules.RUN: "再加上命令和测试。删除、Git 提交和推送、发布、改系统设置的会拦下，但它自己写的脚本里做的拦不全：只交给信得过的活",
}
_ACCESS_PICKS = [("只读", schedules.READ), ("可以改文件", schedules.EDIT), ("还可以跑命令", schedules.RUN)]
_REPEATS = [("每天", schedules.DAILY), ("周一到周五（不管节假日）", schedules.WEEKDAYS), ("每周一次", schedules.WEEKLY), ("每月一次", schedules.MONTHLY),
            ("只一次", schedules.ONCE), ("项目有新提交时", watches.COMMIT), ("文件夹里有新文件时", watches.FILES)]
_DAY_LABELS = {schedules.MONTHLY: ("每月几号（没有这一天的月份算最后一天）", "1"), schedules.ONCE: ("哪一天", "2026-12-31")}


def _day_patch(repeat) -> dict:
    label, hint = _DAY_LABELS.get(repeat, ("哪一天", ""))
    return {"label": label, "hint": hint, "gone": repeat not in _DAY_LABELS}


def _when_patches(repeat) -> dict:
    """选了多久一次以后，下面留哪几个框。"""
    watching = repeat in watches.KINDS
    note = {watches.COMMIT: "看上面那个项目现在的分支", watches.FILES: "新增的、改过的都算；只看这一层，不看里面的文件夹"}.get(repeat, "")
    return {"repeat": {"note": note + ("。隔几十秒看一次，两次之间至少隔 5 分钟；每跑一次都要花模型的钱" if watching else "")},
            "weekday": {"gone": repeat != schedules.WEEKLY}, "day": _day_patch(repeat), "at": {"gone": watching}, "late": {"gone": watching},
            "folder": {"gone": repeat != watches.FILES}, "match": {"gone": repeat != watches.FILES}}


def schedule_fields(project, editing) -> tuple[list, dict]:
    t = editing or {"name": "", "prompt": "", "project": project, "access": schedules.READ, "model": "", "late": False,
                    "when": {"repeat": schedules.DAILY, "at": "09:00"}}
    when, now = t["when"], datetime.now()
    places = [(p.get("name") or os.path.basename(p["path"]), p["path"]) for p in projects.list_projects()]
    if t["project"] and t["project"] not in [path for _name, path in places]:
        places.append((f"{os.path.basename(t['project'])}（已不在项目列表里）", t["project"]))
    can = [name for name, kind, _id, _think in models.MODEL_LIST if kind != "claude-code"]          # 它有自己的一套权限，管不住
    if t["model"] and t["model"] not in can:
        can.append(t["model"])
    shown = _when_patches(when["repeat"])
    fields = [
        fv.text("name", "名字", t["name"], "每周周报"),
        fv.lines("prompt", "到点做什么（写清楚：那时候没有人能回答它）", t["prompt"], "看这一周的 Git 提交，按模块写一份周报：做了什么、还剩什么。", 120),
        fv.pick("project", "在哪个项目里", t["project"] or "", [("无项目", ""), *places]),
        fv.pick("access", "准它做什么", t["access"], _ACCESS_PICKS, note=_ACCESS_NOTES[t["access"]]),
        fv.pick("repeat", "什么时候跑", when["repeat"], _REPEATS, **shown["repeat"]),
        {**fv.text("folder", "看哪个文件夹", when.get("folder", ""), "C:\\Users\\我\\Downloads", **shown["folder"]), "kind": "folder"},
        fv.text("match", "只看这些文件（空着 = 全部；多个用 | 隔开）", when.get("match", ""), "*.pdf | *.xlsx", mono=True, **shown["match"]),
        fv.pick("weekday", "星期几", str(when.get("weekday", now.weekday())), [(f"星期{w}", str(i)) for i, w in enumerate(schedules.WEEK)],
                **shown["weekday"]),
        {**fv.text("day", "", str(when.get("day") or when.get("date") or "")), **shown["day"]},
        fv.text("at", "几点（24 小时制）", when.get("at", "09:00"), "09:00", **shown["at"]),
        fv.pick("late", "到点时没开着", "run" if t["late"] else "ask", [("下次打开时问我", "ask"), ("下次打开时直接补跑一次", "run")], **shown["late"]),
        fv.pick("model", "用哪个模型", t["model"], [("跟着上次用的", ""), *((n, n) for n in can)]),
    ]
    swaps = {"access": {a: {"access": {"note": note}} for a, note in _ACCESS_NOTES.items()},
             "repeat": {r: _when_patches(r) for _text, r in _REPEATS}}
    return fields, swaps


def save_schedule(values, editing) -> str:
    v = values
    when = schedules.make_when(v["repeat"], v["at"], weekday=v["weekday"], day=v["day"], folder=v["folder"], match=v["match"])
    return schedules.put(name=v["name"], prompt=v["prompt"], project=v["project"], access=v["access"], model=v["model"], when=when,
                         late=v["late"] == "run", editing=editing["id"] if editing else None)


# ── 自定义模型 ────────────────────────────────────────────

def model_fields(cm: dict) -> list:
    protocol = str(cm.get("protocol") or "openai").lower()
    return [
        fv.text("name", "显示名（顶栏下拉看到的）", str(cm.get("name") or ""), "GPT-4 Turbo / 我的私有部署"),
        fv.text("model_id", "Model ID（API 调用时的 model 字段）", str(cm.get("model_id") or ""), "gpt-4-turbo / claude-sonnet-4 / deepseek-chat ..."),
        fv.pick("protocol", "API 协议", protocol if protocol in {v for _t, v in PROTOCOLS} else "openai", PROTOCOLS),
        fv.secret("api_key", "API Key", str(cm.get("api_key") or ""), "sk-..."),
        fv.text("base_url", "Base URL（可选）", str(cm.get("base_url") or ""), "https://api.openai.com/v1 / 留空 = 用 SDK 默认"),
        fv.tick("supports_vision", "支持图片输入（视觉）", cm.get("supports_vision")),
        fv.tick("supports_thinking", "支持思考模式（reasoning）", cm.get("supports_thinking")),
    ]


def save_model(values, cm: dict) -> dict:
    """密钥没动过就照旧；交上来空的是要清掉。"""
    return build_model(cm, **{"api_key": str(cm.get("api_key") or ""), **values})
