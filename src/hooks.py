"""钩子：到了某个时机，自动运行你写好的脚本（设计稿「钩子 · 到了时机自动跑你的脚本」）。

五个时机：
- after_edit      改完文件后：编辑 / 写入 / 追加 / 补丁成功之后。输出追加到这次工具结果里给模型看，不能撤回改动
- before_command  执行命令前：run_command（含后台命令）执行之前，**能拦下**
- before_finish   说完成之前：模型想结束这一轮、而这一轮改过文件时。不通过就把输出交给模型接着修，封顶 2 次
- before_send     发消息前：每次发给模型之前，脚本打印的内容作为运行态补充（放在每轮末尾那段，不打断提示缓存）
- after_turn      一轮结束后：只做事（通知、写日志），不影响灵犀

配置两份，都生效：我的 chat_memory/hooks.json（所有项目）、本项目 <项目>/.lingxi/hooks.json。
项目里的钩子可能是别人写的（clone 下来的仓库），第一次要用时先问信任；hooks.json 内容一变就再问。

脚本的约定和 Claude Code 的钩子一样：工作目录是项目根；环境变量 LINGXI_EVENT / LINGXI_FILE /
LINGXI_COMMAND / LINGXI_PROJECT_DIR / LINGXI_SESSION_ID，标准输入一段 JSON。退出码 0 = 通过，
2 = 拦下（错误输出当原因）。其它退出码：
- 执行命令前、发消息前、一轮结束后：算脚本出错，按这个钩子的 on_error 放行（默认）或拦下；
- 改完文件后、说完成之前：这两个是「检查」，pytest、ruff check 没过退出码是 1，所以非 0 都算没通过——
  只有命令根本没找到（cmd 的 9009）算脚本出错。
超时（默认 60 秒）也算脚本出错。钩子跑的命令本身不再过钩子。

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

from . import paths

logger = logging.getLogger("lingxi")

AFTER_EDIT, BEFORE_COMMAND, BEFORE_FINISH, BEFORE_SEND, AFTER_TURN = (
    "after_edit", "before_command", "before_finish", "before_send", "after_turn")
EVENTS = (AFTER_EDIT, BEFORE_COMMAND, BEFORE_FINISH, BEFORE_SEND, AFTER_TURN)
EVENT_LABELS = {
    AFTER_EDIT: "改完文件后",
    BEFORE_COMMAND: "执行命令前",
    BEFORE_FINISH: "说完成之前",
    BEFORE_SEND: "发消息前",
    AFTER_TURN: "一轮结束后",
}
# 有「匹配」的时机：改完文件后按文件名，执行命令前按命令开头；其余时机没有匹配
MATCH_EVENTS = (AFTER_EDIT, BEFORE_COMMAND)

SCOPE_MINE, SCOPE_PROJECT = "mine", "project"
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
EDIT_TOOLS = frozenset({"write_file", "edit_file", "append_file", "apply_patch"})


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
        """没通过（拦下 / 检查没过），或者出错且这个钩子设了出错就拦下。"""
        if self.outcome == BLOCK:
            return True
        return self.outcome in (ERROR, TIMEOUT) and self.on_error == ON_ERROR_BLOCK

    def text(self) -> str:
        """给人 / 给模型看的脚本输出：错误输出在前（拦下的原因），标准输出在后。"""
        parts = [p.strip("\n") for p in (self.reason, self.output) if p and p.strip()]
        return "\n".join(parts)

    def status(self) -> str:
        """状态那一小段：✓ 0.3s / 拦下 · 退出码 2 / ✗ 没通过 · 退出码 1 / 出错 · 退出码 9009（已放行）……"""
        secs = _secs(self.duration)
        if self.outcome == OK:
            return f"✓ {secs}"
        if self.outcome == STOPPED:
            return "已停止"
        if self.outcome == BLOCK:
            head = "拦下" if self.event == BEFORE_COMMAND else "✗ 没通过"
            return f"{head} · 退出码 {self.code}"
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


def _parse_entry(event: str, raw, *, scope: str, path: str, index: int) -> tuple[Hook | None, str]:
    if not isinstance(raw, dict):
        return None, f"{EVENT_LABELS[event]}第 {index + 1} 个不是对象"
    run = raw.get("run")
    if not isinstance(run, str) or not run.strip():
        return None, f"{EVENT_LABELS[event]}第 {index + 1} 个没写 run（要运行的命令）"
    try:
        timeout = int(raw.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    return Hook(
        event=event, run=run.strip(), name=name.strip()[:NAME_MAX],
        match=_parse_match(raw.get("match")) if event in MATCH_EVENTS else (),
        timeout=max(1, min(timeout, MAX_TIMEOUT)),
        on_error=ON_ERROR_BLOCK if raw.get("on_error") == ON_ERROR_BLOCK else ON_ERROR_ALLOW,
        enabled=raw.get("enabled", True) is not False,
        scope=scope, path=path, index=index,
    ), ""


def load_file(path: str, scope: str) -> tuple[list, list]:
    """读一份配置里的全部钩子（含关掉的）。返回 (钩子, 错误说明)。"""
    data, err = _read_json(path)
    errors = [err] if err else []
    hooks = []
    for event in EVENTS:
        items = data.get(event)
        if items is None:
            continue
        if not isinstance(items, list):
            errors.append(f"{EVENT_LABELS[event]}（{event}）要是一个列表")
            continue
        for i, raw in enumerate(items):
            hook, problem = _parse_entry(event, raw, scope=scope, path=path, index=i)
            if hook is not None:
                hooks.append(hook)
            else:
                errors.append(problem)
    unknown = sorted(k for k in data if k not in EVENTS)
    if unknown:
        errors.append(f"不认识的时机：{'、'.join(unknown)}（只有 {'、'.join(EVENTS)}）")
    return hooks, errors


def all_hooks(project: str | None) -> tuple[list, list]:
    """我的 + 本项目的全部钩子（含关掉的），我的在前。返回 (钩子, 错误说明)。"""
    hooks, errors = load_file(mine_path(), SCOPE_MINE)
    if project:
        p_hooks, p_errors = load_file(project_path(project), SCOPE_PROJECT)
        hooks += p_hooks
        errors += p_errors
    return hooks, errors


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _locate(data: dict, hook: Hook) -> int:
    """hook 在文件里现在的位置：先认原位置（内容没变），再按内容找；找不到返回 -1。"""
    items = data.get(hook.event)
    if not isinstance(items, list):
        return -1

    def same(raw):
        return isinstance(raw, dict) and raw.get("run", "").strip() == hook.run and \
            ((raw.get("name") or "").strip()[:NAME_MAX] in ("", hook.name))
    if 0 <= hook.index < len(items) and same(items[hook.index]):
        return hook.index
    return next((i for i, raw in enumerate(items) if same(raw)), -1)


def save_hook(hook: Hook, scope: str, project: str | None = None, *, replace: Hook | None = None) -> str:
    """新建 / 改一个钩子，写回配置文件（别的内容原样保留）。返回写进的文件。"""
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
            and replace.event == hook.event:
        pos = _locate(data, replace)
        items = data.setdefault(hook.event, [])
        if pos >= 0:
            # 原位改：保留这一项里我们不认识的键
            old = items[pos] if isinstance(items[pos], dict) else {}
            keep = {k: v for k, v in old.items()
                    if k not in ("name", "run", "match", "timeout", "on_error", "enabled")}
            items[pos] = {**entry, **keep}
            _write_json(path, data)
            return path
    elif replace is not None:
        delete_hook(replace)                     # 换了时机 / 换了存放位置：从原处删掉再新加
        data, err = _read_json(path)
        if err:
            raise ValueError(err)
    items = data.get(hook.event)
    if not isinstance(items, list):
        items = data[hook.event] = []
    items.append(entry)
    _write_json(path, data)
    return path


def delete_hook(hook: Hook) -> None:
    data, err = _read_json(hook.path)
    if err:
        raise ValueError(err)
    pos = _locate(data, hook)
    if pos < 0:
        raise ValueError("配置文件里已经没有这个钩子了（可能刚被改过）")
    del data[hook.event][pos]
    if not data[hook.event]:
        del data[hook.event]
    _write_json(hook.path, data)


def set_enabled(hook: Hook, enabled: bool) -> None:
    data, err = _read_json(hook.path)
    if err:
        raise ValueError(err)
    pos = _locate(data, hook)
    if pos < 0:
        raise ValueError("配置文件里已经没有这个钩子了（可能刚被改过）")
    raw = data[hook.event][pos]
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


def matches(hook: Hook, *, file: str = "", command: str = "", root: str = "") -> bool:
    if not hook.match:
        return True
    if hook.event == AFTER_EDIT:
        rel = _rel(file, root).replace("\\", "/")
        names = {rel.lower(), os.path.basename(rel).lower()}
        return any(fnmatch.fnmatchcase(n, p.replace("\\", "/").lower()) for p in hook.match for n in names)
    if hook.event == BEFORE_COMMAND:
        cmd = (command or "").strip()
        parts = [cmd] + [p.strip() for p in _CMD_SPLIT.split(cmd) if p.strip()]
        return any(fnmatch.fnmatchcase(c.lower(), p.lower()) for p in hook.match for c in parts)
    return True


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


def _kill_tree(proc) -> None:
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
        return BLOCK
    if event in (AFTER_EDIT, BEFORE_FINISH):
        return BLOCK                             # 检查没过（pytest / ruff check 退出码是 1）
    return ERROR


def run_hook(hook: Hook, *, cwd: str, file: str = "", command: str = "", extra: dict | None = None,
             should_stop=None) -> HookRun:
    """跑一个钩子，等它结束（或超时 / 用户停止）。不抛异常。"""
    from . import session as _session
    sess = _session.current_session()
    shown_file = _rel(file, cwd) if file else ""
    cmdline = hook.run.replace("{file}", subprocess.list2cmdline([shown_file]) if shown_file else "")
    run = HookRun(event=hook.event, name=hook.label, command=cmdline, scope=hook.scope,
                  on_error=hook.on_error)
    payload = {"event": hook.event, "session_id": getattr(sess, "current_session_id", None) or "",
               "project_dir": cwd, "file": file, "command": command, **(extra or {})}
    env = dict(os.environ)
    env.update({"LINGXI_EVENT": hook.event, "LINGXI_FILE": file or "", "LINGXI_COMMAND": command or "",
                "LINGXI_PROJECT_DIR": cwd or "", "LINGXI_SESSION_ID": payload["session_id"],
                "PYTHONIOENCODING": env.get("PYTHONIOENCODING", "utf-8")})
    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(
            cmdline, shell=True, cwd=cwd or None, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        run.outcome, run.reason = ERROR, f"起不来：{e}"
        run.duration = time.monotonic() - t0
        return _remember(hook, run)
    box = {}

    def _talk():
        try:
            box["out"], box["err"] = proc.communicate(
                json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        except Exception as e:      # 管道被杀掉时关掉
            box.setdefault("exc", e)

    talker = threading.Thread(target=_talk, daemon=True)
    talker.start()
    deadline = t0 + hook.timeout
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
            _kill_tree(proc)
            talker.join(5)
            break
    run.duration = time.monotonic() - t0
    run.output = _decode(box.get("out") or b"")
    run.reason = _decode(box.get("err") or b"")
    run.code = proc.poll()
    if stopped:
        run.outcome = STOPPED
    elif timed_out:
        run.outcome = TIMEOUT
        run.reason = (run.reason + "\n" if run.reason else "") + f"超过 {hook.timeout} 秒没结束，已结束它"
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
              ask_trust: bool = True) -> list:
    """这个时机要跑的钩子（开着的、匹配上的；项目的要信任过），我的在前。"""
    hooks, errors = all_hooks(project)
    for e in errors:
        logger.warning(f"钩子配置有问题：{e}")
    picked = [h for h in hooks if h.event == event and h.enabled
              and matches(h, file=file, command=command, root=root)]
    mine = [h for h in picked if h.scope == SCOPE_MINE]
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
    if ui is None:
        return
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
    """发给模型之前：开着的「发消息前」钩子打印的内容，拼成一段补充说明（没有返回空串）。"""
    project, cwd = _context()
    ui = _ui()
    parts = []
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
