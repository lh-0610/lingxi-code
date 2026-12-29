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
            error.error = SimpleNamespace(code=-32601)
        raise error
    return SimpleNamespace(send_ping=send_ping)


def test_which_connected_servers_count_as_still_there(monkeypatch):
    """问一声：回了的在；回「不认识这个请求」的也在（活着，只是没实现 ping）；连接断了、几秒不回、别的错，都算不在了。"""
    monkeypatch.setattr(mcp_client, "PING_S", 0.3)
    monkeypatch.setattr(mcp_client, "_sessions", {how: _session(how) for how in ("ok", "no such method", "old style", "closed", "hangs", "something else")} | {"no ping at all": object()})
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
    """重连时停掉一个服务，它关的时候报的错不是「连接断了」。"""
    class Stack:
        async def __aexit__(self, *a):
            raise RuntimeError("关的时候出的错")
    monkeypatch.setattr(mcp_client, "_server_errors", {})
    monkeypatch.setattr(mcp_client, "_stopping", {"mine"})
    asyncio.run(mcp_client._close("mine", Stack(), {}, asyncio.Event(), "连接断了"))
    assert mcp_client._server_errors == {}
    asyncio.run(mcp_client._close("other", Stack(), {}, asyncio.Event(), "连接断了"))
    assert mcp_client._server_errors == {"other": "连接断了：关的时候出的错"}
