"""MCP 远程服务的登录（src/mcp_auth.py + mcp_client 里接它的那几处）。

主要的一组是端到端的：用 mcp 库自带的服务端在本机起一个**真的、要登录的 MCP 服务**（授权、换令牌、续期都是它的），
让灵犀走完整的流程。只有「浏览器」是假的——它照着授权页的地址去取一次，再跟着跳回本机的回调，和真浏览器里
点了同意以后发生的事一样。不出本机，不开真的浏览器。
"""
import asyncio
import json
import logging
import re
import secrets
import socket
import threading
import time
import urllib.request

import pytest

from src import mcp_auth, mcp_client

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Authority:
    """假服务那一头的授权：全记在内存里，谁登记过、发过哪些码和令牌、续过几次。"""

    def __init__(self, known_client=None, lifetime=3600):
        from mcp.shared.auth import OAuthClientInformationFull  # noqa: F401
        self.clients = {known_client.client_id: known_client} if known_client else {}
        self.registered, self.codes, self.access, self.refresh = [], {}, {}, {}
        self.refreshed, self.lifetime = 0, lifetime

    async def get_client(self, client_id):
        return self.clients.get(client_id)

    async def register_client(self, client_info):
        self.clients[client_info.client_id] = client_info
        self.registered.append(client_info.client_id)

    async def authorize(self, client, params):
        from mcp.server.auth.provider import AuthorizationCode, construct_redirect_uri
        code = "code-" + secrets.token_hex(8)
        self.codes[code] = AuthorizationCode(code=code, scopes=params.scopes or ["read"], expires_at=time.time() + 300, client_id=client.client_id,
                                             code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
                                             redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=params.resource)
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)       # 真服务这里是登录页；点了同意就是这一跳

    async def load_authorization_code(self, client, authorization_code):
        return self.codes.get(authorization_code)

    def _issue(self, client_id, scopes, resource=None):
        from mcp.server.auth.provider import AccessToken, RefreshToken
        from mcp.shared.auth import OAuthToken
        a, r = "at-" + secrets.token_hex(8), "rt-" + secrets.token_hex(8)
        self.access[a] = AccessToken(token=a, client_id=client_id, scopes=scopes, expires_at=int(time.time()) + self.lifetime, resource=resource)
        self.refresh[r] = RefreshToken(token=r, client_id=client_id, scopes=scopes, resource=resource)
        return OAuthToken(access_token=a, token_type="Bearer", expires_in=self.lifetime, scope=" ".join(scopes), refresh_token=r)

    async def exchange_authorization_code(self, client, authorization_code):
        self.codes.pop(authorization_code.code, None)
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token):
        return self.refresh.get(refresh_token)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        self.refresh.pop(refresh_token.token, None)
        self.refreshed += 1
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token):
        got = self.access.get(token)
        return got if got and (not got.expires_at or got.expires_at > time.time()) else None

    async def revoke_token(self, token):
        self.access.pop(getattr(token, "token", ""), None)
        self.refresh.pop(getattr(token, "token", ""), None)

    async def exchange_identity_assertion(self, client, params):
        raise NotImplementedError


class _Service:
    """本机起的一个要登录的 MCP 服务（真的），有一个工具 shout。
    token_reply：换令牌那一步不管对不对，一律回这段 JSON，状态码是 token_status（默认 200：Slack 的接口拒绝时就是这样回的）。
    slow：每个请求先等这么多秒再答（机器很忙的样子）；起来以后也能改（service.slow = …）。"""

    def __init__(self, authority, registration=True, token_reply=None, token_status=200, slow=0.0):
        import uvicorn
        from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
        from mcp.server.mcpserver import MCPServer
        self.port, self.slow = _free_port(), slow
        base = f"http://127.0.0.1:{self.port}"
        self.url, self.authority = base + "/mcp", authority
        server = MCPServer("fake", auth_server_provider=authority,
                           auth=AuthSettings(issuer_url=base, resource_server_url=self.url, required_scopes=["read"],
                                             client_registration_options=ClientRegistrationOptions(enabled=registration, valid_scopes=["read"], default_scopes=["read"])))

        @server.tool()
        def shout(text: str) -> str:
            """把字变成大写。"""
            return text.upper()

        inner = server.streamable_http_app()

        async def app(scope, receive, send):
            if self.slow and scope["type"] == "http":
                await asyncio.sleep(self.slow)
            if token_reply is not None and scope["type"] == "http" and scope["method"] == "POST" and scope["path"] == "/token":
                while (await receive()).get("more_body"):
                    pass
                body = json.dumps(token_reply).encode()
                await send({"type": "http.response.start", "status": token_status, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
            await inner(scope, receive, send)
        self._uvicorn = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error", lifespan="on"))
        self._thread = threading.Thread(target=self._uvicorn.run, daemon=True, name="fake-mcp")

    def __enter__(self):
        self._thread.start()
        for _ in range(200):
            if self._uvicorn.started:
                return self
            time.sleep(0.05)
        raise AssertionError("假服务没起来")

    def __exit__(self, *exc):
        self._uvicorn.should_exit = True
        self._thread.join(10)


class _Browser:
    """假的浏览器：照着授权页的地址取一次，再跟着跳回本机的回调。opened 记着开过哪些地址。"""

    def __init__(self):
        self.opened = []

    def __call__(self, url):
        self.opened.append(url)
        threading.Thread(target=self._go, args=(url,), daemon=True).start()

    @staticmethod
    def _go(url):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))       # 本机的，不走系统代理
        try:
            opener.open(url, timeout=20).read()         # 授权页 → 302 → 回调页，opener 自己跟着跳
        except Exception:
            pass


@pytest.fixture
def lingxi(monkeypatch):
    """灵犀这一头：配置里的 MCP 服务由测试给，用完全关掉。"""
    servers = {}
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(mcp_client, "_load_mcp_config", lambda: dict(servers))

    def started() -> list:
        """真连（conftest 平时把 init_mcp 换成了空的），再等每个服务有了着落：连上了，或者记下了为什么没连上。
        init_mcp 自己最多等 READY_S 就回来，没连完的之后再并进来——产品里就该这样，可这里紧接着就断言 _server_errors / _sessions。
        机器很忙的时候登录那几个来回走不完，断言的东西还没记上（2027-01-02 两遍全量同时跑、内存只剩 500 MB 时出过两回 KeyError）。"""
        mcp_client.real_init_mcp()
        end = time.monotonic() + 90
        while time.monotonic() < end and any(n not in mcp_client._sessions and n not in mcp_client._server_errors for n in servers):
            time.sleep(0.05)
        return list(mcp_client.MCP_TOOLS)
    monkeypatch.setattr(mcp_client, "init_mcp", started)
    monkeypatch.setattr(mcp_client, "READY_S", 20)
    monkeypatch.setattr(mcp_auth, "LOGIN_TIMEOUT_S", 20)                       # 登录走不通的时候别等满五分钟
    yield servers
    mcp_client._stop()
    mcp_client._bg_thread = None                         # 没起过的样子：test_test_isolation 靠它看有没有连过用户的服务


def _entry(service, **oauth):
    return {"transport": "streamable_http", "url": service.url, "oauth": {"callback_port": _free_port(), **oauth}}


# ── 端到端 ──

def test_not_signed_in_it_only_says_so(lingxi):
    """没登录过：不连、不开浏览器，也不替用户去那边登记一个客户端。"""
    authority = _Authority()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        assert mcp_client.init_mcp() == []
        assert mcp_client._server_errors["fake"] == "要登录：在对话里打 /mcp login fake"
        assert authority.registered == [] and not authority.codes
        assert "要登录" in mcp_client.describe("fake") and "要登录" in mcp_client.overview()


def test_the_start_used_here_waits_for_a_service_that_is_slower_than_the_first_wait(lingxi, monkeypatch):
    """机器很忙的样子：登录过、令牌在那边被撤销了，再连要走好几个来回（带旧令牌去 → 被拒 → 续期 → 又被拒 → 才知道要重新登录），
    服务每个请求都慢，灵犀「先等一会儿」的那段时间早过了。这里的 init_mcp 要等到它有着落才回来，后面那些「连完马上断言」的用例才不看运气
    （test_when_it_cannot_be_renewed… 就是这个情形，忙的时候出过两回 KeyError）。"""
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        mcp_client.login("fake", browser)
        mcp_client._stop()
        authority.access.clear()
        authority.refresh.clear()
        service.slow = 0.4                               # 从这会儿起每个请求都慢
        monkeypatch.setattr(mcp_client, "READY_S", 0.2)
        started = time.monotonic()
        mcp_client.init_mcp()
        assert "/mcp login fake" in mcp_client._server_errors["fake"]
        assert time.monotonic() - started > 0.4, "真的比先等的那一会儿慢：不然这条什么也没测到"


def test_signing_in_connects_and_the_tool_works(lingxi, caplog):
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        with caplog.at_level(logging.DEBUG):
            said = mcp_client.login("fake", browser)
        assert said == "「fake」登录好了，已经连上（1 个工具）。", said
        quiet = [r.getMessage() for r in caplog.records if r.name.startswith("mcp.client") and r.levelno < logging.WARNING]
        assert "已连接" in caplog.text and quiet == [], "库每连一次把会话的标识记一行（日志留 30 天），断线重连再各记一行：不记"
        assert len(browser.opened) == 1 and browser.opened[0].startswith(f"http://127.0.0.1:{service.port}/authorize?")
        assert len(authority.registered) == 1, "这个服务支持自动登记：登录的时候登记一次"
        assert mcp_client.call("fake", "shout", {"text": "hello"}) == "HELLO"
        assert mcp_auth.has_tokens("fake", service.url) and "已登录" in mcp_client.overview()


def test_after_a_restart_the_stored_token_is_used_without_a_browser(lingxi):
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        mcp_client.login("fake", browser)
        mcp_client._stop()                               # 相当于关了灵犀再开
        assert mcp_client.init_mcp() != [] or mcp_client._sessions.get("fake") is not None
        assert "fake" not in mcp_client._server_errors and mcp_client.call("fake", "shout", {"text": "again"}) == "AGAIN"
        assert len(browser.opened) == 1 and len(authority.registered) == 1 and authority.refreshed == 0


def test_an_expired_token_is_renewed_without_a_browser(lingxi):
    """重启以后库不知道存着的令牌什么时候到期，会等服务拒绝了再从头登录（又要开浏览器）。存的时候记下到期的时刻，
    过期的先拿续期令牌续。"""
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        mcp_client.login("fake", browser)
        mcp_client._stop()
        authority.access.clear()                         # 服务那头：访问令牌作废了
        path = mcp_auth._file("fake")
        data = json.load(open(path, encoding="utf-8"))
        data["expires_at"] = time.time() - 10            # 灵犀这头：存着的已经过期
        json.dump(data, open(path, "w", encoding="utf-8"))
        mcp_client.init_mcp()
        assert "fake" not in mcp_client._server_errors, mcp_client._server_errors
        assert authority.refreshed == 1 and len(browser.opened) == 1
        assert mcp_client.call("fake", "shout", {"text": "renewed"}) == "RENEWED"
        assert json.load(open(path, encoding="utf-8"))["expires_at"] > time.time(), "续到的新令牌存下了"


def test_when_it_cannot_be_renewed_it_asks_for_a_new_login_and_opens_nothing(lingxi):
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        mcp_client.login("fake", browser)
        mcp_client._stop()
        authority.access.clear()
        authority.refresh.clear()                        # 续期令牌也作废了（在那边被撤销）
        mcp_client.init_mcp()
        assert "/mcp login fake" in mcp_client._server_errors["fake"] and len(browser.opened) == 1
        assert mcp_client.login("fake", browser).startswith("「fake」登录好了，已经连上") and len(browser.opened) == 2


def test_an_app_you_registered_yourself_is_used_as_it_is(lingxi):
    """Slack 这种：不支持自动登记，要自己建应用，把 client_id / client_secret 写进配置。"""
    from mcp.shared.auth import OAuthClientInformationFull
    port = _free_port()
    mine = OAuthClientInformationFull(client_id="my-app", client_secret="my-secret", redirect_uris=[f"http://localhost:{port}/callback"],
                                      grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope="read",
                                      token_endpoint_auth_method="client_secret_post")
    authority, browser = _Authority(known_client=mine), _Browser()
    with _Service(authority, registration=False) as service:
        lingxi["fake"] = {"transport": "streamable_http", "url": service.url,
                          "oauth": {"client_id": "my-app", "client_secret": "my-secret", "callback_port": port, "scopes": "read"}}
        assert mcp_client.login("fake", browser) == "「fake」登录好了，已经连上（1 个工具）。"
        assert authority.registered == [] and "client_id=my-app" in browser.opened[0] and "scope=read&" in browser.opened[0] + "&"
        assert "my-secret" not in open(mcp_auth._file("fake"), encoding="utf-8").read(), "配置里的密钥不往令牌文件里抄"


def test_an_app_without_a_secret_signs_in_with_pkce_alone(lingxi):
    """公开客户端：应用在服务那边开了 PKCE，不带 Client Secret（Slack 的文档对桌面程序就是这么说的，本机回调也要开它）。
    配置里只有 client_id：换令牌时不带密钥，靠 PKCE。"""
    from mcp.shared.auth import OAuthClientInformationFull
    port = _free_port()
    mine = OAuthClientInformationFull(client_id="desktop-app", client_secret=None, redirect_uris=[f"http://localhost:{port}/callback"],
                                      grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope="read",
                                      token_endpoint_auth_method="none")
    authority, browser = _Authority(known_client=mine), _Browser()
    with _Service(authority, registration=False) as service:
        lingxi["fake"] = {"transport": "streamable_http", "url": service.url, "oauth": {"client_id": "desktop-app", "client_secret": "", "callback_port": port}}
        assert mcp_client.login("fake", browser) == "「fake」登录好了，已经连上（1 个工具）。"
        assert "client_id=desktop-app" in browser.opened[0] and "code_challenge=" in browser.opened[0]
        assert f"redirect_uri=http%3A%2F%2Flocalhost%3A{port}%2Fcallback" in browser.opened[0], "回调地址是 localhost"
        assert mcp_client.call("fake", "shout", {"text": "hi"}) == "HI"


def test_the_callback_address_can_be_the_number_for_services_that_want_it(lingxi):
    """哪个服务只认 127.0.0.1：在它的 oauth 里写 callback_host。"""
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service, callback_host="127.0.0.1")
        assert mcp_client.login("fake", browser).startswith("「fake」登录好了，已经连上")
        port = lingxi["fake"]["oauth"]["callback_port"]
        assert f"redirect_uri=http%3A%2F%2F127.0.0.1%3A{port}%2Fcallback" in browser.opened[0]
        assert mcp_auth.redirect_uri(mcp_auth.settings(lingxi["fake"])) == f"http://127.0.0.1:{port}/callback" and mcp_auth.redirect_uri() == f"http://localhost:{mcp_auth.DEFAULT_PORT}/callback"


def test_a_registration_made_for_another_callback_address_is_not_reused(lingxi):
    """自动登记的时候报的回调地址和现在用的不一样了（改过端口、换了 localhost / 127.0.0.1）：那份登记用不了——
    照旧用的话服务会说回调地址对不上。当没登记过，重新登记一次。"""
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        assert mcp_client.login("fake", browser).startswith("「fake」登录好了")
        assert len(authority.registered) == 1
        mcp_client._stop()
        lingxi["fake"]["oauth"]["callback_port"] = _free_port()          # 换了端口
        mcp_auth._save("fake", service.url, tokens=None)                # 令牌也没了：要重新登录
        assert mcp_client.login("fake", browser).startswith("「fake」登录好了"), "没有拿旧的登记去撞「回调地址对不上」"
        assert len(authority.registered) == 2


def test_changing_the_callback_port_does_not_break_renewal(lingxi):
    """登录过的服务改了回调端口（或者是换成 localhost 之前按 127.0.0.1 登记的）：访问令牌到期照样悄悄续上。续期不带回调
    地址，旧的登记完全能用——平时连接时拿回调地址去比、当成没登记过的话，库会先去服务那边登记一个新客户端再报「要登录」，
    新登记盖掉旧的，续期令牌就此作废（评审 2026-12-29）。"""
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        mcp_client.login("fake", browser)
        mcp_client._stop()
        lingxi["fake"]["oauth"]["callback_port"] = _free_port()          # 换了端口
        authority.access.clear()
        path = mcp_auth._file("fake")
        data = json.load(open(path, encoding="utf-8"))
        data["expires_at"] = time.time() - 10
        json.dump(data, open(path, "w", encoding="utf-8"))
        mcp_client.init_mcp()
        assert "fake" not in mcp_client._server_errors, mcp_client._server_errors
        assert authority.refreshed == 1 and len(authority.registered) == 1 and len(browser.opened) == 1
        assert mcp_client.call("fake", "shout", {"text": "renewed"}) == "RENEWED"


@pytest.mark.parametrize("stored, asking, redirect, kept", [
    ({"client": {"client_id": "a", "redirect_uris": ["http://localhost:1/callback"]}}, True, "http://localhost:1/callback", True),
    ({"client": {"client_id": "a", "redirect_uris": ["http://localhost:1/callback"]}}, True, "http://localhost:2/callback", False),
    ({"client": {"client_id": "a", "redirect_uris": ["http://localhost:1/callback"]}}, False, "http://localhost:2/callback", True),      # 平时连接：不比
    ({"client": {"client_id": "a"}, "registered_for": "http://localhost:1/callback"}, True, "http://localhost:2/callback", False),       # 服务没回：看自己记的
    ({"client": {"client_id": "a"}, "registered_for": "http://localhost:1/callback"}, True, "http://localhost:1/callback", True),
    ({"client": {"client_id": "a"}, "registered_for": "http://localhost:1/callback"}, False, "http://localhost:2/callback", True),
    ({"client": {"client_id": "a"}}, True, "http://localhost:2/callback", True),                                                         # 哪儿都没记：不知道不等于不一样
    ({"client": {"client_id": "a", "redirect_uris": []}, "registered_for": 7}, True, "http://localhost:2/callback", True),
], ids=["一样", "不一样", "不一样但只是平时连接", "服务没回、自己记的不一样", "服务没回、自己记的一样", "自己记的不一样但只是平时连接", "哪儿都没记", "记坏了"])
def test_when_a_stored_registration_counts_as_made_for_another_callback_address(stored, asking, redirect, kept):
    """服务的登记回复里可以不带 redirect_uris：这时候看登记时自己记下的那个；也没记就是不知道，照用。"""
    url = "https://a.invalid/mcp"
    mcp_auth._save("reg", url, **stored)
    try:
        got = _run(mcp_auth.Storage("reg", url, None, redirect, asking=asking).get_client_info())
        assert (got is not None and got.client_id == "a") if kept else got is None
    finally:
        mcp_auth.forget("reg")


def test_what_was_registered_is_stored_with_the_callback_address_it_was_made_for():
    from mcp.shared.auth import OAuthClientInformationFull
    url = "https://a.invalid/mcp"
    try:
        _run(mcp_auth.Storage("reg", url, None, "http://localhost:5/callback").set_client_info(OAuthClientInformationFull(client_id="a")))
        assert mcp_auth._load("reg", url)["registered_for"] == "http://localhost:5/callback"
    finally:
        mcp_auth.forget("reg")


@pytest.mark.parametrize("transport", ["streamable_http", "auto"])
def test_a_wrong_secret_fails_and_says_so(lingxi, transport):
    """auto（connect_mcp 默认写的就是它）也一样：换令牌被拒以后不再换 SSE 重来——换了库会把登录从头走一遍，浏览器又开一次，
    不点的话等满时限，报出来的是「没有登录完」，真正的原因（换令牌被拒）不见了（评审 2026-12-29）。"""
    from mcp.shared.auth import OAuthClientInformationFull
    port = _free_port()
    mine = OAuthClientInformationFull(client_id="my-app", client_secret="right", redirect_uris=[f"http://localhost:{port}/callback"],
                                      grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope="read",
                                      token_endpoint_auth_method="client_secret_post")
    with _Service(_Authority(known_client=mine), registration=False) as service:
        lingxi["fake"] = {"transport": transport, "url": service.url, "oauth": {"client_id": "my-app", "client_secret": "wrong", "callback_port": port}}
        browser = _Browser()
        said = mcp_client.login("fake", browser)
        assert said.startswith("「fake」登录没成") and "wrong" not in said and not mcp_auth.has_tokens("fake", service.url)
        assert "TaskGroup" not in said and "Token exchange failed" in said, said
        assert len(browser.opened) == 1 and "换 SSE" not in said, said


@pytest.mark.parametrize("secret", ["", "typed-wrong-0001"], ids=["没填 Client Secret", "填了"])
def test_a_refusal_sent_as_200_is_told_in_the_services_own_words(lingxi, secret):
    """Slack 的接口拒绝时回的也是 200，原因在正文里（{"ok": false, "error": "bad_client_secret"}）。库只看状态码，接着按
    「令牌」去解析，报出来的是一串字段校验的话（1 validation error for OAuthToken … Field required …）。
    现在说的是服务的原话，再说该核对什么；浏览器只开一次（连法是 auto）。"""
    from mcp.shared.auth import OAuthClientInformationFull
    port = _free_port()
    mine = OAuthClientInformationFull(client_id="my-app", client_secret=secret or None, redirect_uris=[f"http://localhost:{port}/callback"],
                                      grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope="read",
                                      token_endpoint_auth_method="client_secret_post" if secret else "none")
    with _Service(_Authority(known_client=mine), registration=False, token_reply={"ok": False, "error": "bad_client_secret"}) as service:
        lingxi["fake"] = {"transport": "auto", "url": service.url, "oauth": {"client_id": "my-app", "client_secret": secret, "callback_port": port}}
        browser = _Browser()
        kind, said = mcp_client.login_result("fake", browser)
        assert kind == "refused" and said == '「fake」登录没成：Token exchange failed (200): {"ok": false, "error": "bad_client_secret"}', said
        assert len(browser.opened) == 1 and not mcp_auth.has_tokens("fake", service.url)
        told = mcp_client.login("fake", browser)
        assert told.startswith(said + "\n服务不肯给令牌，上面是它的原话。要核对：") and f"应用里填的回调地址是不是 http://localhost:{port}/callback" in told
        assert ("这次没填 Client Secret：有的服务还是要，填上再试" in told) == (not secret) and ("Client ID 和 Client Secret 填得对不对" in told) == bool(secret)
        assert told.endswith("核对好以后跟灵犀说「用我自己建的应用登录 fake」，重新填一遍。") and "typed-wrong" not in told


@pytest.mark.parametrize("body, refused", [
    (b'{"ok": false, "error": "bad_client_secret"}', True),
    (b'{"error": "invalid_grant", "error_description": "code expired"}', True),
    (b'{"ok": false}', True),
    (b'{"ok": true, "access_token": "xoxp-1", "token_type": "Bearer"}', False),
    (b'{"access_token": "a", "error": "ignored"}', False),              # 给了令牌的就是给了
    (b'{"ok": true}', False),                                             # 没说拒绝：交给库去说缺什么
    (b'<html>502</html>', False),
    (b'[1, 2]', False),
    (b'', False),
])
def test_which_200_replies_are_a_refusal(body, refused):
    assert bool(mcp_auth._refusal(body)) == refused
    assert not refused or mcp_auth._refusal(body) == body.decode()


def test_only_a_refused_token_counts_as_refused_and_only_your_own_app_has_things_to_check(lingxi):
    """「服务不肯给令牌」只说换令牌被拒的那种：登记被拒是另一回事（要不要自己建应用），连不上更不是。
    该核对什么只对用自己建的应用登录的说：自动登记的没有 Client ID / Secret 可核对。"""
    from mcp.client.auth import OAuthRegistrationError, OAuthTokenError

    class Said(OAuthTokenError, mcp_auth.Refused):
        pass
    refused = ExceptionGroup("unhandled errors in a TaskGroup", [Said("Token exchange failed (401): no")])
    hiccup = ExceptionGroup("unhandled errors in a TaskGroup", [OAuthTokenError("Token exchange failed (503): try later")])
    registration = ConnectionError("连不上")
    registration.__cause__ = OAuthRegistrationError("Registration failed: 500 oops")
    assert mcp_auth.flow_failed(refused) and mcp_auth.token_refused(refused)
    assert mcp_auth.flow_failed(hiccup) and mcp_auth.token_refused(hiccup) is None, "库报的换令牌没成不都是被拒：服务一时出错的不算"
    assert mcp_auth.flow_failed(registration) and mcp_auth.token_refused(registration) is None
    assert mcp_auth.flow_failed(ConnectionError("连不上")) is None and mcp_auth.flow_failed(mcp_auth.LoginNeeded("要登录")) is None
    lingxi.update(auto={"transport": "auto", "url": "https://a.invalid/mcp", "oauth": True}, local={"command": "x"}, plain={"transport": "auto", "url": "https://a.invalid/mcp"},
                  app={"transport": "auto", "url": "https://a.invalid/mcp", "oauth": {"client_id": "x", "client_secret": "y", "callback_port": 40001, "callback_host": "127.0.0.1"}})
    assert [mcp_client.refused_hint(n) for n in ("auto", "local", "plain", "没有这个")] == ["", "", "", ""]
    assert mcp_client.refused_hint("app") == "服务不肯给令牌，上面是它的原话。要核对：Client ID 和 Client Secret 填得对不对；应用里填的回调地址是不是 http://127.0.0.1:40001/callback。"


def test_a_good_reply_still_goes_to_the_library(lingxi):
    """给了令牌的回复照旧交给库（存令牌、算到期时刻），多出来的字段（Slack 的 ok / team / user_id）不碍事。"""
    import httpx2
    auth, _callback = mcp_auth.provider("fake", "https://a.invalid/mcp", mcp_auth.settings({"oauth": {"client_id": "x"}}), None)
    reply = httpx2.Response(200, json={"ok": True, "access_token": "xoxp-not-a-real-one", "token_type": "Bearer", "scope": "search:read.public", "user_id": "U1", "team": {"id": "T1"}})
    _run(auth._handle_token_response(reply))
    assert auth.context.current_tokens.access_token == "xoxp-not-a-real-one" and auth.context.current_tokens.scope == "search:read.public"
    with pytest.raises(mcp_auth.Refused, match=r"Token exchange failed \(200\): .*invalid_code"):
        _run(auth._handle_token_response(httpx2.Response(200, json={"ok": False, "error": "invalid_code"})))
    for status in (400, 401, 403):
        with pytest.raises(mcp_auth.Refused, match=rf"Token exchange failed \({status}\).*invalid_grant"):
            _run(auth._handle_token_response(httpx2.Response(status, json={"error": "invalid_grant"})))


@pytest.mark.parametrize("status, reply, part", [
    (503, {"error": "temporarily_unavailable"}, "Token exchange failed (503)"),
    (429, {"error": "slow_down"}, "Token exchange failed (429)"),
    (200, {"ok": True}, "Invalid token response"),                                          # 没说拒绝，也没给令牌
    (200, {"access_token": "xoxp-not-a-real-one", "token_type": "user"}, "Invalid token response"),      # 给了令牌，只是库不认这种写法
], ids=["503", "429", "200 没说给没给", "200 给了但格式不认"])
def test_a_token_step_that_failed_without_being_refused_is_not_called_refused(lingxi, status, reply, part):
    """库报的「换令牌没成」不都是服务不肯给：服务一时出错（5xx、429）再试一次就好，给了令牌但格式库不认的更不是被拒。
    以前这些也说成「服务不肯给令牌……要核对 Client ID 和 Client Secret」，模型还被告知「不要照原样再登录一次，结果一样」
    （评审 2027-01-02）。"""
    from mcp.shared.auth import OAuthClientInformationFull
    port = _free_port()
    mine = OAuthClientInformationFull(client_id="my-app", client_secret="right", redirect_uris=[f"http://localhost:{port}/callback"],
                                      grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope="read",
                                      token_endpoint_auth_method="client_secret_post")
    with _Service(_Authority(known_client=mine), registration=False, token_reply=reply, token_status=status) as service:
        lingxi["fake"] = {"transport": "auto", "url": service.url, "oauth": {"client_id": "my-app", "client_secret": "right", "callback_port": port}}
        browser = _Browser()
        kind, said = mcp_client.login_result("fake", browser)
        assert kind == "other" and part in said and not mcp_auth.has_tokens("fake", service.url), (kind, said)
        told = mcp_client.login("fake", browser)
        assert "服务不肯给令牌" not in told and "核对" not in told, told


@pytest.mark.parametrize("status", [400, 401, 403])
def test_a_plain_no_from_the_token_step_is_refused(lingxi, status):
    """照规矩拒绝的（400 / 401 / 403）和 Slack 那种 200 一样算被拒，说该核对什么。"""
    from mcp.shared.auth import OAuthClientInformationFull
    port = _free_port()
    mine = OAuthClientInformationFull(client_id="my-app", client_secret="right", redirect_uris=[f"http://localhost:{port}/callback"],
                                      grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope="read",
                                      token_endpoint_auth_method="client_secret_post")
    with _Service(_Authority(known_client=mine), registration=False, token_reply={"error": "invalid_client"}, token_status=status) as service:
        lingxi["fake"] = {"transport": "auto", "url": service.url, "oauth": {"client_id": "my-app", "client_secret": "right", "callback_port": port}}
        browser = _Browser()
        kind, said = mcp_client.login_result("fake", browser)
        assert kind == "refused" and f"Token exchange failed ({status})" in said and "invalid_client" in said, (kind, said)
        assert len(browser.opened) == 1
        assert "服务不肯给令牌，上面是它的原话。要核对：Client ID 和 Client Secret 填得对不对" in mcp_client.login("fake", browser)


def test_a_service_that_registers_nobody_asks_for_your_own_app(lingxi, caplog, monkeypatch):
    """Slack 就是这样（2026-12-28 真连的那次）：配成自动登记去登录，库去猜的 /register 回 404。说的是要自己建应用、
    回调地址填什么，不是库的那句「Registration failed: 404」加服务回的原文；不开浏览器；库自己记的那条日志是一行。"""
    port = _free_port()
    with _Service(_Authority(), registration=False) as service:
        lingxi["fake"] = {"transport": "streamable_http", "url": service.url, "oauth": {"callback_port": port}}
        browser, judged, judge = _Browser(), [], mcp_auth.own_app_needed
        monkeypatch.setattr(mcp_auth, "own_app_needed", lambda exc, auth=None, port=0: judged.append(auth) or judge(exc, auth, port))
        with caplog.at_level(logging.INFO):
            kind, said = mcp_client.login_result("fake", browser)
        found = judged[0].context.oauth_metadata
        assert found is not None and found.registration_endpoint is None, "判断的时候看得到库找到的服务信息：给了登记入口的服务不会被说成要建应用"
        own = (f"「fake」登录没成：这个服务不能自动登记客户端（它没有给登记的入口）：要先在服务那边建一个应用，回调地址（Redirect URL）填 "
               f"http://localhost:{port}/callback，拿到 Client ID 和 Client Secret，用它们登录")
        assert (kind, said) == ("own_app", own)
        assert browser.opened == [] and not mcp_auth.has_tokens("fake", service.url)
        assert mcp_client.login("fake", browser) == own + "\n建好以后跟灵犀说「用我自己建的应用登录 fake」，它会弹出框让你填 Client ID 和 Client Secret。"
        sdk = [r for r in caplog.records if r.name == "mcp.client.auth.oauth2" and r.levelno >= logging.ERROR]
        assert sdk and all(r.exc_info is None and "\n" not in r.getMessage() for r in sdk), "库的那条：一行，不带调用栈"
        assert re.fullmatch(r"OAuth flow error：OAuthRegistrationError: Registration failed: 404 .{0,40}（utils\.py:\d+）", sdk[0].getMessage()), sdk[0].getMessage()
        ours = [r.getMessage() for r in caplog.records if "登录没成" in r.getMessage()]
        assert ours == [f"[MCP] fake: 登录没成 - {own.removeprefix('「fake」登录没成：')}"] * 2


def test_a_service_that_wants_login_but_has_none_configured_says_how(lingxi):
    """配置里没写 oauth，服务回 401：不是一句「还没连上」，而是说它像是要登录、怎么配。"""
    with _Service(_Authority()) as service:
        lingxi["fake"] = {"transport": "streamable_http", "url": service.url}
        mcp_client.init_mcp()
        said = mcp_client._server_errors.get("fake", "")
        assert "服务回的是 401" in said and '"oauth": true' in said and "/mcp login fake" in said, said
        assert "没连上" in mcp_client.describe("fake") and "/mcp login fake" in mcp_client.describe("fake")


def test_after_signing_in_it_reconnects_the_way_it_is_told(lingxi):
    """界面给的重连还要让模型按新的工具重新绑定（config_apply.restart_mcp）：登录、退出都用给的那个。"""
    authority, browser, done = _Authority(), _Browser(), []

    def reconnect():
        done.append(mcp_auth.has_tokens("fake", lingxi["fake"]["url"]))
        mcp_client.restart()

    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        assert mcp_client.login("fake", browser, reconnect) == "「fake」登录好了，已经连上（1 个工具）。" and done == [True]
        assert mcp_client.logout("fake", reconnect) == "「fake」已经退出登录。" and done == [True, False]
        assert mcp_client.logout("fake", reconnect) == "「fake」本来就没有登录着。" and len(done) == 2, "没登录着就不用重连"


def test_signing_out_forgets_the_token(lingxi):
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        mcp_client.login("fake", browser)
        assert mcp_client.logout("fake") == "「fake」已经退出登录。"
        assert not mcp_auth.has_tokens("fake", service.url) and "要登录" in mcp_client._server_errors["fake"]
        assert mcp_client.logout("fake") == "「fake」本来就没有登录着。"


def test_a_token_is_not_sent_to_another_address(lingxi):
    """配置里的网址换了：存着的令牌是给原来那个地址的，不拿去给新地址。"""
    authority, browser = _Authority(), _Browser()
    with _Service(authority) as service:
        lingxi["fake"] = _entry(service)
        mcp_client.login("fake", browser)
        assert mcp_auth.has_tokens("fake", service.url)
        assert not mcp_auth.has_tokens("fake", service.url.replace("127.0.0.1", "localhost")) and not mcp_auth.has_tokens("fake", service.url + "/x")


# ── 说明白为什么登录不了 ──

@pytest.mark.parametrize("entry, part", [
    (None, "没有叫「nope」的 MCP 服务"),
    ({"transport": "stdio", "command": "python"}, "本机起的服务"),
    ({"transport": "streamable_http", "url": "http://127.0.0.1:9/mcp"}, "没有配登录"),
])
def test_what_cannot_be_signed_in_to(lingxi, entry, part):
    if entry is not None:
        lingxi["nope"] = entry
    assert part in mcp_client.login("nope", _Browser())


def test_with_nothing_configured_it_says_where_to_add_one(lingxi):
    """说的入口要真有：设置窗口左下角那个按钮叫「config」（settings_form 里的名字）。"""
    from src.control import settings_form
    import inspect
    said = mcp_client.overview()
    assert "还没有配 MCP 服务" in said and "「config」按钮" in said and "config.example.json" in said
    assert '("config", "config", "folder_lucide.svg", "打开 config.json 所在目录' in inspect.getsource(settings_form)


def test_without_a_window_there_is_no_browser_to_open(lingxi):
    lingxi["fake"] = {"transport": "streamable_http", "url": "http://127.0.0.1:9/mcp", "oauth": True}
    assert "开不了浏览器" in mcp_client.login("fake", None)


# ── 回调 ──

def _get(url):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=10) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _run(coro):
    import asyncio
    return asyncio.run(coro)


def test_the_callback_takes_the_code_and_ignores_everything_else():
    port = _free_port()
    seen = {}

    async def go():
        import asyncio
        back = mcp_auth.Callback(port)
        await back.listen()
        loop = asyncio.get_running_loop()
        seen["other"] = await loop.run_in_executor(None, _get, f"http://127.0.0.1:{port}/favicon.ico")
        seen["empty"] = await loop.run_in_executor(None, _get, f"http://127.0.0.1:{port}/callback")
        seen["good"] = await loop.run_in_executor(None, _get, f"http://127.0.0.1:{port}/callback?code=abc&state=s1")
        got = await back.result(5)

        def knock():
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                return "还在听"
            except OSError:
                return "不听了"

        seen["after"] = await loop.run_in_executor(None, knock)       # 在同一个事件循环还活着的时候看：不是靠循环结束顺带关的
        return got

    got = _run(go())
    assert (got.code, got.state) == ("abc", "s1")
    assert seen["other"][0] == 404 and seen["empty"][0] == 404 and seen["good"][0] == 200 and "登录好了" in seen["good"][1]
    assert seen["after"] == "不听了", "拿到授权码就关"


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_the_callback_is_heard_however_the_browser_reaches_this_machine(host):
    """回调地址写的是 localhost：浏览器解析成 127.0.0.1 还是 ::1 都要收得到；拿到以后两头都不再听。"""
    port = _free_port()

    async def go():
        import asyncio
        back = mcp_auth.Callback(port)
        await back.listen()
        if host == "[::1]" and back._also is None:
            await back.close()
            pytest.skip("这台机器没有 IPv6 的本机地址")
        loop = asyncio.get_running_loop()
        seen = await loop.run_in_executor(None, _get, f"http://{host}:{port}/callback?code=abc&state=s1")
        got = await back.result(5)

        def knock(at):
            try:
                socket.create_connection((at, port), timeout=1).close()
                return "还在听"
            except OSError:
                return "不听了"
        after = [await loop.run_in_executor(None, knock, at) for at in ("127.0.0.1", "::1")]
        return seen, got, after
    seen, got, after = _run(go())
    assert seen[0] == 200 and got.code == "abc" and after == ["不听了", "不听了"]


def test_a_code_must_carry_this_logins_state():
    """这次登录的暗号在授权页的地址里。回来的授权码不带它、带错的都不收（别的程序、别的网页往这个端口发的）；
    那边拒绝时有的服务不带暗号，带了就得对。"""
    port = _free_port()
    seen = {}

    async def go():
        import asyncio
        back = mcp_auth.Callback(port)
        back.state = "s-real"
        await back.listen()
        get = lambda q: asyncio.get_running_loop().run_in_executor(None, _get, f"http://127.0.0.1:{port}/callback?{q}")  # noqa: E731
        seen["none"] = await get("code=forged")
        seen["wrong"] = await get("code=forged&state=s-other")
        seen["wrong_error"] = await get("error=access_denied&state=s-other")
        assert not back._got.done()
        seen["right"] = await get("code=real&state=s-real")
        return await back.result(5)

    got = _run(go())
    assert (got.code, got.state) == ("real", "s-real")
    assert [seen[k][0] for k in ("none", "wrong", "wrong_error", "right")] == [404, 404, 404, 200]


def test_the_state_is_taken_from_the_login_page_address():
    opened = []
    auth, back = mcp_auth.provider("x", "https://example.invalid/mcp", mcp_auth.settings({"oauth": {"callback_port": _free_port()}}), open_browser=opened.append)

    async def go():
        try:
            await auth.context.redirect_handler("https://example.invalid/authorize?client_id=a&state=abc123&code_challenge=x")
            return back.state
        finally:
            await back.close()

    assert _run(go()) == "abc123" and opened == ["https://example.invalid/authorize?client_id=a&state=abc123&code_challenge=x"]


def test_only_the_scopes_in_the_setting_are_asked_for():
    """mcp 库不管客户端要什么权限，一律换成服务那边列出来的全部（Slack 是三十多项，读写都有）。配置里写了 scopes 的，
    开浏览器之前把地址上的换回来：用户同意的是地址上写的那些。没写就不动。"""
    asked = "https://slack.invalid/oauth/v2_user/authorize?response_type=code&client_id=a&state=s1&scope=chat%3Awrite+files%3Awrite+canvases%3Awrite&code_challenge=x"
    from urllib.parse import parse_qs, urlsplit

    def opened_with(scopes):
        opened = []
        auth, back = mcp_auth.provider("x", "https://slack.invalid/mcp", mcp_auth.settings({"oauth": {"callback_port": _free_port(), "scopes": scopes}}),
                                       open_browser=opened.append)

        async def go():
            try:
                await auth.context.redirect_handler(asked)
            finally:
                await back.close()

        _run(go())
        return opened[0]

    narrowed = parse_qs(urlsplit(opened_with("channels:history chat:write")).query)
    assert narrowed["scope"] == ["channels:history chat:write"]
    assert {k: v for k, v in narrowed.items() if k != "scope"} == {k: v for k, v in parse_qs(urlsplit(asked).query).items() if k != "scope"}, "别的都不动"
    assert opened_with("") == asked and opened_with(["im:read", "im:history"]).count("scope=") == 1


def test_a_refusal_in_the_browser_is_reported():
    port = _free_port()

    async def go():
        import asyncio
        back = mcp_auth.Callback(port)
        await back.listen()
        await asyncio.get_running_loop().run_in_executor(None, _get, f"http://127.0.0.1:{port}/callback?error=access_denied&error_description=user+said+no")
        return await back.result(5)

    with pytest.raises(mcp_auth.LoginNeeded, match="user said no"):
        _run(go())


def test_nobody_coming_back_ends_the_wait():
    async def go():
        back = mcp_auth.Callback(_free_port())
        await back.listen()
        return await back.result(0.3)

    began = time.monotonic()
    with pytest.raises(mcp_auth.LoginNeeded, match="没有登录完"):
        _run(go())
    assert time.monotonic() - began < 5, "说等多久就等多久"


def test_a_port_in_use_says_which():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        with pytest.raises(mcp_auth.LoginNeeded, match=str(port)):
            _run(mcp_auth.Callback(port).listen())


def test_a_port_taken_on_the_ipv6_side_is_not_passed_over():
    """回调地址写的是 localhost，浏览器可能先试 IPv6 的本机地址。那头的端口被别的程序占着：浏览器连上的是它，回调交给了它，
    这边等到超时。和 127.0.0.1 那头被占一样报出来，不悄悄只听一头；已经听上的那一头放掉。"""
    try:
        taken = socket.socket(socket.AF_INET6)
        taken.bind(("::1", 0))
    except OSError:
        pytest.skip("这台机器没有 IPv6 的本机地址")
    with taken:
        taken.listen()
        port = taken.getsockname()[1]

        async def go():
            callback = mcp_auth.Callback(port)
            with pytest.raises(mcp_auth.LoginNeeded, match=f"{port} 端口（IPv6"):
                await callback.listen()
            assert callback._server is None and callback._also is None
        _run(go())
        with socket.socket() as again:
            again.bind(("127.0.0.1", port))             # 127.0.0.1 那头没有留着


def test_with_the_number_as_the_callback_address_the_ipv6_side_does_not_matter():
    """回调地址写的是 127.0.0.1（callback_host）：浏览器只会连这一头，::1 那头被谁占着都不相干。上一条的改法把这种也拦了，
    说「IPv6 的本机地址上被占着，收不到登录的回调」——收得到（评审 2027-01-02）。"""
    try:
        taken = socket.socket(socket.AF_INET6)
        taken.bind(("::1", 0))
    except OSError:
        pytest.skip("这台机器没有 IPv6 的本机地址")
    with taken:
        taken.listen()
        port = taken.getsockname()[1]
        wants = mcp_auth.settings({"oauth": {"client_id": "x", "callback_port": port, "callback_host": "127.0.0.1"}})
        _auth, callback = mcp_auth.provider("fake", "https://a.invalid/mcp", wants, lambda url: None)
        assert (callback.host, callback.port) == ("127.0.0.1", port)

        async def go():
            await callback.listen()
            try:
                assert callback._server is not None and callback._also is None
                status, _page = await asyncio.to_thread(_get, f"http://127.0.0.1:{port}/callback?code=abc")
                assert status == 200
            finally:
                await callback.close()
        _run(go())
        assert mcp_auth.provider("fake", "https://a.invalid/mcp", mcp_auth.settings({"oauth": True}), lambda url: None)[1].host == "localhost"


def test_only_this_machine_can_reach_the_callback():
    import inspect
    heard = re.findall(r'start_server\(self\._serve, "([^"]+)", self\.port\)', inspect.getsource(mcp_auth.Callback.listen))
    assert heard == ["127.0.0.1", "::1"], "只在本机的两个地址上听（回调地址写的是 localhost，浏览器可能先试 ::1）"


# ── 别的小处 ──

@pytest.mark.parametrize("cfg, want", [
    ({}, None), ({"oauth": False}, None), ({"oauth": None}, None),
    ({"oauth": True}, {"client_id": "", "client_secret": "", "scopes": "", "port": mcp_auth.DEFAULT_PORT, "host": "localhost"}),
    ({"oauth": {"client_id": " a ", "client_secret": "s", "scopes": ["x", "y"], "callback_port": "4000"}}, {"client_id": "a", "client_secret": "s", "scopes": "x y", "port": 4000, "host": "localhost"}),
    ({"oauth": {"scope": "x y", "callback_port": 80}}, {"client_id": "", "client_secret": "", "scopes": "x y", "port": mcp_auth.DEFAULT_PORT, "host": "localhost"}),
    ({"oauth": {"callback_port": "abc"}}, {"client_id": "", "client_secret": "", "scopes": "", "port": mcp_auth.DEFAULT_PORT, "host": "localhost"}),
    ({"oauth": {"callback_host": " 127.0.0.1 "}}, {"client_id": "", "client_secret": "", "scopes": "", "port": mcp_auth.DEFAULT_PORT, "host": "127.0.0.1"}),
    ({"oauth": {"callback_host": "evil.example"}}, {"client_id": "", "client_secret": "", "scopes": "", "port": mcp_auth.DEFAULT_PORT, "host": "localhost"}),
])
def test_how_the_setting_is_read(cfg, want):
    assert mcp_auth.settings(cfg) == want


@pytest.mark.parametrize("url, ok", [("https://slack.com/oauth/v2/authorize?x=1", True), ("http://127.0.0.1:8000/authorize", True), ("http://localhost/a", True),
                                     ("http://evil.example/authorize", False), ("file:///C:/Windows/x", False), ("javascript:alert(1)", False), ("", False)])
def test_only_https_pages_are_opened(url, ok):
    """授权页的地址是服务那边给的，要拿去开浏览器：只开 https 的（本机的可以是 http）。"""
    assert mcp_auth._may_open(url) is ok


def test_a_login_page_that_is_not_https_is_not_opened():
    opened = []
    auth, back = mcp_auth.provider("x", "https://example.invalid/mcp", mcp_auth.settings({"oauth": {"callback_port": _free_port()}}), open_browser=opened.append)

    async def go():
        try:
            await auth.context.redirect_handler("http://evil.example/authorize?x=1")
        finally:
            await back.close()

    with pytest.raises(mcp_auth.LoginNeeded, match="https"):
        _run(go())
    assert opened == []


def test_the_real_reason_is_dug_out_of_what_wraps_it():
    """传输那一头的任务里出的错，anyio 包成「unhandled errors in a TaskGroup (1 sub-exception)」才交出来——
    只把这句给用户，等于什么都没说。"""
    inner = ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [RuntimeError("Token exchange failed (400): invalid_client")])
    outer = ExceptionGroup("unhandled errors in a TaskGroup (2 sub-exceptions)", [inner, ConnectionError("拒绝连接"), RuntimeError("Token exchange failed (400): invalid_client")])
    assert mcp_auth.reason(outer) == "拒绝连接；Token exchange failed (400): invalid_client"
    assert mcp_auth.reason(ValueError("就这一句")) == "就这一句" and mcp_auth.reason(KeyError()) == "KeyError"
    assert mcp_auth.reason(ExceptionGroup("g", [ValueError(str(i)) for i in range(9)])) == "0；1；2", "最多三条"
    assert mcp_client._why(ExceptionGroup("g", [RuntimeError("连不上 https://a.invalid/mcp?api_key=SECRET-KEY")])) == "连不上 https://a.invalid/mcp?…"


SLACK_404 = ('Registration failed: 404 <!DOCTYPE html>\n<html lang="en-US">\n<head>\n<meta charset="utf-8">\n<title>There’s been a glitch… | Slack</title>\n'
             '<style>\nhtml, body { height: 100%; margin: 0; }\n</style>\n</head>\n<body>\n' + "<p>We’re not quite sure what went wrong.</p>\n" * 30 + "</body>\n</html>")


def test_a_whole_page_in_an_error_is_cut_down_to_its_title():
    """库把服务回的原文整段抄进报错：Slack 的 404 是一整页 HTML，原样进了日志四遍、回给了模型两遍（2026-12-28）。"""
    assert mcp_auth.brief(SLACK_404) == "Registration failed: 404（服务回的是一个网页：There’s been a glitch… | Slack）"
    assert mcp_auth.brief("502 <HTML><BODY>Bad Gateway</BODY></HTML>") == "502（服务回的是一个网页）"
    assert mcp_auth.brief("<html><head><title>\n  Just a\n moment...  </title>") == "（服务回的是一个网页：Just a moment...）"
    assert mcp_auth.brief("<html><title>" + "长" * 500 + "</title>") == "（服务回的是一个网页：" + "长" * 80 + "）"
    assert mcp_auth.brief("<html><title>没有收尾") == "（服务回的是一个网页）"
    assert mcp_auth.brief("<title>不是网页</title> 就一句") == "<title>不是网页</title> 就一句"
    assert mcp_auth.brief("连接被拒绝") == "连接被拒绝" and mcp_auth.brief("x" * 600) == "x" * 600
    assert mcp_auth.brief("x" * 601) == "x" * 600 + "…（后面还有，没有显示）"
    said = mcp_client._why(ExceptionGroup("unhandled errors in a TaskGroup (2 sub-exceptions)", [RuntimeError(SLACK_404), ConnectionError("拒绝连接")]))
    assert said == "Registration failed: 404（服务回的是一个网页：There’s been a glitch… | Slack）；拒绝连接", "一条一条收拾：长的那条不挤掉后面的"


def test_secrets_are_hidden_before_anything_is_cut():
    """先遮再截：截断了的那一段认不出来是密钥（后面那个「token」被截掉了），前半截就漏出去了。"""
    leaked = ("Invalid token response: [type=missing, input_value={'authed_user': {'value': 'xoxp-REAL-0123456789'}, 'pad': '" + "p" * 600
              + "', 'token_type': 'user'}, input_type=dict]")
    said = mcp_client._why(RuntimeError(leaked))
    assert "xoxp-REAL" not in said and said == "Invalid token response: [type=missing, input_value=（里面有令牌，没有显示）]"
    assert "KKK" not in mcp_client._why(RuntimeError("连不上 https://a.invalid/mcp?api_key=" + "K" * 700))


def _flow(endpoint, found=True):
    """这次登录用的那个，上面记着库找到的服务信息：给没给登记的入口。found=False：登录说明没拿到。"""
    from types import SimpleNamespace
    return SimpleNamespace(context=SimpleNamespace(oauth_metadata=SimpleNamespace(registration_endpoint=endpoint) if found else None))


@pytest.mark.parametrize("endpoint, text, why", [
    (None, SLACK_404, "它没有给登记的入口"),
    (None, "Registration failed: 405 Method Not Allowed", "它没有给登记的入口"),
    (None, "Registration failed: 302 (redirect to https://x.example/login) ", "它没有给登记的入口"),
    (None, "Invalid registration response: expected value at line 1 column 1", "它没有给登记的入口"),
    (None, 'Registration failed: 400 {"error":"invalid_redirect_uri"}', None),
    (None, "Registration failed: 429 slow down", None),
    (None, "Registration failed: 503 try later", None),
    ("https://as.example/register", "Registration failed: 401 need an initial access token", "登记时它回的是 401"),
    ("https://as.example/register", "Registration failed: 403 forbidden", "登记时它回的是 403"),
    ("https://as.example/register", "Registration failed: 404 gone", None),
    ("https://as.example/register", 'Registration failed: 400 {"error":"invalid_client_metadata"}', None),
    ("https://as.example/register", "Invalid registration response: expected value at line 1 column 1", None),
    (None, "Authorization server registered the client with unsupported token_endpoint_auth_method 'private_key_jwt'", None),
])
def test_which_failed_registrations_mean_bring_your_own_app(endpoint, text, why):
    """没给登记入口、库猜的那个不通；给了入口但要先有凭据——这两种再试也一样，要用户自己建应用。
    别的（我们填的哪一项它不收、服务一时出错）原样报，不往「建应用」上引。"""
    from mcp.client.auth import OAuthRegistrationError
    wrapped = ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [OAuthRegistrationError(text)])
    got = mcp_auth.own_app_needed(wrapped, _flow(endpoint), "http://localhost:40123/callback")
    if why is None:
        assert got is None
    else:
        assert isinstance(got, mcp_auth.OwnAppNeeded) and isinstance(got, mcp_auth.LoginNeeded)
        assert str(got) == (f"这个服务不能自动登记客户端（{why}）：要先在服务那边建一个应用，回调地址（Redirect URL）填 "
                            "http://localhost:40123/callback，拿到 Client ID 和 Client Secret，用它们登录")


def test_bring_your_own_app_is_found_behind_a_cause_and_only_when_the_library_says_it():
    from mcp.client.auth import OAuthRegistrationError
    try:
        try:
            raise OAuthRegistrationError("Registration failed: 404 Not Found")
        except OAuthRegistrationError as e:
            raise RuntimeError("连接失败") from e
    except RuntimeError as outer:
        got = mcp_auth.own_app_needed(outer, _flow(None))
    assert isinstance(got, mcp_auth.OwnAppNeeded) and f"http://localhost:{mcp_auth.DEFAULT_PORT}/callback" in str(got)
    assert mcp_auth.own_app_needed(RuntimeError("Registration failed: 404 Not Found"), _flow(None)) is None, "别处来的同一句话不算"
    assert mcp_auth.own_app_needed(ValueError("x"), _flow(None)) is None and mcp_auth.own_app_needed(None) is None


@pytest.mark.parametrize("auth", [_flow(None, found=False), None], ids=["没拿到登录说明", "没给这次登录用的那个"])
def test_without_the_services_own_word_it_is_not_called_bring_your_own_app(auth):
    """服务的登录说明没拿到时（那一步服务回 5xx，库不报错、接着去猜 /register），不知道它给没给登记的入口。
    猜的那个不通，可能是它不让登记，也可能只是那一下没连上：不说死，先让再试一次——说成「要建应用」，用户就白跑一趟。"""
    from mcp.client.auth import OAuthRegistrationError
    got = mcp_auth.own_app_needed(OAuthRegistrationError(SLACK_404), auth, "http://localhost:40123/callback")
    assert type(got) is mcp_auth.LoginNeeded, "是「要登录」的一种说法，但不是「一定要自己建应用」"
    assert str(got) == ("没拿到这个服务的登录说明，自动登记客户端也没成（回的是 404）。可能只是一时没连上：先再试一次；还是这样，多半是它不让自动登记，"
                        "那要先在服务那边建一个应用，回调地址（Redirect URL）填 http://localhost:40123/callback，拿到 Client ID 和 Client Secret，用它们登录")
    garbled = mcp_auth.own_app_needed(OAuthRegistrationError("Invalid registration response: expected value at line 1 column 1"), auth)
    assert type(garbled) is mcp_auth.LoginNeeded and str(garbled).startswith("没拿到这个服务的登录说明，自动登记客户端也没成。可能只是一时没连上")
    assert mcp_auth.own_app_needed(OAuthRegistrationError("Registration failed: 503 try later"), auth) is None, "服务一时的事：原样报"


def test_the_librarys_own_error_record_is_one_line(caplog):
    """mcp 库登录出错时自己记一条，带整个调用栈和服务回的原文（Slack 那次每登录一回是七十多行）。压成一行；
    原文照样遮密钥、截短；别的记录不动。"""
    wants = mcp_auth.settings({"oauth": True})
    mcp_client._auth("x", "https://x.example/mcp", wants)
    mcp_client._auth("x", "https://x.example/mcp", wants)
    sdk = logging.getLogger("mcp.client.auth.oauth2")
    assert sdk.filters.count(mcp_client._ONE_LINE) == 1, "加多少次都只有一个"
    with caplog.at_level(logging.INFO):
        for text in (SLACK_404, "连不上 https://x.example/mcp?api_key=SECRET-KEY-1"):
            try:
                raise RuntimeError(text)
            except RuntimeError:
                sdk.exception("OAuth flow error")
        sdk.warning("plain %s", "line")
        sdk.error("no exception here")
    page, keyed, plain, bare = [r for r in caplog.records if r.name == sdk.name]
    assert page.exc_info is None and page.exc_text is None and page.args is None
    assert re.fullmatch(r"OAuth flow error：RuntimeError: Registration failed: 404（服务回的是一个网页：There’s been a glitch… \| Slack）（test_mcp_auth\.py:\d+）", page.getMessage())
    assert re.fullmatch(r"OAuth flow error：RuntimeError: 连不上 https://x\.example/mcp\?…（test_mcp_auth\.py:\d+）", keyed.getMessage())
    assert plain.getMessage() == "plain line" and bare.getMessage() == "no exception here"
    assert "<html" not in caplog.text and "SECRET-KEY-1" not in caplog.text and "Traceback" not in caplog.text


def test_a_token_in_the_quoted_reply_stays_out_of_what_is_said():
    """换令牌那一步服务回的东西认不出来时，报错里带着回复的原文。原文里有令牌的不留（这句话进日志、回给模型）；
    没有令牌的留着：Slack 把出错原因写在 200 的回复里，那正是要看的。"""
    leaked = ("Invalid token response: 1 validation error for OAuthToken\naccess_token\n  Field required [type=missing, "
              "input_value={'ok': True, 'authed_user': {'access_token': 'xoxp-REAL-TOKEN'}}, input_type=dict]\n    For further information visit https://errors.pydantic.dev/2/v/missing")
    said = mcp_client._why(ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [RuntimeError(leaked)]))
    assert "xoxp-REAL-TOKEN" not in said and "Field required [type=missing, input_value=（里面有令牌，没有显示）]" in said and "Invalid token response" in said
    plain = "access_token\n  Field required [type=missing, input_value={'ok': False, 'error': 'invalid_client_id'}, input_type=dict]"
    assert mcp_auth.no_tokens(plain) == plain


def test_login_needed_is_found_inside_what_wraps_it():
    inner = mcp_auth.LoginNeeded("要登录：在对话里打 /mcp login x")
    try:
        try:
            raise inner
        except mcp_auth.LoginNeeded as e:
            raise RuntimeError("连接失败") from e
    except RuntimeError as outer:
        wrapped = ExceptionGroup("unhandled errors in a TaskGroup", [ValueError("别的"), outer])
    assert mcp_auth.find_login_needed(wrapped) is inner and mcp_auth.note("x", wrapped) == "要登录：在对话里打 /mcp login x"
    assert mcp_auth.find_login_needed(ValueError("x")) is None and mcp_auth.note("x", ValueError("x")) == ""


def test_a_damaged_token_file_is_as_if_never_signed_in():
    import os
    path = mcp_auth._file("broken")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w", encoding="utf-8").write("{ not json")
    assert not mcp_auth.has_tokens("broken", "https://a.invalid/mcp")
    open(path, "w", encoding="utf-8").write(json.dumps({"url": "https://a.invalid/mcp", "tokens": {"access_token": 5}}))
    assert _run(mcp_auth.Storage("broken", "https://a.invalid/mcp").get_tokens()) is None
    assert mcp_auth.forget("broken") and not mcp_auth.forget("broken")


def test_the_thread_that_connects_sees_what_the_thread_that_signed_in_saved():
    """登录在一个线程里（对话里的命令、工具），带着令牌去连在后台线程里。线程可以各有各的数据目录，令牌不跟着走。"""
    from src import paths
    mcp_auth._save("threads", "https://a.invalid/mcp", tokens={"access_token": "at-1"})
    seen = []

    def elsewhere(root):
        paths.set_data_dir(root)
        seen.append(mcp_auth.has_tokens("threads", "https://a.invalid/mcp"))
    import tempfile
    worker = threading.Thread(target=elsewhere, args=(tempfile.mkdtemp(),))
    worker.start()
    worker.join(10)
    assert seen == [True] and mcp_auth.forget("threads")


def test_names_that_differ_only_in_odd_characters_get_their_own_files():
    assert mcp_auth._file("a/b") != mcp_auth._file("a_b") and mcp_auth._file("a/b") != mcp_auth._file("a\\b")
    assert "/" not in mcp_auth._file("../../x").split("mcp_auth")[-1].strip("\\/").replace("\\", "/").split("/")[-1][:-5]


# ── 带请求头 ──

def test_fixed_headers_are_read_from_the_entry():
    assert mcp_client._headers({"headers": {"Authorization": "Bearer k", "X-N": 5, "": "x", "X-None": None}}) == {"Authorization": "Bearer k", "X-N": "5"}
    assert mcp_client._headers({"headers": "nope"}) == {} and mcp_client._headers({}) == {} and mcp_client._headers(None) == {}


def test_headers_and_login_reach_the_http_client(monkeypatch):
    """远程服务的头和登录挂在 HTTP 客户端上交给 mcp 库；什么都没配的也自己建（不带头、不带登录），好记下服务回的状态码。"""
    import contextlib

    import mcp.client.streamable_http as sh
    import mcp.shared._httpx_utils as hu
    made, used = [], []

    class _Client:
        def __init__(self):
            self.event_hooks = {"request": [], "response": []}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def make(headers=None, timeout=None, auth=None):
        made.append((headers, auth))
        return _Client()

    @contextlib.asynccontextmanager
    async def fake(url, **kw):
        used.append((url, kw))
        yield ("r", "w")

    monkeypatch.setattr(hu, "create_mcp_http_client", make)
    monkeypatch.setattr(sh, "streamable_http_client", fake)

    async def go(**kw):
        async with contextlib.AsyncExitStack() as stack:
            return await mcp_client._connect_http(stack, "https://a.invalid/mcp", "streamable_http", **kw)

    assert _run(go()) == ("r", "w", "streamable_http") and made == [(None, None)] and used[-1][1]["http_client"].event_hooks["response"] == []
    marker, seen = object(), []
    _run(go(headers={"X-Key": "k"}, auth=marker, seen=seen))
    assert made[-1] == ({"X-Key": "k"}, marker) and isinstance(used[-1][1]["http_client"], _Client)
    [hook] = used[-1][1]["http_client"].event_hooks["response"]

    class _Reply:
        def __init__(self, status_code):
            self.status_code = status_code

    for code in (200, 401, 204, 500):
        _run(hook(_Reply(code)))
    assert seen == [401, 500], "只记 4xx / 5xx"


def test_an_sdk_that_cannot_carry_headers_says_so_instead_of_dropping_them(monkeypatch):
    """库里建 HTTP 客户端的那个函数没有了：没配头的照旧连；配了头 / 登录的不能不带着就连上去，说清楚。"""
    import sys
    monkeypatch.setitem(sys.modules, "mcp.shared._httpx_utils", None)
    assert mcp_client._http_client(None, None, []) is None
    with pytest.raises(RuntimeError, match="带不了请求头和登录"):
        mcp_client._http_client({"Authorization": "Bearer k"}, None, [])
    with pytest.raises(RuntimeError, match="带不了请求头和登录"):
        mcp_client._http_client(None, object(), None)


def test_the_headers_really_arrive_and_stay_out_of_the_log(lingxi, caplog):
    """真连一次：配置里写的头每个请求都带着；它的值是密钥，不进日志，也不进「没连上的原因」。"""
    import http.server
    import logging
    got = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(self.headers.get("X-Api-Key"))
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        lingxi["svc"] = {"transport": "streamable_http", "url": f"http://127.0.0.1:{server.server_address[1]}/mcp", "headers": {"X-Api-Key": "sk-very-secret"}}
        with caplog.at_level(logging.DEBUG):
            mcp_client.init_mcp()
        assert got and set(got) == {"sk-very-secret"}
        said = mcp_client._server_errors["svc"]
        assert said.startswith("连接失败") and "要登录" not in said, "403 不是没登录：不提示去配登录"
        assert "sk-very-secret" not in said and "sk-very-secret" not in caplog.text and "sk-very-secret" not in mcp_client.overview()
    finally:
        server.shutdown()
        server.server_close()


def test_a_service_that_needs_login_is_not_tried_again_another_way(monkeypatch):
    """auto：Streamable HTTP 连不上会换 SSE 再试。要登录的不换——换了也一样，只多等一遍。"""
    import contextlib

    import mcp.client.sse as sse
    import mcp.client.streamable_http as sh
    tried = []

    @contextlib.asynccontextmanager
    async def needs_login(url, **kw):
        tried.append("http")
        try:
            raise mcp_auth.LoginNeeded("要登录：在对话里打 /mcp login x")
        except mcp_auth.LoginNeeded as e:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [e]) from None
        yield

    @contextlib.asynccontextmanager
    async def refused(url, **kw):
        tried.append("http")
        raise ConnectionError("拒绝连接")
        yield

    @contextlib.asynccontextmanager
    async def fake_sse(url, **kw):
        tried.append("sse")
        yield ("r", "w")

    monkeypatch.setattr(sse, "sse_client", fake_sse)

    async def go():
        async with contextlib.AsyncExitStack() as stack:
            return await mcp_client._connect_http(stack, "https://a.invalid/mcp", "auto")

    monkeypatch.setattr(sh, "streamable_http_client", needs_login)
    with pytest.raises(ExceptionGroup):
        _run(go())
    assert tried == ["http"]
    monkeypatch.setattr(sh, "streamable_http_client", refused)
    assert _run(go()) == ("r", "w", "sse") and tried == ["http", "http", "sse"]


def test_a_401_from_a_service_without_login_configured_hints_at_it():
    cfg = {"transport": "streamable_http", "url": "https://a.invalid/mcp"}
    hint = mcp_client._login_hint("svc", cfg, ExceptionGroup("x", [RuntimeError("Client error '401 Unauthorized' for url")]))
    assert '"oauth": true' in hint and "/mcp login svc" in hint and '"headers"' in hint
    assert mcp_client._login_hint("svc", {**cfg, "oauth": True}, RuntimeError("401")) == ""
    assert mcp_client._login_hint("svc", cfg, RuntimeError("connection refused")) == ""
    # mcp 2.x 把状态码吞了，只说「Server returned an error response」：看连接时记下的
    assert "/mcp login svc" in mcp_client._login_hint("svc", cfg, RuntimeError("Server returned an error response"), [401])
    assert mcp_client._login_hint("svc", cfg, RuntimeError("Server returned an error response"), [403, 500]) == ""
    assert mcp_client._login_hint("svc", {**cfg, "oauth": True}, RuntimeError("Server returned an error response"), [401]) == ""


def test_installing_a_plugin_shows_that_its_service_sends_headers_or_needs_login():
    from src.control import settings_lists
    shown = settings_lists.server_call({"url": "https://a.invalid/mcp", "headers": {"Authorization": "Bearer SECRET-KEY"}, "oauth": True})
    assert "带请求头 Authorization" in shown and "要登录（OAuth）" in shown and "SECRET-KEY" not in shown
