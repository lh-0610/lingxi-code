"""MCP 远程服务的登录（OAuth）：令牌放哪、什么时候开浏览器、回调怎么收。

很多托管的 MCP 服务（Slack、Notion、Linear……）要先在浏览器里登录、点同意，客户端拿到令牌才连得上。协议那一套
（找授权服务器、PKCE、换令牌、到期了续）用 mcp 库自带的 OAuthClientProvider。这里管它不管的三样：

- **令牌存在哪**：数据目录下 `mcp_auth/<服务名>.json`，和服务的网址绑在一起——配置里的网址换了，旧令牌不会发给新地址。
- **什么时候开浏览器**：只在用户自己要登录的时候（对话里打 `/mcp login 名字`）。平时连接时发现要登录，只说「要登录」，不自己开。
- **回调**：登录完浏览器跳回本机 `http://localhost:端口/callback`。只在等的那几分钟里听这个端口，只听本机，拿到授权码就关。
  写 localhost 不写 127.0.0.1：要自己建应用的服务，回调地址得事先填进它那边，Slack 的文档只说本机回调认 `http://localhost`，
  别的 MCP 客户端（Claude Code）用的也是它。哪个服务只认 127.0.0.1 的，在它的 oauth 里写 `"callback_host": "127.0.0.1"`。

配置（config.json 的 mcp_servers 里，远程服务那一条）：
    "oauth": true                                          服务支持自动登记客户端的（多数）
    "oauth": {"client_id": "…", "client_secret": "…"}      要自己建应用的（Slack：api.slack.com/apps）
    可选 "scopes": "a b"：只要这些权限。不写就是服务那边列出来的全部（mcp 库的做法），Slack 那是三十多项、读写都有
    可选 "callback_port": 33418、"callback_host": "127.0.0.1"（默认 localhost）
"""
import asyncio
import errno
import hashlib
import json
import os
import re
import time
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from . import paths
from .paths import logger

DEFAULT_PORT = 33418           # 回调听的端口。自己建应用的服务（Slack）要把 http://localhost:33418/callback 填进它的 Redirect URLs
LOGIN_TIMEOUT_S = 300          # 开了浏览器以后最多等这么久
CLIENT_NAME = "灵犀 Code"
_PAGE = ("<!doctype html><meta charset=utf-8><title>灵犀 Code</title>"
         "<body style='font-family:sans-serif;padding:3em'><h2>{}</h2><p>{}</p></body>")


class LoginNeeded(Exception):
    """这个服务要登录（或者登录过期了），而现在不是用户自己要登录的时候：不开浏览器，把这句话报上去。"""


class OwnAppNeeded(LoginNeeded):
    """这个服务不让客户端自动登记（Slack）：要用户先在它那边建一个应用，拿 Client ID / Client Secret 来登录。再试多少次都一样。"""


class Refused(Exception):
    """换令牌时服务明说不给（400 / 401 / 403，或者 200 而正文说的是拒绝）。库报的「换令牌没成」里还有服务一时出错（5xx、429）、
    给了令牌但库不认它的格式——那些不算，再试一次可能就好。真抛出来的是 provider() 里的 TokenRefused（同时是库的 OAuthTokenError）。"""


def settings(cfg) -> dict | None:
    """这个服务配没配登录。配了：{client_id, client_secret, scopes, port, host}（没填的是空串）；没配是 None。"""
    raw = cfg.get("oauth") if isinstance(cfg, dict) else None
    if not raw:
        return None
    raw = raw if isinstance(raw, dict) else {}
    scopes = raw.get("scopes") or raw.get("scope") or ""
    try:
        port = int(raw.get("callback_port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    host = str(raw.get("callback_host") or "").strip().lower()
    return {"client_id": str(raw.get("client_id") or "").strip(), "client_secret": str(raw.get("client_secret") or "").strip(),
            "scopes": " ".join(str(s) for s in scopes) if isinstance(scopes, (list, tuple)) else str(scopes).strip(),
            "port": port if 1024 <= port <= 65535 else DEFAULT_PORT, "host": host if host in ("localhost", "127.0.0.1") else "localhost"}


def redirect_uri(wants: dict | None = None) -> str:
    """登录完浏览器跳回来的地址：建应用时要填进服务那边的就是它。"""
    wants = wants or {}
    return f"http://{wants.get('host') or 'localhost'}:{wants.get('port') or DEFAULT_PORT}/callback"


def find(exc, kind):
    """异常里（包括被 anyio 包进异常组的、作为起因带着的）头一个是 kind 的那个；没有是 None。"""
    seen, todo = set(), [exc]
    while todo:
        one = todo.pop()
        if one is None or id(one) in seen:
            continue
        seen.add(id(one))
        if isinstance(one, kind):
            return one
        todo += [*getattr(one, "exceptions", ()), one.__cause__, one.__context__]
    return None


def find_login_needed(exc) -> LoginNeeded | None:
    """异常里有没有「要登录」。"""
    return find(exc, LoginNeeded)


def flow_failed(exc):
    """登录这一步自己出的错（库的 OAuthFlowError：登记被拒、换令牌没成……）。没有是 None。"""
    try:
        from mcp.client.auth import OAuthFlowError
    except ImportError:
        return None
    return find(exc, OAuthFlowError)


def token_refused(exc) -> Refused | None:
    """异常里有没有「换令牌时服务明说不给」。"""
    return find(exc, Refused)


def _refusal(body: bytes) -> str:
    """换令牌的回复是 200，可正文说的是「不给」（Slack 的接口都这样回：{"ok": false, "error": "bad_client_secret"}）：
    返回那段正文；不是这种返回空串。"""
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(data, dict) or data.get("access_token") or not (data.get("error") or data.get("ok") is False):
        return ""
    return body.decode("utf-8", "replace")[:2000]


def own_app_needed(exc, auth=None, redirect: str = "") -> LoginNeeded | None:
    """登录是不是卡在「自动登记客户端」这一步、而且不是再试一次就能好的。是：返回要报上去的那句话。

    没配 client_id 时库会去登记一个客户端：服务给了登记的入口就用它，没给就猜一个 /register。
    - 服务的登录说明拿到了、里面没有登记的入口，猜的那个不通（Slack：404，回一整页 HTML）；或者给了入口但要先有凭据
      （401 / 403）：这个服务就是要用户自己在它那边建应用，再试也一样 → OwnAppNeeded。
    - 登录说明没拿到（库在服务回 5xx 时不报错，接着去猜 /register）：不知道它给没给入口，**不说死**——一句普通的 LoginNeeded：
      先再试一次，还是这样再去建应用。把「一时没连上」说成「要建应用」，用户就白跑一趟。
    - 别的登记失败（400 是我们填的哪一项它不收，429、5xx 是服务一时的事）不算，返回 None，原样报。
    auth：这次登录用的那个，上面有库找到的服务信息；redirect：回调地址（redirect_uri），建应用时要填。"""
    try:
        from mcp.client.auth import OAuthRegistrationError
    except ImportError:
        return None
    failed, garbled = "Registration failed: ", "Invalid registration response"
    seen, todo = set(), [exc]
    while todo:
        one = todo.pop()
        if one is None or id(one) in seen:
            continue
        seen.add(id(one))
        text = str(one)
        if isinstance(one, OAuthRegistrationError) and text.startswith((failed, garbled)):
            status = text[len(failed):len(failed) + 3] if text.startswith(failed) else ""
            found = getattr(getattr(auth, "context", None), "oauth_metadata", None)
            how = f"要先在服务那边建一个应用，回调地址（Redirect URL）填 {redirect or redirect_uri()}，拿到 Client ID 和 Client Secret，用它们登录"
            if getattr(found, "registration_endpoint", None) is not None:
                if status not in ("401", "403"):
                    return None
                return OwnAppNeeded(f"这个服务不能自动登记客户端（登记时它回的是 {status}）：{how}")
            if status in ("400", "429") or status.startswith("5"):
                return None
            if found is None:
                return LoginNeeded(f"没拿到这个服务的登录说明，自动登记客户端也没成{f'（回的是 {status}）' if status else ''}。可能只是一时没连上：先再试一次；"
                                   f"还是这样，多半是它不让自动登记，那{how}")
            return OwnAppNeeded(f"这个服务不能自动登记客户端（它没有给登记的入口）：{how}")
        todo += [*getattr(one, "exceptions", ()), one.__cause__, one.__context__]
    return None


def reason(exc, clean=None) -> str:
    """这个异常说的是什么。传输那一头的任务里出的错，anyio 包成「unhandled errors in a TaskGroup (1 sub-exception)」
    才交出来，真正的原因在里面：掏出来（最多三条）。clean：每一条怎么收拾（遮密钥、截短），一条一条做，长的那条不挤掉别的。"""
    clean = clean or (lambda text: text)
    leaves, todo, seen = [], [exc], set()
    while todo:
        one = todo.pop(0)
        if one is None or id(one) in seen:
            continue
        seen.add(id(one))
        inner = getattr(one, "exceptions", None)
        if inner:
            todo += list(inner)
        elif not isinstance(one, asyncio.CancelledError):
            text = clean(str(one).strip() or type(one).__name__)
            if text not in leaves:
                leaves.append(text)
    return "；".join(leaves[:3]) or clean(str(exc).strip() or type(exc).__name__)


def brief(text, limit: int = 600) -> str:
    """服务回的原文，库会整段抄进报错里。回的是一个网页（404 页、网关的错误页，Slack 的那张三十多行）就只留它的标题；
    别的再长也只留开头。这句话要进日志、回给模型、显示在 /mcp 里。先遮密钥再叫它：截断了的密钥遮不住。"""
    text = str(text)
    low = text.lower()
    at = min((i for i in (low.find("<!doctype"), low.find("<html")) if i >= 0), default=-1)
    if at >= 0:
        start = low.find("<title>", at)
        end = low.find("</title>", start) if start >= 0 else -1
        title = " ".join(text[start + 7:end].split())[:80] if end >= 0 else ""
        text = text[:at].rstrip() + (f"（服务回的是一个网页：{title}）" if title else "（服务回的是一个网页）")
    return text if len(text) <= limit else text[:limit].rstrip() + "…（后面还有，没有显示）"


def no_tokens(text) -> str:
    """换令牌那一步的报错里会带着服务回的原文（input_value=…）。原文里有令牌的那一段不留：这句话要进日志（留 30 天）、
    回给模型。没有令牌的留着——Slack 这类把出错原因写在 200 的回复里（{'ok': False, 'error': '…'}），那正是要看的。"""
    lines = []
    for line in str(text).split("\n"):
        at = line.find("input_value=")
        if at >= 0 and "token" in line[at:].lower():
            line = line[:at] + "input_value=（里面有令牌，没有显示）]"
        lines.append(line)
    return "\n".join(lines)


# ── 令牌存在哪 ──

def _file(name: str) -> str:
    """MCP 的连接是整个程序一份（后台线程连的），令牌也是：放在程序的数据目录里，不跟着线程各自的数据目录走——
    登录是在一个线程里做的，带着令牌去连是在另一个线程里，两边要看到同一个文件。"""
    safe = re.sub(r"[^\w.-]", "_", name)[:60]
    return os.path.join(paths.MEMORY_DIR, "mcp_auth", f"{safe}-{hashlib.sha1(name.encode('utf-8')).hexdigest()[:8]}.json")


def _load(name: str, url: str) -> dict:
    """这个服务存着的东西。文件里记的网址和现在配置里的不一样就当没有：令牌是给那个地址的。"""
    try:
        with open(_file(name), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("url") == url else {}


def _save(name: str, url: str, **parts) -> None:
    data = {**_load(name, url), "url": url, **parts}
    path = _file(name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def has_tokens(name: str, url: str) -> bool:
    """登录过没有（存着这个地址的令牌）。"""
    return bool((_load(name, url).get("tokens") or {}).get("access_token"))


def forget(name: str) -> bool:
    """退出登录：把存着的令牌和登记信息删掉。返回原来有没有。"""
    try:
        os.remove(_file(name))
        return True
    except OSError:
        return False


class Storage:
    """mcp 库要的那个「令牌存取」。preset：自己建的应用的 client_id / secret（来自配置，不往文件里写）。
    redirect：这次用的回调地址；asking：是不是用户自己要登录（只有这时候才拿它去比存着的登记，见 get_client_info）。"""

    def __init__(self, name: str, url: str, preset=None, redirect: str = "", asking: bool = False):
        self.name, self.url, self.preset, self.redirect, self.asking = name, url, preset, redirect, asking

    def expires_at(self) -> float:
        """存着的令牌什么时候到期（存的时候算好的时刻）；不知道是 0。"""
        try:
            return float(_load(self.name, self.url).get("expires_at") or 0)
        except (TypeError, ValueError):
            return 0.0

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken
        data = _load(self.name, self.url).get("tokens")
        try:
            return OAuthToken(**data) if data else None
        except Exception:                                # 文件被改坏了：当没登录过
            return None

    async def set_tokens(self, tokens) -> None:
        # 库只知道「多少秒以后到期」，重启以后这个数就不作数了：存的时候换成时刻
        _save(self.name, self.url, tokens=tokens.model_dump(mode="json", exclude_none=True),
              expires_at=time.time() + tokens.expires_in if tokens.expires_in else 0)

    async def get_client_info(self):
        if self.preset is not None:
            return self.preset
        from mcp.shared.auth import OAuthClientInformationFull
        stored = _load(self.name, self.url)
        data = stored.get("client")
        try:
            info = OAuthClientInformationFull(**data) if data else None
        except Exception:
            return None
        if info is None or not (self.asking and self.redirect):
            return info
        # 用户自己要登录的时候：登记时报的回调地址和现在用的不一样（改过端口、从 127.0.0.1 换成了 localhost），拿那份登记
        # 去登录服务会说回调地址对不上——当没登记过，重新登记。
        # 平时连接不比：续期不带回调地址，旧登记照样能续；这时候当成没登记过，库会悄悄去登记一个新的、旧的续期令牌就此作废。
        # 服务的登记回复里可以不带 redirect_uris：那就看登记时自己记下的那个；也没记（老文件）就是不知道——不知道不等于不一样。
        listed = [str(u) for u in (info.redirect_uris or [])] or [u for u in [stored.get("registered_for")] if isinstance(u, str) and u]
        return None if listed and self.redirect not in listed else info

    async def set_client_info(self, info) -> None:
        if self.preset is None:
            _save(self.name, self.url, client=info.model_dump(mode="json", exclude_none=True), registered_for=self.redirect)


# ── 回调 ──

class Callback:
    """在本机等浏览器跳回来。listen() 开始听，result() 等到授权码（或者超时），close() 关掉。"""

    def __init__(self, port: int, host: str = "localhost"):
        self.port, self.host, self._server, self._also, self._got = port, host, None, None, None
        self.state = ""                                  # 这次登录的暗号（授权页地址里带的）：回来的授权码要带着同一个才收

    async def listen(self) -> None:
        if self._server is not None:
            return
        self._got = asyncio.get_running_loop().create_future()
        try:
            self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        except OSError as e:
            raise LoginNeeded(f"本机的 {self.port} 端口被占着，收不到登录的回调（{e}）。关掉占用它的程序，"
                              "或者在这个服务的 oauth 里写一个别的 callback_port") from e
        if self.host != "localhost":                     # 回调地址写的是 127.0.0.1：浏览器只会连这一头，::1 那头是谁在听都不相干
            return
        try:                                             # 回调地址写的是 localhost：有的浏览器先试 IPv6 的本机地址
            self._also = await asyncio.start_server(self._serve, "::1", self.port)
        except OSError as e:
            if e.errno in (errno.EADDRINUSE, 10048) or getattr(e, "winerror", None) == 10048:
                # 那头有别的程序在听：浏览器先连上的可能是它，带着授权码的回调就交给它了，这边等到超时
                await self.close()
                raise LoginNeeded(f"本机的 {self.port} 端口（IPv6 的本机地址上）被占着，收不到登录的回调（{e}）。关掉占用它的程序，"
                                  "或者在这个服务的 oauth 里写一个别的 callback_port") from e
            self._also = None                            # 这台机器没有 ::1：只听 127.0.0.1

    async def _serve(self, reader, writer) -> None:
        try:
            line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1", "replace")
            for _ in range(200):                         # 把请求头读完再回：没读完就关，浏览器那头看到的是「连接被重置」而不是页面
                if (await asyncio.wait_for(reader.readline(), 10)) in (b"\r\n", b"\n", b""):
                    break
            target = line.split(" ")[1] if line.count(" ") >= 2 else ""
            parts = urlsplit(target)
            query = {k: v[0] for k, v in parse_qs(parts.query).items() if v}
            stray = bool(self.state) and query.get("state", self.state if query.get("error") else "") != self.state
            if parts.path != "/callback" or not (query.get("code") or query.get("error")) or stray:
                page, status = _PAGE.format("这里只收登录的回调", ""), "404 Not Found"
            elif query.get("error"):
                page, status = _PAGE.format("没有登录成", "可以关掉这个页面，回到灵犀再试一次。"), "200 OK"
            else:
                page, status = _PAGE.format("登录好了", "可以关掉这个页面，回到灵犀。"), "200 OK"
            body = page.encode("utf-8")
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            await writer.drain()
            if status.startswith("200") and self._got is not None and not self._got.done():
                self._got.set_result(query)
        except Exception:
            pass
        finally:
            writer.close()

    async def result(self, timeout: float | None = None):
        from mcp.client.auth import AuthorizationCodeResult
        timeout = LOGIN_TIMEOUT_S if timeout is None else timeout      # 用的时候读：不在定义的时候定死
        try:
            query = await asyncio.wait_for(asyncio.shield(self._got), timeout)
        except asyncio.TimeoutError:
            raise LoginNeeded(f"等了 {int(timeout)} 秒，浏览器里没有登录完") from None
        finally:
            await self.close()
        if query.get("error"):
            raise LoginNeeded("登录没成：" + str(query.get("error_description") or query["error"])[:200])
        return AuthorizationCodeResult(code=query["code"], state=query.get("state"), iss=query.get("iss"))

    async def close(self) -> None:
        servers, self._server, self._also = (self._server, self._also), None, None
        for server in servers:
            if server is not None:
                server.close()
                try:
                    await server.wait_closed()
                except Exception:
                    pass


# ── 交给 mcp 库的那个「登录」 ──

def _may_open(url: str) -> bool:
    """授权页的地址只能是 https（本机的可以是 http）：这个地址是服务那边给的，要拿去开浏览器。"""
    parts = urlsplit(str(url))
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1"))


def _only_scopes(auth_url: str, scopes: str) -> str:
    """授权页的地址里要哪些权限，换成配置里写的那些。mcp 库不管客户端怎么写，一律换成服务那边列出来的全部；
    用户在浏览器里同意的是这个地址上写的，所以在开它之前改。没配就不动。"""
    if not scopes:
        return auth_url
    parts = urlsplit(auth_url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "scope"] + [("scope", scopes)]
    return urlunsplit(parts._replace(query=urlencode(query)))


def provider(name: str, url: str, wants: dict, open_browser=None):
    """做一个能挂在 HTTP 客户端上的登录。返回 (登录, 回调)；回调在 open_browser 没给时是 None。

    open_browser(网址)：给了，就是用户自己要登录——需要时开浏览器、在本机等回调。
    没给：存着的令牌能用就用、过期了能续就续；真要重新登录就抛 LoginNeeded，不开浏览器。"""
    from mcp.client.auth import OAuthClientProvider, OAuthTokenError
    from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata

    class TokenRefused(OAuthTokenError, Refused):
        pass

    callback = Callback(wants["port"], wants["host"]) if open_browser is not None else None
    redirect = redirect_uri(wants)
    how = "client_secret_post" if wants["client_secret"] else "none"
    common = dict(redirect_uris=[redirect], grant_types=["authorization_code", "refresh_token"], response_types=["code"],
                  scope=wants["scopes"] or None, token_endpoint_auth_method=how)
    metadata = OAuthClientMetadata(client_name=CLIENT_NAME, **common)
    preset = OAuthClientInformationFull(client_id=wants["client_id"], client_secret=wants["client_secret"] or None, client_name=CLIENT_NAME,
                                        **common) if wants["client_id"] else None
    storage = Storage(name, url, preset, redirect, asking=callback is not None)

    async def redirect_handler(auth_url: str) -> None:
        if callback is None:
            raise LoginNeeded(f"要登录：在对话里打 /mcp login {name}")
        if not _may_open(auth_url):
            raise LoginNeeded("登录页的地址不是 https 的，没有去开它")
        callback.state = (parse_qs(urlsplit(str(auth_url)).query).get("state") or [""])[0]
        await callback.listen()                          # 先听上，再开浏览器
        open_browser(_only_scopes(str(auth_url), wants["scopes"]))

    async def callback_handler():
        return await callback.result()

    class Provider(OAuthClientProvider):
        async def _initialize(self) -> None:
            """库读出存着的令牌以后不知道它什么时候到期，会当成一直有效，等服务拒绝了再从头登录。把存着的到期时刻告诉它，
            过期的就先用续期令牌续，不用再开一次浏览器。"""
            await super()._initialize()
            at = storage.expires_at()
            if at and self.context.current_tokens:
                self.context.token_expiry_time = at

        async def _handle_token_response(self, response) -> None:
            """有的服务换令牌被拒时回的也是 200，原因写在正文里（Slack）。库只看状态码，接着就按「令牌」去解析，报出来的是
            一串字段校验的话，原因埋在里面、长了还会被截掉。先看一眼正文：是拒绝，就照库对 4xx 的那种说法报。

            服务明说不给的（这种 200，还有 400 / 401 / 403）报成 TokenRefused：上面据此说「核对 Client ID / Secret」。
            库报的别的「换令牌没成」——5xx、429、给了令牌但格式它不认——原样报，不说成被拒（再试一次可能就好）。"""
            if response.status_code in (200, 201):
                refused = _refusal(await response.aread())
                if refused:
                    raise TokenRefused(f"Token exchange failed ({response.status_code}): {refused}")
            try:
                await super()._handle_token_response(response)
            except OAuthTokenError as e:
                if response.status_code in (400, 401, 403):
                    raise TokenRefused(str(e)) from e
                raise

    return Provider(server_url=url, client_metadata=metadata, storage=storage,
                    redirect_handler=redirect_handler, callback_handler=callback_handler), callback


def note(name: str, exc) -> str:
    """连接没成时给用户的那句话。是「要登录」就说怎么登录；不是返回空串。"""
    needed = find_login_needed(exc)
    if needed is None:
        return ""
    logger.info(f"[MCP] {name}: {needed}")
    said = str(needed)
    return said if said and said != name else f"要登录：在对话里打 /mcp login {name}"
