"""项目（工作区）管理。

每条会话可以归属一个"项目"（用户选的本地文件夹路径）。侧边栏顶部的项目切换器
让用户在不同项目间切换，会话列表会过滤为当前项目的会话。

存储：chat_memory/projects.json
  {
    "current": "D:/myproject" | null,    # null = 无项目（全局）
    "projects": [
      {"path": "D:/myproject", "name": "myproject", "extra": ["D:/myproject-api"]},   # extra 可以没有
      ...
    ]
  }
"""
import json
import os
import threading

from . import paths as _paths
from .paths import logger, memory_dir, projects_file

# 串行化所有 projects.json 读写。用 RLock：set_current/add_project/remove_project
# 整体持锁做"读-改-写"，内部还会再调持锁的 _load/_save——RLock 可重入不自死锁。
# 防多线程（主线程切项目 / 侧栏增删 / worker 读取）交错导致丢更新。
_LOCK = threading.RLock()


def _load(for_write: bool = False) -> dict:
    """读取 projects.json。
      文件不存在            → 返回空结构；
      JSON 损坏            → 当可重建，返回空（后续写会覆盖坏文件）；
      瞬时 IO 错（占用/权限）→ for_write=True 时【抛出】，绝不返回空让 _save 清空真实数据；
                              纯读（for_write=False）时返回空，避免读路径因瞬时错误崩 UI。
    """
    with _LOCK:
        path = projects_file()
        if not os.path.exists(path):
            return {"current": None, "projects": []}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            # 损坏（JSON 语法错 或 非法 UTF-8 字节）。
            if for_write:
                # 写路径：先把坏文件备份成 .corrupt 再按空重建（留一份可人工恢复）。
                # 【备份失败则中止】——绝不在没留底的情况下用空数据覆盖唯一的副本，
                # 否则 .corrupt 没写成、原文件又被 os.replace 覆盖，损坏但可能可救的数据永久丢失。
                try:
                    import shutil
                    shutil.copy2(path, path + ".corrupt")
                    logger.warning(f"projects.json 损坏，已备份到 {path}.corrupt 后重建: {e}")
                except OSError as be:
                    logger.error(f"projects.json 损坏且备份失败，中止写以防永久丢数据: {be}")
                    raise   # 抛 OSError → 写操作调用方 return False，不覆盖原文件
            else:
                logger.warning(f"projects.json 解析失败，按空处理: {e}")
            return {"current": None, "projects": []}
        except OSError as e:
            logger.warning(f"projects.json 读取失败（瞬时）: {e}")
            if for_write:
                raise
            return {"current": None, "projects": []}


def _save(data: dict) -> bool:
    """原子写 projects.json。成功 True / 失败 False——调用方据此报成败，
    不能写失败还报成功（否则用户重启后改动丢失却毫不知情）。"""
    with _LOCK:
        # 临时文件名带 PID，降低多实例并发写时互撞概率
        tmp = projects_file() + f".{os.getpid()}.tmp"
        try:
            os.makedirs(memory_dir(), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, projects_file())   # 原子替换，崩溃不留半截 JSON
            return True
        except Exception as e:
            logger.warning(f"保存 projects.json 失败: {e}")
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)             # 清理残留临时文件
            except OSError:
                pass
            return False


def list_projects() -> list[dict]:
    """返回项目列表，每个 {path, name}。"""
    return _load().get("projects", [])


def get_current() -> str | None:
    """返回当前项目根路径；None 表示"无项目（全局）"。"""
    return _load().get("current")


def set_current(path: str | None) -> bool:
    """切换当前项目。None = 无项目（全局）。返回是否持久化成功。"""
    with _LOCK:
        try:
            data = _load(for_write=True)
        except OSError:
            logger.warning(f"切换项目中止：读取 projects.json 失败（瞬时），不冒清空风险: {path}")
            return False
        data["current"] = path
        ok = _save(data)
    if ok:
        logger.info(f"切换项目: {path or '无项目（全局）'}")
    else:
        logger.warning(f"切换项目未能持久化（磁盘/权限问题）: {path}")
    return ok


def add_project(path: str, name: str | None = None) -> bool:
    """添加新项目；同路径已存在则跳过。返回 True 仅当确实新增【且持久化成功】。"""
    if not path or not os.path.isdir(path):
        logger.warning(f"项目路径无效: {path}")
        return False
    path = os.path.normpath(path).replace("\\", "/")
    with _LOCK:
        try:
            data = _load(for_write=True)
        except OSError:
            logger.warning(f"添加项目中止：读取 projects.json 失败（瞬时）: {path}")
            return False
        for p in data.get("projects", []):
            if p["path"] == path:
                return False  # 已存在
        if not name:
            name = os.path.basename(path) or path
        data.setdefault("projects", []).append({"path": path, "name": name})
        if not _save(data):
            logger.warning(f"添加项目未能持久化（磁盘/权限问题）: {path}")
            return False
    logger.info(f"添加项目: {name} ({path})")
    return True


def remove_project(path: str) -> bool:
    """从列表移除项目。如果当前项目正好被移除，会回退到无项目。
    返回 True 仅当确实移除【且持久化成功】。"""
    if not path:
        return False
    with _LOCK:
        try:
            data = _load(for_write=True)
        except OSError:
            logger.warning(f"移除项目中止：读取 projects.json 失败（瞬时）: {path}")
            return False
        before = len(data.get("projects", []))
        data["projects"] = [p for p in data.get("projects", []) if p["path"] != path]
        if data.get("current") == path:
            data["current"] = None
        after = len(data["projects"])
        if before == after:
            return False
        if not _save(data):
            logger.warning(f"移除项目未能持久化（磁盘/权限问题）: {path}")
            return False
    logger.info(f"移除项目: {path}")
    return True


# ── 附加目录：一个项目除了自己的文件夹，还算「项目内」的几个文件夹 ──
#
# 前端、后端分两个文件夹时用。算「项目内」就少问很多次，所以**只有用户能加**（界面、命令行）：
# 没有工具能改这份名单，也不从项目自带的文件里读——不然打开别人的仓库，它自己就能把免确认的范围扩出去。

EXTRA_MAX = 5


def _same(a, b) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def _under(path, root) -> bool:
    """path 就是 root，或者在它里面。都是 realpath。"""
    p, r = os.path.normcase(path), os.path.normcase(root)
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def _off_limits(real: str) -> str:
    """这个文件夹（realpath）不能当附加目录的原因；可以就返回空串。"""
    if os.path.dirname(real) == real:
        return "不能加整个盘，选里面具体的文件夹"
    env = os.environ
    home = os.path.realpath(os.path.expanduser("~"))
    if _under(home, real):
        return "范围太大：你的用户文件夹整个在里面，选具体的文件夹"
    for name in ("APPDATA", "LOCALAPPDATA"):
        if env.get(name) and _under(os.path.realpath(env[name]), real):
            return "范围太大：所有程序的数据都在里面，选具体的文件夹"
    for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
        at = os.path.realpath(env[name]) if env.get(name) else ""
        if at and (_under(real, at) or _under(at, real)):
            return "这是系统或程序的文件夹，不能加"
    # 灵犀自己的权限规则、钩子、会话、配置：能随便改它们，等于能给自己放行
    for own in (memory_dir(), _paths.LOG_DIR, _paths.CONFIG_PATH):
        own = os.path.realpath(own)
        if _under(real, own) or _under(own, real):
            return "灵犀自己的设置和会话在里面，不能加"
    return ""


def extra_dirs(project: str | None) -> list[str]:
    """这个项目存着的附加目录，现在能不能用不管。路径怎么写都认（命令行给的是反斜杠）。"""
    at = os.path.normpath(project) if project else ""
    found = next((p for p in list_projects() if at and _same(os.path.normpath(p.get("path") or ""), at)), None)
    extra = (found or {}).get("extra")
    return [p for p in extra if isinstance(p, str) and p] if isinstance(extra, list) else []


def usable_root(path: str) -> str:
    """存着的这个附加目录现在能用：返回它的 realpath；不能用返回空串。

    存的就是当时的 realpath。现在解析出来不一样，说明它（或上层）被换成了链接，指到了用户没点过头的地方。"""
    want = os.path.normpath(path)
    try:
        real = os.path.realpath(want)
        ok = os.path.isdir(real) and _same(real, want) and not _off_limits(real)
    except OSError:
        return ""
    return real if ok else ""


def extra_roots(project: str | None) -> list[str]:
    """这个项目现在能用的附加目录（realpath）。没了的、被换掉的不在里面。"""
    return [real for p in extra_dirs(project) if (real := usable_root(p))][:EXTRA_MAX]


def extra_dir_problem(project: str, path: str, others=None) -> str:
    """path 不能加给 project 的原因；可以就返回空串。others：已经加了的，不给就看存着的。"""
    try:
        real = os.path.realpath(path) if path else ""
        if not real or not os.path.isdir(real):
            return "这个文件夹不存在"
        main = os.path.realpath(project)
    except OSError as e:
        return f"打不开这个文件夹：{e}"
    if why := _off_limits(real):
        return why
    if _under(real, main):
        return "它已经在项目里了，不用加"
    if _under(main, real):
        return "它把当前项目整个包在里面，直接把它设成项目就行"
    others = extra_dirs(project) if others is None else others
    for other in others:
        at = os.path.normpath(other)
        if _under(real, at):
            return "已经加过了" if _same(real, at) else f"它已经在加过的 {other} 里面"
        if _under(at, real):
            return f"它把加过的 {other} 包在里面，先移除那个"
    if len(others) >= EXTRA_MAX:
        return f"最多加 {EXTRA_MAX} 个"
    return ""


def add_extra_dir(project: str, path: str) -> str:
    """给项目加一个附加目录。返回没加成的原因，加上了是空串。**只由用户的操作调。**"""
    with _LOCK:
        if why := extra_dir_problem(project, path):
            return why
        try:
            data = _load(for_write=True)
        except OSError:
            return "项目列表这会儿读不出来，再试一次"
        entry = next((p for p in data.get("projects", []) if p.get("path") == project), None)
        if entry is None:
            return "当前项目不在项目列表里"
        real = os.path.realpath(path).replace("\\", "/")
        entry["extra"] = [*extra_dirs(project), real]
        if not _save(data):
            return "没存上（磁盘或权限问题）"
    logger.info(f"加附加目录: {real} → {project}")
    return ""


def remove_extra_dir(project: str, path: str) -> bool:
    """把附加目录从名单里拿掉，不动磁盘上的东西。返回真的拿掉了而且存上了没有。"""
    with _LOCK:
        try:
            data = _load(for_write=True)
        except OSError:
            return False
        entry = next((p for p in data.get("projects", []) if p.get("path") == project), None)
        kept = [p for p in extra_dirs(project) if p != path]
        if entry is None or len(kept) == len(extra_dirs(project)):
            return False
        entry["extra"] = kept
        if not _save(data):
            return False
    logger.info(f"移除附加目录: {path} ← {project}")
    return True


def get_current_name() -> str:
    """显示用：当前项目名（无项目时返回"无项目"）。"""
    path = get_current()
    if not path:
        return "无项目（全局）"
    for p in list_projects():
        if p["path"] == path:
            return p["name"]
    return os.path.basename(path) or path
