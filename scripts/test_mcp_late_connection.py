"""被去掉的 MCP 服务，拖着没走的旧任务晚握手成了，不许把自己登记回去。

重连时要停的旧任务最多等 STOP_S，还不完就往下走（mcp_client._resync）：它名下的记录替它清掉，任务记在 _stopping / _lingering 里。
名字换给了新任务的，旧任务握手完一看名下不是自己（_mine）就走。可服务是被**去掉**的时候名下没有任务，_mine 说「是自己的」，
晚到的连接照样记进 _sessions、工具并回工具表，之后只有退出时才有人取消它——用户删掉的服务又出现在工具里（评审 2027-01-02）。
现在握手完还看一眼自己是不是正被停着。两条路（远程的、本机起的）都看。
"""
import asyncio
import contextlib
import sys
from types import SimpleNamespace

import pytest

from src import mcp_client


@pytest.fixture
def blank(monkeypatch):
    for name, value in {"_tasks": {}, "_sessions": {}, "_server_tools": {}, "_server_rest": {}, "_exit_stacks": {}, "_server_errors": {}, "_server_ready_events": {},
                        "_stopping": set()}.items():
        monkeypatch.setattr(mcp_client, name, value)

    async def never(*a, **k):
        pytest.fail("不该再去问它有什么工具")
    monkeypatch.setattr(mcp_client, "_list_tools", never)
    monkeypatch.setattr(mcp_client, "MCP_TOOLS", [])


def _nothing_was_registered():
    assert mcp_client._sessions == {} and mcp_client._server_tools == {} and mcp_client._server_rest == {} and mcp_client.MCP_TOOLS == []
    assert mcp_client._server_errors == {}, "是我们自己停的，不记成「连接断了」"


def test_a_removed_server_that_comes_up_late_registers_nothing(blank, monkeypatch):
    closed = []

    async def run():
        async def shake(stack, url, transport, **_more):
            async def bye():
                closed.append(url)
            stack.push_async_callback(bye)
            mcp_client._stopping.add(asyncio.current_task())     # 就在握手的这会儿：服务被去掉了，没等到这个任务，它记在「正被停着」里，名下没人
            return "晚到的会话", SimpleNamespace(), "sse"
        monkeypatch.setattr(mcp_client, "_handshake", shake)
        await mcp_client._server_loop("x", {"transport": "sse", "url": "http://127.0.0.1:9/sse"}, asyncio.Event())
    asyncio.run(run())
    assert closed == ["http://127.0.0.1:9/sse"], "这份连接没人要：关掉"
    _nothing_was_registered()


def test_a_removed_server_that_comes_up_late_registers_nothing_when_started_on_this_machine(blank, monkeypatch):
    import mcp
    import mcp.client.stdio as pipes
    closed = []

    async def run():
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
                mcp_client._stopping.add(asyncio.current_task())
                return SimpleNamespace()
        monkeypatch.setattr(pipes, "stdio_client", started)
        monkeypatch.setattr(mcp, "ClientSession", Session)
        monkeypatch.setattr(mcp_client, "_command_exists", lambda command, env: True)
        await mcp_client._server_loop("x", {"command": sys.executable, "args": []}, asyncio.Event())
    asyncio.run(run())
    assert len(closed) == 1, "进程照样收掉"
    _nothing_was_registered()
