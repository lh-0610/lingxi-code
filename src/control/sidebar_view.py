"""侧栏此刻列什么：怎么分组、排什么序、哪组收着、露出几条、每一行右边是哪个标记，全算成数据。

Qt 侧栏（ui/sidebar.py）和网页侧栏（ui/web_sidebar.py）画的是同一份。标题、项目名、搜索摘要是用户、
模型和磁盘来的字，原样放在字段里，画的那边一律当纯文本。
"""
import os
import time
from datetime import datetime, timedelta

from .. import agent
from .. import projects as _projects
from .. import session as _session
from ..limits import SIDEBAR_GROUP_VISIBLE_INITIAL, SIDEBAR_GROUP_VISIBLE_STEP

# 知识库对话那一组的折叠键：它和编码「无项目」都没有项目路径，折叠、露出几条必须各记各的
# （含 \x00，绝不与任何真实项目路径相撞）。
RAG_FOLD_KEY = "\x00rag-workspace"


class SidebarState:
    """只关乎画面、不落盘的几样：哪些组收着、每组露出几条、搜索框里搜着什么。"""

    def __init__(self):
        self.collapsed = set()       # 收着的组
        self.collapsed_init = False  # 「除当前项目外默认收着」只在启动后第一次列的时候算一次
        self.visible = {}            # 组 → 露出几条
        self.gen_started = {}        # 会话 → 第一次看见它在生成是什么时候（悬停提示里的用时）
        self.query, self.results, self.pending = "", [], False

    def toggle(self, key):
        (self.collapsed.discard if key in self.collapsed else self.collapsed.add)(key)

    def show_more(self, key):
        self.visible[key] = self.visible.get(key, SIDEBAR_GROUP_VISIBLE_INITIAL) + SIDEBAR_GROUP_VISIBLE_STEP


def relative_time(iso: str, now=None) -> str:
    """会话行右侧的时间：刚刚 / N 分钟前 / 今天 HH:MM / 昨天 / M/D / YYYY/M/D。"""
    try:
        t = datetime.fromisoformat((iso or "").strip())
    except ValueError:
        return ""
    now = now or datetime.now()
    if t.tzinfo is not None and now.tzinfo is None:
        t = t.astimezone().replace(tzinfo=None)
    secs = (now - t).total_seconds()
    if secs < 60:
        return "刚刚"
    if secs < 3600 and t.date() == now.date():
        return f"{int(secs // 60)} 分钟前"
    if t.date() == now.date():
        return t.strftime("%H:%M")
    if t.date() == (now - timedelta(days=1)).date():
        return "昨天"
    if t.year == now.year:
        return f"{t.month}/{t.day}"
    return f"{t.year}/{t.month}/{t.day}"


def _recency(entry):
    """排序键：更新时间倒序；同刻按 id 倒序——id 是"年月日_时分秒_微秒"，同一时刻创建的会话也能得到
    与重启无关的稳定顺序。保存旧会话会刷新它的 updated，把它带回所在分组的近期位置。"""
    return entry.get("updated", ""), entry.get("id", "")


def describe(side: SidebarState) -> dict:
    """{"kind", "search": None 或搜索结果, "groups": [组, …]}。搜索时 groups 为空。"""
    # 按当前工作区（活动会话的 session_kind）过滤——两个工作区各显示各自会话，互不串。
    kind = "rag" if getattr(_session.get_active(), "session_kind", "code") == "rag" else "code"
    if side.query:
        return {"kind": kind, "search": _search(side), "groups": []}
    entries = sorted(agent.list_sessions("__all__", kind=kind), key=_recency, reverse=True)
    if kind == "rag":
        # 知识库工作区：扁平列表、独立标题，不做项目分组/项目节点。
        return {"kind": kind, "search": None, "groups": [
            _group(side, None, "知识库对话", entries, active=True, key=RAG_FOLD_KEY, section=True)]}

    grouped = {}  # path -> list[entry]
    for e in entries:
        grouped.setdefault(e.get("project"), []).append(e)
    # 项目列表（用户主动添加的，保持顺序）；不在列表里但有 session 的项目作为"游离项目"附加
    registered = _projects.list_projects()
    paths = [p["path"] for p in registered]
    orphans = [k for k in grouped if k and k not in paths]
    current = _projects.get_current()
    # 启动后首次渲染：除当前项目外的项目分组默认折叠（少干扰）。只做一次——之后
    # 用户手动展开/折叠的状态在本次会话里保留，不被后续刷新重置。
    if not side.collapsed_init:
        side.collapsed_init = True
        side.collapsed = {p for p in paths + orphans if p != current}

    # 注册项目 → 游离项目 → 无项目
    rows = [(p["path"], p["name"], True) for p in registered]
    rows += [(path, os.path.basename(path) or path, False) for path in orphans]
    rows.append((None, "无项目", False))
    return {"kind": kind, "search": None, "groups": [
        _group(side, path, name, grouped.get(path, []), active=(current == path), key=path, listed=listed)
        for path, name, listed in rows]}


def _group(side, path, name, entries, *, active, key, listed=False, section=False) -> dict:
    """一个分组。section（知识库对话）：不折叠的小标题。listed：登记过的项目，能从列表移除。"""
    collapsed = not section and key in side.collapsed
    view = {"key": key, "path": path, "name": name, "tip": path or ("知识库对话" if section else "无项目（全局工作区）"),
            "active": active, "current": bool(active and path), "listed": listed, "section": section,
            "collapsed": collapsed, "count": len(entries), "rows": [], "hidden": 0}
    if collapsed or not entries:
        return view
    shown = entries[:side.visible.get(key, SIDEBAR_GROUP_VISIBLE_INITIAL)]
    view["rows"] = [_row(side, e) for e in shown]
    view["hidden"] = len(entries) - len(shown)
    # 清掉已不再生成的会话的秒表起点（下次再生成重新计时）
    running = {r["id"] for r in view["rows"] if r["busy"]}
    side.gen_started = {k: v for k, v in side.gen_started.items() if k in running}
    return view


def _row(side, entry) -> dict:
    """一行会话。右侧只放一个标记：待确认 / 生成中 / 后台跑完未看 / 时间。

    「待确认」排在「生成中」前面：worker 停在那儿等你点的时候也还算在生成，先看生成的话就一直只有转圈，
    看不出它在等你。busy 是真在跑没跑（跑着不能删）。"""
    sid, live = entry["id"], _session.get(entry["id"])
    busy = live is not None and bool(live.is_generating)
    if live is not None and getattr(live, "pending_confirm", None):
        mark = "pending"
    elif busy:
        mark = "generating"
    elif live is not None and getattr(live, "needs_redraw", False):
        mark = "done"
    else:
        mark = ""
    updated = entry.get("updated") or ""
    return {"id": sid, "title": entry["title"], "current": sid == agent.current_session_id, "state": mark, "busy": busy,
            "started": side.gen_started.setdefault(sid, time.monotonic()) if busy else None,
            "time": relative_time(updated), "time_tip": updated.replace("T", " ")[:16]}


def _search(side) -> dict:
    """搜索结果：扁平列表，标题 + 「项目名 · 命中预览」。"""
    rows = []
    for r in ([] if side.pending else side.results):
        title, project = r.get("title") or "新对话", r.get("project")
        # 副行：命中预览（正文命中）或「标题命中」；跨项目时带上项目名帮助区分
        snippet = r.get("snippet") or ("标题命中" if r.get("match_in_title") else "")
        tag = os.path.basename(project) if project else "无项目"
        rows.append({"id": r["id"], "title": title, "current": r["id"] == agent.current_session_id,
                     "sub": f"{tag} · {snippet}" if snippet else tag, "sub_tip": snippet or title})
    return {"note": "搜索中…" if side.pending else "" if rows else "无匹配会话", "rows": rows}


def running_commands() -> tuple:
    """底栏「后台任务」：(在跑几个, 悬停说明)。读后台注册表（加锁拷快照），很便宜。"""
    try:
        from .. import background
        n = sum(1 for s in background.list_snapshots() if s.get("running") is True)
    except Exception:
        n = 0
    return n, (f"{n} 个后台命令运行中 · " if n else "") + "查看本次启动的后台命令、输出和停止结果"

