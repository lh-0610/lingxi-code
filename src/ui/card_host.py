"""等用户点的卡（确认命令 / 改文件、提问、方案、钩子信任）在窗口上的入口。规则在 src/control/cards.py，
画法在 web_cards。

worker 线程从 confirm_command 这类公开方法进来；界面线程的信号槽、换会话、关窗也都转给确认台。
"""
import threading

from ..loop import alive
from .control_host import control_of


class _Shown:
    """窗口上的旧名字（`_ask_holder` 这类）：读写的就是确认台里正显示着的那张卡，没有时是 None。"""

    def __init__(self, kind, field):
        self._kind, self._field = kind, field

    def __get__(self, window, owner=None):
        if window is None:
            return self
        return getattr(window._cards.open.get(self._kind), self._field, None)

    def __set__(self, window, value):
        from ..control.cards import Card
        card = window._cards.open.setdefault(self._kind, Card(self._kind, holder={}, done=threading.Event()))
        setattr(card, self._field, value)


class CardHostMixin:
    """窗口（shell/app.py 的 ShellApp）的 mixin。"""

    _command_confirm_result_holder = _Shown("command", "holder")
    _command_confirm_done_event = _Shown("command", "done")
    _edit_confirm_result_holder = _Shown("edit", "holder")
    _edit_confirm_done_event = _Shown("edit", "done")
    _ask_holder, _ask_done = _Shown("ask", "holder"), _Shown("ask", "done")
    _plan_holder, _plan_done = _Shown("plan", "holder"), _Shown("plan", "done")
    _hook_trust_holder, _hook_trust_done = _Shown("hooks_trust", "holder"), _Shown("hooks_trust", "done")

    @property
    def _cards(self):
        return control_of(self).cards

    def _watch_active_session(self):
        """前台换会话时，正显示的卡停靠回它自己的会话（建输入区时登记一次）。"""
        from .. import session as _session
        _session.watch_active(self._on_active_session_changed)

    # ── worker 线程的入口（agent 循环、工具、钩子调）：弹卡、停在这里等结果 ──

    def confirm_command(self, command: str, kind: str = "command", tool: str = "",
                        stdin: str = "", browser_origin: str = "",
                        browser_consequential: bool = False,
                        browser_action: str = "") -> tuple[bool, str]:
        return self._cards.confirm_command(command, kind, tool, stdin, browser_origin, browser_consequential,
                                           browser_action)

    def confirm_edit(self, path: str, diff_text: str, op: str = "edit") -> tuple[bool, str]:
        return self._cards.confirm_edit(path, diff_text, op)

    def ask_user(self, questions: list) -> dict:
        return self._cards.ask_user(questions)

    def propose_plan(self, title: str, plan: str, mode: str) -> dict:
        return self._cards.propose_plan(title, plan, mode)

    def confirm_hooks_trust(self, payload: dict):
        return self._cards.confirm_hooks_trust(payload)

    # ── 界面线程的信号槽 ──

    def _on_confirm_request(self, command, holder, done):
        self._cards.request("command", (command,), holder, done)

    def _on_edit_confirm_request(self, path, diff_text, holder, done):
        self._cards.request("edit", (path, diff_text), holder, done)

    def _on_ask_user_request(self, questions, holder, done):
        self._cards.request("ask", (questions,), holder, done)

    def _on_plan_request(self, payload, holder, done):
        self._cards.request("plan", (payload,), holder, done)

    def _on_hooks_trust_request(self, payload, holder, done):
        self._cards.request("hooks_trust", (payload,), holder, done)

    def _on_dismiss_confirm(self):
        self._cards.dismiss_decided()

    def _on_active_session_changed(self, previous, current):
        """前台换了会话（session.set_active 当场回调）。"""
        if threading.current_thread() is threading.main_thread() and alive(self):
            self._cards.switched(current)

    def _show_docked_card(self):
        """切到了一个有卡停靠着的会话，界面也画完了：弹出来。"""
        self._cards.show_docked()

    # ── 用户点了 ──

    def _resolve_command_confirm(self, allow: bool, remember: bool = False):
        self._cards.confirm("command", allow, remember)

    def _resolve_edit_confirm(self, allow: bool, remember: bool = False):
        self._cards.confirm("edit", allow, remember)

    def _resolve_ask(self, skipped: bool):
        self._cards.answer(skipped)

    def _resolve_plan(self, decision: str):
        self._cards.decide_plan(decision)

    def _resolve_hook_trust(self, decision: str):
        self._cards.decide_trust(decision)

    # ── 放掉没点过的 ──

    def _release_pending_confirm(self):
        self._cards.release("command")

    def _release_pending_edit(self):
        self._cards.release("edit")

    def _release_pending_ask(self):
        self._cards.release("ask")

    def _release_pending_plan(self):
        self._cards.release("plan")

    def _release_pending_hook_trust(self):
        self._cards.release("hooks_trust")

    def _release_docked_confirm(self, sess):
        self._cards.release_docked(sess)

    # ── 画（WindowUI 调）──

    def _open_cards(self) -> list:
        """正显示着的卡：[(种类, 请求, 结果 dict, 完成事件)]。"""
        return [(c.kind, c.args, c.holder, c.done) for c in self._cards.open.values()]

    def _show_card(self, card):
        self.web_composer.cards.show(card)
        self._sync_expand_banner()

    def _hide_card(self, card):
        cards = self.web_composer.cards
        if cards.has(card):
            cards.hide(card)
        self._sync_expand_banner()
