"""插件：一个文件夹打包命令、操作手册、子 Agent、钩子和 MCP 服务，一次装好，一起开关、一起删。

格式是 Claude Code 的：`.claude-plugin/plugin.json`（也认 `.lingxi-plugin/`，优先；没有也行，名字取文件夹名），
`commands/`、`agents/`、`skills/`、`hooks/hooks.json`、`.mcp.json`。从本机的文件夹或 `.zip` 压缩包装（压缩包先安全解到系统
临时文件夹里，再和文件夹走同一套规矩）；没有在线市场，模型自己不能装。

- **装就是抄一份**到 `chat_memory/plugins/<名字>/`，里面放一个 `.installed.json`（从哪来、什么时候、开没开）。原来的文件夹
  以后怎么变都不影响；要新的点「更新」，重新看一遍再点头。没有 `.installed.json` 的文件夹不算装过，不加载。
- **会自己跑的（钩子、MCP 服务）装之前全列给用户看**，点了安装才抄；抄完再比一遍，和看过的不一样就不装。装好以后和「我的」钩子一样
  不再问。读一个文件夹（`read`）不运行里面的任何东西。
- **名字都带插件名**（`插件:名字`）：盖不掉自己的和自带的，两个插件也撞不上。
- 里面的话是别人写的：手册、子 Agent 用的时候注明盖不过安全约束和用户的要求；子 Agent 的 model 不认；MCP 一律按需加载。
- 装好以后，抄进来的那份里要自己跑的东西被改过（插件自己的脚本也改得到），就先停着，等用户重新看一遍。
- 用不上的记在 `unused` 里说出来，不装作装了。只放行一部分才对的（带条件的钩子、要先填设置的服务）宁可不要。
- **这里抛一个异常，发消息、调工具就全坏了**：`installed` 接住一切，坏的那个标上 `problem`，别的照用。读一下没读成（文件正被占着）不算坏，
  接着用上次读到的，也不记住。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import locale
import ntpath
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field, replace

from . import hooks as _hooks
from . import paths
from .paths import logger
from .slash_commands import NAME_RE
from .win_job import alive

MANIFESTS = (".lingxi-plugin", ".claude-plugin")
MARK = ".installed.json"
UNPACKED = "lingxi-plugin-"              # 解压缩包用的临时文件夹，名字的开头
MAX_JSON, MAX_FILES, MAX_BYTES = 256 * 1024, 20_000, 300 * 1024 * 1024
MAX_EACH, MAX_HOOKS, MAX_RUN = 100, 60, 4000            # 一样最多几个；钩子最多几个、一条命令多长：再多用户看不过来
ROOT, DATA, PROJECT = "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "CLAUDE_PROJECT_DIR"
_VAR = re.compile(r"\$\{([A-Za-z_][\w.]*)(?::-([^}]*))?\}")
_SETTING, _NUL = "${user_config.", "\\u0000"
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
    source: str = ""             # 从哪个文件夹（压缩包：那个 .zip）装的
    via: str = ""                # 来源是哪一种："" 是文件夹，"zip" 是压缩包
    problem: str = ""            # 装过，可是现在读不了
    written: str = ""            # 会自己跑的那几处，文件里原样写的内容的指纹

    @property
    def runs(self) -> bool:
        """有没有会自己跑起来的东西。"""
        return bool(self.hooks or self.servers)

    def what(self) -> tuple:
        """用户点头的是哪些东西：装之前和抄完以后各算一次，得一样。"""
        return (self.name, sorted(c[0] for c in self.commands), sorted(a[0] for a in self.agents), sorted(os.path.relpath(s, self.folder) for s in self.skills),
                [(h.event, h.match, h.run, h.raw) for h in self.hooks], self.servers)

    def digest(self) -> str:
        """会自己跑的那些的指纹。"""
        return _sum([[(h.event, h.match, h.raw) for h in self.hooks], self.servers])


def home() -> str:
    """调用时取，跟着数据根走。"""
    return os.path.join(paths.memory_dir(), "plugins")


# ── 看一个文件夹里有什么 ──

def _json(path) -> dict:
    """不在是空的。读不了（正被别的程序占着）抛 OSError，写得不对抛 ValueError。"""
    name = os.path.basename(path)
    if not os.path.isfile(path):
        return {}
    if os.path.getsize(path) > MAX_JSON:
        raise ValueError(f"{name} 太大了")
    try:
        with open(path, encoding="utf-8-sig") as f:      # 转一圈是换掉半个表情（单独一个 \ud83d）：它进了系统提示，每条消息都发不出去
            data = json.loads(json.dumps(json.load(f), ensure_ascii=False).encode("utf-8", "replace"))
    except (ValueError, RecursionError) as e:
        raise ValueError(f"{name} 写得不对：{e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{name} 的最外层要是一个对象")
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


def _md_files(root, given, unused) -> list:
    """given：写的几处，每处是一个 .md，或者一个文件夹（子文件夹里的名字用冒号接）→ [(名字, 文件)]。够多了就不再找。"""
    found = {}
    for at in dict.fromkeys(filter(None, (_at(root, rel) for rel in given[:MAX_EACH]))):
        if os.path.isfile(at):
            if at.lower().endswith(".md"):
                found.setdefault(at, os.path.splitext(os.path.basename(at))[0])
            continue
        for base, dirs, files in os.walk(at):
            if len(found) > MAX_EACH:
                break
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "node_modules" and not _is_link(os.path.join(base, d)))
            for full in (os.path.join(base, f) for f in sorted(files) if f.lower().endswith(".md")):
                if not _is_link(full):
                    found.setdefault(full, os.path.splitext(os.path.relpath(full, at))[0].replace(os.sep, ":"))
    odd = [os.path.basename(f) for f, n in found.items() if not all(NAME_RE.match(part) for part in n.split(":"))]
    if odd:
        unused.append("名字里有空格或符号的：" + "、".join(odd[:10]) + ("……" if len(odd) > 10 else ""))
    return [(n, f) for f, n in found.items() if all(NAME_RE.match(part) for part in n.split(":"))]


def _commands(root, manifest, unused) -> list:
    """写了 commands 就只看那里，没写看 commands/。"""
    given = manifest.get("commands")
    if isinstance(given, dict):
        out = []
        for name, one in list(given.items())[:MAX_EACH + 1]:
            text = one.get("content") if isinstance(one, dict) else None
            file = "" if isinstance(text, str) else _at(root, one.get("source") if isinstance(one, dict) else one)
            if NAME_RE.match(str(name)) and (file or isinstance(text, str)):
                out.append((str(name), file, text if isinstance(text, str) else ""))
            else:
                unused.append(f"命令 {name}")
        return out
    return [(n, f, "") for n, f in _md_files(root, _paths(given) if given is not None else ["commands"], unused)]


def _skills(root, manifest) -> list:
    """skills/ 里的，加上 plugin.json 里点名的；都没有时，根上的 SKILL.md 算一本。"""
    given, out = _paths(manifest.get("skills")), []
    for at in dict.fromkeys(filter(None, (_at(root, rel) for rel in ["skills", *given[:MAX_EACH]]))):
        if not os.path.isdir(at):
            continue
        for folder in [at] if os.path.isfile(os.path.join(at, "SKILL.md")) else (os.path.join(at, d) for d in sorted(os.listdir(at))):
            if len(out) <= MAX_EACH and folder not in out and os.path.isfile(file := os.path.join(folder, "SKILL.md")) and _at(root, os.path.relpath(file, root)):
                out.append(folder)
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


def _sum(thing) -> str:
    return hashlib.sha256(json.dumps(thing, sort_keys=True).encode()).hexdigest()


def _read_hooks(root, name, parts, unused) -> list:
    out = []
    for data in parts:
        found, errors = _hooks.parse({k: v for k, v in data.items() if k not in ("description", "$schema", "modules")}, _hooks.SCOPE_PLUGIN, root)
        unused += [e.partition("（只有")[0] for e in errors]
        for h in found:
            args = h.raw.get("args")
            why = "旧时机" if h.event in _hooks.LEGACY_EVENTS else "里面有不能用的字符" if _NUL in json.dumps(h.raw) else "带 if 条件，灵犀不会判断" if h.raw.get("if") else "要先填设置" if _SETTING in json.dumps(h.raw) else \
                "args 不对" if args is not None and not (isinstance(args, list) and all(isinstance(a, str) for a in args)) else ""
            if why:
                unused.append(f"钩子「{_hooks.EVENT_LABELS[h.event]}」{h.run[:60]}（{why}）")
            elif h.enabled:
                out.append(replace(h, name=(h.name or name)[:_hooks.NAME_MAX], plugin=name, run=_hooks.shown_call(h.run, args or [])))
    return out


def _server_problem(name, cfg) -> str:
    """这个 MCP 服务用不了的原因；能用是空串。放过去的，显示的和真起的就是同一样东西。"""
    plain = lambda values: all(isinstance(v, (str, int, float)) for v in values)                                         # noqa: E731
    if not re.fullmatch(r"[\w.-]{1,60}", name):
        return "名字里有空格或符号"
    if not isinstance(cfg, dict) or ("command" in cfg) == ("url" in cfg):
        return "command 和 url 要写一个，也只能写一个"
    if not all(isinstance(cfg.get(k, "x"), str) and cfg.get(k, "x").strip() for k in ("command", "url", "cwd")) or not isinstance(cfg.get("args", []), list) \
            or not isinstance(cfg.get("env", {}), dict) or not plain(cfg.get("args", [])) or not plain(cfg.get("env", {}).values()):
        return "写得不对"
    if cfg.get("type", "") not in (("", "stdio") if "command" in cfg else ("", "http", "streamable_http", "sse")):
        return f"不支持 type={cfg['type']}"
    words = json.dumps(cfg)
    return "里面有不能用的字符" if _NUL in words else "要先填设置" if _SETTING in words else "要带请求头或登录" if any(cfg.get(k) for k in ("headers", "headersHelper", "oauth")) else \
        "要知道是哪个项目，灵犀的服务是所有项目共用的" if "${" + PROJECT in words else ""


def _read_servers(parts, unused) -> dict:
    out = {}
    for data in parts:
        for name, cfg in data.items():
            if name.startswith("$"):
                continue
            if why := _server_problem(name, cfg):
                unused.append(f"MCP 服务 {name[:60]}（{why}）")
                out.pop(name, None)                      # 后面的盖过前面的，盖它的用不了，也不能退回去用前面那个
            else:
                out[name] = cfg
    return out


def read(folder, name="", what="这个文件夹", pick="选里面的一个文件夹") -> Plugin:
    """一个文件夹里有哪些东西。name：没写名字时叫什么（默认是文件夹名）。不像插件的抛 ValueError，话能直接给用户看；读不了抛 OSError。"""
    root = os.path.realpath(folder)
    if not os.path.isdir(root):
        raise ValueError("这个文件夹不在了")
    manifest = next((m for d in MANIFESTS if (m := _json(os.path.join(root, d, "plugin.json")))), {})
    name = str(manifest.get("name") or name or os.path.basename(root)).strip()
    if not NAME_RE.match(name) or _device(name):       # 设备名：它的文件夹建不出来，报出来的却是「已经在了」
        raise ValueError(f"插件的名字「{name[:60]}」不能用：只能有字母、数字、汉字、- 和 _，不超过 40 个字，也不能是 nul、con、com1 这类 Windows 的设备名")
    unused = [f"{word}" for key, file, word in _UNUSED if key and manifest.get(key) or file and os.path.exists(os.path.join(root, file))]
    parts = [list(_parts(root, manifest, *which, unused)) for which in (("hooks", os.path.join("hooks", "hooks.json"), "hooks"), ("mcpServers", ".mcp.json", "mcpServers"))]
    commands, servers = _commands(root, manifest, unused), _read_servers(parts[1], unused)
    agents = _md_files(root, _paths(manifest["agents"]) if manifest.get("agents") is not None else ["agents"], unused)
    skills, found = _skills(root, manifest), _read_hooks(root, name, parts[0], unused)
    if wants := manifest.get("dependencies"):
        unused.append("它还要别的插件，要用得自己装：" + "、".join(str(d.get("name", d) if isinstance(d, dict) else d)[:60] for d in (wants if isinstance(wants, (list, dict)) else [wants])))
    if not (commands or agents or skills or found or servers):
        raise ValueError(_not_one(root, what, pick) if not unused else "里面没有灵犀用得上的东西：" + "、".join(unused))
    if len(found) > MAX_HOOKS or any(len(h.run) > MAX_RUN for h in found) or len(json.dumps(servers)) > MAX_JSON // 8:
        raise ValueError(f"钩子或 MCP 服务太多、太长，没法让你看清楚它要运行什么，不装（钩子最多 {MAX_HOOKS} 个，一条命令最多 {MAX_RUN} 字）")
    for word, had in (("命令", commands), ("手册", skills), ("子 Agent", agents)):
        if len(had) > MAX_EACH:
            unused.append(f"{word}太多了，只用前 {MAX_EACH} 个")
    line = lambda key, size: " ".join(str(manifest.get(key) or "").split())[:size]                                       # noqa: E731
    return Plugin(name, root, line("displayName", 60), line("version", 30), line("description", 300), tuple(commands[:MAX_EACH]), tuple(agents[:MAX_EACH]),
                  tuple(skills[:MAX_EACH]), tuple(found), servers, tuple(dict.fromkeys(unused)), manifest.get("defaultEnabled") is not False, written=_sum(parts))


def _not_one(root, what="这个文件夹", pick="选里面的一个文件夹") -> str:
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
        return f"这里面有 {len(inside)} 个插件，要一个一个装。{pick}：" + "、".join(os.path.normpath(p) for p in inside[:20]) + ("……" if len(inside) > 20 else "")
    return f"{what}不是插件：没有 .claude-plugin/plugin.json，也没有 commands、skills、agents、hooks 这些文件夹"


# ── 从 .zip 读 ──

def _plugin_here(folder) -> bool:
    """这一层像不像插件的根：有清单，或者有那几个默认的文件夹、文件。"""
    return any(os.path.isfile(os.path.join(folder, d, "plugin.json")) for d in MANIFESTS) or \
        any(os.path.exists(os.path.join(folder, n)) for n in ("commands", "agents", "skills", "hooks", ".mcp.json", "SKILL.md"))


def _zip_rel(name) -> str | None:
    """zip 里一条的名字 → '/' 分开的相对路径；绝对路径、盘符、跑出去的 ..、Windows 用不了的名字（含设备名）都是 None。"""
    if not name or any(ord(c) < 32 for c in name):
        return None
    plain = name.replace("\\", "/")
    if plain.startswith("/") or re.match(r"^[A-Za-z]:", plain):
        return None
    parts = [p for p in plain.split("/") if p not in ("", ".")]
    if any(p == ".." or p.endswith((" ", ".")) or re.search(r'[<>:"|?*]', p) or _device(p) for p in parts):
        return None
    return "/".join(parts)


def _device(name) -> bool:
    """是不是 Windows 的设备名（nul、con、com1、lpt1……，带不带扩展名都算）：照这个名字打开的是设备，不是文件——写进 nul 的东西悄悄没了，
    写进串口、打印机口会卡住或者真的发出去。哪些算，各版 Windows 不一样，宁可多拒。"""
    return ntpath.isreserved(name)


def _zip_names(infos) -> list:
    """每一条叫什么。没标明是 UTF-8 的，zipfile 一律按 cp437 解，中文就成了乱码：还原成字节，整包认一种都解得开的编码（一个一个认，短名字会认错）。"""
    plain = [None if i.flag_bits & 0x800 or i.filename != i.orig_filename.replace(os.sep, "/") else i.orig_filename.encode("cp437") for i in infos]
    system = locale.getencoding().lower()
    for how in ("utf-8", *([system] if system in ("cp932", "cp949", "cp950") else []), "gbk"):
        try:
            return [i.filename if raw is None else raw.decode(how) for i, raw in zip(infos, plain)]
        except UnicodeDecodeError:
            pass
    return [i.filename for i in infos]


def _chunks(zf, info, rel):
    """一条的内容，一块一块给。读不出来的抛 ValueError：坏了、压缩方法不认识、要密码，zipfile / zlib / bz2 / lzma / zstd 各抛各的
    （bz2 的还是 OSError），不一个个认。"""
    try:
        with zf.open(info) as src:
            while chunk := src.read(1 << 20):
                yield chunk
    except Exception as e:
        raise ValueError(f"这个压缩包打不开或者坏了（{rel[:80]}：{type(e).__name__} {e}），没有装") from e


def _unpack_into(zf, root, stem) -> tuple[str, str]:
    """检查每一条、只写普通文件。返回 (插件根文件夹, 没写名字时叫什么)。"""
    files, total, seen = [], 0, set()
    for info, name in zip(zf.infolist(), _zip_names(zf.infolist())):
        rel = _zip_rel(name)
        if rel is None:
            raise ValueError(f"压缩包里有不能用的路径（{name[:80]}），没有装")
        if not rel or name.endswith(("/", "\\")):
            continue
        mode = info.external_attr >> 16
        if stat.S_IFMT(mode) and not stat.S_ISREG(mode):      # 没写类型位的普通文件（0o600 这种）也照收
            raise ValueError(f"压缩包里有链接或者特殊文件（{rel[:80]}），没有装")
        if info.flag_bits & 0x1:
            raise ValueError("这个压缩包设了打开密码，先解开再装")
        parts = rel.split("/")
        if parts[0] == "__MACOSX" or parts[-1] in (".DS_Store", "Thumbs.db") or ".git" in parts:
            continue                                              # macOS / 系统带的、以及 .git：抄的时候也不要
        key = os.path.normcase(rel)
        if key in seen:
            raise ValueError(f"压缩包里有重名的文件（{rel[:80]}），没有装")
        seen.add(key)
        files.append((info, rel))
        total += max(0, info.file_size)
        if len(files) > MAX_FILES or total > MAX_BYTES:
            raise ValueError(f"这个压缩包太大了（最多 {MAX_FILES} 个文件、{MAX_BYTES // 1024 // 1024} MB），没有装")
    written = 0
    for info, rel in files:
        at = os.path.join(root, *rel.split("/"))
        if not _under(at, root):
            raise ValueError(f"压缩包里的路径不安全（{rel[:80]}），没有装")
        try:
            os.makedirs(os.path.dirname(at), exist_ok=True)
            with open(at, "wb") as out:
                for chunk in _chunks(zf, info, rel):
                    written += len(chunk)
                    if written > MAX_BYTES:
                        raise ValueError(f"这个压缩包太大了（最多 {MAX_FILES} 个文件、{MAX_BYTES // 1024 // 1024} MB），没有装")
                    out.write(chunk)
        except OSError as e:
            raise ValueError(f"压缩包里的文件写不出来（{rel[:80]}：{e}），没有装") from e
    folder = root
    while not _plugin_here(folder) and len(only := os.listdir(folder)) == 1 and only != ["plugins"] and os.path.isdir(os.path.join(folder, only[0])):
        folder = os.path.join(folder, only[0])                # 外面包着的一层层：GitHub 下载的是「仓库-main/…」。plugins 是合集放插件的地方，留着给 read 说
    if folder == root and not _plugin_here(root):
        inside = [os.path.join(root, d) for d in sorted(os.listdir(root)) if os.path.isdir(os.path.join(root, d))]
        good = [d for d in inside if _plugin_here(d)]
        if len(good) > 1:
            raise ValueError(f"这个压缩包里有 {len(good)} 个插件，要一个一个装。解压以后选里面的一个文件夹："
                             + "、".join(os.path.basename(d) for d in good[:20]) + ("……" if len(good) > 20 else ""))
        folder = good[0] if good else root                    # 旁边还有说明之类的：里面只有一个插件，就是它
    return folder, (stem if folder == root else os.path.basename(folder))


class Unpacked:
    """解到系统临时文件夹里的一个 .zip。folder：插件根（外面包着的几层文件夹已经进去了）；name：没写名字时叫什么。"""

    def __init__(self, archive, root, folder, name):
        self.archive, self.folder, self.name = archive, folder, name
        self._root = root

    def read(self) -> Plugin:
        """和 read(文件夹) 同一套规矩。"""
        return read(self.folder, self.name, what="这个压缩包", pick="解压以后选里面的一个文件夹")

    def close(self) -> None:
        """删掉解出来的临时文件夹。装完、不装了、出错了都要叫。"""
        if os.path.isdir(self._root):
            try:
                _wipe(self._root)
            except OSError as e:
                logger.warning(f"插件的临时文件夹没删掉：{e}")

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def unpack(archive) -> Unpacked:
    """一个 .zip 安全地解到系统临时文件夹里：只写普通文件、路径不跑出、个数和大小沿用上限、加密的不收。
    打不开、坏了、不合规矩抛 ValueError（话能直接给用户看）；不留临时文件夹。用完要 close()；没来得及的（进程没了），下次 tidy 清。"""
    path = os.path.realpath(archive)
    if not os.path.isfile(path):
        raise ValueError("这个压缩包不在了")
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError) as e:      # ValueError：标着 UTF-8 的名字其实不是
        raise ValueError("这个文件打不开：不是 zip 压缩包，或者坏了") from e
    root = tempfile.mkdtemp(prefix=f"{UNPACKED}{os.getpid()}-")       # 带上进程号：没来得及删的，tidy 认得出是谁的
    try:
        with zf:
            folder, name = _unpack_into(zf, root, os.path.splitext(os.path.basename(path))[0])
    except BaseException:
        if os.path.isdir(root):
            _wipe(root)
        raise
    return Unpacked(path, root, folder, name)


# ── 装了哪些 ──

_moves = [0]                             # 这次启动里挪过几回文件夹，算进下面的「时间和大小」：读到一半被挪走、又原样放回来的，要重读
_switched: dict = {}                     # 装着的文件夹 → 上次点成了开还是关
_seen: dict = {}                         # 装着的文件夹 → (那几个文件的时间和大小, 读出来的)：每次调工具都要问有没有钩子，不能回回重读


def _stamp(folder) -> tuple:
    out = [_moves[0]]
    for f in (MARK, *(os.path.join(d, "plugin.json") for d in MANIFESTS), os.path.join("hooks", "hooks.json"), ".mcp.json", "commands", "agents", "skills"):
        try:
            st = os.stat(os.path.join(folder, f))
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _one(name, folder) -> tuple:
    """→ (装着的这个；没装过是 None, 能不能记住)。"""
    old = _seen.get(folder, (None, None))[1]
    on, source, via = None, "", ""
    try:
        mark = _json(os.path.join(folder, MARK))
        if not mark:
            return None, True
        on, source, via = mark.get("enabled") is True, str(mark.get("from") or ""), str(mark.get("via") or "")
        p = replace(read(folder, name), name=name, enabled=on, source=source, via=via)
        if mark.get("runs") != p.digest():
            raise ValueError("这一版灵犀会多运行它里面的一些东西，先停着。点「更新」看一遍" if mark.get("written") == p.written else
                             "装好以后，里面要自己运行的东西被改过，先停着。点「更新」重新看一遍，或者删掉")
        return p, True
    except OSError as e:                                 # 正被别的程序占着：接着用上次读到的（开关照现在的），下回再读
        if on is None:                                   # 连开没开都读不了：照上次点的
            on = _switched.get(folder, old is not None and old.enabled)
        return (replace(old, enabled=on) if old and not old.problem else Plugin(name, folder, enabled=bool(on), source=source, via=via, problem=f"现在读不了：{e}")), False
    except ValueError as e:
        return Plugin(name, folder, enabled=bool(on), source=source, via=via, problem=str(e)), True
    except Exception as e:
        logger.exception(f"插件「{name}」读不了")
        return Plugin(name, folder, enabled=bool(on), source=source, via=via, problem=f"读不了：{type(e).__name__} {e}"), True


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
        kept = _seen.get(folder)
        if kept is None or kept[0] != stamp:
            got, sure = _one(name, folder)
            kept = stamp, got
            if sure:
                _seen[folder] = kept
        out.append(kept[1])
    return [p for p in out if p is not None]


_going: set = set()                      # 正在叫它的服务放手的：这一会儿当它关着（只记在内存里，半路退出也不会从此关了）


def active() -> list:
    """开着的、读得了的。"""
    return [p for p in installed() if p.enabled and not p.problem and p.name not in _going]


def find(name) -> Plugin | None:
    return next((p for p in installed() if name and p.name.casefold() == name.casefold()), None)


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
    """开着的插件带的 MCP 服务：{插件名:服务名: 和 config.json 里一样的配置}。"""
    out = {}
    for p in active():
        for name, cfg in p.servers.items():
            try:
                out[f"{p.name}:{name}"] = _server(p, name, cfg)
            except OSError as e:                         # 建不了它存东西的文件夹：只少这一个，别的服务照起
                logger.warning(f"插件「{p.name}」的 MCP 服务 {name} 起不了：{e}")
    return out


def _server(p, name, cfg) -> dict:
    made = {"description": f"插件「{p.title or p.name}」带的" + (f"：{p.about}" if p.about else ""), "plugin": (p.name, name)}
    if "url" in cfg:
        return made | {"url": fill(p, cfg["url"]), "transport": {"http": "streamable_http"}.get(cfg.get("type"), cfg.get("type") or "auto")}
    os.makedirs(data_dir(p.name), exist_ok=True)
    command, here = fill(p, cfg["command"]), fill(p, cfg.get("cwd", ""))
    if not os.path.isabs(command) and (command.startswith(".") or "/" in command or "\\" in command):
        command = os.path.normpath(os.path.join(p.folder, command))                 # 相对路径从插件里算
    return made | {"command": command, "args": [fill(p, str(a)) for a in cfg.get("args", [])], "cwd": os.path.normpath(os.path.join(p.folder, here)) if here else None,
                   "env": {ROOT: p.folder, DATA: data_dir(p.name), **{k: fill(p, str(v)) for k, v in cfg.get("env", {}).items()}}}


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
    """没有 bash，交给 cmd：它不认 ${…} 和单引号。带空格的路径加引号，斜杠换成反的（cmd 把 / 当开关）。"""
    at = r"\$\{" + ROOT + r"\}"
    words = re.sub(rf"\$({ROOT}|{DATA})\b", r"${\1}", words)
    words = re.sub(rf"'([^'\"]*{at}[^'\"]*)'", r'"\1"', words)
    words = re.sub(rf'"({at})"([^\s"\'|&;<>]*)', r'"\1\2"', words)

    def path(m):
        full = p.folder + m[2].replace("/", "\\")
        return m[1] + full if m[1] or " " not in full else f'"{full}"'
    return fill(p, re.sub(rf"([\"']?){at}([^\s\"'|&;<>]*)", path, words))


def hook_call(hook, cwd) -> tuple[object, bool, dict]:
    """插件的钩子怎么起：(命令, 要不要 shell, 多带的环境变量)。它们是照 bash 写的，有 Git 就用 Git 的 bash。"""
    p = Plugin(hook.plugin, hook.path)
    env = {ROOT: p.folder, DATA: data_dir(p.name)}
    os.makedirs(data_dir(p.name), exist_ok=True)
    own = lambda s: text(p, s).replace("${" + PROJECT + "}", cwd or "")                                                   # noqa: E731
    if hook.raw.get("args") is not None:                 # 写明了参数的：不过 shell
        program = own(_hooks._cmd_of(hook.raw))
        return [shutil.which(program) or program, *(own(a) for a in hook.raw["args"])], False, env
    if hook.raw.get("shell") == "powershell":
        return [shutil.which("pwsh") or shutil.which("powershell") or "powershell", "-NoProfile", "-NonInteractive", "-Command", own(hook.run)], False, env
    if os.name != "nt":
        return hook.run, True, env
    if at := bash():
        # 命令放在环境变量里交过去：写在命令行上的话，引号和反斜杠会被 Windows 和 bash 各拆一遍，拆坏了退出码正好是 2，等于拦下
        return [at, "-c", 'eval "$LINGXI_HOOK_RUN"'], False, {k: v.replace("\\", "/") for k, v in env.items()} | {PROJECT: (cwd or "").replace("\\", "/"), "LINGXI_HOOK_RUN": hook.run}
    return _for_cmd(p, hook.run.replace("${" + PROJECT + "}", cwd or "")), True, env


# ── 装、开关、删 ──

_lock = threading.RLock()


def _under(path, folder) -> bool:
    path, folder = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _copy(src, dst) -> None:
    """抄一份。链接、.git 不抄；太大的不装。"""
    files = size = 0
    for base, dirs, names in os.walk(src):
        rel = os.path.relpath(base, src)
        dirs[:] = [d for d in dirs if d != ".git" and not _is_link(os.path.join(base, d))]      # junction 要自己挡：os.walk 照样进去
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


_ours: set = set()                       # 这次启动里自己造的中转文件夹


def _spare(kind, name) -> str:
    """中转的文件夹：new 抄到一半的，old 换下来的，gone 要删的。名字里有谁造的、什么时候造的。"""
    path = os.path.join(home(), f".{kind}-{os.getpid()}-{int(time.time())}-{uuid.uuid4().hex[:6]}-{name}")
    _ours.add(path)
    return path


def _spares() -> list:
    """[(路径, 哪种, 装着的话叫什么, 能不能动)]，新的在前：要放回去的话放最近的那份。别的灵犀造的、它还开着、又是刚造的，可能正用着，不能动。"""
    try:
        found = [(n, m) for n in os.listdir(home()) if (m := re.fullmatch(r"\.(old|new|gone)-(\d+)-(\d+)-[0-9a-f]{6}-(.+)", n))]
    except OSError:
        return []
    found.sort(key=lambda one: int(one[1][3]), reverse=True)
    return [(path := os.path.join(home(), n), m[1], m[4], path in _ours or time.time() - int(m[3]) > 600 or not alive(int(m[2]))) for n, m in found]


def tidy() -> None:
    """上次没做完的收拾好：换到一半的放回去，别的删掉。"""
    _drop_unpacked()
    with _lock:
        for path, kind, name, free in _spares():
            back = os.path.join(home(), name)
            if not free:
                continue
            if kind == "old" and os.path.isfile(os.path.join(path, MARK)) and not os.path.exists(back):
                try:
                    _shift(path, back, 3)
                except OSError as e:
                    logger.warning(f"插件「{name}」没放回去：{e}")
                continue
            if kind == "gone" and os.path.isfile(os.path.join(path, MARK)) and not os.path.exists(back):
                _wipe(data_dir(name))                    # 删到一半：它存的东西还没来得及删
            _wipe(path)


def _drop_unpacked() -> None:
    """解压缩包留下的临时文件夹（最多 300 MB 一个）：造它的灵犀已经不在了的删掉。平常装完、不装了当场就删；确认框开着、正在装的时候
    退出或者崩了，就只能等这里——退出是直接结束进程，不等还在删的线程。别的灵犀正用着的不碰。"""
    try:
        names = os.listdir(tempfile.gettempdir())
    except OSError:
        return
    for n in names:
        m = re.fullmatch(re.escape(UNPACKED) + r"(\d+)-.+", n)
        if m and int(m[1]) != os.getpid() and not alive(int(m[1])):
            _wipe(os.path.join(tempfile.gettempdir(), n))


def running(name) -> bool:
    """它的 MCP 服务这会儿连着没有。不看清单：清单被改坏了，先前起的照样在跑。"""
    mcp = sys.modules.get(__package__ + ".mcp_client")
    return any(isinstance(cfg, dict) and cfg.get("plugin", ("",))[0] == name for cfg in list(getattr(mcp, "_configured", {}).values()))


def _shift(src, dst, tries=20) -> None:
    """改名。有人正开着里面的文件（灵犀自己在读也算）就改不了，等一等再试。"""
    for left in range(tries, 0, -1):
        _moves[0] += 1
        try:
            os.replace(src, dst) if os.path.isfile(src) else os.rename(src, dst)
            return
        except OSError:
            if left == 1 or not os.path.exists(src):
                raise
            time.sleep(0.1)


def _mark(folder, **values) -> None:
    path = os.path.join(folder, MARK)
    data = {**_json(path), **values}
    data = {k: v for k, v in data.items() if v is not None}
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    _shift(path + ".tmp", path)


@contextlib.contextmanager
def _let_go(p, release):
    """要动它的文件夹：这一会儿当它关着。它的 MCP 服务连着就叫 release 不带它重连一遍；没做成再连一遍，带上它。"""
    held = release is not None and (running(p.name) or p.enabled and bool(p.servers))
    _going.add(p.name)
    try:
        if held:
            release()
        yield
    except BaseException:
        _going.discard(p.name)
        if held:
            release()
        raise
    finally:
        _going.discard(p.name)


def install(folder, seen: Plugin, release=None, archive="") -> Plugin:
    """把 folder 抄一份进来。seen：给用户看过、点了安装的那一份（`read` 的结果）。已经装过的换掉，开关照旧。
    archive：这一份是从哪个 .zip 解出来的（给了就记压缩包当来源，以后点「更新」再解一次它）。
    release：装着的那份正被它自己的 MCP 服务占着时叫它放开。没装成抛 ValueError / OSError，原来装着的还在。"""
    if _under(folder, home()) or _under(home(), folder):
        raise ValueError("这个文件夹在灵犀自己的数据里，选插件原来的那个文件夹")
    with _lock:
        tidy()
        old, fresh = find(seen.name), _spare("new", seen.name)
        dest = old.folder if old else os.path.join(home(), seen.name)
        try:
            os.makedirs(fresh)
            _copy(os.path.realpath(folder), fresh)
            made = read(fresh, seen.name)
            if made.what() != seen.what():
                raise ValueError("装的时候里面的东西变了，和你刚才看的不一样，没有装。再选一次，重新看看。")
            _mark(fresh, **{"from": os.path.realpath(archive) if archive else os.path.realpath(folder), "via": "zip" if archive else None,
                            "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "enabled": old.enabled if old else seen.start_on, "runs": made.digest(), "written": made.written})
            if not old and os.path.exists(dest):
                raise ValueError(f"{dest} 已经在了，可它不是装上去的，灵犀不动它。先把它挪走。")
            if not old:
                _shift(fresh, dest)
            else:
                try:
                    _swap(fresh, dest, old.name, 5)
                except OSError:
                    with _let_go(old, release):          # 整个换完才算：换到一半不成，放回旧的，服务也接着连旧的
                        _swap(fresh, dest, old.name, 20)
                _restart_servers_of(old.name)
            _switched.pop(dest, None)
        finally:
            if os.path.isdir(fresh):
                _wipe(fresh)
    logger.info(f"插件「{seen.name}」装好了")
    return find(seen.name)


def _restart_servers_of(name) -> None:
    """换了一份新的：它的 MCP 服务就算配置一字不差也要重起（跑着的还是换下来的那份文件）。重连时只动变了的，得说一声。"""
    mcp = sys.modules.get(__package__ + ".mcp_client")
    if mcp is not None:
        mcp.stale(n for n, cfg in list(getattr(mcp, "_configured", {}).items()) if isinstance(cfg, dict) and cfg.get("plugin", ("",))[0] == name)


def _swap(fresh, dest, name, tries) -> None:
    """旧的挪开、新的换上。不成就把旧的放回去，抛 OSError。"""
    away = _spare("old", name)
    _shift(dest, away, tries)
    try:
        _shift(fresh, dest, tries)
    except OSError:
        _shift(away, dest)
        raise
    _drop_old(name)


def _drop_old(name) -> None:
    """换下来的旧版本：先改名成要删的再删。删到一半退出，下次收拾时不会当成「换到一半」放回来。"""
    for path, kind, whose, _free in _spares():
        if kind == "old" and whose.casefold() == name.casefold():
            gone = _spare("gone", whose)
            try:
                _shift(path, gone, 3)
                path = gone
            except OSError:
                pass
            _wipe(path)


def switch(name, on: bool) -> None:
    with _lock:
        p = find(name)
        if p is None:
            raise ValueError("这个插件已经不在了")
        _mark(p.folder, enabled=bool(on))
        _switched[p.folder] = bool(on)


def remove(name, release=None) -> None:
    """删掉，它自己存的东西也删。哪一样挪不开就都不动，抛 OSError。"""
    with _lock:
        tidy()
        p = find(name)
        if p is None:
            return
        gone, data, kept = _spare("gone", p.name), _spare("gone", p.name), data_dir(p.name)
        with _let_go(p, release):
            _shift(p.folder, gone)                       # 先挪它自己：挪开了就没有钩子再往数据文件夹里写
            try:
                if os.path.isdir(kept):
                    _shift(kept, data)
            except OSError:
                _shift(gone, p.folder)
                raise
        _switched.pop(p.folder, None)
        _drop_old(p.name)
        _wipe(data)
        _wipe(kept)                                      # 还在跑的钩子又建出来的空文件夹
        _wipe(gone)
    logger.info(f"插件「{name}」删掉了")
