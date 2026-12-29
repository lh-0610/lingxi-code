"""插件带的 MCP 服务，真起一个（fake_mcp.py，走真的协议）。单独一个文件：test_plugins 里不许起真进程。"""
import os
import pathlib
import subprocess
import threading
import time

import pytest

from src import mcp_client, plugins
from test_plugins import PY, put, put_in


def test_a_real_server_from_a_plugin(tmp_path, isolated_memory, monkeypatch):
    """真起一个：相对路径从插件里算，知道自己住在哪。"""
    pytest.importorskip("mcp")
    here = pathlib.Path(__file__).parent
    put(tmp_path / "kit", server_dot_py=(here / "fake_mcp.py").read_text(encoding="utf-8"), _dot_mcp_dot_json={"mcpServers": {"假的": {"command": PY, "args": ["${CLAUDE_PLUGIN_ROOT}/server.py"], "cwd": "${CLAUDE_PLUGIN_ROOT}"}}})
    put_in(tmp_path / "kit")
    monkeypatch.setattr(mcp_client, "CONFIG_PATH", str(tmp_path / "没有.json"))
    monkeypatch.setattr(mcp_client, "init_mcp", mcp_client.real_init_mcp)    # conftest 把它换成了空的；这里只有上面那个假的
    import mcp.client.stdio as pipes
    real = pipes.stdio_client
    with open(os.devnull, "w") as nowhere:
        monkeypatch.setattr(pipes, "stdio_client", lambda params: real(params, errlog=nowhere))
        try:
            mcp_client._stop()                           # 同一个进程里前面的测试文件可能留着什么
            mcp_client.restart()
            end = time.monotonic() + 20
            while time.monotonic() < end and mcp_client._server_problem("kit:假的"):
                time.sleep(.1)
            assert mcp_client._server_problem("kit:假的") == "" and mcp_client._server_tool_list("kit:假的")
            tried = []
            plugins.remove("kit", lambda: tried.append(mcp_client.restart()))              # 它正在那个文件夹里跑着，也删得掉
            assert tried == [[]] * (os.name == "nt") and plugins.installed() == [] and not os.path.exists(os.path.join(plugins.home(), "kit"))
        finally:
            mcp_client._stop()                           # 不是 shutdown：那是「要退出了」，之后再叫重连就不连了
            mcp_client._bg_thread = None


def alive(pid) -> bool:
    if os.name != "nt":
        return os.path.exists(f"/proc/{pid}")
    return str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL).stdout


def test_turned_off_while_still_starting(tmp_path, isolated_memory, monkeypatch):
    """刚打开灵犀，它的服务还没回话就把插件停了：那个进程得真的没了，不能在后面一直跑。"""
    pytest.importorskip("mcp")
    said = tmp_path / "pid"
    put(tmp_path / "kit", server_dot_py=f"import os, sys\nopen({str(said)!r}, 'w').write(str(os.getpid()))\nfor line in sys.stdin: pass\nimport time; time.sleep(120)\n",
        _dot_mcp_dot_json={"不吭声": {"command": PY, "args": ["${CLAUDE_PLUGIN_ROOT}/server.py"]}})
    put_in(tmp_path / "kit")
    monkeypatch.setattr(mcp_client, "CONFIG_PATH", str(tmp_path / "没有.json"))
    monkeypatch.setattr(mcp_client, "init_mcp", mcp_client.real_init_mcp)
    import mcp.client.stdio as pipes
    real = pipes.stdio_client
    with open(os.devnull, "w") as nowhere:
        monkeypatch.setattr(pipes, "stdio_client", lambda params: real(params, errlog=nowhere))
        root = plugins.paths.get_data_dir()

        def start():
            plugins.paths.set_data_dir(root)
            mcp_client.init_mcp()
        starting = threading.Thread(target=start)
        try:
            starting.start()
            end = time.monotonic() + 30
            while time.monotonic() < end and not (said.exists() and said.read_text()):
                time.sleep(.05)
            pid = int(said.read_text())
            assert alive(pid)
            plugins.switch("kit", False)
            mcp_client.restart()
            assert not alive(pid) and mcp_client._configured == {} and not mcp_client._bg_thread.is_alive()
        finally:
            starting.join(30)
            mcp_client._stop()
            mcp_client._bg_thread = None
