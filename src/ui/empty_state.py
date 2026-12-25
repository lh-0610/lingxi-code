"""没有消息时的欢迎页写什么：建议卡片（有项目 / 没项目两套）、没有可用模型时的引导。画在网页里。

窗口（shell/app.py 的 ShellApp）的 mixin；方法里的 self 就是窗口。
"""
from .. import agent


class EmptyStateMixin:
    def _show_empty_state(self):
        """聊天为空时显示欢迎页。首次上手一个可用模型都没有：显示「填 key」的引导，不给点了会报错的建议。"""
        self._empty_state_visible = True
        self.chat_area.clear()
        try:
            no_key = not agent.has_usable_model()
        except Exception:
            no_key = False
        self.chat_area.show_welcome(**self._welcome(no_key))

    def _clear_empty_state(self):
        if getattr(self, "_empty_state_visible", False):
            self._empty_state_visible = False
            self.chat_area.clear()

    def _welcome(self, no_key) -> dict:
        """空白页上写什么（网页版）：没有可用模型时引导去设置，否则是和项目有关 / 通用的建议。"""
        from .. import session as _session
        if no_key:
            return {"title": self._SETUP_TITLE, "lines": self._SETUP_NOTE.split("\n"), "suggestions": (), "setup": True}
        project = bool(_session.current_project())
        return {"title": self._TITLE, "lines": [self._SUBTITLE], "setup": False,
                "suggestions": self._PROJECT_SUGGESTIONS if project else self._GENERAL_SUGGESTIONS}

    _TITLE, _SUBTITLE = "今天想聊点什么？", "灵犀时刻准备为你提供帮助"
    _SETUP_TITLE, _SETUP_NOTE = "还没有可用模型", "在设置里填一个 API Key，保存就能用。\n只填你手头有的那一个就够用。"

    # 空状态的建议：(图标, 完整文字, 窄窗口时的短文字)
    _PROJECT_SUGGESTIONS = (
        ("folder_open_lucide.svg", "讲讲这个项目的结构", "项目结构"),
        ("scan-search.svg", "找出最近改动里可能的问题", "检查改动"),
        ("flask-conical.svg", "跑一遍测试，看看哪里失败", "跑测试"),
        ("file-pen.svg", "给 README 补一段安装说明", "补 README"),
    )
    _GENERAL_SUGGESTIONS = (
        ("code_lucide.svg", "解释这段代码的逻辑", "解释代码"),
        ("file_text_lucide.svg", "总结一下这篇文档", "总结文档"),
        ("clipboard-list.svg", "把一组数据做成 Excel 表格", "做表格"),
        ("wand-sparkles.svg", "帮我写一个小脚本", "写脚本"),
    )


    def _use_suggestion(self, text):
        self.entry.setPlainText(text)
        self.entry.setFocus()
        self._check_input_state()
