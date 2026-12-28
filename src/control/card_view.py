"""卡上画什么：标题、徽章、说明、原文、有哪些按钮、提示文字，全算成数据。
怎么发给网页在 ui/web_cards.py，手机上的在 control/remote_confirm.py。

来自模型、仓库、钩子的文字原样放在字段里，画的那边一律当纯文本（方案正文除外，那是 Markdown）。
"""
import re
from collections import namedtuple

from .. import permission_modes as _pm
from .. import state as _state
from ..tools_ask import PLAN_EXEC_MODES

FEEDBACK_HINT = "可选：说明该怎么改，AI 会据此调整；留空 = 直接拒绝"
PLAN_FEEDBACK_HINT = "要改的话写在这：比如「别动 config，用环境变量」"
TRUST_ROWS_MAX = 8      # 信任卡上最多列这么多个钩子，多的写「还有 N 个」

# 路径级操作的文案：标题、徽章、图标、手机推送的标题。
# 删除和移动每次必问、不给"记住"（permission_modes.ALWAYS_ASK_PATH_OPS）。
PathOp = namedtuple("PathOp", "title badge icon phone")
PATH_OPS = {
    "edit": PathOp("确认应用修改", "需要确认", "file-pen.svg", "编辑文件确认"),
    "copy": PathOp("确认复制文件", "需要确认", "copy_lucide.svg", "复制文件确认"),
    "delete": PathOp("确认删除文件", "会删文件", "trash_lucide.svg", "删除文件确认"),
    "move": PathOp("确认移动文件", "会移走文件", "file-pen.svg", "移动文件确认"),
    "outside": PathOp("确认写入项目外的文件", "项目外", "file-pen.svg", "项目外写入确认"),
}

# 命令类操作的标题和说明（没列的就是 shell 命令）
_COMMANDS = {
    _pm.KIND_MCP: ("确认调用外部工具", "灵犀想调用一个 MCP 外部工具，确认后执行。"),
    _pm.KIND_GIT_WRITE: ("确认 Git 写操作", "灵犀想执行下面的 Git 写操作，确认后执行。"),
    _pm.KIND_SPAWN: ("确认派出并行子 Agent", "子 Agent 改文件、执行命令都不会再逐条问你，做完后改动会合并回项目。"),
    _pm.KIND_SCREEN: ("确认看窗口画面", "灵犀想看你桌面上的一个窗口，确认后只看这一次。"),
    _pm.KIND_INPUT: ("确认给后台命令输入", "灵犀想往一个正在跑的后台命令里打字，确认后输入。"),
    _pm.KIND_SCHEDULE: ("确认定时任务", "定时任务以后会自己跑，那时候没有人看着。确认后才生效。"),
    _pm.KIND_CONNECT: ("确认外部工具服务", "灵犀想改它能用的外部工具服务（MCP）。确认后才生效。"),
    _pm.KIND_ADMIN: ("确认用管理员权限执行", "灵犀说这条命令要管理员权限。它能改系统目录、系统服务和整个注册表，看不懂就拒绝。只管这一次。"),
    _pm.KIND_HTTP: ("确认发送请求", "灵犀想发送下面的 HTTP 请求，确认后发送。"),
    _pm.KIND_BROWSER: ("确认浏览器操作", "灵犀想在浏览器里执行下面的操作，确认后执行。"),
    _pm.KIND_HOOK_ASK: ("钩子要求先问你", "你设置的「调用工具前」钩子要求这一步先问你。同意后，这个工具自己的确认照常进行。"),
}
_SHELL = ("确认执行命令", "灵犀想运行下面的命令，确认后执行。")


# ── 能不能记住 ──

def _is_destructive(command, holder) -> bool:
    # 危险与否由 confirm_command 判好带过来；没带的（旧调用）按命令内容判
    return bool(holder.get("destructive", _pm.is_destructive_command(command)))


def remember_target(kind, args, holder):
    """「记住」会记下什么：(范围, 值)；这张卡不给这一项时返回 None。

    范围：command 命令名 / MCP 工具、edit 文件、browser_open 只免打开、browser 免点击和输入。
    值可能是空串（浏览器页面没有来源可记）：给了这一项，点了只放行这一次。"""
    if kind == "edit":
        # 补丁一次可能改好几个文件，路径是占位名 "(patch)"；删除 / 移动 / 项目外写入每次都要问
        path = args[0]
        op = holder.get("_op") or "edit"
        return ("edit", path) if _pm.trustable_path(path) and op not in _pm.ALWAYS_ASK_PATH_OPS else None
    if kind != "command":
        return None
    what = holder.get("kind", _pm.KIND_COMMAND)
    # 脚本改文件也不给：记住一条 python 等于以后所有脚本改文件都不问
    if _is_destructive(args[0], holder) or what in (_pm.KIND_HOOK_ASK, _pm.KIND_ADMIN) or holder.get("script_write"):
        return None
    if what == _pm.KIND_BROWSER:
        # 打开卡只免后续打开；操作卡才免点击 / 输入
        return ("browser_open" if holder.get("browser_action") == "open" else "browser", holder.get("browser_origin", ""))
    # 记什么由 check_command 定好（`cd web && npm test` 记的是 npm）；没带的旧调用取第一个词
    key = holder.get("remember_key")
    if key is None:
        key = _pm.base_command(args[0])
    return ("command", key) if key else None         # 空：这条没有可记的（往文件里写输出、拆不出命令名）


def _remember_tip(target) -> str:
    scope, value = target
    if scope == "edit":
        return "信任对此文件的所有后续修改（设置 → 权限 可撤销）"
    if scope == "command":
        if value.startswith("http:"):
            from ..tools_deps import REMEMBER
            if value[5:] == REMEMBER:
                return "以后核对依赖漏洞不再询问（设置 → 权限 可撤销）"
            return f"信任发往 {value[5:]} 的所有请求，以后不再询问（设置 → 权限 可撤销）"
        return (f"信任 MCP 工具 `{value[4:]}`，以后不再询问（设置 → 权限 可撤销）" if value.startswith("mcp:")
                else f"信任所有 `{value}` 类命令，以后不再询问（设置 → 权限 可撤销）")
    if scope == "browser_open":
        return (f"信任来源 {value}，本会话内打开不再询问（点击/输入仍会问；不落盘，会话结束即失效）" if value
                else "信任此来源，本会话内打开不再询问（点击/输入仍会问）")
    return (f"信任来源 {value}，本会话内普通点击/输入不再询问（不落盘，会话结束即失效）" if value
            else "信任此来源，本会话内不再询问（不落盘，会话结束即失效）")


# ── 原文切段（只上色，一个字都不增不减）──

# 关键词高亮列表
_KEYWORDS = frozenset((
    # 包管理
    "pip", "install", "uninstall", "upgrade", "npm", "yarn", "pnpm", "bun",
    "apt", "apt-get", "brew", "choco", "scoop", "winget", "pacman", "yum", "dnf",
    # Python / 运行时
    "python", "python3", "py", "uv", "poetry", "conda", "mamba", "pipenv",
    "pytest", "unittest", "mypy", "ruff", "black", "isort", "flake8", "pylint",
    # Node / JS
    "node", "npx", "ts-node", "tsx", "deno", "bun",
    # 版本控制
    "git", "svn", "hg",
    # 构建 / 部署
    "make", "cmake", "cargo", "go", "dotnet", "mvn", "gradle", "sbt",
    "docker", "docker-compose", "podman", "kubectl", "helm",
    # 系统关键
    "sudo", "su", "chmod", "chown", "mount", "umount", "systemctl", "service",
    "shutdown", "reboot", "kill", "killall", "pkill",
    # Shell
    "bash", "sh", "zsh", "fish", "powershell", "pwsh", "cmd",
    # 常见子命令
    "add", "remove", "run", "build", "test", "start", "stop", "restart",
    "push", "pull", "clone", "checkout", "merge", "rebase", "reset", "clean",
    "init", "create", "new", "generate",
))
# 需要高亮为"危险"的标志词
_DANGER_WORDS = (
    "rm -rf", "rm -fr", "rmdir", "DROP", "DELETE", "FORMAT",
    "mkfs", "fdisk", "dd if=", ":(){", "shutdown", "reboot",
    "sudo rm", "sudo chmod 777", "--force", "-f",
)

# 逐段切开一行命令：空白、引号里的整段、分隔符、其它。每个字符都落在某一段里，
# 拼回来就是原文——确认卡给用户看的必须是真正要执行的那条
_TOKEN = re.compile(r'''\s+|"[^"]*"|'[^']*'|&&|\|\||>>|[|;<>&]|[^\s"'|;<>&]+|["']''')
_SEPARATORS = frozenset({"&&", "||", "|", ";", "&"})
_DANGER_TOKENS = frozenset({"rm", "rmdir", "mkfs", "dd", "drop", "delete", "format", "-rf", "-fr"})


def command_segments(command: str) -> list:
    """命令切成一段段 (样式, 文字)，拼回去就是原文——确认卡给用户看的必须是真正要执行的那条。
    早先用 POSIX 规则分词再用空格拼回去，Windows 路径的反斜杠和引号都没了。"""
    out, first = [], True                             # first：这一段命令的第一个词还没出现
    for i, line in enumerate(command.split("\n")):
        if i:
            out.append(("", "\n"))
            first = True
        for tok in _TOKEN.findall(line):
            if tok.isspace():
                out.append(("", tok))
                continue
            out.append((_token_style(tok, first), tok))
            first = tok in _SEPARATORS
    return out


def _token_style(tok, first) -> str:
    low = tok.lower()
    if low in _DANGER_TOKENS:
        return "danger"
    if tok in _SEPARATORS or tok in (">", ">>", "<"):
        return "sep"
    if tok[0] in "\"'":
        return "str"
    if first:
        return "name"
    if tok.startswith("-"):
        return "flag"
    if low in _KEYWORDS:
        return "kw"
    if "/" in tok or "\\" in tok or tok.startswith("~") or re.search(r"\.\w{1,5}$", tok):
        return "path"
    return "word"


def looks_dangerous(command: str) -> bool:
    """命令里有没有该在开头挂个警告的字样。只管画；给不给「记住」看 remember_target。"""
    low = command.lower()
    return any(w.lower() in low for w in _DANGER_WORDS)


def diff_segments(diff_text: str) -> list:
    """unified diff 按行分段 (样式, 一行)：add / del / hunk / file / 空。"""
    out = []
    for line in (diff_text or "").splitlines():
        style = ("add" if line.startswith("+") and not line.startswith("+++") else
                 "del" if line.startswith("-") and not line.startswith("---") else
                 "hunk" if line.startswith("@@") else
                 "file" if line.startswith(("---", "+++")) else "")
        out.append((style, line))
    return out


# ── 五种卡 ──

def _button(key, text, number=0, look="plain", tip="", enabled=True) -> dict:
    return {"key": key, "text": text, "number": number, "look": look, "tip": tip, "enabled": enabled}


def _command(card) -> dict:
    command, holder = card.args[0], card.holder
    kind = holder.get("kind", _pm.KIND_COMMAND)
    title, desc = _COMMANDS.get(kind, _SHELL)
    badge, danger = "需要确认", False
    if _is_destructive(command, holder):
        title, badge, danger = title + " · 危险", "危险操作", True
    elif kind == _pm.KIND_ADMIN:
        badge, danger = "管理员权限", True
    elif kind == _pm.KIND_HOOK_ASK:
        badge = "钩子要求确认"
    elif holder.get("script_write"):
        title, badge = title + " · 会改文件", "脚本改文件"
        desc = "这条命令会运行脚本修改项目文件，改动不会再逐条问你。"
        if holder.get("script_write_reason"):
            # 点出是哪一行：写文件的那行常在长脚本后半截，不说就像误判（实测）
            desc += "\n依据：" + holder["script_write_reason"]
    target = remember_target("command", card.args, holder)
    buttons = [_button("allow", "允许", 1, "main"), _button("deny", "拒绝", 2, "danger")]
    if target is not None:
        buttons.append(_button("remember", "允许并记住", 3, tip=_remember_tip(target)))
    shell = kind in (_pm.KIND_COMMAND, _pm.KIND_ADMIN)
    # 工作目录：发起确认的线程算好带过来的实际执行目录（跟随 cd、隔离区、会话自己的项目），不能在这里读全局
    # 当前项目——cd 过、或会话属于别的项目时，写的和真正执行的不是一个目录。浏览器卡正文已有页面网址、定时任务的已有项目，不写
    cwd = "" if kind in (_pm.KIND_BROWSER, _pm.KIND_SCHEDULE, _pm.KIND_CONNECT) else holder.get("cwd") or _state.current_project or "（无项目 · 全局工作区）"
    return {"icon": "code_lucide.svg", "title": title, "badge": badge, "danger": danger, "desc": desc,
            "rewrite": holder.get("rewrite") or "",
            # MCP / Git 写 / 派子 Agent 的说明是 JSON 或成段文字，不按 shell 上色
            "body": command_segments(command) if shell else [("", command)], "shell": shell,
            "alert": shell and looks_dangerous(command), "stdin": (holder.get("stdin") or "") if shell else "",
            "cwd": f"工作目录  {cwd}" if cwd else "", "buttons": buttons, "placeholder": FEEDBACK_HINT}


def _edit(card) -> dict:
    path, diff_text = card.args
    op = PATH_OPS.get(card.holder.get("_op") or "edit", PATH_OPS["edit"])
    target = remember_target("edit", card.args, card.holder)
    buttons = [_button("allow", "接受并写入", 1, "main"), _button("deny", "拒绝", 2, "danger")]
    if target is not None:
        buttons.append(_button("remember", "接受所有", 3, tip=_remember_tip(target)))
    return {"icon": op.icon, "title": op.title, "badge": op.badge, "path": path,
            "rewrite": card.holder.get("rewrite") or "", "body": diff_segments(diff_text),
            "buttons": buttons, "placeholder": FEEDBACK_HINT}


def _ask(card) -> dict:
    f = card.form
    n, count = len(f.questions), len(f.question["options"])
    if f.warned:
        hint = ("还有题没答（标签没打勾的）：再按一次提交，没答的算跳过，让灵犀自己判断" if n > 1
                else "还没选：再按一次提交就算跳过，让灵犀自己判断")
    else:
        hint = "　".join([f"按 1–{count + 1} {'勾选' if f.multi else '选'}", *(["← → 切题"] if n > 1 else []),
                         "Enter " + ("提交" if f.last else "下一题"), "Esc 跳过"])
    buttons = [_button("skip", "跳过，你看着办"), *([_button("prev", "上一题")] if f.idx > 0 else []),
               _button("next", "提交" if f.last else "下一题", look="main")]
    return {"icon": "circle-help.svg", "title": "灵犀想问你", "badge": f"{f.idx + 1} / {n}" if n > 1 else "等你选",
            "hint": hint, "warn": f.warned, "buttons": buttons,
            "ask": {"idx": f.idx, "question": f.question["question"], "multi": f.multi, "other": f.other[f.idx], "rev": f.rev,
                    "tabs": [{"text": q["header"], "state": "cur" if i == f.idx else "done" if f.answered(i) else ""}
                             for i, q in enumerate(f.questions)] if n > 1 else [],
                    "options": [{"label": o["label"], "desc": o.get("description") or "", "recommended": bool(o.get("recommended")),
                                 "on": k in f.picked[f.idx]} for k, o in enumerate(f.question["options"])]}}


def _plan(card) -> dict:
    payload, f = card.args[0], card.form
    has_feedback = bool(f.feedback.strip())
    return {"icon": "clipboard-list.svg", "title": "方案好了，按这个做吗？", "badge": "等你批",
            "markdown": f"**{payload.get('title', '')}**\n\n{payload.get('plan', '')}",
            "modes": [{"key": m, "text": _pm.name(m), "tip": _pm.describe(m), "on": m == f.mode} for m in PLAN_EXEC_MODES],
            "mode_desc": _pm.describe(f.mode), "placeholder": PLAN_FEEDBACK_HINT,
            "hint": "Enter 按意见改方案　Esc 先不做" if has_feedback else "Enter 按这个做　Esc 先不做",
            "buttons": [_button("cancel", "先不做"), _button("revise", "按意见改方案", enabled=has_feedback),
                        _button("approve", "按这个做", look="main")]}


def _hooks_trust(card) -> dict:
    hooks = card.args[0].get("hooks") or []
    extra = len(hooks) - TRUST_ROWS_MAX
    return {"icon": "anchor.svg", "title": _trust_title(hooks), "badge": "需要确认",
            "desc": "钩子会在你的电脑上直接运行下面这些命令。项目里的钩子可能是别人写的（比如 clone 下来的仓库），确认看过再信任。",
            "rows": [{k: h.get(k) or "" for k in ("label", "name", "run")} for h in hooks[:TRUST_ROWS_MAX]],
            "more": f"还有 {extra} 个，点「查看 hooks.json」看全部" if extra > 0 else "",
            "hint": "信任记在这个项目上；hooks.json 内容变了会再问一次　Esc 这次不运行",
            "buttons": [_button("view", "查看 hooks.json"), _button("skip", "这次不运行"), _button("trust", "信任并运行", look="main")]}


def _trust_title(hooks) -> str:
    return f"这个项目带了 {len(hooks)} 个钩子，要运行吗？"


_DESCRIBE = {"command": _command, "edit": _edit, "ask": _ask, "plan": _plan, "hooks_trust": _hooks_trust}
_COMMON = {"danger": False, "desc": "", "hint": "", "warn": False, "placeholder": ""}


def describe(card) -> dict:
    """这张卡此刻该画成什么样。"""
    return _COMMON | _DESCRIBE[card.kind](card)


def offered(card) -> set:
    """卡上此刻点得了的那几项。方案卡多一个 enter：按 Enter 是哪一项要看写没写意见，由这边定。"""
    return {b["key"] for b in describe(card)["buttons"] if b["enabled"]} | ({"enter"} if card.kind == "plan" else set())


def notice(kind, args) -> tuple:
    """桌面通知：(哪类事, 内容)。"""
    if kind == "command":
        return "confirm", args[0]
    if kind == "edit":
        return "confirm", f"改文件：{args[0]}"
    if kind == "ask":
        return "ask", args[0][0]["question"] if args[0] else ""
    if kind == "plan":
        return "confirm", args[0].get("title", "")
    return "confirm", _trust_title(args[0].get("hooks") or [])
