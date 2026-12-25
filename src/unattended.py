"""没人看着的一次运行（定时任务）：准它用哪些工具、该问人的时候怎么答、跟它交代什么。

和界面上的后台会话是同一种 Session、同一个 agent_loop，只是没有人会来点卡：
- **要问的一律算拒绝**，原因交给模型，记一笔（`denied`），不停在那里等。手机确认也不推：半夜推来一张卡，等的还是没人。
- **只读档连写文件、跑命令的工具都不给它**，用户平时「允许并记住」过的也不算：记住的时候你坐在电脑前，那次同意管不到半夜自己跑的。
- 侧栏浏览器、桌面窗口不给：那是用户正在用、登录着的。派子 Agent 也不给：它改文件、跑命令都不逐条过问。
- Git 只能看，不能提交、切分支；推送、发布更不行，收不回来。

标记挂在会话上（`Session.unattended`），一轮跑完就摘掉（`leave`）：之后用户接着这个会话聊，和平常的一样。
"""
import re

from . import permission_modes as _pm
from . import schedules

MAX_ROUNDS = 100                         # 设置里不限轮数的，没人看着也得有个头
MODES = {schedules.READ: "manual", schedules.EDIT: "accept_edits", schedules.RUN: "auto"}

# 用户正在用的东西、要人回答的、交出去就没人盯的
_NEVER = frozenset(("window_screenshot ask_user propose_plan spawn_agents agent_status message_agent stop_agent "
                    "git_stage git_unstage git_commit git_switch git_push create_pr send_input").split())
# 只读档在 Plan 模式那份只读名单上再去掉的：记忆、别的会话的后台命令
_NOT_READING = frozenset("remember forget read_background_output list_background_commands stop_agent describe_mcp_tools".split())
# 命令里动 Git 的：只留看的（status / log / diff / show…）。和上面不给 git_commit 是一回事，不能换成命令就过去了
_GIT_WRITE = re.compile(r"\bgit\b[^|;&\n]*?\s(?:add|commit|merge|rebase|switch|checkout|restore|reset|revert|cherry-pick|am|apply|stash|tag|pull|rm|mv|clean|worktree)\b", re.I)
_OUTWARD = re.compile(r"\bgit\b[^|;&\n]*\bpush\b|\bgh\b\s+\w|\b(?:npm|pnpm|yarn|cargo|poetry|uv)\s+publish\b|\btwine\s+upload\b|\bdocker\s+push\b", re.I)


def tools_for(access, names) -> frozenset:
    """names：现在有的全部工具。"""
    got = {n for n in names if n not in _NEVER and not n.startswith("browser_")}
    if access == schedules.READ:
        from .streaming import PLAN_MODE_READONLY_TOOLS
        got &= PLAN_MODE_READONLY_TOOLS - _NOT_READING
    return frozenset(got)


def _prompt(name, access) -> str:
    can = {schedules.READ: "只能看，不能改文件、不能跑命令。", schedules.EDIT: "可以改这个项目里的文件；命令只能跑用户记住过的那些。",
           schedules.RUN: "可以改这个项目里的文件、跑普通命令；危险命令、Git 提交和推送、发布不行。"}[access]
    return ("\n\n# 这是一次定时任务\n"
            f"「{name}」到点自动开跑，现在没有人在看，也没有人能回答你。{can}\n"
            "要用户同意的操作会直接被拒绝：别重试，换个做法，做不到就写明还差什么、要用户做什么。\n"
            "拿不准的自己选最稳妥的接着做，并写明替用户选了什么。最后一条回复就是交给用户的结果：先写结论，写完整。")


def enter(sess, task) -> None:
    """把一条定时任务的规矩套到这个会话上。"""
    from . import config
    from .tools import build_all_tools
    sess.unattended = {"id": task["id"], "name": task["name"], "access": task["access"], "denied": []}
    _pm.apply(sess, MODES[task["access"]])
    sess.allowed_tools = tools_for(task["access"], [t.name for t in build_all_tools()])
    sess.agent_prompt = _prompt(task["name"], task["access"])
    sess.max_rounds = min(config.AGENT_MAX_ROUNDS or MAX_ROUNDS, MAX_ROUNDS)


def leave(sess) -> None:
    """跑完了：摘掉标记，之后就是个普通会话。放行的规则退回「手动」，不能因为这个会话是半夜放开的，白天接着聊也不问。"""
    if sess.unattended is None:
        return
    from .headless import stop_commands
    stop_commands(sess)                  # 没有人会去关它起的服务
    sess.unattended = sess.allowed_tools = sess.max_rounds = None
    sess.agent_prompt = ""
    _pm.apply(sess, _pm.DEFAULT)


def _refuse(sess, what, why="") -> tuple[bool, str]:
    sess.unattended["denied"].append(what)
    return False, (f"这是定时任务，没有人能确认这一步。{what}要先问用户{f'（{why}）' if why else ''}，已自动拒绝。"
                   "不要重试同样的操作：换一个不需要确认的做法；做不到就在最终回复里写明需要用户做什么。")


def command(sess, check, text, kind) -> tuple[bool, str]:
    """命令类的确认。check：permission_modes.check_command 判的。"""
    from .headless import what_command
    what = what_command(text, kind)
    if sess.unattended["access"] == schedules.READ:
        return _refuse(sess, what, "只读的任务")
    if kind == _pm.KIND_COMMAND and _OUTWARD.search(text):
        return _refuse(sess, what, "推送和发布收不回来")
    if kind == _pm.KIND_COMMAND and _GIT_WRITE.search(text):
        return _refuse(sess, what, "没有人看着，不动 Git")
    if check.allowed:
        return True, ""
    return _refuse(sess, what, "危险操作" if check.destructive else "脚本会改文件" if check.script_write else "")


def edit(sess, allowed, path, op) -> tuple[bool, str]:
    """改文件的确认。allowed：permission_modes.check_edit 判的。"""
    from .headless import what_edit
    if allowed and sess.unattended["access"] != schedules.READ:
        return True, ""
    return _refuse(sess, what_edit(path, op), "只读的任务" if sess.unattended["access"] == schedules.READ else "")
