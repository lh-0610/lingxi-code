"""工具共享底座：路径解析 / 项目根 / 子 Agent 沙箱 / 验证状态标记 / shell cwd。

从 tools.py 拆出，供 tools.py 及各兄弟工具模块（tools_git / tools_media / tools_codemap …）
共用。本模块只依赖 state / session / verification / paths，**不 import tools**，故无循环。
"""
import os
import threading
import re

from . import state
from . import session as _session
from .verification import mark_dirty as _v_mark_dirty, mark_check as _v_mark_check
from .paths import logger


# 搜索/扫描共享：噪声目录黑名单 + 单文件大小上限（search_files 与 codemap 的项目遍历共用）
_SEARCH_IGNORE_DIRS = {
    ".git", ".hg", ".svn",
    "node_modules", "bower_components",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", "env", ".env",
    "build", "dist", "target", "out",
    ".next", ".nuxt", ".idea", ".vscode",
}
_SEARCH_MAX_FILE_SIZE = 1 * 1024 * 1024  # 单文件 > 1MB 跳过（大概率是二进制 / 数据文件）


def _documents_dir() -> str:
    """Windows 的「文档」文件夹（可能被 OneDrive 重定向，按系统登记的位置取）；取不到退回 ~/Documents。"""
    try:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        # CSIDL_PERSONAL = 5（「文档」），SHGFP_TYPE_CURRENT = 0
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def no_project_dir() -> str:
    """「无项目 · 全局工作区」时工具的工作目录：一个专门的空文件夹，不是程序自己的目录。

    早先回退到进程 cwd——源码运行时就是灵犀仓库根目录：模型在无项目对话里写的 index.html /
    app.js 落进了仓库，跑 pytest 还会收集到灵犀自己的测试（仓库根的 pytest.ini 指定了
    testpaths = scripts，所以工作区也不能放在仓库里面）。打包版从快捷方式启动时 cwd 是安装目录，更糟。
    顺序：config.json 的 default_workspace → 测试隔离的数据根下的 workspace（LINGXI_DATA_DIR）
    → 「文档\灵犀工作区」。不存在就建。
    """
    from . import config as _config
    from .paths import get_data_dir
    path = (getattr(_config, "DEFAULT_WORKSPACE", "") or "").strip()
    if not path:
        if os.environ.get("LINGXI_DATA_DIR"):
            path = os.path.join(get_data_dir(), "workspace")
        else:
            path = os.path.join(_documents_dir(), "灵犀工作区")
    path = os.path.abspath(os.path.expanduser(path))
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        logger.warning(f"无项目工作区建不出来（{path}）：{e}")
    return path


def _project_cwd() -> str:
    """所有命令 / 文件工具的有效工作目录。

    优先用【当前会话】锚定的 project：多会话下 worker 跑工具时用它自己会话的项目根，
    不会因为用户在前台切了项目就把 A 会话的 read_file/run_command 落到 B。会话还没锚定
    （_UNSET，如刚新建没存盘）→ 回退全局 state.current_project；都没有 / 路径不存在 →
    无项目工作区（no_project_dir，不是进程 cwd）。None 是合法的"无项目（全局）"。

    隔离模式：当前会话有 worktree 路径时，优先返回 worktree 目录。
    """
    from . import session as _session
    current = _session.current_session()
    if current:
        wt = current.worktree
        if getattr(current, "is_subagent", False):
            # 子 Agent 严格限定在自己 worktree（无则空，配合 _subagent_path_rejection 沙箱）
            return wt or ""
        if wt and os.path.isdir(wt):
            # 普通隔离会话：worktree 失效则回退主项目，别把操作落到死路径
            return wt
    proj = _session.current_project()   # 会话级：_UNSET 回退全局，统一来源
    if proj and os.path.isdir(proj):
        return proj
    return no_project_dir()


def project_roots() -> list[str]:
    """算「项目内」的目录（realpath）：工具实际干活的根在最前，后面是用户加的附加目录。"""
    from .file_history import session_workspace
    main = session_workspace()
    return [main, *_session.extra_roots()] if main else []


def root_of(full: str) -> str:
    """full（按 realpath）落在哪个「项目内」的目录里；都不在是空串。它们不会互相包含，最多落在一个里。"""
    return next((root for root in project_roots() if _path_inside(full, root)), "")


def work_root(full: str) -> str:
    """围着 full 干活（看改动、跑测试、读规则）该在哪个目录里：附加目录里的就是那个附加目录，其余都是项目根。"""
    return _extra_root_of(full) or _project_cwd()


def _extra_root_of(full: str) -> str:
    return next((root for root in _session.extra_roots() if _path_inside(full, root)), "") if full else ""


def fence(tag: str, text: str, about: str = "untrusted") -> str:
    """外面来的文字围起来当资料。里面冒充围栏的标签把「<」换掉，**不删**：删掉中间那个，两边剩下的能再拼成一个。"""
    safe = re.sub(rf"<(?=\s*/?\s*{re.escape(tag)})", "&lt;", text, flags=re.I)
    return f"<{tag} {about}>\n{safe}\n</{tag}>"


def confined(path: str) -> tuple[str, str]:
    """只在「项目内」干活的工具用：(path 的完整路径, 围着它干活的目录)。不在项目和附加目录里时目录是空串；不给 path 就是项目根。"""
    full = _find_path(path) if path and not _is_project(path) else _project_cwd()
    return full, work_root(full) if not path or root_of(full) else ""


def seen_from(root: str) -> str:
    """工具结果里的路径是相对 root 写的。root 是附加目录时在最前面说一声，不然模型会拿到项目里去找。"""
    return f"（下面的路径从附加目录 `{root}` 算；交给别的工具时写完整路径）\n" if _extra_root_of(root) else ""


def _resolve_path(path: str) -> str:
    """相对路径按当前项目根解析；绝对路径原样返回。读、改**已经有的**文件用 _find_path。"""
    if not path:
        return path
    return _spaced(path if os.path.isabs(path) else os.path.normpath(os.path.join(_project_cwd(), path)))


def _find_path(path: str) -> str:
    """要用一个已经有的文件或文件夹时，路径怎么解析。

    模型常在前面多写一层项目文件夹自己的名字（项目是 shop，写 shop/src/a.py）：项目里没有叫这个名字的子文件夹、去掉这一层又正好
    有这个文件的，就是它。不去掉的话每次都要撞几回「文件不存在」（2026-12-26 本机模型六件事里有两件这样）。
    **新建、写到哪儿的那个路径不能用它**：在项目 shop 里新建包 shop/main.py，会变成盖掉根下的 main.py。"""
    if not path or os.path.isabs(path):
        return _resolve_path(path)
    root = _project_cwd()
    first, _, rest = os.path.normpath(path).partition(os.sep)
    if rest and not os.path.lexists(os.path.join(root, first)):
        names = {os.path.basename(p.rstrip("\\/")).casefold() for p in (root, _session.current_project() or root)}          # 隔离区的文件夹是另一个名字
        if first.casefold() in names and os.path.lexists(inner := os.path.join(root, rest)):
            return inner
    return _resolve_path(path)


def _is_project(path: str) -> bool:
    """写的就是项目文件夹自己的名字，项目里又没有叫这个的。只给看和查的用：删除、移动不能把它当成整个项目。"""
    if not path or os.path.isabs(path):
        return False
    root, name = _project_cwd(), os.path.normpath(path)
    names = {os.path.basename(p.rstrip("\\/")).casefold() for p in (root, _session.current_project() or root)}
    return name.casefold() in names and not os.path.lexists(os.path.join(root, name))


def _shown_path(path: str) -> str:
    """交给 git 的相对路径：多写了一层项目名的去掉，别的原样。"""
    if _is_project(path):
        return "."
    if not path or os.path.isabs(path) or os.path.normcase(found := _find_path(path)) == os.path.normcase(os.path.normpath(os.path.join(_project_cwd(), path))):
        return path
    return os.path.relpath(found, _project_cwd())


_EDGE = re.compile(r"(?<=[\u3400-\u9fff]) (?=[A-Za-z0-9])|(?<=[A-Za-z0-9]) (?=[\u3400-\u9fff])")


def _spaced(full: str) -> str:
    """有的模型（qwen）写路径时爱在中文和英文之间加个空格：「拼PDF」写成「拼 PDF」。路上哪个文件夹没有、去掉这种空格正好有，就是它。
    只认文件夹，不认最后那个文件：新建「报告 V2.docx」不能变成盖掉「报告V2.docx」。"""
    folder, name = os.path.split(full)
    if not _EDGE.search(folder) or _elsewhere(full) or os.path.isdir(folder):
        return full
    parts = os.path.normpath(folder).split(os.sep)
    here = parts[0] + os.sep
    for part in parts[1:]:
        there = os.path.join(here, part)
        if not os.path.isdir(there) and os.path.isdir(closer := os.path.join(here, _EDGE.sub("", part))):
            there = closer
        here = there
    return os.path.join(here, name) if os.path.isdir(here) else full


def _share(path: str) -> str:
    """网络路径的「主机\\共享」那一截（小写）；不是网络路径是空串。"""
    text = path.replace("/", "\\")
    if text[:4] in ("\\\\?\\", "\\\\.\\") and text[4:8].upper() == "UNC\\":
        text = "\\\\" + text[8:]
    if not text.startswith("\\\\") or text[:4] in ("\\\\?\\", "\\\\.\\"):
        return ""
    return "\\".join(text[2:].split("\\")[:2]).casefold()


def _reaches_elsewhere(path: str, *roots: str) -> bool:
    """path 指到别的主机上去了（\\\\主机\\共享\\…，roots 都不在那个共享上），或者是设备路径（\\\\.\\、\\\\?\\ 开头又不是「盘符:\\」）。

    这种路径不能拿去问系统「它实际在哪」：系统一去连那台主机，就带着登录凭据去认证，对方不通还要等网络超时——模型写一个
    路径就能让这台电脑去连别人的机器。它们本来也不会在项目里。"""
    if os.name != "nt" or not path:
        return False
    # 先照系统打开文件时的办法把 .. 折掉再看（只是字符串运算，不碰磁盘和网络）：`\\.\C:\..\UNC\主机\共享` 打开的是
    # `\\.\UNC\主机\共享`。不能用 os.path.abspath：它自己先折一遍，折法和系统不一样（留着 C:），判的就不是系统真去开的那个
    try:
        from nt import _getfullpathname
        text = _getfullpathname(path)
    except ImportError:
        text = os.path.abspath(path)
    except (OSError, ValueError):
        return True                                      # 系统都认不出的写法：不拿去试
    text = text.replace("/", "\\")
    if text[:4] in ("\\\\?\\", "\\\\.\\") and text[4:8].upper() != "UNC\\":
        return not (len(text) > 6 and text[4].isalpha() and text[5:7] == ":\\" or text[4:11].casefold() == "volume{")     # 本机的盘：盘符、没有盘符的卷
    share = _share(text)
    return bool(share) and all(share != _share(root) for root in roots)


def _own_places() -> list:
    """项目和附加目录各在哪儿，照打开时的写法和解析以后的写法都算上：它们所在的共享是自己的地方，不是「别的主机」。
    只拿 realpath 以后的去比不够——项目用一种写法打开（\\\\dfs\\ns\\proj）、系统解析成另一台（\\\\srv\\share\\proj）时，
    按打开时的写法写的路径就认不出是自己人，整个项目成了项目外。"""
    try:
        return [p for p in (_project_cwd(), _session.current_project() or "", *project_roots()) if isinstance(p, str) and p]
    except Exception:
        return []


def _elsewhere(path: str, *more: str) -> bool:
    """path 指到别的主机上去了（见 _reaches_elsewhere）：要去碰一个模型写的路径（看它在不在、是不是目录、实际在哪）之前先问这一句。"""
    if not path or not path.replace("/", "\\").startswith("\\\\"):
        return False                                     # 平常的本机路径：不用去数项目有哪些地方
    return _reaches_elsewhere(path, *more, *_own_places())


def _path_inside(path: str, root: str) -> bool:
    if not path or not root:
        return False
    try:
        root_abs = os.path.abspath(root)
        root_real = os.path.normcase(os.path.realpath(root_abs))
        if _elsewhere(os.path.abspath(path), root_abs, root_real):       # 先看 root（项目自己的地方），path 指到别处的就不去碰
            return False
        path_real = os.path.normcase(os.path.realpath(os.path.abspath(path)))
        return os.path.commonpath([path_real, root_real]) == root_real
    except (OSError, ValueError):
        return False


def _current_subagent_worktree():
    try:
        current = _session.current_session()
    except Exception:
        return None
    if not getattr(current, "is_subagent", False):
        return None
    root = getattr(current, "worktree", None)
    if root and os.path.isdir(root):
        return root
    return ""


def _subagent_path_rejection(path: str, target: str = "path") -> str:
    root = _current_subagent_worktree()
    if root is None:
        return ""
    if not root:
        return "拒绝：子 Agent 没有有效 worktree，不能访问文件系统。"
    if not _path_inside(path, root) and not any(
            _path_inside(path, r) for r in getattr(_session.current_session(), "also_reads", ())):
        return f"拒绝：子 Agent 只能访问自己的 worktree，不能访问此{target}: {path}"
    return ""


def stays_in_reach():
    """给一个判断：从目录里往下扫出来的这个文件，实际还在不在这个会话够得着的地方。读哪儿都行的会话（不是子 Agent）返回 None。

    子 Agent 只能碰自己的 worktree（和准它读的那几处）：点名一个路径时 _subagent_path_rejection 按它实际在哪判。可项目里的
    目录联接、符号链接能指到外面——点名那个路径会被拒绝，从项目根一扫（搜索、代码地图、找定义）却顺着读出去了。
    凡是「列出一批文件再去读」的地方都过这一道。按目录记着，不每个文件都问系统。"""
    root = _current_subagent_worktree()
    if root is None:
        return None
    roots = [r for r in (root, *getattr(_session.current_session(), "also_reads", ())) if r]
    seen = {}

    def stays(path: str) -> bool:
        folder = os.path.dirname(os.path.abspath(path))
        if folder not in seen:
            seen[folder] = any(_path_inside(folder, r) for r in roots)
        return seen[folder] and (not os.path.islink(path) or any(_path_inside(path, r) for r in roots))
    return stays


def _subagent_command_rejection(command: str, cwd: str | None = None) -> str:
    root = _current_subagent_worktree()
    if root is None:
        return ""
    if not root:
        return "拒绝：子 Agent 没有有效 worktree，不能执行命令。"
    if cwd and not _path_inside(cwd, root):
        return f"拒绝：子 Agent 命令只能在自己的 worktree 内执行: {cwd}"

    text = command or ""
    if re.search(r"(^|[\\/\s\"'=])\.\.([\\/\s\"']|$)", text):
        return "拒绝：子 Agent 命令不能使用 '..' 跳出自己的 worktree。"

    # 这是 best-effort 防护(子 Agent 是用户派的协作 LLM、非对抗沙箱),正则永远抓不全所有
    # 路径写法;真正的边界是 run_command 的 cwd=worktree。已知未覆盖:未展开的环境变量
    # (%SystemRoot% / $HOME)、命令替换 $(...)。下面尽量堵常见的绝对路径形式。
    path_patterns = [
        r"[A-Za-z]:[\\/][^\s\"'<>|&;]+",        # 带盘符: C:\... / D:/...
        r"\\\\[^\s\"'<>|&;]+",                    # UNC: \\server\share
        # 盘符相对的绝对路径: \Windows\System32\... —— Windows 下解析到当前盘根，逃出 worktree。
        # 要求前面不是字符/冒号/反斜杠(避免命中 UNC 第二段或转义序列)。
        r"(?<![\w:\\])\\(?:[^\s\"'<>|&;\\/]+[\\/])*[^\s\"'<>|&;\\/]+",
        r"(?<![\w:])/(?:home|tmp|var|etc|usr|mnt|workspace|Users|opt|root)/[^\s\"'<>|&;]*",
    ]
    for pattern in path_patterns:
        for match in re.finditer(pattern, text):
            candidate = match.group(0).rstrip(".,)]}")
            if candidate and not _path_inside(candidate, root):
                return f"拒绝：子 Agent 命令引用了 worktree 外路径: {candidate}"
    return ""


def _norm_vpath(path: str) -> str:
    """规范化路径用于验证状态追踪：转成相对项目根的正斜杠路径。"""
    abs_path = _resolve_path(path)
    cwd = _project_cwd()
    abs_real = os.path.realpath(abs_path)
    cwd_real = os.path.realpath(cwd) if cwd else ""
    try:
        inside = cwd_real and os.path.normcase(os.path.commonpath([abs_real, cwd_real])) == os.path.normcase(cwd_real)
    except ValueError:
        inside = False
    if inside:
        rel = os.path.relpath(abs_real, cwd_real)
        return rel.replace("\\", "/")
    # 附加目录里的用完整路径：两个目录里都有 app.py 时，用相对路径会互相顶掉。和 workspace_changes 记的一样
    if root_of(abs_real):
        return abs_real.replace("\\", "/")
    return os.path.normpath(abs_path).replace("\\", "/")


def _mark_current_dirty(full_path: str) -> None:
    try:
        _v_mark_dirty(_session.get_verification(), _norm_vpath(full_path),
                      abs_path=os.path.realpath(_resolve_path(full_path)),
                      outside=_outside_project(_resolve_path(full_path)) == "outside")
    except Exception as e:
        logger.debug(f"验证状态标记 dirty 失败: {e}")
    # 这次工具调用写过哪些文件：写文件工具结束后按它们跑「改完文件后」的钩子
    try:
        from .hooks import note_written
        note_written(os.path.realpath(_resolve_path(full_path)))
    except Exception as e:
        logger.debug(f"记录写过的文件失败: {e}")


def _mark_current_check(full_path: str, passed, checker: str = "") -> None:
    try:
        _v_mark_check(_session.get_verification(), _norm_vpath(full_path), passed, checker or "")
    except Exception as e:
        logger.debug(f"验证状态标记 check 失败: {e}")


def _shell_cwd() -> str:
    """run_command 实际用的 cwd：shell_cwd（存在且是目录）否则退回项目根。"""
    base = getattr(state, "shell_cwd", None)
    if base and os.path.isdir(base):
        return base
    return _project_cwd()


# 在 shell 工作目录（`_shell_cwd()`，跟随 cd）里执行的工具。其余工具按项目根解析路径
# （文件类、git 类）。执行前记录据此写下工具**实际**的工作目录——早先一律按项目根记，
# `cd B` 之后命令明明写在 B，记录却是项目 A，恢复时去 A 要求补验证，B 的改动没人管。
# 改了某个工具用哪个目录时同步这里；test_b04_second_review.py 有一条用例按源码核对这份清单。
SHELL_CWD_TOOLS = frozenset({"run_command", "run_tests", "check_code"})


def tool_work_root(tool: str, args: dict | None = None) -> str:
    """工具 `tool` 这次会在哪个目录执行。参数里的路径指到附加目录里的，就在那边。"""
    args = args if isinstance(args, dict) else {}
    paths = args.get("paths")
    at = args.get("path") or args.get("repo") or args.get("destination") or (paths[0] if isinstance(paths, list) and paths else "")
    if isinstance(at, str) and at and (extra := _extra_root_of(_resolve_path(at))):
        return extra
    return _shell_cwd() if tool in SHELL_CWD_TOOLS else _project_cwd()


def _parse_cd(command: str):
    """纯 cd 命令 → 返回目标【绝对路径】；非纯 cd（复合/重定向/非 cd）→ None。"""
    import re as _re
    s = command.strip()
    # 含 && || | ; 换行 > < 的复合/重定向命令不算"纯 cd"
    if any(op in s for op in ("&&", "||", "|", ";", "\n", ">", "<")):
        return None
    # "cd" / "cd X"；"cdrom" 不匹配（要求 cd 后面要么结尾要么空白）
    m = _re.match(r'^cd(?:\s+(.+))?$', s, _re.IGNORECASE)
    if not m:
        return None
    arg = (m.group(1) or "").strip().strip('"').strip("'")
    if not arg or arg == "~":
        return _project_cwd()                               # cd / cd ~ → 回项目根
    if arg.startswith("~") and (len(arg) == 1 or arg[1] in ("/", "\\")):
        # ~/sub 或 ~\sub → 项目根/sub
        arg = arg[2:].lstrip("/\\") or "."
        target = os.path.join(_project_cwd(), arg)
    else:
        target = arg if os.path.isabs(arg) else os.path.join(_shell_cwd(), arg)
    return os.path.normpath(target)


def _no_ui_refusal(what: str) -> str:
    """没有确认界面、又不是子 Agent 时：默认拒绝，返回给模型的说明；显式打开了
    state.headless_auto_approve（测试这类明确的无界面环境）才放行，返回空串。

    以前 ui_ref 为 None 就直接放行——哪条路径意外没挂上界面，就等于什么都不问。"""
    if getattr(state, "headless_auto_approve", False):
        return ""
    return (f"已拒绝：现在没有确认界面，不能{what}。"
            "无界面运行需要显式打开 state.headless_auto_approve。")


def _outside_project(full: str) -> str:
    """目标和当前项目（工作区，含附加目录）的关系：'' 在里面；'outside' 明明白白在外面；
    'link' 写的是里面的路径、经符号链接 / junction 指到了外面（这种一律不写）。"""
    roots = project_roots()
    if not roots or not full:
        return ""
    if root_of(full):
        return ""
    return "link" if _spelled_inside(full, roots) else "outside"


def _spelled_inside(full: str, roots) -> bool:
    """字面上写的是这些目录里的路径（不解析链接）。"""
    at = os.path.normcase(os.path.normpath(os.path.abspath(full)))
    for root in roots:
        try:
            if os.path.commonpath([at, os.path.normcase(root)]) == os.path.normcase(root):
                return True
        except ValueError:           # 不同盘符
            continue
    return False


def _outside_project_refusal(full: str, action: str = "写入") -> str:
    """在弹确认卡之前就该拒绝的项目外操作；不用拒绝返回空串。

    项目外的文件可以新建、改写（确认卡每次都问、不给记住，见 permission_modes.ALWAYS_ASK_PATH_OPS）——
    无项目时根本没有项目，用户的文件在桌面、下载文件夹哪儿都有（实测：粘贴了桌面上的简历，以前写不进它
    旁边，模型只好写进工作区再用 copy 命令搬过去）。删除、移动会让文件从原处消失，仍然只限项目里；
    经符号链接逃出项目的一律不写。"""
    where = _outside_project(full)
    if not where:
        return ""
    from .file_history import session_workspace
    workspace = session_workspace()
    if where == "link":
        return (f"未{action}：{full} 经符号链接 / junction 指到了当前项目（{workspace}）之外的 {os.path.realpath(full)}，不能{action}。"
                "确实要改那边，请用户把那个文件夹加成项目的附加目录。")
    if action in ("删除", "移动"):
        return (f"未{action}：{full} 不在当前项目（{workspace}）里。删除和移动只限当前项目里的文件；"
                f"要{action}那里的文件，请用户自己操作，或把那个文件夹加成项目的附加目录。不要用 run_command 绕开。")
    return ""


# 用户在确认卡上批准过的项目外写入：确认卡记下、写盘（file_history.prepare_write）时取走，一次一用。
# 项目外的写入必须有这条批准才落盘——哪条路径漏了确认卡，也写不出项目去。按线程记：确认和写盘
# 在同一个 worker 线程里先后发生。
_outside_approvals = threading.local()


def approve_outside_write(full: str) -> None:
    approved = getattr(_outside_approvals, "paths", None)
    if approved is None:
        approved = _outside_approvals.paths = set()
    approved.add(os.path.normcase(os.path.realpath(full)))


def take_outside_approval(full: str) -> bool:
    approved = getattr(_outside_approvals, "paths", None) or set()
    key = os.path.normcase(os.path.realpath(full))
    if key in approved:
        approved.discard(key)
        return True
    return False
