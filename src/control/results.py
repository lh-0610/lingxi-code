"""运行结果卡（B06）与「继续任务」（B04）：结果归哪个会话、画不画卡、看改动 / 输出，
继续前的归属检查和项目重定位。
"""
import os

from .. import memory, models, recovery, result_view, run_records, state, workspace_anchor
from .. import permission_modes as _pm
from .. import projects as _projects
from .. import session as _session
from ..paths import logger


def result_belongs_here(sess, snapshot):
    """这份缓存的结果快照，是不是**这个会话当前这条**运行记录的。

    两种对不上的情形都必须挡掉：① Session 对象被复用装了别的会话（侧栏切换）；
    ② 会话被重置 / 加载成了另一段历史，`last_run` 已经换人或清空。
    """
    run = getattr(sess, "last_run", None)
    if not isinstance(run, dict) or not run.get("id"):
        return False        # 没有运行记录了（比如刚重置），缓存一律作废
    if snapshot.get("run_id") != run.get("id"):
        return False
    sid = getattr(sess, "current_session_id", None) or ""
    return (snapshot.get("session_id") or "") == sid


def unique_changed_files(files):
    """这一轮涉及的文件，去重（反斜杠 / 正斜杠算同一个）并保持原顺序。

    重复的路径在面板里只会切到同一个标签页，留着它会让"还有几个没打开"算错。
    """
    out, seen = [], set()
    for raw in files or []:
        key = str(raw or "").replace("\\", "/").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(str(raw))
    return out


def resume_ownership_problem(sess, view):
    """这张卡还能不能代表该会话去"继续"。能 → 空串；不能 → 给用户看的原因。

    判据是**会话 id + 该会话最新一条运行记录的 id**：卡片是某一轮的快照，
    这之后只要开过新的一轮（哪怕是用户直接发的消息），它就不再代表当前状态。
    """
    sid = getattr(sess, "current_session_id", None) or ""
    if not view.get("session_id") or view.get("session_id") != sid:
        return "这张结果卡不属于当前会话，没有继续"
    latest = (getattr(sess, "last_run", None) or {}).get("id")
    if not latest or latest != view.get("run_id"):
        return "这个会话已经有更新的一轮运行，没有从旧结果继续"
    return ""


def relocate_session_project(sess, picked, *, confirm):
    """把会话改挂到项目的新位置。返回 (是否改了, 给用户的话)。

    判据是**仓库身份**（根提交），不是目录名：确定是另一个仓库就拒绝；判断不了就问用户
    （`confirm(原因, 路径) -> bool`），用户不点头就不动。改挂后照常经过继续前的全套核对。
    """
    picked = os.path.normpath(picked).replace("\\", "/")
    run = getattr(sess, "last_run", None) or {}
    anchor = run.get("workspace")
    same, why = workspace_anchor.same_repository(anchor, picked)
    if same is False:
        return False, f"{picked}\n\n{why}。没有修改这个会话的项目。"
    if same is None and not confirm(why, picked):
        return False, ""
    # 确认是同一个项目之后，挂在旧位置上的**活动**追踪路径跟着搬过去——否则完成闸门会
    # 一直去枚举那个不存在的旧目录，把补做的测试和 diff 结论反复作废。历史锚点保留原值。
    old = getattr(sess, "project", None)
    old_roots = [old if isinstance(old, str) else "", run.get("work_dir") or "",
                 (anchor or {}).get("root") if isinstance(anchor, dict) else ""]
    old_roots += [os.path.realpath(r) for r in list(old_roots) if r]
    recovery.relocate_obligations(sess, old_roots, picked)
    _projects.add_project(picked)            # 已在列表里会返回 False，无妨
    note = ""
    if not _projects.set_current(picked):
        note = "项目切换未能保存（重启后可能恢复为原项目）"
    state.current_project = picked
    sess.project = picked
    sess.shell_cwd = None
    outcome = memory.save_session_report(session=sess)
    if not outcome.body_written and not outcome.skipped:
        note = f"会话的新项目位置未能保存：{str(outcome.error)[:60]}"
    return True, note


class ResultControl:
    """「这份结果是谁的、还能不能从它继续」。发起继续的卡记在 resume_cards（Session → 卡）。"""

    # ── 运行结果卡（B06）──

    def deliver_run_result(self, sess, run_id, snapshot):
        """线程安全：worker 解绑前把结果快照投到 UI 主线程。

        快照已经是不可变拷贝，信号排队期间下一轮再怎么改会话状态都影响不到它。
        """
        try:
            self.ui.post("run_result", sess, str(run_id or ""), snapshot)
        except Exception as e:
            logger.warning(f"投递结果卡失败: {e}")

    def on_run_result(self, sess, run_id, snapshot):
        """主线程槽：只画属于当前前台会话、且确实是最新那一轮的卡。"""
        if sess is not _session.get_active():
            # 后台会话跑完了：结果已经存在它自己的 last_result 上，切回去时重绘。
            # 绝不插进当前前台会话——那是另一个任务的结果。
            sess.needs_redraw = True
            self.ui.refresh_sessions()
            return
        # 归属判据是**会话最新的那条运行记录**，不是"最近渲染过什么"：
        # 旧 run 的迟到信号必须认得出来，否则它会把新一轮的卡顶掉。
        latest = (getattr(sess, "last_run", None) or {}).get("id")
        if run_id and latest and latest != run_id:
            return      # 迟到的旧 run：它仍然是历史事实，只是不再代表当前状态
        if self.ui.shown_result_run_id == run_id and run_id:
            return      # 重复信号：同一轮只画一张卡
        self.render_result_card(snapshot)
        # 这一轮的检查都落定了：任务面板的验证状态与证据跟着刷新
        self.ui.refresh_task_panel()

    def render_result_card(self, snapshot):
        sess = _session.get_active()
        # 正在跑的那一轮不能被显示成"上次运行被中断"——把当前活动 run_id 交给判定层。
        live = getattr(sess, "active_run_id", None) if sess.is_generating else None
        view = result_view.describe(snapshot, live_run_id=live)
        if not view:
            return
        if view.get("tone") == "running":
            # 这一轮还在跑（切回正在生成的会话、生成中切主题，重画时会走到这里）：不出卡。
            # 以前画出一张空的「本轮仍在运行」，打着完成的勾、挂着「上次」，夹在历史和正在写的
            # 回复中间（用户实测）。也不记成「这一轮画过卡」——跑完时真正的结果卡要能画出来
            return
        if view.get("quiet"):
            # 纯问答 / 调研：没改文件、没跑检查、不用继续——不出卡（判断在 result_view）
            self.ui.shown_result_run_id = view.get("run_id") or ""
            return
        self.ui.show_result_card(view)
        self.ui.shown_result_run_id = view.get("run_id") or ""

    def redraw_result_card(self):
        """切回会话 / 重开程序后，把最近一次运行结果重新画出来。

        来源优先级：内存里的 `last_result`（本进程刚跑完的那一轮）→ 持久化的 `last_run`
        重建。**不依赖 render_log**——它只活在内存里，重开程序就没了，
        拿它当唯一来源等于"重启后看不到上一轮结果"。
        """
        sess = _session.get_active()
        snapshot = getattr(sess, "last_result", None)
        # 缓存要**核对归属**再用：Session 对象会被复用来装别的会话，缓存也可能比
        # 当前 last_run 旧。对不上就丢掉、从持久化记录重建，宁可少画一张卡，
        # 也不要把另一轮（甚至另一个会话）的结果显示成这一轮的。
        if snapshot and not result_belongs_here(sess, snapshot):
            snapshot = None
        if not snapshot:
            snapshot = run_records.snapshot_from_loaded(sess)
        if not snapshot:
            return
        self.ui.shown_result_run_id = ""
        self.render_result_card(snapshot)

    # 看改动时一次最多开这么多文件标签页：再多就不是"看这一轮改了什么"，是把面板堆满
    RESULT_DIFF_TAB_LIMIT = 8

    def on_result_view_diff(self, view):
        """只读查看**当前**差异：这一轮涉及的每个文件，在右侧文件面板里各开一个标签页。

        和任务面板「改动的文件」同一套：不开模态窗口、不把整个工作区混成一大段纯文本，
        一个文件一个标签页，看文件的同时对话照常能读能输入。看的是**此刻**的差异，
        不是那一轮保存过的历史 diff。只读：不经过任何写工具，也不替模型记"已审阅"。
        """
        # 用本轮**实际的工作目录**：子 Agent / worktree 里跑的那轮，改动在隔离区里，
        # 拿主仓库路径去 diff 会回一句"工作区干净"，而改动明明就在那儿。
        work_dir = view.get("work_dir") or view.get("project")
        if not work_dir:
            self.ui.toast("该运行没有关联目录，无法查看改动")
            return
        if not os.path.isdir(work_dir):
            # **目录没了就明说，绝不将就。** `_project_cwd()` 在路径不存在时会回退到
            # 进程 cwd，于是 git_diff 悄悄查了灵犀自己的目录、回一句"工作区干净"，
            # 而弹窗标题还写着那个已经不存在的路径——用户会以为那轮改动没了。
            self.ui.show_text(
                "查看改动（目录已不可用）",
                f"这一轮当时的工作目录是：\n{work_dir}\n\n"
                "它现在不存在了（可能被移动、删除，或隔离区已合并/丢弃）。"
                "为避免查到无关目录的差异，这里不做回退查询。")
            return
        files = unique_changed_files(view.get("files"))
        if not files:
            self.ui.toast("这一轮没有记录到改动的文件")
            return
        opened = files[:self.RESULT_DIFF_TAB_LIMIT]
        for rel_path in opened:
            self.ui.open_file(rel_path, work_dir)
        self.ui.files_opened()
        skipped = len(files) - len(opened)
        if skipped > 0:
            self.ui.toast(
                f"还有 {skipped} 个文件没打开：文件面板一次最多开 "
                f"{self.RESULT_DIFF_TAB_LIMIT} 个标签页", 4000)

    def on_result_view_output(self, view):
        lines = []
        for row in view.get("validations") or []:
            head = f"{row['checker']}"
            if row.get("path"):
                head += f" · {row['path']}"
            lines.append(f"── {head} · {row['label']}"
                         + ("（已过期）" if row.get("stale") else ""))
            if row.get("argv"):
                lines.append("命令: " + " ".join(row["argv"]))
            elif row.get("command"):
                lines.append("命令: " + row["command"])
            else:
                lines.append("命令: （进程内执行，无 argv）")
            lines.append(f"目录: {row.get('cwd') or '（未记录）'}   {row.get('detail') or ''}")
            if row.get("summary"):
                lines.append(row["summary"])
            if row.get("reason"):
                lines.append(f"原因: {row['reason']}")
            lines.append("")
        if not lines:
            lines = ["本轮没有留下验证记录。"]
        lines.append("完整工具输出在上面的对话记录里；这里只保留卡片采集到的摘要。")
        self.ui.show_text("验证输出", "\n".join(lines))

    def on_result_continue(self, view, card=None, accept_current_model=False):
        """结果卡的「继续任务」。主线程；不跑任何命令、不调模型。"""
        sess = _session.get_active()
        problem = resume_ownership_problem(sess, view)
        if problem:
            self.ui.toast(problem, 2500)
            return
        if sess.resume_pending:
            return          # 连点：第一次点击已经在准备了，只起一个 worker
        if self.pending_run_for(sess) is not None:
            # B09a：有一条待发送的消息也在等旧 worker 退出。两条请求不能同时接纳，
            # 让用户先处理消息（发出去或等它超时撤回），否则它会在继续之后突然发出。
            self.ui.toast("有消息正在等待上一轮结束，请先处理再继续任务", 3000)
            return
        sess.resume_pending = True
        # 按会话记"哪张卡发起了继续"：后台会话的那一轮还没结束、用户又在别的会话点了继续，
        # 单个槽位会被覆盖，前一个会话的卡就再也收不了尾。
        self.resume_cards[sess] = card
        if card is not None:
            card.set_continue_busy(True)
        self.resume_wait(sess, dict(view), card, accept_current_model, 0)

    def resume_wait(self, sess, view, card, accept, attempts):
        """屏障：旧 worker **真正退出**之后才起新的。

        只看按钮 / is_generating 不够：强制停止会立刻把 is_generating 置 False，
        而旧线程可能还在收尾、还会写这个会话（存盘、结束记录、标题线程）。
        忙碌判据统一走 worker_alive（B09a）。
        """
        if self.worker_alive(sess):
            if attempts >= self.wait_limit:
                self.resume_abort(sess, card, "上一轮仍在结束，请稍后再点「继续任务」")
                return
            self.ui.later(self.wait_ms,
                          lambda: self.resume_wait(sess, view, card, accept, attempts + 1))
            return
        try:
            self.start_resume(sess, view, card, accept)
        except Exception as e:
            logger.error(f"继续任务启动失败: {e}", exc_info=True)
            self.resume_abort(sess, card, f"继续任务启动失败：{str(e)[:80]}")

    def resume_abort(self, sess, card, message=""):
        sess.resume_pending = False
        self.resume_cards.pop(sess, None)
        if card is not None:
            try:
                card.set_continue_busy(False)
            except RuntimeError:
                pass        # 卡片已随重绘销毁
        if message:
            self.ui.toast(message, 2500)

    def start_resume(self, sess, view, card, accept):
        if sess is not _session.get_active():
            # 等待期间切走了。不在后台悄悄起：顶栏 / 按钮 / 模型同步都属于前台会话，
            # 替一个看不见的会话切模型、改按钮状态只会让两个会话的状态互相串。
            self.resume_abort(sess, card, "已切换到其它会话，继续任务已取消")
            return
        problem = resume_ownership_problem(sess, view)
        if problem:
            self.resume_abort(sess, card, problem)
            return
        pre = recovery.precheck(sess, accept_current_model=accept)
        if pre.blocking:
            self.resume_abort(sess, card)
            self.show_resume_blocked(sess, view, card, pre)
            return
        if pre.model_index is not None and pre.model_index != sess.current_model_index:
            # 按记录的稳定标识找回原模型，顶栏跟着显示实际要用的那一个。
            sess.current_model_index = pre.model_index
            self.ui.sync_header()
        mode = _pm.label(_pm.current(sess), long=True)
        self.ui.messages.append(f"\n继续任务 · 使用模型「{pre.model_label}」· {mode}\n", "recovery_note")
        resume = {"expected_run_id": view.get("run_id") or "", "notes": list(pre.notes)}
        _session.register(sess)
        sess.is_generating = True
        sess.stop_flag = False
        self.ui.set_send_button("stop")
        # 放开 pending 与起线程在同一个主线程回调里：中间插不进别的点击；
        # 之后再点，is_generating 已为 True，屏障会一直等到这一轮结束，再由归属核对拒绝。
        # args=(sess,) 必须带上：run_agent 的 sess=None 会退回"线程启动那一刻的
        # active"——点继续后、线程进入主体前切了会话，worker 就会绑到别的会话上
        # （覆盖人家的 worker 身份、恢复检查拒了继续，收尾却把那个会话标成空闲）。
        if not self.spawn_worker_thread(sess, self.run_agent,
                                        args=(sess,), kwargs={"resume": resume}):
            self.resume_abort(sess, card, "继续任务启动失败：无法创建工作线程")
            return
        sess.resume_pending = False
        self.ui.refresh_sessions()      # 侧栏的"生成中"标记跟上

    def settle_resume_card(self, sess):
        """继续发起的那一轮结束了：没开出新一轮（被拦下）就把按钮放开，开出了就收起来。"""
        card = self.resume_cards.pop(sess, None)
        if card is None:
            return
        latest = (getattr(sess, "last_run", None) or {}).get("id")
        try:
            if latest and latest == card.view.get("run_id"):
                card.set_continue_busy(False)
            else:
                card.mark_continued()
        except RuntimeError:
            pass            # 卡片已随重绘销毁

    def show_resume_blocked(self, sess, view, card, pre):
        """预检没过：说清原因，给出能走的下一步（改用当前模型 / 重新选择项目目录）。"""
        actions = []
        if pre.model_missing and not pre.project_missing:
            idx = int(getattr(sess, "current_model_index", 0) or 0)
            name = models.MODEL_LIST[idx][0] if 0 <= idx < len(models.MODEL_LIST) else "当前模型"
            actions.append(("use_current", f"改用当前模型「{name}」继续", "primary"))
        if pre.project_missing:
            actions.append(("relocate", "重新选择项目目录…", "secondary"))
            actions.append(("copy_path", "复制原路径", "secondary"))
        actions.append(("close", "关闭", "text"))
        clicked = self.ui.choose("暂时无法继续任务", "继续之前需要先处理：", actions,
                                 bullets=list(pre.blocking))
        if clicked is None:
            return
        if clicked == "use_current":
            self.on_result_continue(view, card=card, accept_current_model=True)
        elif clicked == "copy_path":
            self.ui.copy_text(pre.project_missing)
            self.ui.toast("已复制原项目路径")
        elif clicked == "relocate":
            self.resume_relocate_project(sess, view, card, pre.project_missing)

    def resume_relocate_project(self, sess, view, card, old_path):
        """项目被移动了：让用户指到新位置，**核对是同一个仓库**后再把会话改挂过去。

        不核对就改挂，等于允许把一个会话的未验证改动、恢复说明套到另一个项目上——
        方案要求"实际指向另一个项目时阻止直接继续"，这里就是那道闸。
        """
        picked = self.ui.pick_directory("选择项目现在的位置")
        if not picked:
            return
        if sess is not _session.get_active():
            self.ui.toast("已切换到其它会话，未修改项目位置")
            return

        ok, message = relocate_session_project(sess, picked, confirm=self.ui.confirm_relocate)
        if not ok:
            if message:
                self.ui.warn("没有修改项目位置", message)
            return
        if message:
            self.ui.toast(message, 3000)
        self.ui.refresh_sessions()
        self.ui.refresh_project()
        self.on_result_continue(view, card=card)
