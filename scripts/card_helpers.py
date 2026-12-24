"""弹一张等用户点的卡、在工作线程里等它：Qt 窗口（test_card_window_rules.py 等）和外壳的窗口（test_shell_view.py 等）的测试共用。不碰 Qt。"""
import threading

from src import paths, session

QUESTIONS = [{"question": "用哪个库？", "header": "库", "options": [{"label": "甲", "recommended": True}, {"label": "乙"}]}]
PLAN = {"title": "限流", "plan": "1. 加中间件", "mode": "manual"}
HOOKS = {"path": "h.json", "hooks": [{"label": "改完文件后", "name": "x", "run": "ruff"}]}
BARS = {"command": "command_confirm_bar", "edit": "edit_confirm_bar", "ask": "ask_user_bar", "plan": "plan_bar",
        "hooks_trust": "hook_trust_bar"}
KINDS = tuple(BARS)


def show(ui, kind, sess, /, **extra):
    """弹一张卡，返回 (结果, 完成事件)。"""
    holder, done = {"_session": sess, **extra}, threading.Event()
    {"command": lambda: ui._on_confirm_request("git status", holder, done),
     "edit": lambda: ui._on_edit_confirm_request("a.py", "-old\n+new", holder, done),
     "ask": lambda: ui._on_ask_user_request(QUESTIONS, holder, done),
     "plan": lambda: ui._on_plan_request(PLAN, holder, done),
     "hooks_trust": lambda: ui._on_hooks_trust_request(HOOKS, holder, done)}[kind]()
    return holder, done


def assert_let_go(kind, holder, done):
    """没点就放掉：命令 / 改文件算拒绝，其余不写结果；谁都不许变成同意。"""
    assert done.is_set() and not holder.get("allow") and not {"answers", "decision"} & set(holder)
    if kind in ("command", "edit"):
        assert holder["allow"] is False


def ask_in_worker(ui, sess, data_dir, call):
    """在绑着 sess 的工作线程里调 call()，返回 (线程, 结果列表)。"""
    out = []

    def work():
        paths.set_data_dir(data_dir)
        session.bind_thread(sess)
        try:
            out.append(call())
        finally:
            session.unbind_thread()
            paths.set_data_dir(None)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t, out
