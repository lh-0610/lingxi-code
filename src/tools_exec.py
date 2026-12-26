"""跑命令：run_command（前台 / 后台、环境变量清理、执行前后的文件变化报告），
以及后台命令的读输出 / 列表 / 停止。

从 tools.py 按领域拆出（2026-12-14）；tools.py 现在只做注册表，并转出这里的名字。
"""
import os
import re
import time
import contextlib
import subprocess
from langchain_core.tools import tool

from .tools_common import _no_ui_refusal
from . import tools_check as _check
from . import config as _cfg
from . import win_rights
from .permission_modes import KIND_ADMIN
from . import state
from . import session as _session
from .paths import logger
from . import background as _bg
from .background import _decode_chunk, _kill_proc_tree
from .tools_common import (  # 共享底座（拆包：路径/项目根/子 Agent 沙箱/验证标记/shell cwd/搜索常量）
    _project_cwd, _subagent_path_rejection, _subagent_command_rejection,
    _shell_cwd, _parse_cd,
)
from .limits import (
    BG_TOOL_OUTPUT_CHARS,
    RUN_COMMAND_MAX_OUTPUT_CHARS,
    RUN_COMMAND_TIMEOUT_S,
)


BLOCKED_COMMANDS = [
    "more", "pause", "edit", "choice", "set /p",
    "cmd /k", "powershell -noexit", "python -i",
    "nslookup", "ftp", "telnet", "ssh", "diskpart",
]


# 判定"这个环境变量名看起来装着密钥"的模式。子串匹配（不是前缀），因为真实世界的名字
# 五花八门：ANTHROPIC_API_KEY / AWS_SECRET_ACCESS_KEY / GH_TOKEN / MYSQL_ROOT_PASSWORD。
_SECRET_ENV_PARTS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL")


def _scrubbed_env():
    """给 run_command 子进程用的环境变量副本：剔掉名字像密钥的那些。

    返回 None 表示"不脱敏、直接继承"（config 关掉了），此时调用方不传 env 参数，
    保持与脱敏前完全一致的行为。

    为什么要做：命令串是模型拼的，`env` / `echo $XXX_TOKEN` 的输出会进工具结果 →
    进上下文 → 落进 chat_memory 的会话 JSON。灵犀自己的密钥读的是 config.json 不走
    环境变量，但用户机器上通常有 ANTHROPIC_API_KEY / GITHUB_TOKEN 之类。
    """
    from . import config as _cfg
    if not getattr(_cfg, "RUN_COMMAND_SCRUB_ENV", True):
        return None
    keep = {k.upper() for k in getattr(_cfg, "RUN_COMMAND_ENV_KEEP", [])}
    env = {}
    dropped = []
    for k, v in os.environ.items():
        ku = k.upper()
        if ku not in keep and any(p in ku for p in _SECRET_ENV_PARTS):
            dropped.append(k)
            continue
        env[k] = v
    if dropped:
        logger.debug(f"run_command 环境脱敏，未传递 {len(dropped)} 个变量: {', '.join(sorted(dropped)[:8])}")
    return env


def _command_env():
    """run_command 子进程的环境：脱敏后的（关了脱敏就是原样继承的）环境变量，
    再让子进程里的 Python 用 UTF-8 读写标准流。

    子进程的 stdout 是管道，Python 默认按系统代码页编码：英文 Windows 是 cp1252，
    `print("你好")` 直接抛 UnicodeEncodeError、脚本中途崩掉（CI 运行机上实测）；
    中文 Windows 是 GBK，打印 emoji 之类同样会崩。而这边解码本来就先试 UTF-8
    （background._decode_chunk），统一成 UTF-8 两头才对得上。用户自己设过就不覆盖。
    """
    env = _scrubbed_env()
    env = dict(os.environ) if env is None else env
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # 子进程 stdout 是管道时 Python 默认块缓冲，dev server 的 "Serving HTTP" 行迟迟不出现，
    # 后台面板识别不到地址（复审 13）。强制行缓冲/无缓冲；用户自己设过就不覆盖。
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


@tool(parse_docstring=True)
def run_command(command: str, timeout: int | None = None, background: bool = False,
                stdin: str = "", interactive: bool = False, admin: bool = False) -> str:
    """执行一条命令，流式显示输出；返回第一行是「退出码: N」，非 0 先查原因再往下走。执行前会弹确认卡。
    看文件、搜内容、找文件用 read_file / search_files，别用命令；删 / 挪 / 复制 / 建目录用对应的文件工具（确认卡上看得到动的是哪个文件，也能撤销）。
    运行环境是 Windows cmd.exe（不是 bash）：设环境变量写 `set "X=1" && 命令`（不加引号，&& 前的空格会算进值里）。默认在项目根执行。
    stdin 是一次性喂入的固定文本，不支持交互式应答：等待输入的命令会拿到 EOF 或卡住，优先改用非交互参数（如 --yes）；非得一问一答的（调试器、安装向导），用 background + interactive 起，再用 send_input 打字。

    Args:
        command: 要执行的命令。跑多行脚本写 "python -"（或 "node -"），代码放进 stdin——别拼 python -c，也别在项目里写临时脚本。
        timeout: 超时秒数，默认 300，最多 600。
        background: True 时转后台运行（dev server、watch 等长服务），立即返回 bg_id，用 read_background_output（等它起好就写 wait_for）/ stop_background_command 管理。不能和 stdin 一起用。
        stdin: 交给命令标准输入的文本。
        interactive: 和 background 一起用：之后要用 send_input 给它打字时写 True。
        admin: 命令平时不带管理员权限跑。确实要管理员的（装软件、改系统设置、写系统目录）才写 True，每次都会问用户，只能在前台跑。
    """
    from .workspace_changes import track_workspace_changes
    from . import hooks as _hooks
    # 执行命令前的钩子：在确认卡之前判断，拦下就不执行（「跳过权限确认」也拦）；放行不等于免确认
    blocked, hook_note = _hooks.before_command(command, stdin=stdin)
    if blocked:
        return blocked
    root = _project_cwd()
    with track_workspace_changes(root) as changed:
        result = _run_command(command, timeout, background, stdin, interactive, admin)
    return result + _report_command_changes(root, changed) + (f"\n\n{hook_note}" if hook_note else "")


# 工具结果里最多列这么多个被命令改动的文件（界面上的卡片另有自己的上限）
_COMMAND_CHANGES_LIST_MAX = 20


def _report_command_changes(root: str, changed: list) -> str:
    """命令运行期间项目里变了的文件：在命令卡上列出来（点开在文件面板里看），并告诉模型。

    用户在确认卡上同意的只是一条命令；命令要是跑了个脚本批量改文件，改了哪些
    确认卡上看不出来——这里补上。返回追加到工具结果末尾的说明（没改动返回空串）。
    """
    if not changed:
        return ""
    rels = []
    for path in changed:
        try:
            rel = os.path.relpath(path, root)
        except ValueError:          # 跨盘符
            rel = path
        rel = (path if rel.startswith("..") else rel).replace("\\", "/")
        if rel not in rels:
            rels.append(rel)
    try:
        ui = None if getattr(_session.current_session(), "is_subagent", False) else getattr(state, "ui_ref", None)
    except Exception:
        ui = None
    if ui is not None:
        try:
            ui.show_message("\n".join(rels), "tool_files")
        except Exception:
            pass
    shown = "、".join(rels[:_COMMAND_CHANGES_LIST_MAX])
    more = f" 等 {len(rels)} 个" if len(rels) > _COMMAND_CHANGES_LIST_MAX else ""
    return (f"\n\n（这条命令运行期间，项目里有 {len(rels)} 个文件变了：{shown}{more}。"
            "如果是脚本改的，用 git_diff 核对一遍实际改动。）")


def _run_command(command: str, timeout: int | None, background: bool, stdin: str = "", interactive: bool = False, admin: bool = False) -> str:
    import threading as _thr_local

    caller_session = _session.current_session()
    effective_timeout = timeout if timeout is not None else RUN_COMMAND_TIMEOUT_S
    if stdin and background:
        return "stdin 不能和 background 一起用：后台命令加 interactive=True 起，再用 send_input 给它输入。"
    if interactive and not background:
        return "interactive 要和 background=True 一起用：起在后台，再用 send_input 一句一句地输入。"

    cmd_lower = command.lower().strip()
    for blocked in BLOCKED_COMMANDS:
        parts = [p.strip() for p in cmd_lower.replace("&&", "|").split("|")]
        for part in parts:
            if part == blocked or part.startswith(blocked + " "):
                    return f"拒绝执行: '{blocked}' 是交互式命令，会导致程序挂起"

    # ── 纯 cd 拦截：只切目录、不弹确认、不起进程 ──
    cd_target = _parse_cd(command)
    if cd_target is not None:
        if os.path.isdir(cd_target):
            reject = _subagent_path_rejection(cd_target, "目录")
            if reject:
                return reject
            state.shell_cwd = cd_target
            return f"已切换工作目录到: {cd_target}"
        return f"目录不存在: {cd_target}"

    # ── 用户确认（同原逻辑）──
    # 子 Agent 不逐条问（派出之前已经问过用户，见 spawn_agents）；其余没有界面的一律拒绝，
    # 除非显式打开了无界面放行（state.headless_auto_approve）
    try:
        is_sub = bool(getattr(_session.current_session(), "is_subagent", False))
    except Exception:
        is_sub = False
    ui = None if is_sub else getattr(state, "ui_ref", None)
    if admin:
        if background:                   # 卡上说的是「只管这一次」：留在后台还能接着往里打字，就不是一次了
            return "没有执行：用管理员权限的命令只能在前台跑一次，不能和 background 一起用。"
        if not win_rights.elevated():
            return "没有执行：灵犀自己就没有管理员权限，给不了。把要跑的命令写给用户，请他以管理员身份打开终端自己跑。"
        if ui is None:                   # 没有人当面同意：子 Agent、放开了确认的无界面运行都不给
            return "没有执行：要管理员权限的命令得用户当面同意，这里没有人能点。" + ("写进报告，交给主 Agent。" if is_sub else "")
        admin = _cfg.COMMANDS_DROP_ADMIN                 # 设置里关了「去掉管理员权限」：本来就带着，照普通命令问
    if ui is None and not is_sub:
        refusal = _no_ui_refusal("执行命令")
        if refusal:
            return refusal
    if ui is not None:
        try:
            # 带 stdin 时确认卡上把要交进去的内容一起列出来：用户同意的是"python -"加这段代码
            allowed, user_feedback = ui.confirm_command(command, **({"stdin": stdin} if stdin else {}), **({"kind": KIND_ADMIN} if admin else {}))
        except Exception as e:
            logger.warning(f"确认对话框异常，默认拒绝执行: {e}")
            return f"用户确认对话框出错，已拒绝执行: {e}"
        if not allowed:
            _msg = "已拒绝：用户不允许执行此命令。"
            if user_feedback:
                _msg += f"\n用户补充说明：{user_feedback}"
            logger.info(f"用户拒绝执行命令: {command}")
            return _msg

    run_cwd = _shell_cwd()
    # 交进去的脚本里引用的路径和命令行里的一样算数（open("C:/...")、subprocess 调别处的程序）
    reject = _subagent_command_rejection(command + ("\n" + stdin if stdin else ""), run_cwd)
    if reject:
        return reject

    if background:
        try:
            _bg.ensure_accepting()
        except RuntimeError as exc:
            return f"启动失败: {exc}"
        identity = _bg.capture_session_identity(caller_session)
        project = caller_session.project
        if project is _session._UNSET:
            project = state.current_project

    # stderr 合并进 stdout 走同一管道，按时间顺序输出（不再分开拼接）
    try:
        proc = (subprocess.Popen if admin else win_rights.popen)(
            command, shell=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if stdin or interactive else subprocess.DEVNULL,
            cwd=run_cwd,
            bufsize=0,
            env=_command_env() if admin else win_rights.env_for(_command_env(), run_cwd, _project_cwd()),
        )
    except Exception as e:
        return f"启动失败: {e}" + ("" if admin else win_rights.denied_note(str(e)))

    # ── 后台模式：归属冻结（创建线程绑定的 Session），注册进统一管理层 ──
    if background:
        try:
            bg_id = _bg.start(command, proc, cwd=run_cwd, project=project, **identity)
        except _bg.BackgroundStartError as exc:
            snap = _bg.get_snapshot(exc.bg_id)
            status = "已确认主进程退出" if snap and snap["running"] is False else "尚未确认退出，可重试停止"
            return f"后台管理启动失败 [{exc.bg_id}]: {exc}；{status}。"
        return (
            f"已后台启动 [{bg_id}]: {command}\n"
            f"（会话 {identity['session_id']}，目录 {run_cwd}）\n"
            f"用 read_background_output('{bg_id}') 看输出，"
            f"stop_background_command('{bg_id}') 停止。"
            + (f"\n用 send_input('{bg_id}', …) 给它输入。" if interactive else "")
        )

    output_chunks: list[str] = []
    chunks_lock = _thr_local.Lock()
    reader_done = _thr_local.Event()
    abandoned = _thr_local.Event()      # 主进程退了、输出管道还被别的进程占着：不等了

    def _reader():
        """子线程：从 proc.stdout 读字节，按 utf-8/gbk 解码，行边界 push 到 UI。

        推到界面之前先过 `secret_mask.mask`：命令输出里 echo 出配置里的 key 时，
        界面这一份不该出现原文。`output_chunks` 仍存**原文**，最终结果在拼接后
        整段打码一次——流式按行/按块切分，密钥恰好横跨两块时逐块打码会漏。"""
        try:
            from .secret_mask import mask as _mask_secrets
        except Exception:               # 打码不可用时退回原文，别让命令输不出来
            _mask_secrets = None

        def _emit(chunk_text):
            shown = _mask_secrets(chunk_text) if _mask_secrets is not None else chunk_text
            with chunks_lock:
                output_chunks.append(chunk_text)
            if ui is not None:
                try:
                    ui.show_message(shown, "tool_result")
                except Exception:
                    pass

        try:
            buf = b""
            while True:
                raw = proc.stdout.read(4096)
                if raw and abandoned.is_set():
                    # 命令早就回完结果了：后面的输出不往界面上推。照样读走扔掉，不关管道——
                    # 关了的话那个后台进程一打印就会出错退出
                    continue
                if not raw:
                    if buf and not abandoned.is_set():
                        _emit(_decode_chunk(buf))
                    break
                buf += raw
                # 按 \n 切分，把已经完整的行 flush 出去，剩余半行留在 buf 等下次
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    _emit(_decode_chunk(line + b"\n"))
        finally:
            reader_done.set()
            with contextlib.suppress(Exception):
                proc.stdout.close()

    rt = _thr_local.Thread(target=_reader, daemon=True)
    rt.start()

    if stdin:
        def _feed():
            # 另起线程写：输出管道已经有人在读，命令边读输入边大量输出也不会互相卡死。
            # 写完就关，命令读到结尾才知道输入结束了（python - 读完整段才开始执行）
            try:
                proc.stdin.write(stdin.encode("utf-8"))
            except OSError:
                pass        # 命令没读完就退了
            finally:
                with contextlib.suppress(OSError):
                    proc.stdin.close()

        _thr_local.Thread(target=_feed, daemon=True).start()

    # 主循环：等进程结束 / 监控 stop_flag / 监控超时
    start = time.time()
    timed_out = False
    interrupted = False
    while True:
        if proc.poll() is not None:
            break
        elapsed = time.time() - start
        if elapsed > effective_timeout:
            timed_out = True
            _kill_proc_tree(proc)
            break
        if getattr(state, "stop_flag", False):
            interrupted = True
            _kill_proc_tree(proc)
            break
        time.sleep(0.05)

    # 让 reader 把剩余 buf flush 完。命令用 start /b 之类起了不在进程树里的后台进程时，那个进程
    # 接着占着输出管道，读不到结尾：等 2 秒就走，别去关管道——Windows 上关一个正被阻塞读的管道
    # 要等那次读结束，以前会一直卡到后台进程退出，超时和停止都管不了。管道由 reader 自己关。
    leftover = ""
    if not reader_done.wait(timeout=2):
        abandoned.set()
        leftover = ("\n（命令起的后台进程还在运行，它之后的输出收不到了，也不归这条命令管。"
                    "要长期跑的服务用 background=True 启动，才能看输出、能停。）")

    # 「超时 / 被中断 / 退出码 / 已产生的输出」是四个**互相独立**的事实，必须各报各的：
    # 早先版本把输出的读取放在超时分支之后，于是超时/中断时模型一个字都拿不到——而跑
    # 测试套件超时时，超时前已经打出来的失败用例恰恰是最有诊断价值的部分（用户在 UI 上
    # 看得见，只有模型瞎，所以很难发现）。
    with chunks_lock:
        output = "".join(output_chunks)
    # 整段结果再过一遍打码：流式推送是逐行/逐块的，key 恰好横跨两块时逐块打码会漏；
    # 而且不经 _execute_tool 直接调 run_command（测试 / 子 Agent 内部）也要挡。
    # 放在截断之前：截断把 key 砍成半截的话，剩下的那半截一样能定位实际密钥。
    try:
        from .secret_mask import mask as _mask_secrets
        output = _mask_secrets(output)
    except Exception as _mask_err:
        logger.warning(f"命令输出打码失败（按原文继续）: {_mask_err}")
    rights = "\n（这条是用管理员权限跑的。）" if admin else win_rights.denied_note(output) if proc.returncode else ""
    if not output:
        output = "(无输出)"
    if len(output) > RUN_COMMAND_MAX_OUTPUT_CHARS:
        output = (
            output[:RUN_COMMAND_MAX_OUTPUT_CHARS]
            + f"\n... [输出过长，已截断；UI 上能看到全量约 {len(output)} 字符]"
        )

    if timed_out:
        if ui is not None:
            try:
                ui.show_message(f"\n⏱️ 超时强杀（{effective_timeout}s）\n", "tool_result")
            except Exception:
                pass
        return (f"命令执行超时（{effective_timeout} 秒），已强杀进程。"
                f"以下是超时前已产生的输出：\n{output}")
    if interrupted:
        if ui is not None:
            try:
                ui.show_message("\n⏹ 用户中断\n", "tool_result")
            except Exception:
                pass
        return f"用户中断执行。以下是中断前已产生的输出：\n{output}"

    # 完成标记一行（让 UI 上能看到"结束了"，不会和上一段输出粘在一起）
    if ui is not None:
        try:
            ui.show_message(f"\n✓ 退出码 {proc.returncode}\n", "tool_result")
        except Exception:
            pass

    # 跑的是测试命令（npm test / mvn test / go test ……）的话，退出码记成测试结果
    with contextlib.suppress(Exception):
        _check._record_command_test_result(command, run_cwd, proc.returncode, output, start)

    return f"退出码: {proc.returncode}\n{output}{leftover}{rights}"


# 模型调用 run_command 时看的是工具说明，不是系统提示词：shell 是哪种、在哪个目录跑，要写在这里
# （DeepSeek Harness 的 bash / pwsh 工具也是这样写在说明里）。不写的话它默认按 bash 来，在 cmd 里
# 不是报错就是没输出；还会每条都先 `cd /d 项目根`。
run_command.description += (
    "\n\n运行环境：" + (
        "Windows 的 **cmd.exe**（不是 bash，也不保证有 grep / tail / sed / cat）。"
        "设环境变量要写 `set \"X=1\" && 命令`——不加引号，&& 前面的空格会算进值里"
        "（`set QT_QPA_PLATFORM=offscreen && …` 得到的是 \"offscreen \"，Qt 起不来还会弹错误框）。"
        if os.name == "nt" else "/bin/sh。")
    + "默认就在项目根目录执行，不用每条都先 cd。"
    "看文件用 read_file、搜内容用 search_files、找文件用 search_files 的 file_pattern，"
    "比用命令查快，结果也不用再过滤。输出第一行是「退出码: N」，不是 0 先查清原因再往下走。"
)


# ══════════════════════════════════════
# 后台命令管理工具（B10a：数据与操作来自 src/background.py 的统一管理层，
# 归属在创建时冻结；这里只做文案格式化，不解析、不维护并行状态）
# ══════════════════════════════════════


BG_WAIT_DEFAULT_S, BG_WAIT_MAX_S, _BG_WAIT_POLL_S = 30, 600, 0.2
_BG_WAIT_QUIET_S = 10            # 命令自己退了、它起的程序还开着输出：这么久没有新输出才不等了


def _wait_for_output(bg_id, owner_id, want: str, seconds) -> tuple:
    """等后台命令的输出里出现 want（不分大小写；还留在缓冲里的旧输出也算）。命令结束、到时间、用户按了停止都不再等。
    返回 (最后看到的快照；找不到这个命令是 None, 给模型的一句话)。"""
    try:
        limit = max(1, min(int(seconds), BG_WAIT_MAX_S))
    except (TypeError, ValueError):
        limit = BG_WAIT_DEFAULT_S
    flat = lambda s: s.replace("\r\n", "\n").casefold()                                                                # noqa: E731
    needle, shown, seen, start = flat(want), want[:80], None, time.monotonic()
    while True:
        snap = _bg.get_snapshot(bg_id, owner_id=owner_id)
        if snap is None:
            return None, ""
        partial = snap["output_partial"] or ""
        mark = (snap["output_total_chars"], len(partial))
        silent, left = snap.get("output_idle_s", 0.0), snap.get("exit_idle_s")      # 多久没写了（这次调用之前的也算）；命令自己退出多久了
        # 「安静」从这两个时刻里晚的那个算：外壳一声不出地忙了十几秒、起了服务就退，服务这时候才刚起来——只看「多久没写」的话当场就回了
        fresh = time.monotonic() - (silent if left is None else min(silent, left))
        if mark != seen:                                 # 有新输出才重新找：缓冲可能有几十万字
            seen = mark
            if needle in flat("".join(snap["output_tail"]) + partial):
                return snap, f"（等到了「{shown}」，等了 {int(time.monotonic() - start)} 秒）"
        # 输出太多、前面的被挤出缓冲了：要找的字可能出过又被挤掉，别劝模型接着等
        lost = "前面的输出已经被挤出缓冲，它可能出过又被挤掉了，看下面留着的部分判断" if snap["output_truncated"] else ""
        if snap["running"] is False:
            if snap["output_complete"]:
                return snap, f"（命令已经结束，输出里没有「{shown}」" + (f"；{lost}" if lost else "") + "）"
            # 命令自己退了，可它起的程序还开着输出（start /b、nohup … & 起的服务就是这样，「服务起好了」那句要过几秒才来）：
            # 还有新输出就接着等；一直没动静的（留下的守护进程只是占着管道）等一阵就回，不等满超时
            if time.monotonic() - fresh >= _BG_WAIT_QUIET_S:
                return snap, (f"（命令自己已经退出，它起的程序还开着输出，可 {_BG_WAIT_QUIET_S} 秒没有新输出了，里面没有「{shown}」"
                              + (f"；{lost}" if lost else "") + "）")
        if getattr(state, "stop_flag", False):
            return snap, "（用户按了停止，没有接着等）"
        if time.monotonic() - start >= limit:
            if snap["running"] is False:             # 命令自己退了：看这段时间它起的程序到底写没写，别把占着管道不出声的说成「还在写」
                still = (f"命令自己已经退出，它起的程序还开着输出，可已经 {int(silent)} 秒没有新输出了" if silent >= limit else "命令自己已经退出，它起的程序还在往这里写")
                # 走到这里，离它退出或者上一次输出还不到 _BG_WAIT_QUIET_S 秒（到了的话上面已经回了）：等不等得到现在说不准，
                # 再调一次的话，一直没动静到那时候就自己回来
                return snap, f"（等了 {limit} 秒，输出里还没有「{shown}」，{still}。" + (lost or f"要接着等就再调一次（一直没动静的话，到 {_BG_WAIT_QUIET_S} 秒就不等了）") + "）"
            return snap, f"（等了 {limit} 秒，输出里还没有「{shown}」，命令还在跑。" + (f"{lost}" if lost else "要接着等就再调一次") + "）"
        time.sleep(_BG_WAIT_POLL_S)


@tool(parse_docstring=True)
def read_background_output(bg_id: str, tail: int = 50, wait_for: str = "", timeout: int = BG_WAIT_DEFAULT_S) -> str:
    """读一个后台命令最近的输出。要等它出某句话（服务起好了、编译完了）就写 wait_for，不用隔一会儿读一次。

    Args:
        bg_id: run_command(background=True) 返回的 bg_id。
        tail: 读最后多少行，≤0 读全部缓冲（仍有字数上限）。
        wait_for: 等输出里出现这段文字再返回（不分大小写；之前出过、还留在缓冲里的也算）；命令结束、过了 timeout 秒也会返回。
        timeout: 写了 wait_for 时最多等多少秒，最多 600。
    """
    owner, waited = _session.current_session().background_owner_id, ""
    if isinstance(wait_for, str) and wait_for.strip():
        snap, waited = _wait_for_output(bg_id, owner, wait_for.strip(), timeout)
    else:
        snap = _bg.get_snapshot(bg_id, owner_id=owner)
    if snap is None:
        return f"未找到后台命令 '{bg_id}'。可用 list_background_commands() 查看所有。"

    head = (f"[{bg_id}] {_background_status(snap)} | {snap['elapsed_s']}s | {snap['command'][:1000]}"
            f" | 会话 {snap['session_id']}\n目录：{(snap['cwd'] or '')[:1000]}\n"
            f"缓冲保留 {len(snap['output_tail'])} 段 / {snap['output_chars']} 字符；"
            f"累计已读 {snap['output_total_lines']} 段 / {snap['output_total_chars']} 字符"
            + (f"\n{waited}" if waited else ""))

    lines = list(snap["output_tail"]) + ([snap["output_partial"]] if snap["output_partial"] else [])
    if tail > 0 and len(lines) > tail:
        lines = lines[-tail:]
        truncated_hint = f"\n... (仅显示最后 {tail} 行/段，缓冲保留 {len(snap['output_tail'])} 段)"
    else:
        truncated_hint = ""
    notes = []
    if snap["output_truncated"]:
        notes.append(f"缓冲已截断，累计丢弃 {snap['output_dropped_chars']} 字符 / "
                     f"{snap['output_dropped_lines']} 个完整段；以下是保留的尾部")
    if snap["read_error"]:
        notes.append(f"输出读取失败：{snap['read_error']}")
    if snap["process_error"]:
        notes.append(f"进程状态核对失败：{snap['process_error']}")
    if snap["stop_error"]:
        notes.append(f"上次停止操作提示：{snap['stop_error']}")
    if snap["tree_error"]:
        notes.append(f"进程树停止提示：{snap['tree_error']}")
    if snap["output_partial"] and snap["running"]:
        notes.append("最后一行没有换行，可能在等输入" + ("（用 send_input 回答）" if snap["accepts_input"] else "（起的时候没留输入口，回答不了）"))
    elif not snap["output_complete"]:
        notes.append("输出仍在读取，当前内容可能尚未齐全")
    note_text = ("\n⚠ " + "；".join(notes)) if notes else ""

    body = "".join(lines)
    # 本次返回的节选与注册表丢弃是两件事；入口自己控制预算，避免发送层砍中段。
    allowance = max(0, BG_TOOL_OUTPUT_CHARS - len(head + truncated_hint + note_text) - 100)
    if len(body) > allowance:
        omitted = len(body) - allowance
        body = body[-allowance:] if allowance else ""
        truncated_hint += f"\n[本次只展示尾部，省略 {omitted} 字符；缓冲保留量见上方说明]"
    return head + note_text + "\n" + body + truncated_hint


_ASKS_PASSWORD = re.compile(r"(?:password|passphrase|passcode|密码|口令|\bPIN\b)[^\n]{0,80}[:：]$", re.I)
INPUT_WAIT_S = 8


@tool(parse_docstring=True)
def send_input(bg_id: str, text: str = "", close: bool = False) -> str:
    """给正在跑的后台命令输入一行，等它回应，返回新的输出。命令要用 run_command(background=True, interactive=True) 起的。密码不要替用户输。

    Args:
        bg_id: 后台命令。
        text: 要输入的内容，会自动加回车；空的就是只按回车。
        close: 写完关上输入（告诉它没有了，相当于 Ctrl+Z / Ctrl+D）。
    """
    owner = _session.current_session().background_owner_id
    snap = _bg.get_snapshot(bg_id, owner_id=owner)
    if snap is None:
        return f"未找到后台命令 '{bg_id}'。可用 list_background_commands() 查看所有。"
    if snap["running"] is False:
        return f"[{bg_id}] 已经退出了（退出码 {snap['exit_code']}），没有写进去。"
    if len(text) > 20_000:
        return "一次输入太长了（最多两万字）。大段内容写成文件，让它去读。"
    asked = ("".join(snap["output_tail"][-3:]) + snap["output_partial"]).rstrip()
    if _ASKS_PASSWORD.search(asked):
        return f"[{bg_id}] 在要密码：「{asked[-80:]}」。密码不能由你来输，请用户在自己的终端里跑这条命令。"
    refusal = _ask_before_input(bg_id, snap, text, close, asked)
    if refusal:
        return refusal
    from .workspace_changes import track_workspace_changes
    root = _project_cwd()
    with track_workspace_changes(root) as changed:
        before = snap["output_total_chars"] + len(snap["output_partial"])
        if why := _bg.write_input(bg_id, text + "\n" if text or not close else "", close=close, owner_id=owner):
            return why
        reply, snap = _wait_reply(bg_id, owner, before)
    state_line = _background_status(snap) if snap else "已经不在了"
    return f"已输入 [{bg_id}]（{state_line}）。新的输出：\n{reply or '（还没有）'}" + _report_command_changes(root, changed)


def _ask_before_input(bg_id, snap, text, close, asked) -> str:
    """同意返回空串，不同意返回给模型的话。子 Agent 不逐条问，和它跑命令一样。"""
    if getattr(_session.current_session(), "is_subagent", False):
        return _subagent_command_rejection(text, snap["cwd"] or _project_cwd()) or ""
    ui = getattr(state, "ui_ref", None)
    if ui is None:
        return _no_ui_refusal("给后台命令输入") or ""
    from .permission_modes import KIND_INPUT
    shown = (f"给后台命令 [{bg_id}] 输入\n\n命令：{snap['command'][:500]}\n\n" + (f"它最后说：\n{asked[-400:]}\n\n" if asked else "")
             + f"输入：\n{text or '（只按回车）' if text or not close else '（不输入，直接关上）'}" + ("\n\n输入完关上它的输入" if close and text else ""))
    try:
        allowed, said = ui.confirm_command(shown, kind=KIND_INPUT)
    except Exception as e:
        logger.warning(f"确认对话框异常，默认拒绝输入: {e}")
        return f"用户确认对话框出错，没有输入: {e}"
    return "" if allowed else "已拒绝：用户不允许输入。" + (f"\n用户补充说明：{said}" if said else "")


def _wait_reply(bg_id, owner, before) -> tuple:
    """等它回应：有了新输出、又安静了半秒就算说完；一直没动静等到时间为止。"""
    end, last, quiet = time.monotonic() + INPUT_WAIT_S, before, time.monotonic()
    while True:
        snap = _bg.get_snapshot(bg_id, owner_id=owner)
        if snap is None:
            return "", None
        total, now = snap["output_total_chars"] + len(snap["output_partial"]), time.monotonic()
        if total != last:
            last, quiet = total, now
        ended = snap["running"] is False and snap["output_complete"]
        if ended or total > before and now - quiet > .5 or now > end or state.stop_flag:
            text = "".join(snap["output_tail"]) + snap["output_partial"]
            fresh = text[-(total - before):] if total > before else ""
            return fresh if len(fresh) <= 8000 else "……（前面的省略了）\n" + fresh[-8000:], snap
        time.sleep(.1)


def _background_status(snap):
    if snap["running"] is None:
        return "状态未知"
    if snap["running"]:
        return "停止中" if snap["stop_in_progress"] else "运行中"
    return f"已退出(码 {snap['exit_code']})"


@tool(parse_docstring=True)
def list_background_commands() -> str:
    """列出本会话的后台命令：bg_id、状态、耗时。"""
    snaps = _bg.list_snapshots(owner_id=_session.current_session().background_owner_id)
    if not snaps:
        return "没有后台命令在运行。"
    rows = []
    for snap in snaps:
        sub = " [子Agent]" if snap["is_subagent"] else ""
        row = (f"  [{snap['bg_id']}] {_background_status(snap)} | {snap['elapsed_s']}s | "
               f"{snap['command'][:300]} | 会话 {snap['session_id']}{sub}")
        if sum(len(item) + 1 for item in rows) + len(row) > BG_TOOL_OUTPUT_CHARS - 100:
            rows.append(f"[本次列表已节选，尚有 {len(snaps) - len(rows)} 项未显示；注册表保留全部运行项]")
            break
        rows.append(row)
    return "后台命令列表:\n" + "\n".join(rows)


@tool(parse_docstring=True)
def stop_background_command(bg_id: str) -> str:
    """停止一个后台命令（连同它起的子进程）。确认退出才算停止；超时或失败会如实说，可以重试。

    Args:
        bg_id: 要停的后台命令。
    """
    result = _bg.stop(bg_id, owner_id=_session.current_session().background_owner_id)
    if not result.get("found"):
        return f"未找到后台命令 '{bg_id}'。"
    if result.get("authorized") is False:
        return f"拒绝停止 [{bg_id}]：它属于其他会话；请切回创建它的会话管理。"
    if result.get("already_exited"):
        how = "此前停止请求后已退出" if result["end_kind"] == _bg.END_STOPPED else "已自行退出"
        return (f"[{bg_id}] 进程{how}（码 {result['exit_code']}，"
                f"运行 {result['elapsed_s']}s），无需停止；记录保留供查看。")
    if result.get("confirmed"):
        notes = [result.get(key) for key in ("stop_error", "tree_error", "read_error") if result.get(key)]
        note = "\n注意：" + "；".join(notes) if notes else ""
        how = "已停止" if result["end_kind"] == _bg.END_STOPPED else "进程已退出"
        return (f"{how} [{bg_id}]: {result['command'][:1000]}（运行 {result['elapsed_s']}s，"
                f"退出码 {result['exit_code']}）；已确认主进程退出，进程树其余成员"
                f"的实际状态未逐一核实。{note}")
    if result.get("in_progress"):
        return f"[{bg_id}] 已有停止操作正在进行，本次等待超时；尚未确认退出，记录保留。"
    err = result.get("stop_error") or result.get("process_error") or ""
    extra = f"停止请求出错：{err[:80]}；" if err else ""
    state_note = "进程状态未知" if result["alive"] is None else "进程仍在运行"
    sent = "终止请求已发出" if result["stop_dispatched"] else "尚未成功发送终止请求"
    return (f"[{bg_id}] {sent}，{result['wait_timeout']}s 内尚未确认退出（{state_note}）；"
            f"{extra}记录已保留，可重试停止或用 read_background_output 查看输出。")


def stop_all_background(wait_timeout: float = 5.0, *, shutdown: bool = False):
    """停止所有后台命令（应用退出时调用）：先全部发停止请求，再统一有界等待。
    等不到的如实记录、记录保留——不把仍存活的进程标成已停止。"""
    snaps = _bg.shutdown(wait_timeout) if shutdown else _bg.stop_all(wait_timeout)
    for snap in snaps:
        if snap["running"] is not False:
            logger.warning(f"退出清理：[{snap['bg_id']}] {snap['command']} "
                           f"未确认退出")
    return snaps
