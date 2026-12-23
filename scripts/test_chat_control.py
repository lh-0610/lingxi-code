"""控制逻辑（src/control/）：不依赖 Qt，不起窗口就能测发送、排队、准入。

前半是守门：不许 import Qt 或 src.ui，用到的界面能力都在 ui_port 里写了、Qt 那边都接了。
后半用一个假界面走主要路径，规则和真窗口是同一份代码；真窗口上的行为见
test_b09_exit_barrier.py、test_b09b_input_queue.py、test_control_window_rules.py。
"""
import ast
import inspect
import os
import queue
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from src import agent, input_queue, memory, run_records, session, state, telegram_push
from src.agent_result import AgentResult
from src.control import ChatControl
from src.control.ui_port import EVENTS, ControlUI, MessagesUI

ROOT = Path(__file__).resolve().parent.parent
FILES = sorted((ROOT / "src" / "control").glob("*.py"))


def _tree(path):
    return ast.parse(path.read_text(encoding="utf-8"))


# ══════════════════════════════════════════════════════════════
# 守门
# ══════════════════════════════════════════════════════════════

@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_qt_and_no_ui_imports(path):
    """函数里面的 import 也算：那种只在走到时才报错。"""
    bad = []
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            bad += [a.name for a in node.names if a.name.split(".")[0] in ("PySide6", "shiboken6")
                    or a.name.startswith("src.ui")]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [f"{module}.{a.name}".strip(".") for a in node.names]
            bad += [n for n in names if n.split(".")[0] in ("PySide6", "shiboken6")
                    or n.startswith("src.ui") or (node.level == 2 and n.split(".")[0] == "ui")]
    assert bad == [], f"{path.name} 里 import 了界面的东西：{bad}"


def test_importing_it_does_not_bring_in_the_ui():
    """间接的也不行。（PySide6.QtCore 会被 src/debug_log.py 带进来，那是后端原有的，不算。）"""
    code = ("import sys, src.control; print([m for m in sys.modules if m.startswith('src.ui') "
            "or m in ('PySide6.QtWidgets', 'PySide6.QtGui')])")
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="1")
    out = subprocess.run([sys.executable, "-c", code], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=env, cwd=ROOT, timeout=60)
    assert out.returncode == 0, out.stderr[-800:]
    assert out.stdout.strip().splitlines()[-1] == "[]"


def _chains(path):
    """self.ui.xxx / self.ui.messages.xxx 用到的名字，和 self.ui.post 的事件名。"""
    ui, messages, events = set(), set(), set()
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Attribute):
            text = ast.unparse(node)
            if text.startswith("self.ui.messages."):
                messages.add(text.split(".")[3])
            elif text.startswith("self.ui."):
                ui.add(text.split(".")[2])
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "self.ui.post":
            events.add(ast.literal_eval(node.args[0]))
    return ui, messages, events


def test_everything_asked_of_the_ui_is_in_the_port():
    declared = set(dir(ControlUI)) | set(ControlUI.__annotations__)
    for path in FILES:
        ui, messages, events = _chains(path)
        assert ui <= declared, f"{path.name} 用了接口里没有的 {ui - declared}"
        assert messages <= set(dir(MessagesUI)), f"{path.name}：{messages - set(dir(MessagesUI))}"
        assert events <= set(EVENTS), f"{path.name}：{events - set(EVENTS)}"


def test_the_window_offers_every_event_and_every_entry():
    """每件事都有信号；控制逻辑对外的方法在窗口上都有同名入口，参数也一样——
    控制逻辑内部互相调用时走的就是窗口上的那个。"""
    from src.ui.chat_window import ChatUI
    from src.ui.control_host import SIGNALS, window_name
    from src.ui.widgets import SignalBridge
    assert set(SIGNALS) == set(EVENTS)
    assert all(hasattr(SignalBridge, s) for s in SIGNALS.values())

    def shape(func):
        return [(p.name, p.default) for p in inspect.signature(func).parameters.values()]

    for name, func in inspect.getmembers(ChatControl, inspect.isfunction):
        if name.startswith("_"):
            continue
        entry = getattr(ChatUI, window_name(name), None)
        assert entry is not None, f"窗口上少了 {window_name(name)}"
        assert shape(entry) == shape(func), f"{window_name(name)} 和 {name} 的参数不一样"


# ══════════════════════════════════════════════════════════════
# 假界面：没有 Qt，提示、按钮、消息区都只是记下来
# ══════════════════════════════════════════════════════════════

def _recorders(base, *skip):
    """给接口里其余的方法都配一个「记一笔」的实现。"""
    def make(name):
        return lambda self, *a, **k: self.calls.append((name, *a, *k.values()))
    return {n: make(n) for n in base.__abstractmethods__ - set(skip)}


@contextmanager
def _replaying(self):
    self.calls.append(("replaying",))
    yield


class FakeMessages(type("_M", (MessagesUI,), _recorders(MessagesUI, "replaying"))):
    replaying = _replaying

    def __init__(self):
        self.calls = []

    def texts(self, *tags):
        return [c[1] for c in self.calls if c[0] == "append" and c[2] in tags]


class FakeUI(type("_U", (ControlUI,), _recorders(
        ControlUI, "later", "post", "agent_ui", "toast", "has_input", "compose_text", "pending_images",
        "set_send_button", "clear_input", "discard_sent", "is_compacting", "render_plan", "ask_queue_text"))):
    """界面线程就是测试线程：worker 推来的事件和延时回调都排着，`until` 里才处理。"""

    shown_result_run_id = ""

    def __init__(self):
        self.messages = FakeMessages()
        self.calls, self.toasts, self.button = [], [], "disabled"
        self.text, self.images = "", []
        self.edited = None                    # 「编辑排队消息」对话框里填的
        self._events, self._timers = queue.Queue(), []
        self.control = ChatControl(self)
        self.control.wait_ms = 5

    agent_ui = property(lambda self: self.control)
    has_input = property(lambda self: bool(self.text or self.images))

    def later(self, ms, fn):
        self._timers.append((time.monotonic() + ms / 1000, fn))

    def post(self, event, *args):
        self._events.put((event, args))

    def handle(self, event, args):
        c = self.control
        {"message": self.messages.append, "plan": c.on_plan_update, "run_result": c.on_run_result,
         "finished": c.on_finished_sess, "remote_input": c.on_remote_submit}.get(event, lambda *a: None)(*args)

    def until(self, done, seconds=5.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while not self._events.empty():
                self.handle(*self._events.get())
            now = time.monotonic()
            due = [t for t in self._timers if t[0] <= now]
            self._timers = [t for t in self._timers if t[0] > now]
            for _, fn in due:
                fn()
            if done():
                return True
            time.sleep(0.002)
        return done()

    def settle(self, seconds=0.1):
        """再处理一会儿：确认没有多余的事发生。"""
        self.until(lambda: False, seconds)

    def toast(self, text, ms=1500):
        self.toasts.append(text)

    def set_send_button(self, state):
        self.button = state

    def compose_text(self):
        return self.text

    def pending_images(self):
        return list(self.images)

    def clear_input(self):
        self.text, self.images = "", []

    def discard_sent(self, clear_text, images):
        if clear_text:
            self.text = ""
        self.images = [i for i in self.images if i not in images]

    def is_compacting(self, sess):
        return False

    def render_plan(self, items):
        return False

    def ask_queue_text(self, item):
        return self.edited

    def submit(self, text):
        self.text = text
        self.control.send_message()


class Run:
    def __init__(self, sess):
        self.sess, self.gate, self.outcome = sess, threading.Event(), "completed"
        self.thread = threading.current_thread()

    def finish(self, outcome="completed"):
        self.outcome = outcome
        self.gate.set()


@pytest.fixture()
def pushed(monkeypatch):
    out = []
    monkeypatch.setattr(telegram_push, "push", lambda kind, title, body: out.append(body))
    return out


@pytest.fixture()
def runs(monkeypatch, isolated_memory):
    """假的模型循环：每轮卡在自己的闸上，留下真实的运行记录。"""
    started = []

    def _loop(ui, *, resume=None):
        run = Run(session.current_session())
        record = run_records.begin_run(run.sess)
        started.append(run)
        run.gate.wait(10)
        run_records.finalize_run(run.sess, record, AgentResult(run.outcome))
        return AgentResult(run.outcome)

    monkeypatch.setattr(agent, "agent_loop", _loop)
    yield started
    for run in started:
        run.gate.set()
        run.thread.join(5)


@pytest.fixture()
def ui(runs, pushed):
    return FakeUI()


def _session(text="开场"):
    sess = session.Session()
    sess.chat_history = [SystemMessage(content="s"), HumanMessage(content=text)]
    session.set_active(sess)
    memory.save_session(session=sess)
    return sess


def _said(sess):
    return [m.content for m in sess.chat_history if isinstance(m, HumanMessage)][1:]


# ══════════════════════════════════════════════════════════════
# 发送、停止、准入
# ══════════════════════════════════════════════════════════════

class TestSending:
    def test_idle_session_starts_and_finishes_a_run(self, ui, runs):
        sess = _session()
        ui.submit("你好")
        assert ui.until(lambda: len(runs) == 1)
        assert (runs[0].sess, ui.text, ui.button) == (sess, "", "stop")
        assert _said(sess) == ["你好"]
        assert ("append_user_text", "你好\n\n") in ui.messages.calls
        assert ("add_user_actions", 2) in ui.messages.calls, "气泡上的编辑 / 回退认的是历史下标"
        runs[0].finish()
        assert ui.until(lambda: ui.button == "disabled")
        assert not sess.is_generating and ("run_ended",) in ui.messages.calls
        assert ("notify_finished", sess) in ui.calls

    def test_after_stopping_the_next_message_waits_for_the_old_worker(self, ui, runs):
        sess = _session()
        ui.submit("一")
        assert ui.until(lambda: len(runs) == 1)
        ui.text = ""
        ui.control.on_send_click()                       # 输入框空着：是停止
        assert not sess.is_generating and runs[0].thread.is_alive()
        assert ("release_cards", sess) in ui.calls, "不放掉确认卡，worker 看不到停止标志"
        ui.submit("二")
        ui.settle()
        assert len(runs) == 1 and _said(sess) == ["一"], "旧 worker 没退出：不开新一轮，也不算发送过"
        assert ui.text == "二" and ui.control.pending_run_for(sess).text == "二"
        ui.control.send_message()                        # 再点一次不会登记两条
        assert ui.toasts[-1] == "已有一条消息在等待上一轮结束，未重复登记"
        ui.text = "二，又改了几个字"
        runs[0].finish("cancelled")
        assert ui.until(lambda: len(runs) == 2)
        ui.settle()
        assert len(runs) == 2 and _said(sess) == ["一", "二"], "恰好一次，发的是登记时那份"
        assert ui.text == "二，又改了几个字", "等的时候改过：新稿留着"

    def test_giving_up_never_forces_a_start(self, ui, runs):
        sess = _session()
        ui.submit("一")
        assert ui.until(lambda: len(runs) == 1)
        ui.control.force_stop_generation()
        ui.control.wait_limit = 2
        ui.submit("二")
        assert ui.until(lambda: ui.control.pending_run_for(sess) is None)
        assert len(runs) == 1 and ui.text == "二"
        assert ui.toasts[-1] == "上一轮仍在结束，消息未自动发送；输入已保留，可稍后重试"
        runs[0].finish()
        ui.settle()
        assert len(runs) == 1, "撤回的请求不会被补发"

    def test_a_late_finish_leaves_the_new_run_alone(self, ui, runs):
        sess = _session()
        ui.submit("一")
        assert ui.until(lambda: len(runs) == 1)
        ui.control.on_finished_sess(sess, token=object())
        assert ui.button == "stop" and sess.is_generating
        assert ("notify_finished", sess) not in ui.calls

    def test_switching_away_keeps_the_message_out_of_the_other_session(self, ui, runs):
        first = _session()
        ui.submit("一")
        assert ui.until(lambda: len(runs) == 1)
        ui.control.force_stop_generation()
        ui.submit("二")
        second = _session("另一个")                      # 切走了，但没人来得及取消
        runs[0].finish()
        assert ui.until(lambda: ui.control.pending_run_for(first) is None)
        ui.settle()
        assert len(runs) == 1 and _said(first) == ["一"] and _said(second) == []
        assert ui.toasts[-1] == "消息未发送：已切换到其它会话（输入已保留）"

    def test_no_thread_means_nothing_was_sent(self, ui, runs, monkeypatch):
        from src.control import send

        class _Broken:
            def __init__(self, *a, **k):
                raise RuntimeError("cannot start new thread")

        sess = _session()
        monkeypatch.setattr(send.threading, "Thread", _Broken)
        ui.submit("一")
        assert _said(sess) == [] and ui.text == "一" and ui.button == "enabled"
        assert not sess.is_generating

    def test_a_phone_message_always_gets_an_answer(self, ui, runs, pushed):
        sess = _session()
        ui.control.submit_from_remote("手机上发的")       # 可以在别的线程调：先排着
        assert _said(sess) == []
        assert ui.until(lambda: len(runs) == 1)
        assert state.remote_session is True and pushed == []
        ui.control.submit_from_remote("再来一条")
        assert ui.until(lambda: pushed == ["已排队，当前轮结束后处理"])
        ui.control.force_stop_generation()
        ui.control.submit_from_remote("停了之后发的")
        assert ui.until(lambda: len(pushed) == 2)
        assert pushed[1] == "上一轮正在结束，消息将在其退出后发送"


# ══════════════════════════════════════════════════════════════
# 排队
# ══════════════════════════════════════════════════════════════

class TestQueue:
    def _running(self, ui, runs):
        sess = _session()
        ui.submit("一")
        assert ui.until(lambda: len(runs) == 1)
        return sess

    def test_messages_sent_while_running_go_out_one_by_one(self, ui, runs):
        sess = self._running(ui, runs)
        ui.submit("二"), ui.submit("三")
        assert ui.text == "" and ui.toasts == ["已排队，当前轮结束后处理"] * 2
        assert _said(sess) == ["一"], "排着的不算发送过"
        ids = [it["message_id"] for it in sess.input_queue["items"]]
        for n in (2, 3):
            runs[-1].finish()
            assert ui.until(lambda: len(runs) == n)
        assert _said(sess) == ["一", "二", "三"]
        assert [m.id for m in sess.chat_history[-2:]] == ids, "沿用入队时分配的消息编号"
        runs[-1].finish()
        ui.settle()
        assert len(runs) == 3
        assert {it["state"] for it in sess.input_queue["items"]} == {input_queue.DONE}

    def test_a_failed_round_pauses_the_rest(self, ui, runs):
        sess = self._running(ui, runs)
        ui.submit("二")
        runs[0].finish("failed")
        assert ui.until(lambda: sess.input_queue["paused"])
        ui.settle()
        assert len(runs) == 1 and _said(sess) == ["一"]
        ui.control.on_queue_resume_requested()           # 用户说继续：不被旧的失败拦下
        assert ui.until(lambda: len(runs) == 2)

    def test_leaving_the_session_pauses_its_queue(self, ui, runs):
        sess = self._running(ui, runs)
        ui.submit("二")
        ui.control.queue_pause_for_switch(sess)
        other = _session("另一个")
        runs[0].finish()
        assert ui.until(lambda: not sess.is_generating)
        ui.settle()
        assert len(runs) == 1 and _said(other) == []
        assert sess.input_queue["paused"] and sess.input_queue["items"][0]["state"] == input_queue.QUEUED

    def test_run_this_one_now(self, ui, runs):
        sess = self._running(ui, runs)
        ui.submit("二"), ui.submit("三")
        ui.control.on_queue_process_now_requested(sess.input_queue["items"][1]["queue_item_id"])
        ui.settle(0.05)
        assert len(runs) == 1, "停了，但旧 worker 还没退出"
        runs[0].finish("cancelled")
        assert ui.until(lambda: len(runs) == 2)
        assert _said(sess) == ["一", "三"]
        runs[1].finish()
        ui.settle()
        assert len(runs) == 2 and sess.input_queue["paused"], "其余条目保持暂停"

    def test_editing_a_queued_message(self, ui, runs):
        sess = self._running(ui, runs)
        ui.submit("二")
        ui.edited = "二，改过"
        ui.control.on_queue_edit_requested(sess.input_queue["items"][0]["queue_item_id"])
        runs[0].finish()
        assert ui.until(lambda: len(runs) == 2)
        assert _said(sess) == ["一", "二，改过"]


class TestEditingAQueuedMessage:
    """页内编辑分两步：开始（条目先扣住）、提交或取消。对话框那条路是把两步连着做，见 test_b09b_input_queue.py。"""

    def _editing(self, ui, runs):
        sess = _session()
        ui.submit("一")
        assert ui.until(lambda: len(runs) == 1)
        ui.submit("二")
        item = sess.input_queue["items"][0]
        assert ui.control.begin_queue_edit(item["queue_item_id"]) is item
        assert item["state"] == input_queue.HELD
        return sess, item

    def test_the_old_text_never_goes_out_while_editing(self, ui, runs):
        sess, item = self._editing(ui, runs)
        runs[0].finish()
        assert ui.until(lambda: not sess.is_generating)
        ui.settle()
        assert len(runs) == 1, "上一轮结束了，正在改的这条不能按原文发出去"
        ui.control.finish_queue_edit("二，改过")
        assert ui.until(lambda: len(runs) == 2)
        assert _said(sess) == ["一", "二，改过"]

    def test_cancel_puts_it_back_and_the_queue_goes_on(self, ui, runs):
        sess, item = self._editing(ui, runs)
        ui.control.finish_queue_edit(None)
        assert item["state"] == input_queue.QUEUED and item["text"] == "二"
        runs[0].finish()
        assert ui.until(lambda: len(runs) == 2)
        assert _said(sess) == ["一", "二"]

    def test_empty_text_changes_nothing(self, ui, runs):
        _sess, item = self._editing(ui, runs)
        ui.control.finish_queue_edit("")
        assert item["text"] == "二" and ui.toasts[-1] == "修改未生效：内容为空，未修改"

    def test_one_at_a_time(self, ui, runs):
        sess, _item = self._editing(ui, runs)
        ui.submit("三")
        other = sess.input_queue["items"][1]
        assert ui.control.begin_queue_edit(other["queue_item_id"]) is None
        assert other["state"] == input_queue.QUEUED and ui.toasts[-1] == "先保存或取消正在改的那一条"

    def test_leaving_the_session_gives_the_message_back(self, ui, runs):
        """不放回去的话，条目带着「正在编辑」留在那个会话里，谁也改不完它。"""
        sess, item = self._editing(ui, runs)
        ui.control.queue_pause_for_switch(sess)
        _session("另一个")
        assert item["state"] == input_queue.QUEUED and item["text"] == "二"
        assert sess.input_queue["paused"] and ui.toasts[-1] == "排队消息的修改没有保存"
        ui.control.finish_queue_edit("迟到的提交")
        assert item["text"] == "二", "已经离开了，迟到的提交不算"

    def test_a_run_that_failed_meanwhile_stays_paused(self, ui, runs):
        sess, item = self._editing(ui, runs)
        runs[0].finish("failed")
        assert ui.until(lambda: sess.input_queue["paused"])
        ui.control.finish_queue_edit("二，改过")
        ui.settle()
        assert item["text"] == "二，改过" and sess.input_queue["paused"] and len(runs) == 1



# ══════════════════════════════════════════════════════════════
# 结果和重画归谁
# ══════════════════════════════════════════════════════════════

def _ended(sess, outcome="failed"):
    record = run_records.begin_run(sess)
    return run_records.finalize_run(sess, record, AgentResult(outcome, "测试")).snapshot


class TestWhoseResult:
    def _cards(self, ui):
        return [c[1]["run_id"] for c in ui.calls if c[0] == "show_result_card"]

    def test_only_the_session_in_front_gets_a_card(self, ui):
        background = _session("后台")
        result = _ended(background)
        front = _session("前台")
        background.needs_redraw = False
        ui.control.deliver_run_result(background, result["run_id"], result)
        ui.settle(0.02)
        assert self._cards(ui) == [] and background.needs_redraw and not front.needs_redraw
        session.set_active(background)                   # 切回去：从会话自己的记录画出来
        ui.control.redraw_chat()
        assert self._cards(ui) == [result["run_id"]]

    def test_once_per_run_and_never_an_older_one(self, ui):
        sess = _session()
        old, new = _ended(sess), _ended(sess)
        for result in (new, new, old):
            ui.control.on_run_result(sess, result["run_id"], result)
        assert self._cards(ui) == [new["run_id"]]

    def test_continue_waits_for_the_old_worker_and_starts_once(self, ui, runs, monkeypatch):
        from src import models
        monkeypatch.setattr(models, "get_model_config_issues", lambda *a, **k: [])
        sess = _session()
        sess.current_model_index = next(i for i, m in enumerate(models.MODEL_LIST)
                                        if m[1] not in ("claude-code", "ollama"))
        result = _ended(sess, "cancelled")
        ui.control.render_result_card(result)
        view = next(c[1] for c in ui.calls if c[0] == "show_result_card")
        release = threading.Event()
        sess.last_worker = threading.Thread(target=release.wait, args=(10,), daemon=True)
        sess.last_worker.start()
        ui.control.on_result_continue(view)
        ui.control.on_result_continue(view)
        ui.submit("趁机发一条")
        ui.settle(0.05)
        assert runs == [] and _said(sess) == [], "等的时候什么都不开"
        release.set()
        assert ui.until(lambda: len(runs) == 1)
        assert runs[0].sess is sess and not sess.resume_pending
        ui.settle()
        assert len(runs) == 1

    def test_background_output_is_kept_for_when_you_come_back(self, ui):
        background = _session("后台")
        _session("前台")
        background.is_generating = True
        session.bind_thread(background)
        try:
            ui.control.show_message("写到一半", "ai_msg")
        finally:
            session.unbind_thread()
        ui.settle(0.02)
        assert ui.messages.calls == [], "不插进前台会话"
        session.set_active(background)
        ui.control.redraw_chat_live()
        background.is_generating = False
        assert ui.messages.texts("user_msg", "ai_msg") == ["后台\n\n", "写到一半"]
