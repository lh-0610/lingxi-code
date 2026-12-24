"""只开一个灵犀：再点图标时叫出已经开着的窗口，不开第二个；重启时先让出名字。

真的锁文件 + 命名管道；「第二次启动」用真的子进程，和实际一样不在
同一个线程里。名字带随机后缀，不和本机正开着的灵犀撞。
"""
import os
import subprocess
import sys
import time
import uuid

import pytest

from src import single_instance

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 子进程里模拟「又点了一次图标」：抢不到就去叫开着的那个；打印 抢到没有 / 叫到没有
_SECOND_LAUNCH = """
import sys
sys.path.insert(0, {root!r})
from src import single_instance as si
got = si.acquire({name!r}, lambda: None)
print(got, (not got) and si.notify_running({name!r}, wait_s=1))
"""


@pytest.fixture()
def qapp(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def name():
    yield f"lingxi-test-{uuid.uuid4().hex[:12]}"
    single_instance.release()
    single_instance._name, single_instance._on_show = "", None


def _second_launch(app, name, until=lambda: True, seconds=20.0):
    """起一个子进程当第二次启动，期间本进程照常跑事件循环（服务端要靠它收消息）；
    子进程退出后再等 until 成立（最多 2 秒：消息可能比退出晚一点处理到）。"""
    proc = subprocess.Popen([sys.executable, "-c", _SECOND_LAUNCH.format(root=ROOT, name=name)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and proc.poll() is None:
        app.processEvents()
        time.sleep(0.01)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and not until():
        app.processEvents()
        time.sleep(0.01)
    out = proc.communicate(timeout=10)[0]
    return out.strip().splitlines()[-1] if out.strip() else out


def test_name_depends_on_the_data_folder(tmp_path):
    """源码跑的和安装版数据不在一处，可以同时开；同一套数据只能开一个。"""
    a, b = tmp_path / "a", tmp_path / "b"
    assert single_instance.server_name(str(a)) == single_instance.server_name(str(a))
    assert single_instance.server_name(str(a)) != single_instance.server_name(str(b))


def test_nobody_running_means_start_normally(qapp, name):
    t0 = time.monotonic()
    assert single_instance.notify_running(name) is False
    assert time.monotonic() - t0 < 3, "没有在跑的就别让启动多等"


def test_second_launch_brings_up_the_first_window_and_quits(qapp, name):
    shown = []
    assert single_instance.acquire(name, lambda: shown.append(1))
    result = _second_launch(qapp, name, until=lambda: shown)
    assert result == "False True", f"第二次启动拿不到、叫到了开着的那个：{result}"
    assert shown, "开着的那个要把窗口拿出来"


def test_restart_releases_the_name_and_can_take_it_back(qapp, name):
    """设置里「立即重启」：先让出名字，新进程才能成为那一个；没重启成就拿回来。"""
    assert single_instance.acquire(name, lambda: None)
    single_instance.release()
    assert _second_launch(qapp, name) == "True False", "让出来之后新进程能拿到"
    assert single_instance.reacquire()
    assert single_instance.notify_running(name) is True


# ── 和旧版（QLockFile + QLocalServer）认得彼此：已经装着的还是旧的 ──

_OLD = """
import os, sys, time
from PySide6.QtCore import QCoreApplication, QDir, QLockFile
from PySide6.QtNetwork import QLocalServer, QLocalSocket
app, name, what = QCoreApplication([]), sys.argv[1], sys.argv[2]
lock = QLockFile(os.path.join(QDir.tempPath(), name + '.lock')); lock.setStaleLockTime(0)
got = lock.tryLock(0)
if what == 'hold':
    server = QLocalServer(); server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption); server.listen(name)
    def came():
        c = server.nextPendingConnection()
        def read():
            if bytes(c.readAll()).startswith(b'show'): print('show', flush=True); c.write(b'ok')
            c.disconnectFromServer()
        c.readyRead.connect(read)
        if c.bytesAvailable(): read()
    server.newConnection.connect(came)
    print('held' if got else 'no', flush=True); app.exec()
elif what == 'crash':
    print('held', flush=True); os._exit(1)
else:
    s = QLocalSocket(); s.connectToServer(name); up = s.waitForConnected(500)
    if up: s.write(b'show'); s.waitForBytesWritten(500); up = s.waitForReadyRead(3000) and bytes(s.readAll()) == b'ok'
    print(got, up, flush=True)
"""


def _old(name, what):
    return subprocess.Popen([sys.executable, "-c", _OLD, name, what], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def test_the_old_version_is_running(name):
    p = _old(name, "hold")
    try:
        assert p.stdout.readline().strip() == "held"
        assert single_instance.acquire(name, lambda: None) is False
        assert single_instance.notify_running(name, sure=True) is True
        assert p.stdout.readline().strip() == "show"
    finally:
        p.kill()
        p.wait(10)
    assert single_instance.acquire(name, lambda: None), "它没了，锁就没人要了"


def test_the_old_version_is_opened_second(qapp, name):
    shown = []
    assert single_instance.acquire(name, lambda: shown.append(1))
    p, end = _old(name, "second"), time.monotonic() + 20
    while p.poll() is None and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert p.stdout.read().strip().splitlines()[-1] == "False True" and shown == [1]


def test_a_lock_left_by_a_crash(name):
    p = _old(name, "crash")
    assert p.stdout.readline().strip() == "held"
    p.wait(10)
    from PySide6.QtCore import QDir
    assert os.path.exists(os.path.join(QDir.tempPath(), name + ".lock")), "旧版崩了会留下文件"
    assert single_instance.acquire(name, lambda: None)


# ── 不老实的、卡住的 ──

def test_someone_who_connects_and_says_nothing(qapp, name):
    """连上来不说话的占不住：后面的人照样叫得到，叫错的不理。"""
    shown = []
    assert single_instance.acquire(name, lambda: shown.append(1))
    path = "\\\\.\\pipe\\" + name
    def knock():
        for _ in range(50):
            try:
                return open(path, "r+b", buffering=0)
            except OSError:                              # 刚好在挂下一个的空当
                time.sleep(0.02)
        raise AssertionError("一直连不上")
    silent, wrong = [knock() for _ in range(3)], knock()
    wrong.write(b"quit")
    try:
        assert _second_launch(qapp, name, until=lambda: shown) == "False True" and shown == [1]
    finally:
        for f in (*silent, wrong):
            f.close()


def test_a_stuck_window_is_not_called_an_answer(name):
    """界面线程卡住了：连得上，但要准信的得说叫不应。"""
    assert single_instance.acquire(name, lambda: None)
    t0 = time.monotonic()
    assert single_instance.notify_running(name, sure=True) is False          # 界面线程正是现在这个线程，在等
    assert 2 < time.monotonic() - t0 < 6


def test_many_at_once_only_one_wins(name):
    code = f"import sys, time\nsys.path.insert(0, {ROOT!r})\nfrom src import single_instance as si\nsys.stdin.readline()\nprint(si.acquire({name!r}, lambda: None), flush=True)\ntime.sleep(3)"
    ps = [subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) for _ in range(8)]
    time.sleep(2)
    for p in ps:
        p.stdin.write("\n")
        p.stdin.flush()
    got = [p.stdout.readline().strip() for p in ps]
    for p in ps:
        p.kill()
        p.wait(10)
    assert sorted(got) == ["False"] * 7 + ["True"]


def test_it_can_be_let_go_and_taken_many_times(name):
    for _ in range(30):
        assert single_instance.acquire(name, lambda: None)
        single_instance.release()
