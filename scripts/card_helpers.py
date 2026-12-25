"""弹一张等用户点的卡、在工作线程里等它、在网页上点它：带窗口的测试共用（test_card_window_rules.py、test_shell_view.py 等）。"""
import contextlib
import threading

import pytest

from fake_shell import post, spin
from src import paths, session

QUESTIONS = [{"question": "用哪个库？", "header": "库", "options": [{"label": "甲", "recommended": True}, {"label": "乙"}]}]
PLAN = {"title": "限流", "plan": "1. 加中间件", "mode": "manual"}
HOOKS = {"path": "h.json", "hooks": [{"label": "改完文件后", "name": "x", "run": "ruff"}]}
KINDS = ("command", "edit", "ask", "plan", "hooks_trust")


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


# ── 网页那头 ──

def drawn(ui, kind):
    """网页上这种卡此刻画着什么；没有画着是 None。页面要先 ready。"""
    spin(lambda: not ui.chat_area._queue, what="送出去")
    got = ui.wire.ops("waitCards")
    return next((c for c in (got[-1][1] if got else []) if c["kind"] == kind), None)


def buttons(ui, kind):
    """这张卡上点得了的那几项：编号 → 悬停提示。"""
    return {b["key"]: b["tip"] for b in drawn(ui, kind)["buttons"] if b["enabled"]}


def body(ui, kind):
    """卡上原样列出来的命令 / 差异。"""
    return "".join(text for _style, text in drawn(ui, kind)["body"])


def press(ui, kind, action):
    """在网页上点这张卡的一项。点了没给的那一项，和真网页硬报一个一样：不算数。"""
    post(ui, t="cardPress", id=ui._cards.open[kind].id, action=action)


def write(ui, kind, text):
    """在这张卡的意见框里写字。"""
    post(ui, t="cardText", id=ui._cards.open[kind].id, text=text)


@contextlib.contextmanager
def answering(ui, *steps):
    """里面弹出来的弹窗、菜单一个个照 steps 答（一步是 test_shell_popups 的 click(ui, 字)、close(ui) 这种），给回看到的那些。"""
    from src.control import popups
    from test_shell_popups import Answers
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(popups, "SETTLE_S", 0)                # 刚露出来那半秒在 test_popups.py 里测
        a = Answers(ui, steps)
        try:
            yield a.views
        finally:
            a.timer.stop()
            a.late.stop()
        if a.wrong:
            raise a.wrong[0]
        assert not a.stuck, f"停在那里没人答：{a.stuck}"
        assert not a.steps, "该弹的没弹出来"
