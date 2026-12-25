"""运行结果卡（B06）与「继续任务」（B04）在窗口上的入口，规则在 src/control/results.py。

窗口（shell/app.ShellApp）的 mixin。画卡、对话框在 control_host.WindowUI。
"""
from ..control import ChatControl, results
from .control_host import control_of


class RunResultMixin:
    _RESULT_DIFF_TAB_LIMIT = ChatControl.RESULT_DIFF_TAB_LIMIT

    _result_belongs_here = staticmethod(results.result_belongs_here)
    _unique_changed_files = staticmethod(results.unique_changed_files)
    _resume_ownership_problem = staticmethod(results.resume_ownership_problem)

    def deliver_run_result(self, sess, run_id, snapshot):
        ChatControl.deliver_run_result(control_of(self), sess, run_id, snapshot)

    def _on_run_result(self, sess, run_id, snapshot):
        ChatControl.on_run_result(control_of(self), sess, run_id, snapshot)

    def _render_result_card(self, snapshot):
        ChatControl.render_result_card(control_of(self), snapshot)

    def _redraw_result_card(self):
        ChatControl.redraw_result_card(control_of(self))

    def _on_result_view_diff(self, view):
        ChatControl.on_result_view_diff(control_of(self), view)

    def _on_result_view_output(self, view):
        ChatControl.on_result_view_output(control_of(self), view)

    def _on_result_continue(self, view, card=None, accept_current_model=False):
        ChatControl.on_result_continue(control_of(self), view, card=card,
                                       accept_current_model=accept_current_model)

    def _resume_wait(self, sess, view, card, accept, attempts):
        ChatControl.resume_wait(control_of(self), sess, view, card, accept, attempts)

    def _resume_cards_by_session(self):
        return control_of(self).resume_cards

    def _resume_abort(self, sess, card, message=""):
        ChatControl.resume_abort(control_of(self), sess, card, message=message)

    def _start_resume(self, sess, view, card, accept):
        ChatControl.start_resume(control_of(self), sess, view, card, accept)

    def _settle_resume_card(self, sess):
        ChatControl.settle_resume_card(control_of(self), sess)

    def _show_resume_blocked(self, sess, view, card, pre):
        ChatControl.show_resume_blocked(control_of(self), sess, view, card, pre)

    def _resume_relocate_project(self, sess, view, card, old_path):
        ChatControl.resume_relocate_project(control_of(self), sess, view, card, old_path)

    def _relocate_session_project(self, sess, picked, *, confirm):
        return results.relocate_session_project(sess, picked, confirm=confirm)
