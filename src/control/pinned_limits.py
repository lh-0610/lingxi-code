"""编辑固定限制：数字数、存。Qt 的对话框（ui/task_panel.EditConstraintsDialog）和网页画的共用。不碰 Qt。"""
from .. import memory
from .. import task_state as _ts

TITLE = "编辑固定限制"
HINT = "每行一条，按原文保存，从下一轮起对这个任务一直生效。只有你能在这里改，模型改不了。"
HINT_TIP = "行首的 -、*、编号等字符都算内容；已保存的条目再次保存不会被改动。"
PLACEHOLDER = "每行一条，例如：\n必须兼容 Windows\n不改对外行为，测试要全部通过\n导出格式必须支持 CSV"


class LimitsForm:
    """改的是**打开时**的那个任务。界面开着时 worker 不受影响，模型完全可能切换任务；保存时要核对，不能把 A 的限制写到 B 上。"""

    def __init__(self, sess):
        self.sess = sess
        task = getattr(sess, "current_task", None)
        self._task_id = task.get("id") if isinstance(task, dict) else None
        self.text = "\n".join((task.get("pinned_constraints") or []) if isinstance(task, dict) else [])
        self.warning = ""                    # 存是存下了，但有一步没成：要跟用户说

    def count(self, text) -> tuple[str, bool]:
        """(写在框底下的字数, 超没超)。计数与保存校验走同一个函数：各算各的话，界面说"没超"、保存却被拒（或反过来）。"""
        cleaned = _ts.validate_pinned_constraints(text)[2]
        total, limit = sum(len(c) for c in cleaned), _ts.PINNED_CONSTRAINTS_MAX_CHARS
        return f"{total} / {limit} 字", total > limit

    def save(self, text) -> str:
        """存。没存成返回原因，编辑框留着。"""
        sess = self.sess
        valid, error_msg, cleaned = _ts.validate_pinned_constraints(text)
        if not valid:
            return error_msg
        with sess.snapshot_lock:
            task = getattr(sess, "current_task", None)
            current_id = task.get("id") if isinstance(task, dict) else None
            if current_id != self._task_id:
                # 打开之后任务变了（切换、撤销，或模型建立了首个任务）。不替用户决定这些
                # 限制属于哪个任务：拒绝这一次，改为指向现在的任务，再点一次才保存到它上面。
                self._task_id = current_id
                return ("打开编辑后当前任务已变化，本次未保存。编辑框里的内容保留；"
                        "确认这些限制适用于现在的任务后再点一次保存。")
            created = current_id is None
            if created:
                task = _ts.create_or_attach_task(sess)
                self._task_id = task["id"]
            before = list(task.get("pinned_constraints") or [])
            task["pinned_constraints"] = cleaned

        outcome = memory.save_session_report(session=sess)
        if outcome.error is not None and not outcome.body_written:
            # 正文没写进磁盘才算没保存：把内存改回去，免得界面显示"已生效"、重开却不见了，
            # 或者被之后某次无关的保存悄悄写进去。编辑框留着，用户可以重试。
            with sess.snapshot_lock:
                if created and sess.current_task is task:
                    sess.current_task = None
                    self._task_id = None
                elif sess.current_task is task:
                    task["pinned_constraints"] = before
            return f"保存失败，限制未生效：{str(outcome.error)[:80]}"

        # 正文已落盘而索引没更新（body_written=True 仍带 error）：限制确实已经存下、重开也在，
        # 不能回滚内存——那样内存说"没保存"、磁盘上却有，下次保存前退出就是反的结论。
        self.warning = (
            f"限制已保存并生效，但会话列表索引更新失败（{str(outcome.error)[:80]}），"
            "下次读取会话列表时会自动修复。" if outcome.error is not None else "")
        return ""
