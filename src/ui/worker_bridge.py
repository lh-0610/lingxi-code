"""后台线程往界面推东西的入口（消息、计划、重试、等待提示、Token 用量，都经 Signal 回主线程），
任务面板的渲染，以及撤销任务切换（等旧 worker 真正退出再撤）。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""

from ..control import ChatControl
from .control_host import control_of



class WorkerBridgeMixin:
    def show_message(self, text, tag):
        """线程安全：从 agent 线程发送信号到 UI 线程"""
        from .. import session as _session
        _sess = _session.current_session()
        active = _session.get_active()
        # 记本轮渲染事件供"切走→切回"重放（thinking_indicator 是临时计时器、不留痕，不记）；
        # 记和「发不发给界面」在同一把锁里定，重画时取 log 也在这把锁里（见 _redraw_chat_live）
        with _sess.render_lock:
            if tag != "thinking_indicator":
                _sess.render_log.append(("msg", text, tag))
            live = _session.renders_live(_sess, active)
        if not live:
            # 后台会话：不实时渲染（切回时统一 _redraw_chat + 重放 render_log）；
            # 前台但正在重画：已在 log 里，重画完一起重放
            if _sess is not active:
                _sess.needs_redraw = True
            return
        self.bridge.append_signal.emit(text, tag)

    def show_plan(self, items):
        """线程安全：从 agent 线程推送任务计划到 UI 主线程"""
        from .. import session as _session
        sess = _session.current_session()
        if sess is not _session.get_active():
            sess.needs_redraw = True
            return
        self.bridge.show_plan.emit(sess, [dict(it) for it in (items or [])])

    # ── 继续任务（B04）──
    #
    # 点击只在主线程做三件便宜的事：核对归属、等旧 worker 真正退出、预检（目录/模型/模式）。
    # 现场核对（git、文件指纹、结果未知的操作）要 IO，放进新 worker 里、在 begin_run 之前做
    # （recovery.before_run）。整个过程不跑任何项目命令；点了继续才调模型。

    def _show_text_dialog(self, title, text):
        from .dialogs import TextViewerDialog
        dlg = TextViewerDialog(self, title, text)
        dlg.exec()
        dlg.deleteLater()

    def _on_plan_update(self, sess, items):
        """信号排队期间可能切会话或更新计划；只显示当前会话的最新快照。"""
        from .. import session as _session
        if sess is not _session.get_active() or items != sess.current_plan:
            return
        # 步骤标题变了 = 收到一份新计划：收起的面板临时打开（不改偏好）
        if self._render_plan_panel(items):
            self._open_task_panel_for_new_plan(
                tuple((it or {}).get("text", "") for it in (items or [])))
        self.chat_area.on_plan(items)   # 当前步骤换了：消息流里插一个步骤分段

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

    def show_retry(self, error_msg):
        """线程安全：显示错误信息和重试按钮"""
        from .. import session as _session
        _sess = _session.current_session()
        active = _session.get_active()
        # 记进 render_log：后台会话报错时，切回去才看得到（否则报错静默消失、像没回复就停了）
        with _sess.render_lock:
            _sess.render_log.append(("msg", f"\n{error_msg}\n", "ai_msg"))
            live = _session.renders_live(_sess, active)
        if not live:
            if _sess is not active:
                _sess.needs_redraw = True
            return
        self.bridge.show_retry.emit(error_msg)

    def remove_thinking_indicator(self):
        from .. import session as _session
        _sess = _session.current_session()
        if _sess is not _session.get_active():
            _sess.needs_redraw = True
            return
        self.bridge.remove_thinking.emit()

    def update_thinking_indicator(self, text):
        """线程安全：更新等待指示器文本"""
        from .. import session as _session
        _sess = _session.current_session()
        if _sess is not _session.get_active():
            _sess.needs_redraw = True
            return
        self.bridge.update_thinking.emit(text)

    def _append_html(self, text, tag):
        if tag not in ("thinking_indicator",) and getattr(self, "_empty_state_visible", False):
            self._clear_empty_state()
        # 消息流已改 MessageView 真控件渲染 —— 直接把 tag 分发给它（镜像旧分发器协议）。
        self.chat_area.handle(text, tag)


    def show_token_usage(self, session_usage, round_usage):
        """线程安全：从 agent 线程通知 UI 更新 token 用量"""
        from .. import session as _session
        _sess = _session.current_session()
        if _sess is not _session.get_active():
            _sess.needs_redraw = True
            return
        self.bridge.token_usage.emit(session_usage, round_usage)


    def _ctx_window(self):
        """当前会话所选模型的上下文窗口大小（token）。取不到返回 0。"""
        from .. import models as _models, session as _session
        try:
            idx = _session.get_active().current_model_index
            _, mtype, model_id, _ = _models.MODEL_LIST[idx]
            return _models.context_window_for(mtype, model_id)
        except Exception:
            return 0

    def _update_token_usage(self, session_usage, round_usage):
        """UI 线程：更新底栏 Token 显示，格式「已用 {累计} · 上下文 {占用}/{窗口}·{级别}」。

        - 已用 = 本会话累计 token（input+输出的总和，session_usage['total']）——"这会话共花了多少"。
        - 上下文 = 本轮输入 token（≈ 当前上下文占用，整段发出去的历史）/ 模型窗口 + 充裕/适中/紧张。
          切会话/刚启动时拿不到本轮 input，只显示「已用」，不瞎报占用。"""
        if not hasattr(self, 'token_usage_label'):
            return
        inp = session_usage.get('input', 0)
        out = session_usage.get('output', 0)
        total = session_usage.get('total', 0) or (inp + out)
        occ = round_usage.get('input', 0)           # 当前上下文占用（仅本轮可得）
        window = self._ctx_window()

        def _fmt(n):
            if n >= 1_000_000:
                return f"{n / 1_000_000:.1f}M"
            if n >= 1000:
                return f"{n / 1000:.1f}K"
            return str(int(n))

        def _fmt_win(n):
            if n >= 1_000_000:
                return f"{n / 1_000_000:.0f}M"
            if n >= 1000:
                return f"{n / 1000:.0f}K"
            return str(int(n))

        parts = [f"Token 已用 {_fmt(total)}"]
        if occ > 0 and window > 0:
            ratio = occ / window
            level = "充裕" if ratio < 0.5 else ("适中" if ratio < 0.8 else "紧张")
            parts.append(f"上下文 {_fmt(occ)}/{_fmt_win(window)}·{level}")
        self.token_usage_label.setText("  ·  ".join(parts))
        self.token_usage_label.setToolTip(
            f"本会话累计：输入 {_fmt(inp)} · 输出 {_fmt(out)} · 总计 {_fmt(total)}"
            + (f"\n当前上下文占用：约 {_fmt(occ)} / 窗口 {_fmt_win(window)}" if occ > 0 and window > 0 else "")
        )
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
