"""崩溃堆栈记录（src/crash_log.py）：真崩溃留下所有线程的 Python 堆栈；正常退出不留文件；
被接住的访问违例注明「不是崩溃」；上次强杀留下的空文件下次启动清掉。

崩溃要在子进程里造（faulthandler._sigsegv），本进程不受影响。
"""
import os
import subprocess
import sys
import textwrap

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHILD = textwrap.dedent("""
    import sys, threading, time
    sys.path.insert(0, {root!r})
    from src import crash_log
    crash_log.enable({d!r})

    def lingxi_worker_marker():
        time.sleep(30)

    threading.Thread(target=lingxi_worker_marker, daemon=True).start()
    time.sleep(0.2)
    mode = {mode!r}
    if mode == "crash":
        import faulthandler
        faulthandler._sigsegv()
    elif mode == "handled_av":
        import ctypes
        try:
            ctypes.string_at(0)
        except OSError:
            pass
""")


def _child(tmp_path, mode):
    code = CHILD.format(root=ROOT, d=str(tmp_path), mode=mode)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL)
    files = sorted(p for p in tmp_path.iterdir() if p.name.startswith("crash_"))
    return r, files


def test_a_crash_leaves_every_threads_python_stack(tmp_path):
    r, files = _child(tmp_path, "crash")
    assert r.returncode != 0
    assert len(files) == 1, files
    text = files[0].read_text(encoding="utf-8", errors="replace")
    assert "Fatal Python error" in text, text
    assert "lingxi_worker_marker" in text, "所有线程都要记（崩在主线程时，后台线程在干什么也要看得到）"
    assert "Current thread" in text


def test_a_normal_exit_leaves_no_file(tmp_path):
    r, files = _child(tmp_path, "normal")
    assert r.returncode == 0, r.stderr
    assert files == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 上 faulthandler 先于异常处理触发")
def test_a_handled_access_violation_is_marked_not_a_crash(tmp_path):
    r, files = _child(tmp_path, "handled_av")
    assert r.returncode == 0, r.stderr
    assert len(files) == 1, files
    text = files[0].read_text(encoding="utf-8", errors="replace")
    assert "access violation" in text and "不是崩溃" in text, text


def test_old_empty_files_are_cleared_but_real_crashes_kept(tmp_path):
    (tmp_path / "crash_20260101_000000_1.log").write_text("", encoding="utf-8")
    (tmp_path / "crash_20260101_000000_2.log").write_text("Fatal Python error", encoding="utf-8")
    r, files = _child(tmp_path, "normal")
    assert r.returncode == 0, r.stderr
    assert [p.name for p in files] == ["crash_20260101_000000_2.log"]


def test_an_unusable_log_dir_does_not_break_startup(tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    code = (f"import sys; sys.path.insert(0, {ROOT!r}); from src import crash_log; "
            f"print(crash_log.enable({str(blocker)!r}))")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode == 0 and r.stdout.strip() == "None", (r.stdout, r.stderr)


# ── 没接住的 Python 异常写进日志（install_exception_logging）──

@pytest.fixture
def hooks(monkeypatch, caplog):
    """装钩子前把 sys / threading 原来的钩子换成记录调用的假钩子，测完由 monkeypatch 还原。"""
    import logging
    import threading
    from src import crash_log
    prev_calls = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: prev_calls.append(("sys", a[0])))
    monkeypatch.setattr(threading, "excepthook", lambda args: prev_calls.append(("thread", args.exc_type)))
    monkeypatch.setattr(crash_log, "_installed", False)
    monkeypatch.setattr(crash_log, "_seen", {})
    caplog.set_level(logging.ERROR, logger="agent")
    crash_log.install_exception_logging()
    return crash_log, prev_calls, caplog


def _raise(exc):
    try:
        raise exc
    except BaseException as e:      # noqa: BLE001
        return type(e), e, e.__traceback__


def test_main_thread_exception_is_logged_with_its_traceback(hooks):
    _crash_log, prev, caplog = hooks
    sys.excepthook(*_raise(AttributeError("'MessageView' object has no attribute 'notice'")))
    rec = caplog.records[-1]
    assert "没接住的异常（主线程）" in rec.getMessage() and "AttributeError" in rec.getMessage()
    assert rec.exc_info and rec.exc_info[0] is AttributeError
    assert prev == [("sys", AttributeError)]          # 原来的钩子照旧调用


def test_keyboard_interrupt_is_not_logged(hooks):
    _crash_log, prev, caplog = hooks
    sys.excepthook(*_raise(KeyboardInterrupt()))
    assert caplog.records == [] and prev == [("sys", KeyboardInterrupt)]


def test_background_thread_exception_names_the_thread(hooks):
    import threading
    _crash_log, prev, caplog = hooks

    def boom():
        raise ValueError("bad")

    t = threading.Thread(target=boom, name="lingxi-worker")
    t.start()
    t.join(5)
    assert any("没接住的异常（线程 lingxi-worker）：ValueError: bad" in r.getMessage() for r in caplog.records)
    assert ("thread", ValueError) in prev


def test_thread_system_exit_is_not_logged(hooks):
    import threading
    _crash_log, prev, caplog = hooks
    t = threading.Thread(target=lambda: (_ for _ in ()).throw(SystemExit()))
    t.start()
    t.join(5)
    assert caplog.records == []


def test_the_same_error_in_a_loop_does_not_flood_the_log(hooks):
    crash_log, prev, caplog = hooks
    for _ in range(crash_log.EVERY_N):
        sys.excepthook(*_raise(ZeroDivisionError("x")))      # 同一行反复抛
    full = [r for r in caplog.records if r.exc_info]
    counts = [r for r in caplog.records if "累计" in r.getMessage()]
    assert len(full) == crash_log.FULL_REPEATS
    assert len(counts) == 1 and f"累计 {crash_log.EVERY_N} 次" in counts[0].getMessage()
    assert len(prev) == crash_log.EVERY_N                     # 原来的钩子每次都调


def test_different_places_are_counted_separately(hooks):
    crash_log, prev, caplog = hooks
    for _ in range(crash_log.FULL_REPEATS):
        sys.excepthook(*_raise(ValueError("a")))
    sys.excepthook(*_raise(KeyError("b")))
    assert sum(1 for r in caplog.records if r.exc_info) == crash_log.FULL_REPEATS + 1


def _raise_elsewhere(exc):
    try:
        raise exc                   # 和 _raise 不是同一行
    except BaseException as e:      # noqa: BLE001
        return type(e), e, e.__traceback__


def test_same_type_from_another_place_still_gets_a_full_traceback(hooks):
    crash_log, prev, caplog = hooks
    for _ in range(crash_log.FULL_REPEATS):
        sys.excepthook(*_raise(AttributeError("here")))
    sys.excepthook(*_raise_elsewhere(AttributeError("there")))
    assert caplog.records[-1].exc_info and "there" in caplog.records[-1].getMessage()


def test_installing_twice_does_not_wrap_twice(hooks):
    crash_log, prev, caplog = hooks
    crash_log.install_exception_logging()
    sys.excepthook(*_raise(RuntimeError("once")))
    assert prev == [("sys", RuntimeError)] and len(caplog.records) == 1


LOOP_CHILD = textwrap.dedent("""
    import os, sys
    os.environ["LINGXI_LOG_DIR"] = {d!r}
    os.environ["LINGXI_DATA_DIR"] = {d!r}
    sys.path.insert(0, {root!r})
    from src import crash_log
    crash_log.install_exception_logging()
    from src.loop import Object, Signal, Timer, loop

    class Page(Object):
        clicked = Signal()

    page = Page()

    def slot():
        raise AttributeError("from timer slot")

    def handler():
        raise AttributeError("from signal handler")

    def job():
        raise AttributeError("from posted job")

    page.clicked.connect(handler)
    Timer.singleShot(0, slot)
    Timer.singleShot(10, page.clicked.emit)
    loop.post(job)
    Timer.singleShot(60, loop.quit)
    loop.run()
    print("still running after the errors")
""")


def test_exceptions_in_ui_callbacks_reach_the_log_file(tmp_path):
    """这次的实际情形：灵犀跑在界面线程的循环里，定时器、信号的接收方、排队的活里抛了没接住的异常：都写进日志，循环照转。"""
    r = subprocess.run([sys.executable, "-I", "-c", LOOP_CHILD.format(root=ROOT, d=str(tmp_path))],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    assert "still running after the errors" in r.stdout, r.stderr[-2000:]
    logs = "".join(open(p, encoding="utf-8", errors="replace").read()
                   for p in (tmp_path / n for n in os.listdir(tmp_path)) if str(p).endswith(".log"))
    for where, name in (("from timer slot", "in slot"), ("from signal handler", "in handler"), ("from posted job", "in job")):
        assert f"AttributeError: {where}" in logs and name in logs, logs[-2000:]
    assert logs.count("Traceback") >= 3


def test_the_app_installs_it_right_after_crash_logging():
    with open(os.path.join(ROOT, "src", "shell_main.py"), encoding="utf-8") as f:
        src = f.read()
    enable = src.index("crash_log.enable(LOG_DIR)")
    install = src.index("crash_log.install_exception_logging()")
    assert 0 < install - enable < 400
