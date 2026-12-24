"""任务面板上点了「编辑限制 / 添加固定限制」（两版共用）：弹哪种框、存完重画、没存成说一声。"""
from ..control import pinned_limits
from . import dialogs


def edit_constraints(panel):
    from .. import session as _session_mod
    sess = _session_mod.get_active()
    if dialogs.page is not None:
        form = pinned_limits.LimitsForm(sess)
        if dialogs.page.edit_limits(form):
            panel.render_session(sess)
        warning = form.warning
    else:
        from .task_panel import EditConstraintsDialog
        dlg = EditConstraintsDialog(panel.window(), sess, on_saved=lambda: panel.render_session(sess))
        dlg.exec()
        warning = dlg.save_warning
    if warning:
        show = getattr(panel.window(), "show_message", None)
        if callable(show):
            show(warning, "error")
