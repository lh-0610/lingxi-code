"""任务面板上点了「编辑限制 / 添加固定限制」：弹框、存完重画、没存成说一声。"""
from ..control import pinned_limits
from . import dialogs


def edit_constraints(panel):
    from .. import session as _session_mod
    sess = _session_mod.get_active()
    form = pinned_limits.LimitsForm(sess)
    if dialogs.page.edit_limits(form):
        panel.render_session(sess)
    if form.warning:
        show = getattr(panel.window(), "show_message", None)
        if callable(show):
            show(form.warning, "error")
