"""后台线程往界面推东西的入口（消息、计划、重试、等待提示、Token 用量，都经 Signal 回主线程）、
撤销任务切换的入口，规则在 src/control/push.py、task_switch.py；任务面板和底栏用量的渲染在这里。

ChatUI mixin；方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""
from ..control import ChatControl, usage_text
from .control_host import control_of


class WorkerBridgeMixin:
    # ── agent 线程调的（推不推、记不记在 src/control/push.py）──

    def show_message(self, text, tag):
        ChatControl.show_message(control_of(self), text, tag)

    def show_plan(self, items):
        ChatControl.show_plan(control_of(self), items)

    def show_retry(self, error_msg):
        ChatControl.show_retry(control_of(self), error_msg)

    def remove_thinking_indicator(self):
        ChatControl.remove_thinking_indicator(control_of(self))

    def update_thinking_indicator(self, text):
        ChatControl.update_thinking_indicator(control_of(self), text)

    def show_token_usage(self, session_usage, round_usage):
        ChatControl.show_token_usage(control_of(self), session_usage, round_usage)

    # ── 界面线程 ──

    def _show_text_dialog(self, title, text):
        from .dialogs import TextViewerDialog
        dlg = TextViewerDialog(self, title, text)
        dlg.exec()
        dlg.deleteLater()

    def _on_plan_update(self, sess, items):
        ChatControl.on_plan_update(control_of(self), sess, items)

    def _tick_plan_spinner(self):
        if hasattr(self, "plan_panel"):
            self.plan_panel._tick_plan_spinner()

    def _render_plan_rows(self, items):
        if hasattr(self, "plan_panel"):
            self.plan_panel._render_plan_rows(items)

    def _render_plan_panel(self, items=None):
        """主线程 slot：渲染任务目标与计划面板（B05 三段式：要求限制、计划、执行验证）。

        返回这份计划的步骤标题是否与上次渲染的不同（判"是不是新的一份计划"）。
        只有真正收到计划更新（_on_plan_update）才据此临时打开面板；切会话 / 换主题 /
        结果卡刷新这些重渲染只是把快照对齐，不会让用户收起的面板自己冒出来。
        """
        from .. import session as _session
        sess = _session.get_active()
        if not hasattr(self, "plan_panel"):
            return False
        if not sess:
            return False
        plan = items if items is not None else (getattr(sess, "current_plan", None) or [])
        titles = tuple((it or {}).get("text", "") for it in plan)
        changed = titles != self._plan_step_titles
        self._plan_step_titles = titles
        self.plan_panel.render_session(sess)
        self._apply_task_panel_collapse()
        return changed

    # ── 撤销任务切换（规则在 src/control/task_switch.py）──

    def _on_undo_task_switch(self):
        ChatControl.on_undo_task_switch(control_of(self))

    def _wait_worker_and_undo_switch(self, sess, new_task_id, switch_version, retries=0):
        ChatControl.wait_worker_and_undo_switch(control_of(self), sess, new_task_id, switch_version,
                                                retries=retries)

    def _undo_switch_abort(self, sess, message):
        ChatControl.undo_switch_abort(control_of(self), sess, message)

    def _execute_undo_task_switch(self, sess, new_task_id, switch_version):
        ChatControl.execute_undo_task_switch(control_of(self), sess, new_task_id, switch_version)

    def _append_html(self, text, tag):
        if tag not in ("thinking_indicator",) and getattr(self, "_empty_state_visible", False):
            self._clear_empty_state()
        # 消息流已改 MessageView 真控件渲染 —— 直接把 tag 分发给它（镜像旧分发器协议）。
        self.chat_area.handle(text, tag)

    def _ctx_window(self):
        """当前会话所选模型的上下文窗口大小（token）。取不到返回 0。"""
        from .. import session as _session
        return usage_text.context_window_of(_session.get_active())

    def _update_token_usage(self, session_usage, round_usage):
        """底栏 Token 显示。"""
        if not hasattr(self, 'token_usage_label'):
            return
        text, tip = usage_text.token_usage_text(session_usage, round_usage, self._ctx_window())
        self.token_usage_label.setText(text)
        self.token_usage_label.setToolTip(tip)
        self.token_usage_label.setVisible(True)

    def _refresh_token_label_from_session(self):
        """切会话后把底部 token 显示刷成【该会话】的累计用量（token 已会话级）。
        新会话还没用量 → 隐藏 label。"""
        if not hasattr(self, "token_usage_label"):
            return
        from .. import session as _session
        su = _session.get_active().session_token_usage
        if su.get("total", 0) > 0:
            self._update_token_usage(su, {})
        else:
            self.token_usage_label.setVisible(False)
