"""运行中输入队列（B09b）在窗口上的入口，规则在 src/control/queue_dispatch.py；
队列面板本身见 queue_panel.py，状态机见 src/input_queue.py。

ChatUI mixin。编辑对话框留在这里。
"""
from ..control import ChatControl
from .control_host import control_of


class QueueDispatchMixin:
    def _queue_scene(self, sess):
        return ChatControl.queue_scene(control_of(self), sess)

    def _persist_queue_change(self, sess, undo=None):
        return ChatControl.persist_queue_change(control_of(self), sess, undo=undo)

    def _enqueue_input(self, sess, text, images, source="send") -> bool:
        return ChatControl.enqueue_input(control_of(self), sess, text, images, source=source)

    def _reject_input(self, source, reason):
        ChatControl.reject_input(control_of(self), source, reason)

    def _notify_remote_queued(self, index_note=""):
        ChatControl.notify_remote_queued(control_of(self), index_note=index_note)

    def _refresh_queue_panel(self):
        ChatControl.refresh_queue_panel(control_of(self))

    def _queue_pause_for_switch(self, sess):
        ChatControl.queue_pause_for_switch(control_of(self), sess)

    def _queue_hold_and_save(self, sess, item_id, reason):
        ChatControl.queue_hold_and_save(control_of(self), sess, item_id, reason)

    def _queue_dispatch_aborted(self, sess, item_id, reason):
        ChatControl.queue_dispatch_aborted(control_of(self), sess, item_id, reason)

    def _queue_process_now(self, item_id):
        ChatControl.queue_process_now(control_of(self), item_id)

    def _queue_begin_dispatch(self, sess, item_id) -> bool:
        return ChatControl.queue_begin_dispatch(control_of(self), sess, item_id)

    def _admit_queue_dispatch(self, sess, item_id):
        ChatControl.admit_queue_dispatch(control_of(self), sess, item_id)

    def _settle_finished_queue_item(self, sess):
        return ChatControl.settle_finished_queue_item(control_of(self), sess)

    def _maybe_auto_advance_queue(self, sess, *, settle_saved=True,
                                  advance_ok=True, pause_reason="", auto=True):
        ChatControl.maybe_auto_advance_queue(control_of(self), sess, settle_saved=settle_saved,
                                             advance_ok=advance_ok, pause_reason=pause_reason, auto=auto)

    # ── 队列面板动作（主线程槽） ──

    def _show_queue_edit_dialog(self, item):
        """编辑排队消息的对话框。独立成方法：测试可整只替换，不必戳控件树。
        返回新正文（strip 过）；取消返回 None。"""
        from . import dialogs
        text, ok = dialogs.get_text(self, "编辑排队消息", "消息内容", item.get("text") or "",
                                    ok_text="保存", multiline=True, rows=6)
        return text.strip() if ok else None

    def _on_queue_edit_requested(self, item_id):
        ChatControl.on_queue_edit_requested(control_of(self), item_id)

    def _begin_queue_edit(self, item_id):
        return ChatControl.begin_queue_edit(control_of(self), item_id)

    def _finish_queue_edit(self, new_text):
        ChatControl.finish_queue_edit(control_of(self), new_text)

    def _cancel_queue_edit(self, sess=None):
        ChatControl.cancel_queue_edit(control_of(self), sess)

    def _on_queue_delete_requested(self, item_id):
        ChatControl.on_queue_delete_requested(control_of(self), item_id)

    def _on_queue_process_now_requested(self, item_id):
        ChatControl.on_queue_process_now_requested(control_of(self), item_id)

    def _on_queue_retry_requested(self, item_id):
        ChatControl.on_queue_retry_requested(control_of(self), item_id)

    def _on_queue_discard_requested(self, item_id):
        ChatControl.on_queue_discard_requested(control_of(self), item_id)

    def _on_queue_resume_requested(self):
        ChatControl.on_queue_resume_requested(control_of(self))
