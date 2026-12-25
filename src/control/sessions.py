"""换会话、换项目、换工作区：先存哪个、先停什么、什么时候设成前台、画面按什么顺序重来。

入口有好几个（点侧栏、新对话、换项目、编码 / 知识库、换角色、删会话、分叉），共同的规矩：
- 离开的会话照常在后台跑，绝不清它的历史——那会和正在跑的 worker 抢同一个 list；
- 离开的会话挂着的「等旧 worker 退出再发」取消、排队消息暂停（条目都留着），不会发到别处去；
- 先设成前台再画：系统提示词、项目、模式都按前台会话取。
"""
import os
import threading

from langchain_core.messages import SystemMessage

from .. import agent, paths, state
from .. import projects as _projects
from .. import session as _session
from ..paths import logger
from ..prefs import inherited_permission_mode

LEFT = "已切换到其它会话，待发送的消息已取消（输入保留在输入框）"


class SessionControl:
    # ══════════════════════════════════════
    # 点一个会话
    # ══════════════════════════════════════

    def load_session(self, session_id):
        _prev = _session.get_active()       # 切换前的会话，新建会话继承它的 model/mode
        # B09b：切走前把旧会话的队列暂停（保留条目；尚未接纳的派发等待由
        # 下面的 cancel_pending_run 取消）。在保存前改，本次 save 顺带落盘。
        # 点的就是当前会话时没有切走，队列照常自动往下发
        if session_id != _prev.current_session_id:
            self.queue_pause_for_switch(_prev)
        # 存当前 active（不打断正在后台跑的会话；save 内部会把它 re-key 进注册表）
        agent.save_session()
        # 命中注册表 → 该会话已在内存（可能正在后台跑），直接切 active，绝不重读盘覆盖它。
        target = _session.get(session_id)
        # 但要校验它【确实仍是这个会话】：reset_history（切角色卡 / 恢复默认）会把某个 Session
        # 对象"回收"成空白新对话（current_session_id 置 None、历史清空），却仍以旧 id 留在注册表。
        # 若不校验，点击侧栏该会话会命中这个被清空的陈旧对象、显示空白且不重读盘（本会话"加载
        # 不出来"，直到新对话把它挤掉才恢复）。id 不匹配即视为未命中、重新读盘。
        if target is not None and getattr(target, "current_session_id", None) != session_id:
            target = None
        if target is None:
            # 未打开：新建 Session 读盘填充并注册（key = session_id）
            target = _session.Session()
            # 历史会话不持久化 model → 继承当前会话的 model/mode 作起点（之后随该会话独立）
            target.current_model_index = _prev.current_model_index
            target.agent_mode = _prev.agent_mode
            target.reasoning_effort = _prev.reasoning_effort
            target.rag_mode = _prev.rag_mode
            if not agent.load_session(session_id, session=target):
                return
            _session.register(target)
        if _prev is not target:
            # B09a：离开当前会话，挂待启动请求的消息不跟着走（也不发给新会话）——
            # 明确取消，输入保留在输入框。
            self.cancel_pending_run(_prev, LEFT)
        # 先挂上「正在重画」：设成前台之后、重画完之前 worker 到的事件只记 log，重画完一起重放
        # （redraw_chat_live 收尾时关掉；中途出异常也由下面的 finally 关掉，不会一直不实时显示）
        with target.render_lock:
            target.replay_pending = True
        try:
            self.switch_to_session(target, session_id)
        finally:
            with target.render_lock:
                target.replay_pending = False

    def switch_to_session(self, target, session_id):
        _session.set_active(target)
        target.needs_redraw = False         # 切过去查看了 → 清"完成未读"标记（侧栏绿点消失）
        self.ui.sync_header()               # 顶栏、底栏同步到该会话
        self.ui.refresh_usage()             # 底部 token 刷成该会话的累计用量

        # 分类感知：rag 会话与代码项目彻底解耦——不激活/不修改全局编码项目，只校验知识库
        # 锚点；code 会话保持原有"跟随切项目"行为。
        if getattr(target, "session_kind", "code") == "rag":
            # rag 不能用 Claude Code（CLI 无 search_knowledge）。历史会话不持久化 model、
            # 会继承切换前会话的 model——若继承到 CC，换成兼容 API 模型并刷新下拉。
            ci = self.compatible_model_index(target.current_model_index)
            if ci != target.current_model_index:
                target.current_model_index = ci
                self.ui.sync_header()
            self.check_rag_session_anchor(target)
        else:
            session_project = self.get_session_project(session_id)
            if session_project != _projects.get_current():
                if not _projects.set_current(session_project):
                    logger.warning(
                        f"切会话时项目切换未能持久化（重启后可能不一致）: {session_project}")
                state.current_project = session_project
                # 不动 shell_cwd：它是会话自己的（cd 到哪儿了），清掉的话切走再切回来，
                # 同一条命令就换了目录执行，模型还不知道
        # 系统提示词按【目标会话】的 kind 重建（此刻 state.rag_mode 已随 active）
        _refresh_system_prompt(state.chat_history)

        # 重绘目标会话（state.chat_history 已代理到新 active=target）；正在后台跑的连同本轮
        # "还没固化到 chat_history"的渲染一起重放（render_log：当前流式 / 工具显示部分）。
        # redraw_chat 画的是已固化的历史，render_log 是其后的当前部分，两者不重叠（每次
        # append chat_history 都会同步清空 render_log）。
        self.ui.reset_view()
        self.redraw_chat_live(target)
        self.ui.messages.scroll_to_bottom()
        self.ui.refresh_sessions()
        # 始终刷新指示条（项目可能没变，但会话的隔离状态可能不同）
        self.ui.refresh_project()
        # 同步前台按钮态：目标会话正在后台跑 → 停止态；否则按输入框恢复（之后 worker 的
        # 后续输出会因为该会话已是 active 而实时渲染、接续上面重放的内容）
        if target.is_generating:
            self.ui.set_send_button("stop")
        else:
            self._idle_send_button()

        self.refresh_queue_panel()          # B09b：队列面板切到新会话的队列
        # 该会话停靠着的确认（后台跑时积压的，或上次离开时没点完的）→ 现在切过来了，弹出来让用户处理
        self.cards.show_docked()

    def get_session_project(self, session_id):
        """从 index 取指定 session 的 project 字段（不在 index 中返回 None）。"""
        for s in agent.list_sessions("__all__"):
            if s["id"] == session_id:
                return s.get("project")
        return None

    # ══════════════════════════════════════
    # 开一个新的
    # ══════════════════════════════════════

    def new_chat(self):
        """新建对话，类型 = 当前工作区（编码/知识库）。存旧会话、建新会话、切过去。"""
        _prev = _session.get_active()
        agent.save_session()
        self.remember_ws_active(_prev)
        kind = getattr(_prev, "session_kind", "code")   # 新会话沿用当前工作区
        self.activate_session(self.create_session_for_kind(kind))

    def create_session_for_kind(self, kind: str):
        """按工作区类型建一个新 Session（不激活）。继承 model/mode/思考；
        rag 会话 project=None、锚当前知识库目录、避开 Claude Code 模型。"""
        from ..roles import get_system_prompt
        _prev = _session.get_active()
        s = _session.Session()
        s.session_kind = kind
        s.current_model_index = _prev.current_model_index
        s.agent_mode = _prev.agent_mode
        s.permission_mode = inherited_permission_mode(_prev)
        s.reasoning_effort = _prev.reasoning_effort
        if kind == "rag":
            s.rag_mode = True
            s.project = None                       # 与代码项目彻底解耦，不继承
            s.rag_kb_dir = self.normalized_kb_dir()
            s.current_model_index = self.compatible_model_index(_prev.current_model_index)
        else:
            s.rag_mode = False
            # code：project 保持 _UNSET，首次 save 时锚定为当时全局项目（现有语义）
        _session.register(s)
        # 系统提示词按目标会话的 rag_mode 生成：只在取的这一下把本线程绑到它身上。不能设成前台——
        # 那样 activate_session 看不出是从哪个会话离开的，旧会话等着发的、排着队的都没人管
        previous = _session.get_bound()
        _session.bind_thread(s)
        try:
            s.chat_history.append(SystemMessage(content=get_system_prompt()))
        finally:
            _session.restore_bound(previous)
        return s

    def activate_session(self, sess):
        """把一个内存 Session 设为前台并同步全部 UI（新建 / 未存盘会话走这条；
        已存盘历史会话走 load_session 的完整重绘路径）。"""
        _prev = _session.get_active()
        if _prev is not None and _prev is not sess:
            # B09a：离开当前会话，挂待启动请求的消息明确取消（输入保留在输入框）
            self.cancel_pending_run(_prev, LEFT)
            # B09b：旧会话的队列同样暂停（条目保留，切回后明确恢复）
            self.queue_pause_for_switch(_prev)
        _session.set_active(sess)
        sess.needs_redraw = False
        self.ui.messages.clear()
        self.ui.reset_view()
        # 系统提示词随目标会话（此刻 state.rag_mode == sess.rag_mode）
        try:
            _refresh_system_prompt(sess.chat_history)
        except Exception:
            pass
        if len(sess.chat_history) > 1:
            self.redraw_chat_live(sess)      # 正在生成的连同本轮还没进历史的部分一起画
            self.ui.messages.scroll_to_bottom()
        else:
            self.ui.messages.show_empty_state()
        self.ui.refresh_sessions()
        self.refresh_queue_panel()      # B09b：队列面板切到新会话的队列
        self.ui.sync_header()
        self.ui.refresh_project()
        self.ui.refresh_usage()
        self._idle_send_button()

    # ══════════════════════════════════════
    # 编码 / 知识库 两个工作区
    # ══════════════════════════════════════
    # 切换的是"另一个会话"，不改任何现有会话的 session_kind。

    def set_ui_mode(self, mode):
        """段控点击 → 切换工作区。mode: code / kb。"""
        kind = "rag" if mode == "kb" else "code"
        active = _session.get_active()
        # 当前活动会话正在生成时禁止切工作区，恢复段控选中态到当前工作区
        if active.is_generating:
            self.ui.toast("生成中不能切换编码/知识库工作区，请先停止")
            self.ui.sync_workspace()
            return
        if getattr(active, "session_kind", "code") == kind:
            self.ui.sync_workspace()        # 已在该工作区，纠正误点的选中态
            return
        self.switch_workspace(kind)

    def switch_workspace(self, kind: str):
        """切到目标工作区：保存并记住当前会话 → 恢复该工作区最近会话（无则建新空会话）。"""
        active = _session.get_active()
        self.clear_sidebar_search()                # 切工作区清掉跨会话搜索（kind 变了，旧结果失效）
        agent.save_session()                       # 保存当前会话活动状态
        self.remember_ws_active(active)            # 记住它作为其工作区的最近会话
        sid, sess = self.recent_of_kind(kind)
        if sess is not None:
            self.activate_session(sess)            # 内存里的会话（可能未存盘的空会话）
        elif sid is not None:
            self.load_session(sid)                 # 已存盘 → 走完整加载路径（含重绘）
        else:
            self.activate_session(self.create_session_for_kind(kind))
        self.ui.toast("知识库工作区" if kind == "rag" else "编码工作区")

    def remember_ws_active(self, sess):
        if sess is not None and getattr(sess, "key", None):
            self.last_ws_key[getattr(sess, "session_kind", "code")] = sess.key

    def recent_of_kind(self, kind: str):
        """返回 (已存盘会话 id | None, 内存 Session | None)：该工作区最近会话。
        优先记住的最近活动会话（可能是未存盘空会话）→ 否则 index 里该 kind 最近更新的一条。"""
        key = self.last_ws_key.get(kind)
        if key:
            s = _session.get(key)
            if s is not None and getattr(s, "session_kind", "code") == kind:
                sid = getattr(s, "current_session_id", None)
                # 已存盘（含后台生成中）→ 走 load_session 完整路径（重绘/render_log/确认卡）；
                # 未存盘的空会话没有 id，只能直接激活内存对象。
                return (sid, None) if sid else (None, s)
        entries = agent.list_sessions("__all__", kind=kind)
        if entries:
            entries.sort(key=lambda e: e.get("updated", ""), reverse=True)
            return entries[0]["id"], None
        return None, None

    def normalized_kb_dir(self) -> str:
        from ..rag import current_kb_dir
        return current_kb_dir()

    def compatible_model_index(self, idx: int) -> int:
        """知识库会话不能用 Claude Code（CLI 无 search_knowledge）。继承到它时换成
        第一个非 CLI 模型；没有兼容模型则原样返回（agent 层仍有硬拦截 + UI 会提示）。"""
        ml = agent.MODEL_LIST
        if 0 <= idx < len(ml) and ml[idx][1] != "claude-code":
            return idx
        for i, m in enumerate(ml):
            if m[1] != "claude-code":
                return i
        return idx

    def check_rag_session_anchor(self, sess):
        """加载 rag 历史会话时校验它的知识库锚点：与当前配置目录不同时明确提示，
        绝不静默改全局目录、也不静默用别的库回答历史会话。刷新卡片状态。"""
        self.ui.refresh_kb()
        anchor = getattr(sess, "rag_kb_dir", "") or ""
        if not anchor:
            return
        if anchor != self.normalized_kb_dir():
            self.ui.toast("该对话原本使用的知识库与当前配置不同，请切换目录或新建知识库对话")

    # ══════════════════════════════════════
    # 项目
    # ══════════════════════════════════════

    def switch_project(self, path):
        from ..roles import get_system_prompt

        # B09b：切项目 = 切会话，旧会话的队列暂停（条目保留，切回后明确恢复）
        self.queue_pause_for_switch(_session.get_active())
        # 1. 先存当前会话（用它自己锚定的 project；set_current 不会影响它的 tag）
        agent.save_session()

        # 2. 切换项目（全局当前项目 + tools 项目根）。持久化失败时提醒用户：内存里仍切
        #    过去（不打断操作），但重启可能回到旧项目，让用户知情而非静默不一致。
        if not _projects.set_current(path):
            self.ui.warn("项目切换",
                         "项目切换未能保存（磁盘 / 权限问题）。本次仍会切换，但重启后可能恢复为原项目。")
        state.current_project = path
        # 切到的项目自动展开（点项目名 = 切换并展开;折叠靠左侧 ▸ 箭头）
        self.sidebar.collapsed.discard(path)

        # 3. 新建空会话切过去（它的 project 首次 save 时锚定为新项目）。旧会话留注册表，
        #    若正在后台跑则继续——不强制停止、也不清空它的 chat_history
        #    （那会和正在跑的 worker 抢同一个 list，正是"无项目对话被归到新项目"的来源）。
        _prev = _session.get_active()  # 继承当前会话的 model/mode（切项目不改这些）
        # B09a：切项目 = 切到新会话，旧会话挂着的待启动请求明确取消（输入保留在输入框），
        # 绝不在后台把消息发进旧项目的会话。
        self.cancel_pending_run(_prev, "已切换项目，待发送的消息已取消（输入保留在输入框）")
        new_sess = _session.Session()  # 默认 session_kind="code"
        new_sess.current_model_index = _prev.current_model_index
        new_sess.agent_mode = _prev.agent_mode
        new_sess.permission_mode = inherited_permission_mode(_prev)
        new_sess.reasoning_effort = _prev.reasoning_effort
        new_sess.rag_mode = False      # 切项目 = 编码工作区，绝不继承 rag_mode（防混合会话）
        _session.register(new_sess)
        _session.set_active(new_sess)  # 先激活，get_system_prompt 才按新会话（code + 新项目）生成
        new_sess.chat_history.append(SystemMessage(content=get_system_prompt()))

        # 4. UI
        self.ui.messages.clear()
        self.ui.reset_view()
        self.ui.refresh_sessions()
        self.ui.refresh_project()
        self.ui.messages.show_empty_state()
        self._idle_send_button()
        self.ui.sync_header()
        self.ui.refresh_usage()

    def add_project(self):
        path = self.ui.pick_directory("选择项目根目录")
        if not path:
            return
        if _projects.add_project(path):
            # 添加完成后自动切过去
            self.switch_project(os.path.normpath(path).replace("\\", "/"))
        else:
            self.ui.warn("添加失败", "该项目已存在或路径无效。", path, "选择的目录")

    def add_extra_folder(self, project, path) -> str:
        """给项目加一个附加目录（用户在弹窗里选的）。返回没加成的原因，加上了是空串。"""
        why = _projects.add_extra_dir(project, path)
        if not why:
            self.ui.refresh_project()
        return why

    def drop_extra_folder(self, project, path) -> bool:
        done = _projects.remove_extra_dir(project, path)
        if done:
            self.ui.refresh_project()
        return done

    def remove_current_project(self):
        current = _projects.get_current()
        if current and self._remove_project(_projects.get_current_name(), current):
            self.switch_project(None)

    def remove_listed_project(self, path):
        """侧栏项目标题的菜单：移除的不一定是当前项目。"""
        name = (_projects.get_current_name() if _projects.get_current() == path
                else os.path.basename(path))
        if not self._remove_project(name, path):
            return
        # 如果删除的是当前激活项目，切到无项目
        if _projects.get_current() is None:
            self.switch_project(None)
        else:
            self.ui.refresh_sessions()

    def _remove_project(self, name, path) -> bool:
        """问过用户再移除。先从注册表移除项目；【成功后】再把它名下会话归到"无项目"。顺序反过来的话，
        移除存盘失败时会出现"会话已归无项目、项目却还在列表"的不一致。"""
        if not self.ui.confirm_remove_project(name, path):
            return False
        if not _projects.remove_project(path):
            self.ui.warn("移除项目", "移除未能保存（磁盘 / 权限问题），项目保持不变，请稍后重试。")
            return False
        try:
            agent.move_sessions_to_no_project(path)
        except Exception:
            self.ui.warn("移除项目",
                         "项目已移除；个别会话的归类文件未能即时写入，已在内存中修正，下次保存会自动写正。")
        return True

    # ══════════════════════════════════════
    # 停、删、改名
    # ══════════════════════════════════════

    def stop_session_generation(self, sess, wait: bool = False, timeout: float = 3.0):
        """停一条（可能是后台）会话的 worker。

        忙碌判据是 worker 线程本身而非 is_generating 标志（B09a）：非阻塞停止会
        立刻把标志清 False，线程却还在收尾——此时删正文，收尾的 save_session 会把
        已删会话原样存回来。wait=True 时 join 到线程真正退出为止。
        """
        if sess is None or not self.worker_alive(sess):
            return True
        thread = getattr(sess, "thread", None) or getattr(sess, "last_worker", None)
        sess.stop_flag = True
        self.cards.release_docked(sess)
        if wait and thread and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():
                return False
        sess.is_generating = False
        if sess.thread is thread:
            sess.thread = None
        return True

    def confirm_delete_session(self, session_id, title):
        """菜单里的「删除会话」：先确认（删了找不回来：聊天记录、截图、文件撤销记录一起删）。"""
        if self.ui.confirm_delete_session((title or "").strip() or "新对话"):
            self.delete_session(session_id)

    def delete_session(self, session_id):
        _sess = _session.get(session_id)
        if _sess is None and _session.get_active().current_session_id == session_id:
            _sess = _session.get_active()
        if _sess is not None:
            # B09a：会话要没了，挂着的待启动请求一并取消（不发给别的会话）
            self.cancel_pending_run(_sess, "会话已删除，待发送的消息已取消")
        if _sess is not None and self.worker_alive(_sess):
            # 忙碌判据是线程而非 is_generating：非阻塞停止已清掉标志、旧线程还在收尾，
            # 现在删正文，收尾的 save_session 会把已删会话连正文带索引原样存回来。
            # 必须等到线程真正退出再删；等不到（卡在长工具里）就明说放弃。
            if agent.current_session_id == session_id:
                stopped = self.force_stop_generation(wait=True)
            else:
                stopped = self.stop_session_generation(_sess, wait=True)
            if not stopped:
                self.ui.toast("会话仍在结束中，删除未执行，请稍后再试", 3000)
                return
        # 会话结束时的钩子（SessionEnd）：后台跑，不挡删除
        if _sess is not None:
            try:
                from .. import hooks as _hooks
                _hooks.session_end(_sess, "delete")
            except Exception:
                pass
        # 删除会话前回收其 worktree
        try:
            from ..worktree import finish
            if _sess and getattr(_sess, "worktree", None):
                finish(_sess, apply_changes=False)
        except Exception:
            pass
        agent.delete_session(session_id)
        if _sess is not None:
            # 这个对象不再落盘：排队中的收尾信号、队列改动还可能存它一次，会把刚删的会话写回来
            _sess.ephemeral = True
        if agent.current_session_id == session_id:
            # 删的是正在看的这个：换一个全新的 Session，不把旧对象清一清接着用。早先只清了历史和 id，
            # 计划、任务和固定限制、运行记录、排队消息都留在上面，跟着进了下一段对话、发给了模型
            self.activate_session(self.create_session_for_kind(getattr(_sess, "session_kind", "code")))
            return
        self.ui.refresh_sessions()

    def rename_session_dialog(self, session_id, old_title):
        """弹输入框改名：非空校验 → agent.rename_session（三处一起改）→ 刷新侧栏。"""
        text = self.ui.ask_session_title(old_title or "")
        if text is None:
            return
        text = text.strip()
        if not text:
            self.ui.toast("会话标题不能为空")
            return
        try:
            renamed = agent.rename_session(session_id, text)
        except Exception as e:
            self.ui.toast(f"重命名失败：{e}", 3000)
            return
        if not renamed:
            self.ui.toast("会话不存在或已被删除")
        self.ui.refresh_sessions()

    def export_session_dialog(self, session_id, title):
        """选个地方，把会话存成网页或 Markdown。读写放后台线程：带截图的会话有十几兆。"""
        from .. import session_export
        live = _session.get(session_id)
        if live is not None and not getattr(live, "is_generating", False):
            try:
                agent.save_session(session=live)             # 导出的是存下来的那份，先存一次
            except Exception as e:                           # 磁盘满、文件是更新的版本写的：导出已经存着的那份
                logger.warning("导出前没存成", exc_info=True)
                self.ui.toast(f"最新的几句没存成，导出的可能不全：{e}", 4000)
        saved = os.path.join(paths.memory_dir(), f"{session_id}.json")
        path = self.ui.ask_export_file(session_export.file_name(title))
        if not path:
            return
        if not path.lower().endswith((".html", ".htm", ".md", ".markdown")):
            path += ".html"

        def work():
            try:
                count = session_export.export(saved, path)
                said = f"已导出 {count} 条到 {os.path.basename(path)}"
            except Exception as e:
                logger.warning("导出会话出错", exc_info=True)
                said = f"没有导出：{e}"
            self.ui.post("note", said)
        threading.Thread(target=work, daemon=True, name="session-export").start()

    # ══════════════════════════════════════
    # 跨会话搜索
    # ══════════════════════════════════════

    def start_sidebar_search(self, text):
        """防抖到期 / 回车：设查询词，后台线程扫描会话正文，结果推回界面线程。

        扫描放 worker 线程：search_sessions 要逐个读会话正文（可能很大），绝不能卡 UI。
        空查询 → 立即恢复分组列表。kind 跟随当前工作区（编码/知识库各搜各的）。
        """
        box = self.sidebar
        text = (text or "").strip()
        box.query = text
        if not text:
            box.results, box.pending = [], False
            self.ui.refresh_sessions()
            return
        box.pending = True
        self.ui.refresh_sessions()          # 先显示「搜索中…」
        kind = getattr(_session.get_active(), "session_kind", "code")
        # 数据根是线程本地的：worker 必须继承启动时刻的根，否则 Web 多用户模式下
        # 会读到默认根（别人的数据），测试里也会读不到隔离目录。与 send worker 同套路。
        inherited_root = paths.get_data_dir()

        def _work():
            paths.set_data_dir(inherited_root)
            try:
                results = agent.search_sessions(text, kind=kind)
            except Exception:
                results = []
            finally:
                paths.set_data_dir(None)
            self.ui.post("sessions_found", text, results)

        threading.Thread(target=_work, daemon=True).start()

    def on_session_search_done(self, text, results):
        """搜索结果回来了（界面线程）：丢弃过期结果，渲染最新命中。"""
        if text != self.sidebar.query:
            return                            # 用户又改了词，这次结果已过期
        self.sidebar.results = results or []
        self.sidebar.pending = False
        self.ui.refresh_sessions()

    def clear_sidebar_search(self):
        """清空搜索态（切工作区时调用）：不复触发搜索，随后由调用方刷新列表。"""
        self.sidebar.query = ""
        self.sidebar.results, self.sidebar.pending = [], False
        self.ui.clear_search_box()

    # ══════════════════════════════════════
    # 角色卡
    # ══════════════════════════════════════

    def start_chat_for_role(self):
        """换了角色（或恢复默认）：停掉当前这一轮，开一段新对话。

        开的是**全新的 Session**，不回收旧的：停止是非阻塞的，旧 worker 可能还在等一个慢工具返回，
        回收的话它的工具结果和运行记录会写进新对话，旧会话在磁盘上永远停在「运行中」。
        留着旧对象，它照常往自己的会话里收尾。"""
        prev = _session.get_active()
        if prev.is_generating:
            self.force_stop_generation()
        self.cancel_pending_run(prev, "已开始新对话，待发送的消息已取消（输入保留在输入框）")
        self.queue_pause_for_switch(prev)
        self.new_chat()

    def apply_role_card(self, path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            role_name = os.path.splitext(os.path.basename(path))[0]
            agent.set_role_card(content, role_name, path)
            self.start_chat_for_role()      # 新建对话应用角色
            self.ui.refresh_role()
            self.ui.messages.append(f"已加载角色卡: {agent.get_current_role_name() or role_name}\n\n", "tool_result")
        except Exception as e:
            self.ui.fail("读取角色卡失败", "这个角色卡文件读不出来。", str(e))

    def reset_role_card(self):
        agent.clear_role_card()
        self.start_chat_for_role()
        self.ui.refresh_role()
        self.ui.messages.append("已恢复默认角色\n\n", "tool_result")


def _refresh_system_prompt(history):
    """历史开头的系统提示词按前台会话此刻的样子重新生成。"""
    from ..roles import get_system_prompt
    if history and isinstance(history[0], SystemMessage):
        history[0] = SystemMessage(content=get_system_prompt())


# 模板 / 说明类文件名不当作可切换角色（example.md / README.md / 模板.md）
_NOT_A_ROLE = {"example", "readme", "template", "模板", "示例"}


def role_choices(roles_dir) -> list:
    """roles/ 下能直接切换的角色卡：[(名字, 路径, 是不是正在用的)]。"""
    current = os.path.normcase(os.path.abspath(agent.get_current_role_path() or ""))
    try:
        names = sorted(os.listdir(roles_dir)) if os.path.isdir(roles_dir) else []
    except OSError:
        names = []
    out = []
    for name in names:
        path, stem = os.path.join(roles_dir, name), os.path.splitext(name)[0]
        if name.lower().endswith(".md") and os.path.isfile(path) and stem.lower() not in _NOT_A_ROLE:
            out.append((stem, path, os.path.normcase(os.path.abspath(path)) == current))
    return out

