"""「有事了就跑」的定时任务看什么：项目有没有新提交、某个文件夹里有没有新文件。只看、只比，不管跑（schedules.noticed）。

隔一会儿看一眼，不挂系统的文件监视：网络盘、同步盘上那个常常不响；这种活晚二十秒没关系。Git 直接读 .git 里的文件，不起进程（只有刚 reset 过才问一次 git 是往前还是往后）。
"""
import fnmatch
import os
import re
import subprocess

from . import win_rights

COMMIT, FILES = KINDS = ("commit", "files")
MOST, BRANCHES = 5000, 60                # 一个文件夹里最多看这么多；分支最多各记这么多个
_HALF = re.compile(r"^~\$|^\.|\.(?:tmp|temp|part|partial|crdownload|download|swp|lock)$", re.I)          # 还没写完的、临时的


class Blind(Exception):
    """看不了，原因可以直接给用户看。"""


def look(when, project):
    """现在的样子。看不了抛 Blind。commit：[在哪个分支, 到哪个提交, 上一步是什么操作]；files：{文件名: 大小和修改时间}。"""
    try:
        return _head(project) if when["repeat"] == COMMIT else _files(when["folder"], when.get("match") or "")
    except OSError as e:
        raise Blind(f"看不了：{e.strerror or e}") from e


# ── 新提交 ──

def _head(project) -> list:
    at = os.path.abspath(project)
    while not os.path.exists(os.path.join(at, ".git")):
        up = os.path.dirname(at)
        if up == at:
            raise Blind("这个项目不是 Git 仓库")
        at = up
    home = os.path.join(at, ".git")
    if os.path.isfile(home):                                                     # worktree、子模块：里面写着真的在哪
        home = os.path.normpath(os.path.join(at, _read(home).removeprefix("gitdir:").strip()))
    shared = os.path.join(home, "commondir")
    common = os.path.normpath(os.path.join(home, _read(shared))) if os.path.isfile(shared) else home
    head = _read(os.path.join(home, "HEAD"))
    if not head.startswith("ref:"):
        return ["", head, ""]                                                    # 不在分支上：变基到一半、二分查找
    ref = head[4:].strip()
    if ref == "refs/heads/.invalid":
        raise Blind("这个仓库用的是 reftable 格式，还看不了有没有新提交")
    log = os.path.join(common, "logs", ref)
    last = _read(log).rpartition("\n")[2].partition("\t")[2] if os.path.isfile(log) else ""
    for place in (home, common):
        if os.path.isfile(os.path.join(place, ref)):
            return [ref, _read(os.path.join(place, ref)), last]
    packed = os.path.join(common, "packed-refs")
    found = re.search(rf"^([0-9a-f]{{40,64}}) {re.escape(ref)}$", _read(packed), re.M) if os.path.isfile(packed) else None
    return [ref, found[1] if found else "", last]                                # 空：还一个提交都没有


def _read(path) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().strip()


# ── 新文件 ──

def _files(folder, match) -> dict:
    """只看这一层。空文件不算：浏览器下载时常先占一个空的。"""
    wants = [m.strip().lower() for m in re.split(r"[|;；,，]", match) if m.strip()]
    got = {}
    with os.scandir(folder) as entries:
        for e in entries:
            if _HALF.search(e.name) or wants and not any(fnmatch.fnmatchcase(e.name.lower(), w) for w in wants) or not e.is_file():
                continue
            try:
                s = os.stat(e.path)          # 不用 e.stat()：别的程序开着写时，目录里记的大小和时间一直不变
            except OSError:                  # 刚删掉
                continue
            if s.st_size:
                got[_name(e.name)] = _mark(s)
            if len(got) > MOST:
                raise Blind(f"里面超过 {MOST} 个文件，看不过来。写上只看哪些（*.pdf），或者换个文件夹")
    return got


def _name(name) -> str:
    return name.encode("utf-8", "replace").decode("utf-8")                       # 文件名里可能有半个字符，写不进 JSON


def _mark(s) -> str:
    return f"{s.st_size}:{s.st_mtime_ns}"


def writing(path) -> bool:
    """别的程序正开着写（还在拷、还在下）。只在 Windows 上看得出来。"""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k.CreateFileW(path, 0x80000000, 0x1 | 0x4, None, 3, 0, None)        # 要读、许别人读和删、不许别人写：有人正写着就打不开
    if handle in (None, wintypes.HANDLE(-1).value):
        return ctypes.get_last_error() in (32, 33)                               # 共享冲突、锁着
    k.CloseHandle(handle)
    return False


# ── 比 ──

def fits(when, seen) -> bool:
    """记着的样子是不是这一种的（手改坏了、以前的格式都不算）。"""
    return isinstance(seen, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in seen.items())


def first(when, now) -> dict:
    """刚开始看：记下现在的样子。"""
    return dict(now) if when["repeat"] == FILES else {now[0]: now[1]} if now[0] else {}


def news(when, seen, before, now, project=None) -> tuple[dict | None, str, bool]:
    """和记着的比：(以后记什么——不用动是 None, 有什么值得跑一趟的——说成给模型看的话, 是不是还有没落定的)。

    before：上一眼的样子，连着两眼一样才算数。文件一个一个看：有一个一直在写（日志），不能把别的也拖住。会碰磁盘。"""
    if when["repeat"] == COMMIT:
        ref, sha, last = now
        if not ref or seen.get(ref) == sha:
            return None, "", False
        if before != now:
            return None, "", True
        keep = dict([*((k, v) for k, v in seen.items() if k != ref), (ref, sha)][-BRANCHES:])          # 各分支分开记：切过去不算，切回来合并了算
        if ref not in seen or not sha or last.startswith("reset:") and not _ahead(project, seen[ref], sha):          # 头一次到这个分支；退回旧提交
            return keep, "", False
        return keep, f"{ref.removeprefix('refs/heads/')} 上有新提交：{seen[ref][:10] or '（以前没有提交）'} → {sha[:10]}", False
    changed = sorted(n for n in now if seen.get(n) != now[n])
    steady = [n for n in changed if (before or {}).get(n) == now[n]]
    ready = [n for i, n in enumerate(steady) if i >= 200 or not writing(os.path.join(when["folder"], n))]
    keep = {n: m for n, m in now.items() if seen.get(n) == m} | {n: seen[n] for n in changed if n in seen} | {n: now[n] for n in ready}
    said = f"{when['folder']} 里新增或改过 {len(ready)} 个文件：\n" + "\n".join(ready[:100]) + ("\n……" if len(ready) > 100 else "") if ready else ""
    return (keep if keep != seen else None), said, len(ready) < len(changed)


def _ahead(project, old, new) -> bool:
    """新的是不是从旧的往前走的：reset 到远端拿到的是新提交，reset 到以前的是退回去。"""
    try:
        return win_rights.git(["git", "merge-base", "--is-ancestor", old, new], cwd=project, stdin=subprocess.DEVNULL, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def marks(when, paths) -> dict:
    """任务自己写过的那几个文件里，在看着的文件夹里的：{文件名: 现在的样子，没了是 None}。会碰磁盘。"""
    got, folder = {}, os.path.normcase(os.path.realpath(when["folder"]))
    for p in paths:
        at, name = os.path.split(os.path.realpath(p))
        if os.path.normcase(at) == folder:
            try:
                got[_name(name)] = _mark(os.stat(p))
            except OSError:
                got[_name(name)] = None
    return got
