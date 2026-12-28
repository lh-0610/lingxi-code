"""设置里的几张列表：记住的权限、自己的命令、钩子、插件、自定义模型、定时任务。列什么、每行写什么、撤销和开关怎么做。

撤销、开关、删除当场生效，不等「保存」。含义都在各自的模块里（permission_rules / slash_commands / hooks），这里只是列出来和转一手。
"""
import os
import re
import time

from .. import hooks, memory_store, permission_rules, plugins, projects, schedules
from .. import slash_commands as sc
from .settings_form import model_name

EMPTY = {"rules": "（还没有记住任何权限——在确认卡上点「允许并记住」后会出现在这里）",
         "commands": "（还没有自己的命令——点「新建命令」，或在发过的消息上点「存成命令」）",
         "hooks": "（还没有钩子——点「新建钩子」，或直接写配置文件）",
         "models": "（还没有自定义模型，点下面的按钮添加）",
         "folders": "（还没有附加目录）",
         "plugins": "（还没有插件——点「从文件夹安装…」或「从压缩包安装…」）",
         "memories": "（还没有记住什么）",
         "schedules": "（还没有定时任务——点「新建定时任务」）"}
ACCESS_WORDS = {schedules.READ: "只读", schedules.EDIT: "可以改文件", schedules.RUN: "可以改文件、跑命令"}
NO_PROJECT = "现在没有打开项目"
REVOKE_TIP = "撤销后立即恢复询问，本次运行中的会话也一样"
SWITCH_TIP = "开着才会运行"


def current_project():
    from .. import session
    return session.current_project() or None


# ── 权限规则 ──

def rule_row(rule) -> dict:
    """一条规则写什么：badge 命令 / 请求 / 文件，value，scope 对谁生效，tip 完整的项目路径。"""
    if rule.get("scope") == permission_rules.SCOPE_PROJECT:
        proj = rule.get("project") or ""
        names = {p["path"]: p.get("name") or os.path.basename(p["path"]) for p in projects.list_projects()}
        scope = names.get(proj) or os.path.basename(proj) or "项目"
    else:
        scope = "全局"
    badge, value = "命令" if rule["kind"] == permission_rules.KIND_COMMAND else "文件", rule["value"]
    if badge == "命令" and value.startswith("http:"):     # 记住的是一个地址，不是命令（permission_modes.remember_key）
        badge, value = "请求", value[5:]
    return {"badge": badge, "value": value, "scope": scope,
            "tip": rule.get("project") or "所有项目都生效"}


def revoke(rule_id) -> bool:
    """撤销一条。落盘的删了，各会话内存里那条也得清掉，否则本次运行还在放行。返回撤没撤成。"""
    from .. import session
    removed = permission_rules.remove_rule(rule_id)
    if removed is None:
        return False
    for sess in session.live_sessions():
        if removed["kind"] == permission_rules.KIND_COMMAND:
            sess.command_prefix_allowlist.discard(removed["value"])
        else:
            for p in list(sess.edit_path_allowlist):
                if permission_rules.normalize_path(p) == removed["value"]:
                    sess.edit_path_allowlist.discard(p)
    return True


# ── 命令 ──

def where(source) -> str:
    return "本项目" if source in (sc.SOURCE_PROJECT, hooks.SCOPE_PROJECT) else "我的"


def make_commands_dir(source, project) -> str:
    """命令文件夹，没有就建好；没有打开项目返回空串。"""
    d = sc.dir_for(source, project)
    if d:
        os.makedirs(d, exist_ok=True)
    return d


# ── 钩子 ──

def hook_groups(project) -> tuple[list, list]:
    """按时机分组：([(小标题, [钩子])], 配置文件里写得不对的地方)。"""
    found, errors = hooks.own_hooks(project)                # 插件带的在「插件」页
    return [(f"{hooks.EVENT_LABELS[event]}　{event}", group) for event in hooks.EVENTS if (group := [h for h in found if h.event == event])], errors


def hook_command(hook) -> str:
    return hook.run + (f"　（{' | '.join(hook.match)}）" if hook.match else "")


def hook_last(hook) -> tuple[str, bool]:
    """上次结果：「✓ 0.3s · 2 分钟前」/「拦下 · 退出码 2 · 5 分钟前」/「没运行过」。返回 (文字, 是否没通过)。"""
    last = hooks.last_run(hook)
    if last is None:
        return "没运行过", False
    run, at = last
    ago = max(0, int(time.time() - at))
    when = "刚刚" if ago < 60 else f"{ago // 60} 分钟前" if ago < 3600 else f"{ago // 3600} 小时前"
    return f"{run.status()} · {when}", run.failed


def switch_hook(hook, on: bool) -> None:
    """开 / 关。手里这份也跟着改：不然关掉以后接着点「编辑」保存，又照原来的样子开回去了。"""
    hooks.set_enabled(hook, on)
    hook.enabled = on


def make_hooks_file(scope, project) -> str:
    """钩子的配置文件，没有就建一个空的；没有打开项目返回空串。建不了抛 OSError。"""
    path = hooks.path_for(scope, project)
    if path and not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{}\n")
    return path


# ── 插件 ──

# 画出来是空白、可 str.isprintable 说看得见的：韩文填充符、盲文空格、变体选择符……
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


def plain(words) -> str:
    """要给用户看清楚的命令、名字，画在一行里：换行画成 ⏎，看不见的画成编号，一长串空格写成几个。夹着这些，看到的就不是要运行的。"""
    out = "".join(c if c.isprintable() and not _BLANK.match(c) else " ⏎ " if c == "\n" else " " if c in "\t\r" else f"⟨U+{ord(c):04X}⟩" for c in str(words))
    return re.sub(" {4,}", lambda m: f" ␣×{len(m[0])} ", out)


def label(words) -> str:
    """插件的名字、介绍：看不见的、会把字倒过来排的去掉就行。"""
    return "".join(c for c in " ".join(str(words).split()) if c.isprintable() or c == "\u200d").strip()


def plugin_count(p) -> str:
    parts = ((len(p.commands), "条命令"), (len(p.skills), "本手册"), (len(p.agents), "个子 Agent"), (len(p.hooks), "个钩子"), (len(p.servers), "个 MCP 服务"))
    return "、".join(f"{n} {word}" for n, word in parts if n)


def server_call(cfg) -> str:
    """一个 MCP 服务要起什么、连哪里，写全：参数、环境变量、在哪个文件夹里跑。"""
    call = cfg["url"] if "url" in cfg else hooks.shown_call(cfg["command"], [str(a) for a in cfg.get("args") or []])
    env = " ".join(f"{k}={v}" for k, v in (cfg.get("env") or {}).items())
    heads = "、".join(str(k) for k in cfg.get("headers") or {}) if isinstance(cfg.get("headers"), dict) else ""
    return (plain(call) + (f"　环境变量 {plain(env)}" if env else "") + (f"　在 {plain(cfg['cwd'])} 里" if cfg.get("cwd") else "")
            + (f"　带请求头 {plain(heads)}" if heads else "") + ("　要登录（OAuth）" if cfg.get("oauth") else ""))


def plugin_detail(p) -> str:
    """装之前、点「看看」时列的：会自己跑的在最前面，一条不落。"""
    out = []
    if p.hooks:
        how = lambda h: "（PowerShell）" * (h.raw.get("shell") == "powershell") + "（在后台）" * (h.raw.get("async") is True)       # noqa: E731
        out += ["会自己运行的钩子：", *(f"  {hooks.EVENT_LABELS[h.event]}{f'（{plain(chr(124).join(h.match))}）' if h.match else ''}{how(h)}　{plain(h.run)}" for h in p.hooks), ""]
    if p.servers:
        out += ["会启动的 MCP 服务：", *(f"  {plain(name)}　{server_call(cfg)}" for name, cfg in p.servers.items()), ""]
    if p.commands:
        out += ["命令：" + "、".join(f"/{p.name}:{name}" for name, *_ in p.commands), ""]
    if p.skills:
        out += ["手册：" + "、".join(plain(os.path.basename(f)) for f in p.skills), ""]
    if p.agents:
        out += ["子 Agent：" + "、".join(name for name, _file in p.agents), ""]
    if p.unused:
        out += ["灵犀用不上的：", *(f"  {plain(line)}" for line in p.unused), ""]
    return "\n".join(out).rstrip()


def install_words(p, old) -> dict:
    """装之前问的那句（参数同 ui/dialogs.confirm_danger）。old：装着的那份。"""
    name = label(p.title) or p.name
    version = f"（{label(old.version) or '没写版本'} → {label(p.version) or '没写版本'}）" if old else f"（{label(p.version)}）" if label(p.version) else ""
    runs = "它的钩子和 MCP 服务会在你的电脑上直接运行，装好以后不再问你。灵犀没有检查过它的脚本，只装信得过的。" if p.runs else "它不会自己运行什么，只是一些写给模型看的话。"
    return {"title": f"{'更新' if old else '安装'}插件「{name}」{version}？", "text": label(p.about) or "（它没写自己是做什么的）", "informative": f"里面有 {plugin_count(p)}。{runs}",
            "detail": plugin_detail(p), "detail_label": "里面有什么", "confirm_text": "更新" if old else "安装", "tone": "warning"}


def plugin_rows(row_key) -> list:
    rows = []
    for p in plugins.installed():
        buttons = [_button("showPlugin", "看看"), *([_button("updatePlugin", "更新", f"从 {p.source} 再抄一份，装之前先给你看")] if p.source else []), _button("deletePlugin", "删除")]
        rows.append(_row(row_key(p.name), label(p.title) or p.name, " · ".join(t for t in (plugin_count(p), label(p.about)) if t), buttons if not p.problem else buttons[1:],
                         tip=label(p.about), where=label(p.version), state=p.problem, bad=bool(p.problem), on=p.enabled))
    return rows


# ── 自定义模型 ──

def model_parts(cm) -> list:
    """名字下面那行：[(说明, 值)]，说明空的就是一个词。密钥不在里面。"""
    parts = [("model_id", str(cm.get("model_id", "?"))), ("protocol", str(cm.get("protocol", "openai")))]
    if cm.get("base_url"):
        parts.append(("base_url", str(cm["base_url"])))
    return parts + [("", word) for key, word in (("supports_vision", "视觉"), ("supports_thinking", "思考")) if cm.get(key)]


# ── 长期记忆 ──

def memory_groups(row_key) -> list:
    """[(小标题, [行])]：等点头的在前。row_key 收 (是不是等点头的, 编号)。"""
    names = {memory_store.scope_of(p["path"]): p.get("name") or os.path.basename(p["path"]) for p in projects.list_projects()}

    def row(m, waiting):
        scope, old = m.get("scope") or memory_store.GLOBAL, said.get(m.get("replaces")) if waiting else ""
        return _row(row_key((waiting, m["id"])), m["text"], f"换掉原来的：{old}" if old else "", [_button("keepMemory", "记住"), _button("dropMemory", "不用", "以后也不再提")] if waiting else [
            _button("editMemory", "改"), _button("deleteMemory", "删除")], where="所有项目" if scope == memory_store.GLOBAL else names.get(scope) or os.path.basename(scope), whereTip="" if scope == memory_store.GLOBAL else scope)
    kept = sorted(memory_store.all_kept(), key=lambda m: m.get("created", ""), reverse=True)
    said = {m["id"]: m["text"] for m in kept}
    return [("从聊天里挑出来的，点「记住」才算数", [row(m, True) for m in memory_store.suggestions()]), ("记住了的", [row(m, False) for m in kept])]


# ── 定时任务 ──

def schedule_last(task) -> tuple[str, bool]:
    """上次怎么样：(文字, 是不是没成)。"""
    if task.get("blind") and task.get("enabled"):
        return task["blind"], True
    last = task.get("last")
    if not last:
        return "没跑过", False
    said = schedules.SAID.get(last.get("status"), "不知道怎么样")
    when = str(last.get("at") or "")[5:].replace("T", " ")
    return " · ".join(p for p in (when, said, last.get("note")) if p), last.get("status") not in (schedules.DONE, schedules.RUNNING)


def schedule_rows(row_key) -> list:
    rows = []
    for t in schedules.listed():
        state, bad = schedule_last(t)
        project = t.get("project")
        rows.append(_row(row_key(t["id"]), t["name"], " · ".join((schedules.words(t["when"]), os.path.basename(project.rstrip("\\/")) or project if project else "无项目",
                                                                ACCESS_WORDS[t["access"]])),
                         [_button("runSchedule", "现在跑一次"), _button("editSchedule", "编辑"), _button("deleteSchedule", "删除")], tip=t["prompt"][:500],
                         where=f"下次 {t['next'][5:].replace('T', ' ')}" if t["enabled"] and t.get("next") else "", state=state, bad=bad,
                         on=bool(t["enabled"]) or (t["last"] or {}).get("status") == schedules.QUEUED))         # 「只一次」到点就算关了，排着队时得能关掉
    return rows


def delete_words(name, thing) -> dict:
    """删之前问的那句（参数同 ui/dialogs.confirm_danger）。thing：Command / Hook / 自定义模型那个字典。"""
    if name == "commands":
        return {"title": f"删除 /{thing.name}？", "text": "命令文件会被删掉，不能恢复。", "detail": thing.path}
    if name == "hooks":
        return {"title": f"删除钩子「{thing.label}」？", "text": "会从配置文件里删掉这一项。", "detail": thing.run}
    if name == "plugins":
        return {"title": f"删除插件「{label(thing.title) or thing.name}」？", "text": "它带的命令、手册、钩子、MCP 服务都没有了，它自己存的东西也一起删，不能恢复。", "informative": "原来的文件夹不动。"}
    if name == "memories":
        return {"title": "删掉这一条？", "text": thing, "informative": "以后的对话里灵犀就看不到它了。"}
    if name == "schedules":
        return {"title": f"删除定时任务「{thing['name']}」？", "text": "以后到点不再跑。以前跑出来的会话都留着。"}
    return {"title": "删除自定义模型？", "text": f"确认删除「{model_name(thing)}」？", "informative": "这一项会从设置移除，保存后模型菜单里也就没有了。"}


# ── 发给网页的样子（ui/web_protocol.py 的 SetList）。row_key(东西) 给这一行一个编号，网页点了哪行只报它 ──

def _button(what, words, tip="") -> dict:
    return {"what": what, "text": words, "tip": tip, "enabled": True}


def _row(key, name, text, buttons, **more) -> dict:
    return {"key": key, "badge": "", "name": name, "text": text, "tip": "", "where": "", "whereTip": "", "state": "", "bad": False, "on": None,
            "buttons": buttons, **more}


def folder_rows(project, row_key) -> list:
    """附加目录一行一个。现在用不了的照样列出来说一声，不悄悄不见。"""
    rows = []
    for path in projects.extra_dirs(project):
        ok = bool(projects.usable_root(path))
        rows.append(_row(row_key(path), os.path.basename(path.rstrip("/")) or path, path.replace("/", "\\"), [_button("dropFolder", "移除", "只从名单里拿掉，不动里面的文件")],
                         tip=path, state="" if ok else "找不到了" if not os.path.isdir(path) else "已经不是当初加的那个了", bad=not ok))
    return rows


def view(name, row_key, *, project=None, models=()) -> dict:
    errors, groups = [], []
    if name == "rules":
        rows = []
        for rule in permission_rules.list_rules():
            r = rule_row(rule)
            rows.append(_row(row_key(rule), r["value"], "", [_button("revoke", "撤销", REVOKE_TIP)], badge=r["badge"], where=r["scope"], whereTip=r["tip"]))
        groups = [("", rows)]
    elif name == "commands":
        groups = [("", [_row(row_key(c), f"/{c.name}", c.description or "（没写说明）", [_button("editCommand", "编辑"), _button("deleteCommand", "删除")],
                             tip=c.path, where=where(c.source)) for c in sc.custom_commands(project)])]
    elif name == "hooks":
        found, errors = hook_groups(project)
        for title, group in found:
            rows = []
            for h in group:
                state, bad = hook_last(h)
                rows.append(_row(row_key(h), h.label, hook_command(h), [_button("editHook", "编辑"), _button("deleteHook", "删除")], tip=h.path,
                                 where=where(h.scope), state=state, bad=bad, on=h.enabled))
            groups.append((title, rows))
    elif name == "plugins":
        groups = [("", plugin_rows(row_key))]
    elif name == "folders":
        groups = [("", folder_rows(project, row_key))]
    elif name == "memories":
        try:
            groups = memory_groups(row_key)
        except memory_store.MemoryStoreError as e:
            errors = [f"长期记忆现在读不出来：{e}"]
    elif name == "schedules":
        try:
            groups = [("", schedule_rows(row_key))]
            errors = [schedules.set_aside] if schedules.set_aside else []
        except schedules.Unreadable as e:
            errors = [str(e)]
    else:
        groups = [("", [_row(row_key(m), model_name(m[1]), " · ".join(f"{head}: {word}" if head else word for head, word in model_parts(m[1])),
                             [_button("editModel", "编辑"), _button("deleteModel", "删除")]) for m in models])]
    groups = [{"title": title, "rows": rows} for title, rows in groups if rows]
    return {"name": name, "errors": errors, "empty": "" if groups or errors and name in ("schedules", "memories") else EMPTY[name], "groups": groups}
