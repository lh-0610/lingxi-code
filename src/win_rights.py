"""模型跑的命令不带管理员权限（Windows）。

有的电脑关了 UAC，或者用户「以管理员身份运行」了灵犀：这时灵犀起的每个程序都是管理员，模型写错一条命令，系统目录、系统服务、
整个注册表都改得了。所以跑命令、跑测试、检查代码、笔记本、git 的写操作（会跑项目里的钩子）都去掉管理员权限再起：和用户平常
双击打开的程序一样，自己的文件照样能动，系统的动不了。命令里自己写「以管理员身份运行」（RunAs）、经 WMI 绕、建最高权限的计划任务，
都拿不回来（2026-12-26 实测）。灵犀自己没带管理员权限时，这里什么都不做。

**这不是沙箱**：用户自己的文件照样删得到，那部分靠确认卡。真要管理员的（装软件、改系统设置），run_command 写 admin=True，
每次都弹卡，什么模式都问（permission_modes.KIND_ADMIN）。

起进程用的还是 subprocess 自己的代码，只把最后那一下 CreateProcess 换成「用这个令牌起」：管道、引号、哪些句柄传下去、不弹窗都照旧。
令牌做不出来就照原样起、记一笔：命令跑不了比多带权限更碍事。
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
import types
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


def git_env(env: dict, *folders) -> dict:
    """归「管理员组」的仓库，git 只让管理员用（dubious ownership）。灵犀自己（管理员）本来就用得了的这几个，写明信任；别的不管。"""
    if not dropping():
        return env
    roots = {_repo(f): None for f in folders if f}
    roots = [r for r in roots if r and any(_owner(p) == ADMINS for p in (r, os.path.join(r, ".git")))]
    if not roots:
        return env
    try:
        n = max(0, int(env.get("GIT_CONFIG_COUNT") or 0))
    except ValueError:
        return env
    out = {**env, "GIT_CONFIG_COUNT": str(n + len(roots))}
    for i, r in enumerate(roots, n):
        out |= {f"GIT_CONFIG_KEY_{i}": "safe.directory", f"GIT_CONFIG_VALUE_{i}": r.replace("\\", "/")}
    return out


# 命令没做成、像是缺管理员权限时打的字（中英文系统）。740：程序自己写明了要管理员
_DENIED = re.compile(r"拒绝访问|需要提升|Access is denied|Permission denied|requires elevation|\bEACCES\b|\bEPERM\b|WinError (?:5|740)\b", re.I)


def denied_note(output: str) -> str:
    """命令没成、输出里有「拒绝访问」这类话时，给模型补一句。只说可能，不说死：文件正被占着也是这句话。"""
    if not dropping() or not _DENIED.search(output):
        return ""
    return ("\n（命令是去掉管理员权限跑的，里面有「拒绝访问」。文件正被占着、只读也会这样，先看清是哪个；"
            "确实是要改系统的东西、装软件，再用 admin=True 重跑，会先问用户。）")


def _repo(folder) -> str:
    """folder 在哪个仓库里：往上找有 .git 的那层；没有是空串。"""
    at = os.path.realpath(folder)
    while not os.path.exists(os.path.join(at, ".git")):
        up = os.path.dirname(at)
        if up == at:
            return ""
        at = up
    return at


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
            (_k.GetCurrentProcess, [], w.HANDLE), (_k.LocalFree, [P], P), (_k.CloseHandle, [w.HANDLE], w.BOOL),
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

    class _Api:
        """subprocess 用的那份 _winapi，只有起进程不一样。"""

        def __getattr__(self, name):
            return getattr(_winapi, name)

        @staticmethod
        def CreateProcess(program, line, _process, _thread, inherit, flags, env, cwd, given):
            start, got = _Startup(cb=ctypes.sizeof(_Startup), flags=given.dwFlags, show=given.wShowWindow), _Process()
            for ours, theirs in (("stdin", given.hStdInput), ("stdout", given.hStdOutput), ("stderr", given.hStdError)):
                setattr(start, ours, None if theirs is None else int(theirs))
            handles = [int(h) for h in (given.lpAttributeList or {}).get("handle_list") or ()]
            block = None if env is None else ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0")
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
    _elevated, _token, _owner, _Popen, _run = lambda: False, lambda: None, lambda path: "", subprocess.Popen, subprocess.run
