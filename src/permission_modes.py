"""权限模式：哪些操作直接放行、哪些先问用户（输入框底栏那个"模式"菜单）。

五种模式。"计划"就是原来的 Plan 模式（agent_mode="plan"，只给只读工具）；其余四种是执行时的
放行规则，存在会话的 permission_mode 字段里：

    模式                    改文件   普通命令          危险命令 / 脚本改文件 / Git 写 / MCP
    manual 手动             问       问（白名单照旧）   问
    accept_edits 接受编辑   放行     问                问
    auto 自动               放行     放行              问
    bypass 跳过权限确认     放行     放行              放行

放行只在确认入口判一次（界面 control/cards.py、命令行无界面运行 headless.CliUI 的
confirm_command / confirm_edit 开头，都调这里的 check_command / check_edit），按**发起确认的那个
会话**的模式，不分散到各个工具里。界面判到要问就弹卡，无界面时判到要问就拒绝。交互式命令（BLOCKED_COMMANDS）在更早的地方就被拒了，
任何模式都不会放行；子 Agent、手机遥控的规则不经过这里。

"自动"只是按规则拦危险命令（is_destructive_command）和脚本改文件
（下面的 script_writes_files），不像 Claude Code 那样有模型逐条判断风险，所以菜单里不标"推荐"。
"""
import os
import re

PLAN = "plan"
DEFAULT = "manual"

# 确认的"操作类型"：confirm_command(text, kind=...) 由调用方明说是什么操作，放行判定按类型来，
# 不再从确认文案的开头几个字去猜（文案一改，判定就会悄悄失效）。
KIND_COMMAND = "command"            # run_command 的 shell 命令：危险与否按命令内容判断
KIND_GIT_WRITE = "git_write"        # git_commit / git_push 等写工具：每次都问、不给"记住"
KIND_MCP = "mcp"                    # MCP 工具：自动模式也要问；"记住"只记这一个工具
KIND_SPAWN = "spawn_agents"         # 派子 Agent：子 Agent 改文件、跑命令都不再逐条问，
                                    # 做完直接合并回项目——每次都问、不给"记住"
KIND_BROWSER = "browser"            # 浏览器动作：问不问由 tools_browser 按 security.decide_action
                                    # （模式×动作×来源）先判；判到要问就必弹卡（bypass 除外），
                                    # 不在 auto 模式静默放行。"记住"只进会话来源白名单（第 5 步接）
KIND_HTTP = "http"                  # http_request：每个请求都问；"记住"只给本机地址，记「协议://主机:端口」
KIND_HOOK_ASK = "hook_ask"          # 「调用工具前」的钩子说 ask：任何模式都弹卡（连「跳过权限确认」也问）、
                                    # 不给"记住"——钩子要求问，就不能被模式或白名单悄悄放过
KIND_INPUT = "input"                # 给后台命令打字：对着 REPL 打一行就等于跑一段代码，每次都问、不给"记住"
KIND_SCREEN = "screen"              # 看别的程序的窗口：聊天、网银都在桌面上，每次都问、不给"记住"
KIND_SCHEDULE = "schedule"          # 在对话里建、改、删定时任务：以后没人看着的时候一直在跑，和 KIND_HOOK_ASK 一样任何模式都问
KIND_ADMIN = "admin"                # 用管理员权限跑的命令（win_rights.py）：能改整个系统，同上，任何模式都问
KIND_CONNECT = "connect"            # 在对话里加、删外部工具服务（MCP）、让它登录：加了以后灵犀就能调它的工具，本机起的还是在电脑上跑一条命令。同 KIND_SCHEDULE
ALWAYS_ASK_KINDS = (KIND_GIT_WRITE, KIND_SPAWN, KIND_INPUT, KIND_SCREEN, KIND_SCHEDULE, KIND_CONNECT)

# 派子 Agent 确认卡上的标题
SPAWN_AGENTS_PREFIX = "将派出并行子 Agent"

# (取值, 名字, 一句话说明)。菜单按这个顺序列，数字键 1-5 依次对应
MODES = (
    ("auto", "自动", "由灵犀按规则判断，危险命令、脚本改文件、Git 写操作和 MCP 工具仍会询问"),
    ("manual", "手动", "改文件、跑命令前都先问你"),
    ("accept_edits", "接受编辑", "自动接受所有文件编辑，命令仍会询问"),
    (PLAN, "计划", "只调研给方案，不动手改东西"),
    ("bypass", "跳过权限确认", "所有操作都不再询问"),
)
EXEC_MODES = tuple(m for m, _name, _desc in MODES if m != PLAN)
_NAMES = {m: n for m, n, _desc in MODES}


def normalize(mode) -> str:
    """执行时的放行规则；认不出的（旧会话没有这个字段、手改坏了）按"手动"。"""
    return mode if mode in EXEC_MODES else DEFAULT


def current(sess) -> str:
    """这个会话现在的模式（五种之一）。"""
    if getattr(sess, "agent_mode", "act") == PLAN:
        return PLAN
    return normalize(getattr(sess, "permission_mode", DEFAULT))


def apply(sess, mode) -> None:
    """切换模式：计划 → agent_mode=plan（放行规则保留，切回执行时照旧）；其余 → agent_mode=act。"""
    if mode == PLAN:
        sess.agent_mode = PLAN
    else:
        sess.agent_mode = "act"
        sess.permission_mode = normalize(mode)


def name(mode) -> str:
    return _NAMES.get(mode, _NAMES[DEFAULT])


def describe(mode) -> str:
    """菜单里那句说明。"""
    return next((d for m, _n, d in MODES if m == mode), "")


def default_for_new_session(previous, remembered) -> str:
    """新会话用哪种放行规则：沿用上一个会话的，但"跳过权限确认"不往下传，退回记住的那个。"""
    previous = normalize(previous)
    if previous != "bypass":
        return previous
    remembered = normalize(remembered)
    return DEFAULT if remembered == "bypass" else remembered


def label(mode, *, long: bool = False) -> str:
    """回复上方那行小字、结果卡"上次使用"里的写法："手动模式""计划模式"……"""
    if mode == PLAN and long:
        return "计划模式（只调研，不改动）"
    return f"{name(mode)}模式"


def snapshot_mode(snapshot) -> str:
    """结果快照里记的模式。旧快照只有 agent_mode：那时执行一律每次都问，就是"手动"。"""
    if (snapshot or {}).get("agent_mode") == PLAN:
        return PLAN
    return normalize((snapshot or {}).get("permission_mode"))


def allows_edit(mode) -> bool:
    """这个模式下写文件（edit_file / write_file / append_file / apply_patch）不用问。"""
    return mode in ("accept_edits", "auto", "bypass")


def allows_command(mode, *, risky: bool) -> bool:
    """这个模式下这条命令不用问。risky：危险命令、脚本改文件、Git 写操作或 MCP 工具。"""
    if mode == "bypass":
        return True
    if mode == "auto":
        return not risky
    return False


# ── 弹卡之前的放行判定（界面确认卡和无界面运行共用）──────────────────
# 确认卡（control/cards.py）和命令行 -p（headless.py）都先问这里"这一步用不用问人"：
# 界面上判到要问就弹卡，无界面时判到要问就拒绝。两边不各写一份，免得 CLI 放行了界面会问的东西。

# 删除和移动**每次必问、不给"记住"**：它们让文件从这个路径上消失，是永久数据丢失那一类，
# 与危险命令 / Git 写操作同一取舍——"接受编辑 / 自动"模式也不放行。
# outside（新建 / 改写当前项目外的文件）同样每次必问：模式放行的是"项目里的改动"，项目外是用户
# 别处的文件（桌面上的简历……），每一次都要用户亲眼看过
ALWAYS_ASK_PATH_OPS = ("delete", "move", "outside")
PATH_OPS = ("edit", "copy", "delete", "move", "outside")


def is_destructive_command(command: str) -> bool:
    """启发式判断命令是否"危险"（永久数据丢失类）。匹配则**不**给"记住"选项。

    匹配规则保守：宁可多问一次，不要漏给 AI 永久授权后被 rm -rf。
    """
    if not command:
        return False
    c = command.lower()
    c_no_sql_comments = re.sub(r'/\*.*?\*/', ' ', c, flags=re.S)
    patterns = [
        r'\brm\b(?=.*(?:\s|^)(?:-\w*r\w*|-\w*f\w*|--recursive|--force)\b)',
        r'\bdel\s+(?:/[sfqa]\b|/[sfqa]\s)',          # del /s /f /q
        r'\brmdir\s+(?:/s|/q)',
        r'\brd\s+(?:/s|/q)',                         # rd /s /q 是 rmdir 的简写
        r'\berase\s+(?:/[sfq]\b|/[sfq]\s)',
        # git 里丢数据、改写历史的那几条（"自动"模式靠这份清单拦，漏了就不问直接跑）：
        r'\bgit\s+clean\b(?=.*\s(?:-\w*f|--force))',  # 删掉所有没进 git 的文件
        r'\bgit\s+reset\b(?=.*--hard)',
        r'\bgit\s+checkout\b(?=.*\s(?:--(?:\s|$)|\.(?:\s|$)|-f\b|--force))',  # 丢弃工作区改动
        r'\bgit\s+restore\b',
        r'\bgit\s+push\b(?=.*\s(?:--force|-f\b|--force-with-lease|--delete|-d\b|\+\S))',
        r'\bgit\s+branch\b(?=.*\s-d\b)',             # 命令已转小写：-D 和 -d 一起拦
        r'\bgit\s+stash\s+(?:drop|clear)\b',
        r'\bgit\s+(?:filter-branch|filter-repo|update-ref\s+-d)\b',
        r'\bremove-item\b.*-(?:recurse|force)',
        r'\bformat\s+[a-z]:',                        # format C:
        r'\bmkfs\b',
        r'\bdd\s+(?:if|of)=',
        r'\bsudo\b',
        r'\brunas\b',
        r'\bshutdown\b',
        r'\breboot\b',
        r'\bchmod\s+777',
        r'>\s*/dev/sd',                              # 直接写裸盘
        r':>\s*/',                                   # truncate root
    ]
    sql_patterns = [
        r'\bdrop\s+(?:table|database|schema)\b',
        r'\btruncate\s+table\b',
    ]
    return (
        any(re.search(p, c) for p in patterns)
        or any(re.search(p, c_no_sql_comments) for p in sql_patterns)
        or any(_destructive_words(line, patterns) for line in command.splitlines())
    )


# git 的全局选项里后面单独跟一个值的：`git -C 目录 reset --hard`，判子命令前要连值一起剥掉
_GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix",
                      "--config-env", "--attr-source"}
_CMD_SWITCHES = re.compile(r"(?:/[a-z](?::[^/\s]*)?)+", re.I)     # cmd 的开关，可以粘在一起：/s/q
# 这些开关出现在哪个位置都一样危险（rmdir build /s /q、del *.pyc /s /q）
_DESTRUCTIVE_SWITCHES = {"del": "sfqa", "erase": "sfq", "rmdir": "sq", "rd": "sq"}


def _destructive_words(line: str, patterns, _depth: int = 0) -> bool:
    """按词判一行命令里有没有危险操作。上面的正则要求开关紧跟在命令后面、git 后面紧跟子命令，
    换个写法就漏：`rmdir build /s /q`、`rd/s/q dist`、`git -C . reset --hard`。"""
    if _depth > _MAX_NESTING:
        return False
    for words, _infile, _piped in _split_segments(line, quotes='"') or _split_segments(line, quotes=""):
        # 命令可以在任何位置（for … do del、call git …、sudo …），不只看第一个词
        for i, word in enumerate(words):
            head = os.path.basename(word.strip("'()@")).lower()
            glued = re.match(r"(del|erase|rmdir|rd)(/.+)", word.strip("'()@"), re.I)
            rest = words[i + 1:]
            if glued:                                # rd/s/q：basename 会把它拆坏
                head, rest = glued.group(1).lower(), [glued.group(2), *rest]
            if head.endswith(".exe"):
                head = head[:-4]
            if head in _DESTRUCTIVE_SWITCHES:
                given = {m for a in rest if _CMD_SWITCHES.fullmatch(a)
                         for m in re.findall(r"/([a-z])", a.lower())}
                if given & set(_DESTRUCTIVE_SWITCHES[head]):
                    return True
            elif head == "format" and any(re.fullmatch(r"[a-z]:", a, re.I) for a in rest):
                return True
            elif head == "git":
                args = list(rest)
                while args and args[0].startswith("-"):
                    args = args[2:] if args[0] in _GIT_VALUE_OPTIONS else args[1:]
                text = " ".join(["git", *args]).lower()
                if args != rest and any(re.search(p, text) for p in patterns):
                    return True
            elif head in ("cmd", "bash", "sh", "powershell", "pwsh"):
                # cmd /c "rmdir build /s /q"：引号里又是一整条命令行
                if any(" " in a and _destructive_words(a, patterns, _depth + 1) for a in rest):
                    return True
    return False


def normalize_command(command: str) -> str:
    """允许列表用的命令规范化：去首尾空白 + 折叠中间连续空格，便于"相同命令"匹配。"""
    return " ".join((command or "").split())


def base_command(command: str) -> str:
    """从命令字符串里抽出 base（第一个 token），用作前缀白名单的 key。

    例："git status --short" → "git"；"  python  -m pytest" → "python"；"" → ""。
    `cd foo && git status` 返回 "cd"：这里只取字面上的第一个词；整条链能不能沿用「记住」、
    「记住」该记哪个词，由 command_trust 逐段判。
    带路径前缀的（/usr/bin/git、C:\\Tools\\python.exe）取 basename，不同安装路径的同一工具算一个。
    """
    s = (command or "").strip()
    if not s:
        return ""
    return os.path.basename(s.split(None, 1)[0]).lower()


# 只看不改的命令：记住过 git 之后，`cd sub && git status`、`git diff | head` 里的这些段不用另外记住。
# 有输出重定向时不算（_redirects_to_file 另判）。set 不在内：改 PATH / GIT_* 能换掉后面真正跑的程序
_READONLY_BASES = frozenset((
    "cd", "chdir", "pushd", "popd", "echo", "echo.", "rem", "cls", "exit", "ver", "chcp",
    "dir", "type", "tree", "where", "whoami", "hostname", "findstr",
    "pwd", "ls", "cat", "head", "tail", "wc", "grep", "true", "false",
))
# 后面跟的才是真正要跑的东西、又拆不准的：不能沿用「记住」，也不给记
_UNTRUSTABLE_BASES = frozenset(("if", "for", "cmd", "call", "start"))


def _redirects_to_file(command: str) -> bool:
    """引号外有没有把输出写进文件的重定向。> nul、2>&1 不算。"""
    quoted = False
    for i, c in enumerate(command):
        if c == '"':
            quoted = not quoted
        elif c == ">" and not quoted and command[i + 1:i + 2] != ">":
            if not re.match(r'\s*(?:&\s*\d|"?(?:nul|/dev/null)"?(?=[\s&|;)]|$))', command[i + 1:], re.I):
                return True
    return False


def _chain_bases(command: str, _depth: int = 0):
    """命令链每一段真正跑的是什么：([(base, 是不是只读), …], 有没有往文件里写输出)。

    按 cmd 的规矩切：只有双引号是引号（单引号里的 & 照样分隔命令），换行也算分隔；
    引号没配对，cmd 当它一直引到行尾。拆不清楚的段 base 记 ""。"""
    if _depth > _MAX_NESTING or '^"' in command:      # ^" 在 cmd 里不开关引号，我们分不清后面的 &
        return [("", False)], False
    text = "&".join(command.splitlines())
    writes = _redirects_to_file(text)
    bases = []
    for words, _infile, _piped in _split_segments(text, quotes='"') or _split_segments(text + '"', quotes='"'):
        if not words:
            continue
        if os.path.basename(words[0]).lower() in ("start", "start.exe"):
            bases.append(("", False))                # start "标题" 程序：分不出哪个是标题
            continue
        inner, _cwd, nested = _unwrap(words, "")
        if nested:                                   # cmd /c "一整条命令行"
            more, more_writes = _chain_bases(nested, _depth + 1)
            bases.extend(more)
            writes = writes or more_writes
            continue
        base = os.path.basename(inner[0]).lower() if inner else ""
        if base.endswith(".exe"):
            base = base[:-4]
        if base in _UNTRUSTABLE_BASES:
            base = ""
        # 网络路径一碰就会连出去，不算只看
        local = not any(a.startswith(("\\\\", "//")) for a in inner[1:])
        bases.append((base, base in _READONLY_BASES and local))
    return bases, writes


def command_trust(command: str, trusted) -> tuple:
    """整条命令能不能沿用「记住」过的同类命令 → (能不能, 「记住」该记哪个 base；"" = 不给记)。

    trusted(base) 说这个 base 记住过没有。每一段都得记住过或只看不改、而且没有往文件里写输出——
    以前只看第一个词，记住 git 之后 `git status && 任意命令` 都不再问（实测覆盖了项目里的文件）。
    要记的是第一个还没记住的：`cd sub && pytest` 记 pytest，不是 cd，不然记了下次照样问。"""
    bases, writes = _chain_bases(command)
    missing = [b for b, readonly in bases if not readonly and not trusted(b)]
    if missing:
        return False, "" if "" in missing else missing[0]
    known = [b for b, _readonly in bases if trusted(b)]
    if not known:                                    # 全是只看的（dir、cd sub && dir）：也要记住过才不问
        return False, bases[0][0] if bases else ""
    return (False, "") if writes else (True, known[0])


def remember_key(command: str, kind: str, tool: str = "") -> str:
    """"记住同类"记的是什么：shell 命令记 base 命令（git / python …）；MCP 记 "mcp:工具名"
    ——以前从文案取第一个词，记住一个 MCP 工具等于以后所有 MCP 工具都不再问。"""
    if kind == KIND_COMMAND:
        return base_command(command)
    if kind == KIND_MCP and tool:
        return f"mcp:{tool}"
    if kind == KIND_HTTP and tool:
        return f"http:{tool}"
    return ""


def trustable_path(path) -> bool:
    """能不能"信任对此文件的修改"：得是真实文件。apply_patch 的确认用占位名 "(patch)"——
    一次可能改好几个文件，信任它等于以后所有补丁、改任何文件都不再问。"""
    p = (path or "").strip()
    return bool(p) and not (p.startswith("(") and p.endswith(")"))


class CommandCheck:
    """`check_command` 的结论：allowed=不用问就放行；其余是要问时卡片要用的判定结果。"""
    __slots__ = ("allowed", "destructive", "script_write", "script_write_reason", "remember_key")

    def __init__(self, allowed, destructive, script_write, script_write_reason, remember_key):
        self.allowed = allowed
        self.destructive = destructive
        self.script_write = script_write
        self.script_write_reason = script_write_reason
        self.remember_key = remember_key

    @property
    def risky(self) -> bool:
        return self.destructive or self.script_write


def check_command(sess, command: str, *, kind: str = KIND_COMMAND, tool: str = "",
                  stdin: str = "", browser_consequential: bool = False, cwd=None) -> CommandCheck:
    """命令类确认（shell / Git 写 / MCP / 派子 Agent / 浏览器）用不用问。按发起确认的会话判。

    放行优先级：
      0. 钩子要求问（KIND_HOOK_ASK）、动定时任务（KIND_SCHEDULE）、动外部工具服务（KIND_CONNECT）、要管理员权限（KIND_ADMIN）→ 必须问，任何模式都不放行、不给"记住"
      1. Git 写、派子 Agent、命令被"危险"判定、或脚本会写文件 → 永不绕过白名单，
         必须问（只有"跳过权限确认"模式放行）
      2. 权限模式：自动放行普通命令，跳过权限确认全部放行。browser 和 MCP 一样判到要问就必问：
         问不问已由 tools_browser 按模式×动作×来源先判过（security.decide_action），这里再按
         模式放行会把"localhost 首次点击要问"绕掉
      3. 记住过的同类操作 → 放行（shell 命令每一段的 base 命令都要记住过，见 command_trust；
         MCP 按工具名）。先查本会话内存白名单，再查落盘的持久规则（设置 → 权限 可撤销）
      4. 精确字符串命中旧版白名单 → 放行（向后兼容，仅 shell 命令、不带 stdin）
    """
    from . import permission_rules as _rules
    from . import session as _session
    if kind in (KIND_HOOK_ASK, KIND_SCHEDULE, KIND_CONNECT):
        # 钩子要求问（PreToolUse 返回 ask）：不看权限模式、不看记住过的规则，必须问，也不给
        # "记住"。无界面运行没法问，按需要问处理（拒绝）
        return CommandCheck(False, False, False, "", "")
    # 危险操作必须每次确认，永不被白名单绕过。
    # 脚本里用 subprocess 调 rm -rf / git reset --hard，和直接写在命令行里一样危险
    destructive = kind in ALWAYS_ASK_KINDS or (
        kind in (KIND_COMMAND, KIND_ADMIN) and is_destructive_command(command + ("\n" + stdin if stdin else ""))) or (
        kind == KIND_BROWSER and browser_consequential)
    # 跑"会写文件的脚本"和 edit_file 一样是改文件操作：每次必问、不给"记住"。
    # 不然模型写个脚本批量改文件，逐处确认就全绕过了（真实任务里实测出现过）
    reason = ""
    if kind in (KIND_COMMAND, KIND_ADMIN) and not destructive:
        if cwd is None:
            from .tools_common import _shell_cwd
            cwd = _shell_cwd()
        reason = script_write_reason(command, stdin, cwd)
    if kind == KIND_ADMIN:
        return CommandCheck(False, destructive, bool(reason), reason, "")
    risky = destructive or bool(reason)
    def trusted(base: str) -> bool:
        # 持久规则的空 key 恒不放行：risky 时 key 为空，落盘规则同样绕不过危险判定
        return bool(base) and (base in getattr(sess, "command_prefix_allowlist", ())
                               or _rules.allows_command(base, _session.project_of(sess)))

    if risky or kind == KIND_BROWSER:
        remembered, key = False, ""
    elif kind == KIND_COMMAND:
        remembered, key = command_trust(command, trusted)
    else:
        key = remember_key(command, kind, tool)
        remembered = trusted(key)
    result = CommandCheck(False, destructive, bool(reason), reason, key)
    if allows_command(current(sess), risky=risky or kind in (KIND_MCP, KIND_BROWSER, KIND_HTTP)):
        result.allowed = True
    elif remembered:
        result.allowed = True
    # 旧版精确白名单只认整条命令串：带 stdin 时同一条 "python -" 后面跟的是别的代码，不算
    elif (not risky and kind == KIND_COMMAND and not stdin
          and normalize_command(command) in getattr(sess, "command_allowlist", ())):
        result.allowed = True
    return result


def check_edit(sess, path: str, op: str = "edit") -> bool:
    """写文件 / 路径操作（edit / copy / delete / move）不用问就放行吗。按发起确认的会话判。

    delete 与 move 只有"跳过权限确认"放行；其余：用户选过"信任对此文件的修改"（会话白名单 →
    持久规则），或模式是接受编辑 / 自动 / 跳过权限确认。"""
    from . import permission_rules as _rules
    from . import session as _session
    op = op if op in PATH_OPS else "edit"
    if op in ALWAYS_ASK_PATH_OPS:
        return current(sess) == "bypass"
    if trustable_path(path) and path in getattr(sess, "edit_path_allowlist", ()):
        return True
    if _rules.allows_edit(path, _session.project_of(sess)):
        return True
    return allows_edit(current(sess))


# ── 脚本改文件识别 ─────────────────────────────────────────────
# run_command 跑脚本（python fix.py / python - + stdin）批量改文件时，edit_file 的逐处确认
# 不会触发——真实任务里实测过"8 个脚本改文件只确认一条命令"。这里把"会写文件的脚本执行"
# 认出来，confirm_command 把它和危险命令一样对待：每次必问、不给"记住"。
# 是启发式，宁可多问：防的是模型图省事绕确认，不是对抗蓄意混淆。扫不到的形态：
# python -m 模块（如 -m black）、脚本里再调 subprocess、start "标题" 后面的命令
# （引号切词后分不出标题和命令，只认空标题 start ""）。

_INTERP_LANG = {
    "python": "python", "python3": "python", "py": "python",
    "node": "js", "bash": "sh", "sh": "sh",
    "powershell": "ps1", "pwsh": "ps1",
}
_EXT_LANG = {
    ".py": "python", ".js": "js", ".mjs": "js", ".cjs": "js",
    ".sh": "sh", ".ps1": "ps1", ".bat": "cmd", ".cmd": "cmd",
}
_SCRIPT_SCAN_MAX = 200_000     # 脚本文件最多读这么多字符来判定
_CD_COMMANDS = {"cd", "chdir", "pushd"}
_SHELL_LANGS = {"sh", "ps1"}   # 内联代码本身又是一条命令行（bash -c "python fix.py"），要再判一层
_MAX_NESTING = 3               # cmd /c "bash -c '...'" 这种套娃最多跟几层

# 直接执行后面那段代码的选项（区分大小写）
_INLINE_FLAGS = {
    "python": {"-c"},
    "js": {"-e", "--eval", "-p", "--print", "-pe"},
    "sh": {"-c"},
}
# 后面单独跟一个值的选项：那个值不是脚本，要跳过（python -X utf8 fix.py）。
# 区分大小写——python 的 -X 带值，-x 不带
_VALUE_FLAGS = {
    "python": {"-W", "-X", "--check-hash-based-pycs"},
    "js": {"-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions"},
    "sh": {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"},
}
# PowerShell 的参数不分大小写、可以只写前缀（-ex = -ExecutionPolicy，-enc = -EncodedCommand）
_PS_VALUE_PARAMS = (
    "executionpolicy", "windowstyle", "outputformat", "inputformat", "version",
    "configurationname", "psconsolefile", "workingdirectory", "settingsfile", "custompipename",
)
_PS_ALIASES = {"ep": "executionpolicy", "wd": "workingdirectory", "ec": "encodedcommand"}

# open(...) 的写模式：纯 mode 字符串里含 w/a/x/+（"r"/"rb" 不算，errors="replace" 不算）
_PY_OPEN_MODE = r"""['"](?=[rwaxb+]*[wax+])[rwaxb+]{1,4}['"]"""
_WRITE_PATTERNS = {
    "python": (
        r"\bopen\s*\([^)\n]*,\s*" + _PY_OPEN_MODE,
        r"\bopen\s*\([^)\n]*\bmode\s*=\s*" + _PY_OPEN_MODE,
        # 不含 .replace/.rename：str.replace、DataFrame.rename 都是只读操作，误伤面太大
        r"\.(?:write_text|write_bytes|unlink|touch)\s*\(",
        r"\bos\.(?:remove|unlink|rename|renames|replace|rmdir|removedirs)\s*\(",
        r"\bshutil\.(?:copy|copy2|copyfile|copyfileobj|copytree|move|rmtree)\s*\(",
        r"\binplace\s*=\s*True",          # fileinput.input(..., inplace=True) 原地改文件
    ),
    "js": (
        r"\b(?:writeFile|writeFileSync|appendFile|appendFileSync|createWriteStream|"
        r"unlink|unlinkSync|rm|rmSync|rmdir|rmdirSync|rename|renameSync|"
        r"copyFile|copyFileSync|mkdir|mkdirSync|truncate|truncateSync)\s*\(",
    ),
    "sh": (
        r">(?!\s*&)(?!\s*/dev/null)",     # 重定向写文件（2>&1、>/dev/null 不算）
        r"\b(?:tee|cp|mv|rm|mkdir|touch|ln|truncate|dd)\b",
        r"\bsed\b[^|\n]*\s-i\b",
    ),
    "ps1": (
        r"\b(?:Set|Add|Clear)-Content\b|\bOut-File\b|"
        r"\b(?:New|Remove|Copy|Move|Rename)-Item\b",
        r">(?!\s*&)",
    ),
    "cmd": (
        r"\b(?:del|erase|copy|xcopy|robocopy|move|ren|rename|md|mkdir|rd|rmdir)\b",
        r">(?!\s*&)(?!\s*nul)",
    ),
}


def script_writes_files(command: str, stdin: str = "", cwd: str = "") -> bool:
    """这条命令会不会"跑一段会写文件的脚本"（依据见 script_write_reason）。"""
    return bool(script_write_reason(command, stdin, cwd))


def script_write_reason(command: str, stdin: str = "", cwd: str = "", _depth: int = 0) -> str:
    """这条命令为什么算"跑一段会写文件的脚本"；不算 → ""。

    依据写给确认卡上的人看：命中的是脚本第几行、那一行写的什么。以前卡片只说「会改文件」，
    写文件的那行在长脚本后半截被折叠，用户和模型都当成了误判（实测）。

    脚本来源都查：stdin（python - ）、-c/-e/-Command 内联代码、脚本文件（按 cwd 解析，
    链式命令里的 cd 会跟进）、从 < 文件或管道喂给解释器的脚本（type fix.py | python）。
    外面包的一层启动命令会剥掉再看（call / start / cmd /c），shell 的内联代码当命令行再判一层
    （bash -c "python fix.py"）。
    脚本存在但读不了、管道上游产出什么看不到、内容是编码过的 → 按会写处理（宁可多问）。
    """
    if not command or _depth > _MAX_NESTING:
        return ""
    segments = _split_segments(command)
    if segments is None:                             # 引号不配对：不认引号再切一遍，不崩
        segments = [([w.strip("\"'") for w in words], infile.strip("\"'"), piped)
                    for words, infile, piped in _split_segments(command, quotes="")]
    prev = []
    for seg, stdin_file, piped in segments:
        upstream, prev = (prev if piped else None), seg
        inner, seg_cwd, nested = _unwrap(seg, cwd)
        if nested:                                   # cmd /c "一整条命令行"：整条重新判
            why = script_write_reason(nested, stdin, seg_cwd, _depth + 1)
            if why:
                return why
            continue
        if not inner:
            continue
        if inner[0].lower() in _CD_COMMANDS and len(inner) > 1:   # cd sub && python fix.py：跟进目录
            dirs = [a for a in inner[1:] if a.lower() != "/d"]     # cmd 的 cd /d sub
            # 包在 cmd /c 里的 cd 只在那层 shell 里生效，不带到后面的段
            if dirs and inner is seg:
                cwd = _follow_dir(cwd, dirs[0])
            continue
        source, lang, inline = _script_source(inner, stdin, seg_cwd, stdin_file, upstream)
        if source is None:                           # 脚本存在但读不了 / 管道上游看不到
            return "脚本内容看不到（读不了、编码过或从管道送进来），按会改文件处理"
        hit = _first_write(source, lang) if source else None
        if hit is not None:
            return _write_line(source, hit)
        if inline and source and lang in _SHELL_LANGS:
            why = script_write_reason(source, stdin, seg_cwd, _depth + 1)
            if why:
                return why
    return ""


def _first_write(source: str, lang: str):
    """脚本里最靠前的一处写文件操作的位置；没有 → None。"""
    starts = [m.start() for p in _WRITE_PATTERNS[lang]
              for m in [re.search(p, source, re.I)] if m]
    return min(starts) if starts else None


_REASON_LINE_MAX = 80


def _write_line(source: str, pos: int) -> str:
    """「脚本第 N 行：那一行」；只有一行的内联代码不报行号。行太长就截命中处前后一段。"""
    line_no = source.count("\n", 0, pos) + 1
    start = source.rfind("\n", 0, pos) + 1
    end = source.find("\n", pos)
    line = source[start:end if end >= 0 else len(source)]
    col = pos - start
    if len(line) > _REASON_LINE_MAX:
        lo = max(0, col - 30)
        line = ("…" if lo else "") + line[lo:lo + _REASON_LINE_MAX] + "…"
    line = line.strip()
    if "\n" not in source.strip():
        return f"会写文件的代码：{line}"
    return f"脚本第 {line_no} 行：{line}"


def _full_path(path: str, cwd: str) -> str:
    return path if os.path.isabs(path) else os.path.join(cwd or os.getcwd(), path)


def _follow_dir(cwd: str, target: str) -> str:
    full = _full_path(target, cwd)
    return full if os.path.isdir(full) else cwd


def _unwrap(seg: list, cwd: str):
    """剥掉包在外面的启动命令，返回 (里面那段的词, 那段的 cwd, 嵌套的整条命令行)。

    call fix.bat / start "" /b python fix.py / cmd /c python fix.py：真正跑的是后面那段。
    cmd /c "cd sub && python fix.py"：引号里是一整条命令行，从第三项带出来给调用方整条重判。
    没包东西 → 原样返回同一个 seg 对象（调用方靠这个区分"cd 是不是包在里面的"）。
    """
    for _ in range(_MAX_NESTING):
        if not seg:
            break
        head = os.path.basename(seg[0]).lower()
        if head.endswith(".exe"):
            head = head[:-4]
        if head == "call":
            seg = seg[1:]
        elif head == "start":
            rest = seg[1:]
            while rest and (not rest[0] or rest[0].startswith("/")):   # 空标题和 /b /wait 等开关
                if rest[0].lower() == "/d" and len(rest) > 1:           # start /d 目录
                    cwd = _follow_dir(cwd, rest[1])
                    rest = rest[2:]
                else:
                    rest = rest[1:]
            seg = rest
        elif head == "cmd":
            at = next((k for k, a in enumerate(seg) if a.lower() in ("/c", "/k")), -1)
            if at < 0:
                break
            rest = seg[at + 1:]
            if len(rest) == 1:
                return [], cwd, rest[0]
            seg = rest
        else:
            break
    return seg, cwd, ""


def _split_segments(command: str, quotes: str = "\"'"):
    """按引号外的 && || | & ; 把命令切成段，返回 [(词列表, 输入重定向的文件, 是否接在管道后)]。

    逐字符扫而不是按空白切词：模型常写 `a&&b`、`a;b`、`fix.py>out.log`，分隔符和重定向
    两边不带空格，按空白切会把它们和旁边的词粘成一个，后面那段脚本就认不出来。
    重定向（> >> 2> 2>&1 <）从词里摘掉，其中 < 的文件单独带出来（python < fix.py）。
    引号没配对 → None，调用方换 quotes="" 再切。
    """
    segments = []
    words, word, in_word = [], [], False
    stdin_file, piped = "", False
    redirect = ""                                    # 下一个词是重定向的目标："<" 或 ">"
    quote = ""

    def end_word():
        nonlocal in_word, redirect, stdin_file
        if in_word:
            text = "".join(word)
            if redirect == "<":
                stdin_file = text
            elif not redirect:
                words.append(text)
            redirect = ""
        word.clear()
        in_word = False

    def end_segment(next_piped: bool):
        nonlocal words, stdin_file, piped, redirect
        end_word()
        segments.append((words, stdin_file, piped))
        words, stdin_file, piped, redirect = [], "", next_piped, ""

    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if quote:
            if c == quote:
                quote = ""
            else:
                word.append(c)
        elif c in quotes:
            quote, in_word = c, True
        elif c.isspace():
            end_word()
        elif c in "<>":
            if in_word and all(ch.isdigit() for ch in word):   # 2> 前面粘着的 fd 号
                word.clear()
                in_word = False
            end_word()
            if command[i:i + 2] == ">>":
                i += 1
            if command[i + 1:i + 2] == "&":          # 2>&1：fd 复制，没有目标文件，& 也不是分隔符
                i += 1
                while i + 1 < n and command[i + 1].isdigit():
                    i += 1
            else:
                redirect = c
        elif c in "&|;":
            two = command[i:i + 2]
            if two in ("&&", "||"):
                i += 1
            end_segment(next_piped=(c == "|" and two != "||"))
        else:
            word.append(c)
            in_word = True
        i += 1
    if quote:
        return None
    end_segment(False)
    return segments


def _stdin_script(lang: str, stdin: str, cwd: str, stdin_file: str, upstream):
    """解释器从标准输入读脚本时，读到的到底是什么。upstream：管道上一段的词，没接管道是 None。"""
    if stdin_file:                                   # python < fix.py
        return _read_script(stdin_file, cwd, lang)
    if upstream is None:
        return stdin, lang                           # 没接管道：就是 run_command 带的 stdin
    head = os.path.basename(upstream[0]).lower() if upstream else ""
    if head in ("type", "cat"):                      # type fix.py | python
        parts = []
        for path in upstream[1:]:
            if path.startswith("-"):
                continue
            text, _ = _read_script(path, cwd, lang)
            if text is None:
                return None, lang
            parts.append(text)
        return "\n".join(parts), lang
    if head == "echo":                               # echo 代码 | python
        return " ".join(upstream[1:]), lang
    return None, lang                                # 上游产出什么看不到：按会写处理


def _script_source(seg: list, stdin: str, cwd: str, stdin_file: str = "", upstream=None):
    """一段命令的 (脚本内容, 语言, 是不是命令行里直接写的内联代码)。

    不是脚本执行 → ("", "", False)；脚本读不了 / 内容看不到 → (None, 语言, False)。
    """
    base = os.path.basename(seg[0]).lower()
    if base.endswith(".exe"):
        base = base[:-4]
    lang = _INTERP_LANG.get(base)
    if not lang:
        if os.path.splitext(base)[1] in _EXT_LANG:
            return (*_read_script(seg[0], cwd), False)   # 直接跑脚本（Windows 文件关联）
        return "", "", False
    args = seg[1:]
    i = 0
    while i < len(args):                             # 先过选项，停在第一个位置参数上
        arg = args[i]
        if arg == "-":
            return (*_stdin_script(lang, stdin, cwd, stdin_file, upstream), False)
        if not arg.startswith("-") and arg not in _VALUE_FLAGS.get(lang, ()):
            break
        i += 1
        if lang == "ps1":
            param = _ps_param(arg)
            if param == "command":
                return " ".join(args[i:]), lang, True
            if param == "file":
                return (*(_read_script(args[i], cwd, lang) if i < len(args) else ("", lang)), False)
            if param == "encodedcommand":            # base64，看不到内容：按会写处理
                return None, lang, False
            if param == "value":
                i += 1
            continue
        if lang == "python" and arg in ("-m", "--module"):   # 模块代码扫不了，跳过
            return "", lang, False
        # -lc / -Ic 这种粘在一起的短选项，以 c 结尾的也是"后面跟代码"
        if arg in _INLINE_FLAGS[lang] or (lang != "js" and re.fullmatch(r"-[A-Za-z]+c", arg)):
            return " ".join(args[i:]), lang, True
        if arg in _VALUE_FLAGS[lang]:
            i += 1
    rest = args[i:]
    if not rest:                                     # 裸解释器：从 stdin 读脚本
        return (*_stdin_script(lang, stdin, cwd, stdin_file, upstream), False)
    if lang == "ps1":
        # 不写 -Command 也一样：位置参数是脚本文件就跑文件，否则整段当命令执行
        if os.path.exists(_full_path(rest[0], cwd)):
            return (*_read_script(rest[0], cwd, lang), False)
        return " ".join(rest), lang, True
    # 脚本 = 第一个真实存在的位置参数。不认识的带值选项（node --某选项 值 fix.js）
    # 那个值通常不是文件，会被跳过；语言跟解释器走，不看扩展名（python fix.txt 也是脚本）
    for arg in rest:
        if not arg.startswith("-") and os.path.exists(_full_path(arg, cwd)):
            return (*_read_script(arg, cwd, lang), False)
    return "", lang, False                           # 脚本不存在：命令本来就跑不起来


def _ps_param(flag: str) -> str:
    """PowerShell 的 -xxx 是哪一类：command / file / encodedcommand / value（后面跟一个值）/ ""（开关）。"""
    key = flag.lstrip("-").lower()
    key = _PS_ALIASES.get(key, key)
    if not key:
        return ""
    for name in ("command", "file", "encodedcommand"):
        if name.startswith(key):
            return name
    return "value" if any(name.startswith(key) for name in _PS_VALUE_PARAMS) else ""


def _read_script(path: str, cwd: str, lang: str = ""):
    """lang 给了就按它算（python < fix.txt：文件名说明不了语言）；没给按扩展名认。"""
    lang = lang or _EXT_LANG.get(os.path.splitext(path)[1].lower())
    if not lang:
        return "", ""
    try:
        with open(_full_path(path, cwd), "r", encoding="utf-8", errors="replace") as f:
            return f.read(_SCRIPT_SCAN_MAX), lang
    except FileNotFoundError:
        return "", ""                                # 不存在：命令本来就跑不起来
    except OSError:
        return None, lang
