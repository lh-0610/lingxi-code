"""「后台任务」页：列什么、每条什么状态、能不能停，以及停一条命令的先后。数据全取自 background 的快照。

这是用户自己打开的应用级入口，管得到本次启动的所有后台命令；模型的工具仍只管自己会话的。
命令、输出、路径、错误都是不可信的字，画的那边一律当纯文本。颜色给的是主题里的键。
"""
import threading

from langchain_core.messages import HumanMessage

from .. import agent_watch, background
from .. import session as _session

NOTE_MAX = 160           # 停止的回执最多显示这么多字，完整的在悬停提示里
_BADGES = {"badge_warn_text": "badge_warn_bg", "badge_done_text": "badge_done_bg",
           "badge_run_text": "think_on_bg", "text_dim": "sidebar_bg"}


def process_status(snap, *, busy=False):
    """只报告主进程事实；正常退出不等于代码验证或任务完成。"""
    if snap.get("kind") == "agent":
        if snap["running"]:
            return ("正在停下" if snap["stop_requested"] else snap["doing"]), "badge_run_text"
        return snap["end"][:40], "badge_done_text" if snap["end"].startswith("跑完了") else "text_dim" if snap["end"].startswith("停下了") else "badge_warn_text"
    running = snap.get("running")
    if running is None:
        return "状态未知", "badge_warn_text"
    if running is False:
        if snap.get("end_kind") == background.END_STOPPED:
            return "主进程已退出（停止请求后）", "text_dim"
        if snap.get("exit_code") == 0:
            return "主进程正常退出", "badge_done_text"
        if snap.get("exit_code") is None:
            return "主进程已退出（退出码未知）", "badge_warn_text"
        return "主进程异常退出", "badge_warn_text"
    if busy or snap.get("stop_in_progress"):
        return "停止中，尚未确认退出", "badge_warn_text"
    if snap.get("stop_error"):
        return "停止未确认，仍在运行", "badge_warn_text"
    if snap.get("stop_dispatched"):
        return "已请求停止，仍在运行", "badge_warn_text"
    return "运行中", "badge_run_text"


def output_notes(snap):
    if snap.get("kind") == "agent":
        return "它一路做了什么：说的话、调的工具（→）、工具回的开头。它自己的报告会交给派它的那个对话。"
    notes = []
    if snap.get("output_truncated"):
        notes.append(f"仅保留最新输出；较早的 {snap.get('output_dropped_chars', 0):,} "
                     "字符已从缓冲区丢弃，无法补读。")
    if snap.get("read_error"):
        notes.append("输出读取失败（已读内容仍保留）：" + snap["read_error"])
    elif not snap.get("output_complete"):
        notes.append("输出仍在读取，当前内容可能不完整。")
    elif not snap.get("output_tail"):
        notes.append("未捕获到输出。")
    for field, label in (("process_error", "无法核对主进程状态"),
                         ("stop_error", "停止问题"), ("tree_error", "进程树请求问题")):
        if snap.get(field):
            notes.append(f"{label}：{snap[field]}")
    return "\n".join(notes)


def owner_session(snap):
    """发起这条命令的会话；已经关掉、重置或装载了别的对话时没有。

    按 owner_id 找而不是 session_key：新会话第一次存盘会把 key 从 _new_N 换成正式 id，
    owner_id 存盘不变，重置 / 装载另一个对话时才换——正好不会把旧命令标成新对话。"""
    owner = snap.get("owner_id")
    return next((s for s in _session.live_sessions() if s.background_owner_id == owner), None)


def source(snap) -> str:
    """「会话 · 标题」。标题和侧栏一致：有标题用标题，没有就用第一句用户消息；会话不在了才写编号，那个用户认不出。"""
    sess, title = owner_session(snap), ""
    if sess is not None:
        title = sess.current_session_title or next(
            (" ".join(m.content.split())[:30] for m in list(sess.chat_history or [])
             if isinstance(m, HumanMessage) and isinstance(m.content, str)), "")
    return f"{'子 Agent' if snap.get('is_subagent') else '会话'} · {title or snap['session_id']}"


class BackgroundDesk:
    """一个「后台任务」页背后的状态：看着哪一条、哪几条正在停、停了怎么说。

    **停哪一条在点下去那一刻就定了**：按编号重新核对、按编号停、回执也只记到那个编号上。之后切会话、换筛选、
    选了别的、关了页面，都不会让它落到别的命令上。"""

    def __init__(self, deliver):
        """deliver(编号, 结果)：停完了，从停止线程里调。由界面切回自己的线程再交给 `stopped`；
        界面已经没了就让它抛 RuntimeError，停止本身照样做完。"""
        self._deliver = deliver
        self.mine = False            # 只看当前会话的
        self.snapshots = {}          # 编号 → 快照，新启动的在前
        self.selected = None
        self.busy = set()
        self.feedback = {}           # 编号 → 停止的回执
        self.error = ""              # 上次刷新失败的原因：列着的是旧数据，不许据此停

    def refresh(self) -> bool:
        owner = _session.get_active().background_owner_id if self.mine else None
        try:
            snaps = background.list_snapshots(owner_id=owner) + agent_watch.snapshots(owner)
        except Exception as exc:
            self.error = f"刷新失败，以下为旧数据：{type(exc).__name__}: {exc}"
            return False
        self.error = ""
        self.snapshots = {s["bg_id"]: s for s in sorted(snaps, key=lambda s: s["started_at"], reverse=True)}
        # 只留还列着的、正选着的那条的回执，不攒一份没有上限的历史
        self.feedback = {k: v for k, v in self.feedback.items() if k in self.snapshots or k == self.selected}
        return True

    # ── 画什么 ──

    def running(self) -> int:
        return sum(s["running"] is True for s in self.snapshots.values())

    def counts(self) -> str:
        states = [s["running"] for s in self.snapshots.values()]
        unknown = states.count(None)
        return (f"{len(states)} 个任务    {states.count(True)} 运行中    {states.count(False)} 已退出"
                + (f"    {unknown} 状态未知" if unknown else ""))

    def empty_note(self) -> str:
        if self.snapshots:
            return ""
        return ("当前会话没有后台任务，可切换到“全部会话”查看其他来源。" if self.mine
                else "还没有后台任务。灵犀在后台跑的命令、派出去的子 Agent，都会列在这里。")

    def rows(self) -> list:
        out = []
        for bg_id, s in self.snapshots.items():
            status, color = process_status(s, busy=bg_id in self.busy)
            where, project = source(s), s.get("project") or "无项目"
            code = "—" if s["exit_code"] is None else str(s["exit_code"])
            out.append({"id": bg_id, "command": " ".join(s["command"].split())[:250], "status": status, "color": color,
                        "badge": _BADGES[color], "source": where, "project": project, "elapsed": f"{s['elapsed_s']} s", "code": code,
                        "full": s["command"][:2000], "about": f"\n来源：{where}\n项目：{project}\n退出码：{code}"})
        return out

    def detail(self) -> dict:
        """选中的那一条。没选、或者选的已经不在列表里：id 是空的，什么都不能点。"""
        bg_id = self.selected
        s, feedback = self.snapshots.get(bg_id), self.feedback.get(bg_id, "")
        view = {"id": "", "title": "该任务不在当前列表中" if bg_id else "选择任务以查看输出", "command": "", "cwd": "", "info": "",
                "feedback": feedback if len(feedback) <= NOTE_MAX else feedback[:NOTE_MAX] + "…（悬停查看完整回执）", "receipt": feedback,
                "stop": "停止此任务", "can_stop": False, "url": "", "warn": True,
                "note": "记录可能已被清理或不属于当前筛选范围；不能据此判断进程是否退出。" if bg_id else ""}
        if s is None:
            return view
        busy = bg_id in self.busy or bool(s.get("stop_in_progress"))
        # 停过但没停下来才叫「重试停止」；已经退出了按钮只是灰着，不再提示重试
        retry = s.get("stop_requested") and s["running"] is not False
        cwd = s.get("cwd") or "未知"
        if s.get("kind") == "agent":
            from ..models import MODEL_LIST
            model = MODEL_LIST[s["model"]][0] if s["model"] < len(MODEL_LIST) else "未知"
            return view | {
                "id": bg_id, "title": process_status(s)[0], "command": s["command"], "cwd": f"在哪干活：{cwd}", "warn": False, "note": output_notes(s),
                "info": f"要做的：{s['command']}\n派它的：{source(s)}\n模型：{model}\n项目：{s.get('project') or '无项目'}\n在哪干活：{cwd}\n开始：{s['started_iso']}   编号：{bg_id}"
                        + (f"\n结果：{s['end']}" if s["end"] else ""),
                "stop": "停止中…" if s["stop_requested"] and s["running"] else "停止这个子 Agent", "can_stop": s["running"] and not s["stop_requested"] and not self.error}
        return view | {
            "id": bg_id, "title": process_status(s, busy=bg_id in self.busy)[0], "command": s["command"], "cwd": f"工作目录：{cwd}",
            "info": (f"命令：{s['command']}\n来源：{source(s)}（会话 id：{s['session_id']}）\n"
                     f"项目：{s.get('project') or '无项目'}\n工作目录：{cwd}\n"
                     f"开始：{s['started_iso']}   后台 id：{bg_id}\n"
                     f"运行 id：{s.get('run_id') or '未记录'}   任务 id：{s.get('task_id') or '未建立'}"),
            "stop": "停止中…" if busy else "重试停止" if retry else "停止此任务",
            "can_stop": s["running"] is not False and not busy and not self.error,
            "url": background.dev_server_url(s), "note": output_notes(s),
            "warn": any(s.get(k) for k in ("output_truncated", "read_error", "process_error", "stop_error", "tree_error"))}

    def output(self) -> str:
        s = self.snapshots.get(self.selected)
        if s is not None and s.get("kind") == "agent":
            return agent_watch.transcript(self.selected)
        return "" if s is None else "".join(s["output_tail"])

    # ── 停 ──

    def stop(self, bg_id) -> bool:
        """停这一条。返回 False：它已经退出、不在了或者正停着，没有请求停止，界面重新取一遍快照。"""
        if not bg_id or bg_id in self.busy or self.error:
            return True
        if (self.snapshots.get(bg_id) or {}).get("kind") == "agent":
            alive = agent_watch.stop(bg_id)
            self.feedback[bg_id] = "已请它停下，做完手上这一步就停。" if alive else ""
            return False                 # 状态变了，重新取一遍
        # 点击时重新核对，不用上次刷新的状态；管理器停之前还会再核对一次
        try:
            snap = background.get_snapshot(bg_id)
        except Exception as exc:
            self.feedback[bg_id] = f"无法核对任务，未请求停止：{type(exc).__name__}: {exc}"
            return True
        if snap is None or snap["running"] is False or snap.get("stop_in_progress"):
            return False
        self.busy.add(bg_id)
        self.feedback[bg_id] = "正在请求停止并核对主进程退出…"
        try:
            threading.Thread(target=_stop, args=(bg_id, self._deliver), name=f"bg-stop-{bg_id}", daemon=True).start()
        except Exception as exc:
            self.stopped(bg_id, {"found": True, "confirmed": False, "stop_error": f"无法启动停止线程：{exc}"})
            return False
        return True

    def stopped(self, bg_id, result):
        self.busy.discard(bg_id)
        if not result.get("found"):
            note = "任务记录已不在管理器中，无法核对停止结果。"
        elif result.get("confirmed"):
            note = "已确认主进程退出。"
        else:
            note = "尚未确认主进程退出，可刷新或重试。"
        self.feedback[bg_id] = " ".join([note, *(result[k] for k in ("stop_error", "tree_error") if result.get(k))])


def _stop(bg_id, deliver):
    # 不拿着页面或会话：界面换了、关了，也只停这一条
    try:
        result = background.stop(bg_id, wait_timeout=5.0)
    except Exception as exc:
        result = {"found": True, "confirmed": False, "stop_error": f"{type(exc).__name__}: {exc}"}
    try:
        deliver(bg_id, result)
    except RuntimeError:
        pass                         # 页面随窗口销毁了；停止已经做完，状态仍由 background 管
