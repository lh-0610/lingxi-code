"""模型跑的命令不带管理员权限（Windows）。

有的电脑关了 UAC，或者用户「以管理员身份运行」了灵犀：这时灵犀起的每个程序都是管理员，模型写错一条命令，系统目录、系统服务、
整个注册表都改得了。所以会跑模型写的、项目里的代码的——命令、测试、检查、笔记本、git（会跑钩子和仓库配置里的程序）、钩子、语言服务器、
Claude Code——都去掉管理员权限再起：和用户平常双击打开的程序一样，自己的文件照样能动，系统的动不了。命令里自己写「以管理员身份运行」
（RunAs）、经 WMI 绕、建最高权限的计划任务，都拿不回来（2026-12-26 在关了 UAC 的电脑上实测）。灵犀自己没带管理员权限时，这里什么都不做。

**拦的是写错，不是存心，也不是沙箱**：用户自己的文件照样删得到（那部分靠确认卡），灵犀自己的程序和设置也是用户的文件，改了它们，下次就是
灵犀在跑。真要管理员的（装软件、改系统设置），run_command 写 admin=True，每次都弹卡，什么模式都问（permission_modes.KIND_ADMIN）。

起进程用的还是 subprocess 自己的代码，只把最后那一下 CreateProcess 换成「用这个令牌起」：管道、引号、哪些句柄传下去、不弹窗都照旧。
令牌做不出来就照原样起、记一笔：命令跑不了比多带权限更碍事。
"""
from __future__ import annotations

import contextlib
import ctypes
import getpass
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import uuid
from ctypes import wintypes as w

from .paths import logger

ADMINS, USER_LEVEL = "S-1-5-32-544", "S-1-16-8192"           # 管理员组；「中」完整性，平常的程序就是这个
_lock = threading.Lock()
_made = None                     # 做好的令牌；False 是做不出来


def elevated() -> bool:
    """灵犀自己是不是带着管理员权限。"""
    return sys.platform == "win32" and _elevated()


def dropping() -> bool:
    """起命令时要不要去掉管理员权限。"""
    from . import config
    return elevated() and config.COMMANDS_DROP_ADMIN and _token() is not None


def popen(*args, **kw) -> subprocess.Popen:
    """同 subprocess.Popen。"""
    return (_Popen if dropping() else subprocess.Popen)(*args, **kw)


def run(*args, **kw) -> subprocess.CompletedProcess:
    """同 subprocess.run。"""
    return (_run if dropping() else subprocess.run)(*args, **kw)


def git(cmd, **kw) -> subprocess.CompletedProcess:
    """灵犀自己在项目里跑的 git，同 subprocess.run。它会照仓库的配置跑别的程序（钩子、过滤器、fsmonitor），那些模型的命令都改得了。"""
    kw["env"] = git_env(kw.get("env"), kw.get("cwd"))
    return run(cmd, **kw)


@contextlib.contextmanager
def workdir(prefix: str):
    """灵犀建好、交给去掉权限的程序用的临时文件夹。不能用 tempfile.TemporaryDirectory / mkdtemp：新版 Python 建的只给管理员和「归谁的那个」，
    「以管理员身份运行」时新文件归管理员组，去掉权限的程序就进不去了。"""
    path = os.path.join(tempfile.gettempdir(), prefix + uuid.uuid4().hex)
    os.mkdir(path)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def env_for(env: dict | None, *folders) -> dict | None:
    """跑命令、跑测试的环境变量：git 认归管理员组的仓库，pytest 换个进得去的临时文件夹。没什么要加的原样还回去（None 就是 None：照原样继承）。"""
    env = git_env(env, *folders)
    if not dropping() or "PYTEST_DEBUG_TEMPROOT" in (os.environ if env is None else env):
        return env
    try:
        kept = os.path.join(tempfile.gettempdir(), f"pytest-of-{getpass.getuser()}")
        if _owner(kept) != ADMINS:
            return env
        # 以前带着管理员权限跑测试时建的：只给管理员，去掉以后进不去，用 tmp_path 的测试会全部失败
        ours = os.path.join(tempfile.gettempdir(), "lingxi_pytest")
        os.makedirs(ours, exist_ok=True)
    except (OSError, KeyError, ImportError):                 # 认不出用户名、建不了：照旧
        return env
    return {**(_as_it_is() if env is None else env), "PYTEST_DEBUG_TEMPROOT": ours}


def git_env(env: dict | None, *folders) -> dict | None:
    """归「管理员组」的仓库，git 只让管理员用（dubious ownership）。灵犀自己（管理员）本来就用得了的这几个——所在的仓库、它的子模块和
    别的 worktree——写明信任，别的不管。没什么要加的原样还回去。"""
    if not dropping():
        return env
    try:
        roots = {at: None for f in folders if f and (repo := _repo(f)) for at in _family(repo)}
        roots = [r for r in roots if any(_owner(p) == ADMINS for p in (r, os.path.join(r, ".git"), _git_dir(r)))]
    except (OSError, ValueError) as e:                       # 坏掉的 .git 里什么都有：算不出来就不加，命令照跑
        logger.info(f"算不出要信任哪些仓库：{e}")
        return env
    if not roots:
        return env
    given = _as_it_is() if env is None else env
    # 已经有的那个名字可能是另一种大小写（git_config_count）：接着它数、写回它，不另添一个让系统去挑
    count = next((k for k in given if k.upper() == "GIT_CONFIG_COUNT"), "GIT_CONFIG_COUNT")
    try:
        n = max(0, int(given.get(count) or 0))
    except ValueError:
        return env
    out = {**given, count: str(n + len(roots))}
    for i, r in enumerate(roots, n):
        out |= {f"GIT_CONFIG_KEY_{i}": "safe.directory", f"GIT_CONFIG_VALUE_{i}": r.replace("\\", "/")}
    return out


# 命令没做成、像是缺管理员权限时打的字（中英文系统）。740：程序自己写明了要管理员；1314：建符号链接这类要特权的
_DENIED = re.compile(r"拒绝访问|访问被拒绝|需要提升|没有足够的权限|所需的特权|管理权限|以管理员身份|Access (?:to .{1,300} )?is denied|required privilege|requires elevation|"
                     r"(?:run as|as an?|requires?) administrator|\bEACCES\b|\bEPERM\b|WinError (?:5|740|1314)\b|Permission denied(?! *\(| to\b|, please)", re.I)


_DUBIOUS = re.compile(r"dubious ownership in repository at '([A-Za-z]:[\\/][^'\r\n]{0,600})'")


def dubious_note(output: str) -> str:
    """去掉管理员权限的 git 不认某个仓库（dubious ownership）、而那个文件夹确实归「管理员组」时，补一句为什么、怎么办。不是这回事返回空串。

    项目所在的仓库、它的子模块和别的 worktree 已经写明信任了（git_env）。落到这句话的是别处的：远端写的是本机的一个文件夹、更里面一层的
    子模块……这台机器关着 UAC 的话，用户平常建的仓库都归管理员组，往本机的远端一推就是它。git 自己的话里说「当前用户不是它的主人」——
    用户明明是管理员，看不懂。信不信那个文件夹由用户定，这里不替他加（2027-01-02 按真实的启动方式跑全量查出来的）。
    只认写着盘符的本机路径：这句话是命令的输出，里面写一个网络路径，不能就去连那台主机看它归谁。"""
    if not dropping():
        return ""
    found = _DUBIOUS.search(output if len(output) <= 400_000 else output[:200_000] + output[-200_000:])
    if not found or _owner(found[1]) != ADMINS:
        return ""
    return (f"\n（这条 git 是去掉管理员权限跑的：{found[1]} 归「管理员组」，不带管理员权限的 git 不认它。项目自己的仓库灵犀已经写明信任了，"
            f"这个是别处的，信不信由用户定——请用户运行一次 git config --global --add safe.directory \"{found[1]}\" 再试；"
            "或者用 run_command 带 admin=True 跑同一条 git 命令，会先问用户。）")


def denied_note(output: str, how="确实是要改系统的东西、装软件，再用 admin=True 重跑，会先问用户") -> str:
    """没做成、输出里有「拒绝访问」这类话时，给模型补一句。只说可能，不说死：文件正被占着也是这句话。output 给没截过的。
    git 不认归管理员组的仓库是另一回事，有它就只说它（dubious_note）。"""
    if not dropping():
        return ""
    if note := dubious_note(output):
        return note
    if len(output) > 400_000:
        output = output[:200_000] + output[-200_000:]
    # PowerShell 按窗口宽度折行，会从「访问被」中间断开：把各行接起来再认一遍。按行切，不用正则去掉换行两边的空白——
    # `[ \t]*\n` 这种开头没锚住的，碰上一长串没有换行的空格（进度条、对齐用的）要按长度的平方回溯，整个程序跟着卡住，停止也按不动
    lines = [line.strip(" \t\r") for line in output.split("\n")]
    if not any(_DENIED.search(t) for t in (output, "".join(lines), " ".join(lines))):
        return ""
    return f"\n（这是去掉管理员权限跑的，里面有「拒绝访问」这类话。文件正被占着、只读也会这样，先看清是哪个；{how}。）"


def _repo(folder) -> str:
    """folder 在哪个仓库里：往上找有 .git 的那层；没有是空串。"""
    at = os.path.realpath(folder)
    while not os.path.exists(os.path.join(at, ".git")):
        up = os.path.dirname(at)
        if up == at:
            return ""
        at = up
    return at


def _first_line(path) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.readline(4000).strip()
    except (OSError, ValueError):
        return ""


def _elsewhere(path, root) -> bool:
    """指到网络上去了（项目自己就在网络上的不算）。每条命令都要看一遍这些路径，不能因为打开了一个仓库就去连别人写的主机。"""
    return path.replace("/", "\\").startswith("\\\\") and not root.startswith("\\\\") or "\0" in path


def _git_dir(root) -> str:
    """这个仓库的 .git 真正在哪：worktree 和子模块的 .git 是一个文件，里面写着地方。"""
    at = os.path.join(root, ".git")
    said = _first_line(at).removeprefix("gitdir:").strip() if os.path.isfile(at) else ""
    return os.path.normpath(os.path.join(root, said)) if said and not _elsewhere(said, root) else at


def _family(root) -> list:
    """root 自己、主仓库和各个 worktree、第一层子模块。"""
    own = _git_dir(root)
    common = os.path.normpath(os.path.join(own, said if (said := _first_line(os.path.join(own, "commondir"))) and not _elsewhere(said, root) else "."))
    found = [root, *([os.path.dirname(common)] if os.path.basename(common) == ".git" else [])]
    try:
        found += [os.path.dirname(at) for n in os.listdir(os.path.join(common, "worktrees")) if (at := _first_line(os.path.join(common, "worktrees", n, "gitdir")))]
    except OSError:
        pass
    try:
        with open(os.path.join(root, ".gitmodules"), encoding="utf-8", errors="replace") as f:
            inside = [os.path.normpath(os.path.join(root, m[1].strip())) for m in re.finditer(r"^[ \t]*path[ \t]*=[ \t]*(\S.*)$", f.read(200_000), re.M)]
            found += [p for p in inside if p.startswith(root + os.sep)]                 # 仓库里写的，写什么都行：指到外面的不认
    except OSError:
        pass
    return [os.path.realpath(f) for f in found if not _elsewhere(f, root) and os.path.exists(os.path.join(f, ".git"))][:60]


if sys.platform == "win32":
    import _winapi

    P = ctypes.c_void_p
    _k, _a = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)

    class _SidAttr(ctypes.Structure):
        _fields_ = [("sid", P), ("attr", w.DWORD)]

    class _Entry(ctypes.Structure):              # EXPLICIT_ACCESS_W，里面的 TRUSTEE 摊平了
        _fields_ = [("mask", w.DWORD), ("mode", w.DWORD), ("inherit", w.DWORD), ("_1", P), ("_2", w.DWORD), ("form", w.DWORD), ("type", w.DWORD), ("sid", P)]

    class _Startup(ctypes.Structure):            # STARTUPINFOEXW
        _fields_ = [("cb", w.DWORD), ("_1", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR), ("_2", w.DWORD * 7), ("flags", w.DWORD), ("show", w.WORD),
                    ("_3", w.WORD), ("_4", P), ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE), ("attributes", P)]

    class _Process(ctypes.Structure):
        _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]

    for _f, _args, _back in (
            (_k.GetEnvironmentStringsW, [], P), (_k.FreeEnvironmentStringsW, [P], w.BOOL), (_k.GetCurrentProcess, [], w.HANDLE), (_k.LocalFree, [P], P), (_k.CloseHandle, [w.HANDLE], w.BOOL),
            (_k.InitializeProcThreadAttributeList, [P, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)], w.BOOL), (_k.DeleteProcThreadAttributeList, [P], None),
            (_k.UpdateProcThreadAttribute, [P, w.DWORD, ctypes.c_size_t, P, ctypes.c_size_t, P, P], w.BOOL),
            (_a.OpenProcessToken, [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)], w.BOOL),
            (_a.GetTokenInformation, [w.HANDLE, ctypes.c_int, P, w.DWORD, ctypes.POINTER(w.DWORD)], w.BOOL),
            (_a.SetTokenInformation, [w.HANDLE, ctypes.c_int, P, w.DWORD], w.BOOL),
            (_a.CreateRestrictedToken, [w.HANDLE, w.DWORD, w.DWORD, P, w.DWORD, P, w.DWORD, P, ctypes.POINTER(w.HANDLE)], w.BOOL),
            (_a.ConvertStringSidToSidW, [w.LPCWSTR, ctypes.POINTER(P)], w.BOOL), (_a.ConvertSidToStringSidW, [P, ctypes.POINTER(w.LPWSTR)], w.BOOL),
            (_a.SetEntriesInAclW, [w.ULONG, P, P, ctypes.POINTER(P)], w.DWORD),
            (_a.GetNamedSecurityInfoW, [w.LPCWSTR, ctypes.c_int, w.DWORD, ctypes.POINTER(P), P, P, P, ctypes.POINTER(P)], w.DWORD),
            (_a.CreateProcessAsUserW, [w.HANDLE, w.LPCWSTR, w.LPWSTR, P, P, w.BOOL, w.DWORD, P, w.LPCWSTR, P, P], w.BOOL)):
        _f.argtypes, _f.restype = _args, _back

    def _ok(done):
        if not done:
            raise ctypes.WinError(ctypes.get_last_error())

    def _own_token():
        t = w.HANDLE()
        _ok(_a.OpenProcessToken(_k.GetCurrentProcess(), 0x8B, ctypes.byref(t)))         # 看、改默认值、复制、拿去起进程
        return t

    def _info(token, what) -> ctypes.Array:
        n = w.DWORD()
        _a.GetTokenInformation(token, what, None, 0, ctypes.byref(n))
        got = ctypes.create_string_buffer(n.value)
        _ok(_a.GetTokenInformation(token, what, got, n, ctypes.byref(n)))
        return got

    def _elevated() -> bool:
        try:
            t = _own_token()
            try:
                return bool(ctypes.cast(_info(t, 20), ctypes.POINTER(w.DWORD))[0])      # TokenElevation
            finally:
                _k.CloseHandle(t)
        except OSError:
            return False

    def _sid(text) -> P:
        got = P()
        _ok(_a.ConvertStringSidToSidW(text, ctypes.byref(got)))
        return got

    def _make():
        """自己的令牌去掉管理员那部分：管理员组只剩「拒绝」的份，特权剩平常程序有的几个，完整性降到「中」。"""
        mine, made = _own_token(), w.HANDLE()
        try:
            _ok(_a.CreateRestrictedToken(mine, 0x4, 0, None, 0, None, 0, None, ctypes.byref(made)))        # LUA_TOKEN
            user = _info(mine, 1)                                # TokenUser
            me = ctypes.cast(user, ctypes.POINTER(P))[0]
            system, level, acl = _sid("S-1-5-18"), _sid(USER_LEVEL), P()
            try:
                # 它建的东西归用户自己，用户自己动得了：原来默认归管理员组、只给管理员，去掉以后连自己起的子进程都碰不了
                _ok(_a.SetTokenInformation(made, 4, ctypes.byref(P(me)), ctypes.sizeof(P)))              # TokenOwner
                both = (_Entry * 2)(*(_Entry(0x10000000, 1, 0, None, 0, 0, 0, s) for s in (me, system.value)))      # GENERIC_ALL
                if error := _a.SetEntriesInAclW(2, both, None, ctypes.byref(acl)):
                    raise ctypes.WinError(error)
                _ok(_a.SetTokenInformation(made, 6, ctypes.byref(acl), ctypes.sizeof(P)))                # TokenDefaultDacl
                label = _SidAttr(level.value, 0x20)
                _ok(_a.SetTokenInformation(made, 25, ctypes.byref(label), ctypes.sizeof(label)))         # TokenIntegrityLevel
            finally:
                for p in (system, level, acl):
                    _k.LocalFree(p)
            return made
        except OSError:
            if made:
                _k.CloseHandle(made)
            raise
        finally:
            _k.CloseHandle(mine)

    def _token():
        global _made
        with _lock:
            if _made is None:
                try:
                    _made = _make()
                except OSError as e:
                    logger.warning(f"没能去掉管理员权限，命令照原样跑：{e}")
                    _made = False
            return _made or None

    def _owner(path) -> str:
        """归谁（编号）；看不了是空串。"""
        sid, held, text = P(), P(), w.LPWSTR()
        if _a.GetNamedSecurityInfoW(path, 1, 1, ctypes.byref(sid), None, None, None, ctypes.byref(held)):
            return ""
        try:
            if not _a.ConvertSidToStringSidW(sid, ctypes.byref(text)):
                return ""
            try:
                return text.value or ""
            finally:
                _k.LocalFree(ctypes.cast(text, P))
        finally:
            _k.LocalFree(held)

    def _as_it_is() -> dict:
        """现在的环境变量，名字的大小写照原样。os.environ 里全是大写，交给 sh 写的钩子，$http_proxy 就空了。"""
        block, out = _k.GetEnvironmentStringsW(), {}
        try:
            at = block
            while one := ctypes.wstring_at(at):
                at += (len(one.encode("utf-16-le", "surrogatepass")) + 2)
                name, _eq, value = one[1:].partition("=")
                out[one[0] + name] = value
        finally:
            _k.FreeEnvironmentStringsW(block)
        return out

    def _no_nul(*texts):
        if any(t is not None and "\0" in t for t in texts):
            raise ValueError("embedded null character")                  # 不拦的话从这里截断，跑的就不是确认卡上那条了

    def _block(env):
        """环境变量 → 交给系统的那一整块。规矩同标准库：名字不分大小写，重复的留最后一个。"""
        kept = {}
        for k, v in env.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise TypeError("environment can only contain strings")
            _no_nul(k, v)
            if not k or "=" in k[1:]:
                raise ValueError("illegal environment variable name")
            kept[k.upper()] = f"{k}={v}\0"
        return ctypes.create_unicode_buffer("".join(kept[k] for k in sorted(kept)) + "\0")

    class _Api:
        """subprocess 用的那份 _winapi，只有起进程不一样。"""

        def __getattr__(self, name):
            return getattr(_winapi, name)

        @staticmethod
        def CreateProcess(program, line, _process, _thread, inherit, flags, env, cwd, given):
            _no_nul(program, line, cwd)
            start, got = _Startup(cb=ctypes.sizeof(_Startup), flags=given.dwFlags, show=given.wShowWindow), _Process()
            for ours, theirs in (("stdin", given.hStdInput), ("stdout", given.hStdOutput), ("stderr", given.hStdError)):
                setattr(start, ours, None if theirs is None else int(theirs))
            handles = [int(h) for h in (given.lpAttributeList or {}).get("handle_list") or ()]
            block = None if env is None else _block(env)
            if handles:                              # 只传这几个：不写明的话，同时在起的别的进程的管道也会漏过去，那边就等不到结尾
                size, listed = ctypes.c_size_t(), (w.HANDLE * len(handles))(*handles)
                _k.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
                room = ctypes.create_string_buffer(size.value)
                _ok(_k.InitializeProcThreadAttributeList(room, 1, 0, ctypes.byref(size)))
                start.attributes = ctypes.addressof(room)
            try:
                if handles:
                    _ok(_k.UpdateProcThreadAttribute(room, 0, 0x20002, listed, ctypes.sizeof(listed), None, None))       # PROC_THREAD_ATTRIBUTE_HANDLE_LIST
                _ok(_a.CreateProcessAsUserW(_token(), program, ctypes.create_unicode_buffer(line), None, None, bool(inherit), flags | 0x80000 | 0x400, block, cwd,
                                            ctypes.byref(start), ctypes.byref(got)))      # EXTENDED_STARTUPINFO_PRESENT、CREATE_UNICODE_ENVIRONMENT
            finally:
                if handles:
                    _k.DeleteProcThreadAttributeList(room)
            return got.process, got.thread, got.pid, got.tid

    def _with(what, **changed):
        """同一段标准库代码，里面几个名字换成我们的。"""
        made = types.FunctionType(what.__code__, {**vars(subprocess), **changed}, what.__name__, what.__defaults__)
        made.__kwdefaults__ = what.__kwdefaults__
        return made

    class _Popen(subprocess.Popen):
        _execute_child = _with(subprocess.Popen._execute_child, _winapi=_Api())

    _run = _with(subprocess.run, Popen=_Popen)
else:
    _elevated, _token, _owner, _as_it_is, _Popen, _run = lambda: False, lambda: None, lambda path: "", lambda: dict(os.environ), subprocess.Popen, subprocess.run
