"""Git 工具：只读（git_diff / git_log / git_show / git_status）+ 写操作（git_stage / git_unstage /
git_commit，执行前强制弹确认卡）。推送、换分支、开 PR 在 tools_git_remote.py。从 tools.py 拆出的兄弟模块。

build_git_write_confirmation 供 streaming 在执行 git 写工具前弹确认卡用（tools.py re-export）。
"""
import os
import subprocess

from langchain_core.tools import tool

from . import win_rights
from .limits import GIT_DIFF_OVERVIEW_MAX_CHARS
from .tools_common import _elsewhere, _path_inside, _project_cwd, _resolve_path, _shown_path, confined, seen_from, work_root
from .verification import covers as _v_covers
from .verification import mark_diff_reviewed as _v_mark_diff_reviewed
from .verification import record_diff_files as _v_record_diff_files
from .verification import record_diff_side as _v_record_diff_side


# 本模块调 git 一律用它开头。git 默认 core.quotepath=true：中文文件名在 ls-files / diff / status 里是
# 带引号的八进制转义串（"\\350\\257\\264..."），拿去 open() 读不到——新建的中文文件 git_diff 一直「读取失败」，
# 任务只能按没验证收尾；给模型看的 status 也是一串转义
_GIT = ("git", "-c", "core.quotepath=false")
# 只看不改的那几条用：不顺手刷新暂存区（.git/index）。刷新要拿 index.lock，会和用户自己正在跑的 git 抢；项目是仓库的子目录时，
# 那还是只读工具在项目外面的一次写。管得住 git status；git diff 发现「时间变了、内容没变」的文件时自己还是会刷新
# （diff.autoRefreshIndex，关掉的话这种文件会被当成有改动，所以不关）
_GIT_LOOK = (*_GIT, "--no-optional-locks")


def _lit(path: str) -> str:
    """交给 git 的路径照字面认：前面加 `:(literal)`。不加的话 `:(top)别处`、`:/别处`、`:(glob)../别处/*` 这类写法是从仓库根
    算的——项目是仓库的子目录时，git_diff(path=":(top)secret") 就把项目外没跟踪的文件整份读出来了（confined 只看它当文件名时
    在不在项目里）。

    **不能图省事给整条命令加 --literal-pathspecs**：git 会把它写成环境变量 GIT_LITERAL_PATHSPECS=1 传给它起的所有程序，
    提交、推送、切分支时跑的钩子里按通配符做的检查（`git diff --cached --name-only -- '*.py'`）一个文件都配不上，
    悄悄就不查了（这样做过一版，第六轮评审查出来的）。"""
    return ":(literal)" + path


_ANY_CASE = os.path.normcase("A") != "A"                 # 这个系统的文件名不分大小写（Windows）


def _plain_words(env=None, drop=(), **more) -> dict:
    """只看不改的 git 命令用的环境：话一律用英文说（LANGUAGE=en）。more 是还要定死的几个，drop 是不许带的几个。

    「不是仓库」「没有这个版本」「还没有提交」是照 git 的英文原话认的；装了中文语言包的 git 说的是中文，认不出来，
    仓库坏了会被说成「找不到这个版本」。LANGUAGE 只管 gettext 挑哪种语言的话，不动字符集（LC_CTYPE），文件名照旧。
    提交、推送、切分支不用它：那几条会跑用户的钩子，环境要和他自己在终端里跑的一样。
    （这台机器的 git 没带中文语言包，中文的那一头没实地试过。）"""
    if env is None:                                      # 名字的大小写照原样：os.environ 里全是大写，git 带起的 sh 脚本里 $http_proxy 就空了
        env = win_rights._as_it_is() if hasattr(win_rights, "_as_it_is") else dict(os.environ)
    more = {"LANGUAGE": "en", **more}
    # 名字不分大小写的系统上，同一个名字换种写法（language、Git_No_Lazy_Fetch）算同一个：先摘掉，再放我们的，不留两份让系统去挑
    ours = {n.upper() if _ANY_CASE else n for n in (*more, *drop)}
    return {**{k: v for k, v in env.items() if (k.upper() if _ANY_CASE else k) not in ours}, **more}


def _look(path: str) -> str:
    """只看不改的那几条用的 _lit。文件名不分大小写的系统上，大小写写得和仓库里记的不一样也认（加 icase）：
    磁盘上是 Src/Main.py、path 写成 src/main.py，照字面一个都配不上，git 回的是空——git_diff 就说「没有改动」，
    模型会当真，按文件记的「看过了」也跟着记错。通配符照样不展开，`:(top)` 这类照样是字面的。
    暂存、取消暂存那几条不用它：改东西的命令，路径要和用户写的一个样。"""
    return (":(literal,icase)" if _ANY_CASE else ":(literal)") + path


def _git_run(cmd, cwd, timeout, *, text=True, input=None) -> subprocess.CompletedProcess:
    """跑一条 git、等它跑完、拿回输出，同 win_rights.git(capture_output=True, timeout=…)。差在超时那一下：到时间把它**连同它起的
    全部**结束掉，再抛 subprocess.TimeoutExpired。只读的那几个工具都走这里。

    subprocess.run 超时只结束 git 自己，接着等输出管道关上。git 照仓库的配置起的程序（过滤器、fsmonitor、textconv）还占着管道
    的话，这一等没有头，工具永远不回；那些程序要是又起了 git（配置写得自己套自己：过滤器里跑 git status，git status 又带起
    过滤器），进程就越起越多、没有人去停——2026-12-27 一个测试脚本就这样把整台电脑拖到了蓝屏。
    git 是挂起着起、放进作业对象以后才放行的（同 _git_capture），它起的每一个都在这个作业里。

    git 自己按时跑完了、它留下的程序还占着管道（后台的守护进程）：不等它，也不动它，读到多少算多少。"""
    import threading
    import time

    from .background import _kill_proc_tree
    from .win_job import Group
    proc, group = Group.start(win_rights.popen, cmd, cwd=cwd, env=win_rights.git_env(_plain_words(), cwd),
                              stdin=subprocess.DEVNULL if input is None else subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    got = {"out": [], "err": []}

    def read(pipe, key):
        try:
            while chunk := pipe.read1(65536):            # read1：有多少拿多少。管道被别的程序占着不关时，已经读到的也在
                got[key].append(chunk)
        except (OSError, ValueError):
            pass

    def feed():
        try:
            proc.stdin.write(input)
            proc.stdin.close()
        except (OSError, ValueError):
            pass

    readers = [threading.Thread(target=read, args=(proc.stdout, "out"), daemon=True), threading.Thread(target=read, args=(proc.stderr, "err"), daemon=True)]
    for t in (*readers, *([threading.Thread(target=feed, daemon=True)] if input is not None else [])):
        t.start()
    code = None
    try:
        code = proc.wait(timeout)
    except subprocess.TimeoutExpired:
        group.end()                                      # 作业里的全部：git、它起的、它起的再起的
        _kill_proc_tree(proc)                            # 没放进作业时（极少）照父子关系再收一遍
    grace = time.monotonic() + 1.0
    for t in readers:
        t.join(max(0.0, grace - time.monotonic()))
    group.close()
    if not any(t.is_alive() for t in readers):           # 还有线程卡在读上时不关：关会等那把读的锁，一起卡住
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass
    if code is None:
        raise subprocess.TimeoutExpired(cmd, timeout)
    out, err = b"".join(got["out"]), b"".join(got["err"])
    if text:                                             # 同 subprocess 的文本模式：按 UTF-8、认不出的换掉、换行统一成 \n
        out, err = (b.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n") for b in (out, err))
    return subprocess.CompletedProcess(cmd, code, out, err)


_NOT_A_PATH = "失败：path 要写一个文件或目录的路径，不认通配符（* ?）和 `:(…)`、`:!…` 这类写法。要看一个目录里的就写那个目录。"


def _has_wildcard(path) -> bool:
    """path 里写了通配符，或者是 git 的 `:(top)…`、`:!排除` 这类写法。交给 git 的路径是照字面认的（见 _lit），照收的话一个都
    配不上、回的是「没有改动」，模型会当真。（Windows 上文件名不会以冒号开头，也不会有 * ?。）"""
    if not isinstance(path, str):
        return False
    rest = path[4:] if path[:4] in ("\\\\?\\", "//?/") else path          # 超长路径的前缀 \\?\ 里那个问号不算
    return "*" in rest or "?" in rest or rest.lstrip().startswith(":")


def _stays_inside(cwd: str):
    """给一个判断：cwd 里的这个相对名字（git 列出来的），实际还在不在 cwd 里。往上走的（../x）不在；项目里的目录联接、符号链接
    可以指到外面，照着名字去读就读到外面了——点名那个路径会被拒绝，可从项目根一扫就顺着走出去了。按目录记着，不每个文件都问系统。"""
    seen = {}

    def inside(rel: str) -> bool:
        if os.path.isabs(rel) or ".." in rel.split("/"):
            return False
        folder = os.path.dirname(rel)
        if folder not in seen:
            seen[folder] = not folder or _path_inside(os.path.join(cwd, folder), cwd)
        full = os.path.join(cwd, rel)
        return seen[folder] and (not os.path.islink(full) or _path_inside(full, cwd))
    return inside


def _mark_reviewed(root):
    """把"已审阅 diff"记进当前会话的验证状态（无会话/无状态时静默跳过）。

    root：这次 diff **实际覆盖**的范围——全工作区就是执行目录，限定了 path 就是那个路径。
    按目录记着的义务只能被覆盖到它的 diff 了结。
    """
    try:
        from . import session as _session
        _v_mark_diff_reviewed(_session.get_verification(), root=root)
    except Exception:
        pass


def _record_diff_files(cwd, rel_paths):
    """整段展示出来的文件按绝对路径记进审阅记录，**不**解除范围级义务（见 record_diff_files）。"""
    try:
        from . import session as _session
        _v_record_diff_files(_session.get_verification(),
                             [os.path.join(cwd, rel) for rel in rel_paths if rel])
    except Exception:
        pass


def _record_diff_sides(cwd, shown_rel, staged, other):
    """整段展示出来的文件记下"这一侧看过了"，返回**只看到一半**的那些（相对项目根）。

    other 是另一侧此刻有改动的文件集合，None = 枚举不出来（按"还有改动"算，不知道就不放行）。
    另一侧确实没改动的、或两侧都已经记过的，才算这个文件看完。
    """
    if not shown_rel:
        return []
    from . import session as _session
    try:
        v = _session.get_verification()
    except Exception:
        return list(shown_rel)
    side = "staged" if staged else "unstaged"
    partial = []
    for rel in shown_rel:
        if not rel:
            continue
        both = _v_record_diff_side(v, os.path.join(cwd, rel), side)
        if not both and (other is None or rel in other):
            partial.append(rel)
    return partial


# 提示里最多点名几个文件，其余只报数量——工具结果要能读，不是要把仓库列一遍。
_UNCOVERED_SAMPLE = 20


# 办公文档（Excel / Word / PPT / PDF）是 zip 或二进制：git 只会说 "Binary files differ"，
# 非 Git 时也只能说「二进制文件」——模型看了等于没看。按 read_file 的读法转成文字再比。
_DOC_EXTS = frozenset({".xlsx", ".xlsm", ".docx", ".pptx", ".pdf"})


def _is_doc(rel: str) -> bool:
    return os.path.splitext(rel or "")[1].lower() in _DOC_EXTS


def _doc_text_diff(rel: str, old, new) -> str:
    """办公文档两个版本（字节，None = 不存在）按文字对比。返回 unified diff 正文（不含 diff --git 头）。"""
    import difflib
    from .doc_writers import render_text
    ext = os.path.splitext(rel)[1].lower()
    a = render_text(old, ext) if old else ""
    b = render_text(new, ext) if new else ""
    body = "".join(difflib.unified_diff(a.splitlines(keepends=True), b.splitlines(keepends=True),
                                        fromfile=f"a/{rel}", tofile=f"b/{rel}"))
    return "（办公文档：按 read_file 的读法转成文字后对比）\n" + (body or "（文字内容没变，改的可能只是格式）\n")


def _git_bytes(cwd: str, spec: str):
    """git show 一个版本的原始字节（如 HEAD:./a.xlsx、:./a.xlsx）；没有这个版本返回 None。"""
    try:
        r = _git_run([*_GIT, "show", spec], cwd, 10, text=False)
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


def _docs_as_text(output: str, cwd: str, staged: bool) -> str:
    """git diff 输出里办公文档那几块的 "Binary files ... differ" 换成文字对比。
    未暂存视图：索引里的版本 → 工作区文件；暂存视图：HEAD → 索引。"""
    if "Binary files" not in output:
        return output
    blocks = output.split("diff --git ")
    for i, block in enumerate(blocks):
        if not i or "Binary files" not in block:
            continue
        head = block.split("\n", 1)[0]
        rel = head.split(" b/", 1)[1].strip() if " b/" in head else ""
        if not _is_doc(rel):
            continue
        if staged:
            old, new = _git_bytes(cwd, f"HEAD:./{rel}"), _git_bytes(cwd, f":./{rel}")
        else:
            old = _git_bytes(cwd, f":./{rel}")
            try:
                with open(os.path.join(cwd, rel), "rb") as f:
                    new = f.read()
            except OSError:
                new = None
        lines = block.split("\n")
        lines = [ln if not ln.startswith("Binary files ") else _doc_text_diff(rel, old, new).rstrip("\n")
                 for ln in lines]
        blocks[i] = "\n".join(lines)
    return "diff --git ".join(blocks)


def _changed_outside_project(resolved: str) -> bool:
    """本轮改过、又在当前项目外的文件（项目外写入要用户在确认卡上批准）。"""
    try:
        from . import session as _session
        v = _session.get_verification()
        outside, located = v.get("outside_files") or [], v.get("dirty_abs") or {}
        if not outside:
            return False
        if _elsewhere(resolved):
            # 指到别的主机上的：只按写法比，不去问系统它实际在哪——那要去连那台主机，而这个路径是模型写的
            plain = os.path.normcase(os.path.abspath(resolved))
            return any(os.path.normcase(os.path.abspath(located.get(f) or f)) == plain for f in outside)
        real = os.path.normcase(os.path.realpath(resolved))
        return any(os.path.normcase(os.path.realpath(located.get(f) or f)) == real for f in outside)
    except Exception:
        return False


def _render_change(rel, abs_path, baseline, room):
    """非 Git 项目里一个改动文件的展示文字 + 是否完整展示了。

    baseline 是 file_history.session_baseline 的结果：有可信的改前状态就给对比，没有就给
    完整的当前内容。放不下（超过 room）就不展示，交给调用方记成"没看全"。"""
    import difflib
    before, known = baseline
    try:
        with open(abs_path, "rb") as stream:
            now = stream.read()
    except FileNotFoundError:
        now = None
    except OSError as error:
        return f"### {rel}\n读取失败（{error}），无法展示。", False
    if _is_doc(rel):
        text = f"### {rel}\n" + _doc_text_diff(rel, before if known else None, now)
        if len(text) > room:
            return (f"### {rel}\n（内容太长，这次没展示。单独看：git_diff(path=\"{rel}\", max_chars=30000)）",
                    False)
        return text, True
    if any(b is not None and b"\0" in b[:8192] for b in (before, now)):
        size = len(now) if now is not None else 0
        return f"### {rel}\n二进制文件（现在 {size} 字节），不展示内容。", True

    def _lines(data):
        return data.decode("utf-8", errors="replace").splitlines(keepends=True) if data else []

    if known:
        title = f"### {rel}（对比本会话里 AI 第一次改它之前的版本）"
        if now is None:
            title += "（文件已删除）"
        body = "".join(difflib.unified_diff(_lines(before), _lines(now),
                                            fromfile=f"a/{rel}", tofile=f"b/{rel}")) or "（和改前完全一样）"
    elif now is None:
        return f"### {rel}\n文件已经不存在了，也没有改前版本可对比。", True
    else:
        title = f"### {rel}（没有改前版本，以下是完整的当前内容）"
        body = now.decode("utf-8", errors="replace")
    text = f"{title}\n{body}"
    if len(text) > room:
        return (f"{title}\n（内容太长，这次没展示。单独看：git_diff(path=\"{rel}\", max_chars=30000)）",
                False)
    return text, True


def _review_without_git(path: str, max_chars: int, reason: str) -> str:
    """当前项目不是 Git 仓库（或没装 git）时的"看改动"：逐个展示本轮改过的文件。

    **全部改动文件都完整展示了才记为已审阅**。原来这里只回一句"不是 git 仓库"、从不记审阅，
    于是非 Git 项目里改完代码这一轮永远收不了 completed，完成闸门还会把模型打回去白跑几轮。
    看不全的照旧不放行，并点名去哪儿单独看。"""
    targets = _changed_this_turn(_resolve_path(path) if path else "")
    if not targets:
        where = f"{path} 在本轮" if path else "本轮"
        return f"{reason}{where}也没有记录到文件改动。"
    text, missing = _compare_with_backups(targets, max_chars, f"{reason}下面逐个列出本轮改过的文件：有改前版本的给出对比，没有的给出完整的当前内容。")
    if not missing:
        for _rel, abs_path in targets:
            _mark_reviewed(abs_path)
    return text


def _changed_this_turn(within: str) -> list:
    """本轮改过的文件 [(名字, 完整路径)]，只要 within（文件或文件夹，空串不限）里的。"""
    from . import session as _session
    v = _session.get_verification()
    located = dict(v.get("dirty_abs") or {})
    targets = [(rel, located.get(rel) or _resolve_path(rel)) for rel in v.get("dirty_files") or []]
    if not within or not targets:
        return targets
    if _elsewhere(within):                               # 指到别的主机上的：只按写法比，不去问系统它实际在哪
        plain = lambda p: os.path.normcase(os.path.abspath(p))                                                           # noqa: E731
        want = plain(within)
        return [(rel, p) for rel, p in targets if plain(p) == want or plain(p).startswith(want.rstrip(os.sep) + os.sep)]
    want = os.path.realpath(within)
    return [(rel, p) for rel, p in targets if os.path.realpath(p) == want or os.path.realpath(p).startswith(want.rstrip(os.sep) + os.sep)]


def _ignored(cwd: str, full_paths) -> set:
    """这些文件里被 .gitignore 忽略的（跟踪着的不算）。git 说不清的当没有。"""
    names = {}
    for full in full_paths:
        try:
            names[os.path.relpath(os.path.realpath(full), os.path.realpath(cwd)).replace(os.sep, "/")] = full
        except ValueError:                               # 不在同一个盘
            continue
    names = {n: f for n, f in names.items() if n != ".." and not n.startswith("../")}
    if not names:
        return set()
    try:
        done = _git_run([*_GIT, "check-ignore", "-z", "--stdin"], cwd, 10, text=False, input="\0".join(names).encode("utf-8"))
    except (OSError, subprocess.SubprocessError):
        return set()
    return {names[n] for n in done.stdout.decode("utf-8", "replace").split("\0") if n in names} if done.returncode == 0 else set()


def _ignored_changes(cwd: str, within: str) -> list:
    """本轮改过、又被 .gitignore 忽略的：git 的 diff 里永远没有它们。"""
    targets = _changed_this_turn(within or cwd)
    hidden = _ignored(cwd, [p for _rel, p in targets]) if targets else set()
    return [(rel, p) for rel, p in targets if p in hidden]


def _compare_with_backups(targets, max_chars: int, head: str) -> tuple:
    """git 管不到的改动，拿写之前的备份逐个对比。返回 (给模型看的话, 没展示全的 [(名字, 完整路径)])。"""
    from . import file_history as _fh
    from . import session as _session
    sid = getattr(_session.current_session(), "current_session_id", "") or ""
    workspace = _fh.session_workspace()
    try:
        budget = max(1000, min(int(max_chars), 60000))
    except (TypeError, ValueError):
        budget = 8000
    parts, missing = [head], []
    for rel, abs_path in targets:
        room = budget - sum(len(p) + 2 for p in parts)
        section, complete = _render_change(rel, abs_path, _fh.session_baseline(sid, workspace, abs_path), room)
        parts.append(section)
        if not complete:
            missing.append((rel, abs_path))
    if missing:
        parts.append("以下文件这次没展示全，这一项先不算看过：" + "、".join(rel for rel, _ in missing))
    return "\n\n".join(parts), missing


def _uncovered_changes(cwd):
    """默认 `git diff` 看不见的那些改动：(已暂存文件, 未跟踪文件, 错误原因)。

    只用于判断"空 diff 能不能代表整个项目干净"。任何一步失败都返回错误原因，
    由调用方保留义务——核对不了就是不知道，不知道不放行。
    """
    def _names(cmd):
        done = _git_run(cmd, cwd, 10)
        if done.returncode != 0:
            raise RuntimeError((done.stderr or "").strip() or f"{' '.join(cmd)} 返回非零")
        return [line for line in (done.stdout or "").splitlines() if line.strip()]

    try:
        staged_files = _names([*_GIT_LOOK, "diff", "--cached", "--name-only", "--relative"])
        # --exclude-standard 尊重 .gitignore：构建产物、缓存不该被当成"未审阅的改动"
        inside = _stays_inside(cwd)
        untracked = [f for f in _names([*_GIT_LOOK, "ls-files", "--others", "--exclude-standard"]) if inside(f)]
    except subprocess.TimeoutExpired:
        return [], [], "核对超时（10s）"
    except Exception as e:
        return [], [], str(e)
    return staged_files, untracked, ""


# git_diff 一次最多把这么多个未跟踪的新文件整份附上，再多的只列名字、不算看过
_NEW_FILES_MAX = 10


def _as_arg(cwd: str, rel: str) -> str:
    """让模型再查一次时 path 该写什么：项目里的写相对路径；附加目录里的写完整路径，不然会查到项目里同名的。"""
    return f"{cwd}/{rel}".replace("\\", "/") if seen_from(cwd) else rel


def _untracked_as_diff(cwd, path, max_chars):
    """范围内（path 为空 = 整个项目）未跟踪的新文件，写成"整文件新增"的 diff。

    返回 (文本, 已整份给出的文件, 范围内全部新文件)。被 .gitignore 忽略的不算。
    """
    listing = _git_text(cwd, ["ls-files", "--others", "--exclude-standard", "--", _look(path or ".")])
    # 往上走出去的名字（../别处/x）、顺着目录联接走到外面的不要：下面要照着名字去读文件，读的得是 cwd 里面的
    inside = _stays_inside(cwd)
    files = [f for f in (listing or "").splitlines() if f.strip() and inside(f)]
    parts, shown = [], []
    for rel in files[:_NEW_FILES_MAX]:
        head = f"diff --git a/{rel} b/{rel}\nnew file (git 还没跟踪)\n--- /dev/null\n+++ b/{rel}"
        if _is_doc(rel):
            try:
                with open(os.path.join(cwd, rel), "rb") as f:
                    content = _doc_text_diff(rel, None, f.read())
            except OSError as e:
                parts.append(f"{head}\n（读取失败：{e}）")
                continue
            if len(content) > max_chars:
                parts.append(f"{head}\n（文件超过 {max_chars} 字，这次没展示。"
                             f"单独看：git_diff(path=\"{_as_arg(cwd, rel)}\", max_chars=30000)）")
                continue
            parts.append(f"diff --git a/{rel} b/{rel}\nnew file (git 还没跟踪)\n" + content.rstrip("\n"))
            shown.append(rel)
            continue
        try:
            content = _read_text(cwd, rel, max_chars + 1)
        except OSError as e:
            parts.append(f"{head}\n（读取失败：{e}）")
            continue
        if len(content) > max_chars:
            # 读不全就不算"整份给出了"：这份记录后面要用来判目录是不是看全了，
            # 半截内容混进去等于把没看过的改动记成看过。
            parts.append(f"{head}\n（文件超过 {max_chars} 字，这次没展示。"
                         f"单独看：git_diff(path=\"{_as_arg(cwd, rel)}\", max_chars=30000)）")
            continue
        if "\x00" in content:
            parts.append(f"{head}\n（二进制文件，不显示内容）")
        else:
            parts.append(head + "".join(f"\n+{ln}" for ln in content.splitlines()))
        shown.append(rel)
    if len(files) > _NEW_FILES_MAX:
        rest = files[_NEW_FILES_MAX:]
        parts.append(f"（还有 {len(rest)} 个未跟踪的新文件没附上：{', '.join(rest[:_UNCOVERED_SAMPLE])}"
                     " —— 用 git_diff(path=...) 逐个看）")
    return ("\n".join(parts) + "\n") if parts else "", shown, files


def _describe_uncovered(staged_files, untracked, empty: bool, path: str = ""):
    """告诉模型：默认 diff 还有没看到的东西，以及去哪儿看。

    措辞按 diff 空不空分开——上面明明列着未暂存的改动还说"没有未暂存的改动"是自相矛盾
    （与核对失败那条提前返回同一个坑）。path 非空时说的是**那个范围**，不是整个工作区，
    补看的命令也带上同一个 path。
    """
    head = (("这个范围" if path else "工作区") + "没有**未暂存**的改动，但默认 diff 看不到下面这些，"
            if empty else "上面的改动之外，默认 diff 还看不到下面这些，")
    parts = [head + ("因此还不能认为这个范围已经审阅过：" if path
                     else "因此还不能认为整个项目已经审阅过：")]
    staged_how = f'git_diff(path="{path}", staged=True)' if path else "git_diff(staged=True)"
    for label, files, how in (
        ("已暂存的修改", staged_files, f"用 {staged_how} 查看"),
        ("未跟踪的新文件", untracked, "用 git_diff(path=...) 逐个查看"),
    ):
        if not files:
            continue
        shown = ", ".join(files[:_UNCOVERED_SAMPLE])
        more = f" 等 {len(files)} 个" if len(files) > _UNCOVERED_SAMPLE else ""
        parts.append(f"- {label}（{len(files)} 个）：{shown}{more} —— {how}")
    return "\n".join(parts)


def _describe_half_shown(partial, staged: bool, path: str) -> str:
    """点名只看到一半的文件，并说清另一半用哪条命令看。"""
    if path:
        how = f'git_diff(path="{path}"' + ("" if staged else ", staged=True") + ")"
    else:
        how = "git_diff()" if staged else "git_diff(staged=True)"
    names = ", ".join(partial[:_UNCOVERED_SAMPLE])
    more = f" 等 {len(partial)} 个" if len(partial) > _UNCOVERED_SAMPLE else ""
    return ("下面这些文件**另一侧的改动还没看过**，这次只展示了一半，不算审阅过：\n"
            f"- {names}{more} —— 用 {how} 看另一半")


def _diff_char_limit(path: str, max_chars) -> tuple[int, bool]:
    """(这次最多交回多少字, 是不是只看单个文件)。

    整个项目 / 一个目录的 diff 封顶 GIT_DIFF_OVERVIEW_MAX_CHARS，max_chars 传得再大也不超过；
    指到单个文件的按 max_chars 给——大改动只能这样看全，非 Git 项目的审阅义务也靠它了结。"""
    try:
        limit = max(1000, int(max_chars))
    except (TypeError, ValueError):
        limit = GIT_DIFF_OVERVIEW_MAX_CHARS
    full = _resolve_path(path) if path else ""
    single = bool(path) and (_elsewhere(full) or not os.path.isdir(full))          # 指到别的主机上的不去碰，反正看不了
    return (limit if single else min(limit, GIT_DIFF_OVERVIEW_MAX_CHARS)), single


def _section_path(section: str) -> str:
    """一个文件的 diff 段 → 它改的是哪个文件（相对仓库根）。认不出返回空串。

    认不出就不记：`core.quotepath` 会把非 ASCII 路径写成八进制转义的引号串，
    照着它拼出来的路径指向一个不存在的文件，记进去只会污染审阅记录。
    """
    first = section.split("\n", 1)[0]
    if " b/" not in first:
        return ""
    name = first.rsplit(" b/", 1)[-1].strip()
    return "" if name.startswith('"') else name


def _diff_file_summary(section: str) -> str:
    """一个文件的 diff 段 → `路径（+增 −删）`。"""
    first = section.split("\n", 1)[0]
    name = _section_path(section) or first.strip()
    body = [ln for ln in section.splitlines()[1:] if not ln.startswith(("+++", "---"))]
    added = sum(1 for ln in body if ln.startswith("+"))
    removed = sum(1 for ln in body if ln.startswith("-"))
    return f"{name}（+{added} −{removed}）"


def _clip_diff(output: str, limit: int, single: bool) -> tuple[str, list[str]]:
    """diff 超过 limit 时截短，并交回**整段展示出来了**的那些文件的相对路径。

    第二项是给审阅记录用的：只有整段留在输出里的文件才算看过。单文件截断、
    以及"第一个文件就超长、只展示了它的开头"都一个都不算——半截内容不是审阅。
    """
    import re as _re
    sections = [s for s in _re.split(r"(?m)^(?=diff --git )", output) if s]
    if len(output) <= limit:
        return output, [_section_path(s) for s in sections]
    if single:
        return (output[:limit]
                + f"\n\n... [输出已截断（共 {len(output)} 字符），要看后面的部分把 max_chars 调大]"), []
    kept, size, left = [], 0, []
    for section in sections:
        if not left and size + len(section) <= limit:
            kept.append(section)
            size += len(section)
        else:
            left.append(section)
    if kept:
        shown = "".join(kept).rstrip("\n")
        head = f"改动共 {len(output)} 字符，这次只完整展示了前 {len(kept)} 个文件"
    else:
        shown = left[0][:limit]
        head = f"改动共 {len(output)} 字符，第一个文件就超出了长度，只展示了它的开头"
    names = "、".join(_diff_file_summary(s) for s in left[:_UNCOVERED_SAMPLE])
    more = f" 等 {len(left)} 个" if len(left) > _UNCOVERED_SAMPLE else ""
    text = (f"{shown}\n\n... [{head}。没展示全的：{names}{more}。"
            "要看哪个就 git_diff(path=\"那个文件\")，单个文件不受这个长度限制]")
    return text, [_section_path(s) for s in kept]


def _changed_in_dir(cwd: str, rel_scope: str) -> list[str] | None:
    """这个目录范围内此刻有改动的文件（相对项目根）。枚举不出来返回 None。

    未暂存 + 已暂存 + 未跟踪**全都算**，调用方看的是不是暂存区都一样：判"目录看全了没有"
    时，只数暂存区就会把没暂存的改动当成不存在，逐个看完暂存文件即可替整个目录背书。
    """
    scope = ["--", _look(rel_scope)] if rel_scope else []
    files, inside = [], _stays_inside(cwd)
    for args in (["diff", "--name-only", "--relative", *scope],
                 ["diff", "--cached", "--name-only", "--relative", *scope],
                 ["ls-files", "--others", "--exclude-standard", "--", _look(rel_scope or ".")]):
        out = _git_text(cwd, args)
        if out is None:
            return None
        files += [ln for ln in out.splitlines() if ln.strip() and (args[0] != "ls-files" or inside(ln))]
    return files


def _unstaged_leftovers(cwd: str, path: str) -> bool:
    """暂存区之外还有没有改动（未暂存 + 未跟踪）。枚举不出来按"有"算——不知道就不放行。"""
    scope = ["--", _look(path)] if path else []
    for args in (["diff", "--name-only", "--relative", *scope],
                 ["ls-files", "--others", "--exclude-standard", "--", _look(path or ".")]):
        out = _git_text(cwd, args)
        if out is None or out.strip():
            return True
    return False


def _other_side_changes(cwd: str, path: str, staged: bool) -> set[str] | None:
    """这次**没**展示的那一侧有哪些改动文件（相对项目根）。枚举不出来返回 None。

    暂存视图看不见未暂存的改动，未暂存视图看不见已暂存的改动。未跟踪的新文件只有一侧
    （整份附上就是全部），不在这里数。
    """
    args = ["diff", "--name-only", "--relative"]
    if not staged:
        args.append("--cached")
    if path:
        args.extend(["--", _look(path)])
    out = _git_text(cwd, args)
    if out is None:
        return None
    return {ln for ln in out.splitlines() if ln.strip()}


def _mark_range_if_fully_reviewed(cwd: str, path: str) -> None:
    """范围内的改动是不是已经被逐个完整看过了？是就把这个范围记成已审阅。

    盲区义务按**目录**记着，而目录级 diff 有 8000 字硬上限、max_chars 抬不动：改动一多
    就必然截断，逐个文件看又只记到文件路径，`covers(文件, 目录)` 永远 False——两头都够不着，
    义务无解。这里反过来用累计的按文件记录判目录：范围内**每一个**改动文件都被某条记录
    覆盖才记目录。`covers` 同时守住 Git 工作区边界，嵌套仓库 / 隔离区的改动不会被主项目
    这边的审阅顺带清掉。枚举失败、或有任何一个文件没被覆盖，都不记。
    """
    from . import session as _session
    try:
        v = _session.get_verification()
        roots = v.get("diff_roots") or []
        if not roots:
            return
        candidates = [cwd]
        if path:
            resolved = _resolve_path(path)
            if os.path.isdir(resolved) and os.path.realpath(resolved) != os.path.realpath(cwd):
                candidates.insert(0, resolved)
        cache = {}
        for directory in candidates:
            scope = os.path.relpath(directory, cwd).replace(os.sep, "/") if directory != cwd else ""
            files = _changed_in_dir(cwd, scope)
            if files is None:
                continue
            targets = [os.path.join(cwd, rel) for rel in files] + [p for _rel, p in _ignored_changes(cwd, directory)]
            if not all(any(_v_covers(r, t, cache=cache) for r in roots) for t in targets):
                continue
            # 目录本身也得和这些文件在同一个工作区里，否则"覆盖"是假的
            if all(_v_covers(directory, t, cache=cache) for t in targets):
                _mark_reviewed(directory)
    except Exception:
        pass


@tool(parse_docstring=True)
def git_diff(path: str = "", staged: bool = False, max_chars: int = 8000) -> str:
    """看改动（默认是未暂存的工作区改动）。不指到单个文件时最多返回 8000 字，放不下的文件只列名字和改动量；要看全某个文件就把 path 指到它。

    Args:
        path: 限定文件或目录，留空看全部。
        staged: True 时看已暂存的改动。
        max_chars: 最多返回多少字。
    """
    if _has_wildcard(path):
        return _NOT_A_PATH
    path = _shown_path(path)
    _full, root = confined(path)
    text = _git_diff(path, staged, max_chars)
    return (seen_from(root) if root else "") + text + ("" if path else _changes_in_extra_folders())


def _changes_in_extra_folders() -> str:
    """不带 path 只看项目自己。附加目录里也有没提交的改动时说一声去哪儿看，不然「工作区干净」会被当成都看过了。"""
    from . import session as _session
    found = []
    for root in _session.extra_roots():
        files = _changed_in_dir(root, "") if _is_inside_git_repo(root) else [
            f for f in (_session.get_verification().get("dirty_files") or []) if work_root(_resolve_path(f)) == root]
        if files:
            found.append(f'- `{root}`（{len(files)} 个文件）：用 git_diff(path="{root.replace(chr(92), "/")}") 看')
    return "\n\n附加目录里也有改动，不在上面：\n" + "\n".join(found) if found else ""


def _git_diff(path: str, staged: bool, max_chars: int) -> str:
    try:
        import shutil as _shutil
        max_chars, single = _diff_char_limit(path, max_chars)
        if not _shutil.which("git"):
            return _review_without_git(path, max_chars, "没有找到 git，")

        resolved, cwd = confined(path)
        # --relative：路径相对**项目根**而不是仓库根。项目根是仓库子目录时（monorepo 里
        # 只打开 backend/），默认输出给的是 backend/src/a.py，按项目根拼就成了
        # backend/backend/src/a.py——审阅记录指向不存在的路径，按文件记和目录反判全失效。
        # 顺带把范围也收到项目内，与 _untracked_as_diff（ls-files 本来就相对 cwd）一致。
        cmd = [*_GIT_LOOK, "diff", "--relative"]

        if staged:
            cmd.append("--staged")

        if path:
            if not cwd:
                if _changed_outside_project(resolved):
                    # 本轮改过的项目外文件（用户批准过的）：git 管不到，按写前备份对比展示
                    return _review_without_git(path, max_chars, "这个文件在当前项目外（git 管不到），")
                return "失败：路径超出项目范围，不允许（不能用 .. 逃出项目根）"
            if seen_from(cwd):
                path = os.path.realpath(resolved)     # 相对路径是从项目根算的，到附加目录里跑要给完整的
            cmd.extend(["--", _look(path)])

        result = _git_run(cmd, cwd, 10)

        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            if "not a git repository" in stderr.lower():
                return _review_without_git(path, max_chars, "当前项目不是 git 仓库，")
            return f"git diff 执行出错: {stderr or '未知错误'}"

        tracked = _docs_as_text(result.stdout or "", cwd, staged)
        # 未跟踪的新文件 `git diff` 一个字都看不见：把范围内的新文件按"整文件新增"附在后面。
        # 以前只能靠 git_status 看见文件名，带 path 查一个新文件还会回"工作区干净"——
        # 新建了文件的任务按文件逐个审阅时，这份义务永远解不开（C1 为此调了 16 次 git_diff）。
        new_text, new_shown, new_all = ("", [], []) if staged else _untracked_as_diff(cwd, path, max_chars)
        output = tracked + (("\n" if tracked and not tracked.endswith("\n") else "") + new_text if new_text else "")
        empty = not output.strip()

        # 标记 diff 已审查（验证状态）。判据是"这次有没有把该看的范围**完整**展示"，
        # 与 _review_without_git 同一原则：看不全就不放行，并点名去哪儿单独看。
        #   - 被长度截断（truncated）：整个范围不算看过，但**整段展示出来的那几个文件按文件记**
        #     （record_diff_files，不动 diff_reviewed）。早先在截断之前就按整个范围记，
        #     被截掉的文件也被当成审阅过；后来改成一律不记，又让模型把已经看全的文件再看一遍。
        #   - 带 path 限定且为空：只看了一个没改动的文件，说明不了别处 → 不记。
        #   - staged=True 且为空：暂存区空不代表工作区干净 → 不记。非空但范围内还有未暂存 /
        #     未跟踪改动的，整个范围也不记（只按文件记）——暂存区的 diff 看不见它们。
        #   - 部分暂存的文件（两侧各有改动）：任一视图都只展示一半，按"文件 + 侧"记，
        #     两侧都看过才算这个文件看完（见 _record_diff_sides）。
        #   - 带 path 的未暂存视图：范围里的暂存改动一个字都看不见，**再核对一次**，有完全
        #     没出现的就不按整个范围记（与默认视图的 _uncovered_changes 对称）。
        #   - 全工作区且非 staged：默认 diff 看不见已暂存改动和未跟踪新文件，**再核对一次**，
        #     还有没覆盖到的就不记（见 _uncovered_changes）。
        #   - 范围内改动都完整展示了（含"全工作区确实干净"）→ 按整个范围记。
        #   - 范围没看全，但范围里的改动已经被逐个看全了 → 也按范围记（盲区目录义务靠它了结，
        #     见 _mark_range_if_fully_reviewed）。
        # 执行失败（git 缺失 / 非仓库 / 非零退出 / 超时 / 异常）一律走不到这里，不放行。
        #   - 本轮改过、又被 .gitignore 忽略的：git 一个字都不会给，按写之前的备份对比，附在后面；
        #     没展示全的、看暂存区时（那里不可能有它们），整个范围都不算看过。
        uncovered_note = ""
        covered = _resolve_path(path) if path else cwd
        hidden, hidden_text = _ignored_changes(cwd, covered), ""
        unseen = list(hidden)
        if hidden and not staged:
            room = max_chars - min(len(output), max_chars)
            hidden_text, unseen = _compare_with_backups(hidden, room, "下面这些被 .gitignore 忽略，git 看不到它们的改动，拿写之前的备份对比：")
            for rel, abs_path in hidden:
                if (rel, abs_path) not in unseen:
                    _mark_reviewed(abs_path) if path and not output.strip() else _record_diff_files(cwd, [os.path.relpath(abs_path, cwd)])
        new_left_out = [f for f in new_all if f not in new_shown]
        clipped, shown_rel = _clip_diff(output, max_chars, single)
        # 新文件那几段可能只是"读取失败 / 太长没展示"的占位说明，段在输出里不等于内容看全了
        shown_rel = [rel for rel in shown_rel if rel not in new_left_out]
        truncated = len(output) > max_chars
        if not path and not staged:
            # 默认 `git diff` **只看已跟踪文件的未暂存改动**——已 `git add` 的修改和
            # 未跟踪的新文件它一个都看不见。所以"输出为空"不等于"整个项目干净"：
            # 实测过 app.py 改完 add 了、以及新增一个未跟踪的 new_module.py，
            # 两种情况下这条命令都回"工作区干净"，义务被清空、任务按 completed 收尾，
            # 而那些改动从头到尾没在任何 diff 里露过面。
            # 所以解除**全局**义务之前，再核对暂存区与未跟踪文件；有没覆盖到的就不解除。
            staged_files, untracked, probe_error = _uncovered_changes(cwd)
            if probe_error:
                # 核对失败 = 不知道干不干净。不知道就不放行（与追踪枚举失败同一取舍）。
                # 改动非空时也会走到这儿，所以一样要截断（否则 8000 字上限被这条返回绕开），
                # 措辞按 diff 空不空分开：上面列着改动还说"没有未暂存的改动"是自相矛盾。
                head = ("工作区没有未暂存的改动，但无法核对暂存区和未跟踪文件" if empty
                        else "上面的改动之外，无法核对暂存区和未跟踪文件")
                return ((clipped + "\n\n" if not empty else "")
                        + head + f"（{probe_error}），因此不能确认整个项目干净。"
                        "请用 git_status 手动确认后再判断是否完成。")
            # 上面已经整份给出的新文件算看过了；没给出的（太多被截掉的）照旧算没覆盖
            untracked = [f for f in untracked if f not in new_shown]
            if staged_files or untracked:
                uncovered_note = _describe_uncovered(staged_files, untracked, empty)
            all_shown = not truncated and not staged_files and not untracked
            other = set(staged_files)   # 暂存区上面已经枚举过了，不必再跑一次 git
        else:
            # 限定 path / staged：范围内有内容、且没被截断、新文件也都附上了，才算看全。
            all_shown = not empty and not truncated and not new_left_out
            other = _other_side_changes(cwd, path, staged)
            if staged:
                if all_shown:
                    # 暂存区的 diff 看不见未暂存的改动和未跟踪的新文件。只看暂存区就把整个范围
                    # 记成已审阅，等于替那些没看过的改动背书——与默认 diff 看不见暂存区是对称的坑。
                    all_shown = not _unstaged_leftovers(cwd, path)
            else:
                # 对称的另一半：带路径的未暂存视图看不见范围里的暂存改动。`git_diff(path=".")`
                # 原来绕过了只有默认视图才有的核对，把只有暂存改动、这次一个字都没出现的文件
                # 连同整个范围一起记成已审阅，目录反判再顺带把项目根也记上。
                # 只列**完全没出现**的那些：部分暂存、已展示了一半的由 _record_diff_sides 管。
                left_out = sorted(other - set(shown_rel)) if other is not None else []
                if left_out or other is None:
                    all_shown = False
                if left_out:
                    uncovered_note = _describe_uncovered(left_out, [], empty, path)
        # 部分暂存的文件：两侧各有改动，这次只展示了一半。按整个文件记的话，下面的目录反判
        # 会认为改动全覆盖了，把没露过面的那一半连同整个项目根一起放行。所以先按"文件 + 侧"
        # 记，两侧齐了才算这个文件看完（只有一侧有改动的照旧看一次就算数）。
        half_shown = _record_diff_sides(cwd, shown_rel, staged, other)
        if half_shown or unseen:
            all_shown = False
        if all_shown:
            _mark_reviewed(covered)
        else:
            _record_diff_files(cwd, [rel for rel in shown_rel if rel not in half_shown])
        # 全工作区已经整体记过了就不用再核（候选只有它自己）；其余情形核一次目录是否已逐个看全
        if not empty and not (all_shown and not path):
            _mark_range_if_fully_reviewed(cwd, path)

        if empty:
            if staged:
                return "暂存区没有改动。"
            if uncovered_note or hidden_text:
                return "\n\n".join(t for t in (uncovered_note, hidden_text) if t)
            return "工作区干净，没有未提交改动。"
        # 先截 diff 再附"还有没覆盖到的改动"：这句是完成闸门要模型看到的，不能被截掉
        output = clipped
        if uncovered_note:
            output = output.rstrip("\n") + "\n\n" + uncovered_note
        if half_shown and (path or staged):
            # 默认全局视图的 uncovered_note 已经点名了这些文件、也说了去哪儿看，不再重复一遍
            output = output.rstrip("\n") + "\n\n" + _describe_half_shown(half_shown, staged, path)
        return output.rstrip("\n") + "\n\n" + hidden_text if hidden_text else output

    except FileNotFoundError:
        return "git 未安装或不在 PATH 中，无法查看 diff。"
    except subprocess.TimeoutExpired:
        return "git diff 执行超时（10s），仓库可能过大。"
    except Exception as e:
        return f"git diff 执行异常: {e}"


@tool(parse_docstring=True)
def git_log(path: str = "", limit: int = 15) -> str:
    """看最近的提交历史（短 hash、日期、提交信息、改动的文件）。

    Args:
        path: 限定文件或目录。
        limit: 条数。
    """
    try:
        import shutil as _shutil
        if not _shutil.which("git"):
            return "git 未安装或不在 PATH 中，无法查看 log。"
        if _has_wildcard(path):
            return _NOT_A_PATH

        path = _shown_path(path)
        resolved, cwd = confined(path)
        if not cwd:
            return "失败：路径超出项目范围，不允许（不能用 .. 逃出项目根）"
        cmd = [
            *_GIT_LOOK, "log",
            "-n", str(limit),
            "--date=short",
            "--pretty=format:%h %ad %s",
            "--stat", "--relative",              # 项目是仓库的子目录时，只列这个目录里改了哪些文件，名字从项目根写
        ]

        if path:
            cmd.extend(["--", _look(os.path.realpath(resolved) if seen_from(cwd) else path)])

        result = _git_run(cmd, cwd, 10)

        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            if "not a git repository" in stderr.lower():
                return "当前项目不是 git 仓库。"
            if "does not have any commits" in stderr:
                return "仓库还没有任何提交记录。"
            return f"git log 执行出错: {stderr or '未知错误'}"

        output = result.stdout or ""
        if not output.strip():
            return "没有提交历史（仓库可能为空或 path 下无提交记录）。"

        if len(output) > 8000:
            output = output[:8000] + "\n\n... [输出已截断，可减小 limit 或用 path 限定查看]"
        if not path and (_git_text(cwd, ["rev-parse", "--show-prefix"]) or "").strip():
            # 项目只是仓库里的一个子目录：只有标题、下面没列文件的提交不是空提交，它动的是仓库别处
            output = output.rstrip("\n") + "\n\n（改动的文件只列这个项目目录里的；只有标题的提交动的是仓库别处）"
        return seen_from(cwd) + output

    except FileNotFoundError:
        return "git 未安装或不在 PATH 中，无法查看 log。"
    except subprocess.TimeoutExpired:
        return "git log 执行超时（10s）。"
    except Exception as e:
        return f"git log 执行异常: {e}"


_REV_MAX_CHARS, _SHOW_MAX_CHARS, _SHOW_TIMEOUT_S = 200, 60000, 15


def _rev_problem(rev) -> str:
    """rev 能不能交给 git；能是空串。空白、控制字符、以 - 开头的不收：后者会被 git 当成选项（--output=… 能写文件）。"""
    if not isinstance(rev, str) or not rev.strip():
        return "要写看哪个提交（hash、HEAD~1、分支名、标签），或者两个版本（main..HEAD、main...HEAD）。"
    if len(rev) > _REV_MAX_CHARS or rev.startswith("-") or not rev.strip(".") or any(c.isspace() or ord(c) < 32 for c in rev):
        return f"「{rev[:60]}」不是一个提交或版本范围：不能有空格，也不能以 - 开头。"
    return ""


def _git_capture(cmd, cwd, most_bytes: int, seconds: float) -> tuple:
    """跑一条只读的 git，输出读够 most_bytes 就不读了。返回 (输出的字节, 是不是全部, 退出码；没读全或超时是 None, 错误输出的文字, 超时了没有)。

    不用 subprocess.run：它把输出全读进内存再截（一个提交里有个 300 MB 的文本文件，内存就涨到一个多 G）；超时以后还要等
    输出管道关上，git 起的别的程序占着管道，说好的 15 秒就守不住。这里读够了、到时间了都把它和它起的全部结束掉，不等。
    两条管道各用一条线程读：错误输出要一直读到底（不读的话写满了 git 就卡在写上），只留开头一段。"""
    import threading
    import time

    from .background import _kill_proc_tree
    from .win_job import Group
    # 不许它为了补缺的对象去连远端（部分克隆的仓库里，一个不存在的 hash 就会带起 remote.*.uploadpack 配的程序）
    # 环境里设了那几个 *_PATHSPECS 的话，ls-tree 直接报「不支持」；路径怎么认由 _lit 定
    env = _plain_words(drop=("GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"),
                       GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    # 它起的别的程序也在这个组里：它自己先退了、别的还占着管道时，照父子关系找不到它们
    proc, group = Group.start(win_rights.popen, cmd, cwd=cwd, env=win_rights.git_env(env, cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    got = {"out": b"", "more": False, "err": b""}

    def read_out():
        try:
            data = proc.stdout.read(most_bytes + 1)
            got["out"], got["more"] = data[:most_bytes], len(data) > most_bytes
        except (OSError, ValueError):
            pass

    def read_err():
        try:
            while chunk := proc.stderr.read(65536):
                if len(got["err"]) < 20000:
                    got["err"] += chunk
        except (OSError, ValueError):
            pass

    readers = [threading.Thread(target=work, daemon=True) for work in (read_out, read_err)]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + seconds
    readers[0].join(seconds)
    late, code = readers[0].is_alive(), None
    if not late and not got["more"]:
        try:
            code = proc.wait(max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            late = True
    group.end()
    _kill_proc_tree(proc)
    group.close()
    for reader in readers:
        reader.join(2)
    if not any(reader.is_alive() for reader in readers):          # 还有线程卡在读上时不关：关会等那把读的锁，一起卡住
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass
    whole = not got["more"] and not late
    return got["out"], whole, (code if whole else None), got["err"][:20000].decode("utf-8", "replace"), late


def _shown_text(raw: bytes, cut: bool = False) -> str:
    """git 给的字节 → 文字：UTF-8 不行就按 GBK（老的中文文件），再不行换掉认不出的。cut：没读全，末尾可能断在半个字上——
    先去掉那半个字再认，不然 GBK 的文件整篇都认不出来。"""
    for how in ("utf-8", "gbk"):
        for drop in range(4 if cut else 1):
            try:
                return raw[:len(raw) - drop].decode(how)
            except UnicodeDecodeError:
                pass
    return raw.decode("utf-8", "replace")


_PARTIAL_CLONE = "这个仓库是部分克隆的（克隆时带了 --filter），要看的内容还没取到本机。这个工具不会自己联网去取；要看就用 run_command 跑 git show / git diff，会先问用户。"
# git_show 起的每一条 git 都带着：不验签名（gpg）、不问 fsmonitor（看暂存区的那份文件时会去起它配的程序）
_SHOW_GIT = (*_GIT_LOOK, "-c", "log.showSignature=false", "-c", "core.fsmonitor=false")
# rev-parse 说「认不出这个版本」的那几句，按一行的开头认（小写）。不按「里面有没有这个词」认：别的报错里带着完整路径，
# 文件夹叫 blog for mom、this repo only has docs 的时候，配置坏了也成了「找不到这个版本」
_NO_SUCH_REV = ("fatal: needed a single revision", "fatal: ambiguous argument '", "fatal: bad revision '", "fatal: not a valid object name", "fatal: invalid object name",
                "fatal: path '", "fatal: no such ref", "fatal: log for '", "fatal: no upstream configured for branch", "fatal: no such branch",
                "fatal: head does not point to a branch", "fatal: upstream branch '", "warning: ignoring dangling symref")
_HASH = r"[0-9a-f]{40,64}"
_PATH_MAX_CHARS = 1000


class _ShowFailed(Exception):
    """git_show 做不下去了，str() 就是回给模型的那句话。"""


def _took_too_long(what: str) -> _ShowFailed:
    return _ShowFailed(f"git 执行超时（{_SHOW_TIMEOUT_S}s）：{what}。")


def _is_partial_clone(cwd, seconds) -> bool:
    """是不是部分克隆：看仓库配置，不看报错里有没有 promisor 这个词（文件名里也可能有）。"""
    raw, _whole, code, _err, _late = _git_capture([*_SHOW_GIT, "config", "--get-regexp", r"^(extensions\.partialclone|remote\..*\.promisor)$"], cwd, 2000, seconds)
    return code == 0 and bool(raw.strip())


def _kind(cwd, obj, seconds) -> tuple:
    """(这个对象是什么：commit / tree / blob / tag；仓库里没有、读不出来是空串, git 的原话)。obj 是换出来的 hash。"""
    raw, _whole, code, err, late = _git_capture([*_SHOW_GIT, "cat-file", "-t", obj], cwd, 40, seconds)
    if late:
        raise _took_too_long("看一个对象是什么用了太久")
    kind = raw.decode("ascii", "replace").strip()
    return (kind if code == 0 and kind in ("commit", "tree", "blob", "tag") else ""), err.strip()


def _commits(cwd, hashes, seconds) -> list | None:
    """这几个 hash 各自指着的提交（带说明的标签剥到它标的提交）；有一个不是提交就是 None。

    交给 show / diff 的「版本」只能是提交。给它一棵树，--relative 只按「项目目录的名字」筛：仓库别处有个同名的子目录，里面的文件
    就当成项目里的给出来了；给它一个文件的对象，给的就是那个文件——项目外的也一样。"""
    import re
    if not all(re.fullmatch(_HASH, h) for h in hashes):
        return None
    raw, _whole, code, _err, late = _git_capture([*_SHOW_GIT, "rev-parse", *(h + "^{commit}" for h in hashes)], cwd, 200 * len(hashes), seconds)
    if late:
        raise _took_too_long("认这几个版本用了太久")
    found = raw.decode("ascii", "replace").split()
    return found if code == 0 and len(found) == len(hashes) and all(re.fullmatch(_HASH, f) for f in found) else None


def _entry(cwd, at, spelling, seconds) -> tuple:
    """那个版本里（at 是提交的 hash；空串是暂存区），项目根下 spelling 这个路径记着什么：(对象的 hash, blob / tree / commit)；没有是 ("", "")。
    commit 是子模块的记号：上层仓库只记着子模块停在哪个提交。

    路径照字面找（ls-tree / ls-files，不认通配符）。交给 rev-parse 的话，名字里的 .. 会被它拆成一个范围去认——[...slug] 这种文件就看不了。
    只认「回来的名字和要找的一字不差」的那一条：写了往上走的路径（../）它也照找，那就出了项目。"""
    import re
    import time
    deadline = time.monotonic() + seconds
    if not spelling:                                     # 项目根自己。暂存区里没有「目录」这种东西（`:./` 认不出；不是仓库的话它会说）
        found = _rev_hash(cwd, f"{at}:./", seconds)
        return (found, "tree") if found and at else ("", "")
    if os.path.isabs(spelling) or ".." in spelling.replace("\\", "/").split("/"):
        return "", ""
    cmd = [*_SHOW_GIT, "ls-tree", "-z", at, "--", _lit("./" + spelling)] if at else [*_SHOW_GIT, "ls-files", "--stage", "-z", "--", _lit("./" + spelling)]
    raw, whole, code, err, late = _git_capture(cmd, cwd, 200000, seconds)
    if late:
        raise _took_too_long("在那个版本里找这个文件用了太久")
    if whole and code != 0:                              # 那个版本的目录读不出来：部分克隆里没取到，或者对象坏了
        if "not a git repository" in err.lower():
            raise _ShowFailed("当前项目不是 git 仓库。")
        partial = _is_partial_clone(cwd, max(0.5, deadline - time.monotonic()))
        raise _ShowFailed(_PARTIAL_CLONE if partial else f"git 执行出错: {err.strip()[:2000] or '未知错误'}")
    for record in raw.decode("utf-8", "replace").split("\0"):
        meta, tab, name = record.partition("\t")
        fields = meta.split(" ")
        if not tab or name != spelling or len(fields) != 3:
            continue
        if at and re.fullmatch(_HASH, fields[2]) and fields[1] in ("blob", "tree", "commit"):
            return fields[2], fields[1]
        if not at and fields[2] == "0" and re.fullmatch(_HASH, fields[1]):          # 模式 hash 第几份：只要没冲突的那一份
            return fields[1], "commit" if fields[0] == "160000" else "blob"
    return "", ""


def _rev_hash(cwd, rev, seconds=10.0) -> str:
    """一个版本（或「版本:路径」）→ 它的 hash；认不出是空串。别的原因没查成（不是仓库、配置坏了、归属不对、超时）抛 _ShowFailed，
    带着 git 的原话：那不是「没有这个版本」。

    交给 show / diff 的一律是这里换出来的 hash：原样把模型写的字交过去，`../x`、`a.py` 会被 git 当成路径（看到的成了工作区里
    没提交的改动，路径在仓库外时还变成拿两个文件直接比），`版本:a.py..HEAD~1` 会被拆成一个范围（整段历史带补丁，项目外的也在里面）。
    `rev-parse --verify` 只认「正好一个版本」，这些写法到它这里都是认不出。"""
    import re
    raw, _whole, code, stderr, late = _git_capture([*_SHOW_GIT, "rev-parse", "--verify", "--end-of-options", rev], cwd, 200, seconds)
    found = raw.decode("ascii", "replace").strip()
    if code == 0 and re.fullmatch(_HASH, found):
        return found
    if late:
        raise _took_too_long(f"「{rev[:60]}」认了这么久还没认出来。写成 hash 或者分支名再试")
    if "not a git repository" in stderr.lower():
        raise _ShowFailed("当前项目不是 git 仓库。")
    # 认不出的时候 git 只说那一句。还说了别的（error: 对象文件是空的、warning: 分支文件坏了、配置读不了……），那就是出错了：
    # 最后一句照样是「Needed a single revision」，只看它的话仓库坏了也成了「没有这个版本」
    said = [line.strip() for line in stderr.splitlines() if line.strip() and not line.lstrip().lower().startswith("hint:")]
    if any(not line.lower().startswith(_NO_SUCH_REV) for line in said):
        raise _ShowFailed("git 执行出错: " + "\n".join(said)[:2000])        # hint: 那几行不带：短 hash 撞了几个对象时，那是一张候选对象的单子
    return ""


def _blob_spellings(cwd, given, resolved) -> list:
    """「版本:文件」里那个文件相对项目根的写法，先后试：照模型写的（只改过大小写的文件，老版本里是老名字）；再照磁盘上现在的
    （Windows 上别的工具都不分大小写，模型写成 A.PY 也该找得到 a.py）。"""
    import posixpath
    where = os.path.relpath(os.path.realpath(resolved), os.path.realpath(cwd)).replace(os.sep, "/")
    on_disk = "" if where == "." else where
    plain = posixpath.normpath(given.replace("\\", "/")) if given else "."
    typed = None
    if given and not os.path.isabs(given) and not plain.startswith("..") and \
            os.path.normcase(os.path.realpath(os.path.join(cwd, plain))) == os.path.normcase(os.path.realpath(resolved)):
        typed = "" if plain == "." else plain
    return list(dict.fromkeys(s for s in (typed, on_disk) if s is not None))


@tool(parse_docstring=True)
def git_show(rev: str, path: str = "", max_chars: int = 8000) -> str:
    """看一个提交改了什么，或者两个版本之间差在哪（只读）。还没提交的改动用 git_diff。

    Args:
        rev: 一个提交（hash、HEAD~1、分支名、标签）；或者两个版本：`main..HEAD` 是两头直接比，`main...HEAD` 是从分叉的地方算起（这个分支自己多出来的）；`HEAD~3:src/a.py` 是那个版本里这个文件的内容（冒号后面是项目里的路径）。要比一个文件的两个版本，rev 写范围、文件写在 path 里。
        path: 限定文件或目录。
        max_chars: 最多返回多少字。
    """
    import re
    import time
    try:
        import shutil as _shutil
        if not _shutil.which("git"):
            return "git 未安装或不在 PATH 中，无法查看提交。"
        rev = rev.strip() if isinstance(rev, str) else rev
        # 「版本:文件」：冒号后面是项目里的一个路径（可以有空格），和别的工具一样从项目根算、不许出项目——
        # 原样交给 git 的话它从仓库根算：项目是仓库的子目录时读到的是别处的同名文件，只读的子 Agent 也能借它读到项目外面。
        # 「:/说明里的字」是按提交说明找提交，不是这种写法；「:文件」是暂存区里的那份
        version, colon, inside = rev.partition(":") if isinstance(rev, str) and not rev.startswith(":/") else (rev, "", "")
        blob = bool(colon) and ".." not in version
        if why := (_rev_problem(version) if blob and version else "" if blob else _rev_problem(rev)):
            return "失败：" + why
        if blob and path:
            return "失败：rev 写成「版本:文件」时已经点名了文件，path 留空。"
        rest = inside[2:] if len(inside) > 2 and inside[0].isalpha() and inside[1] == ":" and inside[2] in "\\/" else inside      # 盘符的冒号不算
        if blob and ":" in rest:
            return "失败：「版本:文件」只能看一个版本里的一个文件。要比一个文件的两个版本，rev 写范围（如 HEAD~2..HEAD），文件写在 path 里。"
        if len(inside if blob else path or "") > _PATH_MAX_CHARS:
            return f"失败：路径太长（超过 {_PATH_MAX_CHARS} 字）。"
        if _has_wildcard(inside if blob else path):
            return _NOT_A_PATH.replace("path 要写", "这里要写")
        path = _shown_path(inside if blob else path)
        resolved, cwd = confined(path)
        if not cwd:
            return "失败：路径超出项目范围，不允许（不能用 .. 逃出项目根）"
        ranged = ".." in rev and not blob
        gone = f"找不到「{rev}」这个版本。先用 git_log 看有哪些提交。"
        deadline = time.monotonic() + _SHOW_TIMEOUT_S              # 几条 git 合起来不超过这么久
        left = lambda: max(0.5, deadline - time.monotonic())                                                              # noqa: E731
        known = lambda one: _rev_hash(cwd, one, left())                                                                   # noqa: E731

        def commits(*written) -> list:
            """模型写的这几个版本各自指着哪个提交。认不出、或者认出来的不是提交（一棵树、一个文件的对象），都到此为止。"""
            found = [known(one) for one in written]
            if not all(found):
                raise _ShowFailed(gone)
            if peeled := _commits(cwd, found, left()):
                return peeled
            for one, obj in zip(written, found):
                kind, said = _kind(cwd, obj, left())
                if not kind and any(line.lstrip().lower().startswith("error:") for line in said.splitlines()):
                    raise _ShowFailed(f"git 执行出错: {said[:2000]}")       # 对象在，可是坏了（文件是空的、解不开）：不是「没有这个版本」
                # 写了一个完整的 hash、仓库里没有这个对象；或者写的就是一串 hash、认出来的不是提交——后一种也只说「找不到」：
                # 猜一个文件的内容、自己算出对象的 hash 来问，答「是一个文件」就等于告诉它仓库里（项目外也算）有这份内容
                if not kind or (kind != "commit" and re.fullmatch(r"[0-9a-fA-F]{4,64}", one)):
                    raise _ShowFailed(gone)
                if kind != "commit":
                    what = {"tree": "一个目录", "blob": "一个文件的内容"}.get(kind, "别的东西")
                    raise _ShowFailed(f"失败：「{one}」不是一个提交，是{what}。版本要写提交（hash、分支名、标签、HEAD~1）；"
                                      "看某个版本里的文件或目录，rev 写成「版本:路径」（如 HEAD~1:src/a.py）。")
            raise _ShowFailed(f"git 执行出错: 认不出「{rev[:60]}」指着哪个提交。")

        # 不跑仓库配置里的外部程序（diff 驱动、textconv、子模块里的 diff 驱动；gpg 和 fsmonitor 在 _SHOW_GIT 里关了）：这个工具不问就执行
        plain = ["--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short"]
        if blob:
            at = commits(version)[0] if version else ""
            # 文件也先换成对象的 hash 再去看：到 show 手里的没有一个字是模型写的
            thing, kind = next((found for s in _blob_spellings(cwd, path, resolved) if (found := _entry(cwd, at, s, left()))[0]), ("", ""))
            if not thing:
                two = any(".." in part and part != ".." for part in path.replace("\\", "/").split("/"))
                return (f"「{version or '暂存区'}」那个版本里没有「{path}」这个文件（路径从项目根算）。"
                        + ("要比一个文件的两个版本，rev 写范围（如 HEAD~2..HEAD），文件写在 path 里。" if two else ""))
            # 那一项是子模块的记号时，它记着的是一个提交：把它交给 show，出来的是那个提交的整个补丁，不分项目内外
            if kind == "commit":
                return f"「{path}」在那个版本里是个子模块：上层仓库只记着它停在哪个提交，文件在子模块自己的仓库里，这里看不了。"
            cmd = [*_SHOW_GIT, "show", *plain, "--end-of-options", thing]
        elif ranged:
            left_end, dots, right_end = rev.partition("...") if "..." in rev else rev.partition("..")
            # 「版本:路径」不去认：那是从仓库根算的路径，认了就等于告诉模型项目外面有没有这个文件
            if any(":" in one and not one.startswith(":/") for one in (left_end, right_end)):
                return "失败：范围的两头要写提交（hash、分支名、标签、HEAD~1），不能是「版本:文件」。要比一个文件的两个版本，rev 写范围（如 HEAD~2..HEAD），文件写在 path 里。"
            ends = commits(left_end or "HEAD", right_end or "HEAD")
            if dots == "...":                            # 从分叉的地方算起：自己找出那个分叉点，交给 diff 的还是两个 hash
                raw, _whole, code, err, late = _git_capture([*_SHOW_GIT, "merge-base", "--end-of-options", *ends], cwd, 200, left())
                if code == 1 and not late:
                    return f"「{left_end or 'HEAD'}」和「{right_end or 'HEAD'}」没有共同的祖先，算不出分叉的地方。两头直接比写成 {left_end}..{right_end}。"
                if code != 0:
                    return f"git 执行超时（{_SHOW_TIMEOUT_S}s），找这两个版本分叉的地方用了太久。" if late else f"git 执行出错: {err.strip()[:2000] or '未知错误'}"
                ends[0] = raw.decode("ascii", "replace").strip()
            cmd = [*_SHOW_GIT, "diff", "--relative", "--stat", "--patch", *plain, "--end-of-options", *ends]
        else:
            at = commits(rev)[0]
            cmd = [*_SHOW_GIT, "show", "--relative", "--stat", "--patch", *plain, "--date=short", "--format=%h %an %ad%n%s%n%b", "--end-of-options", at]
        cmd.append("--")
        if path and not blob:
            cmd.append(_look(os.path.realpath(resolved) if seen_from(cwd) else path))
        try:
            limit = max(1000, min(int(max_chars), _SHOW_MAX_CHARS))
        except (TypeError, ValueError):
            limit = 8000
        raw, whole, code, stderr, late = _git_capture(cmd, cwd, limit * 4, left())
        if late and not raw:
            return f"git 执行超时（{_SHOW_TIMEOUT_S}s），范围可能太大，用 path 限定一下。"
        if code not in (0, None):
            low = stderr.lower()
            if "not a git repository" in low:
                return "当前项目不是 git 仓库。"
            # 版本都认得、内容却拿不出来：部分克隆里没取到本机（是不是子模块，上面换出 hash 的时候已经看过了）
            if any(w in low for w in ("bad object", "could not get object info", "unable to read", "missing blob", "could not fetch", "lazy fetching disabled")) \
                    and _is_partial_clone(cwd, left()):
                return _PARTIAL_CLONE
            return f"git 执行出错: {stderr.strip()[:2000] or '未知错误'}"
        if blob and b"\0" in raw[:8192]:
            return f"「{rev}」是二进制文件，不显示内容。"
        output = _shown_text(raw, cut=not whole) if blob else raw.decode("utf-8", "replace")
        # 项目只是仓库里的一个子目录时只看得到这个目录里的：别把「这里没动」说成「没有差别」
        beyond = "" if blob or "diff --git " in output or not (_git_text(cwd, ["rev-parse", "--show-prefix"]) or "").strip() else "（只看这个项目目录里的，仓库别处的改动不算）"
        if not output.strip():
            scope = f"「{path}」" if path and not blob else ""
            return (f"这两个版本之间{scope}没有差别{beyond}。" if ranged else "这个文件在那个版本里是空的。" if blob else
                    f"这个提交没有动{scope}{beyond}。" if scope or beyond else "这个提交没有改动内容。")
        if len(output) > limit or (not whole and not late):
            how = "把 max_chars 调大" if blob else "用 path 限定到一个文件，或者把 max_chars 调大"
            output = output[:limit] + f"\n\n... [太长，只给了前 {limit} 字。{how}（最多 {_SHOW_MAX_CHARS}）]"
        elif late:                                       # 到时间被结束的：读到的只是前面一截，不能当成全部
            output = output.rstrip("\n") + f"\n\n... [{_SHOW_TIMEOUT_S} 秒到了，后面的没读完。用 path 限定一下再看]"
        elif beyond:                                     # 只有提交的标题，改动都在项目目录外面
            output = output.rstrip("\n") + f"\n\n{beyond}"
        return seen_from(cwd) + output
    except _ShowFailed as e:
        return str(e)
    except FileNotFoundError:
        return "git 未安装或不在 PATH 中，无法查看提交。"
    except Exception as e:
        return f"git 执行异常: {e}"



def _is_inside_git_repo(cwd: str) -> bool:
    """检测 cwd 是否在 git 仓库内。"""
    try:
        r = _git_run([*_GIT, "rev-parse", "--is-inside-work-tree"], cwd, 5)
        return r.returncode == 0
    except Exception:
        return False


def _git_available() -> bool:
    """git 是否可用。"""
    import shutil as _shutil
    return _shutil.which("git") is not None


# ── 给界面用的只读查询（任务面板"改动的文件"）──
# 不走 git_diff 工具：那个工具会把 diff 记成"已审阅"，那是模型自己的验证义务，
# 用户在界面上点开看一眼不能替模型解除它。这里只读、不碰验证状态。

def _norm_rel(path: str) -> str:
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def _git_text(cwd: str, args: list[str], timeout: float = 5) -> str | None:
    try:
        r = _git_run([*_GIT_LOOK, *args], cwd, timeout)
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


def place_of(cwd: str, path: str) -> tuple[str, str]:
    """界面要看 path 时到哪个目录里看、在那里叫什么。相对路径、在 cwd 里的就是 cwd；别处的（附加目录里的、用户批准过写在
    项目外的）到它自己那个文件夹里看——交给 cwd 的 git 会报「不在仓库里」。"""
    if not os.path.isabs(path):
        return cwd, path
    full = os.path.normpath(path)
    try:
        inside = os.path.relpath(full, cwd) if cwd else ".."
    except ValueError:              # 不在同一个盘
        inside = ".."
    if inside == ".." or inside.startswith(".." + os.sep):
        return os.path.dirname(full), os.path.basename(full)
    return cwd, inside.replace("\\", "/")


def diff_numstat(cwd: str, rel_paths: list[str]) -> dict | None:
    """这些文件相对上次提交的增删行数：{路径: (增, 删, 是否新文件)}。不在 cwd 里的到它自己那边去问；一处都问不出来返回 None。"""
    groups = {}
    for path in rel_paths:
        at, name = place_of(cwd, path)
        groups.setdefault(at, {})[name] = path
    told = [({names[k]: v for k, v in got.items()}) for at, names in groups.items() if (got := _numstat(at, list(names))) is not None]
    return {k: v for part in told for k, v in part.items()} if told else None


def _numstat(cwd: str, rel_paths: list[str]) -> dict | None:
    """这些文件相对上次提交的增删行数：{相对路径: (增, 删, 是否新文件)}。

    工作区对比 HEAD（暂存过的也算进去）；二进制文件的行数是 None；git 还没跟踪的新文件
    按现有行数算"增"。不是 git 仓库或 git 不可用时返回 None——说不出就不说。"""
    if not rel_paths or not _git_available() or not cwd or not _is_inside_git_repo(cwd):
        return None
    wanted = {_norm_rel(p): p for p in rel_paths}
    base = ["diff", "--numstat", "--relative", "HEAD", "--"]
    out = _git_text(cwd, base + list(rel_paths))
    if out is None:     # 还没有任何提交（没有 HEAD）：退回工作区对比暂存区
        out = _git_text(cwd, ["diff", "--numstat", "--relative", "--"] + list(rel_paths)) or ""
    result = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, removed, path = parts
        key = wanted.get(_norm_rel(path))
        if key is not None:
            result[key] = (int(added) if added.isdigit() else None,
                           int(removed) if removed.isdigit() else None, False)
    untracked = _git_text(cwd, ["ls-files", "--others", "--exclude-standard", "--"] + list(rel_paths)) or ""
    for path in untracked.splitlines():
        key = wanted.get(_norm_rel(path))
        if key is None:
            continue
        try:
            with open(os.path.join(cwd, path), "r", encoding="utf-8", errors="replace") as f:
                lines = sum(1 for _ in f)
        except OSError:
            lines = None
        result[key] = (lines, 0 if lines is not None else None, True)
    return result


# 新文件（git 还没跟踪）没有旧版本可对比：先给一行说明，后面接当前内容
_NEW_FILE_NOTE = "新文件（git 还没跟踪），没有旧版本可对比。当前内容："
# 和上次提交没有差异：说明一行，后面照样给出当前内容（点回复里的文件多半是这种情况，
# 只写一句"没有差异"等于什么都没看到）
_NO_DIFF_NOTE = "这个文件和上次提交相比没有差异（可能改了又改回去，或改动已经提交）。当前内容："
_IGNORED_NOTE = "这个文件被 .gitignore 忽略，git 不记它的改动，没有旧版本可对比。当前内容："
_NO_DIFF_PLAIN = "这个文件和上次提交相比没有差异（可能改了又改回去，或改动已经提交）。"
_EMPTY_FILE_NOTE = _NO_DIFF_PLAIN + "文件是空的。"
_BINARY_FILE_NOTE = _NO_DIFF_PLAIN + "这是二进制文件，不显示内容。"
_NEW_BINARY_NOTE = "新文件（git 还没跟踪）。这是二进制文件，不显示内容。"
# 没有差异时给全文：差异的 20000 字上限对整个文件太小（上千行的文件只看得到前几百行，
# 回复里带行号的链接就滚不到），全文单独放宽；再长就截断并写明
_FULL_TEXT_MAX_CHARS = 400_000
_TRUNCATED_PREFIX = "... [文件太长，只显示前 "


def _read_text(cwd: str, rel_path: str, max_chars: int) -> str:
    """读工作区里这个文件（按行截断），读不了抛 OSError。"""
    with open(os.path.join(cwd, rel_path), "r", encoding="utf-8", errors="replace") as f:
        return f.read(max_chars)


def _whole_text(cwd: str, rel_path: str, max_chars: int) -> str | None:
    """整份当前内容给面板看：太长就截在行尾并写明；二进制返回 None（别把乱码当正文）。"""
    cap = max(max_chars, _FULL_TEXT_MAX_CHARS)
    content = _read_text(cwd, rel_path, cap + 1)
    if "\x00" in content:
        return None
    if len(content) > cap:
        head = content[:cap]
        cut = head.rfind("\n") + 1 or cap          # 不留半行：半行看着像文件就写到这儿
        content = head[:cut].rstrip("\n") + f"\n{_TRUNCATED_PREFIX}{cut} 字符]"
    return content


def _file_diff_raw(cwd: str, rel_path: str, max_chars: int = 20000) -> str:
    """一个文件此刻相对上次提交的差异（只读，不记"已审阅"）。新文件 / 没有差异给出当前内容。"""
    cwd, rel_path = place_of(cwd, rel_path)
    if not _git_available():
        return "git 未安装或不在 PATH 中，无法查看差异。"
    if not cwd or not _is_inside_git_repo(cwd):
        return "当前项目不是 git 仓库，没有可对比的旧版本。"
    text = _git_text(cwd, ["diff", "--relative", "HEAD", "--", rel_path], timeout=10)
    if text is None:
        text = _git_text(cwd, ["diff", "--relative", "--", rel_path], timeout=10) or ""
    if not text.strip():
        untracked = _git_text(cwd, ["ls-files", "--others", "--exclude-standard", "--", rel_path]) or ""
        if untracked.strip():
            try:
                content = _whole_text(cwd, rel_path, max_chars)
            except OSError as e:
                return f"新文件（git 还没跟踪），读取失败：{e}"
            return _NEW_BINARY_NOTE if content is None else _NEW_FILE_NOTE + "\n\n" + content
        # 没有差异：点回复里的文件多半是这种情况，给出当前全文而不是只说一句"没有差异"
        try:
            content = _whole_text(cwd, rel_path, max_chars)
        except OSError as e:
            return f"{_NO_DIFF_PLAIN}读取当前内容失败：{e}"
        if content is None:
            return _BINARY_FILE_NOTE
        if not content.strip():
            return _EMPTY_FILE_NOTE
        return (_IGNORED_NOTE if _ignored(cwd, [os.path.join(cwd, rel_path)]) else _NO_DIFF_NOTE) + "\n\n" + content
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n... [差异太长，只显示前 {max_chars} 字符]"
    return text


def file_diff_text(cwd: str, rel_path: str, max_chars: int = 20000) -> str:
    """一个文件此刻相对上次提交的差异（纯文本，给纯文本展示用）。"""
    return _file_diff_raw(cwd, rel_path, max_chars)


# 差异里每一行的种类，界面按它上色（新增绿 / 删除红）：
#   "add" / "del"：新增 / 删除的正文行；"hunk"：@@ 段落头；"meta"：diff/index/---/+++ 头
#   "ctx"：上下文行；"note"：不是 diff 的说明文字（新文件、没差异、git 不可用等）
_HUNK_PREFIXES = ("diff ", "index ", "--- ", "+++ ", "new file", "deleted file ",
                  "old mode", "new mode", "similarity index", "rename ", "copy ",
                  "\\ No newline")


def _classify_diff_line(line: str, in_hunk: bool = False) -> str:
    """in_hunk：已经在某个 @@ 段里。段里行首的 + / - 一定是增删标记，后面是什么都算正文——删掉的
    「-- 注释」是「--- 注释」、新增的「++i;」是「+++i;」，按文件头认的话它后面的行号全少 1。"""
    if in_hunk and line[:1] in ("+", "-", " "):
        return {"+": "add", "-": "del", " ": "ctx"}[line[0]]
    if line.startswith("@@"):
        return "hunk"
    if line.startswith("+") and not line.startswith("+++"):
        return "add"
    if line.startswith("-") and not line.startswith("---"):
        return "del"
    if (line[:1] in ("+", "-")) or line.startswith(_HUNK_PREFIXES):
        return "meta"
    return "ctx"


def _hunk_numbers(line: str):
    """从 `@@ -a,b +c,d @@` 里取出新文件一侧的起始行号；取不到返回 None。"""
    try:
        part = line.split("+", 1)[1].split("@@", 1)[0].strip()
        return int(part.split(",")[0])
    except (IndexError, ValueError):
        return None


def file_diff_lines(cwd: str, rel_path: str, max_chars: int = 20000) -> list[tuple]:
    """file_diff_text 的逐行版本：[(行号, 种类, 文本)]。

    行号是新文件一侧的行号（删除行没有新行号，取 None），界面把它按显示行号处理；
    不是 unified diff 的说明文字整段按 "note" 给出，行号 None。新文件没有 diff
    （没有旧版本），说明那行按 "note"、当前内容按 "add" 逐行编号，界面同样能按绿
    色显示——否则点一个刚建的文件只会看到一段灰字。

    和上次提交**没有差异**的文件（点回复里的文件多半是这种情况）同样先给一行说明、
    再接当前内容的逐行编号：按普通上下文行（"ctx"）显示，不是新增绿也不是删除红。
    """
    text = _file_diff_raw(cwd, rel_path, max_chars)
    if text.startswith(_NEW_FILE_NOTE):
        rows = [(None, "note", _NEW_FILE_NOTE)]
        body = text[len(_NEW_FILE_NOTE) + 2:].splitlines()     # 只去掉分隔的空行，文件自己开头的空行要算行号
        for no, line in enumerate(body, 1):
            rows.append((None, "note", line) if line.startswith(_TRUNCATED_PREFIX) else (no, "add", line))
        return rows
    if note := next((n for n in (_NO_DIFF_NOTE, _IGNORED_NOTE) if text.startswith(n)), ""):
        rows = [(None, "note", note)]
        body = text[len(note) + 2:].splitlines()
        for no, line in enumerate(body, 1):
            rows.append((None, "note", line) if line.startswith(_TRUNCATED_PREFIX) else (no, "ctx", line))
        return rows
    if not text.startswith("diff ") and "--- " not in text.splitlines()[:3]:
        return [(None, "note", ln) for ln in text.splitlines()]
    return _diff_rows(text)


def doc_diff_lines(cwd: str, rel_path: str, session_id: str = "") -> list[tuple]:
    """办公文档和改之前比，按 read_file 的读法转成文字（右侧预览的「改动」）。行的格式同 file_diff_lines。

    改之前 = 上次提交里的那份；没提交过、或不是 git 项目，用本会话里 AI 第一次改它之前的那份。"""
    from . import file_history as _fh
    from .doc_writers import render_text
    full = os.path.join(cwd or "", rel_path)
    ext = os.path.splitext(rel_path)[1].lower()
    try:
        with open(full, "rb") as f:
            now = f.read()
    except FileNotFoundError:
        now = None
    except OSError as e:
        return [(None, "note", f"读不了这个文件：{e}")]
    old, since = None, "上次提交"
    at, name = place_of(cwd, rel_path)
    if at and _git_available() and _is_inside_git_repo(at):
        old = _git_bytes(at, "HEAD:./" + name.replace("\\", "/"))
    created = False
    if old is None:
        old, known = _fh.session_baseline(session_id, cwd, full)
        created, since = known and old is None, "灵犀这次改它之前"
    if old is None:
        if now is None:
            return [(None, "note", "文件不在了，也没有改之前的版本")]
        head, kind = (("新文件，没有旧版本可对比。当前内容：", "add") if created else
                      ("没有改之前的版本可对比。当前内容：", "ctx"))
        return [(None, "note", head)] + [(i, kind, line) for i, line in enumerate(render_text(now, ext).splitlines(), 1)]
    body = _doc_text_diff(rel_path, old, now).split("\n", 1)[1]        # 第一行是写给模型的说明
    if not body.startswith("--- "):
        return [(None, "note", f"和{since}相比文字没变，改的可能只是格式")]
    return [(None, "note", f"和{since}相比（转成文字后对比，格式变化看不出来）")] + _diff_rows(body)


def _diff_rows(text: str) -> list[tuple]:
    """unified diff → [(新文件一侧的行号, 种类, 文本)]。"""
    rows = []
    new_no = None
    for ln in text.splitlines():
        if ln.startswith("... [差异太长"):
            rows.append((None, "note", ln))
            continue
        if ln.startswith("diff --git "):
            new_no = None                 # 下一个文件的头：不在段里了
        kind = _classify_diff_line(ln, in_hunk=new_no is not None)
        if kind == "hunk":
            new_no = _hunk_numbers(ln)
            rows.append((None, "hunk", ln))
            continue
        if kind == "add":
            rows.append((new_no, "add", ln))
            new_no = None if new_no is None else new_no + 1
            continue
        if kind == "del":
            rows.append((None, "del", ln))
            continue
        if kind == "meta":
            rows.append((None, "meta", ln))
            continue
        rows.append((new_no, "ctx", ln))
        new_no = None if new_no is None else new_no + 1
    return rows


def build_git_write_confirmation(name: str, args: dict | None = None) -> str:
    """构造 Git 写操作确认文案；只读，不改变索引或工作区。"""
    args = args or {}
    if name in ("git_switch", "git_push", "create_pr", "review_pr"):
        from .tools_git_remote import confirmation
        return confirmation(name, args)
    if name == "git_commit":
        message = str(args.get("message", "") or "").strip()
        cwd = confined(str(args.get("repo") or ""))[1]
        staged = ""
        if cwd and _git_available() and _is_inside_git_repo(cwd):
            try:
                result = win_rights.git(
                    [*_GIT, "diff", "--cached", "--name-status"],
                    cwd=cwd, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=10,
                    stdin=subprocess.DEVNULL,
                )
                staged = (result.stdout or "").strip()
            except Exception:
                staged = ""
        staged_text = staged or "（暂存区为空，工具会拒绝提交）"
        return (
            "将执行 Git 写操作：创建本地提交\n\n"
            + (f"仓库：{cwd}（附加目录）\n\n" if cwd and seen_from(cwd) else "")
            + f"提交信息：{message or '（空）'}\n\n"
            "将提交当前暂存区的全部内容：\n"
            f"{staged_text}\n\n"
            "不会自动暂存其它文件，也不会 push。是否允许？"
        )

    paths = args.get("paths") or []
    if isinstance(paths, list):
        path_text = "\n".join(f"- {p}" for p in paths) or "（未提供路径）"
    else:
        path_text = str(paths)
    action = "暂存指定路径" if name == "git_stage" else "取消暂存指定路径"
    effect = (
        "会修改 Git 暂存区，不会创建提交，也不会 push。"
        if name == "git_stage"
        else "只修改 Git 暂存区，工作区文件内容保持不变。"
    )
    where = _repo_of(paths)
    return (
        f"将执行 Git 写操作：{action}\n\n"
        + (f"仓库：{where}（附加目录）\n\n" if seen_from(where) else "") +
        f"目标路径：\n{path_text}\n\n"
        f"{effect}\n是否允许？"
    )


def _repo_of(paths) -> str:
    """这些路径该在哪个目录里跑 git：看第一个。后面的不在同一个目录里，由 _validate_git_paths 拒绝。"""
    first = paths[0] if isinstance(paths, list) and paths else ""
    return work_root(_resolve_path(first.strip())) if isinstance(first, str) and first.strip() else _project_cwd()


def _validate_git_paths(paths, root: str) -> tuple[list[str] | None, str]:
    """校验路径列表：非空、无通配符、无越界、存在性。

    返回 (rel_paths, error_msg)。成功时 error_msg 为空串。
    """
    if not paths:
        return None, "失败：路径列表不能为空，请指定具体文件或目录。"
    if not isinstance(paths, list):
        return None, "失败：paths 参数必须是字符串列表。"

    root_real = os.path.realpath(root)
    rel_paths = []
    for p in paths:
        if not isinstance(p, str) or not p.strip():
            return None, f"失败：路径无效（非空字符串）：{p!r}"
        p_clean = _shown_path(p.strip())
        # 拒绝通配符 / shell 危险字符。[ ] 是合法文件名（Next.js 的 [id].tsx），不拦：
        # git 那边路径是照字面认的（_lit），不会当通配展开
        if "*" in p_clean or "?" in p_clean:
            return None, f"失败：不允许通配符 '{p_clean}'（只允许具体路径）。"
        if any(c in p_clean for c in ("&", "|", ";", "$", "`", "\n", "\r")):
            return None, f"失败：路径包含非法字符：{p_clean!r}"
        # 解析并检查越界
        resolved = _resolve_path(p_clean)
        abs_real = os.path.realpath(resolved)
        try:
            if os.path.commonpath([abs_real, root_real]) != root_real:
                if confined(p_clean)[1]:
                    return None, f"失败：{p_clean} 和前面的不在同一个文件夹里（项目和附加目录各是各的仓库），分开来做。"
                return None, f"失败：路径超出项目范围：{p_clean}"
        except ValueError:
            return None, f"失败：路径超出项目范围：{p_clean}"
        # 转成相对路径传给 git
        rel = os.path.relpath(abs_real, root_real).replace("\\", "/")
        if rel == ".":          # "."、"./"、"sub/.." 解析后都是整个项目：会把 .env 这类没打算提交的一起带上
            return None, f"失败：不允许 '{p_clean}'，它指的是整个项目（只允许具体路径）。"
        rel_paths.append(rel)
    return rel_paths, ""


@tool(parse_docstring=True)
def git_status(max_chars: int = 12000) -> str:
    """看仓库状态：分支、ahead / behind、暂存 / 未暂存 / 未跟踪的文件。

    Args:
        max_chars: 最多返回多少字。
    """
    from . import session as _session
    text = _git_status(_project_cwd(), max_chars)
    for root in _session.extra_roots():
        text += f"\n\n══ 附加目录 `{root}` ══\n" + _git_status(root, max_chars)
    return text


def _git_status(cwd: str, max_chars: int) -> str:
    try:
        if not _git_available():
            return "git 未安装或不在 PATH 中。"
        if not _is_inside_git_repo(cwd):
            return "当前项目不是 git 仓库。" if not seen_from(cwd) else "不是 git 仓库。"

        # `-- .`：项目是仓库的子目录时只列这个目录里的。不带的话整个仓库的都列出来——项目外改过的、暂存的、没跟踪的文件名
        result = _git_run([*_GIT_LOOK, "status", "--short", "--branch", "--", "."], cwd, 10)
        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            return f"git status 执行出错: {stderr or '未知错误'}"

        output = result.stdout or ""
        if not output.strip():
            output = "(仓库干净，无任何改动)\n"

        # 截断提示
        truncated = ""
        if len(output) > max_chars:
            truncated = f"\n\n... [输出已截断（共 {len(output)} 字符），可用 path 参数缩小范围]"
            output = output[:max_chars]

        # 解析分支行
        lines = output.strip().splitlines()
        branch_line = lines[0] if lines else ""
        # 统计文件状态
        staged = sum(1 for ln in lines[1:] if ln and ln[0] in "MADRC")
        unstaged = sum(1 for ln in lines[1:] if len(ln) > 1 and ln[1] in "MD")
        untracked = sum(1 for ln in lines[1:] if ln.startswith("??"))

        summary_parts = []
        if staged:
            summary_parts.append(f"已暂存: {staged}")
        if unstaged:
            summary_parts.append(f"未暂存: {unstaged}")
        if untracked:
            summary_parts.append(f"未跟踪: {untracked}")

        result_text = output.rstrip() + truncated
        result_text += "\n\n--- 摘要 ---"
        if branch_line:
            result_text += f"\n{branch_line}"
        if summary_parts:
            result_text += "\n" + " | ".join(summary_parts)
        else:
            result_text += "\n工作区干净。"
        result_text += "\n\n💡 提交前建议先运行 git_diff(staged=True) 查看暂存区内容。"
        return result_text

    except FileNotFoundError:
        return "git 未安装或不在 PATH 中。"
    except subprocess.TimeoutExpired:
        return "git status 执行超时（10s）。"
    except Exception as e:
        return f"git status 执行异常: {e}"


@tool(parse_docstring=True)
def git_stage(paths: list[str]) -> str:
    """暂存指定的文件。只接受明确的路径，不接受空列表、通配符或 "."。

    Args:
        paths: 要暂存的路径列表。
    """
    try:
        if not _git_available():
            return "git 未安装或不在 PATH 中。"
        cwd = _repo_of(paths)
        if not _is_inside_git_repo(cwd):
            return "当前项目不是 git 仓库。"

        rel_paths, err = _validate_git_paths(paths, cwd)
        if err:
            return err

        cmd = [*_GIT, "add", "--"] + [_lit(p) for p in rel_paths]
        result = win_rights.git(
            cmd, cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
            stdin=subprocess.DEVNULL,
        )
        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            return f"git add 执行出错: {stderr or '未知错误'}"

        # 获取暂存区摘要
        cached = win_rights.git(
            [*_GIT, "diff", "--cached", "--name-status"],
            cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
            stdin=subprocess.DEVNULL,
        )
        cached_output = (cached.stdout or "").strip()

        output = "✅ 已暂存以下路径:\n" + "\n".join(f"  · {p}" for p in rel_paths)
        if cached_output:
            output += f"\n\n--- 当前暂存区 ---\n{cached_output}"
        output += "\n\n💡 建议继续用 git_diff(staged=True) 审查暂存内容，确认无误后再提交。"
        return output

    except FileNotFoundError:
        return "git 未安装或不在 PATH 中。"
    except subprocess.TimeoutExpired:
        return "git add 执行超时（30s）。"
    except Exception as e:
        return f"git stage 执行异常: {e}"


@tool(parse_docstring=True)
def git_unstage(paths: list[str]) -> str:
    """取消暂存指定的文件，不改工作区内容。

    Args:
        paths: 要取消暂存的路径列表。
    """
    try:
        if not _git_available():
            return "git 未安装或不在 PATH 中。"
        cwd = _repo_of(paths)
        if not _is_inside_git_repo(cwd):
            return "当前项目不是 git 仓库。"

        rel_paths, err = _validate_git_paths(paths, cwd)
        if err:
            return err

        # 优先用 git restore --staged（Git 2.23+），不支持则降级到 git reset --
        cmd = [*_GIT, "restore", "--staged", "--"] + [_lit(p) for p in rel_paths]
        result = win_rights.git(
            cmd, cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
            stdin=subprocess.DEVNULL,
        )
        if result.returncode != 0:
            # 降级
            cmd = [*_GIT, "reset", "--"] + [_lit(p) for p in rel_paths]
            result = win_rights.git(
                cmd, cwd=cwd, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30,
                stdin=subprocess.DEVNULL,
            )
            if result.returncode != 0:
                stderr = (result.stderr or "").strip()
                return f"git unstage 执行出错: {stderr or '未知错误'}"

        # 获取暂存区摘要
        cached = win_rights.git(
            [*_GIT, "diff", "--cached", "--name-status"],
            cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
            stdin=subprocess.DEVNULL,
        )
        cached_output = (cached.stdout or "").strip()

        output = "✅ 已取消暂存:\n" + "\n".join(f"  · {p}" for p in rel_paths)
        if cached_output:
            output += f"\n\n--- 当前暂存区 ---\n{cached_output}"
        else:
            output += "\n\n--- 当前暂存区为空 ---"
        output += "\n\nℹ️ 工作区文件内容未被修改。"
        return output

    except FileNotFoundError:
        return "git 未安装或不在 PATH 中。"
    except subprocess.TimeoutExpired:
        return "git unstage 执行超时（30s）。"
    except Exception as e:
        return f"git unstage 执行异常: {e}"


@tool(parse_docstring=True)
def git_commit(message: str, repo: str = "") -> str:
    """用当前暂存区创建一个本地提交。不会自动暂存、不会 push。提交前先 git_stage 只暂存相关文件，再 git_diff(staged=True) 看一遍。

    Args:
        message: 提交信息。
        repo: 要在附加目录里提交时写那个目录，留空是项目。
    """
    try:
        if not _git_available():
            return "git 未安装或不在 PATH 中。"
        cwd = confined(repo)[1]
        if not cwd:
            return "失败：只能在项目或附加目录里提交。"
        if not _is_inside_git_repo(cwd):
            return "当前项目不是 git 仓库。"

        # 校验 message
        if not message or len(message.strip()) < 3:
            return "失败：提交信息不能为空，且去掉空白后长度需 >= 3 个字符。"

        # 检查暂存区是否为空
        diff_cached = win_rights.git(
            [*_GIT, "diff", "--cached", "--quiet"],
            cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
            stdin=subprocess.DEVNULL,
        )
        if diff_cached.returncode == 0:
            # returncode=0 表示暂存区和 HEAD 一样 → 没有暂存内容
            return "失败：暂存区为空，没有可提交的内容。请先用 git_stage 暂存文件。"

        # 检查工作区未暂存改动 / 未跟踪文件（仅提示，不阻止）
        warnings = []
        status_result = win_rights.git(
            [*_GIT, "status", "--short"],
            cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
            stdin=subprocess.DEVNULL,
        )
        if status_result.returncode == 0:
            status_lines = (status_result.stdout or "").strip().splitlines()
            unstaged_files = []
            untracked_files = []
            for line in status_lines:
                if not line or len(line) < 2:
                    continue
                # 第二列是工作区状态（暂存区由 commit 处理）
                if line[0] == "?" and line[1] == "?":
                    untracked_files.append(line[3:].strip() if len(line) > 3 else "")
                elif line[1] in "MD":
                    unstaged_files.append(line[3:].strip() if len(line) > 3 else "")
            if unstaged_files:
                warnings.append("⚠️ 以下文件有未暂存改动，不会进入本次提交:\n" +
                                "\n".join(f"  · {f}" for f in unstaged_files[:20]))
            if untracked_files:
                warnings.append("⚠️ 以下未跟踪文件不会进入本次提交:\n" +
                                "\n".join(f"  · {f}" for f in untracked_files[:20]))

        # 获取暂存文件列表（给提交后的摘要用）
        staged_names = win_rights.git(
            [*_GIT, "diff", "--cached", "--name-only"],
            cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
            stdin=subprocess.DEVNULL,
        )
        staged_files = [f for f in (staged_names.stdout or "").strip().splitlines() if f.strip()]

        # 执行提交
        cmd = [*_GIT, "commit", "-m", message.strip()]
        result = win_rights.git(
            cmd, cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
            stdin=subprocess.DEVNULL,
        )
        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            stdout = (result.stdout or "").strip()
            # 常见失败：user.name/email 未配置 / pre-commit hook
            msg = stderr or stdout or "未知错误"
            if "user.name" in msg or "user.email" in msg or "Author identity" in msg:
                return f"提交失败：Git 用户信息未配置。请先运行:\n  git config user.name \"你的名字\"\n  git config user.email \"你的邮箱\"\n\n详细: {msg}"
            if "pre-commit" in msg.lower() or "hook" in msg.lower():
                return f"提交失败：pre-commit hook 拦截。请修复后重试。\n\n详细: {msg}"
            return f"提交失败: {msg}"

        # 解析 commit hash
        hash_result = win_rights.git(
            [*_GIT, "rev-parse", "--short", "HEAD"],
            cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5,
            stdin=subprocess.DEVNULL,
        )
        commit_hash = (hash_result.stdout or "").strip() or "unknown"

        output = f"✅ 提交成功: {commit_hash}\n"
        output += f"   信息: {message.strip()}\n"
        if staged_files:
            output += f"   包含 {len(staged_files)} 个文件:\n"
            output += "\n".join(f"     · {f}" for f in staged_files[:30])
            if len(staged_files) > 30:
                output += f"\n     ... 等共 {len(staged_files)} 个文件"
        if warnings:
            output += "\n\n" + "\n\n".join(warnings)
        output += "\n\nℹ️ 仅创建本地提交，未执行 push。"
        return output

    except FileNotFoundError:
        return "git 未安装或不在 PATH 中。"
    except subprocess.TimeoutExpired:
        return "git commit 执行超时（30s）。"
    except Exception as e:
        return f"git commit 执行异常: {e}"
