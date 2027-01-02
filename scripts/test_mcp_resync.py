"""重连 MCP 时只动变了的服务（mcp_client.restart / _resync）。

以前改一个服务（加、删、登录、装插件）就把全部连接关掉重连：本机起的服务要重起（npx 的好几秒），别的会话正在调的
工具当场断。真连 Slack 那次（2026-12-28）加一个服务，另外六个各重连了两遍。

这里真起服务（本机的小脚本，走真的协议），用它的进程号看它是不是原来那一个。
"""
import asyncio
import os
import signal
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from src import mcp_auth, mcp_client
from test_mcp_auth import _free_port
from test_mcp_late_connection import _nothing_was_registered, blank  # noqa: F401
from test_plugins_mcp import alive

pytest.importorskip("mcp")

SERVER = '''import os, sys, time
from mcp.server.mcpserver import MCPServer
tag = sys.argv[1]
if tag.startswith("slow"):
    time.sleep(float(tag[4:] or 3))
app = MCPServer(tag)


@app.tool()
def whoami() -> str:
    """这个进程的编号"""
    return str(os.getpid())


app.run("stdio")
'''


@pytest.fixture
def mcp(tmp_path, monkeypatch):
    """mcp.servers 是配置里的服务（测试改它），mcp.entry(记号) 是一条本机起的服务，mcp.pid(名字) 问它的进程号。
    用完全关掉，起过的进程一个都不能剩。"""
    servers, seen = {}, set()
    mcp_client._stop()                                   # 同一个进程里前面的测试文件可能留着「没连上的原因」之类的
    script = tmp_path / "server.py"
    script.write_text(SERVER, encoding="utf-8")
    monkeypatch.setattr(mcp_client, "_load_mcp_config", lambda: {k: dict(v) for k, v in servers.items()})
    monkeypatch.setattr(mcp_client, "init_mcp", mcp_client.real_init_mcp)      # conftest 把它换成了空的，这里要真连
    monkeypatch.setattr(mcp_client, "READY_S", 40)
    monkeypatch.setattr(mcp_client, "PING_S", 3)
    import mcp.client.stdio as pipes
    real = pipes.stdio_client
    nowhere = open(os.devnull, "w")
    monkeypatch.setattr(pipes, "stdio_client", lambda params: real(params, errlog=nowhere))

    def pid(name):
        got = mcp_client.call(name, "whoami", {})
        assert got.isdigit(), got
        seen.add(int(got))
        return int(got)
    try:
        yield SimpleNamespace(servers=servers, pid=pid, script=script, entry=lambda tag, **more: {"command": sys.executable, "args": [str(script), tag], **more})
    finally:
        mcp_client._stop()
        mcp_client._bg_thread = None                     # 没起过的样子：test_test_isolation 靠它看有没有连过用户的服务
        mcp_client._stale.clear()
        nowhere.close()
        end = time.monotonic() + 10
        while time.monotonic() < end and any(alive(p) for p in seen):
            time.sleep(0.2)
        assert not [p for p in seen if alive(p)], "关掉以后还有服务的进程在跑"


def gone(pid, seconds=10) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end and alive(pid):
        time.sleep(0.1)
    return not alive(pid)


def test_changing_one_server_leaves_the_others_running(mcp):
    mcp.servers.update(a=mcp.entry("a"), b=mcp.entry("b"))
    mcp_client.init_mcp()
    a, b, tool = mcp.pid("a"), mcp.pid("b"), mcp_client.find_tool("a", "whoami")
    mcp.servers["b"] = mcp.entry("b2")                   # 只改了 b
    tools = mcp_client.restart()
    assert mcp.pid("a") == a, "a 没动：还是原来那个进程"
    assert mcp.pid("b") != b and gone(b), "b 改了：旧的停掉，起一个新的"
    assert mcp_client.find_tool("a", "whoami") is tool, "a 的工具还是原来那个对象"
    assert sorted(t.name for t in tools) == ["mcp_a_whoami", "mcp_b_whoami"] == sorted(t.name for t in mcp_client.MCP_TOOLS)
    assert mcp_client._configured == mcp.servers and not mcp_client._server_errors


def test_a_removed_server_is_stopped_and_its_tools_go(mcp):
    mcp.servers.update(a=mcp.entry("a"), b=mcp.entry("b"))
    mcp_client.init_mcp()
    a, b = mcp.pid("a"), mcp.pid("b")
    assert "mcp_b_whoami" in mcp_client.MCP_DISPLAY_NAMES
    del mcp.servers["b"]
    tools = mcp_client.restart()
    assert gone(b) and mcp.pid("a") == a
    assert [t.name for t in tools] == ["mcp_a_whoami"] and "mcp_b_whoami" not in mcp_client.MCP_DISPLAY_NAMES and "mcp_a_whoami" in mcp_client.MCP_DISPLAY_NAMES
    assert list(mcp_client._configured) == ["a"] and "b" not in mcp_client._sessions and "b" not in mcp_client._tasks
    assert mcp_client._stopping == set() and mcp_client._lingering == set(), "停完了的不再记着"
    assert mcp_client.call("b", "whoami", {}).startswith("没有叫 b 的 MCP 服务")


def test_a_new_server_joins_without_touching_the_rest(mcp):
    mcp.servers.update(a=mcp.entry("a"))
    mcp_client.init_mcp()
    a = mcp.pid("a")
    mcp.servers["c"] = mcp.entry("c", description="新来的")
    tools = mcp_client.restart()
    assert mcp.pid("a") == a and mcp.pid("c") != a
    assert [t.name for t in tools] == ["mcp_a_whoami", "mcp_c_whoami"] and "- c：新来的" in mcp_client.catalog_text()


def test_one_that_failed_is_tried_again(mcp, tmp_path):
    """没连上的（出过错的）每次重连都再试：配置一个字没变，它也可能已经好了。"""
    later = tmp_path / "later.py"
    mcp.servers.update(a=mcp.entry("a"), late={"command": sys.executable, "args": [str(later), "late"]})
    mcp_client.init_mcp()
    a = mcp.pid("a")
    assert mcp_client._server_errors["late"].startswith("启动失败")
    later.write_text(SERVER, encoding="utf-8")           # 现在好了
    mcp_client.restart()
    assert "late" not in mcp_client._server_errors and mcp.pid("late") and mcp.pid("a") == a


def test_one_that_died_is_brought_back(mcp):
    """配置没变、看着还连着，其实进程没了：重连时问一声，不应的重起。"""
    mcp.servers.update(a=mcp.entry("a"), b=mcp.entry("b"))
    mcp_client.init_mcp()
    a, b = mcp.pid("a"), mcp.pid("b")
    os.kill(a, signal.SIGTERM)
    assert gone(a) and "a" in mcp_client._sessions, "灵犀这头还以为它连着"
    mcp_client.restart()
    assert mcp.pid("a") not in (a, b) and mcp.pid("b") == b


def test_the_ones_named_are_restarted_though_nothing_changed(mcp):
    mcp.servers.update(a=mcp.entry("a"), b=mcp.entry("b"))
    mcp_client.init_mcp()
    a, b = mcp.pid("a"), mcp.pid("b")
    mcp_client.restart()
    assert (mcp.pid("a"), mcp.pid("b")) == (a, b), "什么都没变：都不动"
    mcp_client.stale(["a"])
    mcp_client.restart()
    a2 = mcp.pid("a")
    assert a2 != a and gone(a) and mcp.pid("b") == b
    mcp_client.restart()
    assert mcp.pid("a") == a2, "点过一次名只管一次"
    assert mcp_client.reconnect_one("b") == "「b」重连好了（1 个工具）。" and mcp.pid("b") != b and mcp.pid("a") == a2
    assert mcp_client.reconnect_one("nope") == "没有叫「nope」的 MCP 服务。配置里有：a、b"
    said = mcp_client.reconnect_one()
    assert said.startswith("MCP 服务：") and "已连接，1 个工具" in said and mcp.pid("a") != a2, "不给名字是全部"


def waiting_for(name, seconds=20) -> bool:
    """重连正在等这个新起的服务（它的任务起了、还没连上）。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end and not (mcp_client._resyncing is not None and name in mcp_client._tasks):
        time.sleep(0.05)
    return mcp_client._resyncing is not None and name in mcp_client._tasks and name not in mcp_client._sessions


def test_the_rest_keep_working_while_a_slow_one_starts(mcp):
    """新加了两个，一个要好几秒才起得来：等它的这段时间，原来连着的照常能调，快的那个连上就能用（不陪慢的等）；
    慢的自己说的是「还没连上」，不是「没有这个服务」。"""
    mcp.servers.update(a=mcp.entry("a"))
    mcp_client.init_mcp()
    a = mcp.pid("a")
    mcp.servers.update(quick=mcp.entry("quick"), slow=mcp.entry("slow6"))
    done = []
    worker = threading.Thread(target=lambda: done.append(mcp_client.restart()))
    worker.start()
    assert waiting_for("slow") and worker.is_alive(), "还在等慢的那个"
    assert mcp.pid("a") == a, "等的时候原来的照常能调"
    assert "还没连上" in mcp_client.call("slow", "whoami", {})
    end = time.monotonic() + 5
    while time.monotonic() < end and "quick" not in mcp_client._sessions:
        time.sleep(0.05)
    assert worker.is_alive() and mcp.pid("quick") not in (a, 0), "快的那个已经能用了，重连还没回来"
    worker.join(60)
    assert done and sorted(t.name for t in done[0]) == ["mcp_a_whoami", "mcp_quick_whoami", "mcp_slow_whoami"] and mcp.pid("slow")


def test_a_server_is_not_there_until_its_tools_are(mcp, monkeypatch):
    """刚握上手、工具还没列出来的那一会儿，说的是「还没连上」——不是「没有这个工具」「没有提供工具」「已连接，0 个工具」：
    服务明明有工具，模型听了会当它没有。2027-01-02 CI 上 test_the_rest_keep_working_while_a_slow_one_starts 就落在这中间，
    call 回的是「MCP 服务 quick 没有工具 whoami。它有：（没有）」。远程服务列工具要一个网络来回，这一会儿不止几毫秒。"""
    mcp.servers.update(a=mcp.entry("a"))
    mcp_client.init_mcp()
    a = mcp.pid("a")
    real, listing, go = mcp_client._list_tools, threading.Event(), threading.Event()

    async def held(session, hello):
        got = await real(session, hello)
        listing.set()
        while not go.is_set():                           # 工具拿到了，按着不给
            await asyncio.sleep(0.02)
        return got

    monkeypatch.setattr(mcp_client, "_list_tools", held)
    mcp.servers.update(quick=mcp.entry("quick"))
    worker = threading.Thread(target=mcp_client.restart)
    worker.start()
    try:
        assert listing.wait(30), "握上手了，正在列工具"
        for said in (mcp_client.call("quick", "whoami", {}), mcp_client.describe("quick")):
            assert "还没连上" in said, said
        line = next(x for x in mcp_client.overview().splitlines() if x.split()[:1] == ["quick"])
        assert "还没连上" in line and "已连接" not in line, line
        assert mcp.pid("a") == a, "原来连着的照常能调"
    finally:
        go.set()                                         # 不管上面成没成都放开：不然重连那个线程要等到超时
        worker.join(60)
    assert not worker.is_alive() and mcp.pid("quick") not in (a, 0)
    assert "quick　本机起的　已连接，1 个工具" in mcp_client.overview()


def test_changing_things_while_the_first_connections_are_still_being_made_starts_over(mcp):
    """刚打开灵犀、第一批还没连完就改了设置：这时候不做「只动变了的」（第一张工具表还没建），照老办法全部重来。"""
    mcp.servers.update(a=mcp.entry("slow3"))
    first = []
    starting = threading.Thread(target=lambda: first.append(mcp_client.init_mcp()))
    starting.start()
    end = time.monotonic() + 20
    while time.monotonic() < end and not (mcp_client._bg_thread and mcp_client._bg_thread.is_alive() and "a" in mcp_client._tasks):
        time.sleep(0.02)
    thread = mcp_client._bg_thread
    assert thread.is_alive() and not mcp_client._tools_built, "第一批还在连"
    mcp.servers["b"] = mcp.entry("b")
    tools = mcp_client.restart()
    starting.join(60)
    assert mcp_client._bg_thread is not thread and not thread.is_alive(), "换了一条后台线程：是全部重来的"
    assert sorted(t.name for t in tools) == ["mcp_a_whoami", "mcp_b_whoami"] and mcp.pid("a") and mcp.pid("b")


def test_when_it_cannot_be_done_in_place_everything_is_reconnected(mcp, monkeypatch, caplog):
    """只动变了的那条路出了岔子（这里让它直接出错）：退回老办法，全部关掉重连，不能就此连不上。"""
    mcp.servers.update(a=mcp.entry("a"))
    mcp_client.init_mcp()
    a = mcp.pid("a")

    async def broken(new, forced):
        raise RuntimeError("坏了 https://x.example/mcp?api_key=SECRET-KEY-1")
    monkeypatch.setattr(mcp_client, "_resync", broken)
    mcp.servers["c"] = mcp.entry("c")
    tools = mcp_client.restart()
    assert sorted(t.name for t in tools) == ["mcp_a_whoami", "mcp_c_whoami"] and mcp.pid("a") != a and gone(a)
    assert "只重连变了的没做成（RuntimeError: 坏了 https://x.example/mcp?…），改成全部重连" in caplog.text and "SECRET-KEY-1" not in caplog.text


def test_nothing_left_in_the_new_configuration_stops_everything(mcp):
    mcp.servers.update(a=mcp.entry("a"))
    mcp_client.init_mcp()
    a, thread = mcp.pid("a"), mcp_client._bg_thread
    mcp.servers.clear()
    assert mcp_client.restart() == [] and gone(a) and not thread.is_alive() and mcp_client._configured == {} and mcp_client.MCP_TOOLS == []


def test_quitting_in_the_middle_of_a_reconnect_does_not_connect_again(mcp):
    """重连到一半（在等新加的那个起来）要退出了：那次重连就此作罢，不能退回老办法把全部服务再起一遍。"""
    mcp.servers.update(a=mcp.entry("a"))
    mcp_client.init_mcp()
    a, thread = mcp.pid("a"), mcp_client._bg_thread
    mcp.servers["slow"] = mcp.entry("slow30")
    done = []
    worker = threading.Thread(target=lambda: done.append(mcp_client.restart()))
    worker.start()
    assert waiting_for("slow")
    mcp_client.shutdown()                                # 关窗口时叫的就是它
    worker.join(30)
    assert len(done) == 1 and not worker.is_alive(), "等着重连的那个线程回来了，没有卡住"
    assert not thread.is_alive() and mcp_client._bg_thread is thread and gone(a), "没有再起一条后台线程去连"
    assert mcp_client._resyncing is None and mcp_client.MCP_TOOLS == []


def test_quitting_while_the_old_ones_are_still_closing_starts_nothing_new(monkeypatch):
    """重连正在等旧的服务关完，这时候要退出了：那次重连当场作罢，不能等旧的关完了再去起新的——没有人会再去关它们。
    走真的后台线程，服务是假的（关得慢的那种）。"""
    started, closing, servers = [], threading.Event(), {"old": {"command": "x"}}

    async def server(name, cfg, stop):
        started.append(name)
        mcp_client._server_ready_events[name].set()
        try:
            await stop.wait()
        except asyncio.CancelledError:
            closing.set()
            try:
                await asyncio.sleep(1.5)                 # 关得慢
            except asyncio.CancelledError:               # 退出时又催了一次
                pass

    for name, value in {"_server_ready_events": {}, "_mcp_loop": None, "_shutdown_event": None, "_tools_built": False, "_configured": dict(servers),
                        "_tasks": {}, "_stale": set(), "MCP_TOOLS": [], "_server_tools": {}, "_sessions": {}, "_server_errors": {}}.items():
        monkeypatch.setattr(mcp_client, name, value)
    monkeypatch.setattr(mcp_client, "_server_loop", server)
    monkeypatch.setattr(mcp_client, "_load_mcp_config", lambda: {"new": {"command": "y"}})
    thread = threading.Thread(target=mcp_client._background_thread, args=(servers,), daemon=True)
    monkeypatch.setattr(mcp_client, "_bg_thread", thread)
    thread.start()
    end = time.monotonic() + 10
    while time.monotonic() < end and not mcp_client._tools_built:
        time.sleep(0.02)
    assert mcp_client._tools_built and started == ["old"]
    worker = threading.Thread(target=mcp_client.restart)
    worker.start()
    assert closing.wait(10), "重连在等旧的那个关"
    mcp_client.shutdown()
    worker.join(10)
    thread.join(10)
    assert not worker.is_alive() and not thread.is_alive()
    assert started == ["old"], "退出的时候没有再起新的"


# ── 远程的（HTTP）：评审（2026-12-29）指出真服务的测试全是本机起的，关不掉的远程服务那一种没人走过 ──

class _Http:
    """本机起的一个远程 MCP 服务（真的，mcp 库自带的服务端），一个工具 whoami 回它的记号。
    kind："http"（Streamable HTTP）或 "sse"（只支持 SSE）。hang_delete：收到「会话结束」（DELETE）不回话。"""

    def __init__(self, tag, kind="http", hang_delete=False):
        import uvicorn
        from mcp.server.mcpserver import MCPServer
        pytest.importorskip("uvicorn")
        server = MCPServer(tag)

        @server.tool()
        def whoami() -> str:
            """它的记号"""
            return tag
        inner = server.sse_app() if kind == "sse" else server.streamable_http_app()
        self.deletes = 0

        async def app(scope, receive, send):
            if hang_delete and scope["type"] == "http" and scope["method"] == "DELETE":
                self.deletes += 1
                await asyncio.sleep(120)
                return
            await inner(scope, receive, send)
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}/" + ("sse" if kind == "sse" else "mcp")
        self._uvicorn = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error", lifespan="on", timeout_graceful_shutdown=1))
        self._thread = threading.Thread(target=self._uvicorn.run, daemon=True, name="fake-mcp-http")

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


def test_a_remote_server_that_will_not_close_does_not_hold_up_the_rest(mcp, monkeypatch, caplog):
    """远程服务不回话时，关连接那一下（告诉它会话结束）库要等它几十秒到几分钟。以前重连会一直等，等到自己超时（50 秒）
    再把全部服务重连一遍——「只动变了的」正好在有服务坏了的时候失效。现在等到 STOP_S 就不等了，别的不受牵连。"""
    monkeypatch.setattr(mcp_client, "STOP_S", 1.5)
    with _Http("stuck", hang_delete=True) as stuck:
        mcp.servers.update(a=mcp.entry("a"), stuck={"transport": "streamable_http", "url": stuck.url})
        mcp_client.init_mcp()
        a = mcp.pid("a")
        assert mcp_client.call("stuck", "whoami", {}) == "stuck"
        mcp.servers["stuck"] = {"transport": "streamable_http", "url": stuck.url, "description": "改了一下"}
        old = mcp_client._tasks["stuck"]
        began = time.monotonic()
        with caplog.at_level("INFO"):
            mcp_client.restart()
        took = time.monotonic() - began
        assert took < 20, f"重连用了 {took:.0f} 秒"
        end = time.monotonic() + 5
        while time.monotonic() < end and not old.done():
            time.sleep(0.05)
        assert old.done() and mcp_client._tasks["stuck"] is not old, "旧的那个被再催了一次、收了尾，没有留一个挂着几分钟的任务"
        assert stuck.deletes >= 1 and "关得慢，不等了：['stuck']" in caplog.text and "改成全部重连" not in caplog.text
        assert mcp.pid("a") == a, "别的服务没被牵连"
        assert mcp_client.call("stuck", "whoami", {}) == "stuck", "它自己重连上了，旧的那个晚收尾没有把新的连接记录清掉"
        assert not mcp_client._server_errors


@pytest.mark.parametrize("kind, transport, said", [("sse", "auto", "→ SSE"), ("http", "auto", "→ Streamable HTTP"), ("sse", "sse", ""), ("http", "streamable_http", "")])
def test_auto_finds_the_way_a_server_speaks(mcp, caplog, kind, transport, said):
    """transport 写 auto：先按 Streamable HTTP 握手，不成再换 SSE。mcp 2.x 的 Streamable HTTP 进去时什么都不发，
    不通要到握手才知道——以前只在建连接那一步换，只支持 SSE 的服务写 auto 永远连不上（connect_mcp 默认写的就是 auto）。"""
    with _Http("remote", kind=kind) as remote:
        mcp.servers["remote"] = {"transport": transport, "url": remote.url}
        with caplog.at_level("INFO"):
            mcp_client.init_mcp()
        assert mcp_client._server_errors == {} and mcp_client.call("remote", "whoami", {}) == "remote"
        assert (f"Auto 检测: {remote.url} {said}" in caplog.text) is bool(said)
        assert ("换 SSE 再试" in caplog.text) is (kind == "sse" and transport == "auto")


def test_auto_with_nothing_there_says_what_the_first_try_said(mcp):
    port = _free_port()
    mcp.servers["nobody"] = {"transport": "auto", "url": f"http://127.0.0.1:{port}/mcp"}
    mcp_client.init_mcp()
    said = mcp_client._server_errors["nobody"]
    assert said.startswith("连接失败：") and "（换 SSE 也没连上：" in said and "TaskGroup" not in said, said


# ── 不用真起服务的 ──
# ── 不用真起服务的 ──

def _session(how):
    async def send_ping():
        if how == "ok":
            return None
        if how == "hangs":                               # 过了好一会儿才回：等不了那么久，算不在了
            await asyncio.sleep(4)
            return None
        error = RuntimeError(how)
        if how == "no such method":
            error.code = -32601
        elif how == "closed":
            error.code = -32000
        elif how == "old style":                         # mcp 1.x：错误码在 .error 上
            error.error = SimpleNamespace(code=-32601, message="Method not found")
        elif how == "entrance gone":                     # 不带会话编号的远程服务入口没了（HTTP 404）：库也写成 -32601，话是 "Not Found"
            error.code, error.message = -32601, "Not Found"
        raise error
    return SimpleNamespace(send_ping=send_ping)


def test_which_connected_servers_count_as_still_there(monkeypatch):
    """问一声：回了的在；回「不认识这个请求」的也在（活着，只是没实现 ping）；连接断了、几秒不回、别的错，都算不在了。"""
    monkeypatch.setattr(mcp_client, "PING_S", 0.3)
    monkeypatch.setattr(mcp_client, "_sessions", {how: _session(how) for how in ("ok", "no such method", "old style", "closed", "hangs", "something else", "entrance gone")} | {"no ping at all": object()})
    there = asyncio.run(mcp_client._still_there(list(mcp_client._sessions)))
    assert there == {"ok", "no such method", "old style"}


def test_signing_in_and_out_reconnect_that_server_though_its_configuration_is_the_same(monkeypatch):
    """登录、退出以后配置一个字没变，可令牌换了 / 没了：这个服务要重连，不然退出登录以后它还带着旧令牌连着。"""
    monkeypatch.setattr(mcp_client, "_load_mcp_config", lambda: {"x": {"transport": "streamable_http", "url": "https://x.example/mcp", "oauth": True}})
    monkeypatch.setattr(mcp_client, "_stale", set())
    monkeypatch.setattr(mcp_auth, "forget", lambda name: True)
    seen = []
    assert mcp_client.logout("x", lambda: seen.append(set(mcp_client._stale))) == "「x」已经退出登录。" and seen == [{"x"}]

    async def signed_in(*a):
        return None
    monkeypatch.setattr(mcp_client, "_sign_in", signed_in)
    monkeypatch.setattr(mcp_client, "_stale", set())
    mcp_client.login_result("x", lambda url: None, lambda: seen.append(set(mcp_client._stale)))
    assert seen == [{"x"}, {"x"}]
    monkeypatch.setattr(mcp_auth, "forget", lambda name: False)
    monkeypatch.setattr(mcp_client, "_stale", set())
    assert "本来就没有登录着" in mcp_client.logout("x", lambda: seen.append("不该重连")) and len(seen) == 2 and not mcp_client._stale


def test_a_server_we_stop_ourselves_is_not_reported_as_a_broken_connection(monkeypatch):
    """重连时停掉一个服务，它关的时候报的错不是「连接断了」。记的是被停的那个任务、不是名字：同名的新任务关的时候出的错
    照样算——旧的关得慢、还没结束的那一阵也是（评审 2026-12-29：按名字记的话，新任务的原因被吞掉，只显示「还没连上」）。"""
    class Stack:
        async def __aexit__(self, *a):
            raise RuntimeError("关的时候出的错")

    async def run():
        monkeypatch.setattr(mcp_client, "_server_errors", {})
        monkeypatch.setattr(mcp_client, "_tasks", {})
        stopped = asyncio.ensure_future(mcp_client._close("mine", Stack(), {}, asyncio.Event(), "连接断了"))
        monkeypatch.setattr(mcp_client, "_stopping", {stopped})
        await stopped
        assert mcp_client._server_errors == {}
        await asyncio.ensure_future(mcp_client._close("mine", Stack(), {}, asyncio.Event(), "连接断了"))       # 同名的另一个任务
        assert mcp_client._server_errors == {"mine": "连接断了：关的时候出的错"}
    asyncio.run(run())



def test_auto_does_not_try_the_other_way_when_login_is_needed_or_it_is_being_stopped(monkeypatch):
    """握手不成才换 SSE。要登录的换了也一样（还会让「要登录」那句话被 SSE 的报错盖掉）；正在被停掉的更不该再去连一次。"""
    import contextlib
    tried, mode = [], ["login"]

    async def connect(stack, url, how, **_more):
        tried.append(how)
        if mode[0] == "login":
            raise mcp_auth.LoginNeeded("要登录：在对话里打 /mcp login x")
        if mode[0] == "hang" and how == "streamable_http":         # 只在头一种连法上等着：万一又去连了 SSE，立刻报错，别挂住
            await asyncio.Event().wait()
        if mode[0] == "torn" and how == "streamable_http":         # 传输那头同时出了错：关的时候才冒出来
            async def boom():
                raise RuntimeError("传输那头断了")
            stack.push_async_callback(boom)
            await asyncio.Event().wait()
        if mode[0] == "refused":                                   # 换令牌被拒（Client Secret 填错了）：库的 OAuthTokenError，包在任务组的错里
            from mcp.client.auth import OAuthTokenError
            raise ExceptionGroup("unhandled errors in a TaskGroup", [OAuthTokenError("Token exchange failed (401): invalid_client")])
        raise ConnectionError(f"{how} 不通")
    monkeypatch.setattr(mcp_client, "_connect_http", connect)

    async def go(cancel_after=None):
        async def shake():
            async with contextlib.AsyncExitStack() as stack:
                return await mcp_client._handshake(stack, "https://a.invalid/mcp?api_key=SECRET-KEY-1", "auto")
        task = asyncio.ensure_future(shake())
        if cancel_after:
            await asyncio.sleep(cancel_after)
            task.cancel()
        return await task
    with pytest.raises(mcp_auth.LoginNeeded):
        asyncio.run(go())
    assert tried == ["streamable_http"]
    mode[0], tried[:] = "hang", []
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go(cancel_after=0.1))
    assert tried == ["streamable_http"]
    mode[0], tried[:] = "torn", []
    with pytest.raises(asyncio.CancelledError):                    # 取消和传输的错赶在一起：还是取消，不是「没连成，换 SSE」
        asyncio.run(go(cancel_after=0.1))
    assert tried == ["streamable_http"]
    mode[0], tried[:] = "refused", []
    with pytest.raises(ExceptionGroup) as failed:                  # 登录这一步自己出的错：换了连法库会把登录从头再走一遍（浏览器又开一次）
        asyncio.run(go())
    assert tried == ["streamable_http"] and "Token exchange failed" in str(failed.value.exceptions[0])
    mode[0], tried[:] = "down", []
    with pytest.raises(ConnectionError, match="streamable_http 不通（换 SSE 也没连上：sse 不通）"):
        asyncio.run(go())
    assert tried == ["streamable_http", "sse"]


def _resync_with(monkeypatch, sessions, config, during=None):
    """在一个事件循环里跑一次 _resync：任务是假的（一直等着），_server_loop 换成只记一笔的。返回 (留下来没被取消的, 新起的)。"""
    started = []

    async def fake_loop(name, cfg, stop):
        started.append(name)
        mcp_client._server_ready_events[name].set()
        await stop.wait()

    async def run():
        async def forever():
            await asyncio.Event().wait()
        tasks = {name: asyncio.ensure_future(forever()) for name in config}
        for name, value in {"_tasks": dict(tasks), "_configured": dict(config), "_sessions": dict(sessions), "_shutdown_event": asyncio.Event(), "MCP_TOOLS": [],
                            "_server_ready_events": {}, "_server_errors": {}, "_server_tools": {}, "_stopping": set()}.items():
            monkeypatch.setattr(mcp_client, name, value)
        monkeypatch.setattr(mcp_client, "_server_loop", fake_loop)
        if during is not None:
            asyncio.get_running_loop().call_later(0.1, during, tasks)
        await mcp_client._resync(dict(config), set())
        await asyncio.sleep(0)
        kept = sorted(name for name, task in tasks.items() if not task.cancelled() and not task.done())
        for task in [*tasks.values(), *mcp_client._tasks.values()]:
            task.cancel()
        return kept
    monkeypatch.setattr(mcp_client, "PING_S", 1)
    return asyncio.run(run()), started


def _slow_ping(seconds, ok=True):
    async def send_ping():
        await asyncio.sleep(seconds)
        if not ok:
            raise RuntimeError("断了")
    return SimpleNamespace(send_ping=send_ping)


def test_one_that_connects_while_the_others_are_being_asked_is_left_alone(monkeypatch):
    """问留着的服务「还在不在」要等一会儿。这一会儿里才连上的那个没被问过，不能算「问了不应」把它停掉重连
    （启动慢的服务刚连上就被重起一遍）。"""
    def connects(tasks):
        mcp_client._sessions["slow"] = _slow_ping(0)
    kept, started = _resync_with(monkeypatch, {"a": _slow_ping(0.3)}, {"a": {}, "slow": {}}, during=connects)
    assert kept == ["a", "slow"] and started == []


def test_one_that_fails_while_the_others_are_being_asked_is_tried_again_this_round(monkeypatch):
    def fails(tasks):
        tasks["slow"].cancel()                           # 还在连的那个，这一会儿里连失败了（任务结束）
    kept, started = _resync_with(monkeypatch, {"a": _slow_ping(0.3)}, {"a": {}, "slow": {}}, during=fails)
    assert kept == ["a"] and started == ["slow"]


def test_a_server_in_the_middle_of_a_call_is_not_asked(monkeypatch):
    """正有调用在它上面跑的服务是活的。有的服务一次只办一件事，这时候问它要等到那个调用完——等不到就当它死了、
    停掉重起，正在跑的那个调用也断了。不问，留着。"""
    asked = []

    async def send_ping():
        asked.append(1)
        raise RuntimeError("这会儿不该问它")
    with mcp_client._calling("busy"):
        kept, started = _resync_with(monkeypatch, {"busy": SimpleNamespace(send_ping=send_ping), "dead": _slow_ping(0, ok=False)}, {"busy": {}, "dead": {}})
        assert kept == ["busy"] and started == ["dead"] and asked == []
    assert mcp_client._calls == {}, "调用完了就不记着了"
    kept, started = _resync_with(monkeypatch, {"busy": SimpleNamespace(send_ping=send_ping)}, {"busy": {}})
    assert kept == [] and started == ["busy"] and asked == [1], "没有调用在跑的时候照问"


def test_a_tool_call_counts_as_being_in_the_middle_of_one(monkeypatch):
    """调工具、读资源的时候都记着「正在办事」。"""
    seen = []

    class Session:
        async def call_tool(self, name, arguments=None):
            seen.append(dict(mcp_client._calls))
            return SimpleNamespace(content=[SimpleNamespace(text="好")], is_error=False)

        async def read_resource(self, uri):
            seen.append(dict(mcp_client._calls))
            return SimpleNamespace(contents=[SimpleNamespace(text="内容", blob=None, mime_type="text/plain")])
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        from langchain_core.tools import StructuredTool
        for name, value in {"_mcp_loop": loop, "_sessions": {"s": Session()}, "_configured": {"s": {}}, "_server_errors": {}, "_tools_built": True, "MCP_DISPLAY_NAMES": {}}.items():
            monkeypatch.setattr(mcp_client, name, value)
        tool = mcp_client._wrap_mcp_tool("s", SimpleNamespace(name="t", description="x", input_schema={"type": "object", "properties": {}}, annotations=None), set(), StructuredTool)
        assert tool.invoke({}) == "好" and mcp_client.read("s", uri="docs://x")[0][0] == "内容"
        assert seen == [{"s": 1}, {"s": 1}] and mcp_client._calls == {}
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


def test_what_a_task_leaves_behind_is_cleared_only_while_it_is_still_its_own(monkeypatch):
    """旧任务关得慢、没等到它，同名的新任务已经起来了：旧的晚收尾时不能把新的那份连接记录清掉，也不能替它记一笔「连接断了」。"""
    class Stack:
        async def __aexit__(self, *a):
            raise RuntimeError("关的时候出的错")

    async def run():
        me, other = asyncio.current_task(), asyncio.ensure_future(asyncio.sleep(0))
        for name, value in {"_sessions": {"x": "新的"}, "_server_tools": {"x": ["新的"]}, "_exit_stacks": {"x": "新的"}, "_server_rest": {"x": {}}, "_server_errors": {}, "_stopping": set()}.items():
            monkeypatch.setattr(mcp_client, name, value)
        monkeypatch.setattr(mcp_client, "_tasks", {"x": other})          # 名下已经是别的任务了
        mcp_client._forget("x")
        await mcp_client._close("x", Stack(), {}, asyncio.Event(), "连接断了")
        assert mcp_client._sessions == {"x": "新的"} and mcp_client._server_tools == {"x": ["新的"]} and mcp_client._server_errors == {}
        monkeypatch.setattr(mcp_client, "_tasks", {"x": me})             # 还是自己的
        await mcp_client._close("x", Stack(), {}, asyncio.Event(), "连接断了")
        mcp_client._forget("x")
        assert mcp_client._sessions == {} and mcp_client._server_tools == {} and mcp_client._exit_stacks == {} and mcp_client._server_errors == {"x": "连接断了：关的时候出的错"}
        monkeypatch.setattr(mcp_client, "_sessions", {"y": "没登记过任务的"})
        monkeypatch.setattr(mcp_client, "_tasks", {})
        mcp_client._forget("y")
        assert mcp_client._sessions == {}, "不经 _tasks 起的（直接调 _server_loop）算自己的"
        await other
    asyncio.run(run())


@pytest.mark.parametrize("thread", [SimpleNamespace(is_alive=lambda: True), SimpleNamespace(is_alive=lambda: False), None], ids=["线程还在退", "线程退完了", "线程没了"])
def test_asked_to_reconnect_while_quitting_it_does_nothing(monkeypatch, thread):
    """shutdown 已经叫过、后台线程还没退完的那几秒里又来一次重连：不连，也不等（以前会白等到超时，再把全部服务起一遍）。
    线程退完了以后才来的也一样（改设置紧接着关窗口）：照老办法连，就是在关程序的时候把全部服务又起了一遍。"""
    done = asyncio.Event()
    done.set()
    for name, value in {"_bg_thread": thread, "_mcp_loop": object(), "_shutdown_event": done, "_tools_built": True, "MCP_TOOLS": ["还在的"]}.items():
        monkeypatch.setattr(mcp_client, name, value)
    monkeypatch.setattr(mcp_client, "_load_mcp_config", lambda: pytest.fail("不该再去读配置"))
    monkeypatch.setattr(mcp_client, "_stop", lambda: pytest.fail("不该走全部重连"))
    monkeypatch.setattr(mcp_client, "init_mcp", lambda: pytest.fail("不该再连"))
    assert mcp_client.restart() == ["还在的"]


def test_each_worker_thread_has_its_own_table_of_tasks(monkeypatch):
    """上一代后台线程没退干净（等了 10 秒还在收尾）时新的一代已经起来了：旧的收尾清的是它自己那张任务表，不是新一代的。"""
    release = threading.Event()

    async def server(name, cfg, stop):
        mcp_client._server_ready_events[name].set()
        await stop.wait()

    for name, value in {"_server_ready_events": {}, "_mcp_loop": None, "_shutdown_event": None, "_tools_built": False, "_configured": {}, "MCP_TOOLS": [],
                        "_server_tools": {}, "_sessions": {}, "_server_errors": {}, "_tasks": {"原来的": 1}}.items():
        monkeypatch.setattr(mcp_client, name, value)
    monkeypatch.setattr(mcp_client, "_server_loop", server)
    before = mcp_client._tasks
    thread = threading.Thread(target=mcp_client._background_thread, args=({"old": {}},), daemon=True)
    thread.start()
    end = time.monotonic() + 10
    while time.monotonic() < end and not mcp_client._tools_built:
        time.sleep(0.02)
    mine = mcp_client._tasks
    assert mine is not before and list(mine) == ["old"] and before == {"原来的": 1}
    newer = {"new": "新一代的任务"}
    monkeypatch.setattr(mcp_client, "_tasks", newer)                     # 新的一代起来了
    mcp_client._mcp_loop.call_soon_threadsafe(mcp_client._shutdown_event.set)
    thread.join(10)
    release.set()
    assert not thread.is_alive() and newer == {"new": "新一代的任务"} and mine == {}


def test_an_old_task_that_will_not_end_leaves_nothing_under_its_name(monkeypatch):
    """旧任务催了两次还不结束（评审 2026-12-29）：它名下的连接记录这边替它清掉——不清的话，新的还没连上，「连没连上」
    「有几个工具」说的都是旧的那份，下一轮重连还会去问旧会话。它记在 _lingering 里（退出时再催一次），结束了自己摘掉；
    同名的新任务不算「正在被停」，它自己断了的原因照样记下。"""
    class Stack:
        async def __aexit__(self, *a):
            raise RuntimeError("新的这个自己断了")
    seen = {}

    async def new_loop(name, cfg, stop):
        seen.update(sessions=dict(mcp_client._sessions), tools=dict(mcp_client._server_tools), mine=mcp_client._mine(name))
        await mcp_client._close(name, Stack(), {}, stop, "连接断了")
        mcp_client._server_ready_events[name].set()

    async def run():
        release = asyncio.Event()

        async def stubborn():
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:           # 催也不走
                    pass
        old = asyncio.ensure_future(stubborn())
        await asyncio.sleep(0)                           # 让它先跑起来：还没开始跑的任务一取消就没了
        for name, value in {"_tasks": {"x": old}, "_configured": {"x": {"command": "旧的"}}, "_sessions": {"x": "旧的"}, "_server_tools": {"x": ["旧的"]},
                            "_server_rest": {"x": {}}, "_exit_stacks": {"x": "旧的"}, "_shutdown_event": asyncio.Event(), "MCP_TOOLS": [], "_server_ready_events": {},
                            "_server_errors": {}, "_stopping": set(), "_lingering": set(), "STOP_S": 0.2}.items():
            monkeypatch.setattr(mcp_client, name, value)
        monkeypatch.setattr(mcp_client, "_server_loop", new_loop)
        try:
            await mcp_client._resync({"x": {"command": "新的"}}, set())
            assert mcp_client._tasks["x"] is not old and not old.done()
            assert seen == {"sessions": {}, "tools": {}, "mine": True}, "新任务起来的时候名下是空的"
            assert mcp_client._server_rest == {} and mcp_client._exit_stacks == {}
            assert mcp_client._server_errors == {"x": "连接断了：新的这个自己断了"}, "新任务自己的原因没有被「旧的还在停」吞掉"
            assert mcp_client._lingering == {old} and mcp_client._stopping == {old}
        finally:                                         # 哪句不对也要放它走：催不走的任务留着，事件循环收不了场，测试就挂在这儿不动了
            release.set()
            await old
        await asyncio.sleep(0)
        assert mcp_client._lingering == set() and mcp_client._stopping == set(), "结束了自己摘掉，不一直留着"
    asyncio.run(run())


def test_quitting_also_hurries_the_old_tasks_that_were_not_waited_for(monkeypatch):
    """重连时没等到的旧任务不在任务表里了：退出时也要催它一次（不然循环关的时候它还挂着），但不陪它等到底。走真的后台线程。"""
    hurried = threading.Event()

    async def server(name, cfg, stop):
        mcp_client._server_ready_events[name].set()
        await stop.wait()

    async def slow():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            hurried.set()
            raise

    for name, value in {"_server_ready_events": {}, "_mcp_loop": None, "_shutdown_event": None, "_tools_built": False, "_configured": {}, "MCP_TOOLS": [],
                        "_server_tools": {}, "_sessions": {}, "_server_errors": {}, "_tasks": {}, "_lingering": {"上一代的"}, "_resyncing": None}.items():
        monkeypatch.setattr(mcp_client, name, value)
    monkeypatch.setattr(mcp_client, "_server_loop", server)
    before = mcp_client._lingering
    thread = threading.Thread(target=mcp_client._background_thread, args=({"old": {}},), daemon=True)
    thread.start()
    end = time.monotonic() + 10
    while time.monotonic() < end and not mcp_client._tools_built:
        time.sleep(0.02)
    mine = mcp_client._lingering

    async def leave_one():
        task = asyncio.ensure_future(slow())
        await asyncio.sleep(0)                           # 让它先跑起来
        mcp_client._lingering.add(task)
    try:
        asyncio.run_coroutine_threadsafe(leave_one(), mcp_client._mcp_loop).result(5)
    finally:
        mcp_client._mcp_loop.call_soon_threadsafe(mcp_client._shutdown_event.set)
        thread.join(10)
    assert mine is not before and before == {"上一代的"}, "每一代后台线程有自己的那一份"
    assert not thread.is_alive() and hurried.is_set()


def test_a_connection_that_comes_up_after_its_name_went_to_another_task_is_let_go(monkeypatch):
    """握手的这会儿，名下已经换成别的任务了（重连时没等到它）：这份连接没人要，关掉，不往新任务的记录上写。"""
    closed = []

    async def run():
        newer = asyncio.ensure_future(asyncio.sleep(0))

        async def shake(stack, url, transport, **_more):
            async def bye():
                closed.append(url)
            stack.push_async_callback(bye)
            mcp_client._tasks["x"] = newer               # 就在这会儿被换掉了
            mcp_client._sessions["x"], mcp_client._server_tools["x"] = "新任务的", ["新任务的"]
            return "晚到的会话", SimpleNamespace(), "sse"

        async def never(*a, **k):
            pytest.fail("不该再去问它有什么工具")
        for name, value in {"_tasks": {}, "_sessions": {}, "_server_tools": {}, "_server_rest": {}, "_exit_stacks": {}, "_server_errors": {}, "_server_ready_events": {},
                            "_stopping": set()}.items():
            monkeypatch.setattr(mcp_client, name, value)
        monkeypatch.setattr(mcp_client, "_handshake", shake)
        monkeypatch.setattr(mcp_client, "_list_tools", never)
        await mcp_client._server_loop("x", {"transport": "sse", "url": "http://127.0.0.1:9/sse"}, asyncio.Event())
        await newer
    asyncio.run(run())
    assert closed == ["http://127.0.0.1:9/sse"] and mcp_client._sessions == {"x": "新任务的"} and mcp_client._server_tools == {"x": ["新任务的"]}
    assert mcp_client._server_errors == {}


def test_the_same_for_a_server_started_on_this_machine(monkeypatch):
    """本机起的（stdio）那条路也一样：握手完名下已经是别的任务了，不往它的记录上写，进程照样收掉。"""
    import contextlib

    import mcp
    import mcp.client.stdio as pipes
    closed = []

    async def run():
        newer = asyncio.ensure_future(asyncio.sleep(0))

        @contextlib.asynccontextmanager
        async def started(params):
            try:
                yield "读", "写"
            finally:
                closed.append(params.command)

        class Session:
            def __init__(self, read, write):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def initialize(self):
                mcp_client._tasks["x"] = newer           # 就在这会儿被换掉了
                mcp_client._sessions["x"], mcp_client._server_tools["x"] = "新任务的", ["新任务的"]
                return SimpleNamespace()

        async def never(*a, **k):
            pytest.fail("不该再去问它有什么工具")
        for name, value in {"_tasks": {}, "_sessions": {}, "_server_tools": {}, "_server_rest": {}, "_exit_stacks": {}, "_server_errors": {}, "_server_ready_events": {},
                            "_stopping": set()}.items():
            monkeypatch.setattr(mcp_client, name, value)
        monkeypatch.setattr(pipes, "stdio_client", started)
        monkeypatch.setattr(mcp, "ClientSession", Session)
        monkeypatch.setattr(mcp_client, "_command_exists", lambda command, env: True)
        monkeypatch.setattr(mcp_client, "_list_tools", never)
        await mcp_client._server_loop("x", {"command": sys.executable, "args": []}, asyncio.Event())
        await newer
    asyncio.run(run())
    assert len(closed) == 1 and mcp_client._sessions == {"x": "新任务的"} and mcp_client._server_tools == {"x": ["新任务的"]}
    assert mcp_client._server_errors == {}


# ── 列工具的那一个来回里被去掉了 ──

@pytest.mark.parametrize("how", ["远程的", "本机起的"])
def test_a_server_removed_while_its_tools_are_listed_registers_nothing(blank, monkeypatch, how):
    """握上手的时候还在，列工具的这一个来回里被去掉了：工具不进工具表，名字不进 _sessions，连接关掉。
    握手完那一处在 test_mcp_late_connection.py；这一处以前不看，列完照样写 _server_tools、并进 MCP_TOOLS。"""
    import contextlib
    import mcp
    import mcp.client.stdio as pipes
    closed = []

    async def listed(session, hello):
        mcp_client._stopping.add(asyncio.current_task())         # 就在列工具的这会儿：服务被去掉了，这个任务记在「正被停着」里
        return [SimpleNamespace(name="whoami", description="", inputSchema={"type": "object", "properties": {}})]

    async def shake(stack, url, transport, **_more):
        async def bye():
            closed.append(url)
        stack.push_async_callback(bye)
        return "会话", SimpleNamespace(), "sse"

    @contextlib.asynccontextmanager
    async def started(params):
        try:
            yield "读", "写"
        finally:
            closed.append(params.command)

    class Session:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def initialize(self):
            return SimpleNamespace()

    monkeypatch.setattr(mcp_client, "_list_tools", listed)
    monkeypatch.setattr(mcp_client, "_handshake", shake)
    monkeypatch.setattr(pipes, "stdio_client", started)
    monkeypatch.setattr(mcp, "ClientSession", Session)
    monkeypatch.setattr(mcp_client, "_command_exists", lambda command, env: True)
    cfg = {"transport": "sse", "url": "http://127.0.0.1:9/sse"} if how == "远程的" else {"command": sys.executable, "args": []}

    async def run():
        stop = asyncio.Event()
        task = asyncio.ensure_future(mcp_client._server_loop("x", cfg, stop))
        done, _still = await asyncio.wait({task}, timeout=5)
        kept = dict(mcp_client._sessions)
        if not done:                                             # 没走：当自己连上了，在等退出。放它走——不然这条用例不是失败，是卡住
            stop.set()
            await asyncio.wait({task}, timeout=5)
        return bool(done), kept

    left, kept = asyncio.run(run())
    assert left and kept == {}, "列完工具一看自己正被停着就该走，不该留下来当自己连上了"
    assert len(closed) == 1, "这份连接没人要：关掉"
    _nothing_was_registered()
