"""换会话时清掉只对上一个会话有意义的渲染状态，以及重画历史的入口（规则在 src/control/replay.py）。

ChatUI mixin；方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""
from .. import state
from ..control import ChatControl, replay
from .control_host import control_of


class HistoryReplayMixin:
    def _reset_render_state(self):
        """切换/新建会话前，清掉只对当前会话有意义的渲染状态"""
        self._code_blocks.clear()
        self._msg_buffers.clear()
        # 渲染游标归位（只服务实时渲染，切会话时必须清）
        self._ai_reply_start = None
        self._thinking_start = None
        self._thinking_end = None
        self._think_block_start = None
        self._think_block_chars = 0
        self._think_block_text = ""
        self._rendered_result_run_id = ""   # 换会话 = 换消息流，结果卡要重新画
        if hasattr(self, "chat_area"):
            self.chat_area.clear()
        if hasattr(self, 'token_usage_label'):
            self.token_usage_label.setVisible(False)
        # 计划面板跟着当前会话刷新。_reset_render_state 是新建/切换/切项目三条路径的
        # 共同漏斗，且都在 set_active(新会话) 之后才调——current_plan 已是新会话的计划。
        # （hasattr 守卫：本方法可能在 build_ui 建好 plan_panel 之前被调到）
        if hasattr(self, "plan_panel"):
            # 临时打开只属于刚才那份计划：换到别的上下文就作废，回到用户记住的开关。
            # 步骤标题快照保留——下面这次渲染会按新会话的计划对齐，切回后同一份计划
            # 继续推进仍算"同一份"，不会重新弹出来。
            self._task_panel_plan_open = False
            self._render_plan_panel(getattr(state, "current_plan", None) or [])
        self._follow_session_browser_tab()
        # 放大是临时看一眼的：换对话 / 新建 / 切项目都回到停靠（对话区要看得见）
        if getattr(self, "_browser_expanded", False):
            self._set_browser_expanded(False)

    def _follow_session_browser_tab(self):
        """面板跟着当前对话：换到哪个对话，面板就显示那个对话用的网页标签（看着文件时不打断）。
        浏览器没开过就什么都不做——不为这个把浏览器模块拉起来（懒加载是硬约束）。"""
        import sys
        tb = sys.modules.get("src.tools_browser")
        if tb is None or not hasattr(self, "file_panel"):
            return
        from .. import session as _session
        self.file_panel.show_browser_tab(tb.tab_of_session(_session.get_active()))

    def _next_img_name(self) -> str:
        """历史图片资源用单调递增名，不能用 id(img)——QImage 临时对象的地址会被复用，
        导致两张不同的历史图片拿到同一资源名、渲染成同一张。"""
        self._img_seq = getattr(self, "_img_seq", 0) + 1
        return f"hist_img_{self._img_seq}"

    # ── 把历史画回来（规则在 src/control/replay.py）──

    def _is_hidden_bridge_message(self, msg):
        return replay.is_hidden_bridge_message(msg)

    _recovery_note_text = staticmethod(replay.recovery_note_text)

    def _redraw_chat_live(self, sess=None):
        ChatControl.redraw_chat_live(control_of(self), sess=sess)

    def _redraw_chat(self):
        ChatControl.redraw_chat(control_of(self))

    def _replay_history(self, history_snapshot):
        return ChatControl.replay_history(control_of(self), history_snapshot)
