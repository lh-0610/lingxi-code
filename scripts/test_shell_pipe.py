"""外壳和后台之间的管道（src/shell_pipe.py）、后台没了把子进程一起带走（src/win_job.py）。都用真进程、真管道。"""
import json
import os
import subprocess
import sys
import textwrap
import threading
import time

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="外壳目前只在 Windows 上用")


def run(code, **kw):
    """在单独的进程里跑一段后台代码，标准输入输出接成管道。"""
    head = f"import sys, os, json, time, threading, subprocess; sys.path.insert(0, {ROOT!r})\n"
    return subprocess.Popen([sys.executable, "-c", head + textwrap.dedent(code)], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, **kw)


ECHO = """
    from src import shell_pipe
    fds = shell_pipe.take_stdio()
    over = threading.Event()
    pipe = shell_pipe.Pipe(fds, lambda line: pipe.send(json.dumps({"heard": line}, ensure_ascii=False)),
                           lambda why: (print("lost", why, file=sys.stderr, flush=True), over.set()))
"""


def lines(p, n):
    return [json.loads(p.stdout.readline()) for _ in range(n)]


def alive(pid) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, stdin=subprocess.DEVNULL).stdout
    return str(pid).encode() in out


def gone(pid, secs=5) -> bool:
    end = time.monotonic() + secs
    while alive(pid):
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def test_nothing_else_gets_into_the_channel():
    """print、子进程往标准输出写的都到标准错误去；外壳发来的话子进程读不走。"""
    p = run(ECHO + """
    print("后台自己打印的")
    os.write(1, b"straight to fd 1\\n")
    subprocess.run([sys.executable, "-c", "import sys; print('child says', repr(sys.stdin.read()))"])      # 没指定输入输出：继承
    subprocess.run("echo from cmd", shell=True)
    pipe.send('{"ok": 1}')
    pipe.start()
    over.wait(10)
    """)
    p.stdin.write('{"话": "你好\\u2028"}\n{"b": 2}\n'.encode())
    p.stdin.flush()
    assert sorted(lines(p, 3), key=str) == sorted([{"ok": 1}, {"heard": '{"话": "你好\\u2028"}'}, {"heard": '{"b": 2}'}], key=str)
    out, err = p.communicate(timeout=10)
    assert out == b"", "没有别的东西混进来"
    err = err.decode("utf-8", "replace")
    assert "后台自己打印的" in err and "straight to fd 1" in err and "from cmd" in err and "child says ''" in err, err


def test_long_lines_arrive_whole_and_in_order():
    p = run(ECHO + "\n    pipe.start(); over.wait(20)")
    sent = [json.dumps({"i": i, "x": "字" * n}, ensure_ascii=False) for i, n in enumerate((3, 700_000, 0, 90_000, 5))]
    threading.Thread(target=lambda: (p.stdin.write("".join(s + "\n" for s in sent).encode()), p.stdin.flush()), daemon=True).start()
    assert [got["heard"] for got in lines(p, len(sent))] == sent
    p.communicate(timeout=10)


def test_half_a_line_is_not_a_line():
    """断在半句上：那半句不算数，只说一次断了。"""
    p = run(ECHO + "\n    pipe.start(); over.wait(10); time.sleep(0.3)")
    p.stdin.write(b'{"a": 1}\n{"post": "allow"}')
    p.stdin.close()
    assert lines(p, 1) == [{"heard": '{"a": 1}'}]
    assert p.stdout.read() == b""
    p.wait(10)
    assert p.stderr.read().decode("utf-8").count("lost") == 1


def test_it_notices_when_nobody_reads():
    p = run(ECHO + """
    pipe.start()
    while not over.wait(0.02):
        pipe.send('{"x": 1}')
    """)
    p.stdout.close()
    assert p.wait(10) == 0
    assert "lost 发不过去了" in p.stderr.read().decode("utf-8")


def test_a_child_left_running_does_not_keep_the_channel_open():
    """后台没了、它起的命令还在的时候，外壳也要马上知道：子进程手里不能拿着管道。"""
    p = run(ECHO + """
    pipe.start()
    child = subprocess.Popen("ping -n 30 127.0.0.1", stdout=subprocess.DEVNULL, close_fds=False)
    pipe.send(json.dumps({"pid": child.pid}))
    time.sleep(0.5)
    from src import win_job; win_job.die(0)
    """)
    pid = lines(p, 1)[0]["pid"]
    try:
        t = time.monotonic()
        assert p.stdout.read() == b"" and time.monotonic() - t < 5
        assert alive(pid), "子进程确实还在，不然这条什么也没说明"
    finally:
        subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"], capture_output=True, stdin=subprocess.DEVNULL)


CHILDREN = """
    from src import win_job
    assert win_job.bind()
    inner = "import subprocess, sys, time; print(subprocess.Popen('ping -n 60 127.0.0.1', stdout=subprocess.DEVNULL).pid, flush=True); time.sleep(60)"
    child = subprocess.Popen([sys.executable, "-c", inner], stdout=subprocess.PIPE)
    print(child.pid, int(child.stdout.readline()), flush=True)
"""


@pytest.mark.parametrize("how", ["killed", "crashed"])
def test_when_it_dies_everything_it_started_dies(how):
    p = run(CHILDREN + ("\n    time.sleep(60)" if how == "killed" else "\n    sys.stdin.readline(); win_job.die(5)"))
    child, grandchild = map(int, p.stdout.readline().split())
    assert alive(child) and alive(grandchild)
    if how == "killed":
        p.kill()
    else:
        p.stdin.write(b"\n")
        p.stdin.flush()
    p.wait(10)
    assert gone(child) and gone(grandchild)


def test_what_asked_to_be_on_its_own_stays():
    """用户点「在编辑器中打开」起来的：灵犀没了它还在，里面可能有没保存的东西。没说要脱离的照样一起没。"""
    p = run(CHILDREN + """
    from src import external_editor
    own = subprocess.Popen(["ping", "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=external_editor._BREAKAWAY)
    print(own.pid, flush=True)
    win_job.die(5)""")
    child, _grandchild = map(int, p.stdout.readline().split())
    own = int(p.stdout.readline())
    try:
        p.wait(10)
        assert gone(child) and alive(own)
    finally:
        subprocess.run(["taskkill", "/PID", str(own), "/F", "/T"], capture_output=True, stdin=subprocess.DEVNULL)


def test_letting_go_leaves_them_alone():
    """正常退出、该停的都停了以后：用户让它 start 起来的程序不跟着关。"""
    p = run(CHILDREN + "\n    win_job.let_go()")
    child, grandchild = map(int, p.stdout.readline().split())
    try:
        assert p.wait(10) == 0
        time.sleep(0.3)
        assert alive(child) and alive(grandchild)
    finally:
        subprocess.run(["taskkill", "/PID", str(child), "/F", "/T"], capture_output=True, stdin=subprocess.DEVNULL)


def test_it_looks_for_another_one_before_loading_everything():
    """「已经开着一个」要马上说：界面和各家模型的 SDK 要加载十来秒，机器忙时更久。"""
    with open(os.path.join(ROOT, "src", "shell_main.py"), encoding="utf-8") as f:
        text = f.read()
    look = text.index("single_instance.acquire(")
    assert look < text.index("from .ui"), "界面包一导入就全带起来了"
    before = "from src import crash_log, paths, shell_main, shell_pipe, single_instance, win_job, win_subprocess"
    code = f"import sys\n{before}\nprint([m for m in sys.modules if m.startswith(('src.ui', 'src.agent', 'langchain', 'openai', 'anthropic'))])"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert done.stdout.decode().strip() == "[]", done.stderr[-500:]
