"""插件：一个文件夹打包命令、操作手册、子 Agent、钩子和 MCP 服务，一次装好，一起开关、一起删。

格式是 Claude Code 的：`.claude-plugin/plugin.json`（也认 `.lingxi-plugin/`，优先；没有也行，名字取文件夹名），
`commands/`、`agents/`、`skills/`、`hooks/hooks.json`、`.mcp.json`。只从本机的文件夹装。

- **装就是抄一份**到 `chat_memory/plugins/<名字>/`，里面放一个 `.installed.json`（从哪来、什么时候、开没开）。原来的文件夹
  以后怎么变都不影响；要新的点「更新」，重新看一遍再点头。没有 `.installed.json` 的文件夹不算装过，不加载。
- **会自己跑的（钩子、MCP 服务）装之前全列给用户看**，点了安装才抄；抄完再比一遍，和看过的不一样就不装。装好以后和「我的」钩子一样
  不再问。读一个文件夹（`read`）不运行里面的任何东西。
- **名字都带插件名**（`插件:名字`）：盖不掉自己的和自带的，两个插件也撞不上。
- 里面的话是别人写的：手册、子 Agent 用的时候注明盖不过安全约束和用户的要求；子 Agent 的 model 不认；MCP 一律按需加载。
- 用不上的记在 `unused` 里说出来，不装作装了。只放行一部分才对的（带条件的钩子、要先填设置的服务）宁可不要。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import threading
import time
import uuid
from dataclasses import dataclass, field, replace

from . import hooks as _hooks
from . import paths
from .paths import logger
from .slash_commands import NAME_RE

MANIFESTS = (".lingxi-plugin", ".claude-plugin")
MARK = ".installed.json"
MAX_JSON, MAX_FILES, MAX_BYTES = 256 * 1024, 20_000, 300 * 1024 * 1024
MAX_EACH, MAX_HOOKS, MAX_RUN = 100, 60, 4000            # 一样最多几个；钩子最多几个、一条命令多长：再多用户看不过来
ROOT, DATA, PROJECT = "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "CLAUDE_PROJECT_DIR"
_VAR = re.compile(r"\$\{([A-Za-z_][\w.]*)(?::-([^}]*))?\}")
_SETTING = "${user_config."
# 看见就说一声用不上的：(plugin.json 里的键, 文件或文件夹, 叫什么)
_UNUSED = (("lspServers", ".lsp.json", "语言服务器"), ("outputStyles", "output-styles", "输出样式"), ("workflows", "workflows", "工作流"), ("channels", "", "消息通道"),
           ("", "bin", "bin 里的程序不会加进 PATH"), ("", "settings.json", "自带的设置"), ("", "themes", "主题"), ("", "monitors", "监视器"))


@dataclass(frozen=True)
class Plugin:
    name: str
    folder: str
    title: str = ""
    version: str = ""
    about: str = ""
    commands: tuple = ()         # ((名字, 文件, 写在 plugin.json 里的正文), …)
    agents: tuple = ()           # ((名字, 文件), …)
    skills: tuple = ()           # 手册的文件夹
    hooks: tuple = ()            # hooks.Hook，变量还没换
    servers: dict = field(default_factory=dict)          # 服务名 → 配置，变量还没换
    unused: tuple = ()           # 用不上的，一样一句
    start_on: bool = True        # 作者想不想装上就开
    enabled: bool = True
    source: str = ""             # 从哪个文件夹装的
    problem: str = ""            # 装过，可是现在读不了

    @property
    def runs(self) -> bool:
        """有没有会自己跑起来的东西。"""
        return bool(self.hooks or self.servers)

    def what(self) -> tuple:
        """用户点头的是哪些东西：装之前和抄完以后各算一次，得一样。"""
        return (self.name, sorted(c[0] for c in self.commands), sorted(a[0] for a in self.agents), sorted(os.path.relpath(s, self.folder) for s in self.skills),
                [(h.event, h.match, h.run, h.raw) for h in self.hooks], self.servers)


def home() -> str:
    """调用时取，跟着数据根走。"""
    return os.path.join(paths.memory_dir(), "plugins")


# ── 看一个文件夹里有什么 ──

def _json(path) -> dict:
    """不在是空的；读不了、不是对象抛 ValueError。"""
    if not os.path.isfile(path):
        return {}
    try:
        if os.path.getsize(path) > MAX_JSON:
            raise ValueError("太大了")
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError) as e:
        raise ValueError(f"{os.path.basename(path)} 读不了：{e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{os.path.basename(path)} 的最外层要是一个对象")
    return data


def _at(root, rel) -> str:
    """插件里的一个路径；跑到外面、经过链接、不存在的都是空串（链接不抄，认了也没用）。"""
    if not isinstance(rel, str) or not rel.strip() or os.path.isabs(rel) or os.path.splitdrive(rel)[0]:
        return ""
    full = os.path.normpath(os.path.join(root, rel))
    try:
        real = os.path.realpath(full, strict=True)
        inside = full == root or os.path.commonpath((root, full)) == root
    except (OSError, ValueError):
        return ""
    return full if inside and os.path.normcase(real) == os.path.normcase(full) else ""


def _paths(value) -> list:
    return [v for v in (value if isinstance(value, list) else [value]) if v is not None]


def _md_files(root, rel, unused) -> list:
    """rel 是一个 .md，或者一个文件夹（子文件夹里的名字用冒号接）→ [(名字, 文件)]。"""
    at = _at(root, rel)
    if not at:
        return []
    if os.path.isfile(at):
        found = [(os.path.splitext(os.path.basename(at))[0], at)] if at.lower().endswith(".md") else []
    else:
        found = []
        for base, dirs, files in os.walk(at):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and _at(root, os.path.relpath(os.path.join(base, d), root)))
            for f in sorted(files):
                full = os.path.join(base, f)
                if f.lower().endswith(".md") and _at(root, os.path.relpath(full, root)):
                    found.append((os.path.splitext(os.path.relpath(full, at))[0].replace(os.sep, ":"), full))
    good = [(n, f) for n, f in found if all(NAME_RE.match(part) for part in n.split(":"))]
    if len(good) < len(found):
        unused.append("名字里有空格或符号的：" + "、".join(os.path.basename(f) for n, f in found if (n, f) not in good))
    return good


def _commands(root, manifest, unused) -> list:
    """写了 commands 就只看那里，没写看 commands/。"""
    given = manifest.get("commands")
    if isinstance(given, dict):
        out = []
        for name, one in given.items():
            text = one.get("content") if isinstance(one, dict) else None
            file = "" if isinstance(text, str) else _at(root, one.get("source") if isinstance(one, dict) else one)
            if NAME_RE.match(str(name)) and (file or isinstance(text, str)):
                out.append((str(name), file, text if isinstance(text, str) else ""))
            else:
                unused.append(f"命令 {name}")
        return out
    return [(n, f, "") for rel in (_paths(given) if given is not None else ["commands"]) for n, f in _md_files(root, rel, unused)]


def _skills(root, manifest) -> list:
    """skills/ 里的，加上 plugin.json 里点名的；都没有时，根上的 SKILL.md 算一本。"""
    given, out = _paths(manifest.get("skills")), []
    for rel in ["skills", *given]:
        if not (at := _at(root, rel)):
            continue
        here = [at] if _at(root, os.path.join(os.path.relpath(at, root), "SKILL.md")) else [
            os.path.join(at, d) for d in sorted(os.listdir(at)) if _at(root, os.path.relpath(os.path.join(at, d, "SKILL.md"), root))] if os.path.isdir(at) else []
        out += [f for f in here if f not in out]
    if not out and not given and not os.path.isdir(os.path.join(root, "skills")) and _at(root, "SKILL.md"):
        out = [root]
    return out


def _parts(root, manifest, key, default, wrap, unused):
    """hooks、mcpServers：默认的那个文件，加上 plugin.json 里写的（路径、直接写的、好几个）。一个个给出 {…}。"""
    for one in [default, *_paths(manifest.get(key))]:
        if isinstance(one, str):
            at = _at(root, one)
            if not at:
                if one != default:
                    unused.append(f"{key} 指的 {one}（不在插件里）")
                continue
            one = _json(at)
            yield one[wrap] if isinstance(one.get(wrap), dict) else one
        elif isinstance(one, dict):
            yield one[wrap] if isinstance(one.get(wrap), dict) else one


def _read_hooks(root, name, manifest, unused) -> list:
    out = []
    for data in _parts(root, manifest, "hooks", os.path.join("hooks", "hooks.json"), "hooks", unused):
        found, errors = _hooks.parse({k: v for k, v in data.items() if k not in ("description", "$schema", "modules")}, _hooks.SCOPE_PLUGIN, root)
        unused += [e.partition("（只有")[0] for e in errors]
        for h in found:
            args = h.raw.get("args")
            why = "旧时机" if h.event in _hooks.LEGACY_EVENTS else "带 if 条件，灵犀不会判断" if h.raw.get("if") else "要先填设置" if _SETTING in json.dumps(h.raw) else \
                "args 不对" if args is not None and not (isinstance(args, list) and all(isinstance(a, str) for a in args)) else ""
            if why:
                unused.append(f"钩子「{_hooks.EVENT_LABELS[h.event]}」{h.run[:60]}（{why}）")
            elif h.enabled:
                out.append(replace(h, name=(h.name or name)[:_hooks.NAME_MAX], plugin=name, run=_hooks.shown_call(h.run, args or [])))
    return out


def _read_servers(root, manifest, unused) -> dict:
    out = {}
    for data in _parts(root, manifest, "mcpServers", ".mcp.json", "mcpServers", unused):
        for name, cfg in data.items():
            if name.startswith("$"):
                continue
            text = json.dumps(cfg, ensure_ascii=False)
            why = "名字里有空格或符号" if not re.fullmatch(r"[\w.-]{1,60}", name) else "写得不对" if not isinstance(cfg, dict) or not (isinstance(cfg.get("command"), str) or isinstance(cfg.get("url"), str)) or not isinstance(cfg.get("args", []), list) \
                or not isinstance(cfg.get("env") or {}, dict) else "要先填设置" if _SETTING in text else "要带请求头或登录" if any(cfg.get(k) for k in ("headers", "headersHelper", "oauth")) else \
                "要知道是哪个项目，灵犀的服务是所有项目共用的" if "${" + PROJECT in text else "不支持 " + str(cfg["type"]) if cfg.get("type", "stdio") not in ("stdio", "http", "streamable_http", "sse") else ""
            if why:
                unused.append(f"MCP 服务 {name[:60]}（{why}）")
                out.pop(name, None)                      # 后面的盖过前面的，盖它的用不了，也不能退回去用前面那个
            else:
                out[name] = cfg
    return out


def read(folder, name="") -> Plugin:
    """一个文件夹里有哪些东西。name：没写名字时叫什么（默认是文件夹名）。不像插件的抛 ValueError，话能直接给用户看。"""
    root = os.path.realpath(folder)
    if not os.path.isdir(root):
        raise ValueError("这个文件夹不在了")
    manifest = next((m for d in MANIFESTS if (m := _json(os.path.join(root, d, "plugin.json")))), {})
    name = str(manifest.get("name") or name or os.path.basename(root)).strip()
    if not NAME_RE.match(name):
        raise ValueError(f"插件的名字「{name[:60]}」不能用：只能有字母、数字、汉字、- 和 _，不超过 40 个字")
    unused = [f"{word}" for key, file, word in _UNUSED if key and manifest.get(key) or file and os.path.exists(os.path.join(root, file))]
    commands, servers = _commands(root, manifest, unused), _read_servers(root, manifest, unused)
    agents = [a for rel in (_paths(manifest["agents"]) if manifest.get("agents") is not None else ["agents"]) for a in _md_files(root, rel, unused)]
    skills, found = _skills(root, manifest), _read_hooks(root, name, manifest, unused)
    if wants := manifest.get("dependencies"):
        unused.append("它还要别的插件，要用得自己装：" + "、".join(str(d.get("name", d) if isinstance(d, dict) else d)[:60] for d in (wants if isinstance(wants, (list, dict)) else [wants])))
    if not (commands or agents or skills or found or servers):
        raise ValueError(_not_one(root) if not unused else "里面没有灵犀用得上的东西：" + "、".join(unused))
    if len(found) > MAX_HOOKS or any(len(h.run) > MAX_RUN for h in found) or len(json.dumps(servers)) > MAX_JSON // 8:
        raise ValueError(f"钩子或 MCP 服务太多、太长，没法让你看清楚它要运行什么，不装（钩子最多 {MAX_HOOKS} 个，一条命令最多 {MAX_RUN} 字）")
    for word, had in (("命令", commands), ("手册", skills), ("子 Agent", agents)):
        if len(had) > MAX_EACH:
            unused.append(f"{word}只用前 {MAX_EACH} 个，一共 {len(had)} 个")
    line = lambda key, size: " ".join(str(manifest.get(key) or "").split())[:size]                                       # noqa: E731
    return Plugin(name, root, line("displayName", 60), line("version", 30), line("description", 300), tuple(commands[:MAX_EACH]), tuple(agents[:MAX_EACH]),
                  tuple(skills[:MAX_EACH]), tuple(found), servers, tuple(dict.fromkeys(unused)), manifest.get("defaultEnabled") is not False)


def _not_one(root) -> str:
    """选的不是插件：是一堆插件的合集就说选哪个。"""
    inside = []
    try:
        listed = _json(os.path.join(root, ".claude-plugin", "marketplace.json")).get("plugins")
        inside = [p["source"] for p in listed if isinstance(p, dict) and _at(root, p.get("source"))] if isinstance(listed, list) else []
        for near in (root, os.path.join(root, "plugins")):
            if not inside and os.path.isdir(near):
                inside = [os.path.relpath(os.path.join(near, d), root) for d in sorted(os.listdir(near)) if any(os.path.isfile(os.path.join(near, d, m, "plugin.json")) for m in MANIFESTS)]
    except (OSError, ValueError):
        pass
    if inside:
        return f"这里面有 {len(inside)} 个插件，要一个一个装。选里面的一个文件夹：" + "、".join(os.path.normpath(p) for p in inside[:20]) + ("……" if len(inside) > 20 else "")
    return "这个文件夹不是插件：没有 .claude-plugin/plugin.json，也没有 commands、skills、agents、hooks 这些文件夹"


# ── 装了哪些 ──

_seen: dict = {}                         # 装着的文件夹 → (那几个文件的时间和大小, 读出来的)：每次调工具都要问有没有钩子，不能回回重读


def _stamp(folder) -> tuple:
    out = []
    for f in (MARK, *(os.path.join(d, "plugin.json") for d in MANIFESTS), os.path.join("hooks", "hooks.json"), ".mcp.json", "commands", "agents", "skills"):
        try:
            st = os.stat(os.path.join(folder, f))
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _one(name, folder) -> Plugin | None:
    try:
        mark = _json(os.path.join(folder, MARK))
    except ValueError as e:
        return Plugin(name, folder, enabled=False, problem=str(e))
    if not mark:
        return None
    on, source = mark.get("enabled") is True, str(mark.get("from") or "")
    try:
        return replace(read(folder, name), name=name, enabled=on, source=source)
    except (OSError, ValueError) as e:
        return Plugin(name, folder, enabled=on, source=source, problem=str(e))


def installed() -> list:
    """装过的，关着的、读不了的也在里面。"""
    out = []
    try:
        names = sorted(n for n in os.listdir(home()) if NAME_RE.match(n))
    except OSError:
        return out
    for name in names:
        folder = os.path.join(home(), name)
        stamp = _stamp(folder)
        if _seen.get(folder, (None,))[0] != stamp:
            _seen[folder] = stamp, _one(name, folder)
        out.append(_seen[folder][1])
    return [p for p in out if p is not None]


def active() -> list:
    """开着的、读得了的。"""
    return [p for p in installed() if p.enabled and not p.problem]


def find(name) -> Plugin | None:
    return next((p for p in installed() if p.name.casefold() == str(name).casefold()), None)


# ── 交给别处用的：变量换好 ──

def data_dir(name) -> str:
    """插件自己存东西的地方，更新不会丢。"""
    return os.path.join(home(), ".data", name)


def text(p: Plugin, words: str) -> str:
    """命令、手册、子 Agent 的正文：把插件自己的位置填进去。别的 ${…} 是正文，不动。"""
    return words.replace("${" + ROOT + "}", p.folder).replace("${" + DATA + "}", data_dir(p.name))


def fill(p: Plugin, words: str) -> str:
    """配置里的一段：插件自己的位置、环境变量；没有这个环境变量又没写默认值的照原样留着。"""
    own = {ROOT: p.folder, DATA: data_dir(p.name)}
    return _VAR.sub(lambda m: own.get(m[1]) or os.environ.get(m[1]) or (m[2] if m[2] is not None else m[0]), words)


def servers() -> dict:
    """开着的插件带的 MCP 服务：{插件名-服务名: 和 config.json 里一样的配置}。"""
    out = {}
    for p in active():
        for name, cfg in p.servers.items():
            made = {"description": f"插件「{p.title or p.name}」带的" + (f"：{p.about}" if p.about else ""), "plugin": (p.name, name)}
            if isinstance(cfg.get("command"), str):
                command = fill(p, cfg["command"])
                if not os.path.isabs(command) and (command.startswith(".") or "/" in command or "\\" in command):
                    command = os.path.join(p.folder, command)            # 相对路径从插件里算
                made |= {"command": command, "args": [fill(p, str(a)) for a in cfg.get("args") or []], "cwd": fill(p, str(cfg.get("cwd") or "")) or None,
                         "env": {ROOT: p.folder, DATA: data_dir(p.name), **{str(k): fill(p, str(v)) for k, v in (cfg.get("env") or {}).items()}}}
                os.makedirs(data_dir(p.name), exist_ok=True)
            else:
                made |= {"url": fill(p, cfg["url"]), "transport": {"http": "streamable_http"}.get(cfg.get("type"), cfg.get("type") or "auto")}
            out[f"{p.name}-{name}"] = made
    return out


def hooks() -> list:
    return [h for p in active() for h in p.hooks]


_bash_at = None


def bash() -> str:
    """Git 自带的 bash，没有是空串。Windows 自己的那个 bash.exe 是 WSL，不认 C:\\ 开头的路径，不能用。"""
    global _bash_at
    if _bash_at is None or _bash_at and not os.path.isfile(_bash_at):
        git = shutil.which("git") or ""
        up = os.path.dirname(os.path.dirname(git))
        tries = [os.environ.get("CLAUDE_CODE_GIT_BASH_PATH") or "", *(os.path.join(r, "bin", "bash.exe") for r in (up, os.path.dirname(up)) if git),
                 *(os.path.join(os.environ.get(v) or "", "Git", "bin", "bash.exe") for v in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"))]
        _bash_at = next((t for t in tries if t and os.path.isabs(t) and os.path.isfile(t)), "")
    return _bash_at


def _for_cmd(p, words) -> str:
    """没有 bash，交给 cmd：它不认 ${…}。带空格的路径加引号，斜杠换成反的（cmd 把 / 当开关）。"""
    def path(m):
        full = p.folder + m[2].replace("/", "\\")
        return m[1] + full if m[1] or " " not in full else f'"{full}"'
    return fill(p, re.sub(r"([\"']?)\$\{" + ROOT + r"\}([^\s\"'|&;<>]*)", path, words))


def hook_call(hook, cwd) -> tuple[object, bool, dict]:
    """插件的钩子怎么起：(命令, 要不要 shell, 多带的环境变量)。它们是照 bash 写的，有 Git 就用 Git 的 bash。"""
    p = Plugin(hook.plugin, hook.path)
    env = {ROOT: p.folder, DATA: data_dir(p.name)}
    os.makedirs(data_dir(p.name), exist_ok=True)
    fill_all = lambda s: fill(p, s.replace("${" + PROJECT + "}", cwd or ""))                                              # noqa: E731
    if hook.raw.get("args") is not None:                 # 写明了参数的：不过 shell
        program = fill_all(_hooks._cmd_of(hook.raw))
        return [shutil.which(program) or program, *(fill_all(a) for a in hook.raw["args"])], False, env
    if hook.raw.get("shell") == "powershell":
        return [shutil.which("pwsh") or shutil.which("powershell") or "powershell", "-NoProfile", "-NonInteractive", "-Command", fill_all(hook.run)], False, env
    if os.name != "nt":
        return hook.run, True, env
    if at := bash():
        return [at, "-c", hook.run], False, {k: v.replace("\\", "/") for k, v in env.items()} | {PROJECT: (cwd or "").replace("\\", "/")}
    return _for_cmd(p, hook.run.replace("${" + PROJECT + "}", cwd or "")), True, env


# ── 装、开关、删 ──

_lock = threading.Lock()


def _under(path, folder) -> bool:
    path, folder = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _copy(src, dst) -> None:
    """抄一份。链接、.git 不抄；太大的不装。"""
    files = size = 0
    for base, dirs, names in os.walk(src):
        rel = os.path.relpath(base, src)
        dirs[:] = [d for d in dirs if d != ".git" and not _is_link(os.path.join(base, d))]
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for n in names:
            full = os.path.join(base, n)
            if rel == "." and n == MARK or _is_link(full) or not os.path.isfile(full):
                continue
            files, size = files + 1, size + os.path.getsize(full)
            if files > MAX_FILES or size > MAX_BYTES:
                raise ValueError(f"这个文件夹太大了（最多 {MAX_FILES} 个文件、{MAX_BYTES // 1024 // 1024} MB），没有装")
            (shutil.copyfile if os.name == "nt" else shutil.copy)(full, os.path.join(dst, rel, n))


def _is_link(path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _wipe(folder) -> None:
    """删掉整个文件夹，删不干净下次再来。只读的文件先改成能写。"""
    def again(func, path, _why):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass
    shutil.rmtree(folder, onexc=again)


def _sweep() -> None:
    """上次没删干净的、装到一半的。"""
    try:
        left = [n for n in os.listdir(home()) if n.startswith((".old-", ".new-"))]
    except OSError:
        return
    for n in left:
        _wipe(os.path.join(home(), n))


def _spare(kind) -> str:
    return os.path.join(home(), f".{kind}-{uuid.uuid4().hex[:8]}")


def _mark(folder, **values) -> None:
    path = os.path.join(folder, MARK)
    data = {**_json(path), **values}
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(path + ".tmp", path)


def _move_out(p, release) -> str:
    """把装着的那份挪开，返回挪到哪了。被它自己的 MCP 服务占着：先停用、叫 release 放开，再试几次。还不行抛 OSError，那时它还在原处、开关照旧。"""
    away = _spare("old")
    try:
        os.rename(p.folder, away)
        return away
    except OSError:
        if release is None or not p.servers:
            raise
    _mark(p.folder, enabled=False)
    release()
    for _ in range(20):
        try:
            os.rename(p.folder, away)
            return away
        except OSError as e:
            error = e
            time.sleep(0.25)
    _mark(p.folder, enabled=p.enabled)
    raise error


def install(folder, seen: Plugin, release=None) -> Plugin:
    """把 folder 抄一份进来。seen：给用户看过、点了安装的那一份（`read` 的结果）。已经装过的换掉，开关照旧。
    release：装着的那份正被它自己的 MCP 服务占着时叫它放开。没装成抛 ValueError / OSError，原来装着的还在。"""
    if _under(folder, home()) or _under(home(), folder):
        raise ValueError("这个文件夹在灵犀自己的数据里，选插件原来的那个文件夹")
    with _lock:
        _sweep()
        old, fresh = find(seen.name), _spare("new")
        dest = old.folder if old else os.path.join(home(), seen.name)
        try:
            os.makedirs(fresh)
            _copy(os.path.realpath(folder), fresh)
            if read(fresh, seen.name).what() != seen.what():
                raise ValueError("装的时候里面的东西变了，和你刚才看的不一样，没有装。再选一次，重新看看。")
            _mark(fresh, **{"from": os.path.realpath(folder), "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "enabled": old.enabled if old else seen.start_on})
            if not old and os.path.exists(dest):
                raise ValueError(f"{dest} 已经在了，可它不是装上去的，灵犀不动它。先把它挪走。")
            away = _move_out(old, release) if old else ""
            try:
                os.rename(fresh, dest)
            except OSError:
                if away:
                    os.rename(away, dest)
                    _mark(dest, enabled=old.enabled)
                raise
            if away:
                _wipe(away)
        finally:
            if os.path.isdir(fresh):
                _wipe(fresh)
    logger.info(f"插件「{seen.name}」装好了")
    return find(seen.name)


def switch(name, on: bool) -> None:
    with _lock:
        p = find(name)
        if p is None:
            raise ValueError("这个插件已经不在了")
        _mark(p.folder, enabled=bool(on))


def remove(name, release=None) -> None:
    """删掉，它自己存的东西也删。"""
    with _lock:
        _sweep()
        p = find(name)
        if p is None:
            return
        _wipe(_move_out(p, release))
        _wipe(data_dir(p.name))
    logger.info(f"插件「{name}」删掉了")
