"""LSP 客户端 —— 常驻语言服务器子进程，JSON-RPC over stdio，**多语言**。

按文件扩展名选语言组（python / typescript / go / rust / cpp / java），每组一个常驻服务器
单例（默认 pyright-langserver→pylsp、typescript-language-server、gopls、rust-analyzer、
clangd、jdtls），可用 config 的 lsp_servers（python）/ lsp_languages（其它）覆盖。提供：
  - initialize / initialized 握手
  - textDocument/didOpen（查询前必须先 open，否则服务器不解析 → 这是旧版的致命缺陷；
    languageId 按**文件扩展名**给，不是写死 python）；打开过的文件改了补发 didChange
  - textDocument/definition
  - textDocument/references
  - textDocument/rename（`rename`：只算出每个文件改后的全文，写盘在 tools_rename）
  - 诊断（`fresh_errors`）：改完文件以后，和改之前比，只说新出现的错误

实现要点：
  - **reader 线程**：守护线程阻塞读 stdout，按 id 分发到等待的调用方（Event + slot）。
    这样跨平台都不卡（不依赖 select，Windows 上 select 不能用于管道）。
  - **server→client 请求要回应**：pyright/pylsp 会发 workspace/configuration 等请求，
    不回应会卡住握手/查询，这里统一回最小默认值。
  - 没装对应语言服务器时 get_server(group) 返回 None，所有公开函数优雅返回 None，绝不抛异常崩溃。
  - Java（jdtls）启动参数环境相关，默认 best-effort；起不来就降级，可用 lsp_languages.java 自定义。
"""
from __future__ import annotations

import collections
import itertools
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlparse

from .paths import logger

# 配置项用的时候从 config 读（设置改完热更新即生效），没有则用默认
from . import config, win_rights

# ── 语言注册表 ────────────────────────────────────────────────────────────────
# 语言组 → 候选服务器命令（取 PATH 上第一个可用的）+ 裸命令的默认 stdio 参数。
# 一个组可能服务多种扩展名（typescript 组同时管 js/ts），didOpen 的 languageId 另按扩展名给。
_LANG_SPECS: dict[str, dict] = {
    "python": {"commands": ["pyright-langserver", "pylsp"]},
    "typescript": {"commands": ["typescript-language-server"], "args": ["--stdio"]},
    "go": {"commands": ["gopls"], "args": []},
    "rust": {"commands": ["rust-analyzer"], "args": []},
    "cpp": {"commands": ["clangd"], "args": []},
    "java": {"commands": ["jdtls"], "args": []},   # -data 工作区在启动时按项目根补
}

# 扩展名 → 语言组
_EXT_TO_GROUP: dict[str, str] = {
    ".py": "python", ".pyw": "python",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "typescript",
    ".js": "typescript", ".jsx": "typescript", ".mjs": "typescript", ".cjs": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".c": "cpp", ".h": "cpp", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp",
    ".java": "java",
}

# 扩展名 → didOpen 的 languageId（LSP 规范值；tsx/jsx 用 react 变体，C 头文件按 cpp 交给 clangd）
_EXT_TO_LANGUAGE_ID: dict[str, str] = {
    ".py": "python", ".pyw": "python",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "typescriptreact",
    ".js": "javascript", ".jsx": "javascriptreact", ".mjs": "javascript", ".cjs": "javascript",
    ".go": "go", ".rs": "rust",
    ".c": "c", ".h": "cpp", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp",
    ".java": "java",
}


def language_group_for_path(path: str) -> str | None:
    """文件扩展名 → 语言组；认不出返回 None（导航降级到 jedi / search）。"""
    return _EXT_TO_GROUP.get(os.path.splitext(path)[1].lower())


def _language_id_for_path(path: str) -> str:
    return _EXT_TO_LANGUAGE_ID.get(os.path.splitext(path)[1].lower(), "plaintext")


# ── 模块级单例（每个语言组一个）────────────────────────────────────────────────
_servers: dict[str, "_LspServer"] = {}
_server_lock = threading.Lock()


_there = threading.local()


@contextmanager
def _rooted_for(full: str):
    """查附加目录里的文件：这一次以那个附加目录为根（它自己的依赖、配置），项目那台服务器不动。"""
    from . import session
    from .tools_common import _path_inside
    before = getattr(_there, "root", None)
    _there.root = next((root for root in session.extra_roots() if _path_inside(full, root)), None)
    try:
        yield
    finally:
        _there.root = before


def _get_project_root() -> Path:
    """当前项目根目录（兼容打包/开发）。"""
    if getattr(_there, "root", None):
        return Path(_there.root)
    try:
        from . import state
        proj = getattr(state, "current_project", None)
        if proj:
            return Path(proj)
    except Exception:
        pass
    return Path.cwd()


def _find_server() -> str | None:
    """Python 语言服务器：从 LSP_SERVERS 列表找第一个 PATH 上可用的命令。找不到返回 None。

    保留无参签名（历史调用方 / 测试按 python 后端打桩）。其它语言走 _find_server_for。
    """
    servers = getattr(config, "LSP_SERVERS", None)
    if not isinstance(servers, list):
        servers = ["pyright-langserver", "pylsp"]
    for cmd in servers:
        exe = cmd.split()[0] if cmd else ""
        if exe and shutil.which(exe):
            return cmd
    return None


def _candidate_commands(group: str) -> list[str]:
    """某语言组的候选命令：config.lsp_languages 覆盖优先，否则内置默认。"""
    langs = getattr(config, "LSP_LANGUAGES", None)
    override = langs.get(group) if isinstance(langs, dict) else None
    if isinstance(override, str) and override.strip():
        return [override.strip()]
    if isinstance(override, list) and override:
        return [str(c) for c in override if str(c).strip()]
    return list(_LANG_SPECS.get(group, {}).get("commands", []))


def _find_server_for(group: str) -> str | None:
    """某语言组第一个 PATH 上可用的服务器命令。python 委托 _find_server()。"""
    if group == "python":
        return _find_server()
    for cmd in _candidate_commands(group):
        exe = cmd.split()[0] if cmd else ""
        if exe and shutil.which(exe):
            return cmd
    return None


def _jdtls_workspace(root: str) -> str:
    """jdtls 的 -data 工作区目录：放在用户数据目录下、按项目根哈希区分，**绝不放进项目根**。

    放进项目根会被 git_diff 当成未跟踪文件，平白多出一块"未审阅的改动"，完成闸门永远收不了。
    按 realpath 哈希区分：不同项目各用一个工作区，同一项目稳定复用（索引缓存可跨次保留）。
    数据目录本身恰好就是项目根时（开发灵犀自身）退到系统临时目录，仍保证在项目外。
    """
    from .paths import get_data_dir
    from .tools_common import _path_inside
    real = os.path.realpath(root)
    digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:16]
    candidate = os.path.join(get_data_dir(), "lsp_workspaces", digest)
    if _path_inside(candidate, real):
        candidate = os.path.join(tempfile.gettempdir(), "lingxi-jdtls", digest)
    return candidate


def _make_args(cmd: str, group: str, root: str) -> list[str]:
    """命令字符串 → argv。已带参数的原样切；裸命令补该组的默认 stdio 参数。

    Java 的 jdtls 需要一个 -data 工作区目录，放在项目外的用户数据目录（best-effort，起不来就降级）。
    """
    parts = cmd.split()
    if len(parts) > 1:
        return parts
    exe = parts[0]
    if group == "python":
        return [exe] if exe == "pylsp" else [exe, "--stdio"]
    if group == "java" and exe == "jdtls":
        return [exe, "-data", _jdtls_workspace(root)]
    return [exe] + list(_LANG_SPECS.get(group, {}).get("args", ["--stdio"]))


def _path_to_uri(p: str) -> str:
    return Path(p).resolve().as_uri()


def _uri_to_path(uri: str) -> str:
    """file:///... → 本地路径（Windows 去掉盘符前多余的 /）。"""
    raw = unquote(urlparse(uri).path)
    if os.name == "nt" and raw.startswith("/") and len(raw) > 2 and raw[2] == ":":
        raw = raw[1:]
    return os.path.normpath(raw)


def _ls_uri_to_rel(uri: str) -> str:
    """LSP location.uri（file:///...）→ 项目内相对路径。超出项目则返回绝对路径。"""
    if not uri:
        return uri
    raw = _uri_to_path(uri)
    if getattr(_there, "root", None):
        return raw                      # 附加目录里的给完整路径，不然会被当成项目里的
    try:
        return str(Path(raw).relative_to(_get_project_root()))
    except Exception:
        return raw


def _doc_key(path: str) -> str:
    """服务器回来的网址写法不一定和我们发的一样（盘符大小写、%3A）。"""
    return os.path.normcase(os.path.abspath(path))


def _disk_stamp(path: str) -> tuple:
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size


# ── _LspServer 类 ─────────────────────────────────────────────────────────────

class _LspServer:
    """管理一个 LSP 服务器子进程（stdio JSON-RPC 2.0，reader 线程异步收）。"""

    def __init__(self, cmd: str, group: str = "python"):
        self.cmd = cmd
        self.group = group
        self.root = str(_get_project_root())
        self.running = False
        self._initialized = False
        self._ids = itertools.count(1)
        self._pending: dict[int, tuple] = {}   # id -> (Event, slot[list])
        # 已经 didOpen 的文件 → [磁盘签名 (mtime_ns, size), 版本号, 正文]，改过就 didChange（见 _sync_open）
        self._opened: dict[str, list] = {}
        self._docs_lock = threading.Lock()     # 保护 _opened（两个会话可能同时查）
        # 服务器主动推来的诊断：文件 → (第几版正文的, 诊断, 什么时候到的)
        self._diags: dict[str, tuple] = {}
        self._news = threading.Condition()
        self._lock = threading.Lock()          # 保护 _pending 读写 + stdin 写

        try:
            argv = _make_args(cmd, group, self.root)
            # Windows 上 npm 装的语言服务器是 .cmd 垫片（pyright-langserver.cmd、脚本式 jdtls），
            # CreateProcess 只认 .exe、不查 PATHEXT，裸名字会 WinError 2。shutil.which 尊重
            # PATHEXT，把它解析成完整路径（.cmd/.bat 给全路径就能起），再交给 Popen。
            resolved = shutil.which(argv[0]) if argv else None
            if resolved:
                argv[0] = resolved
            self._proc = win_rights.popen(
                argv,
                cwd=self.root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            logger.warning("[LSP] 启动失败: %s", e)
            return
        if self._proc.poll() is not None:
            logger.warning("[LSP] %s 启动后立即退出", cmd)
            return
        self.running = True
        threading.Thread(target=self._reader, daemon=True).start()

        try:
            self._initialize()
            self._initialized = True
        except Exception as e:
            logger.warning("[LSP] initialize 握手失败: %s", e)
            self.running = False
            try:
                self._proc.terminate()
            except Exception:
                pass

    # ── 帧 IO ──────────────────────────────────────────────────────────────
    def _send(self, msg: dict) -> None:
        """写一帧：Content-Length: N\\r\\n\\r\\n{json}（N=json 的 utf-8 字节数）。需在 _lock 内调。"""
        data = json.dumps(msg).encode("utf-8")
        header = f"Content-Length: {len(data)}\r\n\r\n".encode("ascii")
        self._proc.stdin.write(header + data)
        self._proc.stdin.flush()

    def _reader(self) -> None:
        """守护线程：循环读 headers→body→分发。响应按 id 唤醒等待者；server 请求即时回应。"""
        f = self._proc.stdout
        while True:
            headers = {}
            while True:
                line = f.readline()
                if not line:                    # 进程退出 / 管道关闭
                    self.running = False
                    self._fail_all_pending()
                    return
                s = line.decode("ascii", "replace").strip()
                if s == "":
                    break
                if ":" in s:
                    k, v = s.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            try:
                n = int(headers.get("content-length", 0))
            except ValueError:
                n = 0
            body = f.read(n) if n else b""
            if not body:
                continue
            try:
                msg = json.loads(body.decode("utf-8"))
            except Exception:
                continue

            mid = msg.get("id")
            method = msg.get("method")
            if method is not None and mid is not None:
                # server → client 请求：必须回应，否则部分服务器会卡住
                self._respond_server_request(mid, method, msg.get("params"))
                continue
            if method is not None:
                if method == "textDocument/publishDiagnostics":
                    self._took(msg.get("params") or {})
                continue                                 # 其余通知（progress 等）不管
            # 否则是对我们某个请求的响应
            if mid is not None:
                with self._lock:
                    entry = self._pending.pop(mid, None)
                if entry is not None:
                    ev, slot = entry
                    slot.append(msg)
                    ev.set()

    def _respond_server_request(self, mid, method: str, params) -> None:
        """对 server→client 请求回最小默认值（防握手/查询卡死）。"""
        result = None
        if method == "workspace/configuration":
            items = (params or {}).get("items", []) if isinstance(params, dict) else []
            result = [None for _ in items] if isinstance(items, list) else None
        try:
            with self._lock:
                self._send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception:
            self.running = False

    def _fail_all_pending(self) -> None:
        """进程死亡时唤醒所有等待者（slot 留空 → 调用方按超时/无结果处理）。"""
        with self._lock:
            pend = list(self._pending.values())
            self._pending.clear()
        for ev, _slot in pend:
            ev.set()

    def _request(self, method: str, params: dict, timeout: float = 10.0):
        """发请求并等响应；返回 result 字段（无则 None）。超时/出错返回 None。"""
        return self._ask(method, params, timeout)[0]

    def _ask(self, method: str, params: dict, timeout: float = 10.0) -> tuple:
        """(result, 出错的说明)。"""
        if not self.running:
            return None, "语言服务器没在运行"
        mid = next(self._ids)
        ev = threading.Event()
        slot: list = []
        with self._lock:
            self._pending[mid] = (ev, slot)
            try:
                self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
            except Exception:
                self.running = False
                self._pending.pop(mid, None)
                return None, "语言服务器断开了"
        if not ev.wait(timeout):
            with self._lock:
                self._pending.pop(mid, None)
            return None, f"语言服务器 {timeout:g} 秒没有回应"
        if not slot:
            return None, "语言服务器断开了"
        return slot[0].get("result"), str((slot[0].get("error") or {}).get("message") or "")

    def _notify(self, method: str, params: dict) -> None:
        if not self.running:
            return
        with self._lock:
            try:
                self._send({"jsonrpc": "2.0", "method": method, "params": params})
            except Exception:
                self.running = False

    def _initialize(self) -> None:
        root = self.root
        self._request("initialize", {
            "processId": os.getpid(),
            "rootUri": Path(root).as_uri(),
            "rootPath": root,
            "capabilities": {
                "textDocument": {
                    "definition": {"dynamicRegistration": False},
                    "references": {"dynamicRegistration": False},
                    "rename": {"dynamicRegistration": False},
                    "publishDiagnostics": {"versionSupport": True},
                    "synchronization": {"didSave": False},
                },
                "workspace": {"workspaceEdit": {"documentChanges": True}},
            },
        }, timeout=20.0)
        self._notify("initialized", {})

    def ensure_open(self, full_path: str) -> None:
        """查询前打开文档（didOpen）。pyright 不 open 不解析——旧版漏掉这步导致 LSP 永远空。

        打开过的文档，服务器只认我们发过的正文、不再看磁盘：文件改过要补发，否则行列按新内容算、
        服务器按旧文本解析，答的是别的符号的位置（审查 D1）。"""
        with self._docs_lock:
            self._sync_open(full_path)
            if full_path in self._opened:
                return
            try:
                stamp = _disk_stamp(full_path)
                with open(full_path, encoding="utf-8") as fp:
                    text = fp.read()
            except Exception:
                return
            self._notify("textDocument/didOpen", {"textDocument": {
                "uri": _path_to_uri(full_path),
                "languageId": _language_id_for_path(full_path),
                "version": 1,
                "text": text,
            }})
            self._opened[full_path] = [stamp, 1, text]

    def _sync_open(self, target: str) -> None:
        """把打开过的文档和磁盘对齐：改过的发全文 didChange，没了 / 读不出来的 didClose（服务器退回看磁盘）。

        要查的那个文件每次都读正文来比（同一秒内改、大小又没变时签名看不出来）；其余的只比签名——
        它们可能正是定义所在的文件，也不能停在旧文本上。要在 _docs_lock 内调。"""
        for path, doc in list(self._opened.items()):
            try:
                stamp = _disk_stamp(path)
                if stamp == doc[0] and path != target:
                    continue
                with open(path, encoding="utf-8") as fp:
                    text = fp.read()
            except Exception:
                self._notify("textDocument/didClose", {"textDocument": {"uri": _path_to_uri(path)}})
                del self._opened[path]
                continue
            doc[0] = stamp
            if text == doc[2]:
                continue
            doc[1] += 1
            doc[2] = text
            self._notify("textDocument/didChange", {
                "textDocument": {"uri": _path_to_uri(path), "version": doc[1]},
                "contentChanges": [{"text": text}],
            })

    def definition(self, full_path: str, line0: int, char0: int, timeout: float = 10.0):
        """textDocument/definition；line0/char0 为 0 基。返回原始 LSP result（Location|Location[]|None）。"""
        if not self._initialized:
            return None
        self.ensure_open(full_path)
        return self._request("textDocument/definition", {
            "textDocument": {"uri": _path_to_uri(full_path)},
            "position": {"line": line0, "character": char0},
        }, timeout=timeout)

    def references(self, full_path: str, line0: int, char0: int, timeout: float = 10.0):
        """textDocument/references（含声明）；line0/char0 为 0 基。返回原始 LSP result。"""
        if not self._initialized:
            return None
        self.ensure_open(full_path)
        return self._request("textDocument/references", {
            "textDocument": {"uri": _path_to_uri(full_path)},
            "position": {"line": line0, "character": char0},
            "context": {"includeDeclaration": True},
        }, timeout=timeout)

    def rename(self, full_path: str, line0: int, char0: int, new_name: str, timeout: float = 30.0) -> tuple:
        """textDocument/rename → (WorkspaceEdit 或 None, 不行的说明)。"""
        if not self._initialized:
            return None, "语言服务器没起来"
        self.ensure_open(full_path)
        return self._ask("textDocument/rename", {
            "textDocument": {"uri": _path_to_uri(full_path)},
            "position": {"line": line0, "character": char0},
            "newName": new_name,
        }, timeout=timeout)

    # ── 诊断 ──

    def _took(self, params: dict) -> None:
        with self._news:
            self._diags[_doc_key(_uri_to_path(params.get("uri") or ""))] = (params.get("version"), params.get("diagnostics") or [], time.monotonic())
            self._news.notify_all()

    def _wait_diags(self, key: str, version: int, since: float, end: float):
        """等这一版正文的诊断。有的服务器先报语法、再报类型，分几次推：安静半秒才算推完。一直没等到是 None。"""
        with self._news:
            while (now := time.monotonic()) < end:
                got = self._diags.get(key)
                fresh = got is not None and got[2] >= since and got[0] in (None, version)
                if fresh and now - got[2] >= 0.5:
                    return got[1]
                self._news.wait(min(end - now, 0.5))
            got = self._diags.get(key)
            return got[1] if got is not None and got[2] >= since and got[0] in (None, version) else None

    def fresh_errors(self, full_path: str, before: str, after: str, wait: float = 4.0):
        """这次改动新出现的错误 [(第几行, 说明)]；等不到诊断是 None。

        先让服务器看改之前的，再看改之后的，两次一比：工程没配好时（clangd 找不到头文件）原来就有一堆错，
        当成这次改坏的报出去，模型会去修没坏的东西。"""
        key, end = _doc_key(full_path), time.monotonic() + wait
        with self._docs_lock:
            doc = self._opened.get(full_path)
            known = self._diags.get(key)
            if doc is not None and doc[2] == before and known is not None and known[0] in (None, doc[1]):
                old = known[1]
            else:
                began = time.monotonic()
                self._put(full_path, before)
                old = self._wait_diags(key, self._opened[full_path][1], began, time.monotonic() + wait / 2)
            began = time.monotonic()
            self._put(full_path, after)
            new = self._wait_diags(key, self._opened[full_path][1], began, end) if old is not None else None
        if new is None:
            return None
        had = collections.Counter(d.get("message") for d in old if d.get("severity", 1) == 1)
        out = []
        for d in new:
            if d.get("severity", 1) != 1:
                continue
            if had[d.get("message")] > 0:                # 按说明比：行号会随改动移动
                had[d.get("message")] -= 1
            else:
                out.append((int(((d.get("range") or {}).get("start") or {}).get("line", 0)) + 1, str(d.get("message") or "")))
        return out

    def _put(self, path: str, text: str) -> None:
        """不看磁盘，直接让服务器认为这个文件现在是这个样子。要在 _docs_lock 内调。"""
        doc = self._opened.get(path)
        if doc is None:
            self._notify("textDocument/didOpen", {"textDocument": {"uri": _path_to_uri(path), "languageId": _language_id_for_path(path), "version": 1, "text": text}})
            self._opened[path] = [None, 1, text]         # 签名留空：下次同步一定会和磁盘比
            return
        doc[0], doc[1], doc[2] = None, doc[1] + 1, text
        self._notify("textDocument/didChange", {"textDocument": {"uri": _path_to_uri(path), "version": doc[1]}, "contentChanges": [{"text": text}]})

    def shutdown(self) -> None:
        """shutdown 请求 + exit 通知，关闭子进程（幂等）。"""
        try:
            if self.running and self._initialized:
                self._request("shutdown", {}, timeout=5.0)
                self._notify("exit", {})
        except Exception:
            pass
        self.running = False
        self._initialized = False
        try:
            self._proc.wait(timeout=3)
        except Exception:
            try:
                self._proc.terminate()
            except Exception:
                pass


# ── 模块级 API ────────────────────────────────────────────────────────────────

def get_server(group: str = "python") -> _LspServer | None:
    """获取某语言组的 LSP 服务器单例。首次懒启动 + 握手。无可用服务器返回 None。

    默认 python（历史调用方 / 测试按此打桩）。项目根变了（用户切项目）时重启该组服务器以对准新 rootUri。
    """
    with _server_lock:
        cur_root = str(_get_project_root())
        # 附加目录各用各的，不和项目抢一台：根一变就重启，来回查会一直在重启
        key = f"{group} {cur_root}" if getattr(_there, "root", None) else group
        srv = _servers.get(key)
        if srv is not None and srv.running and srv.root == cur_root:
            return srv
        # 旧服务器死了 / 根变了 → 清掉
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            _servers.pop(key, None)
        cmd = _find_server() if group == "python" else _find_server_for(group)
        if cmd is None:
            logger.info("[LSP] 未安装 %s 语言服务器，代码导航降级到 jedi / search", group)
            return None
        srv = _LspServer(cmd, group)
        if srv.running and srv._initialized:
            logger.info("[LSP] 服务器就绪: %s (group=%s, PID=%s)", cmd, group, srv._proc.pid)
            _servers[key] = srv
            return srv
        try:
            srv.shutdown()
        except Exception:
            pass
        return None


def shutdown() -> None:
    """关闭所有语言组的 LSP 服务器，释放子进程。窗口退出时调（幂等）。"""
    with _server_lock:
        for srv in list(_servers.values()):
            try:
                srv.shutdown()
            except Exception:
                pass
        _servers.clear()


def _locations_from_result(result) -> list:
    """LSP definition/references result（Location | Location[] | LocationLink[]）→ [{file,line,column}]。"""
    if not result:
        return []
    if isinstance(result, dict):
        result = [result]
    out = []
    for loc in result:
        if not isinstance(loc, dict):
            continue
        uri = loc.get("uri") or loc.get("targetUri") or ""
        rng = loc.get("range") or loc.get("targetSelectionRange") or loc.get("targetRange") or {}
        start = rng.get("start", {}) if isinstance(rng, dict) else {}
        out.append({
            "file": _ls_uri_to_rel(uri),
            "line": int(start.get("line", 0)) + 1,      # 转回 1 基
            "column": int(start.get("character", 0)) + 1,
        })
    return out


def definition(name: str, path: str, line: int, col: int = 0, timeout: float = 10.0):
    """查符号定义。path：绝对或相对项目根；line：1 基；col：0 基。

    返回 [{file, line, column}, ...]；无服务器 / 无结果 / 出错均返回 None。
    （name 仅用于统一调用风格，定位靠 line+col。）
    """
    full = path if os.path.isabs(path) else str(_get_project_root() / path)
    group = language_group_for_path(full)
    if group is None:
        return None
    with _rooted_for(full):
        srv = get_server(group)
        if srv is None:
            return None
        try:
            res = srv.definition(full, line - 1, max(col, 0), timeout=timeout)
        except Exception as e:
            logger.debug("[LSP] definition 调用失败: %s", e)
            return None
        return _locations_from_result(res) or None


def references(name: str, path: str, line: int, col: int = 0, timeout: float = 10.0):
    """查符号引用。参数同 definition。返回 [{file, line, column}, ...] 或 None。"""
    full = path if os.path.isabs(path) else str(_get_project_root() / path)
    group = language_group_for_path(full)
    if group is None:
        return None
    with _rooted_for(full):
        srv = get_server(group)
        if srv is None:
            return None
        try:
            res = srv.references(full, line - 1, max(col, 0), timeout=timeout)
        except Exception as e:
            logger.debug("[LSP] references 调用失败: %s", e)
            return None
        return _locations_from_result(res) or None


def _u16(line: str, col: int) -> int:
    """第 col 个字在 LSP 里是第几个：它按 UTF-16 数，表情这类字占两个。"""
    return len(line[:col].encode("utf-16-le")) // 2


def _from_u16(line: str, units: int) -> int:
    return len(line.encode("utf-16-le")[:units * 2].decode("utf-16-le", "ignore"))


def rename(path: str, line: int, col: int, new_name: str, name: str = "") -> tuple:
    """改名会动哪些文件：({完整路径: 改后的全文}, 说明)。没有服务器是 (None, "")；服务器说不行是 (None, 原因)。

    只算出来，不写盘。line 从 1 数，col 从 0 数。name：现在的名字，给了就核对它要换掉的正是这几个字
    （服务器手里的文件是旧的时，位置会差着，照着改就写坏了）。"""
    group = language_group_for_path(path)
    if group is None:
        return None, ""
    with _rooted_for(path):
        srv = get_server(group)
        if srv is None:
            return None, ""
        with open(path, encoding="utf-8") as f:
            text = f.read().split("\n")
        edit, why = srv.rename(path, line - 1, _u16(text[line - 1], col), new_name)
    if not edit:
        return None, why
    changes = {_uri_to_path(uri): edits for uri, edits in (edit.get("changes") or {}).items()}
    for one in edit.get("documentChanges") or []:
        if "kind" in one:                                # 连文件也要改名、新建、删除
            return None, "语言服务器还想动文件本身（改文件名之类），这里只改文件内容"
        changes.setdefault(_uri_to_path(one["textDocument"]["uri"]), []).extend(one.get("edits") or [])
    out = {}
    for file, edits in changes.items():
        with open(file, encoding="utf-8") as f:
            before = f.read()
        if name and any(end > start and name not in before[start:end] for start, end, _new in _spans(before, edits)):
            return None, "语言服务器给的位置对不上现在的文件（它看的可能是旧的），再试一次"
        after = _apply_edits(before, edits)
        if after != before:
            out[file] = after
    return (out or None), "" if out else why


def _spans(text: str, edits: list) -> list:
    """[(从第几个字, 到第几个字, 换成什么)]，后面的在前。"""
    lines = text.split("\n")
    starts = [0]
    for one in lines:
        starts.append(starts[-1] + len(one) + 1)

    def at(pos):
        n = min(int(pos["line"]), len(lines))
        return len(text) if n == len(lines) else starts[n] + _from_u16(lines[n], int(pos["character"]))
    return sorted(((at(e["range"]["start"]), at(e["range"]["end"]), e.get("newText", "")) for e in edits), reverse=True)


def _apply_edits(text: str, edits: list) -> str:
    for start, end, new in _spans(text, edits):
        text = text[:start] + new + text[end:]
    return text


_HEAVY = ("rust", "java")          # 起一个要占一两个 G 内存：只有查过定义、本来就开着才用


def fresh_errors(path: str, before: str | None, after: str):
    """改完一个文件以后，语言服务器新报的错误：(服务器名, [(第几行, 说明)])，没有是 None。

    不为它干等：服务器没起来就在后台起，这次不报，下次改的时候就有了。"""
    group = language_group_for_path(path)
    if group in (None, "python"):                        # Python 有 ruff 和 mypy
        return None
    with _rooted_for(path):
        key = f"{group} {_get_project_root()}" if getattr(_there, "root", None) else group
        srv = _servers.get(key)
        if srv is None or not srv.running or srv.root != str(_get_project_root()):
            if group not in _HEAVY and _find_server_for(group):
                _warm_up(path, group)
            return None
        found = srv.fresh_errors(path, before or "", after)
        return (os.path.basename(srv.cmd), found) if found else None


_warming = set()


def _warm_up(path: str, group: str) -> None:
    from . import session
    sess, mark = session.current_session(), (group, str(_get_project_root()))
    if mark in _warming:
        return
    _warming.add(mark)

    def work():
        session.bind_thread(sess)
        try:
            with _rooted_for(path):
                get_server(group)
        except Exception as e:
            logger.info("[LSP] 后台启动 %s 没成: %s", group, e)
        finally:
            session.unbind_thread()
            _warming.discard(mark)
    threading.Thread(target=work, daemon=True, name=f"lsp-{group}").start()
