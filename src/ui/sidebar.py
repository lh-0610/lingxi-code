"""侧栏：会话列表、搜索、会话和项目的菜单。画在网页里（web_sidebar.py）。

列什么、每行什么标记在 control/sidebar_view.py；换会话、换项目、删除、搜索的先后规则在 control/sessions.py，窗口上的方法名各剩一行。
窗口（shell/app.py 的 ShellApp）的 mixin；方法里的 self 就是窗口。
"""
from .. import agent  # noqa: F401 - 测试在这里换掉列会话的函数
from ..control import ChatControl, sidebar_view
from ..control.sidebar_view import relative_time as _relative_time  # noqa: F401 - 旧入口
from ..loop import Timer
from . import dialogs
from .control_host import control_of


class _Side:
    """窗口上的旧名字（`_collapsed_projects` 这类）：读写的就是控制逻辑里那份侧栏状态。"""

    def __init__(self, field):
        self._field = field

    def __get__(self, window, owner=None):
        return self if window is None else getattr(control_of(window).sidebar, self._field)

    def __set__(self, window, value):
        setattr(control_of(window).sidebar, self._field, value)


class SidebarMixin:
    # RAG「知识库对话」分组的折叠键：它和编码「历史会话」都以 project_path=None 渲染，
    # 但折叠状态必须独立（含 \x00，绝不与任何真实项目路径相撞）。
    _RAG_FOLD_KEY = sidebar_view.RAG_FOLD_KEY

    _collapsed_projects = _Side("collapsed")
    _collapsed_init_done = _Side("collapsed_init")
    _group_visible_counts = _Side("visible")
    _gen_started = _Side("gen_started")
    _sidebar_search_query = _Side("query")
    _sidebar_search_results = _Side("results")
    _sidebar_search_pending = _Side("pending")

    web_sidebar = None       # 侧栏（web_sidebar.WebSidebar），窗口建的时候装上

    # ── 构造 ──

    def _start_web_sidebar(self):
        from .web_sidebar import WebSidebar
        self.chat_area.side_place = self.sidebar
        self.web_sidebar = WebSidebar(self.chat_area, self)
        self._start_sidebar_timers(lambda: self.web_sidebar.search_text)
        self._apply_rag_mode_to_ui(False)
        self._refresh_bg_badge()

    def _start_sidebar_timers(self, search_text):
        # 搜索框停手 250ms 才搜（回车立即搜）
        self._sidebar_search_timer = Timer(self, singleShot=True, interval=250)
        self._sidebar_search_timer.timeout.connect(lambda: self._start_sidebar_search(search_text()))
        # 后台任务运行中数量：读后台注册表（加锁拷快照，很便宜），变了才改徽章
        self._bg_badge_timer = Timer(self, interval=2000)
        self._bg_badge_timer.timeout.connect(self._refresh_bg_badge)
        self._bg_badge_timer.start()

    def _refresh_bg_badge(self):
        running, tip = sidebar_view.running_commands()
        self.web_sidebar.set_running(running, tip)

    # ── 会话列表 ──

    def _refresh_session_list(self):
        """重新列一遍会话。列什么（分组、排序、折叠、露出几条、每行的标记、搜索结果）在
        control/sidebar_view.py 算好，这里只画。"""
        self.web_sidebar.refresh_sessions()

    def _load_more_group(self, fold_key):
        """展开某分组接下来的几条（limits.SIDEBAR_GROUP_VISIBLE_STEP）。只是界面状态，普通刷新不重置。"""
        control_of(self).sidebar.show_more(fold_key)
        self._refresh_session_list()

    def _toggle_project_fold(self, project_path):
        """收起/展开某项目下的历史会话(内存级状态,重新渲染列表)。"""
        control_of(self).sidebar.toggle(project_path)
        self._refresh_session_list()

    def _project_header_menu(self, project_path):
        """项目标题的「⋯」和右键共用的菜单：移除项目（仅注册项目可移除，别的返回 None）。"""
        from .. import projects as _projects
        if project_path not in [p["path"] for p in _projects.list_projects()]:
            return None
        from .context_menus import add_item, make_menu
        menu = make_menu()
        self._add_folders_item(menu, project_path)
        menu.addSeparator()
        add_item(menu, "从列表移除此项目", lambda: self._remove_listed_project(project_path), icon="trash_lucide.svg", danger=True,
                 )
        return menu

    # ── 会话重命名 ──

    def _session_row_menu(self, session_id, title, generating=False):
        """会话「⋯」和右键共用的菜单：重命名 / 导出 / 删除会话。生成中的会话删除置灰——
        要删先停（和早先「生成中不给 ×」同一条规则）。单独成函数，测试能直接拿到菜单项。"""
        from .context_menus import add_item, make_menu
        menu = make_menu()
        add_item(menu, "重命名", lambda: self._rename_session_dialog(session_id, title), icon="square-pen.svg")
        add_item(menu, "导出…", lambda: self._export_session_dialog(session_id, title), icon="arrow-down-to-line.svg", tip="存成网页或 Markdown")
        menu.addSeparator()
        add_item(menu, "删除会话", lambda: self._confirm_delete_session(session_id, title), enabled=not generating,
                 icon="trash_lucide.svg", danger=True, tip="正在生成，先停止再删" if generating else "")
        if generating:
            menu.setToolTipsVisible(True)
        return menu


    def _rename_session_dialog(self, session_id, old_title):
        ChatControl.rename_session_dialog(control_of(self), session_id, old_title)

    def _export_session_dialog(self, session_id, title):
        ChatControl.export_session_dialog(control_of(self), session_id, title)

    # ── 跨会话搜索（规则在 src/control/sessions.py）──

    def _start_sidebar_search(self, text):
        ChatControl.start_sidebar_search(control_of(self), text)

    def _on_session_search_done(self, text, results):
        ChatControl.on_session_search_done(control_of(self), text, results)

    def _clear_sidebar_search(self):
        ChatControl.clear_sidebar_search(control_of(self))

    def _clear_search_box(self):
        """清空搜索框里的字，不触发搜索。"""
        self._sidebar_search_timer.stop()
        self.web_sidebar.clear_search()

    # ── 换会话、开新的、停、删（先后规则在 src/control/sessions.py）──

    def _stop_session_generation(self, sess, wait: bool = False, timeout: float = 3.0):
        return ChatControl.stop_session_generation(control_of(self), sess, wait=wait, timeout=timeout)

    def _confirm_delete_session(self, session_id, title):
        ChatControl.confirm_delete_session(control_of(self), session_id, title)

    def _delete_session(self, session_id):
        ChatControl.delete_session(control_of(self), session_id)

    def _load_session(self, session_id):
        ChatControl.load_session(control_of(self), session_id)

    def _switch_to_session(self, target, session_id):
        ChatControl.switch_to_session(control_of(self), target, session_id)

    def _get_session_project(self, session_id):
        return ChatControl.get_session_project(control_of(self), session_id)

    def _new_chat(self):
        ChatControl.new_chat(control_of(self))

    # ── 项目切换器 ──

    def _show_project_menu(self):
        # 知识库工作区禁用项目切换：切项目属于编码工作区，混着切会产生
        # session_kind="code" 却仍是 RAG 提示词的混合会话。先切回编码再切项目。
        from .. import projects as _projects
        from .. import session as _session
        if getattr(_session.get_active(), "session_kind", "code") == "rag":
            self._show_toast("知识库模式下不切换项目——请先在左侧切回「编码」工作区")
            return
        from .context_menus import add_item, make_menu
        menu, current, listed = make_menu(), _projects.get_current(), _projects.list_projects()
        add_item(menu, "无项目（全局）", lambda: self._switch_project(None), icon="circle_lucide.svg", checked=current is None)      # 永远在最上
        if listed:
            menu.addSeparator()
        for p in listed:
            add_item(menu, p["name"], lambda path=p["path"]: self._switch_project(path), icon="folder_lucide.svg", checked=current == p["path"], tip=p["path"])
        menu.addSeparator()
        add_item(menu, "添加项目...", self._add_project, icon="plus_lucide.svg")
        if current is not None:
            self._add_folders_item(menu, current)
            add_item(menu, "从列表移除当前项目", self._remove_current_project, icon="trash_lucide.svg")
        menu.exec(self._project_menu_spot())

    def _add_folders_item(self, menu, project):
        """「附加目录…」：除了自己的文件夹，还有哪几个也算这个项目的。没登记在列表里的项目没地方存，不给。"""
        from .. import projects as _projects
        from .context_menus import add_item
        found = next((p for p in _projects.list_projects() if p["path"] == project), None)
        if found is None:
            return
        n = len(_projects.extra_dirs(project))
        add_item(menu, f"附加目录（{n}）..." if n else "附加目录...", lambda: self.web_popups.settings.edit_folders(project, found["name"]), icon="folder_plus_lucide.svg",
                 tip="前端、后端分在两个文件夹时，把另一个也加进来")

    def _add_extra_folder(self, project, path) -> str:
        return ChatControl.add_extra_folder(control_of(self), project, path)

    def _drop_extra_folder(self, project, path) -> bool:
        return ChatControl.drop_extra_folder(control_of(self), project, path)

    def _switch_project(self, path):
        ChatControl.switch_project(control_of(self), path)

    def _add_project(self):
        ChatControl.add_project(control_of(self))

    def _remove_current_project(self):
        ChatControl.remove_current_project(control_of(self))

    def _remove_listed_project(self, path):
        ChatControl.remove_listed_project(control_of(self), path)

    def _confirm_remove_project(self, name, path):
        """移除项目前确认：默认「取消」（Enter 等于取消），和原来原生确认框的默认「否」一致。"""
        return dialogs.question(
            self, "移除项目？", f"从列表移除项目「{name}」？",
            dialogs.Yes | dialogs.No, dialogs.No,
            labels={dialogs.Yes: "移除", dialogs.No: "取消"}, tone="warning", glyph="folder",
            detail=path, detail_label="项目目录",
            footnote="不会删除磁盘上的项目文件；该项目下的历史会话会一并归到「无项目（全局）」。",
        ) == dialogs.Yes
