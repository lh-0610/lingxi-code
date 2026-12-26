"""待启动请求的准入（B09a 统一退出屏障）：窗口上的入口，规则在 src/control/admission.py。

窗口（shell/app.ShellApp）的 mixin。顶栏、侧栏、时间轴等都从这里问「能不能开新一轮」。
"""
from ..control import ChatControl
from .control_host import control_of


class RunAdmissionMixin:
    # 等旧 worker 退出的节奏；「继续任务」「撤销任务切换」和顶栏的撤销按钮用同一组
    _RESUME_WAIT_MS = ChatControl.wait_ms
    _RESUME_WAIT_LIMIT = ChatControl.wait_limit

    def _worker_alive(self, sess) -> bool:
        return ChatControl.worker_alive(control_of(self), sess)

    def _pending_runs_by_session(self) -> dict:
        return control_of(self).pending_runs

    def _pending_run_for(self, sess):
        return ChatControl.pending_run_for(control_of(self), sess)

    def _gate_new_run_request(self, sess, source, text="", images=None,
                              queue_item_id=None, command=None, typed=None) -> str:
        return ChatControl.gate_new_run_request(control_of(self), sess, source, text=text,
                                                images=images, queue_item_id=queue_item_id, command=command, typed=typed)

    def _pending_wait_tick(self, req):
        ChatControl.pending_wait_tick(control_of(self), req)

    def _admit_pending_run(self, req):
        ChatControl.admit_pending_run(control_of(self), req)

    def _admit_pending_run_for(self, sess):
        ChatControl.admit_pending_run_for(control_of(self), sess)

    def _pending_invalid_reason(self, req) -> str:
        return ChatControl.pending_invalid_reason(control_of(self), req)

    def _cancel_pending_run(self, sess, message):
        ChatControl.cancel_pending_run(control_of(self), sess, message)

    def _clear_sent_input(self, req):
        ChatControl.clear_sent_input(control_of(self), req)

    def _notify_remote_unaccepted(self, message):
        ChatControl.notify_remote_unaccepted(control_of(self), message)
