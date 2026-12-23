"""任务面板此刻写什么：要求、固定限制、计划步骤、改动的文件、验证状态和证据，全算成数据。

Qt 面板（ui/task_panel.py）和网页面板画的是同一份。要求、步骤、原因、命令、文件名是用户和模型写的字，
原样放在字段里，画的那边一律当纯文本。颜色给的是主题里的键（theme.py 的 mv_*）。
"""
from .. import background, result_view, run_records
from .. import task_state as _ts

REQUEST_MAX = 120        # 每条要求只显示这么多字，超出的加「…」，全文放进悬停提示
EVIDENCE_MAX = 6         # 验证证据、改动的文件默认各列几行，其余点「展开全部」就地列出
FILES_MAX = 8

_SOURCE_NOTES = {"legacy_unknown": "；来源未确认", "missing": "；原文已不在历史中"}
_EVIDENCE_COLORS = {"passed": "mv_ok", "failed": "mv_bad", "error": "mv_bad", "timeout": "mv_orange"}


def one_line(text, limit) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def describe(sess):
    """None：没有任务也没有计划（普通问答），画空状态。"""
    task = getattr(sess, "current_task", None)
    plan = list(getattr(sess, "current_plan", None) or [])
    if not task and not plan:
        return None
    task = task or {}
    done = sum(1 for it in plan if it.get("status") == "done")
    switch = getattr(sess, "last_task_switch", None)
    switched = isinstance(switch, dict) and switch.get("new_task_id") == task.get("id")
    return {
        "progress": f"{done}/{len(plan)} 完成" if plan else "准备中",
        "percent": round(done / len(plan) * 100) if plan else None,
        "switched": f"已开始新任务（原因：{switch.get('reason') or '未说明'}）" if switched else "",
        "requests": [_request(it) for it in (_ts.task_requests(sess, task) if task else [])],
        "limits": list(task.get("pinned_constraints") or []),
        "steps": [{"text": it.get("text") or "", "status": it.get("status")} for it in plan],
        "change": {"summary": task.get("last_plan_change_summary") or "", "reason": task.get("last_plan_change_reason") or ""},
        "status": _status(sess),
    }


def _request(it) -> dict:
    full = it.get("text", "")
    # 来源如实标注：旧会话里说不清是谁写的、原文不在历史里的，都不能画得和用户原话一样
    return {"label": "原始要求" if it.get("is_initial") else "补充要求", "id": it.get("id", "")[:10],
            "note": _SOURCE_NOTES.get(it.get("kind"), ""), "full": full,
            "text": full if len(full) <= REQUEST_MAX else full[:REQUEST_MAX].rstrip() + "…"}


def _status(sess) -> dict:
    """执行与验证状态：只说有证据的。义务解没解除以 verification_status 的 gaps 为准（和给模型看的同一个结论）；
    改过的文件、盲区只是「本轮涉及过」的记录，记录还在不等于义务没解除，不据此写「待验证」。"""
    st = _ts.verification_status(sess)
    gaps = st.get("gaps") or []

    def line(text, color, *, bold=False, rest="", items=(), more=""):
        return {"text": text, "color": color, "bold": bold, "rest": rest, "items": list(items), "more": more}
    if gaps:
        return line(f"待完成的验证（{len(gaps)} 项）：", "mv_orange", bold=True, items=[one_line(g, 90) for g in gaps[:4]],
                    more=f"（另有 {len(gaps) - 4} 项）" if len(gaps) > 4 else "")
    if st["state"] == "failed":
        return line(f"最近的检查有 {st['failed']} 项未通过", "mv_bad", bold=True)
    if st["state"] == "checked":
        return line(f"已执行的检查通过（{st['passed']} 项）", "mv_ok", rest="；不代表所有要求都已满足")
    if st["inconclusive"]:
        # 跑过但结论是未执行 / 已取消 / 结果未知：说成「尚未执行检查」就抹掉了跑过这件事
        return line(f"已尝试 {st['inconclusive']} 项检查，但没有得到通过结论（未执行、已取消或结果未知）", "mv_orange")
    if st.get("stale"):
        return line(f"跑过的 {st['stale']} 项检查都在之后的代码改动之前，已过期，需要重新跑", "mv_orange")
    return line("尚未执行检查，没有验证证据", "mv_muted")


def evidence(sess) -> list:
    """每项检查最后一次的结论，和结果卡用同一套归并（effective_rows），两边对同一项检查不会说出不同的话；过期的
    照实标出。最上面是本会话还在跑的后台命令。没有记录就是空的，不编一条「通过」。"""
    try:
        _rows, latest = result_view.effective_rows(
            {"evidence": run_records.collect_evidence(getattr(sess, "verification", None))})
    except Exception:
        latest = []
    sid = getattr(sess, "current_session_id", None)
    try:
        running = [s for s in background.list_snapshots() if sid and s.get("running") and s.get("session_id") == sid]
    except Exception:
        running = []
    rows = []
    for snap in running:
        mins, secs = divmod(int(snap.get("elapsed_s") or 0), 60)
        rows.append((snap.get("command") or "", f"运行中 {mins} 分 {secs:02d} 秒", "mv_indigo"))
    for row in reversed(latest):         # 最近的在上
        name = row.get("command") or " ".join(x for x in (row.get("checker"), row.get("path")) if x) or "检查"
        label = row.get("label") or ""
        rows.append((name, f"{label}（已过期）", "mv_muted") if row.get("stale")
                    else (name, label, _EVIDENCE_COLORS.get(row.get("status"), "mv_muted")))
    return [{"name": one_line(name, 40), "label": label, "color": color} for name, label, color in rows]


class ChangedFiles:
    """这一轮写过的文件和此刻相对上次提交的增删行数：[(相对路径, 增, 删, 是不是新文件)]，说不出行数的是 None。

    行数要跑 git，按（工作区, 文件, 改动次数）记着，又写了文件才重算——面板每 2 秒刷新一次，不能每次都起进程。"""

    def __init__(self):
        self._key, self._rows = None, []

    def rows(self, sess, work) -> list:
        v = getattr(sess, "verification", None) or {}
        files = list(v.get("dirty_files") or [])
        if not files:
            return []
        key = (work, tuple(files), int(v.get("change_revision", 0) or 0))
        if key != self._key:
            from ..tools_git import diff_numstat
            stats = diff_numstat(work, files) or {}
            self._key, self._rows = key, [(f, *stats.get(f, (None, None, False))) for f in files]
        return self._rows


def missing_step(sess, n) -> tuple:
    """点了第 n 步、对话里却没有它的分段：(怎么说, 显示多久)。"""
    plan = list(getattr(sess, "current_plan", None) or [])
    if 0 < n <= len(plan) and plan[n - 1].get("status") == "pending":
        return f"第 {n} 步还没开始", 2500
    return "对话里没有这一步的分段（可能是在之前的会话里做的）", 3500
