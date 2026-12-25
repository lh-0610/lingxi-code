"""退出、关窗口之前问的那句「还有什么在跑」怎么数：对话（正在生成的、停下但线程还在收尾的）和后台命令。

点 × 收进托盘、问不问、记住选择在 test_shell_tray.py / test_shell_rules.py，真窗口走一遍在 test_shell_daily.py。
"""
from src import background
from src import session as _session
from test_shell_view import ui, window  # noqa: F401 - 夹具


def test_running_work_summary_counts_chats_and_commands(ui, monkeypatch):  # noqa: F811
    class _S:
        def __init__(self, generating=False, alive=False):
            self.is_generating = generating
            self.last_worker = type("T", (), {"is_alive": lambda self: alive})()

    with monkeypatch.context() as m:
        m.setattr(_session, "live_sessions", lambda: [_S(generating=True), _S(alive=True), _S()])
        m.setattr(background, "list_snapshots", lambda **kw: [{"running": True}, {"running": False}, {"running": None}])
        assert ui._running_work_summary() == "2 个对话、1 个后台命令还在运行"

        m.setattr(_session, "live_sessions", lambda: [_S()])
        m.setattr(background, "list_snapshots", lambda **kw: [])
        assert ui._running_work_summary() == ""
