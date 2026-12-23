"""worker 线程往界面推东西的入口（消息、计划、重试、等待提示、Token 用量），都经 ui.post 回界面线程。

共同的规则：只有前台会话、而且界面没在重画它，才实时推；别的只记下来（render_log / needs_redraw），
切回去时由 replay.py 补画。
"""
from .. import session as _session


class PushControl:
    def show_message(self, text, tag):
        """线程安全：从 agent 线程往消息区推一段"""
        _sess = _session.current_session()
        active = _session.get_active()
        # 记本轮渲染事件供"切走→切回"重放（thinking_indicator 是临时计时器、不留痕，不记）；
        # 记和「发不发给界面」在同一把锁里定，重画时取 log 也在这把锁里（见 replay.redraw_chat_live）
        with _sess.render_lock:
            if tag != "thinking_indicator":
                _sess.render_log.append(("msg", text, tag))
            live = _session.renders_live(_sess, active)
        if not live:
            # 后台会话：不实时渲染（切回时统一 redraw_chat + 重放 render_log）；
            # 前台但正在重画：已在 log 里，重画完一起重放
            if _sess is not active:
                _sess.needs_redraw = True
            return
        self.ui.post("message", text, tag)

    def show_plan(self, items):
        """线程安全：从 agent 线程推送任务计划到 UI 主线程"""
        sess = _session.current_session()
        if sess is not _session.get_active():
            sess.needs_redraw = True
            return
        self.ui.post("plan", sess, [dict(it) for it in (items or [])])

    def on_plan_update(self, sess, items):
        """事件排队期间可能切会话或更新计划；只显示当前会话的最新快照。"""
        if sess is not _session.get_active() or items != sess.current_plan:
            return
        # 步骤标题变了 = 收到一份新计划：收起的面板临时打开（不改偏好）
        if self.ui.render_plan(items):
            self.ui.open_task_panel(
                tuple((it or {}).get("text", "") for it in (items or [])))
        self.ui.messages.plan_step(items)   # 当前步骤换了：消息流里插一个步骤分段

    def show_retry(self, error_msg):
        """线程安全：显示错误信息和重试按钮"""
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
        self.ui.post("retry", error_msg)

    def remove_thinking_indicator(self):
        _sess = _session.current_session()
        if _sess is not _session.get_active():
            _sess.needs_redraw = True
            return
        self.ui.post("thinking_removed")

    def update_thinking_indicator(self, text):
        """线程安全：更新等待指示器文本"""
        _sess = _session.current_session()
        if _sess is not _session.get_active():
            _sess.needs_redraw = True
            return
        self.ui.post("thinking", text)

    def show_token_usage(self, session_usage, round_usage):
        """线程安全：从 agent 线程通知 UI 更新 token 用量"""
        _sess = _session.current_session()
        if _sess is not _session.get_active():
            _sess.needs_redraw = True
            return
        self.ui.post("token_usage", session_usage, round_usage)
