"""定时任务在窗口上的入口，规则在 src/control/schedule_runs.py。

窗口（shell/app.ShellApp）的 mixin。
"""
from ..control import ChatControl
from .control_host import control_of


class SchedulesMixin:
    def _start_schedules(self):
        ChatControl.start_schedules(control_of(self))

    def _look_at_schedules(self):
        ChatControl.look_at_schedules(control_of(self))

    def _line_up_schedule(self, task_id) -> bool:
        return ChatControl.line_up_schedule(control_of(self), task_id)

    def _unqueue_schedule(self, task_id, why="排着队的时候关掉了"):
        ChatControl.unqueue_schedule(control_of(self), task_id, why)

    def _run_schedule_now(self, task_id) -> str:
        return ChatControl.run_schedule_now(control_of(self), task_id)

    def _next_schedule(self):
        ChatControl.next_schedule(control_of(self))

    def _schedule_finished(self, sess) -> bool:
        return ChatControl.schedule_finished(control_of(self), sess)
