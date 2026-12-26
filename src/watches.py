"""「有事了就跑」的定时任务看什么：项目有没有新提交、某个文件夹里有没有新文件。只看、只比，不管跑（schedules.noticed）。

隔一会儿看一眼，不挂系统的文件监视：网络盘、同步盘上那个常常不响；这种活晚二十秒没关系。Git 直接读 .git 里的文件，不起进程。
"""
import fnmatch
import os
import re

COMMIT, FILES = KINDS = ("commit", "files")
MOST = 5000                              # 一个文件夹里最多看这么多
_HALF = re.compile(r"^~\$|^\.|\.(?:tmp|temp|part|partial|crdownload|download|swp|lock)$", re.I)          # 还没写完的、临时的


def look(when, project):
    """现在的样子，存得进 JSON。看不了（文件夹没了、不是 Git 仓库、东西太多）返回 None。"""
    try:
        return _head(project) if when["repeat"] == COMMIT else _files(when["folder"], when.get("match") or "")
    except (OSError, ValueError):
        return None


def _head(project):
    """[在哪个分支上, 到哪个提交]。"""
    at = os.path.abspath(project)
    while not os.path.exists(os.path.join(at, ".git")):
        up = os.path.dirname(at)
        if up == at:
            return None
        at = up
    home = os.path.join(at, ".git")
    if os.path.isfile(home):                                                     # worktree、子模块：里面写着真的在哪
        home = os.path.normpath(os.path.join(at, _read(home).removeprefix("gitdir:").strip()))
    shared = os.path.join(home, "commondir")
    common = os.path.normpath(os.path.join(home, _read(shared))) if os.path.isfile(shared) else home
    head = _read(os.path.join(home, "HEAD"))
    if not head.startswith("ref:"):
        return ["", head]
    ref = head[4:].strip()
    for place in (home, common):
        if os.path.isfile(os.path.join(place, ref)):
            return [ref, _read(os.path.join(place, ref))]
    packed = os.path.join(common, "packed-refs")
    found = re.search(rf"^([0-9a-f]{{40,64}}) {re.escape(ref)}$", _read(packed), re.M) if os.path.isfile(packed) else None
    return [ref, found[1] if found else ""]                                      # 空：还一个提交都没有


def _read(path) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().strip()


def _files(folder, match):
    """{文件名: 大小和修改时间}。只看这一层。"""
    wants = [m.strip().lower() for m in re.split(r"[|;；,，]", match) if m.strip()]
    got = {}
    with os.scandir(folder) as entries:
        for e in entries:
            if _HALF.search(e.name) or wants and not any(fnmatch.fnmatchcase(e.name.lower(), w) for w in wants) or not e.is_file():
                continue
            if len(got) >= MOST:
                raise ValueError("文件太多")
            s = e.stat()
            got[e.name] = f"{s.st_size}:{s.st_mtime_ns}"
    return got


def news(when, old, new) -> str:
    """从 old 到 new 有什么值得跑一趟的，说成给模型看的话；没有是空串。"""
    if when["repeat"] == COMMIT:
        if old[0] != new[0] or not new[1]:                                       # 换了分支，不是有了新提交
            return ""
        return f"{new[0].removeprefix('refs/heads/') or '现在这个位置'} 上有新提交：{old[1][:10] or '（以前没有提交）'} → {new[1][:10]}"
    names = sorted(n for n in new if old.get(n) != new[n])
    if not names:                                                                # 只是删了几个
        return ""
    return f"{when['folder']} 里新增或改过 {len(names)} 个文件：\n" + "\n".join(names[:100]) + ("\n……" if len(names) > 100 else "")
