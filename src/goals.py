"""/goal：用户给一条检查命令，灵犀每次想收工时程序自己跑一遍，没过就把输出交回去接着修，直到通过。

- 命令是**用户自己打的**，就按他打的跑，不再弹卡；模型改不了它，也不能自己定一个目标。
- 有个头：最多核对 LIMIT 次；连着 SAME 次输出一模一样就停下，说明它卡住了，再来也是白花钱。
- 没达到就照实说没达到，不算做完；达到以后又改过、次数用完了没再核对的，也照实说。
"""
import hashlib
import re

LIMIT, SAME, TIMEOUT_S = 10, 3, 900
NOTHING_ELSE = "让下面这条检查通过。"
USAGE = ("用法：第一行写检查命令，第二行起写要做的事（可以不写）\n\n/goal pytest -q\n把登录那几条失败的测试修好\n\n"
         f"灵犀每次想收工时会跑一遍这条命令，没通过（退出码不是 0）就把输出交给它接着修，最多 {LIMIT} 次。")


def parse(args) -> tuple[str, str]:
    """(检查命令, 要做的事)。没写命令是空串。"""
    first, _, rest = (args or "").strip().partition("\n")
    return first.strip().strip("`").strip(), rest.strip()


def message(command, what) -> str:
    """发给模型的那段话。"""
    return (f"{what or NOTHING_ELSE}\n\n目标：让这条命令通过（退出码 0）\n```\n{command}\n```\n"
            "你觉得做好了就收工，程序会自己跑一遍来核对；没过会把输出交给你接着修。要靠把问题真的修好来通过："
            "不要删掉或跳过失败的检查、放松条件、改这条命令会读的配置来绕过去。确实过不了就说清楚卡在哪。")


def new(command) -> dict:
    return {"command": command, "runs": 0, "outputs": [], "passed_at": None, "over": ""}


def typed(text) -> str:
    """展开了的那段 → 用户当初打的「/goal 命令 换行 要做的事」。编辑重发时用；认不出来是空串。"""
    m = re.fullmatch(r"(.*?)\n\n目标：让这条命令通过（退出码 0）\n```\n(.*?)\n```\n.*", text, re.S)
    return "" if not m else f"/goal {m[2]}" + ("" if m[1] == NOTHING_ELSE else f"\n{m[1]}")


def still_passed(goal, history) -> bool:
    """通过以后又被别的检查交回去过：之后只看没改的，不用再跑一遍。"""
    if goal["passed_at"] is None:
        return False
    from .streaming import PLAN_MODE_READONLY_TOOLS
    used = {c.get("name") for m in history[goal["passed_at"]:] for c in getattr(m, "tool_calls", None) or []}
    return used <= PLAN_MODE_READONLY_TOOLS


def check(goal, history):
    """跑一遍检查命令，返回这次运行（hooks.HookRun）。note 里写好了接下来怎么办。"""
    import time

    from . import hooks
    from .tools_check import _record_command_test_result
    _project, cwd = hooks._context()
    ui, started = hooks._ui(), time.time()
    goal["runs"] += 1
    hooks._waiting(ui, f"核对目标：{goal['command'][:80]}…")
    try:
        run = hooks.run_hook(hooks.Hook(event=hooks.BEFORE_FINISH, run=goal["command"], name="目标", timeout=TIMEOUT_S, on_error=hooks.ON_ERROR_BLOCK), cwd=cwd,
                             should_stop=hooks._stop_requested, as_typed=True)
    finally:
        hooks._waiting(ui, "")
    if run.outcome != hooks.STOPPED:
        if run.outcome == hooks.OK:
            goal["passed_at"] = len(history)
            run.note = f"达到了（第 {goal['runs']} 次核对）"
        else:
            goal["passed_at"] = None
            goal["outputs"].append(_shape(run.text()))
            goal["over"] = f"超过 {TIMEOUT_S // 60} 分钟没跑完，不再继续" if run.outcome == hooks.TIMEOUT else given_up(goal)
            run.note = goal["over"] or f"没达到，交给灵犀接着修（第 {goal['runs']} / {LIMIT} 次）"
        if run.code is not None:                         # 目标命令就是测试命令的话，算跑过测试了
            _record_command_test_result(goal["command"], cwd, run.code, run.text(), started)
    hooks._show(ui, run)
    return run


# 时间、耗时（「p95 = 180ms」这种等号后面的是指标，留着）、内存地址、编号、临时文件夹、端口、进程号
_NOISE = re.compile(r"(?:\d{4}-\d\d-\d\d[T ]?)?(?<!\d)\d\d?:\d\d:\d\d(?:[.,]\d+)?Z?|(?<![\w.])(?<![=<>])(?<![=<>] )\d+(?:\.\d+)?\s*(?:ms|s|secs?|seconds?|毫秒|秒)(?![A-Za-z0-9_])|0x[0-9a-f]+|"
                    r"\b(?=[0-9a-f]{8})(?=[0-9a-f-]*\d)[0-9a-f]{8}[0-9a-f-]*\b|\bpytest-\d+|[\\/]tmp\w*|(?:localhost|127\.0\.0\.1|0\.0\.0\.0):\d+|\bpid\W{1,3}\d+", re.I)


def _shape(text) -> str:
    """输出的样子，耗时、几点几分、内存地址不算：只有这些变了就是一模一样。别的数字留着：覆盖率、还剩几个错，看的就是数字。"""
    return hashlib.sha1(_NOISE.sub("0", text).encode("utf-8", "replace")).hexdigest()


def given_up(goal) -> str:
    """不再接着修的原因；还能接着修是空串。"""
    if goal["runs"] >= LIMIT:
        return f"核对了 {LIMIT} 次都没达到，不再继续"
    last = goal["outputs"][-SAME:]
    if len(last) == SAME and len(set(last)) == 1:
        return f"连着 {SAME} 次输出一模一样，像是卡住了，不再继续"
    return ""
