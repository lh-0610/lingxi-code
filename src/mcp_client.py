"""MCP Client —— 与外部 MCP Server 进程通信，把远程 Tools 暴露为 LangChain Tool。

架构：
- 后台守护线程运行一个 asyncio event loop，持有所有 MCP 连接
- UI 主线程调用 ``init_mcp()`` → 后台并发连接各 Server → 全局 MCP_TOOLS 列表就绪
- ``shutdown()`` 停止所有连接（在应用退出时调用）

依赖：``pip install mcp`` （不在 requirements.txt 核心依赖中，可选）
"""

import os
import re
import sys
import json
import time
import asyncio
import logging
import threading
import traceback
import contextlib
import concurrent.futures
from typing import Any, Optional

from . import state
from .paths import logger, CONFIG_PATH


# ═══════════════════════════════════════════════════════
# 全局状态（仅由 MCP 线程写入，主线程只读）
# ═══════════════════════════════════════════════════════

# 可被 bind_tools / TOOL_MAP 使用的 LangChain Tool 列表
MCP_TOOLS: list = []

# MCP 工具的 display name 映射（wrapped_name → 带 🔌 前缀的显示名）
MCP_DISPLAY_NAMES: dict[str, str] = {}

# 唯一的后台 asyncio 事件循环（init_mcp 时创建）
_mcp_loop: Optional[asyncio.AbstractEventLoop] = None

# 每个 server 的 AsyncExitStack 保留到 shutdown（保活 MCP 连接）
_exit_stacks: dict[str, Any] = {}  # name → AsyncExitStack
_sessions: dict[str, Any] = {}     # name → ClientSession

# 每个 server 的 tools 列表（由 _server_loop 在 loop 线程写入，_build_mcp_tools 同步读取）
_server_tools: dict[str, list] = {}  # name → [mcp.ToolInfo, ...]

# 工具以外的：资源（能读的资料）和提示词。{server: {"resources": [...], "templates": [...], "prompts": [...]}}
_server_rest: dict[str, dict] = {}

# 每个 server 的就绪信号（_server_loop 写入后 set）
_server_ready_events: dict[str, asyncio.Event] = {}

# 通知 shutdown 的信号
_shutdown_event: Optional[asyncio.Event] = None

# 本轮 init_mcp 读到、要去连的 server 配置（按需目录从这里出：只看配置，连没连上都不变）
_configured: dict[str, dict] = {}

# 第一批工具表建好了没有。没在启动时是 True（没有要等的）
_tools_built = True
READY_S = 15                             # 建工具表之前最多等各个服务多久

# 连不上的 server → 原因（查说明 / 转发调用时回给模型，不然它只知道"没有"）
_server_errors: dict[str, str] = {}

# 重连时只动变了的（restart / _resync）。下面几样只在事件循环线程里读写：
_tasks: dict[str, Any] = {}              # name → 连着它的那个任务。每一代后台线程自己一个字典（_background_thread）
_stopping: set = set()                   # 正在被我们停掉的那些任务：它们关的时候报的错不算「连接断了」。记任务不记名字——同名的新任务不受牵连
_lingering: set = set()                  # 重连时关得慢、没等到的旧任务：退出时一起取消；完了自己摘掉
_resyncing: Any = None                   # 正在做的那次重连（退出时连它一起取消）
STOP_S = 8                               # 重连时等一个旧连接关完，最多这么久（本机起的两三秒；远程的不回话能拖几分钟）
_calls: dict[str, int] = {}              # name → 这会儿有几个调用在它上面跑（别的线程里加减）
_calls_lock = threading.Lock()
_stale: set[str] = set()                 # 配置没变也要重连的（刚登录、刚退出登录、插件换了一份、用户点名要重连）
PING_S = 5                               # 重连时问留着的服务一声，等这么久


# ═══════════════════════════════════════════════════════
# Windows / env 补丁
# ═══════════════════════════════════════════════════════

def _fix_windows_asyncio():
    """Windows 必须用 ProactorEventLoop（默认 SelectorEventLoop 不支持 subprocess）。"""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())


def _merge_env(user_env: dict) -> dict:
    """在当前进程环境变量基础上叠加用户指定的 env（PATH 保留）。"""
    merged = os.environ.copy()
    merged.update(user_env or {})
    return merged


def _resolve_stdio_command(command: str) -> str:
    """Resolve path-like stdio commands relative to config.json."""
    raw = os.path.expandvars(os.path.expanduser(str(command)))
    if os.path.isabs(raw):
        return raw

    seps = [sep for sep in (os.sep, os.altsep) if sep]
    if raw.startswith(".") or any(sep in raw for sep in seps):
        return os.path.abspath(os.path.join(os.path.dirname(CONFIG_PATH), raw))

    return raw


def _command_exists(command: str, env: dict) -> bool:
    """解析后的启动命令能不能找到：路径就看文件在不在，裸命令名按（合并后的）PATH 找。"""
    if os.path.isabs(command):
        return os.path.isfile(command)
    import shutil
    return shutil.which(command, path=env.get("PATH")) is not None


# ═══════════════════════════════════════════════════════
# 配置读取
# ═══════════════════════════════════════════════════════

_URL = re.compile(r"((?:https?|wss?)://)(?:[^\s/@'\"]+@)?([^\s?#'\"]+)([?#][^\s'\"]*)?", re.I)


def no_url_secrets(text) -> str:
    """网址去掉「?」「#」后面的和「用户:密码@」：密钥常写在那里（…/sse?api_key=…），而这句话会进日志（留 30 天）、回给模型、显示在 /doctor 里。
    写在路径里的令牌认不出来，遮不了。"""
    return _URL.sub(lambda m: m[1] + m[2] + (m[3][0] + "…" if m[3] else ""), str(text))


def _from_plugins() -> dict:
    try:
        from . import plugins
        return plugins.servers()
    except Exception as e:                               # 插件那边出什么错，config.json 里的都照连
        logger.warning(f"[MCP] 插件带的服务这次不连：{e}", exc_info=True)
        return {}


def _load_mcp_config() -> dict:
    """从 config.json 读取 mcp_servers 字典，配置缺失时返回空字典。

    同时兼容 ``mcp_servers`` 和 ``mcp`` 两种 key 名称（优先前者）。开着的插件带的也在里面（plugins.py）。
    """
    if not os.path.isfile(CONFIG_PATH):
        return _from_plugins()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        # 总开关：mcp_enabled=false 时完全不连任何 server（缺省视为开，兼容老配置）
        if not cfg.get("mcp_enabled", True):
            logger.info("[MCP] mcp_enabled=false，已禁用 MCP")
            return {}
        servers = cfg.get("mcp_servers") or cfg.get("mcp") or {}
        # 单个 server 的开关："enabled": false（或其它客户端常用的 "disabled": true）就不连它
        off = [n for n, s in servers.items()
               if isinstance(s, dict) and (s.get("enabled") is False or s.get("disabled") is True)]
        if off:
            logger.info(f"[MCP] 已在配置里关掉，不启动: {off}")
        return {n: s for n, s in {**_from_plugins(), **servers}.items() if n not in off}
    except Exception as e:
        logger.error(f"[MCP] 读取配置失败: {e}")
        return {}


# ═══════════════════════════════════════════════════════
# HTTP 传输连接（SSE / Streamable HTTP / Auto）
# ═══════════════════════════════════════════════════════

def _why(exc) -> str:
    """连接、登录没成的原因，给人看、回给模型、进日志的那一句：掏出包在里面的真正原因，网址里的密钥和回复原文里的令牌遮掉，
    服务回的整页 HTML、长篇原文截短（先遮再截）。"""
    from . import mcp_auth
    return mcp_auth.reason(exc, lambda text: mcp_auth.brief(mcp_auth.no_tokens(no_url_secrets(text))))


class _OneLine(logging.Filter):
    """mcp 库在登录出错时把整个调用栈连同服务回的原文记一遍（Slack 的 404 页是三十多行 HTML，一次登录记两遍）。
    压成一行：是什么错、出在库的哪一行，原文照 _why 收拾。连接、登录没成我们自己另记一行。"""

    def filter(self, record) -> bool:
        try:
            info = record.exc_info
            if isinstance(info, tuple) and info[1] is not None:
                frames = traceback.extract_tb(info[2])
                where = f"（{os.path.basename(frames[-1].filename)}:{frames[-1].lineno}）" if frames else ""
                record.msg = f"{record.getMessage()}：{type(info[1]).__name__}: {_why(info[1])}{where}"
                record.args, record.exc_info, record.exc_text = None, None, None
        except Exception:
            pass                                         # 收拾不了就原样记，不能因为这个丢日志
        return True


_ONE_LINE = _OneLine()


def _auth(name: str, url: str, wants: dict, open_browser=None):
    """mcp_auth.provider，顺手把库那条登录出错的日志压成一行（同一个过滤器加多少次都只有一个）。"""
    from . import mcp_auth
    logging.getLogger("mcp.client.auth.oauth2").addFilter(_ONE_LINE)
    return mcp_auth.provider(name, url, wants, open_browser=open_browser)


async def _close(name: str, stack, cfg, stop, what: str, seen=()) -> None:
    """关掉一个服务的连接（会话和传输）。

    传输那一头自己的任务出了错（服务拒绝了、登录过期了、连接断了）时，这边先收到的只是「被取消」，真正的原因要到
    关的时候才出来。这时候还没记下原因、也不是我们自己在停，就把它记下——不然这个服务只会一直显示「还没连上」。"""
    try:
        await stack.__aexit__(None, None, None)
    except Exception as e:
        if name in _server_errors or asyncio.current_task() in _stopping or not _mine(name) or stop is None or stop.is_set():
            return
        from . import mcp_auth
        again = mcp_auth.note(name, e)
        logger.error(f"[MCP] ❌ {name}: {what} - {again or _why(e)}")
        _server_errors[name] = again or f"{what}：{_why(e)}" + _login_hint(name, cfg, e, seen)


def _mine(name: str) -> bool:
    """名下的这份连接记录还是不是现在这个任务的。重连时旧的关得慢、没等到它，同名的新任务已经起来了；
    换了一代后台线程也是——记录就是新任务的，旧任务收尾时不许动。不经 _tasks 起的（直接调 _server_loop）算自己的。"""
    task = _tasks.get(name)
    try:
        return task is None or task is asyncio.current_task()
    except RuntimeError:                                 # 不在事件循环里
        return True


def _connected(name: str, session, tools: list) -> None:
    """一个服务连上了：工具先并进工具表，名字最后才进 _sessions。

    名字一进 _sessions，call / describe / 「/mcp」就当它能用了。以前握上手就先记，列工具还要一个来回，重连时落在这中间，
    说的是「没有工具 X。它有：（没有）」「没有提供工具」「已连接，0 个工具」——服务明明有工具，模型听了会当它没有
    （2027-01-02 CI 上慢机器正好落在这里）。中间没有 await：事件循环里别的任务看不到记了一半的样子。"""
    _server_tools[name] = tools
    _add_late_tools(name)
    _sessions[name] = session


def _forget(name: str) -> None:
    """一个服务的任务收尾：把它名下的连接记录清掉（还是它的才清）。"""
    if _mine(name):
        _exit_stacks.pop(name, None)
        _sessions.pop(name, None)
        _server_tools.pop(name, None)
        _server_rest.pop(name, None)


@contextlib.contextmanager
def _calling(name: str):
    """记着这个服务上正有调用在跑：重连时不去问它还在不在（它可能一次只办一件事，问了要等到这个调用完）。"""
    with _calls_lock:
        _calls[name] = _calls.get(name, 0) + 1
    try:
        yield
    finally:
        with _calls_lock:
            _calls[name] -= 1
            if _calls[name] <= 0:
                del _calls[name]


def _headers(cfg) -> dict:
    """配置里给这个服务写的固定请求头（"headers": {"Authorization": "Bearer …"}）。值是密钥，不进日志。"""
    raw = cfg.get("headers") if isinstance(cfg, dict) else None
    return {str(k): str(v) for k, v in raw.items() if str(k).strip() and v is not None} if isinstance(raw, dict) else {}


def _http_client(headers, auth, seen):
    """mcp 2.x 的 Streamable HTTP：请求头、登录都挂在 HTTP 客户端上，客户端交给它。没配头也没配登录时照样自己建
    （和它自己建的是同一个），为的是看得到服务回的状态码——它把 401、403、500 一律说成「Server returned an error response」。
    seen：服务回过的 4xx / 5xx 记在这个列表里。"""
    try:
        from mcp.shared._httpx_utils import create_mcp_http_client
    except ImportError:
        if headers or auth is not None:
            raise RuntimeError("装的这一版 mcp 库带不了请求头和登录，升级一下：pip install -U mcp") from None
        return None
    client = create_mcp_http_client(headers=headers or None, auth=auth)
    if seen is not None:
        async def note(response):
            if response.status_code >= 400:
                seen.append(response.status_code)
        client.event_hooks["response"].append(note)
    return client


async def _connect_http(stack, url, transport, headers=None, auth=None, seen=None):
    """建立 HTTP 传输连接，返回 (read_stream, write_stream, actual_transport)。

    当 transport="auto" 时，先尝试 Streamable HTTP，失败则回退 SSE。
    headers：每个请求都带的头；auth：登录（mcp_auth.provider 给的），到期了它自己续；seen：见 _http_client。
    """
    if transport in ("streamable_http", "auto"):
        try:
            # mcp 2.x 改名 streamable_http_client（锁定版本 2.3.0 里旧名没了，远程 MCP 一个都连不上）；
            # 1.x 只有旧名 streamablehttp_client
            more = {}
            try:
                from mcp.client.streamable_http import streamable_http_client as _transport
            except ImportError:
                from mcp.client.streamable_http import streamablehttp_client as _transport
                more = {k: v for k, v in (("headers", headers or None), ("auth", auth)) if v is not None}
            else:
                client = _http_client(headers, auth, seen)
                if client is not None:
                    more["http_client"] = await stack.enter_async_context(client)
            result = await stack.enter_async_context(_transport(url, **more))
            # 1.x 返回 3 个值（多一个取会话 id 的函数），2.x 返回 2 个
            if len(result) == 3:
                read_stream, write_stream, _ = result
            else:
                read_stream, write_stream = result
            actual = "streamable_http"
            if transport == "auto":
                logger.info(f"[MCP] Auto 检测: {no_url_secrets(url)} → Streamable HTTP")
            return read_stream, write_stream, actual
        except Exception as e:
            from . import mcp_auth
            if transport != "auto" or mcp_auth.find_login_needed(e) is not None:
                raise                                    # 要登录的不换一种连法再试：换了也一样
            # auto 模式下 streamable HTTP 失败，回退 SSE
            logger.info(f"[MCP] Streamable HTTP 失败（{no_url_secrets(e)}），回退 SSE ...")

    # SSE（显式指定 或 auto 回退）
    from mcp.client.sse import sse_client
    more = {k: v for k, v in (("headers", headers or None), ("auth", auth)) if v is not None}
    read_stream, write_stream = await stack.enter_async_context(sse_client(url, **more))
    if transport == "auto":
        logger.info(f"[MCP] Auto 检测: {no_url_secrets(url)} → SSE")
    return read_stream, write_stream, "sse"


def _same_either_way(exc) -> bool:
    """握手没成的这个原因，换一种连法也一样：要登录的；登录这一步自己出的错（库的 OAuthFlowError：换令牌被拒、登记被拒……）。"""
    from . import mcp_auth
    return mcp_auth.find_login_needed(exc) is not None or mcp_auth.flow_failed(exc) is not None


async def _handshake(stack, url: str, transport: str, headers=None, auth=None, seen=None):
    """连上并握手。返回 (会话, 握手时它说的, 实际用的连法)。

    auto：先按 Streamable HTTP 来，握不成再换 SSE。mcp 2.x 的 Streamable HTTP 进去的时候什么请求都不发，通不通要到握手
    才知道——只在建连接那一步换连法（_connect_http 里那段，1.x 时够用），只支持 SSE 的服务写 auto 就永远连不上（实测）。
    要登录的、登录这一步自己出错的（换令牌被拒、登记被拒）不换：换了库会把登录从头再走一遍，浏览器又开一次，
    真正的原因被后一次的盖掉。两种都不成，报先试的那一种的原因，后面带上 SSE 的。"""
    from mcp import ClientSession

    from . import mcp_auth

    async def over(inner, how):
        read_stream, write_stream, actual = await _connect_http(inner, url, how, headers=headers, auth=auth, seen=seen)
        session = await inner.enter_async_context(ClientSession(read_stream, write_stream))
        return session, await session.initialize(), actual

    if transport != "auto":
        return await over(stack, transport)
    first = contextlib.AsyncExitStack()
    await first.__aenter__()
    try:
        got = await over(first, "streamable_http")
    except BaseException as e:
        failed = e
        try:
            await first.aclose()
        except Exception as real:                        # 传输那头出的错，这边先收到的是「被取消」，真的原因关的时候才出来
            failed = real
        if not isinstance(failed, Exception):            # 真的是被取消了（要停、要退出）
            raise
        if asyncio.current_task().cancelling():          # 取消和传输那头的错赶在了一起：关的时候出来的是那个错，取消被盖住了。
            raise asyncio.CancelledError() from failed   # （anyio 自己发的取消出作用域时已经抵掉，不算在这个数里）
        if _same_either_way(failed):
            raise failed
        logger.info(f"[MCP] Streamable HTTP 没连成（{_why(failed)}），换 SSE 再试: {no_url_secrets(url)}")
        try:
            got = await over(stack, "sse")
        except Exception as second:
            if mcp_auth.find_login_needed(second) is not None:
                raise
            raise ConnectionError(f"{_why(failed)}（换 SSE 也没连上：{_why(second)}）") from failed
        logger.info(f"[MCP] Auto 检测: {no_url_secrets(url)} → SSE")
        return got
    stack.push_async_callback(first.aclose)
    logger.info(f"[MCP] Auto 检测: {no_url_secrets(url)} → Streamable HTTP")
    return got


# ═══════════════════════════════════════════════════════
# 单个 Server 生命周期（在守护线程 asyncio loop 内运行）
# ═══════════════════════════════════════════════════════

def _offers(hello, what: str) -> bool:
    """连上时它说自己有没有这一类。"""
    return getattr(getattr(hello, "capabilities", None), what, None) is not None


async def _list_tools(session, hello) -> list:
    """不管说没说有工具都问一遍（有的服务忘了说）。没说有、问了又报错的，就是真没有：只给资源的服务也要连得上。"""
    try:
        return await _every_page(session.list_tools, "tools")
    except Exception:
        if _offers(hello, "tools"):
            raise
        return []


async def _every_page(ask, snake, camel="") -> list:
    """清单可能分好几页给，要接着要。封顶 50 页：服务器一直说还有也不能没完。"""
    from mcp.types import PaginatedRequestParams
    out, cursor, seen = [], None, set()
    for _ in range(50):
        try:
            got = await (ask(params=PaginatedRequestParams(cursor=cursor)) if cursor else ask())
        except Exception as e:
            if cursor is None:
                raise
            logger.warning(f"[MCP] 清单的后面几页没要到（{e}），先用要到的 {len(out)} 个")
            break
        fresh = [one for one in _field(got, snake, camel or snake) or [] if one not in out]
        out += fresh
        cursor = _field(got, "next_cursor", "nextCursor")
        if not cursor or cursor in seen or not fresh:    # 有的服务不认翻页，每次给的都是第一页
            break
        seen.add(cursor)
    return out


async def _list_rest(name: str, session, hello) -> None:
    """资源和提示词的清单。问不到不影响用它的工具。"""
    rest = {"resources": [], "templates": [], "prompts": []}
    for kind, ability, ask, snake, camel in (("resources", "resources", "list_resources", "resources", "resources"), ("templates", "resources", "list_resource_templates", "resource_templates", "resourceTemplates"),
                                             ("prompts", "prompts", "list_prompts", "prompts", "prompts")):
        if _offers(hello, ability):
            try:
                rest[kind] = await _every_page(getattr(session, ask), snake, camel)
            except Exception as e:
                logger.info(f"[MCP] {name}: {ask} 没问到（{e}）")
    _server_rest[name] = rest


async def _server_loop(name: str, cfg: dict, stop=None):
    """启动并维持一个 MCP Server 连接，直到 stop（没给就是 _shutdown_event）被 set。

    支持三种传输方式：
    - stdio（默认）：需要 ``command`` 和 ``args``
    - sse：需要 ``url``（显式指定 SSE 协议）
    - streamable_http：需要 ``url``（显式指定 Streamable HTTP 协议）
    - auto：需要 ``url``（自动尝试 streamable HTTP → 回退 SSE）
    """
    stop = stop or _shutdown_event       # 记着自己这一轮的：重连以后全局那个就是下一轮的了
    transport = cfg.get("transport", "stdio")

    # ── SSE / Streamable HTTP / Auto ─────────────────────
    if transport in ("sse", "streamable_http", "auto"):
        url = cfg.get("url")
        if not url:
            logger.warning(f"[MCP] {name}: transport={transport} 但缺少 url，跳过")
            _server_errors[name] = "配置里缺少 url"
            _server_ready_events.get(name) and _server_ready_events[name].set()
            return

        from . import mcp_auth
        auth, wants = None, mcp_auth.settings(cfg)
        if wants:
            if not mcp_auth.has_tokens(name, url):
                # 还没登录过。不自己开浏览器、也不替用户去那边登记：等他在对话里打 /mcp login
                _server_errors[name] = f"要登录：在对话里打 /mcp login {name}"
                logger.info(f"[MCP] {name}: 要登录，先不连")
                _server_ready_events.get(name) and _server_ready_events[name].set()
                return
            auth, _ = _auth(name, url, wants)

        logger.info(f"[MCP] 正在连接 server（{transport}）: {name} → {no_url_secrets(url)}")

        seen = []                                        # 服务回过的 4xx / 5xx
        stack = contextlib.AsyncExitStack()
        try:
            await stack.__aenter__()
            _exit_stacks[name] = stack

            session, hello, actual_transport = await _handshake(stack, url, transport, headers=_headers(cfg), auth=auth, seen=seen)
            if not _mine(name) or asyncio.current_task() in _stopping:
                return                                   # 握手的这会儿名下已经换成别的任务了，或者这个服务已经被去掉了（重连时没等到它）：这份连接没人要，关掉

            # 先列工具、并进工具表，最后才记成「连上了」（_connected）
            tools = await _list_tools(session, hello)
            if not _mine(name) or asyncio.current_task() in _stopping:
                return                                   # 列工具的这会儿也一样
            _connected(name, session, tools)
            logger.info(f"[MCP] ✅ {name}: 已连接（{actual_transport}），{len(tools)} 个工具: {[t.name for t in tools]}")

            # 通知就绪
            if name in _server_ready_events:
                _server_ready_events[name].set()
            await _list_rest(name, session, hello)

            await stop.wait()

        except asyncio.CancelledError:
            logger.info(f"[MCP] {name}: 任务被取消")
        except Exception as e:
            again = mcp_auth.note(name, e)               # 登录过期、续不上了：说怎么重新登录，不是一句「连接失败」
            logger.error(f"[MCP] ❌ {name}: 连接失败 - {again or _why(e)}")
            _server_errors[name] = again or f"连接失败：{_why(e)}" + _login_hint(name, cfg, e, seen)
        finally:
            # 无论成功失败，都标记就绪（避免 _main 永远等不到）
            if _mine(name) and name in _server_ready_events and not _server_ready_events[name].is_set():
                _server_ready_events[name].set()
            try:
                await _close(name, stack, cfg, stop, "连接断了" if name in _sessions else "连接失败", seen)
            finally:                                     # 关到一半又被催了一次（再取消）：记录照样要清
                _forget(name)
                logger.info(f"[MCP] {name}: 已断开")
        return

    # ── stdio（默认）──────────────────────────────────────
    command = cfg.get("command")
    if not command:
        logger.warning(f"[MCP] {name}: 缺少 command，跳过")
        _server_errors[name] = "配置里缺少 command"
        _server_ready_events.get(name) and _server_ready_events[name].set()
        return

    command = _resolve_stdio_command(command)
    args = cfg.get("args", [])
    env = cfg.get("env", {})
    if not _command_exists(command, _merge_env(env)):
        # 先查一遍：不然要等起子进程时才报"[WinError 2] 系统找不到指定的文件"，看不出缺的是什么
        logger.error(f"[MCP] ❌ {name}: 找不到启动命令 {command}。请先安装它，"
                     f"或在 config.json 的 mcp_servers 里改成正确的命令 / 把这个 Server 关掉")
        _server_errors[name] = f"找不到启动命令 {command}"
        _server_ready_events.get(name) and _server_ready_events[name].set()
        return

    from mcp import StdioServerParameters
    from mcp.client.stdio import stdio_client

    logger.info(f"[MCP] 正在启动 server（stdio）: {name} ({command}，{len(args)} 个参数)")      # 参数不进日志：--api-key 这类就写在那里

    stack = contextlib.AsyncExitStack()
    try:
        await stack.__aenter__()
        _exit_stacks[name] = stack

        merged_env = _merge_env(env)
        server_params = StdioServerParameters(command=command, args=args, env=merged_env, cwd=cfg.get("cwd") or None)

        # 进入 stdio transport（启动子进程，保活直到 stack close）
        read_stream, write_stream = await stack.enter_async_context(
            stdio_client(server_params)
        )

        # 进入 ClientSession
        from mcp import ClientSession
        session = await stack.enter_async_context(
            ClientSession(read_stream, write_stream)
        )
        hello = await session.initialize()
        if not _mine(name) or asyncio.current_task() in _stopping:
            return                                       # 同上：名下已经是别的任务了，或者这个服务已经被去掉了

        # 先列工具、并进工具表，最后才记成「连上了」（_connected）
        tools = await _list_tools(session, hello)
        if not _mine(name) or asyncio.current_task() in _stopping:
            return                                       # 列工具的这会儿也一样
        _connected(name, session, tools)
        logger.info(f"[MCP] ✅ {name}: 已连接，{len(tools)} 个工具: {[t.name for t in tools]}")

        # 通知就绪
        if name in _server_ready_events:
            _server_ready_events[name].set()
        await _list_rest(name, session, hello)

        # 持续运行，直到应用退出
        await stop.wait()

    except asyncio.CancelledError:
        logger.info(f"[MCP] {name}: 任务被取消")
    except Exception as e:
        logger.error(f"[MCP] ❌ {name}: 启动失败 - {no_url_secrets(e)}")
        _server_errors[name] = f"启动失败：{no_url_secrets(e)}"
    finally:
        # 无论成功失败，都标记就绪
        if _mine(name) and name in _server_ready_events and not _server_ready_events[name].is_set():
            _server_ready_events[name].set()
        # 关闭 session 和 transport（AsyncExitStack.__aexit__）
        try:
            await _close(name, stack, cfg, stop, "连接断了" if name in _sessions else "启动失败")
        finally:                                         # 关到一半又被催了一次（再取消）：记录照样要清
            _forget(name)
            logger.info(f"[MCP] {name}: 已断开")


# ═══════════════════════════════════════════════════════
# JSON Schema → Pydantic Model 转换
# ═══════════════════════════════════════════════════════

def _json_type(pschema: dict, type_map: dict):
    """一个参数的 Python 类型。认不出的一律 Any：参数结构已经原样给模型看了，真正的校验由 server 做，
    本地猜错会把对的参数拒掉——可选整数常写成 anyOf: [integer, null]，以前没有 "type" 就当字符串，
    模型按说明传 5 被说「参数不对」，传 "5" 反而放行。"""
    from typing import Any, Union
    declared = pschema.get("type")
    options = pschema.get("anyOf") or pschema.get("oneOf")
    if declared is None and isinstance(options, list) and options:
        kinds = [_json_type(o, type_map) if isinstance(o, dict) else Any for o in options]
    else:
        # 类型也可以写成列表（如 sequential-thinking 的 ["integer", "null"]）
        declared = declared if isinstance(declared, list) else [declared]
        kinds = [type(None) if t == "null" else type_map.get(t, Any) if isinstance(t, str) else Any
                 for t in declared]
    return Any if not kinds or Any in kinds else Union[tuple(kinds)]


def _schema_to_model(name: str, schema: dict):
    """把 MCP inputSchema（JSON Schema dict）转成 pydantic model。

    遍历 properties，按 type 映射；required 列表决定 Optional 与否。
    """
    from pydantic import create_model, Field

    props = schema.get("properties", {})
    required = set(schema.get("required", []))
    type_map = {
        "string": str,
        "integer": int,
        "number": float,
        "boolean": bool,
        "array": list,
        "object": dict,
    }
    field_defs = {}
    for pname, pschema in props.items():
        if not isinstance(pschema, dict):
            pschema = {}                       # JSON Schema 允许写 true（什么都行）
        py_type = _json_type(pschema, type_map)
        if pname not in required:
            py_type = Optional[py_type]
            field_defs[pname] = (py_type, Field(default=None, description=pschema.get("description", "")))
        else:
            field_defs[pname] = (py_type, Field(description=pschema.get("description", "")))
    # pydantic v2: create_model 返回 Model 类
    return create_model(name, **field_defs)


# ═══════════════════════════════════════════════════════
# LangChain Tool 包装器（纯同步，不调 run_coroutine_threadsafe）
# ═══════════════════════════════════════════════════════

def _build_mcp_tools(only: str | None = None) -> list:
    """遍历 _server_tools（已在 _server_loop 里填充），把每个远程 Tool 包装成 LangChain Tool。
    only 给了就只包这一个 server 的（晚连上的），名字避开已经注册过的。

    **纯同步**——不调 asyncio.run_coroutine_threadsafe，可安全在 _mcp_loop 线程调用。
    """
    from langchain_core.tools import StructuredTool

    all_tools = []
    # 防同 server 内不同原名清洗后撞名（如 search-web / search_web）互相覆盖
    _seen_names = {t.name for t in MCP_TOOLS} if only else set()

    for server_name, tools_list in _server_tools.items():
        if only and server_name != only:
            continue
        for mcp_tool in tools_list:
            # 包一个出错就跳过它：异常冒到守护线程会让整个事件循环退出，连已连上的 server 一起断
            try:
                all_tools.append(_wrap_mcp_tool(server_name, mcp_tool, _seen_names, StructuredTool))
            except Exception as e:
                logger.error(f"[MCP] {server_name} 的工具 {getattr(mcp_tool, 'name', '?')} "
                             f"包装失败，已跳过: {e}", exc_info=True)

    return all_tools


def _add_late_tools(name: str) -> None:
    """server 在工具表建好之后才连上（npx 第一次要先下载包，常常超过 15 秒）：把它的工具补进去。
    以前表只建一次，晚到的 server 显示已连接，describe 却一直说「没有提供工具」。

    在事件循环线程里调，和 _main 里建表的那一段不会交错。"""
    global MCP_TOOLS
    if not _tools_built or any(_meta(t).get("mcp_server") == name for t in MCP_TOOLS):
        return
    late = _build_mcp_tools(only=name)
    if not late:
        return
    MCP_TOOLS = MCP_TOOLS + late           # 换一个新列表：别的线程可能正在遍历旧的
    logger.info(f"[MCP] {name} 晚连上，补注册 {len(late)} 个工具: {[t.name for t in late]}")
    if not _loads_on_demand(_configured.get(name)):
        # 常驻的工具要进模型的工具表：重新绑定。建客户端可能要一会儿，别占着事件循环
        threading.Thread(target=_rebind_models, name="mcp-rebind", daemon=True).start()


def _rebind_models() -> None:
    try:
        from . import agent
        agent._BOUND_LLM_CACHE.clear()
        agent._activate_llm()
    except Exception as e:
        logger.warning(f"[MCP] 晚连上的工具没能绑定到模型: {e}")


def _field(obj, snake, camel, default=None):
    """mcp 2.x 的字段是下划线写法（input_schema / is_error），1.x 是驼峰（inputSchema / isError）；
    requirements 写的是 mcp>=1.9，两种都要认。"""
    value = getattr(obj, snake, None)
    if value is None:
        value = getattr(obj, camel, None)
    return default if value is None else value


def _wrap_mcp_tool(server_name, mcp_tool, _seen_names, StructuredTool):
    """把一个远程 Tool 包装成 LangChain StructuredTool。"""
    original_name = mcp_tool.name
    description = mcp_tool.description or f"MCP tool: {original_name}"
    input_schema = _field(mcp_tool, "input_schema", "inputSchema") or {"type": "object", "properties": {}}

    # 命名规则：mcp_{server}_{tool}（非法字符 → _，防撞内置工具）
    safe_name = re.sub(r"[^a-zA-Z0-9]", "_", original_name).strip("_")
    wrapped_name = f"mcp_{server_name}_{safe_name}"
    if wrapped_name in _seen_names:   # 撞名 → 加数字后缀，别让后者悄悄覆盖前者
        _suffix = 2
        while f"{wrapped_name}_{_suffix}" in _seen_names:
            _suffix += 1
        wrapped_name = f"{wrapped_name}_{_suffix}"
    _seen_names.add(wrapped_name)

    # display name 加 🔌 前缀
    MCP_DISPLAY_NAMES[wrapped_name] = f"🔌 {original_name}（{server_name}）"

    # 转成 pydantic model（StructuredTool 需要 pydantic model 作为 args_schema）
    args_model = _schema_to_model(f"{wrapped_name}Args", input_schema)

    # 用闭包正确捕获 server_name 和 original_name
    def _make_invoker(srv=server_name, tn=original_name):
        def _invoke(**kwargs) -> str:
            with _calling(srv):                          # 重连时不去打扰正在办事的服务
                return _call(**kwargs)

        def _call(**kwargs) -> str:
            sess = _sessions.get(srv)
            if sess is None:
                return f"错误：MCP Server '{srv}' 未连接"
            # 剔除 None：pydantic 给可选字段填的默认 None 不该发给 server，
            # 否则像 fetch 的 max_length 会被当 integer 校验、收到 None 直接报错。
            # 可选字段没传就省略，让 server 用它自己的默认值。
            call_args = {k: v for k, v in kwargs.items() if v is not None}
            try:
                future = asyncio.run_coroutine_threadsafe(
                    sess.call_tool(tn, arguments=call_args), _mcp_loop
                )
                # 分片等待：每 0.3s 检查一次 stop_flag，让用户点暂停能立刻生效，
                # 而不是傻等整个工具调用（最长 120s）返回。
                import concurrent.futures as _cf
                deadline = time.time() + 120
                result = None
                while True:
                    if state.stop_flag:
                        future.cancel()
                        return "已取消：用户停止了生成。"
                    try:
                        result = future.result(timeout=0.3)
                        break
                    except _cf.TimeoutError:
                        if time.time() > deadline:
                            future.cancel()
                            return "MCP 工具调用超时（120s）。"
                # result.content: list[TextContent | ImageContent | ...]
                parts = []
                for item in result.content:
                    if hasattr(item, "text"):
                        parts.append(item.text)
                    else:
                        parts.append(str(item))
                text = "\n".join(parts) or "(工具未返回内容)"
                # 工具自己报的错（is_error）要说明是错：不标的话，模型会把报错文字当成正常结果
                if _field(result, "is_error", "isError", False):
                    return f"MCP 工具报错：{text}"
                return text
            except Exception as e:
                logger.error(f"[MCP] 工具 {tn} 调用失败: {e}")
                return f"MCP 工具执行失败: {e}"
        return _invoke

    invoker = _make_invoker()

    tool = StructuredTool(
        name=wrapped_name,
        description=f"[MCP:{server_name}] {description}",
        args_schema=args_model,
        func=invoker,
        # 按需加载用：哪个 server 的哪个工具、原始说明和参数结构（describe_mcp_tools 原样给模型看）。
        # mcp_read_only：server 自己声明的只读（MCP 规范的 readOnlyHint）——子 Agent 只能调这种
        metadata={"mcp_server": server_name, "mcp_tool": original_name,
                  "mcp_description": description, "mcp_schema": input_schema,
                  "mcp_read_only": _declares_read_only(mcp_tool)},
    )
    return tool


def _declares_read_only(mcp_tool) -> bool:
    """server 有没有声明这个工具只读（annotations.readOnlyHint 为 true）。没写、写 false、
    写成别的都算没声明——这只是 server 的自述，拿来放宽子 Agent 的限制，宁可少放不能多放。"""
    annotations = getattr(mcp_tool, "annotations", None)
    if annotations is None:
        return False
    return _field(annotations, "read_only_hint", "readOnlyHint") is True


# ═══════════════════════════════════════════════════════
# 守护线程入口
# ═══════════════════════════════════════════════════════

def _background_thread(servers: dict):
    """守护线程：运行 asyncio loop，管理所有 MCP 连接。"""
    global _mcp_loop, _shutdown_event, _tools_built, _tasks, _lingering

    tasks = _tasks = {}                                  # 这一代自己的：上一代没退干净的线程晚收尾时清的是它自己那个，碰不到这里
    slow = _lingering = set()                            # 同上：重连时没等到的旧任务，这一代的
    _fix_windows_asyncio()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    stop = _shutdown_event = asyncio.Event()
    _mcp_loop = loop

    async def _main():
        global MCP_TOOLS, _tools_built

        # 为每个 server 创建就绪信号
        for name in servers:
            _server_ready_events[name] = asyncio.Event()

        # 并发启动所有 server。任务按名字记着：重连时只停变了的那几个（_resync）
        for name, cfg in servers.items():
            tasks[name] = asyncio.create_task(_server_loop(
                name=name,
                cfg=cfg,
                stop=stop,
            ))

        # 等待所有 server 就绪（完成连接或超时）；中间叫关就不等了
        ready, closing = asyncio.gather(*(_server_ready_events[n].wait() for n in servers)), asyncio.ensure_future(stop.wait())
        await asyncio.wait({ready, closing}, timeout=READY_S, return_when=asyncio.FIRST_COMPLETED)
        in_time = ready.done()
        ready.cancel(), closing.cancel()
        if in_time:
            logger.info("[MCP] 所有 Server 就绪信号已收到")
        elif not stop.is_set():
            ready = [n for n, ev in _server_ready_events.items() if ev.is_set()]
            not_ready = [n for n, ev in _server_ready_events.items() if not ev.is_set()]
            logger.warning(f"[MCP] 等待超时：已就绪 {ready}，未就绪 {not_ready}")

        # 纯同步遍历 _server_tools 构建 LangChain Tool 列表（无死锁风险）
        MCP_TOOLS = _build_mcp_tools()
        _tools_built = True                # 之后才连上的由 _add_late_tools 补
        if MCP_TOOLS:
            logger.info(f"[MCP] 共注册 {len(MCP_TOOLS)} 个远程工具: "
                        f"{[t.name for t in MCP_TOOLS]}")
        else:
            logger.info("[MCP] 未注册任何远程工具（所有 Server 可能启动失败）")

        # 保持运行直到 shutdown
        await stop.wait()

        # shutdown 后取消所有 server task（重连时新起的也在里面），正在做的那次重连也不等了
        doomed = list(tasks.values()) + ([_resyncing] if _resyncing is not None else [])
        late = list(slow)                                # 重连时关得慢、没等到的旧任务：也催一次，但不陪它等到底
        for t in doomed + late:
            t.cancel()
        await asyncio.gather(*doomed, return_exceptions=True)
        if late:
            await asyncio.wait(late, timeout=2)
        tasks.clear()

    try:
        loop.run_until_complete(_main())
    except Exception as e:
        logger.error(f"[MCP] 守护线程异常退出: {e}")
    finally:
        loop.close()
        logger.info("[MCP] 后台线程已退出")


# ═══════════════════════════════════════════════════════
# 公开 API（UI 主线程调用）
# ═══════════════════════════════════════════════════════

_bg_thread: Optional[threading.Thread] = None
_starting = threading.RLock()            # 起和关一个一个来：启动那次还没连完就改设置、停用插件，两条线程会各连各的，旧的那批没人关


def init_mcp() -> list:
    """读取配置 → 启动 MCP 守护线程 → 等待就绪 → 返回 MCP_TOOLS 列表。

    此函数**同步阻塞**（最多约 15 秒，等待 server 启动），应在 UI Worker 线程中调用。
    若 mcp 未安装，静默返回空列表。
    """
    with _starting:
        mine = _start()
    # 等待守护线程完成工具注册（最多 20 秒）。在锁外面等：这时候叫重连，不用等这批连完
    for _ in range(200):
        if mine is None or not mine.is_alive() or _tools_built:
            break
        time.sleep(0.1)
    return list(MCP_TOOLS)


def _start():
    """起守护线程，等它能听见「该关了」就回来。返回那条线程；没有要连的是 None。"""
    global _bg_thread, _tools_built
    if _bg_thread and _bg_thread.is_alive():
        _stop()
    servers = _load_mcp_config()
    if not servers:
        logger.info("[MCP] 未配置任何 mcp_server，跳过 MCP 初始化")
        return None

    # 检测 mcp 包是否可用
    try:
        import mcp  # noqa: F401
    except ImportError:
        logger.warning("[MCP] 未安装 mcp 包（pip install mcp），MCP 功能不可用")
        return None

    logger.info(f"[MCP] 发现 {len(servers)} 个 Server 配置: {list(servers.keys())}")
    _configured.update(servers)
    _tools_built = False

    _bg_thread = threading.Thread(
        target=_background_thread,
        args=(servers,),
        daemon=True,
        name="mcp-daemon",
    )
    _bg_thread.start()
    for _ in range(500):
        if _mcp_loop is not None or not _bg_thread.is_alive():
            break
        time.sleep(0.01)
    return _bg_thread


def get_mcp_display_names() -> dict[str, str]:
    """返回 MCP 工具的 wrapped_name → display name 映射。"""
    return dict(MCP_DISPLAY_NAMES)


def is_mcp_tool(name: str) -> bool:
    """判断工具名是否是 MCP 远程工具。"""
    return name.startswith("mcp_")


def shutdown():
    """通知 MCP 后台线程退出（应用关闭时调用）。"""
    global _bg_thread, MCP_TOOLS

    if _mcp_loop is None or _shutdown_event is None:
        return

    # .set() 是同步方法，用 call_soon_threadsafe 调度到 loop 线程执行。后台线程可能自己已经退了（出过异常、关过一次），
    # 循环关着就没什么要通知的；抛出去的话，改了 MCP 设置重连也跟着失败，只能重启程序
    try:
        _mcp_loop.call_soon_threadsafe(_shutdown_event.set)
    except RuntimeError as e:
        logger.info(f"[MCP] 后台线程早已退出：{e}")

    # 等待线程结束。每个服务自己有两三秒体面退出的时间，不退的会被结束
    if _bg_thread and _bg_thread.is_alive():
        _bg_thread.join(timeout=10)

    MCP_TOOLS = []
    logger.info("[MCP] 已关闭所有 MCP 连接")


def stale(names) -> None:
    """这几个服务配置没变也要重连（下次 restart 时）：刚登录 / 退出登录的、插件换了一份的、用户点名要重连的。"""
    _stale.update(str(n) for n in names)


def restart() -> list:
    """按 config.json 里现在的 mcp_servers 重连（设置热更新、加删服务、登录以后）。同步阻塞（最多约半分钟），在后台线程调。

    **只动变了的**：配置没变、连着、问一声还应的服务，连接原样留着——本机起的不用重起（npx 的要好几秒），别的会话
    正在调的工具不断，工具表里它们的工具还是原来那几个对象。重连的是：新加的、配置改了的、没连上的（出过错、要登录的）、
    问了不应的、被点名的（stale）。删掉的停掉。
    后台线程不在、第一批工具表还没建好、新配置里一个服务都没有时，照老办法：全部关掉，从头再连。"""
    global _stale
    with _starting:
        forced, _stale = _stale, set()                   # 换一个新的：这会儿别的线程点的名落在哪一个里都不丢
        loop, thread = _mcp_loop, _bg_thread
        if _shutdown_event is not None and _shutdown_event.is_set():
            # 要退出了（shutdown 已经叫过）：不再连，也不等。后台线程退没退完都一样——退完了再照老办法连，就是在关程序的
            # 时候把全部服务又起一遍，没有人会再去关它们。（_stop 之后这个记号是空的，不走这里。）
            return list(MCP_TOOLS)
        if thread is not None and thread.is_alive() and loop is not None and _shutdown_event is not None and _tools_built:
            new = _load_mcp_config()
            if new:
                try:
                    asyncio.run_coroutine_threadsafe(_resync(new, forced), loop).result(timeout=READY_S + PING_S + 30)
                    return list(MCP_TOOLS)
                except concurrent.futures.CancelledError:        # 正在退出（shutdown 把这次重连取消了）：不再连
                    return list(MCP_TOOLS)
                except Exception as e:                   # 循环刚好关了、哪个服务关不掉拖住了：照老办法
                    logger.warning(f"[MCP] 只重连变了的没做成（{type(e).__name__}: {no_url_secrets(e)}），改成全部重连")
        _stop()
    return init_mcp()


async def _still_there(names) -> set:
    """连着的这些还应不应声：各问一声（ping），PING_S 秒不回、连接已经断了的算不在了。
    回「不认识这个请求」的也算在——它是活的，只是没实现 ping。**例外**：不带会话编号的远程服务入口没了（HTTP 404），
    mcp 库把它也写成「没有这个方法」，说的话是固定的 "Not Found"——那是不在了。"""
    async def ask(name):
        try:
            await asyncio.wait_for(_sessions[name].send_ping(), PING_S)
            return name
        except asyncio.CancelledError:
            raise
        except Exception as e:
            error = getattr(e, "error", None)
            code = getattr(e, "code", None) if getattr(e, "code", None) is not None else getattr(error, "code", None)
            said = getattr(e, "message", None) or getattr(error, "message", None) or ""
            return name if code == -32601 and said != "Not Found" else None      # JSON-RPC 的「没有这个方法」
    return {n for n in await asyncio.gather(*(ask(n) for n in names)) if n}


async def _resync(new: dict, forced: set) -> None:
    """在事件循环里：把连接对到新配置上，只动要动的（见 restart）。"""
    global MCP_TOOLS, _configured, _resyncing
    _resyncing = asyncio.current_task()
    try:
        old = _configured
        same = [n for n in new if new[n] == old.get(n) and n not in forced and n in _tasks and not _tasks[n].done()]
        with _calls_lock:
            busy = set(_calls)                           # 正有调用在跑的：活着，不问
        asked = [n for n in same if n in _sessions and n not in busy]       # 问之前记下问了谁：问的这几秒里才连上的没被问过，不能算「问了不应」
        there = await _still_there(asked)
        # 没变、还在连的（没出错）也留着：别打断它。问的这几秒里连失败了的（任务结束了）不留，这一轮就重试
        kept = {n for n in same if (n not in asked or n in there) and n in _tasks and not _tasks[n].done()}
        drop = [n for n in dict.fromkeys([*old, *_tasks]) if n not in kept]
        fresh = [n for n in new if n not in kept]
        logger.info(f"[MCP] 重连：留着 {sorted(kept)}，停掉 {drop}，新起 {fresh}")

        # 停，等它们关完再起同名的新任务——本机起的进程要真的没了（插件的文件夹才挪得动，也不会同一个服务跑两份）。
        # 但不陪关不掉的等：远程服务不回话时，关连接那一下（告诉它会话结束）库要等它几十秒到几分钟。到 STOP_S 再催一次
        # （再取消能打断那一下），还不完就往下走：它名下的记录这里替它清掉，它晚收尾时不会再动（_mine）。
        # STOP_S 要比本机服务正常收尾的时间长（库等进程自己退、再结束它，约 5 秒）：第二次取消会打穿库收尾时的保护，
        # 进程就没人结束了。
        doomed = {_tasks[n]: n for n in drop if n in _tasks}
        _stopping.update(doomed)
        for task in doomed:
            task.cancel()
        late = set()
        if doomed:
            _done, late = await asyncio.wait(doomed, timeout=STOP_S)
        if late:
            logger.warning(f"[MCP] 关得慢，不等了：{sorted(doomed[t] for t in late)}")
            for task in late:
                task.cancel()
            _done, late = await asyncio.wait(late, timeout=2)
        for task in late:                                # 还是没完的：记着，退出时一起取消；它关完之前报的错还是不算
            _lingering.add(task)
            task.add_done_callback(_lingering.discard)
            task.add_done_callback(_stopping.discard)
        _stopping.difference_update(t for t in doomed if t not in late)
        gone = {t.name for t in MCP_TOOLS if _meta(t).get("mcp_server") in drop}
        MCP_TOOLS = [t for t in MCP_TOOLS if t.name not in gone]           # 换一个新列表：别的线程可能正在遍历旧的
        for wrapped in gone:
            MCP_DISPLAY_NAMES.pop(wrapped, None)
        for n in drop:
            _tasks.pop(n, None)
            _server_ready_events.pop(n, None)
            _server_errors.pop(n, None)
            # 关完了的自己已经清过。没关完的清不了了（名下不再是它）：不替它清，「连没连上」「有几个工具」说的还是旧的那份
            for held in (_exit_stacks, _sessions, _server_tools, _server_rest):
                held.pop(n, None)

        # 起。哪个连上了，它的工具当场并进工具表（_add_late_tools，和启动时晚连上的同一条路），不等同一批里慢的；
        # 这里只是等一等，让回去的人看得到结果。等不到的（npx 头一回要下载）之后连上了照样并进去
        _configured = dict(new)                          # 换一个新字典：别的线程可能正在遍历旧的（系统提示里的目录）
        for n in fresh:
            _server_ready_events[n] = asyncio.Event()
            _tasks[n] = asyncio.create_task(_server_loop(name=n, cfg=new[n], stop=_shutdown_event))
        if fresh:
            ready = asyncio.gather(*(_server_ready_events[n].wait() for n in fresh))
            closing = asyncio.ensure_future(_shutdown_event.wait())
            await asyncio.wait({ready, closing}, timeout=READY_S, return_when=asyncio.FIRST_COMPLETED)
            ready.cancel(), closing.cancel()
    finally:
        _resyncing = None


def reconnect_one(name: str = "", reconnect=None) -> str:
    """/mcp reconnect [名字]：重连一个服务，不给名字是全部。配置没变也重连——本机起的服务改了程序、连接半死不活的时候用。
    同步阻塞，在后台线程里叫。返回给用户看的话。"""
    servers = _load_mcp_config()
    if name and name not in servers:
        return f"没有叫「{name}」的 MCP 服务。配置里有：{'、'.join(servers) or '（没有）'}"
    stale([name] if name else servers)
    (reconnect or restart)()
    if not name:
        return overview()
    if name in _server_errors:
        return f"「{name}」重连了，没连上：{_server_errors[name]}"
    if name not in _sessions:
        return f"「{name}」还在连接，过一会儿打 /mcp 看看。"
    return f"「{name}」重连好了（{len(_server_tools.get(name) or [])} 个工具）。"


def _login_hint(name: str, cfg, exc, seen=()) -> str:
    """没配登录的服务回了 401：多半是要登录的，告诉用户怎么配。seen：这次连接里服务回过的状态码。"""
    texts, todo, walked = [], [exc], set()
    while todo:
        one = todo.pop()
        if one is None or id(one) in walked:
            continue
        walked.add(id(one))
        texts.append(str(one))
        todo += [*getattr(one, "exceptions", ()), one.__cause__, one.__context__]
    if (401 not in seen and "401" not in " ".join(texts)) or (isinstance(cfg, dict) and cfg.get("oauth")):
        return ""
    return f"（服务回的是 401，这个服务像是要登录：在它的配置里加 \"oauth\": true，再在对话里打 /mcp login {name}；用密钥的写进 \"headers\"）"


async def _sign_in(name: str, url: str, transport: str, headers: dict, wants: dict, open_browser) -> None:
    """带着「可以开浏览器」的登录连一次，握手成了就算登录好（令牌这时已经存下）。"""
    from . import mcp_auth
    auth, callback = _auth(name, url, wants, open_browser=open_browser)
    try:
        async with contextlib.AsyncExitStack() as stack:
            await _handshake(stack, url, transport, headers=headers, auth=auth)
    except BaseException as e:
        own_app = mcp_auth.own_app_needed(e, auth, mcp_auth.redirect_uri(wants))
        if own_app is None:
            raise
        raise own_app from None                          # 库报的是「Registration failed: 404 加一整页 HTML」
    finally:
        await callback.close()


def login_result(name: str, open_browser, reconnect=None) -> tuple[str, str]:
    """登录一个 MCP 服务。会开浏览器，等用户在里面登录、同意，最多等几分钟；好了以后重连全部服务。同步阻塞，在后台线程里叫。

    返回 (怎么个结果, 给人看的一句话)。结果："connected" 登录好了也连上了；"own_app" 这个服务要用户先在它那边建一个应用，
    再试也一样；"refused" 浏览器里同意了，服务却不肯给令牌（Client ID / Client Secret、应用那边的设置对不上）；
    "other" 别的（没登录成，或者登录好了还没连上）。
    reconnect：登录好以后怎么重连。界面给的是 config_apply.restart_mcp（重连完还要让模型按新的工具重新绑定）。"""
    from . import mcp_auth
    cfg = _load_mcp_config().get(name)
    if not isinstance(cfg, dict):
        return "other", f"没有叫「{name}」的 MCP 服务。配置里有：{'、'.join(_load_mcp_config()) or '（没有）'}"
    url, wants = cfg.get("url"), mcp_auth.settings(cfg)
    if not url or cfg.get("transport", "stdio") not in ("sse", "streamable_http", "auto"):
        return "other", f"「{name}」是在本机起的服务，没有登录这回事（密钥写在它的 env 里）。"
    if not wants:
        return "other", f"「{name}」没有配登录。在 config.json 里它那一条加上 \"oauth\": true（要自己建应用的服务写 client_id / client_secret），再来登录。"
    if open_browser is None:
        return "other", "现在没有界面，开不了浏览器，登录不了。"
    try:
        _fix_windows_asyncio()
        asyncio.run(asyncio.wait_for(_sign_in(name, url, cfg.get("transport", "stdio"), _headers(cfg), wants, open_browser),
                                     mcp_auth.LOGIN_TIMEOUT_S + 60))
    except Exception as e:
        needed = mcp_auth.find_login_needed(e)
        why = needed or _why(e)
        logger.warning(f"[MCP] {name}: 登录没成 - {why}")
        kind = "own_app" if isinstance(needed, mcp_auth.OwnAppNeeded) else "refused" if needed is None and mcp_auth.token_refused(e) else "other"
        return kind, f"「{name}」登录没成：{why}"
    stale([name])                                        # 配置没变，可令牌换了：连着的也要带着新令牌重连
    (reconnect or restart)()
    problem = _server_errors.get(name)
    if problem:
        return "other", f"「{name}」登录好了，但是连接没成：{problem}"
    if name not in _sessions:
        return "other", f"「{name}」登录好了，还在连接，过一会儿打 /mcp 看看。"
    return "connected", f"「{name}」登录好了，已经连上（{len(_server_tools.get(name) or [])} 个工具）。"


def login(name: str, open_browser, reconnect=None) -> str:
    """用户自己要登录（对话里打 /mcp login 名字）：login_result 的那句话。要自己建应用的，接着说建好以后怎么办。"""
    kind, said = login_result(name, open_browser, reconnect)
    if kind == "own_app":
        said += f"\n建好以后跟灵犀说「用我自己建的应用登录 {name}」，它会弹出框让你填 Client ID 和 Client Secret。"
    elif kind == "refused" and (hint := refused_hint(name)):
        said += f"\n{hint}核对好以后跟灵犀说「用我自己建的应用登录 {name}」，重新填一遍。"
    return said


def refused_hint(name: str) -> str:
    """服务不肯给令牌时，该核对什么。用的是自己建的应用才说（自动登记的没有可核对的）；不是返回空串。"""
    from . import mcp_auth
    cfg = _load_mcp_config().get(name)
    wants = mcp_auth.settings(cfg) if isinstance(cfg, dict) else None
    if not wants or not wants["client_id"]:
        return ""
    secret = "Client ID 和 Client Secret 填得对不对" if wants["client_secret"] else "Client ID 填得对不对（这次没填 Client Secret：有的服务还是要，填上再试）"
    return f"服务不肯给令牌，上面是它的原话。要核对：{secret}；应用里填的回调地址是不是 {mcp_auth.redirect_uri(wants)}。"


def logout(name: str, reconnect=None) -> str:
    """退出登录：删掉存着的令牌，重连（这个服务会变成「要登录」）。"""
    from . import mcp_auth
    if name not in _load_mcp_config():
        return f"没有叫「{name}」的 MCP 服务。"
    had = mcp_auth.forget(name)
    if had:
        stale([name])                                    # 配置没变，可它连着用的是刚删掉的令牌：重连以后才是「要登录」
        (reconnect or restart)()
    return f"「{name}」已经退出登录。" if had else f"「{name}」本来就没有登录着。"


def overview() -> str:
    """/mcp：配了哪些服务、各是什么状态。"""
    from . import mcp_auth
    servers = _load_mcp_config()
    if not servers:
        return "还没有配 MCP 服务。在 config.json 的 mcp_servers 里加（设置窗口左下角的「config」按钮打开它所在的目录；写法见 config.example.json）。"
    lines = ["MCP 服务："]
    for name, cfg in servers.items():
        cfg = cfg if isinstance(cfg, dict) else {}
        where = no_url_secrets(cfg.get("url")) if cfg.get("url") else "本机起的"
        if name in _server_errors:
            state = _server_errors[name]
        elif name in _sessions:
            state = f"已连接，{len(_server_tools.get(name) or [])} 个工具"
        else:
            state = "还没连上"
        signed = "　已登录" if cfg.get("url") and mcp_auth.settings(cfg) and mcp_auth.has_tokens(name, cfg["url"]) else ""
        lines.append(f"  {name}　{where}　{state}{signed}")
    lines.append("登录：/mcp login 名字　退出登录：/mcp logout 名字")
    return "\n".join(lines)


def _stop() -> None:
    global _mcp_loop, _shutdown_event, _tasks, _lingering
    shutdown()
    _server_tools.clear()
    _server_ready_events.clear()
    MCP_DISPLAY_NAMES.clear()
    _exit_stacks.clear()
    _sessions.clear()
    _configured.clear()
    _server_errors.clear()
    _tasks = {}                                          # 换一个新的：没退干净的旧线程还拿着它自己那个
    _lingering = set()
    _stopping.clear()
    _mcp_loop = None
    _shutdown_event = None


# ═══════════════════════════════════════════════════════
# 按需加载
# ═══════════════════════════════════════════════════════
# 每个 server 在 config.json 里可以写 "load"：
#   "always"           工具直接放进工具表，每次请求都带上全部说明
#   "on_demand"（默认） 工具表里不放；系统提示只列一行目录（名字 + "description"），
#                      模型要用时 describe_mcp_tools 查说明、call_mcp_tool 转发调用
# 工具表因此一直是那一份：几个 server 的说明动辄几千 token，每次都带太贵；而 server 晚连上、
# 或用到才把工具加进工具表，都会改动请求前缀，让后面整段对话的缓存失效。

def _meta(tool) -> dict:
    return getattr(tool, "metadata", None) or {}


def _loads_on_demand(cfg) -> bool:
    return not (isinstance(cfg, dict) and cfg.get("load") == "always")


def on_demand_servers() -> list[str]:
    """按需加载的 server（配置了的就算，不管连没连上）。"""
    return [n for n, c in _configured.items() if _loads_on_demand(c)]


def always_loaded_tools() -> list:
    """直接放进工具表的 MCP 工具（"load": "always" 的 server）。"""
    return [t for t in MCP_TOOLS if not _loads_on_demand(_configured.get(_meta(t).get("mcp_server")))]


def catalog_text() -> str:
    """系统提示里的按需服务目录。只看配置，连没连上都不变（不然连上的那一刻前缀就变了）。"""
    names = on_demand_servers()
    if not names:
        return ""
    lines = []
    for n in names:
        desc = str(_configured[n].get("description") or "").strip()
        lines.append(f"- {n}：{desc}" if desc else f"- {n}")
    return ("\n\n# 外部工具服务（MCP）\n"
            "下面这些服务的工具不在工具列表里。要用时先用 describe_mcp_tools 看它有哪些工具、"
            "参数怎么填，再用 call_mcp_tool 调用。\n" + "\n".join(lines))


def _server_problem(server: str) -> str:
    """server 用不了的原因；能用返回空串。"""
    if server not in _configured:
        return f"没有叫 {server} 的 MCP 服务。配置了的有：{'、'.join(_configured) or '（没有）'}"
    if server in _server_errors:
        return f"MCP 服务 {server} 没连上：{_server_errors[server]}"
    if server not in _sessions or not _tools_built:      # 连上了但工具表还没建好（在等别的 server）也算
        return f"MCP 服务 {server} 还没连上（可能还在启动），过一会儿再试。"
    return ""


def _server_tool_list(server: str) -> list:
    return [t for t in MCP_TOOLS if _meta(t).get("mcp_server") == server]


def _schema_text(tool) -> str:
    schema = dict(_meta(tool).get("mcp_schema") or {})
    schema.pop("$schema", None)   # 只是声明用的哪版 JSON Schema，对填参数没用
    return json.dumps(schema, ensure_ascii=False)


def describe(server: str) -> str:
    """一个 server 的全部工具：名字、说明、参数结构。"""
    problem = _server_problem(server)
    if problem:
        return problem
    blocks = [f"## {_meta(t)['mcp_tool']}\n{str(_meta(t).get('mcp_description') or '').strip()}\n"
              f"参数：{_schema_text(t)}" for t in _server_tool_list(server)]
    rest = _rest_text(server)
    if not blocks:
        return f"MCP 服务 {server} 没有提供工具。" + rest
    return (f"{server} 的工具（用 call_mcp_tool 调用，arguments 按「参数」填）：\n\n"
            + "\n\n".join(blocks)) + rest


def _line(text, size=200) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[:size] + "…"


def _rest_text(server: str) -> str:
    """资源和提示词，接在工具后面。"""
    rest, out = _server_rest.get(server) or {}, []
    readable = [f"- {r.uri}" + (f"：{_line(getattr(r, 'description', '') or getattr(r, 'name', ''))}" if getattr(r, "description", "") or getattr(r, "name", "") else "") for r in rest.get("resources", [])[:100]]
    readable += [f"- {_field(t, 'uri_template', 'uriTemplate')}（{{}} 里换成要查的）" + (f"：{_line(t.description)}" if getattr(t, "description", "") else "") for t in rest.get("templates", [])[:50]]
    if readable:
        more = len(rest["resources"]) - 100
        out.append("资源（用 read_mcp 的 uri 读）：\n" + "\n".join(readable) + (f"\n……还有 {more} 个没列" if more > 0 else ""))
    if rest.get("prompts"):
        out.append("提示词（用 read_mcp 的 prompt 取）：\n" + "\n".join(
            f"- {p.name}" + (f"（{'、'.join(a.name + ('' if a.required else '，可不填') for a in p.arguments)}）" if getattr(p, "arguments", None) else "") + (f"：{_line(p.description)}" if getattr(p, "description", "") else "") for p in rest["prompts"][:50]))
    return "".join("\n\n" + x for x in out)


def _wait(coro, seconds: int = 60):
    """在连接那个线程上跑，这边分片等：点了停止马上放手。"""
    import concurrent.futures as cf
    future, end = asyncio.run_coroutine_threadsafe(coro, _mcp_loop), time.time() + seconds
    while True:
        try:
            return future.result(timeout=0.3)
        except cf.TimeoutError:
            if state.stop_flag or time.time() > end:
                future.cancel()
                raise RuntimeError("用户停止了" if state.stop_flag else f"{seconds} 秒没有回应") from None


def read(server: str, uri: str = "", prompt: str = "", arguments: dict | None = None):
    """读一个资源，或者取一段提示词。返回 [(文字 或 None, 图片 / 文件的内容 或 None, 类型)]；读不了是一句说明。"""
    if problem := _server_problem(server):
        return problem
    if bool(uri) == bool(prompt):
        return "uri 和 prompt 给一个：读资源给 uri，取提示词给 prompt"
    session = _sessions[server]
    try:
        if uri:
            with _calling(server):
                got = _wait(_read_uri(session, uri))
            return [(getattr(c, "text", None), getattr(c, "blob", None), str(_field(c, "mime_type", "mimeType") or "")) for c in got.contents]
        with _calling(server):
            got = _wait(session.get_prompt(prompt, arguments={k: str(v) for k, v in (arguments or {}).items()}))
        return [(f"[{m.role}] " + str(getattr(m.content, "text", None) or f"（{getattr(m.content, 'type', '别的内容')}）"), None, "text/plain") for m in got.messages]
    except Exception as e:
        return f"MCP 服务 {server} 没给：{e}"


async def _read_uri(session, uri: str):
    try:
        return await session.read_resource(uri)
    except (AttributeError, TypeError):                  # mcp 1.x 要网址对象
        from pydantic import AnyUrl
        return await session.read_resource(AnyUrl(uri))


def find_tool(server, tool):
    """按 server 名和工具原名找包装好的工具；没有返回 None。"""
    for t in MCP_TOOLS:
        if _meta(t).get("mcp_server") == server and _meta(t).get("mcp_tool") == tool:
            return t
    return None


def forwarded_tool_name(name: str, args) -> Optional[str]:
    """这次调用实际会调哪个 MCP 工具（包装名）：直接调 mcp_* 就是它自己；call_mcp_tool 转发的按
    server / tool 找。不是 MCP 调用、或转发找不到工具 / 参数不是对象（什么都不会调）返回 None。
    执行前的确认卡、工作区改动追踪都按它判断，"记住"的规则也按真实工具记。"""
    if name.startswith("mcp_"):
        return name
    if name == "call_mcp_tool" and isinstance(args, dict) and isinstance(args.get("arguments", {}), dict):
        found = find_tool(args.get("server"), args.get("tool"))
        return found.name if found is not None else None
    return None


def claude_style_name(wrapped_name: str) -> str:
    """包装名对应的 Claude Code 写法 mcp__服务__工具原名（钩子的 matcher 用）；找不到返回空串。"""
    for t in MCP_TOOLS:
        if t.name == wrapped_name:
            meta = _meta(t)
            if meta.get("mcp_server") and meta.get("mcp_tool"):
                if whose := (_configured.get(meta["mcp_server"]) or {}).get("plugin"):       # 插件带的，那边叫 plugin_插件_服务
                    return "mcp__plugin_" + re.sub(r"[^\w-]", "_", "_".join(whose), flags=re.A) + f"__{meta['mcp_tool']}"
                return f"mcp__{meta['mcp_server']}__{meta['mcp_tool']}"
    return ""


def declared_read_only(wrapped_name: str) -> bool:
    """包装名对应的 MCP 工具是否由 server 声明为只读；找不到工具算没声明。"""
    for t in MCP_TOOLS:
        if t.name == wrapped_name:
            return _meta(t).get("mcp_read_only") is True
    return False


def call(server: str, tool: str, arguments: dict) -> str:
    """转发调用一个 MCP 工具。参数不对时把它的参数结构一起回给模型，让它改了再调。"""
    problem = _server_problem(server)
    if problem:
        return problem
    found = find_tool(server, tool)
    if found is None:
        have = "、".join(_meta(t)["mcp_tool"] for t in _server_tool_list(server)) or "（没有）"
        return f"MCP 服务 {server} 没有工具 {tool}。它有：{have}"
    from pydantic import ValidationError
    try:
        return found.invoke(arguments or {})
    except ValidationError as e:
        # 只留哪个参数、错在哪（pydantic 默认的文字还带输入回显和文档链接，对模型没用）
        wrong = "；".join(f"{'.'.join(map(str, err['loc'])) or '参数'}：{err['msg']}" for err in e.errors())
        return f"参数不对（{wrong}）。{tool} 的参数：{_schema_text(found)}"
