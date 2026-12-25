"""主题：取主题色 _t、切换深浅、默认模型换了或配置不全时说一声。

窗口（shell/app.py 的 ShellApp）的 mixin；方法里的 self 就是窗口。
"""
from .. import agent
from .theme import THEMES, save_theme_choice


class WindowThemeMixin:
    # ── 主题工具 ──
    def _t(self, key):
        """读取当前主题的 token 颜色"""
        return THEMES[self.theme][key]

    def _toggle_theme(self):
        """白天 ↔ 夜间。再重绘消息流。
        正在生成时连同本轮还没进历史的部分一起重画（以前只画历史：正在写的回复、运行中的
        工具卡整片消失，之后的输出也落不回去）。"""
        self.theme = "light" if self.theme == "dark" else "dark"
        save_theme_choice(self.theme)
        self._apply_theme()
        self._redraw_chat_live()
        self._refresh_queue_panel()
        self._render_plan_panel()   # 面板里的状态行和证据也是按旧主题取的色


    def _show_current_model_config_warning(self):
        # 默认模型没找到、换成了别的：说一声（只说一次），不然用户只会觉得「怎么不是我设的那个」
        note = getattr(agent, "default_model_note", "")
        if note and not getattr(self, "_default_model_note_shown", False):
            self._default_model_note_shown = True
            self.show_message("\n" + note + "\n", "tool_result")
            self._show_toast(note, duration=6000)
        issues = agent.get_model_config_issues()
        if not issues:
            return
        warning_key = (agent.current_model_index, tuple(issues))
        if getattr(self, "_last_config_warning_key", None) == warning_key:
            return
        self._last_config_warning_key = warning_key
        text = "\n" + "\n".join(issues) + "\n"
        self.show_message(text, "tool_result")
        self._show_toast(issues[0], duration=5000)


