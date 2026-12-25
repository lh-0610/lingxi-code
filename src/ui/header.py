"""顶栏上那几个按钮做什么：撤销 / 隔离 / 角色卡 / 浏览器，换模型，换会话后顶栏跟着变。画在网页里（web_header.py）。

窗口（shell/app.py 的 ShellApp）的 mixin；方法里的 self 就是窗口。
"""
import os

from .. import agent
from ..control import ChatControl
from ..control.sessions import role_choices
from ._base import BASE_DIR
from .control_host import control_of
from .desktop import FileDialog


class HeaderMixin:
    web_header = None        # 顶栏（web_header.WebHeader），窗口建的时候装上

    def _browser_shown(self) -> bool:
        """右侧面板显示着、而且当前是网页标签（不是文件 / 后台标签）。"""
        from .file_panel import is_browser_key
        fp = getattr(self, "file_panel", None)
        return bool(fp is not None and not fp.isHidden() and is_browser_key(fp.current_path()))

    def _open_browser_from_header(self):
        """顶栏地球：浏览器开着就收起（同标签条上的「收起 ×」，标签和网页都保留），
        没开 / 面板在看别的标签就打开或切到浏览器。"""
        if self._browser_shown():
            self.file_panel.collapse()
        else:
            self.file_panel.open_last_browser()
            self._settle_file_panel()
        self._sync_browser_btn()

    def _sync_browser_btn(self):
        """地球按钮的按下态跟着面板走：模型拉起浏览器、点「收起 ×」、切标签、关标签都会变。"""
        self.web_header.refresh()

    # ── 顶栏响应式 ──

    def _refresh_header_compactness(self):
        """顶栏变窄时先收文字、留图标（按顶栏自己的宽度，control/header_view.py）。"""
        self.web_header.refresh()

    # ── 顶栏按钮交互 ──

    def _on_model_changed(self, index):
        """用户亲手切换模型（输入框底栏的模型菜单调这里）。

        原顶栏下拉框的行为逐条保留：生成中先把这一轮停掉、切当前的模型、
        标记 `model_user_choice`（「继续任务」据此不再改回记录里的模型）、
        不支持思考的模型把档位归 off，最后补一次配置缺项提示。
        切会话的同步不走这里（那条路只重画按钮），不会误标成"用户选的"。
        """
        from .. import session as _session
        sess = _session.get_active()
        if sess.is_generating:
            self._force_stop_generation()
        agent.switch_model(index)
        sess.model_user_choice = True
        # 这个模型不支持思考：档位归 off，免得之后切到支持思考的模型时带着旧档位
        _, _, _, supports_think = agent.MODEL_LIST[index]
        if not supports_think:
            agent.set_reasoning(False)
        self._refresh_model_btn()
        self._show_current_model_config_warning()

    # 撤销、隔离的规则在 src/control/undo.py

    def _on_undo_click(self):
        ChatControl.on_undo_click(control_of(self))

    def _undo_wait(self, sess, checkpoint_id, sid, attempts):
        ChatControl.undo_wait(control_of(self), sess, checkpoint_id, sid, attempts)

    def _undo_still_owned(self, sess, sid) -> bool:
        return ChatControl.undo_still_owned(control_of(self), sess, sid)

    def _undo_workspace_for(self, sess) -> str:
        return ChatControl.undo_workspace_for(control_of(self), sess)

    def _perform_undo(self, sess, checkpoint_id, root):
        ChatControl.perform_undo(control_of(self), sess, checkpoint_id, root)

    def _toggle_isolation(self):
        ChatControl.toggle_isolation(control_of(self))

    def _sync_header_from_session(self):
        """切会话后把顶栏（模型 / 模式 / 隔离）同步到当前会话的状态。

        model / mode / 思考强度都是会话级——切到哪个会话，底栏的模型按钮就显示那个
        会话自己的模型和档位。这里只重画按钮、不经过 `_on_model_changed`，
        所以不会误标成"用户亲手选的模型"，也不会触发停止/重建 llm。"""
        self._refresh_model_btn()
        self._refresh_mode_btn()       # 输入框底栏的模式按钮显示这个会话自己的模式
        # 侧栏「编码/知识库」入口跟随该会话的 session_kind（逻辑在 rag_sidebar.py）
        self._sync_rag_sidebar_from_session()
        # 知识库工作区藏掉编码专用的几个按钮，也由顶栏自己定（control/header_view.py）
        self.web_header.refresh(undo=True)

    # ── 角色卡 ──

    def _restore_role_card_ui(self):
        """角色卡换了：按钮跟着变。"""
        self.web_header.refresh()

    def _load_role_card(self, at):
        """角色菜单：roles/ 快捷切换 / 导入 / 恢复默认。at：弹在哪里。"""
        from .context_menus import add_item, make_menu
        menu, choices = make_menu(), role_choices(os.path.join(BASE_DIR, "roles"))
        roles = {add_item(menu, name, icon="id_card_lucide.svg", checked=on): path for name, path, on in choices}
        if choices:
            menu.addSeparator()
        load = add_item(menu, "导入角色卡 (.md)", icon="folder_open_lucide.svg")
        clear = add_item(menu, "恢复默认角色", icon="rotate_ccw_lucide.svg")
        if current := agent.get_current_role_name():
            menu.addSeparator()
            add_item(menu, f"当前: {current}", enabled=False)
        picked = menu.exec(at)
        if picked is load:
            path, _ = FileDialog.getOpenFileName(self, "选择角色卡文件", "", "Markdown 文件 (*.md);;文本文件 (*.txt);;所有文件 (*)")
            if path:
                self._apply_role_card(path)
        elif picked is clear:
            self._reset_role_card()
        elif picked in roles:
            self._apply_role_card(roles[picked])

    def _start_chat_for_role(self):
        ChatControl.start_chat_for_role(control_of(self))

    def _apply_role_card(self, path):
        ChatControl.apply_role_card(control_of(self), path)

    def _reset_role_card(self):
        ChatControl.reset_role_card(control_of(self))

    def _style_undo_btn(self):
        """撤销按钮配色：当前会话 + 当前实际工作区有可撤销记录时高亮，否则灰禁。"""
        self.web_header.refresh(undo=True)
