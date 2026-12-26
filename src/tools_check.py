"""验证：run_tests（pytest 与 npm / maven / gradle / go / cargo / dotnet）、check_code（静态检查），
以及改完文件后的自动检查（_auto_check_suffix）。测试和检查的结果都记成验证证据。

从 tools.py 按领域拆出（2026-12-14）；tools.py 现在只做注册表，并转出这里的名字。
"""
import os
import sys
import time
import re
import contextlib
import shutil
import subprocess
from langchain_core.tools import tool

from . import state
from . import session as _session
from .verification import mark_tests as _v_mark_tests
from .paths import logger
from . import background as _bg
from . import win_rights
from .background import _kill_proc_tree
from .tools_common import (  # 共享底座（拆包：路径/项目根/子 Agent 沙箱/验证标记/shell cwd/搜索常量）
    _project_cwd, _resolve_path, _subagent_command_rejection,
    _mark_current_check, _shell_cwd, _norm_vpath, confined, work_root,
)


# ══════════════════════════════════════
# 测试运行工具
# ══════════════════════════════════════


def _parse_pytest_output(stdout: str, elapsed: float = 0.0) -> str:
    """解析 pytest stdout，提取计数 + 失败用例摘要 + 错误详情；
    解析不到则退回末尾 ~2000 字。
    失败时在末尾追加 [REPAIR_INFO] 结构化块，供自动修复循环使用。"""
    lines = stdout.strip().splitlines()

    # ── 计数：从末尾 summary 行抓 passed / failed / error ──
    passed = failed = errors = 0
    # (?<!\d)：只从一串数字的开头配。不加的话一长串数字里每个位置都要往后扫一遍，按长度的平方变慢
    m_passed = re.search(r'(?<!\d)(\d+)\s+passed', stdout)
    m_failed = re.search(r'(?<!\d)(\d+)\s+failed', stdout)
    m_error  = re.search(r'(?<!\d)(\d+)\s+error', stdout)
    if m_passed:
        passed = int(m_passed.group(1))
    if m_failed:
        failed = int(m_failed.group(1))
    if m_error:
        errors = int(m_error.group(1))

    has_counts = bool(m_passed or m_failed or m_error)

    # ── 失败用例行：pytest -q 末尾 "FAILED path::test — ErrorType: msg" ──
    failed_lines = []
    for line in reversed(lines):
        stripped = line.strip()
        if stripped.startswith("FAILED "):
            failed_lines.insert(0, stripped)
        elif failed_lines:
            # 遇到非 FAILED 行就停（FAILED 块通常是连续的）
            break

    # ── 提取每个失败用例的短 traceback（--tb=short 输出段） ──
    # pytest --tb=short 格式：
    #   FAILED tests/test_foo.py::test_bar - AssertionError: ...
    #   ====== short test summary =======
    #   或在 stdout 中间有 "____ test_bar ____" 分隔段 + traceback
    error_details: dict[str, str] = {}  # test_id -> 最后几行错误信息
    _tb_section_re = re.compile(r'^_{2,}\s+(.+?)\s+_{2,}$')  # ______ test_bar ______
    _file_line_re = re.compile(r'^\s+(\S.*\.py):(\d+):\s+in\s+')  # 文件:行号: in func（路径从第一个不是空白的字起：\s+ 和 .+ 抢同一串空格是平方）
    _assertion_re = re.compile(r'^[Ee]\s+(.+)$')  # E   AssertionError: ...

    i = 0
    while i < len(lines):
        # 匹配 traceback 段的标题行 "____ test_name ____"
        m = _tb_section_re.match(lines[i])
        if m:
            test_name = m.group(1)
            # 往后扫描几行，找文件:行号 和 E 行
            tb_lines: list[str] = []
            j = i + 1
            while j < len(lines) and j < i + 30:  # 限制扫描范围
                line = lines[j]
                # 遇到下一个段标题或短 summary 行停止
                if _tb_section_re.match(line) and j > i + 1:
                    break
                if line.strip().startswith("FAILED ") or line.strip().startswith("===="):
                    break
                fm = _file_line_re.match(line)
                if fm:
                    tb_lines.append(f"  File {fm.group(1)}:{fm.group(2)}")
                am = _assertion_re.match(line)
                if am:
                    tb_lines.append(f"  {am.group(1)}")
                j += 1
            if tb_lines:
                error_details[test_name] = "\n".join(tb_lines[-4:])  # 最多 4 行
            i = j
            continue
        i += 1

    # ── 无法解析：退回 stdout 末尾 ~2000 字 ──
    if not has_counts and not failed_lines:
        tail = stdout[-2000:] if len(stdout) > 2000 else stdout
        # 这句里别出现「失败」：自动修复循环曾经扫到它，把没有测试的项目当成测试挂了
        return f"（没能从 pytest 输出里数出用例个数，以下为原始输出尾部）\n{tail}"

    # ── 拼精炼摘要 ──
    time_str = f"（{elapsed:.2f}s）" if elapsed > 0 else ""
    parts = []
    if failed or errors:
        parts.append(f"❌ {failed + errors} failed / {passed} passed{time_str}")
    else:
        parts.append(f"✅ {passed} passed{time_str}，全部通过")

    if failed_lines:
        parts.append("失败用例：")
        for fl in failed_lines[:20]:  # 最多列 20 条
            # "FAILED path::test — ErrorType: msg" 原样展示
            test_info = fl[len("FAILED "):]
            parts.append(f"  - {test_info}")
            # 尝试匹配 traceback 详情
            # test_info 格式："path::test_name — ErrorType: msg"
            test_id = test_info.split(" — ")[0].strip() if " — " in test_info else test_info.strip()
            # 按 test_id 或 test_id 的最后部分（::test_name）匹配
            for key, detail in error_details.items():
                if key == test_id or test_id.endswith(f"::{key}") or key in test_id:
                    parts.append(detail)
                    break
        if len(failed_lines) > 20:
            parts.append(f"  ...（共 {len(failed_lines)} 个失败用例，仅列前 20）")

    # ── [REPAIR_INFO] 结构化块（供自动修复循环解析） ──
    if failed or errors:
        repair_info: list[str] = []
        repair_info.append(f"status=failed|tests={failed + errors}|passed={passed}|errors={errors}")
        for fl in failed_lines[:5]:  # 最多报 5 个
            test_info = fl[len("FAILED "):]
            repair_info.append(f"test: {test_info}")
        parts.append("\n[REPAIR_INFO]")
        parts.append("\n".join(repair_info))
        parts.append("[/REPAIR_INFO]")
        parts.append("\n（用 read_file 打开对应文件定位修复）")

    return "\n".join(parts)


def _resolve_python(root: str = ""):
    """挑一个真 Python 解释器跑 pytest（不是裸 sys.executable）：
    ① 项目内 venv（.venv/venv/env）——最贴合被测项目的依赖
    ② 开发期（非 frozen）用 sys.executable（应用自己的 Python，跟项目同环境时正好）
    ③ 系统 PATH 上的 python/python3
    打包(frozen)后 sys.executable=灵犀.exe、`-m pytest` 跑不了，故 frozen 下跳过 ②。"""
    root = root or _project_cwd()
    bindir = "Scripts" if os.name == "nt" else "bin"
    pyname = "python.exe" if os.name == "nt" else "python"
    for venv in (".venv", "venv", "env"):
        cand = os.path.join(root, venv, bindir, pyname)
        if os.path.isfile(cand):
            return cand
    if not getattr(sys, "frozen", False):
        return sys.executable
    return shutil.which("python") or shutil.which("python3") or sys.executable


def _evidence_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _first_lines(text: str, limit: int = 3) -> str:
    """摘要只留前几行：完整输出已经在 chat_history 里，结果卡不该再存一份。"""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(lines[:limit])


def _record_run_evidence(**fields):
    """把一条真实执行记录写进当前会话的验证状态（拿不到会话时静默跳过）。

    `t0` 传 perf 起点，这里换算成毫秒——调用方不必各自算一遍。
    `run_id` 从当前会话的运行记录取，不让调用方去猜自己属于哪一轮。
    """
    from .verification import record_evidence as _rec
    t0 = fields.pop("t0", None)
    if t0 is not None and "duration_ms" not in fields:
        fields["duration_ms"] = int((time.time() - t0) * 1000)
    try:
        sess = _session.current_session()
        run = getattr(sess, "last_run", None)
        if isinstance(run, dict) and not fields.get("run_id"):
            fields["run_id"] = run.get("id") or ""
        task = getattr(sess, "current_task", None)
        if isinstance(task, dict) and not fields.get("task_id"):
            fields["task_id"] = task.get("id") or ""
        return _rec(sess.verification, **fields)
    except Exception as e:
        logger.debug(f"记录验证证据失败（已忽略）: {e}")
        return None


class _TestsStopped(Exception):
    """跑测试期间用户点了停止（停止键，或后台任务面板里停这一条），测试进程树已经杀掉。"""


_TEST_STOP_POLL_S = 0.2   # 跑测试时多久看一次停止标志


_NEEDS_ADMIN = "确实要管理员才跑得过的测试（建符号链接、改系统的东西），用 run_command 加 admin=True 单独跑那几条，会先问用户"


def _run_test_process(argv, *, cwd, env, timeout):
    """跑测试进程，等同 subprocess.run(capture_output=True)，另外两件事：

    - 跑的时候每 _TEST_STOP_POLL_S 秒看一次停止标志。subprocess.run 会一直阻塞到进程退出：
      全量测试一跑就是几分钟，期间点停止什么都不会发生，worker 还占着这条会话；
    - 登记进后台任务面板：看得到命令、走秒和实时输出，能单独停这一条（对话照常往下走）。
      原来跑着的测试只在对话里有一张一动不动的卡片，面板里找不到。

    超时抛 subprocess.TimeoutExpired（和 run 一样），用户停止抛 _TestsStopped。"""
    import threading
    proc = win_rights.popen(
        argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", env=win_rights.env_for(env, cwd),
    )
    bg_id = _register_test_process(argv, proc, cwd)
    out: list[str] = []
    err: list[str] = []
    readers = [threading.Thread(target=_pump_test_output, args=(pipe, sink, bg_id), daemon=True)
               for pipe, sink in ((proc.stdout, out), (proc.stderr, err))]
    for reader in readers:
        reader.start()
    deadline = time.time() + timeout
    stopped = timed_out = False
    while proc.poll() is None:
        if getattr(state, "stop_flag", False):
            stopped = True
        elif time.time() >= deadline:
            timed_out = True
        else:
            time.sleep(_TEST_STOP_POLL_S)
            continue
        if bg_id is not None:
            _bg.stop(bg_id, wait_timeout=5.0)
        else:
            _kill_proc_tree(proc)
        break
    for reader in readers:
        reader.join(5)        # 杀不干净的孙进程可能还拿着管道：最多等几秒，不为收尾卡住
    if bg_id is not None:
        snap = _bg.get_snapshot(bg_id)
        stopped = stopped or bool(not timed_out and snap and snap.get("stop_requested"))
        _bg.finish_output(bg_id)
    if stopped:
        raise _TestsStopped()
    if timed_out:
        raise subprocess.TimeoutExpired(argv, timeout)
    return subprocess.CompletedProcess(argv, proc.returncode, "".join(out), "".join(err))


def _register_test_process(argv, proc, cwd):
    """登记进后台任务注册表，返回 bg_id；登记不上（应用正在退出等）返回 None，测试照跑。"""
    try:
        sess = _session.current_session()
        project = sess.project
        if project is _session._UNSET:
            project = state.current_project
        # 面板的命令列很窄：解释器的完整路径占满一列，看不出跑的是 pytest
        label = subprocess.list2cmdline([os.path.basename(argv[0]), *argv[1:]])
        return _bg.start(label, proc, cwd=cwd, project=project,
                         spawn_reader=False, external_output=True,
                         **_bg.capture_session_identity(sess))
    except _bg.BackgroundStartError as exc:
        return exc.bg_id      # 登记上了但随即被停（应用正在退出）：照样按它的停止状态收尾
    except Exception as exc:
        logger.debug(f"跑测试没登记进后台任务面板（照常跑）: {exc}")
        return None


def _pump_test_output(pipe, sink, bg_id):
    """读一个管道：完整输出留给摘要，同时一行行喂给后台任务面板。"""
    try:
        for line in pipe:
            sink.append(line)
            if bg_id is not None:
                _bg.append_output(bg_id, line)
    except (OSError, ValueError):
        pass                  # 进程被杀、管道被关
    finally:
        with contextlib.suppress(Exception):
            pipe.close()


def _tests_stopped(checker, argv, cwd, started, t0) -> str:
    """用户停止了测试：如实记下"没跑完"，这次不算通过也不算失败。"""
    why = "用户停止了测试，没有跑完"
    _record_run_evidence(kind="tests", checker=checker, argv=argv, cwd=cwd,
                         started_at=started, t0=t0, exit_code=None, status="cancelled",
                         summary=why, reason="用户停止")
    with contextlib.suppress(Exception):
        _v_mark_tests(_session.get_verification(), None, why)
    # 在面板里停这一条时对话还会往下走：模型看到"没结果"的第一反应是再跑一遍
    return (f"{why}（跑了 {time.time() - t0:.0f} 秒），没有结果。是用户主动停的："
            "别马上重跑同一批测试，先说明情况、问用户下一步。")


@tool(parse_docstring=True)
def run_tests(path: str = "", k: str = "", timeout: int = 300) -> str:
    """跑项目测试，返回通过 / 失败数和失败的位置、摘要。自动认测试工具（pytest、npm / pnpm / yarn test、Maven / Gradle、go test、cargo test、dotnet test）；认不出的项目用 run_command 跑它自己的测试命令。

    Args:
        path: 测试文件或目录（相对项目根），多个用空格隔开；留空跑全部。
        k: 按名字筛用例（pytest -k / jest -t / go test -run 等）。
        timeout: 超时秒数。
    """
    from . import test_runners as _tr
    run_cwd = _shell_cwd()
    reject = _subagent_command_rejection("pytest", run_cwd)
    if reject:
        return reject

    # ── path 安全校验：_resolve_path + commonpath 防逃逸（同 code_map） ──
    # 可以给多个路径（空格隔开）：模型常写 "a.py b.py"，整串当成一个路径交给 pytest 会找不到、
    # 退出码 4，结果卡还会把它记成一次失败。整串本身就是存在的路径（目录名带空格）时不拆。
    paths, root = [], work_root(run_cwd)       # cd 到附加目录里了，就在那边找测试
    if path:
        parts = [path] if os.path.exists(_resolve_path(path)) else path.split()
        found = [confined(part) for part in parts]
        if not all(at for _full, at in found):
            return "失败：路径超出项目范围，不允许（不能用 .. 逃出项目根）"
        if len({at for _full, at in found}) > 1:
            return "失败：这些测试不在同一个文件夹里（项目和附加目录要分开跑），一次只给一边的。"
        paths = [full for full, _at in found]
        if found[0][1] != root:                # 指到另一边：到那边去跑，配置、依赖都是那边的
            root = run_cwd = found[0][1]

    # ── 认测试工具（frozen 下 sys.executable=exe 不能用，pytest 的解释器见 _resolve_python）──
    runner, why = _tr.detect(run_cwd, root, paths, k, python=_resolve_python(root))
    if runner is None:
        _record_run_evidence(kind="tests", checker="tests", argv=None, cwd=run_cwd,
                             started_at=_evidence_now(), t0=time.time(), exit_code=None,
                             status="not_run", summary=why, reason=why)
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, why)
        return f"没有跑测试：{why}。"
    if runner.name != "pytest":
        return _run_other_tests(runner, timeout, filtered=bool(paths or k))
    cmd = runner.argv

    # ── 执行 ──
    # 每条退出路径都要留一条**真实**证据：跑没跑起来、退了什么码、花了多久。
    # 早先这里只有布尔 + 原因，结果卡据此说不出"pytest 根本没装"和"测试跑完挂了"的区别。
    started = _evidence_now()
    t0 = time.time()
    # 测试不该在用户桌面上弹窗口：Qt 起不来时还会弹一个模态错误框，点掉之前测试进程一直卡着
    test_env = {**os.environ}
    test_env.setdefault("QT_QPA_PLATFORM", "offscreen")
    # 后台任务面板里的实时输出：管道下 pytest 默认整块缓冲，跑完前面板里什么都看不到
    test_env.setdefault("PYTHONUNBUFFERED", "1")
    try:
        result = _run_test_process(cmd, cwd=run_cwd, env=test_env, timeout=timeout)
        elapsed = time.time() - t0
    except _TestsStopped:
        return _tests_stopped("pytest", cmd, run_cwd, started, t0)
    except FileNotFoundError:
        _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                             started_at=started, t0=t0, exit_code=None, status="not_run",
                             summary="pytest 未安装或找不到", reason="未找到可执行文件")
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, "pytest 未安装或找不到")
        return "pytest 未安装或找不到，请先运行 `pip install pytest` 安装。"
    except subprocess.TimeoutExpired:
        _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                             started_at=started, t0=t0, exit_code=None, status="timeout",
                             summary=f"测试超时（>{timeout}s）", reason="超时被终止")
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, f"测试超时（>{timeout}s）")
        return f"测试超时（>{timeout}s），可能有用例卡住，请检查或增大 timeout。"
    except Exception as e:
        _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                             started_at=started, t0=t0, exit_code=None, status="error",
                             summary=f"运行 pytest 失败: {e}", reason=str(e))
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, f"运行 pytest 失败: {e}")
        return f"运行 pytest 失败: {e}"

    # ── 解析输出 ──
    stdout = result.stdout or ""
    stderr = result.stderr or ""

    # pytest 没装时 stderr 里会有 "No module named pytest"
    if stderr and "No module named pytest" in stderr:
        # 解释器起来了但模块不在 → 仍然是"没跑起来"，不是"测试失败"。
        # 注意这里有真实退出码，照实记，不抹成 None。
        _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                             started_at=started, t0=t0, exit_code=result.returncode,
                             status="not_run", summary="pytest 未安装", reason="No module named pytest")
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, "pytest 未安装")
        return "pytest 未安装，请先运行 `pip install pytest` 安装。"

    summary = _parse_pytest_output(stdout, elapsed)

    # pytest 的 warning/提示信息单独附加（有的话挺有用）
    warning_lines = []
    for line in (stderr or "").strip().splitlines():
        if "warning" in line.lower() or "Warning" in line:
            warning_lines.append(line)
    if warning_lines and len("\n".join(warning_lines)) < 500:
        summary += "\n\n⚠️ pytest warnings:\n" + "\n".join(warning_lines[:10])

    # ── 输出截断防爆 ──
    if len(summary) > 6000:
        summary = summary[:6000] + "\n... [输出已截断，超过 6000 字]"
    if result.returncode:
        summary += win_rights.denied_note(stdout + stderr, _NEEDS_ADMIN)

    # ── 标记验证状态：测试已执行 ──
    # pytest 退出码 5 = "没收集到任何用例"。它既不是通过也不是失败：一个测试都没跑，
    # 说 "已执行检查通过" 会让用户以为代码被测过了。
    # 退出码 4 = pytest 用法错误（参数 / 路径不对）：同样一个测试都没跑，不能记成"测试失败"。
    _skipped = _tr.nothing_ran("pytest", stdout) if result.returncode == 0 else ""
    if _skipped:
        _status, _reason = "not_run", _skipped
        summary = f"没有测到代码：{_skipped}（退出码 0）。\n\n" + summary
    elif result.returncode == 0:
        _status, _reason = "passed", ""
    elif result.returncode == 5:
        _status, _reason = "not_run", "没有收集到任何测试用例"
    elif result.returncode == 4:
        _status, _reason = "not_run", "pytest 用法错误（参数或路径不对），测试没有跑"
        summary = f"{_reason}（退出码 4）。\n\n" + summary
    else:
        _status, _reason = "failed", ""
    # 不带筛选跑、一个用例都没收集到 = 项目里没有测试。前端脚本的改动这时可以改用
    # 浏览器检查验证（verification._browser_instead_of_tests）；带了 path / k 的不算，
    # 那只说明筛选条件没选中东西。
    _no_tests = result.returncode == 5 and not paths and not k
    _record_run_evidence(kind="tests", checker="pytest", argv=cmd, cwd=run_cwd,
                         started_at=started, t0=t0, exit_code=result.returncode,
                         status=_status, summary=_first_lines(summary), reason=_reason,
                         no_tests=_no_tests)
    with contextlib.suppress(Exception):
        if _status == "not_run":
            _v_mark_tests(_session.get_verification(), None, _reason, no_tests=_no_tests)
        else:
            # root：这次测试**实际**在哪个目录跑（run_cwd 跟随 cd）。按目录记着的义务
            # 只能被覆盖到那个目录的测试了结——别处的一次绿灯不能替它背书。
            _v_mark_tests(_session.get_verification(), result.returncode == 0, root=run_cwd)

    return summary


def _run_other_tests(runner, timeout: int, filtered: bool = False) -> str:
    """跑 pytest 以外的测试工具（npm / maven / gradle / go / cargo / dotnet）。

    结论看退出码：0 = 通过，其余 = 没通过；退出码 0 但输出里明说一个用例都没执行的不算通过
    （test_runners.nothing_ran）。各家的输出格式五花八门，这里不逐家解析失败在哪，
    只把"一共几个、挂了几个"那几行摘到前面，再附上输出末尾——模型自己看得懂。
    filtered：这次带了 path / k，没选中用例不等于项目里没有测试。
    """
    from . import test_runners as _tr
    started = _evidence_now()
    t0 = time.time()
    # CI=true：jest / vitest 等在交互终端里会进 watch 模式一直不退出
    env = {**os.environ, "CI": "true"}
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        result = _run_test_process(runner.argv, cwd=runner.cwd, env=env, timeout=timeout)
    except _TestsStopped:
        return _tests_stopped(runner.name, runner.argv, runner.cwd, started, t0)
    except FileNotFoundError:
        why = f"{runner.name} 找不到可执行文件"
        _record_run_evidence(kind="tests", checker=runner.name, argv=runner.argv, cwd=runner.cwd,
                             started_at=started, t0=t0, exit_code=None, status="not_run",
                             summary=why, reason=why)
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, why)
        return f"没有跑测试：{why}。"
    except subprocess.TimeoutExpired:
        why = f"测试超时（>{timeout}s）"
        _record_run_evidence(kind="tests", checker=runner.name, argv=runner.argv, cwd=runner.cwd,
                             started_at=started, t0=t0, exit_code=None, status="timeout",
                             summary=why, reason="超时被终止")
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, why)
        return f"{why}，可能有用例卡住，请检查或增大 timeout。"
    except Exception as e:
        _record_run_evidence(kind="tests", checker=runner.name, argv=runner.argv, cwd=runner.cwd,
                             started_at=started, t0=t0, exit_code=None, status="error",
                             summary=f"运行 {runner.name} 失败: {e}", reason=str(e))
        with contextlib.suppress(Exception):
            _v_mark_tests(_session.get_verification(), None, f"运行 {runner.name} 失败: {e}")
        return f"运行 {runner.name} 失败: {e}"

    output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    not_run = _tr.nothing_ran(runner.name, output) if result.returncode == 0 else ""
    summary = _tr.summarize(runner.name, output, result.returncode, time.time() - t0, not_run)
    if len(summary) > 6000:
        summary = summary[:6000] + "\n... [输出已截断，超过 6000 字]"
    if result.returncode:
        summary += win_rights.denied_note(output, _NEEDS_ADMIN)
    passed = result.returncode == 0
    no_tests = not_run == _tr.NO_TESTS and not filtered
    _record_run_evidence(kind="tests", checker=runner.name, argv=runner.argv, cwd=runner.cwd,
                         started_at=started, t0=t0, exit_code=result.returncode,
                         status="not_run" if not_run else "passed" if passed else "failed",
                         summary=_first_lines(summary), reason=not_run, no_tests=no_tests)
    with contextlib.suppress(Exception):
        if not_run:
            _v_mark_tests(_session.get_verification(), None, not_run, no_tests=no_tests)
        else:
            _v_mark_tests(_session.get_verification(), passed, root=runner.cwd)
    return summary


def _record_command_test_result(command: str, cwd: str, returncode: int, output: str, t0: float) -> None:
    """run_command 跑的若是一次测试（pytest / npm test / mvn test / go test ……），它的退出码
    同样算测试结果：以前只认 run_tests，模型自己跑 `mvn test` 通过了也不算，
    非 Python 项目的任务因此永远停在"尚未运行测试"。"""
    from . import test_runners as _tr
    hit = _tr.recognize(command, cwd)
    if hit is None:
        return
    name, where = hit
    not_run = _tr.nothing_ran(name, output) if returncode == 0 else ""
    if not_run:
        status, passed, reason = "not_run", None, not_run
    elif name == "pytest" and returncode in (4, 5):
        status, passed = "not_run", None
        reason = "没有收集到任何测试用例" if returncode == 5 else "pytest 用法错误（参数或路径不对），测试没有跑"
    else:
        status, passed, reason = ("passed" if returncode == 0 else "failed"), returncode == 0, ""
    _record_run_evidence(kind="tests", checker=name, argv=None, command=command, cwd=where,
                         started_at=_evidence_now(), t0=t0, exit_code=returncode, status=status,
                         summary=_first_lines(_tr.summarize(name, output, returncode, time.time() - t0, not_run)),
                         reason=reason)
    with contextlib.suppress(Exception):
        if passed is None:
            _v_mark_tests(_session.get_verification(), None, reason)
        else:
            _v_mark_tests(_session.get_verification(), passed, root=where)


# ══════════════════════════════════════
# 自我校验闭环：静态检查（lint/语法），编辑后自动回灌错误给模型自修
# ══════════════════════════════════════


def _bundled_ruff():
    """打包随 app 发的 ruff 可执行文件（onefile 在 _MEIPASS、onedir 在 exe 旁）。
    见 lingxi.spec 的 _ruff_datas。没有返回 None。"""
    name = "ruff.exe" if os.name == "nt" else "ruff"
    bases = [getattr(sys, "_MEIPASS", None)]
    if getattr(sys, "frozen", False):
        bases.append(os.path.dirname(sys.executable))
    for base in bases:
        if base:
            p = os.path.join(base, name)
            if os.path.isfile(p):
                return p
    return None


# 类型检查只保留这些高信号错误码：都是"用错了 API / 参数 / 名字"，几乎不误报。
# 刻意排除 attr-defined / union-attr / var-annotated / index 等——它们在动态代码
# （state 代理、langchain 动态属性等）上会狂误报，否则模型会去追一堆不存在的问题。
_TYPE_ERROR_CODES = ("call-arg", "call-overload", "name-defined",
                     "arg-type", "return-value", "valid-type")


def _run_code_check(full_path: str, *, record: bool = True):
    """对单个文件跑静态检查。返回 (issues, checker, metas)：
    - checker=None → 没有可用检查器（不支持的语言且没配 check_command）
    - issues=""    → 检查通过、无问题
    - issues=非空  → 问题文本（file:line: 说明）
    - metas        → **每个实际跑过的检查器各一条**执行事实（argv/cwd/退出码/耗时/状态）

    Python：ruff（F/E9 正确性+语法）+ mypy 类型检查（高信号错误码，抓臆造 API/参数错），
    两者结果合并。没装 ruff 退化到 py_compile；没装 mypy 则跳过类型检查。
    其它语言走 config 的 check_command。

    metas 是**列表**而不是一条合并记录：Python 文件可能同时跑了 ruff 和 mypy，
    合成一条就说不出"ruff 过了、mypy 超时"这种常见组合，而那恰恰是用户最需要看清的。
    `record=True` 时顺手把它们写进当前会话的验证证据。"""
    from .config import CHECK_COMMAND
    ext = os.path.splitext(full_path)[1].lower()
    cwd = _shell_cwd()
    if work_root(full_path) != work_root(cwd):      # 附加目录里的文件，配置也在那边
        cwd = work_root(full_path)

    def _finish(issues, checker, metas):
        if record:
            for meta in metas:
                _record_run_evidence(kind="check", path=_norm_vpath(full_path), **meta)
        return issues, checker, metas

    # 其它语言：用户自定义命令（shell 执行，{file} 占位；路径加引号，见 _fill_file_placeholder）
    if CHECK_COMMAND:
        command = _fill_file_placeholder(CHECK_COMMAND, full_path)
        if command is None:
            # 当成"没有可用检查器"，不记成检查没通过（那会把完成闸门卡在一个和代码无关的原因上）
            logger.warning(f"文件路径里有 shell 不能安全引用的字符，跳过 check_command: {full_path}")
            return _finish(None, None, [])
        issues, checker, meta = _run_check_subprocess(command, cwd, True, "check_command")
        return _finish(issues, checker, [meta] if meta else [])

    if ext not in (".py", ".pyi"):
        return _finish(None, None, [])

    ruff_issues, ruff_checker, ruff_meta = _run_ruff_check(full_path, cwd)
    type_issues, type_checker, type_meta = _run_type_check(full_path, cwd)

    parts = [p for p in (ruff_issues, type_issues) if p]
    checkers = [c for c in (ruff_checker, type_checker) if c]
    metas = [m for m in (ruff_meta, type_meta) if m]
    return _finish("\n".join(parts), ("+".join(checkers) if checkers else None), metas)


def _run_ruff_check(full_path: str, cwd):
    """ruff（F/E9）单文件检查，返回 (issues, checker)。
    打包后 sys.executable=exe，-m ruff 跑不了，所以 frozen 下只认独立二进制（ruff 自包含 exe）；
    开发期才用 sys.executable -m ruff（不看 PATH 最稳）。都没有 → 内置 compile() 查语法。"""
    import importlib.util
    frozen = getattr(sys, "frozen", False)
    bundled = _bundled_ruff()
    ruff_cmd = None
    if bundled:
        ruff_cmd = [bundled, "check", "--select", "F,E9", full_path]
    elif not frozen and importlib.util.find_spec("ruff") is not None:
        ruff_cmd = [sys.executable, "-m", "ruff", "check", "--select", "F,E9", full_path]
    elif shutil.which("ruff"):
        ruff_cmd = [shutil.which("ruff"), "check", "--select", "F,E9", full_path]
    if ruff_cmd:
        return _run_check_subprocess(ruff_cmd, cwd, False, "ruff")
    # 进程内兜底：没有 argv、没有退出码，状态照实反映检查结论。
    started = _evidence_now()
    t0 = time.time()
    issues = _py_syntax_check(full_path)
    meta = {"checker": "py_compile", "argv": None, "command": "", "cwd": cwd,
            "started_at": started, "duration_ms": int((time.time() - t0) * 1000),
            "exit_code": None, "status": "failed" if issues else "passed",
            "reason": "进程内 compile() 检查，无退出码",
            "summary": _first_lines(issues)}
    return issues, "py_compile", meta


def _run_type_check(full_path: str, cwd):
    """mypy 单文件类型检查，只保留 _TYPE_ERROR_CODES 里的高信号错误码。
    返回 (issues, "mypy")；无命中 → ("", "mypy")；没装 mypy / 开关关 → (None, None) 静默跳过。"""
    from .config import TYPE_CHECK_AFTER_EDIT
    if not TYPE_CHECK_AFTER_EDIT:
        return None, None, None   # 开关关掉 = 用户没打算跑，不留证据
    import importlib.util
    frozen = getattr(sys, "frozen", False)
    base = None
    if not frozen and importlib.util.find_spec("mypy") is not None:
        base = [sys.executable, "-m", "mypy"]
    elif shutil.which("mypy"):
        base = [shutil.which("mypy")]
    if not base:
        # 没装 mypy：跳过类型检查，不影响 ruff 结果。**不留证据**——
        # 留一条 not_run 会让结果卡列出一个用户根本没打算用的检查器。
        return None, None, None
    cmd = base + [
        "--check-untyped-defs", "--ignore-missing-imports", "--follow-imports=silent",
        "--no-error-summary", "--no-color-output", "--show-error-codes",
        "--hide-error-context", "--no-pretty", full_path,
    ]
    started = _evidence_now()
    t0 = time.time()

    def _meta(status, exit_code, reason="", summary=""):
        return {"checker": "mypy", "argv": list(cmd), "command": "", "cwd": cwd,
                "started_at": started, "duration_ms": int((time.time() - t0) * 1000),
                "exit_code": exit_code, "status": status, "reason": reason,
                "summary": summary}

    try:
        r = win_rights.run(cmd, cwd=cwd, env=win_rights.env_for(None, cwd), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=90,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, None, _meta("timeout", None, "类型检查超时（>90s）")
    except Exception as e:
        return None, None, _meta("not_run", None, str(e))
    out = (r.stdout or "") + (r.stderr or "")
    base_name = os.path.basename(full_path)
    kept = []
    for line in out.splitlines():
        if " error:" not in line:
            continue
        if not any(f"[{c}]" in line for c in _TYPE_ERROR_CODES):
            continue
        kept.append(line.replace(full_path, base_name).strip())
    if not kept:
        # **"筛完没剩下东西" 不等于 "检查跑成功了"。**
        # mypy 的退出码：0=干净，1=有错（可能全被我们的高信号筛选滤掉了），
        # ≥2=致命错误（语法错、用法错、崩溃）——那时它根本没完成分析，
        # 报成 passed 会让卡片说"检查通过"，而文件其实连语法都不对。
        if r.returncode >= 2:
            detail = _first_lines(out.strip()) or f"mypy 以退出码 {r.returncode} 中止"
            return None, None, _meta("error", r.returncode,
                                     reason="mypy 未能完成分析", summary=detail)
        # 退出码 0 / 1 且筛选后无高信号问题：按我们的判据算通过。
        # 退出码照实记，不一致时用户能自己看出是被筛掉的低信号错误。
        return "", "mypy", _meta("passed", r.returncode)
    issues = "\n".join(kept[:15])
    return issues, "mypy", _meta("failed", r.returncode, summary=_first_lines(issues))


# cmd.exe 里双引号挡不住的：% 照样展开环境变量，" 会提前结束引号（Windows 文件名本来就不许有 "）
_CMD_UNQUOTABLE = re.compile(r'["%\r\n]')


def _fill_file_placeholder(template: str, path: str):
    """把检查命令里的 {file} 换成**加了引号**的路径；路径里有引号挡不住的字符时返回 None。

    以前直接把路径原样替换进去再交给 shell：文件名带空格就跑错文件，带 & 之类的字符还能
    拼出另一条命令。用户自己在配置里写了 "{file}" / '{file}' 的，先去掉那层引号再统一加。
    """
    if os.name == "nt":
        if _CMD_UNQUOTABLE.search(path or ""):
            return None
        quoted = f'"{path}"'
    else:
        import shlex
        quoted = shlex.quote(path)
    template = re.sub(r"([\"'])\{file\}\1", "{file}", template or "")
    return template.replace("{file}", quoted)


def _run_check_subprocess(cmd, cwd, use_shell, checker):
    """跑一个检查命令，返回 (issues, checker, meta)。退出码 0 = 通过("")；非 0 = 问题文本。

    `meta` 是这次执行的**事实**：argv / cwd / 退出码 / 耗时 / 状态，供结果卡使用。
    起不来（找不到命令、超时）时 `issues` 和 `checker` 都是 None——调用方据此降级，
    而 meta 里 `status` 明确是 not_run / timeout，**退出码留 None，绝不填 0**。
    """
    started = _evidence_now()
    t0 = time.time()

    def _meta(status, exit_code, reason="", summary=""):
        return {"checker": checker, "argv": None if use_shell else list(cmd),
                "command": cmd if use_shell else "", "cwd": cwd, "started_at": started,
                "duration_ms": int((time.time() - t0) * 1000),
                "exit_code": exit_code, "status": status, "reason": reason,
                "summary": summary}

    try:
        r = win_rights.run(
            cmd, cwd=cwd, env=win_rights.env_for(None, cwd), shell=use_shell, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None, None, _meta("timeout", None, "检查超时（>60s）")
    except Exception as e:
        return None, None, _meta("not_run", None, str(e))
    if r.returncode == 0:
        return "", checker, _meta("passed", r.returncode)
    out = ((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip()
    if len(out) > 2000:
        out = out[:2000] + "\n... [检查输出已截断]"
    issues = out or f"{checker} 返回非零退出码（无输出）"
    return issues, checker, _meta("failed", r.returncode, summary=_first_lines(issues))


def _py_syntax_check(full_path):
    """用内置 compile() 在进程内查 Python 语法错（不起子进程，打包后也能用）。
    通过返回 ""；语法错返回 "文件:行: SyntaxError: ..."；读不了文件返回 ""（不打扰）。"""
    try:
        with open(full_path, "r", encoding="utf-8") as f:
            src = f.read()
    except Exception:
        return ""
    try:
        compile(src, full_path, "exec")
        return ""
    except SyntaxError as e:
        return f"{os.path.basename(full_path)}:{e.lineno or '?'}: SyntaxError: {e.msg}"
    except Exception as e:
        return f"{os.path.basename(full_path)}: 语法检查失败: {e}"


def _auto_check_suffix(full_path: str, before: str | None = None) -> str:
    """编辑/写入成功后自动校验，返回追加到工具结果的提示串。
    无问题 / 不支持的语言 / 开关关闭 → 返回 ""（不打扰）。

    before：改之前的文件内容（新建文件为 None）。非 Python 语言没有配 check_command 时，用它比出
    这次编辑**新出现**的语法错误（static_checks.syntax_hints，tree-sitter）——只提示、不记成检查没通过：
    解析器偶尔不认合法的新写法，记成失败会把完成闸门卡死。编译 / 类型检查慢（tsc、cargo、mvn
    动辄十几秒），不在每次编辑后跑，由 check_code 做。"""
    from .config import AUTO_CHECK_AFTER_EDIT
    if not AUTO_CHECK_AFTER_EDIT:
        return ""
    try:
        issues, checker, _ = _run_code_check(full_path)
    except Exception:
        return ""
    if checker:
        _mark_current_check(full_path, not bool(issues), checker)
    elif os.path.splitext(full_path)[1].lower() in {
        ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs",
        ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift",
        ".kt", ".kts", ".vue", ".svelte",
    }:
        _mark_current_check(full_path, None, "")
    if not checker:
        return _syntax_hint_suffix(full_path, before)
    if not issues:
        return ""
    return f"\n\n⚠️ 自动校验（{checker}）发现问题，请修复后再继续：\n{issues}"


def _syntax_hint_suffix(full_path: str, before: str | None) -> str:
    from . import static_checks
    try:
        with open(full_path, "r", encoding="utf-8", errors="replace") as f:
            after = f.read()
    except OSError:
        return ""
    return static_checks.syntax_hints(full_path, before, after) or _server_hint(full_path, before, after)


def _server_hint(full_path: str, before: str | None, after: str) -> str:
    """语言服务器说这次改动新出现的错误（名字写错、参数不对）。和语法提示一样只提示，不记成检查结果。"""
    from . import lsp_client
    try:
        got = lsp_client.fresh_errors(full_path, before, after)
    except Exception as e:
        logger.info(f"问语言服务器有没有错没成: {type(e).__name__}: {e}")
        return ""
    if not got:
        return ""
    server, errors = got
    lines = [f"  第 {line} 行：{message[:300]}" for line, message in errors[:10]]
    if len(errors) > 10:
        lines.append(f"  …另有 {len(errors) - 10} 处")
    return f"\n\n⚠️ 这次改动以后，{server} 新报了 {len(errors)} 处错误（改到一半、别处还没跟上的话是正常的）：\n" + "\n".join(lines)


@tool(parse_docstring=True)
def check_code(path: str) -> str:
    """对一个文件做静态检查（语法 / lint / 类型 / 编译），返回问题列表。改完 TS / Go / Rust / Java / C# 后调一次：编辑后的自动校验只查语法，类型错误、调用签名不对要靠这一步。

    Args:
        path: 要检查的文件（相对项目根）。
    """
    if not path:
        return "请指定要检查的文件 path。"
    resolved, root = confined(path)
    if not root:
        return "失败：路径超出项目范围，不允许（不能用 .. 逃出项目根）"
    if not os.path.exists(resolved):
        return f"文件不存在: {resolved}"
    from .config import CHECK_COMMAND
    if not CHECK_COMMAND and os.path.splitext(resolved)[1].lower() not in (".py", ".pyi"):
        return _check_with_project_tools(resolved)
    issues, checker, _ = _run_code_check(resolved)
    if checker is None:
        ext = os.path.splitext(resolved)[1] or "（无扩展名）"
        _mark_current_check(resolved, None, "")
        return f"没有可用的检查器处理 {ext} 文件。可在 config.json 配 check_command（用 {{file}} 占位）。"
    passed = not issues
    _mark_current_check(resolved, passed, checker)
    if passed:
        return f"✓ {checker} 检查通过，无问题。"
    # 提取问题的文件:行号供自动修复循环使用
    issue_lines = issues.strip().splitlines()
    repair_entries: list[str] = [f"status=failed|checker={checker}"]
    for il in issue_lines[:10]:
        repair_entries.append(f"issue: {il.strip()}")
    parts = [f"{checker} 检查发现问题：\n{issues}"]
    parts.append("\n[REPAIR_INFO]")
    parts.append("\n".join(repair_entries))
    parts.append("[/REPAIR_INFO]")
    return "\n".join(parts)


def _check_with_project_tools(resolved: str) -> str:
    """check_code 的非 Python 分支：项目自己的编译 / 类型检查（static_checks），记进验证证据。
    只有这次改过的文件里的错误算没通过；别的文件里原来就有的错误照实说，但不拦着交差。"""
    from . import static_checks
    root = work_root(resolved)
    try:
        with open(resolved, "r", encoding="utf-8", errors="replace") as f:
            syntax = static_checks.syntax_errors(f.read(), resolved)
    except OSError:
        syntax = []
    syntax_note = ""
    if syntax:
        syntax_note = ("\n语法提示（tree-sitter，可能是解析器不认的写法，仅供参考）：\n"
                       + "\n".join(f"  第 {ln} 行：{msg}" for ln, msg in syntax[:8]))
    checker, reason = static_checks.detect(resolved, root)
    if checker is None:
        _mark_current_check(resolved, None, "")
        return (f"没有可用的检查器（编译 / 类型检查）：{reason}。" + (syntax_note or "")
                + "\n类型错误只能靠测试发现；也可以在 config.json 配 check_command（用 {file} 占位）。")

    changed = []
    try:
        for rel in _session.get_verification().get("code_dirty_files") or []:
            changed.append(rel if os.path.isabs(rel) else os.path.join(_project_cwd(), rel))
    except Exception:
        pass
    started = _evidence_now()
    result = static_checks.run(checker, resolved, changed, root)
    _record_run_evidence(
        kind="check", path=_norm_vpath(resolved), checker=checker.name, argv=list(checker.argv),
        command="", cwd=checker.cwd, started_at=started, duration_ms=result.duration_ms,
        exit_code=result.exit_code, status=result.status,
        reason=result.note if result.status not in ("passed", "failed") else "",
        summary=_first_lines(result.issues or result.note))
    note = f"\n{result.note}" if result.note else ""
    if result.status == "passed":
        _mark_current_check(resolved, True, checker.name)
        return f"✓ {checker.name} 检查通过，这次改过的文件没有错误。{note}{syntax_note}"
    if result.status != "failed":
        _mark_current_check(resolved, None, "")
        return f"{checker.name} 没能完成检查（{result.status}）。{note}{syntax_note}"
    for path in result.error_files:
        _mark_current_check(path, False, checker.name)
    if static_checks.same_file_key(resolved) not in {static_checks.same_file_key(p) for p in result.error_files}:
        _mark_current_check(resolved, True, checker.name)
    repair = [f"status=failed|checker={checker.name}"] + [
        f"issue: {line.strip()}" for line in result.issues.splitlines()[:10]]
    return "\n".join([f"{checker.name} 检查发现问题：\n{result.issues}{note}",
                      "\n[REPAIR_INFO]", "\n".join(repair), "[/REPAIR_INFO]"])
