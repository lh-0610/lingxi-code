"""/doctor：环境自检。

灵犀有不少可有可无的东西——做办公文档的库、本机 Office、语言服务器、MCP、git、gh……哪样没装、哪样坏了，平常要等用到那个功能
才冒出一句报错。这里一次看完：缺什么、缺了哪些功能用不了、怎么补。

- **只看，不改**：不装东西、不联网、不动配置。起的别的程序只有问版本号的 git / gh（几十毫秒，在后台线程里）。
- 可选的库只问「在不在」（`importlib.util.find_spec`），不导入：导入一遍要好几秒，python-pptx 这类还会带起一串别的。
- 密钥只说「填了没有」，一个字都不显示。
- 每一项自己出错只影响那一行（「没查成」），别的照查。
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass

OK, MISSING, BAD = "ok", "missing", "bad"       # 好的；没有，只少一块功能；坏了，要处理


@dataclass(frozen=True)
class Check:
    level: str
    what: str                # 是哪样
    note: str = ""           # 好的：版本、位置；不好的：少了什么功能、怎么补


# (导入名, 叫什么, 没有的话少什么, 怎么装)
_LIBRARIES = (
    ("openpyxl", "openpyxl", "读写 Excel（read_file 读表格、write_excel、edit_excel、query_table 查 xlsx）", "pip install openpyxl"),
    ("docx", "python-docx", "生成和修改 Word", "pip install python-docx"),
    ("pptx", "python-pptx", "生成和修改 PPT", "pip install python-pptx"),
    ("pypdf", "pypdf", "知识库收 PDF（没有就只收 .md）", "pip install pypdf"),
    ("pypdfium2", "pypdfium2", "把 PDF 页面画成图给模型看", "pip install pypdfium2"),
    ("win32com", "pywin32", "用本机 Office 看文档成品、算公式结果", "pip install pywin32"),
    ("mcp", "mcp", "连 MCP 服务（没有就静默跳过）", "pip install mcp"),
    ("jedi", "jedi", "Python 的跳转定义、查找引用（没有语言服务器时用它）", "pip install jedi"),
    ("tree_sitter", "tree-sitter", "代码地图认多种语言（没有就用内置的正则，粗一些）", "pip install tree-sitter tree-sitter-python tree-sitter-javascript tree-sitter-typescript"),
    ("chromadb", "chromadb", "知识库（search_knowledge）", "pip install chromadb"),
)
_LSP_HINT = {"python": "pip install python-lsp-server（或 pyright）", "typescript": "npm i -g typescript-language-server typescript", "go": "go install golang.org/x/tools/gopls@latest",
             "rust": "rustup component add rust-analyzer", "cpp": "装 LLVM（里面有 clangd）", "java": "装 jdtls"}
_LSP_NAME = {"python": "Python", "typescript": "TypeScript / JavaScript", "go": "Go", "rust": "Rust", "cpp": "C / C++", "java": "Java"}


VERSION_TIMEOUT_S = 10


def _version(program, *args) -> tuple:
    """问一个程序的版本号：(在哪；没装是空串, 版本那一行；没答上来是空串)。

    不用 subprocess.run 的 timeout：到时间它只结束自己起的那个，再等输出管道关上——程序是个 .cmd 外壳、里面那层卡着时，
    管道一直开着，说好的 10 秒就成了一直等。这里到时间把整棵进程树结束掉，结束不掉也不等了。"""
    from .background import _kill_proc_tree
    from .win_job import Group
    path = shutil.which(program)
    if not path:
        return "", ""
    try:                                 # 它起的程序也在这个组里：外壳先退了、里面那层还占着管道时，照父子关系找不到它
        proc, group = Group.start(subprocess.Popen, [path, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    except OSError:
        return path, ""
    try:
        out, _ = proc.communicate(timeout=VERSION_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        ended = proc.poll()                              # 外壳自己已经好好退了、只是里面那层还占着管道：读到的版本号照样算数
        group.end()
        _kill_proc_tree(proc)
        try:
            out, _ = proc.communicate(timeout=2)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            return path, ""
        if ended != 0:
            return path, ""
    except OSError:
        return path, ""
    finally:
        group.close()
    lines = (out or b"").decode("utf-8", "replace").strip().splitlines()
    return path, (lines[0].strip()[:80] if proc.returncode == 0 and lines else "")


def _basics() -> list:
    from . import __version__, paths
    out = [Check(OK, f"灵犀 {__version__}", f"Python {sys.version.split()[0]}")]
    data = paths.get_data_dir()
    try:
        os.makedirs(paths.memory_dir(), exist_ok=True)
        probe = os.path.join(paths.memory_dir(), f".doctor-{os.getpid()}")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("x")
        os.remove(probe)
        free = shutil.disk_usage(paths.memory_dir()).free
        if free < 1024 ** 3:
            out.append(Check(BAD, "数据目录所在的盘快满了", f"{data} 只剩 {free // 1024 ** 2} MB：会话、撤销用的备份会存不下"))
        else:
            out.append(Check(OK, "数据目录", f"{data}，剩 {free // 1024 ** 3} GB"))
    except OSError as e:
        out.append(Check(BAD, "数据目录写不了", f"{data}：{e}。会话存不下、设置改不了"))
    out.append(Check(OK, "日志", paths.LOG_DIR))
    return out


def _config() -> list:
    from . import config, paths
    if not os.path.isfile(paths.CONFIG_PATH):
        return [Check(MISSING, "还没有配置文件", f"{paths.CONFIG_PATH}：在设置里填一个模型的密钥就会建出来")]
    if config.read_file() is None:
        return [Check(BAD, "配置文件读不了或者格式不对", f"{paths.CONFIG_PATH}：现在用的是它坏掉之前的设置；用设置窗口重新保存一次，或者照 config.example.json 改好")]
    return [Check(OK, "配置文件", paths.CONFIG_PATH)]


_LOCAL_PROGRAMS = {"claude-code": ("claude", "本机的 Claude Code 命令行"), "ollama": ("ollama", "本机的 Ollama")}      # 这两类不要密钥，要本机装了程序


def _models() -> list:
    from . import models, state
    ready, rest = models.partition_models()
    def here(program):
        if program == "ollama":                          # 地址指到别的机器上的：本机不用装
            from urllib.parse import urlparse

            from . import config
            where = str(getattr(config, "OLLAMA_BASE_URL", "") or "").strip()
            try:                                         # 没写 http:// 的（192.168.1.5:11434）Ollama 自己会补上，这里也补
                host = (urlparse(where if "://" in where else "http://" + where).hostname or "localhost").lower()
            except ValueError:
                host = "localhost"
            if host not in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
                return "remote"
        return shutil.which(program)
    # 「没有配置问题」对 Claude Code / Ollama 永远成立（它们不要密钥）：程序都没装的不能算能用
    ready = [i for i in ready if models.MODEL_LIST[i][1] not in _LOCAL_PROGRAMS or here(_LOCAL_PROGRAMS[models.MODEL_LIST[i][1]][0])]
    known = 0 <= state.current_model_index < len(models.MODEL_LIST)
    name, mtype = (models.MODEL_LIST[state.current_model_index][0], models.MODEL_LIST[state.current_model_index][1]) if known else ("（没有）", "")
    issues = models.get_model_config_issues(state.current_model_index)
    if not issues and mtype in _LOCAL_PROGRAMS and not here(_LOCAL_PROGRAMS[mtype][0]):
        issues = [f"它要用{_LOCAL_PROGRAMS[mtype][1]}，这台电脑上没找到 {_LOCAL_PROGRAMS[mtype][0]}。在模型菜单里换一个，或者装上它"]
    out = [Check(BAD, f"现在选的模型「{name}」还用不了", "；".join(issues))] if issues else [Check(OK, f"现在选的模型「{name}」", "")]
    out.append(Check(OK if ready else BAD, f"{len(ready)} 个模型能直接用" if ready else "没有一个模型能直接用", f"另有 {len(models.MODEL_LIST) - len(ready)} 个还缺密钥、配置或本机的程序" if len(models.MODEL_LIST) > len(ready) else ""))
    return out


def _programs() -> list:
    out = []
    silent = lambda name, at: f"{at} 在，可问它版本号 {VERSION_TIMEOUT_S} 秒没答上来（或者报了错）。在终端里跑一下 {name} --version 看看"       # noqa: E731
    at, git = _version("git", "--version")
    out.append(Check(OK, git, "") if git else Check(BAD, "git 没答上来", silent("git", at)) if at else
               Check(BAD, "没找到 git", "看改动、提交、撤销之外的对比、并行子 Agent 的隔离都靠它。装 Git for Windows：https://git-scm.com/download/win"))
    at, gh = _version("gh", "--version")
    out.append(Check(OK, gh, "") if gh else Check(BAD, "gh 没答上来", silent("gh", at)) if at else
               Check(MISSING, "没找到 gh（GitHub 命令行）", "开 PR、看 PR 和 issue、写评审意见用它。装：winget install GitHub.cli，装完 gh auth login"))
    return out


def _libraries() -> list:
    out = []
    for module, name, loses, how in _LIBRARIES:
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        # 安装包里的 Python 是打进去的，没有 pip：说「装」只会让人白找
        fix = "这个安装包里没带它，要用得从源码运行" if getattr(sys, "frozen", False) else f"装：{how}"
        out.append(Check(OK, name, "") if found else Check(MISSING, f"没装 {name}", f"少了：{loses}。{fix}"))
    return out


def _office() -> list:
    from . import doc_convert, office_host
    have = [app for app in office_host.PROGRAMS if office_host.installed(app)]
    soffice = doc_convert.soffice_path()
    if have:
        missing = [app for app in office_host.PROGRAMS if app not in have]
        return [Check(OK, "本机 Office：" + "、".join(have), "没有：" + "、".join(missing) if missing else "")]
    if soffice:
        return [Check(OK, "LibreOffice", f"{soffice}。没找到能用的微软 Office：文档成品用它转，表格不核对公式")]
    return [Check(MISSING, "没找到能用的 Office（没装，或者没装 pywin32），也没有 LibreOffice", "少了：Word / PPT / Excel 做好以后看一眼成品、算公式结果、读 .doc / .xls / .ppt 老格式。生成和修改文档不受影响")]


def _language_servers() -> list:
    from . import lsp_client
    out = []
    for group, name in _LSP_NAME.items():
        found = lsp_client._find_server_for(group)
        if found:
            out.append(Check(OK, f"{name} 的语言服务器", found.split()[0]))
        elif group == "python" and importlib.util.find_spec("jedi") is not None:
            out.append(Check(OK, f"{name}：没有语言服务器，用 jedi", ""))
        else:
            out.append(Check(MISSING, f"没有 {name} 的语言服务器", f"少了：这种语言的跳转定义、查找引用、改名（退回按文字搜）。用到再装：{_LSP_HINT[group]}"))
    return out


def _mcp() -> list:
    from . import mcp_client
    out = []
    for name in sorted(mcp_client._configured):
        if name in mcp_client._sessions:
            out.append(Check(OK, f"MCP 服务 {name}", "连着"))
        else:
            out.append(Check(BAD, f"MCP 服务 {name} 没连上", mcp_client.no_url_secrets(mcp_client._server_errors.get(name) or "还在连，或者没起来")[:300]))
    return out


def _extensions(project) -> list:
    from . import hooks, plugins
    out = [Check(BAD, f"插件「{p.name}」停着", p.problem[:300]) for p in plugins.installed() if p.problem]
    _found, errors = hooks.own_hooks(project)
    out += [Check(BAD, "钩子配置有问题", e[:300]) for e in errors]
    return out


def _rights() -> list:
    from . import win_rights
    if not win_rights.elevated():
        return []
    if win_rights.dropping():
        return [Check(OK, "灵犀带着管理员权限", "模型跑的命令会去掉它再跑；真要管理员的每次都问你")]
    return [Check(BAD, "灵犀带着管理员权限，模型跑的命令也带着", "写错一条命令，系统目录和系统服务都改得了。设置 → 高级 →「模型跑的命令不带管理员权限」打开它")]


_PARTS = (("基本", lambda project: _basics() + _config()), ("模型", lambda project: _models()), ("命令行工具", lambda project: _programs()),
          ("办公文档", lambda project: _office()), ("可选的库", lambda project: _libraries()), ("代码导航", lambda project: _language_servers()),
          ("MCP", lambda project: _mcp()), ("插件和钩子", _extensions), ("权限", lambda project: _rights()))


def checks(project=None) -> list:
    """[(哪一块, [Check, …])]。哪一块自己出了错，只那一块写「没查成」。"""
    out = []
    for title, look in _PARTS:
        try:
            found = look(project)
        except Exception as e:
            found = [Check(BAD, f"{title}没查成", f"{type(e).__name__}：{e}")]
        if found:
            out.append((title, found))
    return out


def report(project=None) -> str:
    """给用户看的一段话：要处理的在最前面，然后是缺了只少一块功能的，最后一行带过都好的。"""
    found = checks(project)
    every = [c for _title, part in found for c in part]
    bad, missing, fine = ([c for c in every if c.level == level] for level in (BAD, MISSING, OK))
    lines = [f"环境自检：{len(bad)} 项要处理，{len(missing)} 项没装（各少一块功能），{len(fine)} 项正常。" if bad or missing else f"环境自检：{len(fine)} 项都正常。"]
    if bad:
        lines += ["", "要处理的："] + [f"  ✗ {c.what}" + (f"\n     {c.note}" if c.note else "") for c in bad]
    if missing:
        lines += ["", "没装，用到再装就行："] + [f"  · {c.what}" + (f"\n     {c.note}" if c.note else "") for c in missing]
    lines += ["", "正常的："]
    for title, part in found:
        good = [c.what + (f"（{c.note}）" if c.note else "") for c in part if c.level == OK]
        if good:
            lines.append(f"  {title}：" + "；".join(good))
    lines += ["", "这里只看不改。装了东西以后再打一次 /doctor。"]
    return "\n".join(lines)
