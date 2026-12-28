"""没人看着的一次运行（定时任务）：准它用哪些工具、该问人的时候怎么答、跟它交代什么。

和界面上的后台会话是同一种 Session、同一个 agent_loop，只是没有人会来点卡：
- **要问的一律算拒绝**，原因交给模型，记一笔（`denied`），不停在那里等。手机确认也不推：半夜推来一张卡，等的还是没人。
- **只读档连写文件、跑命令的工具都不给它**，用户平时「允许并记住」过的也不算：记住的时候你坐在电脑前，那次同意管不到半夜自己跑的。
- **改文件档不给跑测试、跑检查**：它刚写的测试文件里写什么就跑什么，等于能跑任意代码。
- 侧栏浏览器、桌面窗口不给：那是用户正在用、登录着的。派子 Agent 也不给：它改文件、跑命令都不逐条过问。长期记忆不给动：以后每个会话都会看到。
- Git 只能看；往外发、删东西、改系统设置的命令不跑（command_reach.py，按词判，脚本里的拦不全）。
- **写了就会自己跑起来的地方不让写**（`off_limits`）：`.git`、钩子、灵犀自己的数据——包括定时任务自己这一条，不然能给自己升档。

标记挂在会话上（`Session.unattended`），一轮跑完就摘掉（`leave`）：之后用户接着这个会话聊，和平常的一样。
"""
import os

from . import command_reach, paths
from . import permission_modes as _pm
from . import schedules

MAX_ROUNDS = 100                         # 设置里不限轮数的，没人看着也得有个头
MODES = {schedules.READ: "manual", schedules.EDIT: "accept_edits", schedules.RUN: "auto"}

# 用户正在用的东西、要人回答的、交出去就没人盯的
_NEVER = frozenset(("window_screenshot ask_user propose_plan spawn_agents agent_status message_agent stop_agent "
                    "git_stage git_unstage git_commit git_switch git_push create_pr review_pr send_input remember forget schedule_task connect_mcp").split())
# 只读档在 Plan 模式那份只读名单上再去掉的：别的会话的后台命令
_NOT_READING = frozenset("read_background_output list_background_commands describe_mcp_tools".split())
_RUNS_CODE = frozenset("run_tests check_code notebook_run".split())
_AUTORUN = frozenset((".git", ".lingxi", ".claude", ".husky"))           # 里面的钩子、设置会自己跑起来


def tools_for(access, names) -> frozenset:
    """names：现在有的全部工具。"""
    got = {n for n in names if n not in _NEVER and not n.startswith("browser_")}
    if access == schedules.READ:
        from .streaming import PLAN_MODE_READONLY_TOOLS
        got &= PLAN_MODE_READONLY_TOOLS - _NOT_READING | {"check_dependencies"}
    elif access == schedules.EDIT:
        got -= _RUNS_CODE
    return frozenset(got)


def _prompt(name, access) -> str:
    can = {schedules.READ: "只能看，不能改文件、不能跑命令。", schedules.EDIT: "可以改这个项目里的文件，命令只能跑用户记住过的那些；没有跑测试的工具，改完自己再读一遍核对。",
           schedules.RUN: "可以改这个项目里的文件、跑普通命令和测试；删除、Git 提交和推送、发布、改系统设置不行。"}[access]
    return ("\n\n# 这是一次定时任务\n"
            f"「{name}」到点自动开跑，现在没有人在看，也没有人能回答你。{can}\n"
            "要用户同意的操作会直接被拒绝：别重试，换个做法，做不到就写明还差什么、要用户做什么。\n"
            "拿不准的自己选最稳妥的接着做，并写明替用户选了什么。最后一条回复就是交给用户的结果：先写结论，写完整。")


def enter(sess, task) -> None:
    """把一条定时任务的规矩套到这个会话上。"""
    from . import config
    from .tools import build_all_tools
    sess.unattended = {"id": task["id"], "name": task["name"], "access": task["access"], "denied": [], "wrote": set(), "result": None}
    _pm.apply(sess, MODES[task["access"]])
    sess.allowed_tools = tools_for(task["access"], [t.name for t in build_all_tools()])
    sess.agent_prompt = _prompt(task["name"], task["access"])
    sess.max_rounds = min(config.AGENT_MAX_ROUNDS or MAX_ROUNDS, MAX_ROUNDS)


def leave(sess, result=None) -> None:
    """跑完了：摘掉标记，之后就是个普通会话。放行的规则退回「手动」，不能因为这个会话是半夜放开的，白天接着聊也不问。"""
    if sess.unattended is None:
        return
    sess.unattended["result"] = result   # 怎么结束的、为什么（钩子拦下的没有运行记录，只有这里知道）
    from .headless import stop_commands
    stop_commands(sess)                  # 没有人会去关它起的服务
    schedules.settle(sess.unattended["id"], sess.unattended["wrote"])
    sess.unattended = sess.allowed_tools = sess.max_rounds = None
    sess.agent_prompt = ""
    _pm.apply(sess, _pm.DEFAULT)


def _refuse(sess, what, why="") -> tuple[bool, str]:
    sess.unattended["denied"].append(what)
    return False, (f"这是定时任务，没有人能确认这一步。{what}要先问用户{f'（{why}）' if why else ''}，已自动拒绝。"
                   "不要重试同样的操作：换一个不需要确认的做法；做不到就在最终回复里写明需要用户做什么。")


def runs_by_itself(full, root="") -> bool:
    """在 .git、.lingxi 这些文件夹里（或者就是它）。项目自己放在 .claude/worktrees 下面的，从 root 往里算，不能整个都不让写。"""
    real = os.path.realpath(full)
    try:
        inside = os.path.relpath(real, os.path.realpath(root)) if root else real
    except ValueError:                                                   # 在另一个盘
        inside = real
    inside = real if inside.startswith("..") else inside
    return bool({p.split(":")[0].rstrip(". ").casefold() for p in inside.split(os.sep)} & _AUTORUN)          # .git::$INDEX_ALLOCATION、「.git.」也是它


def off_limits(full) -> str:
    """没人看着的这一轮不能写这个文件的原因；能写（或者有人看着）返回空串。真正落盘前也会再问一次（file_history.prepare_write）。"""
    from . import session
    if session.current_session().unattended is None:
        return ""
    from .tools_common import root_of
    real = os.path.realpath(full)
    if runs_by_itself(real, root_of(real)):
        return command_reach.HOOKS
    own = [paths.memory_dir(), paths.CONFIG_PATH, paths.LOG_DIR, paths.roles_dir()]
    at = os.path.normcase(real)
    if any(at == (o := os.path.normcase(os.path.realpath(p))) or at.startswith(o + os.sep) for p in own):
        return "这是灵犀自己的数据"
    return ""


def blocks(*targets) -> str:
    """真正落盘前的最后一问：不能写就返回给模型的话，并且记一笔。"""
    from . import session
    for full in targets:
        if full and (why := off_limits(full)):
            session.current_session().unattended["denied"].append(full)
            return f"未写入：{full}，{why}，定时任务不能改"
    if (mine := session.current_session().unattended) is not None:
        mine["wrote"].update(t for t in targets if t)    # 它写过哪些：看着的那个文件夹里，这些不算新文件
    return ""


def command(sess, check, text, kind, stdin="", tool="") -> tuple[bool, str]:
    """命令类的确认。check：permission_modes.check_command 判的。"""
    from .headless import what_command
    from .tools_common import _shell_cwd, work_root
    what = what_command(text, kind)
    if sess.unattended["access"] == schedules.READ:
        from .tools_deps import REMEMBER
        if check.allowed and tool == REMEMBER:           # 只发依赖的名字和版本号，不碰项目；要你在卡上记住过
            return True, ""
        return _refuse(sess, what, "只读的任务")
    if kind == _pm.KIND_COMMAND and (why := command_reach.why_not(text, stdin, _shell_cwd(), work_root(_shell_cwd()))):
        return _refuse(sess, what, why)
    if check.allowed:
        return True, ""
    return _refuse(sess, what, "危险操作" if check.destructive else "脚本会改文件" if check.script_write else "")


def edit(sess, allowed, path, op) -> tuple[bool, str]:
    """改文件的确认。allowed：permission_modes.check_edit 判的。"""
    from .headless import what_edit
    if os.path.isabs(path or "") and (why := off_limits(path)):
        return _refuse(sess, what_edit(path, op), why)
    if allowed and sess.unattended["access"] != schedules.READ:
        return True, ""
    return _refuse(sess, what_edit(path, op), "只读的任务" if sess.unattended["access"] == schedules.READ else "")
