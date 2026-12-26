"""发送与 worker 在窗口上的入口：发送键 / 回车 / 遥控、起 worker、一轮结束、强制停止。
规则在 src/control/send.py。

窗口（shell/app.ShellApp）的 mixin。时间轴（编辑重发）、顶栏、侧栏也从这里发送和停止。
"""
from ..control import ChatControl
from .control_host import control_of


class SendMixin:
    def _force_stop_generation(self, wait: bool = False, timeout: float = 3.0):
        return ChatControl.force_stop_generation(control_of(self), wait=wait, timeout=timeout)

    def _on_send_click(self):
        ChatControl.on_send_click(control_of(self))

    def _spawn_worker_thread(self, sess, target, args=(), kwargs=None) -> bool:
        return ChatControl.spawn_worker_thread(control_of(self), sess, target, args=args, kwargs=kwargs)

    def submit_from_remote(self, text: str):
        """遥控消息注入入口（可从任意线程调用，通过 Signal 跨线程）。"""
        ChatControl.submit_from_remote(control_of(self), text)

    def _on_remote_submit(self, text: str):
        ChatControl.on_remote_submit(control_of(self), text)

    def _send_message(self):
        ChatControl.send_message(control_of(self))

    def _append_user_text(self, text):
        """显示用户消息（MessageView 用户气泡）：开头的引用画成引用块，@文件引用靛蓝加粗。"""
        self.chat_area.append_user_text(text)

    def _do_send(self, text: str, images=None, message_id=None, command=None, goal=None) -> bool:
        return ChatControl.do_send(control_of(self), text, images=images, message_id=message_id,
                                   command=command, goal=goal)

    def _run_agent(self, sess=None, resume=None):
        ChatControl.run_agent(control_of(self), sess=sess, resume=resume)

    def _run_vision_bridge_agent(self, text, images, vision_model_name, original_model_name,
                                 sess=None, message_id=None):
        ChatControl.run_vision_bridge_agent(control_of(self), text, images, vision_model_name,
                                            original_model_name, sess=sess, message_id=message_id)

    def _on_finished_sess(self, finished_sess, token=None):
        ChatControl.on_finished_sess(control_of(self), finished_sess, token=token)
