"""命令连它起的子进程一起收掉：taskkill 来不及跑完的时候（机器很忙），和退出灵犀的时候。全用真进程。"""
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src import background, win_tree

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 的进程表")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SLEEP = "import time; time.sleep(60)"
# 自己、孩子、孙子：各把编号写下来
FAMILY = "import subprocess, sys, os, time; n = int(sys.argv[2]); open(os.path.join(sys.argv[1], str(n)), 'w').write(str(os.getpid()));\nif n: subprocess.Popen([sys.executable, '-c', sys.argv[3], sys.argv[1], str(n - 1), sys.argv[3]], stdin=-3)\ntime.sleep(60)"


def start(code, *args):
    return subprocess.Popen([sys.executable, "-c", code, *args], stdin=subprocess.DEVNULL)


@pytest.fixture
def family(tmp_path):
    p = start(FAMILY, str(tmp_path), "2", FAMILY)
    files, end = [tmp_path / str(n) for n in (2, 1, 0)], time.monotonic() + 30
    while not all(f.exists() and f.read_text() for f in files):
        assert time.monotonic() < end, "一家子没起全"
        time.sleep(0.05)
    k = win_tree._kernel()
    held = [k.OpenProcess(0x101001, False, int(f.read_text())) for f in files]        # 攥着句柄看，编号重用也不会看错
    p.left = lambda: [i for i, h in enumerate(held) if k.WaitForSingleObject(h, 2000)]
    yield p
    for h in held:
        k.TerminateProcess(h, 1)
        k.CloseHandle(h)


@pytest.fixture
def other():
    p = start(SLEEP)
    yield p
    p.kill()


def too_slow(cmd, *_a, **k):
    raise subprocess.TimeoutExpired(cmd, k.get("timeout"))


def test_the_whole_family_goes_and_nobody_else(family, other):
    assert win_tree.kill(family) and family.left() == [] and other.poll() is None


def test_a_busy_machine_leaves_nothing_behind(family, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(background.subprocess, "run", too_slow)
        assert background._kill_proc_tree(family) == {"request_sent": True, "tree_error": "", "error": ""}
    assert family.left() == []


def test_the_children_go_even_when_the_first_is_already_dead(family):
    family.kill()
    family.wait(5)
    assert win_tree.kill(family) and family.left() == []


def test_an_older_process_is_not_a_child(other, monkeypatch):
    """编号重用：进程表里写着是它起的，其实那个编号以前是别人的。"""
    time.sleep(0.05)
    p, real = start(SLEEP), win_tree._table
    monkeypatch.setattr(win_tree, "_table", lambda k: [*((a, b) for a, b in real(k) if a != other.pid), (other.pid, p.pid)])
    assert win_tree.kill(p) and p.wait(5) == 1 and other.poll() is None


@pytest.mark.parametrize("handle", [None, "不是数", 0, 1])
def test_without_its_handle_nothing_is_touched(other, handle):
    """测试里的假进程、只有编号的：编号可能早是别人的了。"""
    assert not win_tree.kill(SimpleNamespace(pid=other.pid, _handle=handle)) and other.poll() is None


def test_a_handle_of_another_process_touches_neither(family, other):
    """编号和句柄说的不是同一个：两边都不动，它们的孩子也不动。"""
    assert not win_tree.kill(SimpleNamespace(pid=family.pid, _handle=int(other._handle)))
    assert family.left() == [0, 1, 2] and other.poll() is None


EXIT = r"""
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from src import win_job; assert win_job.bind()
from src import background, shell_main, win_tree
from types import SimpleNamespace
p = subprocess.Popen([sys.executable, "-c", sys.argv[3], sys.argv[4], "1", sys.argv[3]], stdin=-3, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
background.start("一家子", p, cwd=None, project=None, session_id="s", session_key="s", is_subagent=False, run_id=None, task_id=None)
while not os.path.exists(os.path.join(sys.argv[4], "0")): time.sleep(0.05)
time.sleep(0.2)
if sys.argv[2] == "收不了":
    def no(cmd, *a, **k): raise subprocess.TimeoutExpired(cmd, 1)
    subprocess.run = no; win_tree.kill = lambda proc: False
let = []; real = win_job.let_go; win_job.let_go = lambda: (let.append(1), real())
shell_main._clean_up(SimpleNamespace(release=lambda: None))
print("放手了" if let else "没放手", flush=True)
os._exit(0)
"""


@pytest.mark.parametrize("how, said", [("收得了", "放手了"), ("收不了", "没放手")])
def test_quitting_leaves_no_command_running(tmp_path, how, said):
    """收不干净就不撤「后台一没、它们跟着没」那条规矩：由系统收。"""
    env = {**os.environ, "LINGXI_DATA_DIR": str(tmp_path / "d"), "LINGXI_LOG_DIR": str(tmp_path / "l"), "LINGXI_CONFIG_PATH": str(tmp_path / "c.json"), "PYTHONIOENCODING": "utf-8"}
    p = subprocess.Popen([sys.executable, "-c", EXIT, ROOT, how, FAMILY, str(tmp_path)], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    k, end, grandchild = win_tree._kernel(), time.monotonic() + 60, tmp_path / "0"
    while not (grandchild.exists() and grandchild.read_text()):
        assert time.monotonic() < end and p.poll() is None, p.stderr.read().decode("utf-8", "replace")[-800:]
        time.sleep(0.02)
    h = k.OpenProcess(0x101001, False, int(grandchild.read_text()))
    out, err = p.communicate(timeout=60)
    left = k.WaitForSingleObject(h, 3000)
    k.TerminateProcess(h, 1)
    k.CloseHandle(h)
    assert out.decode("utf-8").strip().endswith(said), err.decode("utf-8", "replace")[-800:]
    assert not left, "命令还在跑"


def test_a_start_that_cannot_resume_leaves_nothing_behind(monkeypatch):
    """挂起着起的进程放不了行：进程结束掉，作业的句柄和几条管道也收掉——调用的人拿不到它们，不收就每失败一次漏一份。"""
    import ctypes

    from src import win_job

    class _Resume:
        argtypes = restype = None

        def __call__(self, handle):
            return 1                                     # 不是 0：没放成

    class _Nt:
        NtResumeProcess = _Resume()

    real_dll, real_close, seen, closed = ctypes.WinDLL, win_job.Group.close, {}, []
    monkeypatch.setattr(win_job.ctypes, "WinDLL", lambda name, *a, **k: _Nt() if name == "ntdll" else real_dll(name, *a, **k))
    monkeypatch.setattr(win_job.Group, "close", lambda self: closed.append(self) or real_close(self))

    def popen(*a, **k):
        seen["proc"] = subprocess.Popen(*a, **k)
        return seen["proc"]

    with pytest.raises(OSError, match="没能放行"):
        win_job.Group.start(popen, [sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc = seen["proc"]
    assert proc.wait(10) is not None, "不留一个永远挂着的进程"
    assert proc.stdout.closed and proc.stderr.closed and closed and closed[0]._job is None

