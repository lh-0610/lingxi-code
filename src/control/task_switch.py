"""撤销任务切换：等旧 worker 真正退出再撤（和「继续任务」共用 resume_pending 屏障）。"""
from .. import memory
from .. import session as _session
from .. import task_state as _ts
from ..paths import logger


class TaskSwitchControl:
    def on_undo_task_switch(self):
        """用户点击【撤销任务切换】。"""
        sess = _session.get_active()
        if not sess:
            return

        last_switch = getattr(sess, "last_task_switch", None)
        if not isinstance(last_switch, dict):
            return

        # 屏障与「继续任务」共用 resume_pending：等待期间发消息、点继续都会被挡住，
        # 否则撤销还没落地，新一轮 worker 就已经在按切换后的任务干活了。
        if sess.resume_pending:
            self.show_message("上一个操作还在等待当前运行结束，请稍后再撤销。", "system")
            return
        if self.pending_run_for(sess) is not None:
            # B09a：有一条待发送的消息也在等旧 worker 退出。先处理消息再撤销，
            # 否则消息会在撤销落地后突然发出、落进刚恢复的任务里。
            self.show_message("有消息正在等待当前运行结束，请先等它发出或撤回后再撤销任务切换。",
                              "system")
            return
        sess.resume_pending = True
        if sess.is_generating:
            # 走强制停止而不是只打 stop_flag：worker 可能正停在确认卡上等用户，
            # 不放掉确认它永远不会去看 stop_flag，屏障就只能等到超时。
            self.force_stop_generation(wait=False)
            self.show_message("正在停止当前生成，结束后撤销任务切换…", "system")
        self.wait_worker_and_undo_switch(
            sess, last_switch.get("new_task_id", ""), last_switch.get("switch_version", 0))

    def wait_worker_and_undo_switch(self, sess, new_task_id, switch_version, retries=0):
        """屏障：旧 worker **真正退出**之后才撤销；超时或切走就放弃，不硬改。

        worker 还活着时撤销，它随后的写入（计划、任务、存盘）会覆盖刚恢复的任务。
        忙碌判据统一走 worker_alive（B09a）。
        """
        if sess is not _session.get_active():
            # 等待期间切到了别的会话。撤销结果、提示都属于那个看不见的会话，不在后台悄悄改。
            self.undo_switch_abort(sess, "已切换到其它会话，撤销任务切换已取消")
            return
        if self.worker_alive(sess):
            if retries >= self.wait_limit:
                self.undo_switch_abort(sess, "当前运行仍未结束，撤销任务切换没有执行，请稍后再试")
                return
            self.ui.later(self.wait_ms, lambda: self.wait_worker_and_undo_switch(
                sess, new_task_id, switch_version, retries + 1))
            return
        try:
            self.execute_undo_task_switch(sess, new_task_id, switch_version)
        finally:
            sess.resume_pending = False

    def undo_switch_abort(self, sess, message):
        sess.resume_pending = False
        self.ui.toast(message, 2500)

    def execute_undo_task_switch(self, sess, new_task_id, switch_version):
        success, msg = _ts.undo_task_switch(sess, new_task_id, switch_version)
        if success:
            outcome = memory.save_session_report(session=sess)
            save_error = outcome.error
            if save_error is not None:
                logger.error(f"撤销任务切换后保存失败（正文已写入={outcome.body_written}）: {save_error}")
            self.ui.refresh_task_panel()   # 步骤标题快照跟着对齐（撤销不改计划不算"新计划"）
            if save_error is None:
                self.show_message(msg, "system")
            elif outcome.body_written:
                # 正文已落盘、只是索引没更新：撤销结果重开也在，不能说成"尚未写入磁盘"。
                self.show_message(
                    f"{msg}\n撤销结果已保存，但会话列表索引更新失败（{str(save_error)[:120]}），"
                    "下次读取会话列表时会自动修复。", "error")
            else:
                # 内存里已经撤销，但磁盘上还是切换后的状态。不说出来的话，重开会话会
                # "莫名其妙"回到新任务，用户还以为撤销成功了。
                self.show_message(
                    f"{msg}\n但保存失败（{str(save_error)[:120]}），撤销结果尚未写入磁盘；"
                    "下次保存成功前重开会话，会回到切换后的状态。", "error")
        else:
            self.show_message(f"撤销任务切换失败：{msg}", "error")
        # 撤销被拒（版本不符、记录已失效）时横幅也要跟着刷新，不留一个点不动的按钮
        if not success:
            self.ui.refresh_task_panel()
