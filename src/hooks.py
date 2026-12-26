"""钩子：到了某个时机，自动运行你写好的脚本（设计稿「钩子 · 到了时机自动跑你的脚本」）。

时机名和 Claude Code / Codex CLI / Qwen Code / Cline 一样（别人写给它们的脚本稍改就能用）：
- SessionStart      会话开始时：这次启动后会话第一次发消息。打印的内容整个会话都给模型看
- UserPromptSubmit  提交消息时：你发的消息交给模型之前，**能拦下**（这条消息不发给模型）
- PreToolUse        调用工具前：**能拦下**（allow / deny / ask），deny 的原因作为工具结果交给模型
- PostToolUse       调用工具后：拿到工具结果，可以追加一段给模型看的说明
- PreCompact        压缩上下文前：自动压缩 / /compact 调模型写摘要之前，只做事
- SubagentStart     子 Agent 开始时：打印的内容补进子 Agent 的任务
- SubagentStop      子 Agent 结束前：能要求它接着做，封顶 2 次
- Stop              回答结束前：能要求灵犀接着做，封顶 2 次
- SessionEnd        会话结束时：删掉会话、退出灵犀时，只做事

灵犀原来的五个时机照旧可用（行为不变），和上面的对应关系：
- before_command  执行命令前 ≈ PreToolUse + matcher run_command，按命令开头匹配，在 PreToolUse 之后跑
- after_edit      改完文件后 ≈ PostToolUse + matcher write_file|edit_file|append_file|apply_patch，
                  按文件名匹配、有 {file} 占位，非 0 退出码都算没通过（pytest / ruff 没过是 1）
- before_finish   说完成之前 ≈ Stop，但只在这一轮改过文件时跑，非 0 都算没通过
- before_send     发消息前：每次发给模型之前（灵犀特有）
- after_turn      一轮结束后：Stop 之后、只做事（≈ Codex 的 notify）

配置两份，都生效：我的 chat_memory/hooks.json（所有项目）、本项目 <项目>/.lingxi/hooks.json。
两种写法都认：灵犀的 {"PreToolUse": [{"match": "run_command", "run": "..."}]}，和 Claude Code 的
{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "..."}]}]}}。
项目里的钩子可能是别人写的（clone 下来的仓库），第一次要用时先问信任；hooks.json 内容一变就再问。

脚本拿到的（和 Claude Code 一样）：工作目录是项目根；标准输入一段 JSON（hook_event_name /
session_id / cwd / tool_name / tool_input ……）；环境变量 LINGXI_EVENT / LINGXI_PROJECT_DIR /
CLAUDE_PROJECT_DIR ……。退出码 0 = 通过（标准输出是 JSON 的话按里面的决定），2 = 拦下（错误输出当原因）。
其它退出码 / 超时（默认 60 秒）算脚本出错：能拦下的时机按这个钩子的 on_error 放行（默认）或拦下，
别的时机记一行、照常往下走。钩子跑的命令本身不再过钩子。

文件随时读（不缓存）：改了配置立即生效，不用重启。
"""
import fnmatch
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field

from . import paths, win_rights

logger = logging.getLogger("lingxi")

AFTER_EDIT, BEFORE_COMMAND, BEFORE_FINISH, BEFORE_SEND, AFTER_TURN = (
    "after_edit", "before_command", "before_finish", "before_send", "after_turn")
LEGACY_EVENTS = (AFTER_EDIT, BEFORE_COMMAND, BEFORE_FINISH, BEFORE_SEND, AFTER_TURN)
# 主流写法（Claude Code / Codex CLI / Qwen Code / Cline 同名）
SESSION_START, USER_PROMPT_SUBMIT, PRE_TOOL_USE, POST_TOOL_USE = (
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse")
PRE_COMPACT, SUBAGENT_START, SUBAGENT_STOP, STOP, SESSION_END = (
    "PreCompact", "SubagentStart", "SubagentStop", "Stop", "SessionEnd")
NEW_EVENTS = (SESSION_START, USER_PROMPT_SUBMIT, PRE_TOOL_USE, POST_TOOL_USE, PRE_COMPACT,
              SUBAGENT_START, SUBAGENT_STOP, STOP, SESSION_END)
EVENTS = NEW_EVENTS + LEGACY_EVENTS
EVENT_LABELS = {
    SESSION_START: "会话开始时",
    USER_PROMPT_SUBMIT: "提交消息时",
    PRE_TOOL_USE: "调用工具前",
    POST_TOOL_USE: "调用工具后",
    PRE_COMPACT: "压缩上下文前",
    SUBAGENT_START: "子 Agent 开始时",
    SUBAGENT_STOP: "子 Agent 结束前",
    STOP: "回答结束前",
    SESSION_END: "会话结束时",
    AFTER_EDIT: "改完文件后",
    BEFORE_COMMAND: "执行命令前",
    BEFORE_FINISH: "说完成之前",
    BEFORE_SEND: "发消息前",
    AFTER_TURN: "一轮结束后",
}
# 有「匹配」的时机：工具前后按工具名（含 MCP 工具名），改完文件后按文件名，执行命令前按命令开头，
# 会话开始 / 结束、压缩前按来源（startup / resume、delete / exit、auto / manual）；其余时机没有匹配
TOOL_EVENTS = (PRE_TOOL_USE, POST_TOOL_USE)
SOURCE_EVENTS = (SESSION_START, SESSION_END, PRE_COMPACT)
MATCH_EVENTS = TOOL_EVENTS + SOURCE_EVENTS + (AFTER_EDIT, BEFORE_COMMAND)
# 能拦下 / 能判没通过的时机：脚本出错时才看 on_error（别的时机出错只记一行、照常往下走）
ON_ERROR_EVENTS = LEGACY_EVENTS + (PRE_TOOL_USE, USER_PROMPT_SUBMIT)
# 退出码 2 = 拦下 / 要求接着做的时机；其余新时机拦不了，2 也算脚本出错
_BLOCKING_NEW = (USER_PROMPT_SUBMIT, PRE_TOOL_USE, POST_TOOL_USE, SUBAGENT_STOP, STOP)
# 子 Agent 里会碰到的时机：派出之前在主会话里先问好信任（子 Agent 自己不弹信任卡）
CHILD_EVENTS = (SUBAGENT_START, SUBAGENT_STOP, PRE_TOOL_USE, POST_TOOL_USE, PRE_COMPACT,
                AFTER_EDIT, BEFORE_COMMAND, BEFORE_SEND)

# matcher 里写 Claude Code / Codex 的工具名也认：换成灵犀自己的工具（不分大小写）
TOOL_ALIASES = {
    "bash": ("run_command",), "shell": ("run_command",), "local_shell": ("run_command",),
    "write": ("write_file",), "edit": ("edit_file",), "multiedit": ("edit_file",),
    "read": ("read_file", "read_files", "query_table"), "grep": ("search_files", "search_in_file"),
    "glob": ("search_files", "list_directory"), "ls": ("list_directory",),
    "webfetch": ("fetch_url",), "websearch": ("web_search",), "task": ("spawn_agents",),
    "notebookedit": ("notebook_edit",),
}

# 反过来：灵犀的工具在那边叫什么（matcher 写成正则、整个名字对的时候用）
_CLAUDE_NAMES = dict(bash="Bash", write="Write", edit="Edit", multiedit="MultiEdit", read="Read", grep="Grep", glob="Glob", ls="LS", webfetch="WebFetch", websearch="WebSearch",
                     task="Task", notebookedit="NotebookEdit")

# 决定（PreToolUse）
ALLOW, DENY, ASK = "allow", "deny", "ask"
_RANK = {"": 0, ALLOW: 1, ASK: 2, DENY: 3}

TOOL_RESPONSE_CHARS = 20000     # PostToolUse 交给脚本的工具结果（取开头）
SESSION_END_EXIT_TIMEOUT = 10   # 退出灵犀时所有「会话结束时」钩子**一共**最多等这么久（别让退出卡住）

SCOPE_MINE, SCOPE_PROJECT, SCOPE_PLUGIN = "mine", "project", "plugin"
ON_ERROR_ALLOW, ON_ERROR_BLOCK = "allow", "block"

DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 1800
FINISH_MAX_HANDBACKS = 2        # 说完成之前没通过：最多交回给模型修这么多次
MAX_FILE_BYTES = 256 * 1024
NAME_MAX = 24
VIEW_OUTPUT_CHARS = 8000        # 界面上能看到的脚本输出
MODEL_OUTPUT_CHARS = 4000       # 交给模型的脚本输出（取末尾：测试失败的摘要在最后）
CMD_NOT_FOUND_CODES = (9009, 127)
# cmd /c 找不到命令时退出码是 1（不是 9009），只能认它打的那句话（中英文系统各一种）
_NOT_FOUND_RE = re.compile(r"不是内部或外部命令|is not recognized as an internal or external command")

# 结果
OK, BLOCK, ERROR, TIMEOUT, STOPPED = "ok", "block", "error", "timeout", "stopped"

# 被认作「写文件」的工具：它们成功后跑改完文件后的钩子
EDIT_TOOLS = frozenset({"write_file", "edit_file", "append_file", "apply_patch", "notebook_edit",
                        "write_excel", "edit_excel", "write_document", "edit_document", "fill_template",
                        "edit_pdf", "rename_symbol"})


@dataclass
class Hook:
    event: str
    run: str
    name: str = ""
    match: tuple = ()
    timeout: int = DEFAULT_TIMEOUT
    on_error: str = ON_ERROR_ALLOW
    enabled: bool = True
    scope: str = SCOPE_MINE
    path: str = ""          # 配置文件
    index: int = 0          # 在这个时机列表里的位置（改 / 删时定位）
    section: str = ""       # 文件里这个时机实际写的键（pre_tool_use 这类别名），空 = event
    wrapped: bool = False   # 写在最外层的 "hooks" 里（Claude Code 的 settings 写法）
    sub: int = -1           # Claude Code 写法的一组里第几个（{"matcher", "hooks": [...]}）；-1 = 单独一项
    plugin: str = ""        # 哪个插件带来的（plugins.py）；path 是它的文件夹
    raw: dict = field(default_factory=dict, repr=False, compare=False)      # 配置里写的原样

    @property
    def label(self) -> str:
        return self.name or _default_name(self.run)

    def key(self) -> tuple:
        return (self.scope, self.event, self.label, self.run)

    def to_entry(self) -> dict:
        entry = {"name": self.label, "run": self.run}
        if self.match:
            entry["match"] = self.match[0] if len(self.match) == 1 else list(self.match)
        if self.timeout != DEFAULT_TIMEOUT:
            entry["timeout"] = self.timeout
        if self.on_error != ON_ERROR_ALLOW:
            entry["on_error"] = self.on_error
        if not self.enabled:
            entry["enabled"] = False
        return entry


@dataclass
class HookRun:
    event: str
    name: str
    command: str
    scope: str
    outcome: str = OK
    code: int | None = None
    output: str = ""        # 标准输出
    reason: str = ""        # 错误输出
    duration: float = 0.0
    on_error: str = ON_ERROR_ALLOW
    note: str = ""          # 界面上状态后面的补充（「交给灵犀接着修（第 1 / 2 次）」）
    changed: list = field(default_factory=list)   # 改完文件后：脚本改动了哪些文件

    @property
    def failed(self) -> bool:
        """没通过（拦下 / 检查没过），或者出错且这个钩子设了出错就拦下（只在能拦下的时机算）。"""
        if self.outcome == BLOCK:
            return True
        return (self.outcome in (ERROR, TIMEOUT) and self.on_error == ON_ERROR_BLOCK
                and self.event in ON_ERROR_EVENTS)

    def text(self) -> str:
        """给人 / 给模型看的脚本输出：错误输出在前（拦下的原因），标准输出在后。"""
        parts = [p.strip("\n") for p in (self.reason, self.output) if p and p.strip()]
        return "\n".join(parts)

    def json(self) -> dict:
        """退出码 0 时标准输出要是一段 JSON 对象（Claude Code 的写法），返回它；不是返回 {}。"""
        if self.code != 0:
            return {}
        out = (self.output or "").strip()
        if not out.startswith("{"):
            return {}
        try:
            data = json.loads(out)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def specific(self) -> dict:
        """JSON 里的 hookSpecificOutput（各时机自己的字段）。"""
        hso = self.json().get("hookSpecificOutput")
        return hso if isinstance(hso, dict) else {}

    def context(self) -> str:
        """补充给模型的内容：JSON 里的 additionalContext；不是 JSON 就是标准输出原文
        （Claude Code 的 SessionStart / UserPromptSubmit 也这样）。"""
        if self.outcome != OK:
            return ""
        data = self.json()
        if data:
            ctx = self.specific().get("additionalContext")
            return ctx.strip() if isinstance(ctx, str) else ""
        return (self.output or "").strip()

    def status(self) -> str:
        """状态那一小段：✓ 0.3s / 拦下 · 退出码 2 / ✗ 没通过 · 退出码 1 / 出错 · 退出码 9009（已放行）……"""
        secs = _secs(self.duration)
        if self.outcome == OK:
            return f"✓ {secs}"
        if self.outcome == STOPPED:
            return "已停止"
        if self.outcome == BLOCK:
            head = _BLOCK_HEADS.get(self.event, "✗ 没通过")
            return head if self.code in (0, None) else f"{head} · 退出码 {self.code}"
        if self.event not in ON_ERROR_EVENTS:
            tail = "（已忽略）"
        else:
            tail = "（已拦下）" if self.on_error == ON_ERROR_BLOCK else "（已放行）"
        if self.outcome == TIMEOUT:
            return f"超时 {secs}{tail}"
        return f"出错 · 退出码 {self.code}{tail}"

    def view(self) -> dict:
        """界面画那一行用的（也随会话落盘，重画历史照样画）。"""
        return {
            "event": self.event, "name": self.name[:40], "cmd": self.command[:300],
            "outcome": self.outcome, "code": self.code, "secs": round(self.duration, 2),
            "status": self.status(), "note": self.note[:80], "failed": self.failed,
            "out": _tail(self.text(), VIEW_OUTPUT_CHARS),
        }


_BLOCK_HEADS = {
    BEFORE_COMMAND: "拦下", PRE_TOOL_USE: "拦下", USER_PROMPT_SUBMIT: "拦下",
    STOP: "要求接着做", SUBAGENT_STOP: "要求接着做", POST_TOOL_USE: "有反馈",
}


def _secs(duration: float) -> str:
    return f"{duration:.1f}s" if duration < 10 else f"{duration:.0f}s"


def _tail(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return "…（前面省略）\n" + text[-limit:]


def _default_name(run: str) -> str:
    first = (run or "").strip().split()
    return (first[0] if first else "钩子")[:NAME_MAX]


# ── 配置文件 ─────────────────────────────────────────────

def mine_path() -> str:
    """我的钩子：调用时取（测试隔离、切数据根都跟着走），不在导入期拼成常量。"""
    return os.path.join(paths.memory_dir(), "hooks.json")


def project_path(project: str | None) -> str:
    return os.path.join(project, ".lingxi", "hooks.json") if project else ""


def path_for(scope: str, project: str | None = None) -> str:
    return project_path(project) if scope == SCOPE_PROJECT else mine_path()


def _read_json(path: str) -> tuple[dict, str]:
    """读一份配置。返回 (内容, 错误)；文件不存在返回 ({}, "")。"""
    if not path or not os.path.isfile(path):
        return {}, ""
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return {}, f"{path} 太大（超过 {MAX_FILE_BYTES // 1024} KB），没有读"
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        return {}, f"{path} 读不了：{e}"
    if not isinstance(data, dict):
        return {}, f"{path} 的最外层要是一个对象（{{\"after_edit\": [...]}}）"
    return data, ""


def _parse_match(raw) -> tuple:
    if isinstance(raw, str):
        items = raw.split("|")
    elif isinstance(raw, list):
        items = [x for x in raw if isinstance(x, str)]
    else:
        items = []
    return tuple(x.strip() for x in items if x and x.strip())


def _cmd_of(raw: dict) -> str:
    """一项里要运行的命令：灵犀写 run，Claude Code / Codex 写 command。"""
    run = raw.get("run")
    if not isinstance(run, str) or not run.strip():
        run = raw.get("command")
    return run.strip() if isinstance(run, str) else ""


def shown_call(command: str, args: list) -> str:
    """命令和分开写的参数，写成给人看的一行。"""
    return " ".join([command, *(f'"{a}"' if not a or re.search(r"\s", a) else a for a in args)])


def _parse_one(event: str, raw: dict, match, *, where: str, **place) -> tuple[Hook | None, str]:
    run = _cmd_of(raw)
    if not run:
        return None, f"{where}没写 run（要运行的命令）"
    try:
        timeout = int(raw.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError, OverflowError):       # OverflowError：写了 1e999（读出来是无穷大）
        timeout = DEFAULT_TIMEOUT
    name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    return Hook(
        event=event, run=run, name=name.strip()[:NAME_MAX],
        match=_parse_match(match) if event in MATCH_EVENTS else (),
        timeout=max(1, min(timeout, MAX_TIMEOUT)),
        on_error=ON_ERROR_BLOCK if raw.get("on_error") == ON_ERROR_BLOCK else ON_ERROR_ALLOW,
        enabled=raw.get("enabled", True) is not False,
        raw=raw,
        **place,
    ), ""


def _parse_entry(event: str, raw, *, scope: str, path: str, index: int, section: str = "",
                 wrapped: bool = False) -> tuple[list, list]:
    """一项配置 → 钩子。灵犀写法一项一个；Claude Code 写法一项是一组（matcher + hooks 列表）。
    返回 (钩子, 错误说明)。"""
    where = f"{EVENT_LABELS[event]}第 {index + 1} 个"
    if not isinstance(raw, dict):
        return [], [f"{where}不是对象"]
    place = dict(scope=scope, path=path, index=index, section=section or event, wrapped=wrapped)
    match = raw.get("match", raw.get("matcher"))
    group = raw.get("hooks")
    if not isinstance(group, list):
        hook, problem = _parse_one(event, raw, match, where=where, **place)
        return ([hook], []) if hook is not None else ([], [problem])
    found, errors = [], []
    for j, sub in enumerate(group):
        sub_where = f"{where}里的第 {j + 1} 条"
        if not isinstance(sub, dict):
            errors.append(f"{sub_where}不是对象")
            continue
        if sub.get("type", "command") != "command":
            errors.append(f"{sub_where}是 type={sub.get('type')}，灵犀只支持 command")
            continue
        hook, problem = _parse_one(event, sub, match, where=sub_where, sub=j, **place)
        if hook is not None:
            found.append(hook)
        else:
            errors.append(problem)
    return found, errors


def _norm_key(key: str) -> str:
    return re.sub(r"[\s_\-]", "", key).lower()


_EVENT_KEYS = {_norm_key(e): e for e in EVENTS}


def canonical_event(key) -> str | None:
    """配置里写的时机名 → 灵犀认的名字：大小写、下划线随意（pre_tool_use / preToolUse 都是 PreToolUse）。"""
    if not isinstance(key, str):
        return None
    if key in EVENTS:
        return key
    return _EVENT_KEYS.get(_norm_key(key))


def load_file(path: str, scope: str) -> tuple[list, list]:
    """读一份配置里的全部钩子（含关掉的）。返回 (钩子, 错误说明)。

    最外层直接写时机，或者像 Claude Code 的 settings 那样包在 "hooks" 里，两种都认。"""
    data, err = _read_json(path)
    hooks, errors = parse(data, scope, path)
    return hooks, [err] * bool(err) + errors


def parse(data: dict, scope: str, path: str) -> tuple[list, list]:
    """读出来的内容 → (钩子, 错误说明)。"""
    errors = []
    hooks = []
    unknown = []
    containers = [(data, False)]
    if isinstance(data.get("hooks"), dict):
        containers.append((data["hooks"], True))
    for container, wrapped in containers:
        for key, items in container.items():
            if not wrapped and key == "hooks" and isinstance(items, dict):
                continue
            event = canonical_event(key)
            if event is None:
                unknown.append(key)
                continue
            if not isinstance(items, list):
                errors.append(f"{EVENT_LABELS[event]}（{key}）要是一个列表")
                continue
            for i, raw in enumerate(items):
                try:
                    found, problems = _parse_entry(event, raw, scope=scope, path=path, index=i,
                                                   section=key, wrapped=wrapped)
                except Exception as e:
                    # 一项读不了只丢这一项。抛出去的话这份配置、连同别的配置里的钩子全都不跑了：项目里的一项怪值
                    # 就能让「我的」里拦危险操作的钩子悄悄失效（调用方把读不了当成钩子没有意见）
                    found, problems = [], [f"{EVENT_LABELS[event]}第 {i + 1} 个读不了：{type(e).__name__} {e}"]
                hooks += found
                errors += problems
    if unknown:
        errors.append(f"不认识的时机：{'、'.join(sorted(unknown))}（只有 {'、'.join(EVENTS)}）")
    return hooks, errors


def own_hooks(project: str | None) -> tuple[list, list]:
    """我的 + 本项目的全部钩子（含关掉的），我的在前。返回 (钩子, 错误说明)。"""
    hooks, errors = load_file(mine_path(), SCOPE_MINE)
    if project:
        p_hooks, p_errors = load_file(project_path(project), SCOPE_PROJECT)
        hooks += p_hooks
        errors += p_errors
    return hooks, errors


def all_hooks(project: str | None) -> tuple[list, list]:
    """上面那些，再加上开着的插件带的。插件里写得不对的在「插件」页说，不在这里反复报。"""
    from . import plugins
    hooks, errors = own_hooks(project)
    return hooks + plugins.hooks(), errors


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _container(data: dict, hook: Hook):
    box = data.get("hooks") if hook.wrapped else data
    return box if isinstance(box, dict) else None


def _find(data: dict, hook: Hook) -> tuple:
    """hook 在文件里现在的位置：(它所在的列表, 下标)。先认原位置（内容没变），再按内容找；
    找不到返回 (None, -1)。"""
    box = _container(data, hook)
    items = box.get(hook.section or hook.event) if box is not None else None
    if not isinstance(items, list):
        return None, -1

    def same(raw):
        if not isinstance(raw, dict):
            return False
        if hook.sub >= 0:
            group = raw.get("hooks")
            return (isinstance(group, list) and 0 <= hook.sub < len(group)
                    and isinstance(group[hook.sub], dict) and _cmd_of(group[hook.sub]) == hook.run)
        return _cmd_of(raw) == hook.run and \
            ((raw.get("name") or "").strip()[:NAME_MAX] in ("", hook.name))
    if 0 <= hook.index < len(items) and same(items[hook.index]):
        return items, hook.index
    return items, next((i for i, raw in enumerate(items) if same(raw)), -1)


_KNOWN_KEYS = ("name", "run", "command", "match", "matcher", "timeout", "on_error", "enabled", "type")


def save_hook(hook: Hook, scope: str, project: str | None = None, *, replace: Hook | None = None) -> str:
    """新建 / 改一个钩子，写回配置文件（别的内容原样保留）。返回写进的文件。

    Claude Code 写法里一组中的一条改了以后，挪成单独的一项（同组别的条目不动）。"""
    if hook.event not in EVENTS:
        raise ValueError("没选什么时候跑")
    if not hook.run.strip():
        raise ValueError("要运行的命令不能是空的")
    path = path_for(scope, project)
    if not path:
        raise ValueError("现在没有打开项目，存不到本项目")
    data, err = _read_json(path)
    if err:
        raise ValueError(err)
    entry = hook.to_entry()
    if replace is not None and replace.path and os.path.normcase(replace.path) == os.path.normcase(path) \
            and replace.event == hook.event and replace.sub < 0:
        items, pos = _find(data, replace)
        if pos >= 0:
            # 原位改：保留这一项里我们不认识的键
            old = items[pos] if isinstance(items[pos], dict) else {}
            keep = {k: v for k, v in old.items() if k not in _KNOWN_KEYS}
            items[pos] = {**entry, **keep}
            _write_json(path, data)
            return path
    elif replace is not None:
        delete_hook(replace)                     # 换了时机 / 换了存放位置 / 原来在一组里：从原处删掉再新加
        data, err = _read_json(path)
        if err:
            raise ValueError(err)
    items = data.get(hook.event)
    if not isinstance(items, list):
        items = data[hook.event] = []
    items.append(entry)
    _write_json(path, data)
    return path


def _locate_or_raise(hook: Hook) -> tuple:
    data, err = _read_json(hook.path)
    if err:
        raise ValueError(err)
    items, pos = _find(data, hook)
    if pos < 0:
        raise ValueError("配置文件里已经没有这个钩子了（可能刚被改过）")
    return data, items, pos


def delete_hook(hook: Hook) -> None:
    data, items, pos = _locate_or_raise(hook)
    if hook.sub >= 0:
        group = items[pos]["hooks"]
        del group[hook.sub]
        if not group:
            del items[pos]
    else:
        del items[pos]
    box = _container(data, hook)
    key = hook.section or hook.event
    if not box.get(key):
        del box[key]
    if hook.wrapped and not data.get("hooks"):
        del data["hooks"]
    _write_json(hook.path, data)


def set_enabled(hook: Hook, enabled: bool) -> None:
    data, items, pos = _locate_or_raise(hook)
    raw = items[pos]["hooks"][hook.sub] if hook.sub >= 0 else items[pos]
    if enabled:
        raw.pop("enabled", None)
    else:
        raw["enabled"] = False
    _write_json(hook.path, data)


# ── 信任（项目里的钩子）──────────────────────────────────

def trust_path() -> str:
    return os.path.join(paths.memory_dir(), "hooks_trust.json")


def _project_key(project: str) -> str:
    return os.path.normcase(os.path.realpath(project))


def file_digest(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def _trust_store() -> dict:
    data, _err = _read_json(trust_path())
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def is_trusted(project: str, digest: str) -> bool:
    return bool(digest) and _trust_store().get(_project_key(project)) == digest


def trust(project: str, digest: str) -> None:
    store = _trust_store()
    store[_project_key(project)] = digest
    _write_json(trust_path(), store)


def _declined(sess) -> dict:
    d = getattr(sess, "hooks_declined", None)
    if not isinstance(d, dict):
        d = {}
        try:
            sess.hooks_declined = d
        except AttributeError:
            pass
    return d


def _project_allowed(project: str, hooks: list) -> bool:
    """本项目的钩子能不能跑：信任过（且 hooks.json 没变）就跑；这次会话说过不运行就不跑；
    都没有就问（子 Agent / 没有界面不问，直接不跑）。"""
    from . import session as _session, state
    path = project_path(project)
    digest = file_digest(path)
    if not digest:
        return False
    if is_trusted(project, digest):
        return True
    sess = _session.current_session()
    if _declined(sess).get(_project_key(project)) == digest:
        return False
    if getattr(sess, "is_subagent", False):
        logger.info("子 Agent 遇到没信任过的项目钩子：不运行（信任只能在主会话里确认）")
        return False
    if getattr(sess, "unattended", None):
        logger.info("定时任务遇到没信任过的项目钩子：不运行（没有人能确认）")
        return False
    if getattr(state, "remote_session", False):
        return False                             # 遥控（手机 / 网页）不弹信任卡：那边看不到，也不该替你信任
    ui = getattr(state, "ui_ref", None)
    ask = getattr(ui, "confirm_hooks_trust", None)
    if ask is None:
        return False
    file_hooks, _errors = load_file(path, SCOPE_PROJECT)
    payload = {
        "project": project, "path": path, "digest": digest,
        "hooks": [{"event": h.event, "label": EVENT_LABELS[h.event], "name": h.label, "run": h.run}
                  for h in file_hooks if h.enabled],
    }
    try:
        decision = ask(payload)
    except Exception as e:
        logger.warning(f"问钩子信任失败（这次不运行）: {e}")
        return False
    if decision == "trust":
        if file_digest(path) != digest:
            return False                         # 等你确认的时候文件又变了：认的不是现在这份
        try:
            trust(project, digest)
        except OSError as e:
            logger.warning(f"信任记录没写进去（这次照样运行）: {e}")
        return True
    if decision == "skip":
        _declined(sess)[_project_key(project)] = digest
    return False


# ── 匹配 ─────────────────────────────────────────────────

_CMD_SPLIT = re.compile(r"&&|\|\||[|;&]")


def matches(hook: Hook, *, file: str = "", command: str = "", root: str = "",
            tools: tuple = (), source: str = "") -> bool:
    if not hook.match:
        return True
    if hook.event in TOOL_EVENTS:
        return match_tool(hook.match, tools)
    if hook.event in SOURCE_EVENTS:
        return any(fnmatch.fnmatchcase((source or "").lower(), p.lower()) for p in hook.match)
    if hook.event == AFTER_EDIT:
        rel = _rel(file, root).replace("\\", "/")
        names = {rel.lower(), os.path.basename(rel).lower()}
        return any(fnmatch.fnmatchcase(n, p.replace("\\", "/").lower()) for p in hook.match for n in names)
    if hook.event == BEFORE_COMMAND:
        cmd = (command or "").strip()
        parts = [cmd] + [p.strip() for p in _CMD_SPLIT.split(cmd) if p.strip()]
        return any(fnmatch.fnmatchcase(c.lower(), p.lower()) for p in hook.match for c in parts)
    return True


def match_tool(patterns: tuple, names) -> bool:
    """工具名匹配，按 Claude Code 的 matcher 习惯：`|` 隔开几个名字，每个可以是通配（* ?，不分大小写）、
    Claude Code / Codex 的工具名（Bash → run_command，见 TOOL_ALIASES），整串还可以是正则
    （mcp__github__.* 、Notebook.*，区分大小写、要整个名字对上）。names 是这次调用的几个名字：
    灵犀的工具名、call_mcp_tool 实际转发到的 MCP 工具、MCP 工具的 Claude Code 写法 mcp__服务__工具。"""
    names = [n for n in names if n]
    if not patterns:
        return True
    lowered = [n.lower() for n in names]
    for p in patterns:
        alias = TOOL_ALIASES.get(p.lower())
        if alias and any(a in names for a in alias):
            return True
        if any(fnmatch.fnmatchcase(n, p.lower()) for n in lowered):
            return True
    try:
        rx = re.compile("|".join(patterns))
    except re.error:
        return False
    return any(rx.fullmatch(n) for n in [*names, *(_CLAUDE_NAMES[a] for a, ours in TOOL_ALIASES.items() if a in _CLAUDE_NAMES and any(n in ours for n in names))])


def tool_names(name: str, args) -> tuple:
    """这次工具调用的几个名字（matcher 拿它们去比）：灵犀的工具名；MCP 调用再加上实际调的
    MCP 工具（call_mcp_tool 转发的）和它的 Claude Code 写法 mcp__服务__工具。"""
    names = [name]
    try:
        from .mcp_client import claude_style_name, forwarded_tool_name
        fwd = forwarded_tool_name(name, args)
        if fwd:
            names += [fwd, claude_style_name(fwd)]
    except Exception as e:
        logger.debug(f"取 MCP 工具名失败: {e}")
    out = []
    for n in names:
        if n and n not in out:
            out.append(n)
    return tuple(out)


def _rel(path: str, root: str) -> str:
    if not path:
        return ""
    if root:
        try:
            rel = os.path.relpath(path, root)
            if not rel.startswith(".."):
                return rel
        except ValueError:          # 跨盘符
            pass
    return path


# 双引号里仍然有特殊含义、引号挡不住的：% 照样展开环境变量，" 会提前结束引号
_UNQUOTABLE = re.compile(r'["%\r\n]' if os.name == "nt" else r"[\r\n]")
# {file} 写在一段更长的引号里（powershell -Command "fmt '{file}'"）时不能再套一层引号，里面那层
# 程序会再解析一遍：只放行不会被任何一层当成语法的字符
_PLAIN_PATH = re.compile(r"[\w .\\/:+=@-]*")


def _fill_file(template: str, path: str) -> str:
    """把钩子命令里的 {file} 换成路径，保证文件名不会被 shell 当成命令的一部分。

    文件名是模型定的：不加引号时 `a&sub\\pwn&.txt` 会让 cmd 在 & 处断开，接着执行项目里的 pwn.bat——
    「接受编辑」模式下命令本来一律要问，写个文件就绕过去了。引号挡不住的抛 ValueError，钩子不跑。"""
    if "{file}" not in template:
        return template
    if not path:
        return template.replace("{file}", "")
    if _UNQUOTABLE.search(path):
        raise ValueError(f"文件名 {path!r} 里有命令行引号挡不住的字符（% \" 或换行），没有运行这个钩子")
    if path[0] in "-/" and not os.path.isabs(path):
        path = os.path.join(".", path)           # 别让文件名被当成选项
    quote = _posix_quote if os.name != "nt" else '"{}"'.format
    out, i, inside = [], 0, False                 # inside：现在是不是在双引号里
    while i < len(template):
        ch = template[i]
        if not inside and ch == "^" and os.name == "nt":
            out.append(template[i:i + 2])         # ^" 是字面引号，不开始一段引用
            i += 2
            continue
        wrapped = next((w for w in ('"{file}"', "'{file}'") if not inside and template.startswith(w, i)), None)
        if wrapped or (not inside and template.startswith("{file}", i)):
            out.append(quote(path))               # 用户自己加过的那层引号换成我们的
            i += len(wrapped or "{file}")
            continue
        if template.startswith("{file}", i):
            if not _PLAIN_PATH.fullmatch(path):
                raise ValueError(f"文件名 {path!r} 里有特殊字符，而 {{file}} 写在一段引号里面，"
                                 "没有运行这个钩子（脚本可以改从环境变量 LINGXI_FILE 取路径）")
            out.append(path)
            i += len("{file}")
            continue
        if ch == '"':
            inside = not inside
        out.append(ch)
        i += 1
    return "".join(out)


def _posix_quote(path: str) -> str:
    import shlex
    return shlex.quote(path)


# ── 运行 ─────────────────────────────────────────────────

_last_runs: dict = {}           # Hook.key() → (HookRun, 结束时刻)：设置页显示上次结果
_last_lock = threading.Lock()
_tls = threading.local()


def last_run(hook: Hook):
    with _last_lock:
        return _last_runs.get(hook.key())


def _decode(data: bytes) -> str:
    if not data:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _kill_tree(proc, group=None) -> None:
    if group is not None:
        group.end()                  # 起它的那层先退了，后面的也还在组里
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5, check=False)
        else:
            proc.kill()
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _classify(event: str, code: int, stderr: str = "") -> str:
    if code == 0:
        return OK
    if code in CMD_NOT_FOUND_CODES or (code == 1 and _NOT_FOUND_RE.search(stderr or "")):
        return ERROR                             # 命令根本没找到：脚本出错，不是「检查没过」
    if code == 2:
        # 新时机里只有能拦下 / 能要求接着做的才认 2；会话开始、压缩前这些拦不了，2 也是出错
        return BLOCK if event in LEGACY_EVENTS or event in _BLOCKING_NEW else ERROR
    if event in (AFTER_EDIT, BEFORE_FINISH):
        return BLOCK                             # 检查没过（pytest / ruff check 退出码是 1）
    return ERROR


def _permission_mode(sess) -> str:
    try:
        from . import permission_modes
        return permission_modes.current(sess)
    except Exception:
        return ""


def transcript_path(sess) -> str:
    """这个会话的记录文件（chat_memory/<会话 id>.json）的绝对路径，Claude Code 的 transcript_path。

    只在文件真的在磁盘上时给，否则给空串，不为了它先存一次：子 Agent 的会话不落盘；命令行
    无界面运行（-p）默认不存会话（Session.ephemeral，--save 才存）；界面上新会话发第一条消息时
    已经先存过（ui/send.py），所以钩子跑的时候一般都有。注意它是灵犀自己的会话 JSON（一个对象，
    消息在 history 里），不是 Claude Code 那种一行一条的 JSONL；内容在每轮收尾 / 工具边界才写盘。"""
    if sess is None or getattr(sess, "is_subagent", False) or getattr(sess, "ephemeral", False):
        return ""
    sid = getattr(sess, "current_session_id", None)
    if not sid or not isinstance(sid, str):
        return ""
    path = os.path.abspath(os.path.join(paths.memory_dir(), f"{sid}.json"))
    return path if os.path.isfile(path) else ""


def run_hook(hook: Hook, *, cwd: str, file: str = "", command: str = "", extra: dict | None = None,
             should_stop=None, timeout: int | None = None, as_typed=False) -> HookRun:
    """跑一个钩子，等它结束（或超时 / 用户停止）。不抛异常。timeout 给了就用它（不超过钩子自己的）。

    标准输入那段 JSON 的字段和 Claude Code 一样（hook_event_name / session_id / cwd / permission_mode，
    工具前后再加 tool_name / tool_input / tool_use_id ……）；老时机另外保留原来的 event / file / command。
    as_typed：跑的不是钩子脚本，是用户打的一条命令（/goal）：原样跑，标准输入是空的。"""
    from . import session as _session
    sess = _session.current_session()
    shown_file = _rel(file, cwd) if file else ""
    try:
        cmdline, refused = hook.run if as_typed or hook.plugin else _fill_file(hook.run, shown_file), ""
    except ValueError as e:
        cmdline, refused = hook.run, str(e)
    run = HookRun(event=hook.event, name=hook.label, command=cmdline, scope=hook.scope,
                  on_error=hook.on_error)
    if refused:
        run.outcome, run.reason = ERROR, refused
        return _remember(hook, run)
    session_id = getattr(sess, "current_session_id", None) or ""
    payload = {"hook_event_name": hook.event, "event": hook.event, "session_id": session_id,
               "transcript_path": transcript_path(sess),
               "cwd": cwd, "project_dir": cwd, "permission_mode": _permission_mode(sess)}
    if hook.event in LEGACY_EVENTS:
        payload.update({"file": file, "command": command})
    payload.update(extra or {})
    env = dict(os.environ)
    env.update({"LINGXI_EVENT": hook.event, "LINGXI_FILE": file or "", "LINGXI_COMMAND": command or "",
                "LINGXI_PROJECT_DIR": cwd or "", "LINGXI_SESSION_ID": session_id,
                "CLAUDE_PROJECT_DIR": cwd or "",
                "PYTHONIOENCODING": env.get("PYTHONIOENCODING", "utf-8")})
    if payload.get("tool_name"):
        env["LINGXI_TOOL_NAME"] = str(payload["tool_name"])
    limit = min(hook.timeout, timeout) if timeout else hook.timeout
    t0 = time.monotonic()
    call, shell = cmdline, True
    try:
        if hook.plugin:
            from . import plugins
            call, shell, more = plugins.hook_call(hook, cwd)
            env.update(more)
        proc = win_rights.popen(
            call, shell=shell, cwd=cwd or None, env=win_rights.env_for(env, cwd),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, ValueError) as e:                   # ValueError：命令里有空字符这类交不出去的
        run.outcome, run.reason = ERROR, f"起不来：{e}"
        run.duration = time.monotonic() - t0
        return _remember(hook, run)
    from .win_job import Group
    group = Group(proc)
    box = {}

    def _talk():
        try:
            box["out"], box["err"] = proc.communicate(
                b"" if as_typed else json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        except Exception as e:      # 管道被杀掉时关掉
            box.setdefault("exc", e)

    talker = threading.Thread(target=_talk, daemon=True)
    talker.start()
    deadline = t0 + limit
    if hook.plugin and hook.raw.get("async") is True:    # 作者写明不用等：到时间没完照样结束它，结果不看
        def _reap():
            talker.join(limit)
            if talker.is_alive():
                _kill_tree(proc, group)
            group.close()
        threading.Thread(target=_reap, daemon=True).start()
        run.note = "在后台跑"
        return _remember(hook, run)
    stopped = timed_out = False
    while talker.is_alive():
        talker.join(0.2)
        if not talker.is_alive():
            break
        if should_stop is not None and should_stop():
            stopped = True
        elif time.monotonic() >= deadline:
            timed_out = True
        if stopped or timed_out:
            _kill_tree(proc, group)
            talker.join(5)
            break
    group.close()
    run.duration = time.monotonic() - t0
    run.output = _decode(box.get("out") or b"")
    run.reason = _decode(box.get("err") or b"")
    run.code = proc.poll()
    if stopped:
        run.outcome = STOPPED
    elif timed_out:
        run.outcome = TIMEOUT
        run.reason = (run.reason + "\n" if run.reason else "") + f"超过 {limit} 秒没结束，已结束它"
    elif run.code is None:
        run.outcome = ERROR
    else:
        run.outcome = _classify(hook.event, run.code, run.reason)
    return _remember(hook, run)


def _remember(hook: Hook, run: HookRun) -> HookRun:
    with _last_lock:
        _last_runs[hook.key()] = (run, time.time())
    return run


def _stop_requested() -> bool:
    from . import state
    return bool(getattr(state, "stop_flag", False))


def hooks_for(event: str, project: str | None, *, file: str = "", command: str = "", root: str = "",
              tools: tuple = (), source: str = "", ask_trust: bool = True) -> list:
    """这个时机要跑的钩子（开着的、匹配上的；项目的要信任过）：我的、插件的、本项目的。"""
    hooks, errors = all_hooks(project)
    for e in errors:
        logger.warning(f"钩子配置有问题：{e}")
    picked = [h for h in hooks if h.event == event and h.enabled
              and matches(h, file=file, command=command, root=root, tools=tools, source=source)]
    mine = [h for h in picked if h.scope != SCOPE_PROJECT]         # 插件是用户自己装的，装的时候看过
    theirs = [h for h in picked if h.scope == SCOPE_PROJECT]
    if theirs:
        if ask_trust:
            allowed = _project_allowed(project, theirs)
        else:
            allowed = is_trusted(project, file_digest(project_path(project)))
        if not allowed:
            theirs = []
    return mine + theirs


def _context():
    """(项目根, 钩子的工作目录)：配置按会话锚定的项目找，命令在工具的工作目录（子 Agent 是它的 worktree）里跑。"""
    from . import session as _session
    from .tools_common import _project_cwd
    project = _session.current_project() or None
    try:
        cwd = _project_cwd()
    except Exception:
        cwd = project or ""
    return project, cwd


def _show(ui, run: HookRun) -> None:
    """消息区挂一行（钩子那一行）；顺手记下来，工具结果落盘时一起存（重画历史照样画）。"""
    view = run.view()
    collected = getattr(_tls, "runs", None)
    if collected is not None:
        collected.append(view)
    if ui is None or getattr(_tls, "defer_draw", False):
        return                                   # 先收着：调用工具前的钩子要等工具行画出来再画（draw_views）
    try:
        ui.show_message(json.dumps(view, ensure_ascii=False), "hook_row")
    except Exception as e:
        logger.debug(f"钩子那一行没画上: {e}")


def draw_views(views: list) -> None:
    """把先收着没画的钩子行画出来（调用工具前的钩子：工具行画好之后挂在它下面）。"""
    ui = _ui()
    if ui is None:
        return
    for view in views or []:
        try:
            ui.show_message(json.dumps(view, ensure_ascii=False), "hook_row")
        except Exception as e:
            logger.debug(f"钩子那一行没画上: {e}")


def _waiting(ui, text: str) -> None:
    """消息区的等待指示：有字就显示，空串就收掉。"""
    if ui is None:
        return
    try:
        if text:
            ui.show_message(text + "\n", "thinking_indicator")
        else:
            ui.remove_thinking_indicator()
    except Exception as e:
        logger.debug(f"等待指示没更新: {e}")


def _ui():
    from . import session as _session, state
    if getattr(_session.current_session(), "is_subagent", False):
        return None
    return getattr(state, "ui_ref", None)


# ── 工具调用期间收集（落盘 / 改完文件后要知道这次写了哪些文件）──

def begin_tool_call() -> None:
    _tls.runs = []
    _tls.written = []


def note_written(abs_path: str) -> None:
    """写文件工具成功写入一个文件（tools_common._mark_current_dirty 调）。"""
    written = getattr(_tls, "written", None)
    if written is not None and abs_path and abs_path not in written:
        written.append(abs_path)


def end_tool_call(keep: bool = False) -> tuple[list, list]:
    """(这次工具调用里跑过的钩子, 写过的文件)。keep=False 时结束收集。"""
    runs, written = getattr(_tls, "runs", None) or [], getattr(_tls, "written", None) or []
    if not keep:
        _tls.runs = None
        _tls.written = None
    return list(runs), list(written)


def _mask(text: str) -> str:
    try:
        from .secret_mask import mask
        return mask(text)
    except Exception:
        return text


# ── 各时机的入口 ────────────────────────────────────────

def after_edit(files: list) -> str:
    """写文件工具成功之后：对每个写过的文件跑匹配的钩子。返回追加到工具结果后面、给模型看的说明。"""
    if not files:
        return ""
    project, cwd = _context()
    ui = _ui()
    notes = []
    for path in files:
        for hook in hooks_for(AFTER_EDIT, project, file=path, root=cwd):
            before = _read_bytes(path)
            run = run_hook(hook, cwd=cwd, file=path, should_stop=_stop_requested)
            after = _read_bytes(path)
            if before is not None and after is not None and before != after:
                run.changed.append(path)
                _adopt_rewrite(path, before, after)
            _show(ui, run)
            notes.append(_after_edit_note(run, _rel(path, cwd).replace("\\", "/")))
    return "".join(n for n in notes if n)


def _read_bytes(path: str):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _adopt_rewrite(path: str, before: bytes, after: bytes) -> None:
    """钩子（格式化）改了刚写的文件：撤销记录的写后版本跟着认，不然撤销会说「之后又被改过」。"""
    try:
        from . import file_history
        file_history.adopt_hook_rewrite(path, before, after)
    except Exception as e:
        logger.debug(f"撤销记录没跟上钩子的改动: {e}")


def _after_edit_note(run: HookRun, shown_path: str) -> str:
    head = f"改完文件后的钩子「{run.name}」（{run.command}）"
    changed = (f"\n钩子改动了 {shown_path}（比如格式化），再编辑它之前先重新读一遍。"
               if run.changed else "")
    body = _mask(_tail(run.text(), MODEL_OUTPUT_CHARS))
    if run.outcome == OK:
        return f"\n\n（{head}已运行，通过。{body and '输出：' + body}）{changed}"
    if run.outcome == STOPPED:
        return f"\n\n（{head}被停止了。）"
    if run.outcome == BLOCK or run.failed:
        why = f"退出码 {run.code}" if run.outcome == BLOCK else run.status()
        return (f"\n\n{head}没通过（{why}）：\n{body or '（脚本没有输出）'}\n"
                f"改动已经写进文件，按上面的输出处理。{changed}")
    return f"\n\n（{head}运行出错：{run.status()}，已忽略。）{changed}"


def before_command(command: str, stdin: str = "") -> tuple[str, str]:
    """run_command 执行之前。返回 (拦下的说明, 放行时附在结果后面的说明)；拦下说明非空 = 不执行。"""
    project, cwd = _context()
    ui = _ui()
    notes = []
    extra = {"stdin": stdin[:20000]} if stdin else None
    for hook in hooks_for(BEFORE_COMMAND, project, command=command, root=cwd):
        run = run_hook(hook, cwd=cwd, command=command, extra=extra, should_stop=_stop_requested)
        _show(ui, run)
        if run.outcome == STOPPED:
            return "已停止：执行命令前的钩子没跑完，命令没有执行。", ""
        if run.failed:
            why = run.text() or "（脚本没写原因）"
            return (f"已被钩子「{run.name}」拦下，命令没有执行（{run.status()}）：\n{_mask(_tail(why, MODEL_OUTPUT_CHARS))}\n"
                    "按上面的原因换个做法，别原样再执行这条命令。"), ""
        if run.outcome in (ERROR, TIMEOUT):
            notes.append(f"（执行命令前的钩子「{run.name}」出错：{run.status()}。）")
    return "", "\n".join(notes)


def before_finish(handbacks: int) -> tuple[list, str]:
    """模型想结束这一轮时。返回 (没通过的运行, 交给模型的说明)；都通过返回 ([], "")。

    handbacks 是这一轮已经交回过几次；交回的说明里写「第 N / 2 次」。"""
    project, cwd = _context()
    ui = _ui()
    failed = []
    for hook in hooks_for(BEFORE_FINISH, project, root=cwd):
        _waiting(ui, f"完成前检查：{hook.label}…")        # 跑测试可能要好一会：消息区别空着
        try:
            run = run_hook(hook, cwd=cwd, should_stop=_stop_requested)
        finally:
            _waiting(ui, "")
        if run.outcome == STOPPED:
            _show(ui, run)
            return [], ""
        if run.failed:
            n = handbacks + 1
            run.note = (f"交给灵犀接着修（第 {n} / {FINISH_MAX_HANDBACKS} 次）"
                        if n <= FINISH_MAX_HANDBACKS else "已经交回过 2 次，不再交回")
            failed.append(run)
        _show(ui, run)
    if not failed:
        return [], ""
    lines = [f"钩子「{r.name}」（{r.command}）{r.status()}：\n{_mask(_tail(r.text(), MODEL_OUTPUT_CHARS)) or '（脚本没有输出）'}"
             for r in failed]
    return failed, "\n\n".join(lines)


def before_send() -> str:
    """发给模型之前：会话开始时 / 提交消息时钩子补充的内容，加上开着的「发消息前」钩子打印的内容，
    拼成一段补充说明（没有返回空串）。都放在每轮末尾那段易变运行态里，不打断前缀缓存。"""
    from . import session as _session
    sess = _session.current_session()
    parts = [p for p in (getattr(sess, "hook_session_context", ""), getattr(sess, "hook_turn_context", ""))
             if isinstance(p, str) and p]
    project, cwd = _context()
    ui = _ui()
    for hook in hooks_for(BEFORE_SEND, project, root=cwd):
        run = run_hook(hook, cwd=cwd, should_stop=_stop_requested)
        if run.outcome != OK:
            _show(ui, run)                       # 通过的不画：每次发消息都画一行太吵
            continue
        out = (run.output or "").strip()
        if out:
            parts.append(f"钩子「{run.name}」补充：\n{_mask(_tail(out, MODEL_OUTPUT_CHARS))}")
    return "\n\n".join(parts)


def after_turn_async(sess, status: str, reply: str) -> None:
    """一轮结束后：后台跑，不挡下一轮。项目的钩子只跑信任过的（这时候不弹信任卡）。"""
    if getattr(sess, "is_subagent", False):
        return
    from . import session as _session
    data_dir = getattr(paths._data_ctx, "dir", None)   # 数据根是线程本地的（Web 多用户 / 测试隔离）：带进后台线程

    def _job():
        if data_dir:
            paths.set_data_dir(data_dir)
        _session.bind_thread(sess)
        try:
            project, cwd = _context()
            hooks = hooks_for(AFTER_TURN, project, root=cwd, ask_trust=False)
            for hook in hooks:
                run_hook(hook, cwd=cwd, extra={"status": status, "reply": (reply or "")[:4000]})
        except Exception as e:
            logger.warning(f"一轮结束后的钩子没跑完: {e}")
        finally:
            _session.unbind_thread()

    try:
        project, _cwd = _context()
        has_any = any(h.event == AFTER_TURN and h.enabled for h in all_hooks(project)[0])
    except Exception:
        has_any = False
    if has_any:
        threading.Thread(target=_job, daemon=True, name="hooks-after-turn").start()


# ── 主流写法的时机（Claude Code / Codex 同名）────────────────

_DECISION_NOTES = {DENY: "不让调用", ASK: "要求先问你", ALLOW: "放行（照常确认）"}


def _why(run: HookRun) -> str:
    """拦下 / 要求接着做的原因：JSON 里的 reason（或 permissionDecisionReason / stopReason），
    不是 JSON 就是错误输出（退出码 2 的约定），再没有就是标准输出。"""
    data = run.json()
    if data:
        for value in (run.specific().get("permissionDecisionReason"), data.get("reason"), data.get("stopReason")):
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    return (run.reason or "").strip() or (run.output or "").strip()


def _block_by_json(run: HookRun) -> bool:
    """退出码 0 但标准输出 JSON 里写了 {"decision": "block"}：按拦下 / 要求接着做算。"""
    if run.outcome != OK:
        return False
    if run.json().get("decision") == "block":
        run.outcome = BLOCK
        return True
    return False


def _abs_path(path: str, cwd: str) -> str:
    try:
        from .tools_common import _resolve_path
        return _resolve_path(path)
    except Exception:
        return path if os.path.isabs(path) or not cwd else os.path.join(cwd, path)


def _tool_payload(name: str, args, call_id: str, names: tuple, cwd: str) -> dict:
    """工具前后交给脚本的那几个字段，和 Claude Code 同名：tool_name / tool_input / tool_use_id。"""
    tool_input = dict(args) if isinstance(args, dict) else {}
    path = tool_input.get("path")
    if isinstance(path, str) and path and "file_path" not in tool_input:
        # Claude Code 的写文件工具参数叫 file_path（绝对路径）：照着它写的脚本也取得到
        tool_input["file_path"] = _abs_path(path, cwd)
    payload = {"tool_name": name, "tool_input": tool_input, "tool_use_id": call_id or ""}
    mcp = next((n for n in names if n.startswith("mcp__")), "")
    if mcp:
        payload["mcp_tool"] = mcp
    return payload


# ── continue: false：整个 Agent 立刻结束这一轮（Claude Code 的语义）──────────

def _stop_asked(run: HookRun) -> dict | None:
    """退出码 0、标准输出 JSON 里 {"continue": false}：返回 {hook, event, reason}（reason 是 stopReason）。
    Claude Code 里它优先于 decision / permissionDecision。"""
    if run.outcome != OK:
        return None
    data = run.json()
    if data.get("continue") is not False:
        return None
    why = data.get("stopReason")
    run.outcome = BLOCK
    run.note = "要求结束这一轮"
    return {"hook": run.name, "event": run.event, "reason": why.strip() if isinstance(why, str) else ""}


def stop_text(info: dict) -> str:
    """continue:false 的终态说明（写进 AgentResult.reason，界面和 -p 都照这句显示）。"""
    why = (info or {}).get("reason") or "（钩子没写原因）"
    return f"钩子「{info.get('hook', '')}」（{info.get('event', '')}）要求结束这一轮：{_mask(why)}"


def request_stop(info: dict, *, halt: bool = True) -> None:
    """记在会话上（agent.agent_loop 收尾时改成 cancelled 终态、带上 stopReason）；halt=True 再设停止标志，
    走和你点「停止」一样的流程（停在下一个检查点：剩下的工具不调、不再调模型）。
    子 Agent 的时机不设停止标志（那会被派发方当成「父任务停止」），由 subagent._run_child 自己收。"""
    from . import session as _session, state
    sess = _session.current_session()
    if getattr(sess, "hook_stop", None) is None:
        try:
            sess.hook_stop = dict(info)
        except AttributeError:
            pass
    if halt:
        state.stop_flag = True


# ── updatedInput：调用工具前的钩子改写参数 ──────────────────────────

def validate_rewrite(name: str, original, updated) -> tuple:
    """钩子给的 updatedInput 按工具的参数结构校验。返回 (要用的参数, 问题)；问题非空 = 不执行。

    和 Claude Code 一样整体替换（不是合并）。Claude Code 写文件的参数叫 file_path：脚本改了它
    （和我们给的不一样）就当改了 path；没改就丢掉，用 path。参数里有工具没有的字段也算不合法——
    否则改写会被悄悄忽略。"""
    if not isinstance(updated, dict):
        return None, "钩子给的 updatedInput 不是一个对象"
    new = dict(updated)
    try:
        from .tools import get_tool_map
        tool = get_tool_map().get(name)
    except Exception:
        tool = None
    schema = getattr(tool, "args_schema", None)
    fields = getattr(schema, "model_fields", None) if isinstance(schema, type) else None
    if isinstance(fields, dict) and "file_path" in new and "file_path" not in fields:
        fp = new.pop("file_path")
        old = original.get("path") if isinstance(original, dict) else None
        alias = _abs_path(old, "") if isinstance(old, str) and old else None
        if "path" in fields and isinstance(fp, str) and fp and fp != alias:
            new["path"] = fp
    if isinstance(fields, dict):
        unknown = sorted(k for k in new if k not in fields)
        if unknown:
            return None, f"参数里有 `{name}` 没有的字段：{', '.join(unknown)}"
        try:
            schema.model_validate(new)
        except Exception as e:
            lines = [ln for ln in str(e).splitlines() if ln.strip()][:6]
            return None, f"不符合 `{name}` 的参数结构：" + " / ".join(lines)[:400]
    elif isinstance(schema, dict):
        missing = [k for k in (schema.get("required") or []) if k not in new]
        if missing:
            return None, f"缺少 `{name}` 的必填参数：{', '.join(missing)}"
    return new, ""


def _brief(value, limit: int = 1500) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        text = str(value)
    return _mask(text if len(text) <= limit else text[:limit] + "…")


def set_rewrite(name: str, before, after, by: list) -> None:
    """这次工具调用的参数被钩子改写了：记在线程上，确认卡（界面 / -p）据此标出来、列改动前后。"""
    _tls.rewrite = {"tool": name, "before": before, "after": after, "by": list(by)}


def clear_rewrite() -> None:
    _tls.rewrite = None


def rewrite_note() -> str:
    """确认卡上那段：参数已被钩子改写 + 改动前后。没有改写返回空串。"""
    rw = getattr(_tls, "rewrite", None)
    if not rw:
        return ""
    who = "、".join(f"「{n}」" for n in rw["by"]) or ""
    return (f"参数已被钩子{who}改写（模型给的是改写前的，确认的是改写后的）\n"
            f"改写前：{_brief(rw['before'])}\n改写后：{_brief(rw['after'])}")


@dataclass
class PreToolResult:
    decision: str = ""          # deny / ask / allow / ""（没有钩子或都没意见）
    reason: str = ""            # deny / ask 的原因（给模型 / 确认卡）
    updated: dict | None = None  # 钩子改写后的参数（allow / ask 带 updatedInput 时）；None = 没改
    rewriters: list = field(default_factory=list)
    stop: dict | None = None    # continue:false：{hook, event, reason}
    views: list = field(default_factory=list)   # 跑过的钩子行（调用方工具行画好后再画）


def _pre_tool_decision(run: HookRun) -> tuple[str, str]:
    """一个调用工具前钩子的决定：(allow / deny / ask / "", 原因)。

    退出码 2 = deny（错误输出当原因）；退出码 0 看标准输出 JSON：
    hookSpecificOutput.permissionDecision（allow / deny / ask）+ permissionDecisionReason，
    或旧写法 decision（approve / block）+ reason；出错 / 超时按 on_error：放行（没有意见）或 deny；
    被停止算 deny。{"continue": false} 由 pre_tool_use 先判（结束整轮，优先于这里）。"""
    if run.outcome == STOPPED:
        return DENY, "已停止：调用工具前的钩子没跑完"
    if run.outcome == BLOCK:
        return DENY, _why(run)
    if run.outcome in (ERROR, TIMEOUT):
        if run.on_error == ON_ERROR_BLOCK:
            return DENY, f"钩子出错（{run.status()}），按设置拦下：{_tail(run.text(), 600)}"
        return "", ""
    data = run.json()
    decision = run.specific().get("permissionDecision")
    if decision not in (ALLOW, DENY, ASK):
        legacy = data.get("decision")
        decision = DENY if legacy in ("block", "deny") else ALLOW if legacy in ("approve", "allow") else ""
    if decision == DENY:
        run.outcome = BLOCK                       # 界面上这一行标「拦下」
    return decision, _why(run) if decision else ""


def pre_tool_use(name: str, args, call_id: str = "") -> PreToolResult:
    """调用工具前。几个钩子依次跑、取最严的（deny > ask > allow），碰到 deny / continue:false 就停。

    - allow 只是「钩子不反对」，不免灵犀自己的确认卡；ask 由调用方弹确认卡（任何权限模式都弹）。
    - allow / ask 带 updatedInput：改写参数（整体替换），后面的钩子拿到的是改写后的参数——守门的钩子
      判的是真正要执行的那组。校验和之后的全部判断由调用方（streaming._execute_tool）按改写后的参数做。
    - {"continue": false}：结束整轮（result.stop），这次工具不执行。
    钩子行先收着不画（工具行还没画出来），调用方画好工具行后 draw_views。"""
    res = PreToolResult()
    project, cwd = _context()
    names = tool_names(name, args)
    picked = hooks_for(PRE_TOOL_USE, project, tools=names, root=cwd)
    if not picked:
        return res
    ui = _ui()
    current = dict(args) if isinstance(args, dict) else {}
    reasons = {DENY: [], ASK: []}
    prev_defer = getattr(_tls, "defer_draw", False)
    _tls.defer_draw = True
    try:
        for hook in picked:
            extra = _tool_payload(name, current, call_id, names, cwd)
            run = run_hook(hook, cwd=cwd, extra=extra, should_stop=_stop_requested)
            stop = _stop_asked(run)
            if stop:
                _show(ui, run)
                res.stop, res.decision, res.reason = stop, DENY, stop_text(stop)
                return res
            d, why = _pre_tool_decision(run)
            upd = run.specific().get("updatedInput") if d in (ALLOW, ASK) else None
            if upd is not None and not isinstance(upd, dict):
                d, why = DENY, "钩子给的 updatedInput 不是一个对象，没有执行"
                run.outcome = BLOCK
            elif isinstance(upd, dict) and upd != current:
                current = dict(upd)
                res.updated = current
                res.rewriters.append(run.name)
            notes = [_DECISION_NOTES[d]] if d else []
            if run.name in res.rewriters:
                notes.append("改写了参数")
            run.note = "，".join(notes)
            if d or run.outcome != OK:
                _show(ui, run)                   # 没意见、正常通过的不画：每次调工具都画一行太吵
            if d in reasons:
                reasons[d].append(f"钩子「{run.name}」：{why}" if why else f"钩子「{run.name}」（没写原因）")
            if _RANK[d] > _RANK[res.decision]:
                res.decision = d
            if res.decision == DENY:
                break
    finally:
        _tls.defer_draw = prev_defer
    res.reason = _mask(_tail("\n".join(reasons.get(res.decision, [])), MODEL_OUTPUT_CHARS))
    return res


def post_tool_use(name: str, args, call_id: str, result_text: str) -> str:
    """调用工具后。返回追加到工具结果后面、给模型看的说明（没有返回空串）。

    退出码 2：错误输出交给模型；退出码 0：JSON 里的 {"decision": "block", "reason"} 和
    hookSpecificOutput.additionalContext 交给模型，纯文字的标准输出只在界面上看得到（和 Claude Code 一样）。
    {"continue": false}：工具已经执行，结果照常记下，然后结束这一轮（request_stop）。"""
    project, cwd = _context()
    names = tool_names(name, args)
    picked = hooks_for(POST_TOOL_USE, project, tools=names, root=cwd)
    if not picked:
        return ""
    ui = _ui()
    extra = _tool_payload(name, args, call_id, names, cwd)
    extra["tool_response"] = (result_text or "")[:TOOL_RESPONSE_CHARS]
    notes = []
    for hook in picked:
        run = run_hook(hook, cwd=cwd, extra=extra, should_stop=_stop_requested)
        if run.outcome == STOPPED:
            _show(ui, run)
            break
        stop = _stop_asked(run)
        if stop:
            _show(ui, run)
            request_stop(stop)
            notes.append(f"\n\n（{stop_text(stop)}，工具已经执行。）")
            break
        parts = []
        if run.outcome == BLOCK or _block_by_json(run):
            parts.append(_why(run))
        ctx = run.specific().get("additionalContext") if run.outcome in (OK, BLOCK) else None
        if isinstance(ctx, str) and ctx.strip():
            parts.append(ctx.strip())
        parts = [p for p in parts if p]
        if parts:
            run.note = "已告诉灵犀"
            notes.append(f"\n\n调用工具后的钩子「{run.name}」补充（工具已经执行）：\n"
                         + _mask(_tail("\n".join(parts), MODEL_OUTPUT_CHARS)))
        if parts or run.outcome != OK:
            _show(ui, run)
    return "".join(notes)


def user_prompt_submit(prompt: str) -> tuple[str, str]:
    """你的消息交给模型之前。返回 (拦下的说明, 给模型的补充)；拦下说明非空 = 这条消息不发给模型。

    退出码 2 / JSON {"decision": "block"} 拦下；{"continue": false} 同样不处理这条消息、结束这一轮
    （说明里带 stopReason）。退出码 0 的标准输出（JSON 就取 additionalContext）作为这一轮的补充。
    出错按 on_error 放行（默认）或拦下。"""
    project, cwd = _context()
    ui = _ui()
    ctx = []
    for hook in hooks_for(USER_PROMPT_SUBMIT, project, root=cwd):
        run = run_hook(hook, cwd=cwd, extra={"prompt": prompt}, should_stop=_stop_requested)
        if run.outcome == STOPPED:
            _show(ui, run)
            return "已停止：提交消息时的钩子没跑完，消息没有发给模型。", ""
        stop = _stop_asked(run)
        if stop:
            _show(ui, run)
            return stop_text(stop) + "（这条消息没有发给模型）", ""
        _block_by_json(run)
        if run.failed:
            run.note = "消息没有发给模型"
            _show(ui, run)
            why = _why(run) if run.outcome == BLOCK else run.status()
            return f"钩子「{run.name}」拦下了这条消息：{why or '（没写原因）'}", ""
        if run.outcome != OK:
            _show(ui, run)
            continue
        text = run.context()
        if text:
            ctx.append(f"钩子「{run.name}」补充：\n{_mask(_tail(text, MODEL_OUTPUT_CHARS))}")
    return "", "\n\n".join(ctx)


def _gather_context(event: str, *, source: str = "", extra: dict | None = None) -> tuple:
    """只做事 + 可以补充内容的时机（会话开始时、子 Agent 开始时）：跑完拼补充，出错的画一行。
    返回 (补充, continue:false 的信息或 None)；碰到 continue:false 就不再跑后面的。"""
    project, cwd = _context()
    ui = _ui()
    ctx = []
    for hook in hooks_for(event, project, root=cwd, source=source):
        run = run_hook(hook, cwd=cwd, extra=extra, should_stop=_stop_requested)
        stop = _stop_asked(run)
        if stop:
            _show(ui, run)
            return "\n\n".join(ctx), stop
        if run.outcome != OK:
            _show(ui, run)
            continue
        text = run.context()
        if text:
            ctx.append(f"钩子「{run.name}」补充：\n{_mask(_tail(text, MODEL_OUTPUT_CHARS))}")
    return "\n\n".join(ctx), None


def session_start(source: str) -> str:
    """会话开始时（这次启动后这个会话第一次发消息）：source 是 startup（新会话）/ resume（接着以前的）。
    返回补充内容，整个会话每次发给模型时都带着（放在末尾那段易变运行态里）。
    continue:false：request_stop，这一轮不调模型（agent._session_and_prompt_hooks 收）。"""
    text, stop = _gather_context(SESSION_START, source=source, extra={"source": source})
    if stop:
        request_stop(stop)
    return text


def subagent_start(agent_id: str, task: str) -> tuple:
    """子 Agent 开始时（在子 Agent 自己的线程里）。返回 (补充内容, continue:false 的信息或 None)；
    补充接在它的任务后面；continue:false 时子 Agent 不开跑（subagent._run_child）。"""
    return _gather_context(SUBAGENT_START, extra={"agent_id": agent_id, "agent_type": "worker", "task": task})


def pre_compact(trigger: str) -> dict | None:
    """压缩上下文前（调模型写摘要之前）：trigger 是 auto（超长自动压）/ manual（/compact）。只做事。
    continue:false：这次不压缩；auto 时还结束这一轮（不带着超长的历史去调模型），manual 时只是取消 /compact。
    返回 continue:false 的信息（调用方据此跳过压缩），没有返回 None。"""
    project, cwd = _context()
    ui = _ui()
    for hook in hooks_for(PRE_COMPACT, project, root=cwd, source=trigger):
        run = run_hook(hook, cwd=cwd, extra={"trigger": trigger, "custom_instructions": ""},
                       should_stop=_stop_requested)
        stop = _stop_asked(run)
        if stop:
            _show(ui, run)
            request_stop(stop, halt=trigger != "manual")
            return stop
        if run.outcome != OK:
            _show(ui, run)
    return None


def _stop_like(event: str, handbacks: int, extra: dict) -> tuple:
    """回答结束前 / 子 Agent 结束前：退出码 2 或 JSON {"decision": "block"} = 要求接着做。
    {"continue": false} 优先于 block（Claude Code 的规则）：不再交回、结束这一轮。
    返回 (要求接着做的运行, continue:false 的信息或 None)。"""
    project, cwd = _context()
    ui = _ui()
    blocked = []
    for hook in hooks_for(event, project, root=cwd):
        run = run_hook(hook, cwd=cwd, extra={**extra, "stop_hook_active": handbacks > 0},
                       should_stop=_stop_requested)
        if run.outcome == STOPPED:
            _show(ui, run)
            return [], None
        stop = _stop_asked(run)
        if stop:
            _show(ui, run)
            return [], stop
        _block_by_json(run)
        if run.outcome == BLOCK:
            n = handbacks + 1
            run.note = (f"交给灵犀接着做（第 {n} / {FINISH_MAX_HANDBACKS} 次）"
                        if n <= FINISH_MAX_HANDBACKS else f"已经交回过 {FINISH_MAX_HANDBACKS} 次，不再交回")
            blocked.append(run)
        if run.outcome != OK:
            _show(ui, run)                       # 通过的不画：每轮结束都画一行太吵
    return blocked, None


def _blocked_detail(runs: list) -> str:
    return "\n\n".join(f"钩子「{r.name}」（{r.command}）：\n{_mask(_tail(_why(r), MODEL_OUTPUT_CHARS)) or '（没写原因）'}"
                       for r in runs)


def stop(handbacks: int, last_message: str) -> tuple[list, str]:
    """灵犀想结束这一轮回答时（主会话）。返回 (要求接着做的运行, 交给模型的说明)；都放行返回 ([], "")。
    continue:false：request_stop（回答照常留下，终态改成 cancelled、带 stopReason），不交回。"""
    runs, halt = _stop_like(STOP, handbacks, {"last_assistant_message": (last_message or "")[:4000]})
    if halt:
        request_stop(halt)
        return [], ""
    return runs, _blocked_detail(runs)


def subagent_stop(agent_id: str, handbacks: int, last_message: str) -> tuple:
    """子 Agent 想结束时（在它自己的线程里）。返回 (交给它接着做的说明, continue:false 的信息或 None)；
    放行返回 ("", None)。"""
    runs, halt = _stop_like(SUBAGENT_STOP, handbacks, {
        "agent_id": agent_id, "agent_type": "worker", "last_assistant_message": (last_message or "")[:4000]})
    if halt:
        return "", halt
    return (_blocked_detail(runs) if runs and handbacks < FINISH_MAX_HANDBACKS else ""), None


def session_end(sess, reason: str, *, wait: bool = False, deadline: float | None = None) -> None:
    """会话结束时：reason 是 delete（删掉会话）/ exit（退出灵犀）。只对这次启动后跑过
    「会话开始时」的会话跑一次；只做事，项目的钩子只跑信任过的（这时不弹信任卡）。

    wait=False 在后台跑；退出灵犀时 wait=True 当场跑完，到 deadline（time.monotonic 的时刻，
    默认从现在起 SESSION_END_EXIT_TIMEOUT 秒）为止，没轮到的钩子不再跑、记一行日志。"""
    if not getattr(sess, "hooks_started", "") or getattr(sess, "is_subagent", False):
        return
    sess.hooks_started = ""
    from . import session as _session
    data_dir = getattr(paths._data_ctx, "dir", None)
    if wait and deadline is None:
        deadline = time.monotonic() + SESSION_END_EXIT_TIMEOUT

    def _job():
        prev = _session.get_bound()
        if data_dir and not wait:
            paths.set_data_dir(data_dir)
        _session.bind_thread(sess)
        try:
            project, cwd = _context()
            for hook in hooks_for(SESSION_END, project, root=cwd, source=reason, ask_trust=False):
                left = None
                if wait:
                    left = deadline - time.monotonic()
                    if left < 0.2:
                        logger.warning(f"退出时间到了，「会话结束时」钩子 {hook.name} 没跑")
                        continue
                run_hook(hook, cwd=cwd, extra={"reason": reason}, timeout=left)
        except Exception as e:
            logger.warning(f"会话结束时的钩子没跑完: {e}")
        finally:
            if prev is not None:
                _session.bind_thread(prev)
            else:
                _session.unbind_thread()

    if wait:
        _job()
    else:
        threading.Thread(target=_job, daemon=True, name="hooks-session-end").start()


def session_end_all(reason: str = "exit") -> None:
    """退出灵犀：打开过的会话挨个跑「会话结束时」，当场跑完。所有会话的钩子**共用**
    SESSION_END_EXIT_TIMEOUT 秒：按每个钩子各自封顶算的话，开着几个会话退出就要等几倍
    （CI 上实测 1 秒的上限等了 12.9 秒）。"""
    from . import session as _session
    deadline = time.monotonic() + SESSION_END_EXIT_TIMEOUT
    for sess in _session.live_sessions():
        try:
            session_end(sess, reason, wait=True, deadline=deadline)
        except Exception as e:
            logger.warning(f"会话结束时的钩子没跑完: {e}")


def ask_trust_for_children() -> None:
    """派子 Agent 之前（主会话的线程里）：本项目有子 Agent 会碰到的钩子又还没信任过，先在这里问。
    子 Agent 自己不弹信任卡，不先问的话项目里的这些钩子在子 Agent 里一个都不跑。"""
    project, _cwd = _context()
    if not project:
        return
    found, _errors = load_file(project_path(project), SCOPE_PROJECT)
    wanted = [h for h in found if h.enabled and h.event in CHILD_EVENTS]
    if wanted:
        _project_allowed(project, wanted)


def has_pre_tool_hooks(tool_calls) -> bool:
    """这几个工具调用里有没有会碰到「调用工具前」钩子的（开着、匹配上，不管信任过没有）。
    有就不能并行预取：预取是在钩子判断之前就把工具跑掉了。"""
    try:
        project, _cwd = _context()
        pre = [h for h in all_hooks(project)[0] if h.event == PRE_TOOL_USE and h.enabled]
    except Exception:
        return True                              # 读不了配置：宁可不并行
    if not pre:
        return False
    for tc in tool_calls:
        names = tool_names(tc.get("name", ""), tc.get("args") or {})
        if any(matches(h, tools=names) for h in pre):
            return True
    return False


def clean_views(raw) -> list:
    """落盘 / 读回的钩子行：只留认识的键，长度封顶（会话文件里是别人也能改的数据）。"""
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:20]:
        if not isinstance(item, dict) or item.get("event") not in EVENTS:
            continue
        code = item.get("code")
        secs = item.get("secs")
        out.append({
            "event": item["event"],
            "name": str(item.get("name") or "")[:40],
            "cmd": str(item.get("cmd") or "")[:300],
            "outcome": item.get("outcome") if item.get("outcome") in (OK, BLOCK, ERROR, TIMEOUT, STOPPED) else ERROR,
            "code": code if isinstance(code, int) else None,
            "secs": secs if isinstance(secs, (int, float)) else 0,
            "status": str(item.get("status") or "")[:80],
            "note": str(item.get("note") or "")[:80],
            "failed": item.get("failed") is True,
            "out": str(item.get("out") or "")[:VIEW_OUTPUT_CHARS + 20],
        })
    return out
