"""对话时间轴操作：编辑用户消息并重发 / 回退到某轮 / 从某轮分叉。

三个操作都以"被点的那条用户消息的下标 index"为边界，语义统一为「这条之前」：
  - 编辑：截断到 index（丢弃这条及之后），把编辑后的文本作为新一轮重发；
  - 回退：截断到 index 并落盘（丢弃这条及之后）；
  - 分叉：把前缀 [0:index] 复制成一个新会话，原会话不动。

编辑和分叉只动对话与运行态，**不撤销磁盘文件改动**（见 memory.truncate_history 契约）。
回退在确认卡上可以选「回退对话和文件」：把这条消息及之后 AI 改过、有恢复材料的文件
按从新到旧逐条恢复（file_history.plan_rewind / rewind_files，每条都走撤销按钮那套锁内复核）；
有冲突就整体不动文件，不做半截恢复。
都会改/复制历史，所以先过"worker 还活着就拒绝"的闸（与 retry 同源，不能和正在跑的那轮抢）。
"""
import os

from langchain_core.messages import HumanMessage

from .. import agent, goals, slash_commands
from .. import session as _session
from ..content_blocks import block_text
from ..control.input_text import strip_injected_hints


class TimelineMixin:
    def _human_at(self, index):
        """chat_history[index] 若是真实用户消息则返回它，否则 None（越界 / 不是用户消息 / 内部桥接）。"""
        hist = agent.chat_history
        if not isinstance(index, int) or index < 1 or index >= len(hist):
            return None
        msg = hist[index]
        if not isinstance(msg, HumanMessage):
            return None
        if (getattr(msg, "additional_kwargs", None) or {}).get("lingxi_internal"):
            return None
        return msg

    @staticmethod
    def _user_message_text(msg):
        """取用户【原始输入】：剥掉程序追加的 @ 引用提示 / 图片路径提示，只留用户自己打的字。"""
        content = msg.content
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "\n".join(t for t in (block_text(b) for b in content) if t)
        else:
            text = ""
        return strip_injected_hints(text)

    @staticmethod
    def _message_has_images(msg):
        """消息里是否带图片块（Anthropic/MiMo 的 image、OpenAI 的 image_url）。
        图片块只存 base64、不存源路径，重发无法可靠还原，故编辑时只告知用户图片不保留。"""
        content = msg.content
        if not isinstance(content, list):
            return False
        return any(isinstance(b, dict) and b.get("type") in ("image", "image_url")
                   for b in content)

    def _timeline_busy(self, sess):
        return self._worker_alive(sess) or getattr(sess, "resume_pending", False)

    def _show_timeline_edit_dialog(self, old_text, note=None):
        """编辑消息对话框。返回新正文（strip 过）；取消返回 None。独立成方法便于测试整只替换。
        note 非空时在编辑框上方显示一行提醒（如「图片不会保留」）。"""
        # 设计稿六种之 5：琥珀提醒条 + 多行输入，Ctrl+Enter 重新发送
        from . import dialogs
        text, ok = dialogs.get_text(self, "编辑消息", "消息内容", old_text,
                                    ok_text="重新发送", multiline=True, banner=note or "", rows=6)
        return text.strip() if ok else None

    # 回退确认的三个出口：对话和文件一起回退 / 只回退对话 / 取消（None）
    REWIND_BOTH, REWIND_CHAT = "both", "chat"

    def _confirm_rewind(self, plan=None):
        """回退确认。plan 是 file_history.plan_rewind 的结果：这一轮及之后 AI 改过、能恢复的文件。

        有能恢复的文件 → 主按钮「回退对话和文件」，另给「只回退对话」；
        有冲突（文件之后被外部改过等）→ 列出原因，只能回退对话，文件一个都不动——
        不做半截恢复；没有文件改动 → 和原来一样只回退对话。"""
        from . import dialogs
        plan = plan or {}
        records, conflicts = plan.get("records") or [], plan.get("conflicts") or []
        skipped = plan.get("skipped") or []
        root = getattr(self, "_rewind_root", "") or ""

        def show(path):
            try:
                rel = os.path.relpath(path, root) if root else path
            except ValueError:
                rel = path
            return rel.replace("\\", "/")

        files = []
        for item in records:
            name = show(item.get("path") or "")
            if name not in files:
                files.append(name)
        never = "命令、子 Agent、MCP 工具造成的改动没有恢复材料，不会被撤销。"
        actions = []
        if records and not conflicts:
            text = f"回退将丢弃这一轮及之后的所有对话，并把 AI 在这期间改过的 {len(files)} 个文件恢复原样。"
            informative = never + ("" if not skipped else f"另有 {len(skipped)} 处改动缺少恢复材料，保持现状。")
            bullets = files[:8] + ([f"…等 {len(files)} 个文件"] if len(files) > 8 else [])
            actions = [(self.REWIND_BOTH, "回退对话和文件", dialogs.PRIMARY),
                       (self.REWIND_CHAT, "只回退对话", dialogs.SECONDARY)]
        elif conflicts:
            text = "回退将丢弃这一轮及之后的所有对话。文件这次不能一起恢复："
            bullets = [f"{show(c.get('path') or '')}：{c.get('reason') or ''}" for c in conflicts[:8]]
            informative = "为了不覆盖之后的改动，文件一个都不会动；要恢复请先处理这些文件，或用顶栏的「撤销」逐个撤。"
            actions = [(self.REWIND_CHAT, "只回退对话", dialogs.PRIMARY)]
        else:
            text = "回退将丢弃这一轮及之后的所有对话。"
            bullets = []
            informative = ("这一轮之后 AI 没有改过可恢复的文件。" if plan else
                           "磁盘上的文件改动不会被撤销，要撤销文件请用顶栏的「撤销」。")
            if skipped:
                informative = f"这期间有 {len(skipped)} 处改动缺少恢复材料，文件保持现状。"
            actions = [(self.REWIND_CHAT, "回退", dialogs.PRIMARY)]
        actions.append(("cancel", "取消", dialogs.TEXT))
        choice = dialogs.choose(self, "回退对话？", text, actions, tone="warning",
                                glyph="rewind", stacked=False, informative=informative,
                                bullets=bullets, default="cancel")   # 丢对话：Enter 等于取消
        return choice if choice in (self.REWIND_BOTH, self.REWIND_CHAT) else None

    def _rewind_message_ids(self, sess, index):
        """回退点那条及之后所有用户消息的 id——文件撤销记录按它认领。"""
        ids = []
        for msg in (sess.chat_history or [])[index:]:
            if isinstance(msg, HumanMessage):
                mid = getattr(msg, "id", None) or \
                    (getattr(msg, "additional_kwargs", None) or {}).get("lingxi_message_id")
                if mid:
                    ids.append(mid)
        return ids

    def _rewind_workspace(self, sess):
        """回退要恢复的文件按会话自己的工作区算（worktree → 项目 → 进程目录），与撤销按钮同一规则。"""
        from .. import file_history as _fh
        previous = _session.get_bound()
        _session.bind_thread(sess)
        try:
            return _fh.session_workspace()
        finally:
            _session.restore_bound(previous)

    def _rewind_restore_files(self, sess, plan, root):
        """执行文件恢复并做会话簿记。返回给用户看的一句话；任何一条失败就停下并说明。"""
        from .. import file_history as _fh
        outcome = _fh.rewind_files(plan, session_id=getattr(sess, "current_session_id", "") or "",
                                   workspace=root)
        results = outcome["results"]
        changed = [r for r in results if r.get("changed")]
        for result in changed:
            _fh.apply_undo_to_session(sess, result)
        total = len(plan.get("records") or [])
        if not outcome["stopped"]:
            return f"已恢复 {len({r.get('path') for r in changed})} 个文件", True
        done = sum(1 for r in results if r.get("status") == "ok")
        return (f"文件恢复在第 {done + 1}/{total} 处停下：{outcome['stopped']}"
                f"（已恢复 {done} 处，其余保持现状）"), bool(changed)

    def _timeline_moved(self, sess, index) -> bool:
        """对话框开着的时候这段对话变了（换了会话、又跑起来了、那条不在了）：这次不做，说一声。"""
        if sess is _session.get_active() and not self._timeline_busy(sess) and self._human_at(index) is not None:
            return False
        self._show_toast("对话在这期间变了，没有改动", 3000)
        return True

    def _on_user_edit(self, index):
        sess = _session.get_active()
        if self._timeline_busy(sess):
            self._show_toast("上一轮仍在结束，请稍后再编辑", 3000)
            return
        msg = self._human_at(index)
        if msg is None:
            self._show_toast("这条消息已不在当前对话里", 2500)
            self._redraw_chat()
            return
        note = None
        if self._message_has_images(msg):
            note = "这条消息原本带有图片。编辑重发只发送文字，图片不会保留；如需图片请重新上传。"
        text = self._user_message_text(msg)
        goal = goals.typed(text) if str((msg.additional_kwargs or {}).get("lingxi_command") or "").startswith("/goal ") else ""
        new_text = self._show_timeline_edit_dialog(goal or text, note=note)
        if not new_text or self._timeline_moved(sess, index):
            return
        typed = slash_commands.split_input(new_text) if goal else None
        if typed and typed[0] == "goal":                 # 还是 /goal：照新打的重新定目标，不能只把那段话发出去
            why = "没写检查命令" if not goals.parse(typed[1])[0] else self._goal_problem(sess)
            if why:                                      # 先问清楚再截断，不然原来那条也没了
                self._show_toast(why, 3000)
                return
        agent.truncate_history(sess, index)
        self._reset_render_state()
        self._redraw_chat()
        if typed and typed[0] == "goal":
            self._set_goal(sess, typed[1])
            return
        self._do_send(new_text)

    def _on_user_rewind(self, index):
        sess = _session.get_active()
        if self._timeline_busy(sess):
            self._show_toast("上一轮仍在结束，请稍后再回退", 3000)
            return
        if self._human_at(index) is None:
            self._show_toast("这条消息已不在当前对话里", 2500)
            self._redraw_chat()
            return
        from .. import file_history as _fh
        sid = getattr(sess, "current_session_id", None) or ""
        root = self._rewind_workspace(sess) if sid else ""
        plan = _fh.plan_rewind(sid, root, self._rewind_message_ids(sess, index)) if sid else {}
        self._rewind_root = root
        choice = self._confirm_rewind(plan)
        if choice is None or self._timeline_moved(sess, index):
            return
        note = ""
        if choice == self.REWIND_BOTH and (plan.get("records") and not plan.get("conflicts")):
            # 确认卡停留期间可能起了新一轮 / 文件又被改：再查一次忙碌，恢复本身在锁内逐条复核
            if self._timeline_busy(sess):
                self._show_toast("上一轮仍在结束，回退已取消", 3000)
                return
            note, any_changed = self._rewind_restore_files(sess, plan, root)
            if not any_changed and note.startswith("文件恢复在"):
                # 一个文件都没动成：对话也不回退，保持两边一致，让用户处理后再试
                self._show_toast(note + "；对话未回退", 6000)
                return
        agent.rewind_session(sess, index)
        self._reset_render_state()
        if len(sess.chat_history) > 1:
            self._redraw_chat()
            self._scroll_to_bottom()
        else:
            self._show_empty_state()
        self._refresh_session_list()
        self._sync_header_from_session()
        if note:
            self._show_toast(f"已回退对话；{note}", 5000)

    def _on_user_fork(self, index):
        sess = _session.get_active()
        if self._timeline_busy(sess):
            self._show_toast("上一轮仍在结束，请稍后再分叉", 3000)
            return
        if self._human_at(index) is None:
            self._show_toast("这条消息已不在当前对话里", 2500)
            self._redraw_chat()
            return
        new = agent.fork_session(sess, index)
        self._activate_session(new)
        self._show_toast("已分叉为新对话")