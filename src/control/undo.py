"""顶栏的「撤销」和「隔离」：撤销 AI 的文件改动前等旧 worker 真正退出，隔离区的开和合。"""
import os

from .. import file_history as _fh
from .. import session as _session
from .. import state
from .. import worktree as _wt


class UndoControl:
    def on_undo_click(self):
        """撤销按钮（B11a）：只撤当前会话、当前实际工作区里最近一次有完整记录的
        文件写入。全程走 file_history 的归属与现场校验，不取全局栈顶误撤其它会话。

        当前会话的 worker 真正退出前不执行（等待复用继续任务的轮询参数，超时取消、
        不到点硬做）；等待与执行期间占用 resume_pending，让既有的运行准入闸挡住
        新一轮发送 / 遥控 / 重试 / 队列派发，避免恢复与队列派发同时写入。
        """
        sess = _session.get_active()
        if getattr(sess, "resume_pending", False):
            return      # 继续/撤销/任务切换正持有屏障：连点不叠加
        sid = getattr(sess, "current_session_id", None) or ""
        root = _fh.session_workspace()
        cand = _fh.latest_undoable(sid, root) if sid else None
        if cand is None:
            self.ui.toast("当前会话没有可撤销的 AI 文件改动", 2500)
            self.ui.refresh_undo_button()
            return
        pre = _fh.precheck(cand["checkpoint_id"], session_id=sid, workspace=root)
        if pre["status"] != _fh.ST_RESTORABLE:
            # 材料与记录原样保留；原因里说明是冲突还是不支持
            self.ui.toast(pre['reason'], 5000)
            self.ui.refresh_undo_button()
            return
        if self.pending_run_for(sess) is not None:
            # 有一条待发送的消息也在等旧 worker 退出：先处理消息，否则撤销一结束
            # 它就被接纳，两条写入路径撞在同一个会话上。
            self.ui.toast("有消息正在等待上一轮结束，请先处理再撤销", 3000)
            return
        sess.resume_pending = True
        try:
            if self.worker_alive(sess):
                self.undo_wait(sess, cand["checkpoint_id"], sid, 0)
                return
            self.perform_undo(sess, cand["checkpoint_id"], root)
        except Exception:
            sess.resume_pending = False
            raise

    def undo_wait(self, sess, checkpoint_id, sid, attempts):
        """屏障：旧 worker **真正退出**后才撤销。非阻塞轮询，超时取消——绝不到点硬做。
        等待期间 resume_pending 已置位，运行准入闸挡住同一会话的新一轮与队列派发。"""
        if not self.undo_still_owned(sess, sid):
            return
        if self.worker_alive(sess):
            if attempts >= self.wait_limit:
                sess.resume_pending = False
                self.ui.toast("上一轮仍在结束，撤销已取消；可稍后重试", 4000)
                return
            self.ui.later(self.wait_ms, lambda: self.undo_wait(sess, checkpoint_id, sid, attempts + 1))
            return
        self.perform_undo(sess, checkpoint_id, self.undo_workspace_for(sess))

    def undo_still_owned(self, sess, sid) -> bool:
        """等待期间核对归属：切走会话 / 会话被重置（id 变化）就取消，不替看不见的
        会话改文件。"""
        if sess is not _session.get_active() or \
                (getattr(sess, "current_session_id", None) or "") != sid:
            sess.resume_pending = False
            self.ui.toast("已切换到其它会话，撤销已取消", 3000)
            return False
        return True

    def undo_workspace_for(self, sess) -> str:
        """撤销执行时的实际工作区：仍按会话自己的规则现算（worktree → 项目 → 进程目录）。
        execute_undo 内部还会与记录里的工作区再核对一次，不一致会拒绝。"""
        previous = _session.get_bound()
        _session.bind_thread(sess)
        try:
            return _fh.session_workspace()
        finally:
            _session.restore_bound(previous)

    def perform_undo(self, sess, checkpoint_id, root):
        """屏障通过后的实际撤销：执行 → 验证义务接入 → 保存。三类结果分开报告，
        不用一句"撤销成功"掩盖记录或保存失败。会话侧簿记与测试共用
        file_history.apply_undo_to_session，保证两条路径行为一致。

        「文件已经改变」与「恢复校验成功」是两回事：changed=True（哪怕读回校验
        失败）都说明目标文件被改过，必须作废旧测试/diff 结论并接入待验证义务；
        只有两边都没发生（conflict / unsupported / 恢复写入失败）才是"撤销未执行"。
        """
        try:
            result = _fh.execute_undo(
                checkpoint_id,
                session_id=getattr(sess, "current_session_id", "") or "",
                workspace=root)
        finally:
            sess.resume_pending = False
            self.ui.refresh_undo_button()
        changed = bool(result.get("changed"))
        if result["status"] != "ok" and not changed:
            self.ui.toast(f"撤销未执行：{result['reason']}", 5000)
            return
        name = os.path.basename(result.get("path") or "文件")
        parts = []
        if result["status"] == "ok":
            parts.append(f"已撤销 {result['tool']} 对 {name} 的修改：{result['reason']}")
            if result.get("verified") is False:
                parts.append("恢复后读回校验未完成，请人工核对文件内容")
            if not result.get("record_saved", False):
                parts.append("撤销记录保存失败（下次启动无法确认它已撤销）")
        else:
            parts.append(f"文件已按写前内容恢复，但恢复校验失败：{result['reason']}")
        if changed:
            book = _fh.apply_undo_to_session(sess, result)
            if book["verification_noted"]:
                parts.append("旧测试与 diff 结论已作废、重新要求验证")
            else:
                parts.append(f"验证义务更新失败：{book['verification_error'][:120]}")
            if book["saved"]:
                parts.append("撤销结果已保存")
            elif book["saved"] is False:
                parts.append(f"撤销结果保存失败：{book['save_error'][:120]}")
        self.ui.toast("；".join(parts), 6000)

    def toggle_isolation(self):
        """切换隔离模式。"""
        active = _session.get_active()
        project_dir = state.current_project
        if not project_dir:
            return
        if active.is_generating:
            self.ui.toast("生成中不能切换隔离模式")
            return

        if active.worktree:
            # 恢复：先把 worktree 改动应用回主项目，再清理 worktree
            ok, msg = _wt.finish(active, apply_changes=True)
            if ok:
                self.ui.refresh_project()
                self.ui.toast("✓ 隔离区改动已恢复到主项目")
            else:
                self.ui.toast(msg, 7000)
            return
        # 启动隔离
        if _wt.has_uncommitted_changes(project_dir):
            self.ui.toast("主工作区有未提交改动，隔离区只会基于 HEAD，"
                          "不会自动带入这些改动", 7000)
        session_id = active.current_session_id or active.key or str(id(active))
        wt_path = _wt.create(active, project_dir, session_id=session_id)
        if wt_path:
            self.ui.refresh_project()
            self.ui.toast(f"隔离模式已开启，worktree: {wt_path}")
        else:
            self.ui.toast("无法创建隔离环境（非 git 仓库？）", 5000)
