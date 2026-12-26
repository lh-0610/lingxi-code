"""文件改动的安全撤销底层能力（B11a）：写前逐文件备份 + 归属记录 + 预检/执行。

替代旧 checkpoint.py 的 git stash 方案。stash 会改写用户的 stash 列表与暂存区，
记录里没有会话/run 归属与写后指纹，撤销时无法核对现场——本模块改为**只备份目标
文件**：原始字节存进数据目录，Git 的 index、分支、stash 一概不碰（非 Git 项目
因此同样可用，备份本身就是等价的文件备份，恢复后按指纹校验）。

## 记录必须属于真实操作

每条记录在「用户允许写入之后、实际写盘之前」由写文件工具（edit/write/append/copy）与
路径工具（delete_path/move_path）经 `prepare_write` 建立，身份直接取自 B03 的执行前记录
（`run_records.current_operation`，由 `_execute_tool` 写 sidecar 时放进线程局部）：
session_id / run_id / task_id（可为空）/ operation_id / 工具名，**不从模型文本或"当前前台
会话"猜归属**。拿不到运行归属（子 Agent、会话尚未落盘、直接调用）→ 不建记录，工具结果
明确"本次改动不可撤销"。

`kind` 区分三类操作：`write` 改内容（写后状态 = 指纹）、`delete` 删文件、`move` 挪文件
（后两类的写后状态 = **原路径不存在**，移动另记 `dest`）。目录的删除/移动不建记录——
备份是逐文件字节，整棵树的备份无界，工具结果如实说明不可撤销。

## 记录阶段（phase）与可撤销的关系

只有 `undoable`（真实写入完成**且**写后版本指纹可靠记录）才可撤销：
- `prepared`       写前材料已备份，写入尚未确认完成（崩溃窗口）→ 不可撤销
- `undoable`       写入完成、写后指纹已定格 → **可撤销**
- `post_failed`    写入完成但写后版本读取失败 → 不可撤销（写前材料保留）
- `backup_failed`  目标存在但读不了（权限/占用）→ 不可撤销；记录里保留 read_error，
                   **不存在和读不了是两种状态**，绝不把读失败当成空文件
- `undo_failed`    撤销尝试失败（写入/删除被占用等）→ 材料保留，可重试
- `undone`         已恢复写前内容

拒绝、取消（确认卡点拒绝）发生在 prepare 之前，根本不建记录；备份或写后记录失败
只生成"不可撤销"的诚实记录或没有记录，绝不伪装成可恢复。

## 预检与执行（撤销按钮消费的接口）

`precheck` 输出三类结构化状态：`restorable`（可安全恢复）/ `conflict`（当前内容
与记录的写后版本不一致——用户或其它进程又改过）/ `unsupported`（记录缺失、损坏、
归属或工作区不符、路径结构改变、材料缺失）。执行 `execute_undo` 前在锁内**重新**
做全套核对，预检之后文件又被改过 → 转 conflict 拒绝，绝不覆盖。

## 存储与锁

- `chat_memory/file_history/<checkpoint_id>.json` 记录；`<checkpoint_id>.bin` 写前
  原始字节。两者都原子写（临时文件 + os.replace）；跨进程恢复以实际保存的材料为准。
- `_LOCK` 串行化本模块全部记录读写与恢复写盘。锁序：`memory._LOCK → file_history._LOCK`
  （delete_session 持前者再拿后者）；本模块**从不**反向获取 memory._LOCK，也绝不持锁
  等待确认卡——确认卡在 prepare_write 之前就结束了。
- 容量上限 MAX_RECORDS，超出淘汰最旧的；`prepared`（在途）与各 (session, workspace)
  最新的可撤销记录受保护，绝不淘汰。
"""
import difflib
import hashlib
import json
import os
import re
import shutil
import threading
import time
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone

from .paths import logger, memory_dir
from . import run_records

RECORD_VERSION = 1

# 64 位十六进制 sha256 指纹的形状校验：损坏记录里的半个指纹、占位字符串
# 一律按"记录损坏"处理，绝不把缺失字段解释成安全值。
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

# 记录条数上限。撤销只针对 (session, workspace) 的最近一次可撤销操作；更旧的记录
# 只占空间（含整份写前字节），必须有界。淘汰时保护在途记录与最新可撤销记录。
MAX_RECORDS = 100

# 写前核对用的存在性哨兵：expected_raw=NO_FILE 表示"确认时目标不存在"。
# None 表示"确认时存在但读不了"（核对跳过，备份环节再读并如实记录读失败）。
NO_FILE = object()

# 记录阶段。见模块 docstring 的阶段表。
PHASE_PREPARED = "prepared"
PHASE_UNDOABLE = "undoable"
PHASE_POST_FAILED = "post_failed"
PHASE_BACKUP_FAILED = "backup_failed"
PHASE_UNDO_FAILED = "undo_failed"
PHASE_UNDONE = "undone"

# 操作类型。write = 改内容（默认，旧记录没有这个字段）；delete = 删掉一个文件；
# move = 把文件挪到 dest。三者的"写后状态"不同：write 是指纹，delete/move 是**原路径不存在**，
# 所以现场核对与恢复动作也按类型分开（见 _assess / execute_undo）。
KIND_WRITE = "write"
KIND_DELETE = "delete"
KIND_MOVE = "move"

# 预检/执行状态。
ST_RESTORABLE = "restorable"
ST_CONFLICT = "conflict"
ST_UNSUPPORTED = "unsupported"
ST_NOT_FOUND = "not_found"

_LOCK = threading.RLock()

_REPLACE_RETRIES = 5          # 同 memory.py：目标被别的进程占用时的有界重试
_REPLACE_RETRY_DELAY = 0.02


@contextmanager
def write_lock():
    """写入路径与恢复共用的同一把锁（RLock，可嵌套）。

    **实际写文件必须纳入本临界区**：重新核对、备份、写盘、写后定格四步都在
    `prepare_write` / 调用方写盘 / `complete_write` 里完成，两会话写同一文件时
    后到者的写前核对会看到先到者的写入并拒绝，不会出现"A 备份旧内容 → B 写入
    → A 继续写 → 撤销 A 丢掉 B 改动"的交错。确认卡等待发生在锁之外。
    """
    with _LOCK:
        yield


_EOL = re.compile(rb"\r\n|\r|\n")
_EOL_ALIGN_MAX_LINES = 5000        # 混合换行的文件：改动夹在中间的部分超过这么多行就不逐行对了


def encode_text_bytes(text: str, like: bytes | None = None, *, append: bool = False) -> bytes:
    """把工具的文本内容编码成**本次实际写出的字节**。

    like 是这个文件写之前的原始字节：换行照它的来，LF 文件改一行还是 LF 文件——以前一律换成
    os.linesep，改一行就把整个 LF 文件变成 CRLF，git 里是整文件改动。原文件里两种换行混着时，
    没改的行各用各的，新行用多的那种；append=True 时 text 只是接在后面的一段，全用多的那种。
    没有 like（新文件）或原文件一个换行都没有：`\\n` → os.linesep，与文本模式写盘一致。
    写后指纹取自这份字节——读回磁盘只用于核对，不能用来认领外部修改。
    """
    found = _EOL.findall(like) if like else []
    if not found:
        return text.replace("\n", os.linesep).encode("utf-8")
    kinds = sorted(set(found), key=lambda e: (-found.count(e), e != os.linesep.encode()))
    main = kinds[0]
    data = _EOL.sub(b"\n", text.encode("utf-8"))
    if len(kinds) == 1 or append:
        return data.replace(b"\n", main)
    old, new = _EOL.split(like), data.split(b"\n")
    ends = [main] * (len(new) - 1)
    # 前后没变的行直接对上，中间那段再逐行比
    lo, limit = 0, min(len(old), len(new)) - 1
    while lo < limit and old[lo] == new[lo]:
        ends[lo] = found[lo]
        lo += 1
    hi = 0
    while hi < limit - lo and old[-1 - hi] == new[-1 - hi]:
        if hi:                          # 最后一段后面没有换行
            ends[-hi] = found[-hi]
        hi += 1
    mid_old, mid_new = old[lo:len(old) - hi], new[lo:len(new) - hi]
    if max(len(mid_old), len(mid_new)) <= _EOL_ALIGN_MAX_LINES:
        blocks = difflib.SequenceMatcher(None, mid_old, mid_new, autojunk=False).get_matching_blocks()
        for a, b, size in blocks:
            for k in range(size):
                if lo + a + k < len(found) and lo + b + k < len(ends):
                    ends[lo + b + k] = found[lo + a + k]
    out = b"".join(line + end for line, end in zip(new, [*ends, b""]))
    # 单独的 \r 后面紧跟着 \n 会并成一个换行，这种就统一成一种，不能丢行
    return out if _EOL.sub(b"\n", out) == data else data.replace(b"\n", main)


class PrepareResult:
    """`prepare_write` 的结果。

    record  建立的记录（可能 phase=backup_failed）；None = 没有可靠记录。
    abort   True = 写入前核对失败，**调用方必须中止本次写入**（目标被外部改动、
            路径越界等）；False = 可以照常写入，reason 说明为何不可撤销（若有）。
    reason  给人看的原因说明。
    """

    __slots__ = ("record", "abort", "reason")

    def __init__(self, record, abort, reason):
        self.record = record
        self.abort = abort
        self.reason = reason


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _norm(path) -> str:
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(path or "")))
    except (OSError, ValueError):
        return ""


def _sha(data) -> str:
    return hashlib.sha256(data).hexdigest()


def records_dir() -> str:
    return os.path.join(memory_dir(), "file_history")


def _ensure_records_dir() -> bool:
    try:
        os.makedirs(records_dir(), exist_ok=True)
        return True
    except OSError as error:
        logger.warning(f"创建恢复记录目录失败: {error}")
        return False


def _record_path(checkpoint_id: str) -> str:
    return os.path.join(records_dir(), f"{checkpoint_id}.json")


def _blob_name(checkpoint_id: str) -> str:
    return f"{checkpoint_id}.bin"


def _blob_path(checkpoint_id: str) -> str:
    return os.path.join(records_dir(), _blob_name(checkpoint_id))


# 淘汰掉的记录留一条墓碑（会话 + 来源消息 + 路径）：记录和备份删了，时间轴回退就不知道
# "这期间还有过一次改动"，只恢复较新的几处会把文件停在中间状态还报"已恢复"。
# 后缀不是 .json，_scan_records 不会把它当记录读。
_TOMBSTONE_MAX = 2000


def _tombstone_path() -> str:
    return os.path.join(records_dir(), "_pruned.jsonl")


def _read_tombstones() -> list:
    try:
        with open(_tombstone_path(), encoding="utf-8") as stream:
            lines = stream.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and all(isinstance(item.get(k), str)
                                          for k in ("session_id", "source_message_id", "path")):
            out.append(item)
    return out


def _write_tombstones(items) -> None:
    items = list(items)[-_TOMBSTONE_MAX:]
    data = "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items).encode("utf-8")
    try:
        _atomic_write_bytes(_tombstone_path(), data)
    except Exception as error:      # 墓碑写不进去不能打断淘汰本身
        logger.warning(f"写淘汰墓碑失败: {error}")


def session_workspace() -> str:
    """当前线程所属会话的实际工作区根（realpath）。撤销按钮在主线程调用时即
    前台会话的根；写工具在 worker 里调用时即该会话的根——与工具解析路径用的是
    同一套规则（tools_common._project_cwd），不另抄一份。"""
    from .tools_common import _project_cwd
    root = _project_cwd()
    try:
        return os.path.realpath(root) if root else ""
    except OSError:
        return root or ""


def _inside(path: str, root: str) -> bool:
    from .tools_common import _path_inside
    return _path_inside(path, root)


# ══════════════════════════════════════════════════════════════
# 记录读写（原子）
# ══════════════════════════════════════════════════════════════

def _persist(record) -> bool:
    """记录 JSON 原子落盘。失败只返回 False（调用方决定降级），不抛。"""
    if not _ensure_records_dir():
        return False
    try:
        from . import memory
        memory._atomic_write_json(_record_path(record["checkpoint_id"]), record)
        return True
    except Exception as error:
        logger.warning(f"文件撤销记录写盘失败 {record.get('checkpoint_id')}: {error}")
        return False


def _valid_record(raw) -> bool:
    """对任意 JSON 输入都不抛异常的字段校验：**先查类型、再跑正则**——
    损坏记录（pre.sha256 是数字/列表等）只得到"记录无效"，绝不让 TypeError
    逃出去把整个记录扫描打断、连累同会话其它完好记录的撤销。"""
    if not isinstance(raw, dict):
        return False
    if raw.get("version") != RECORD_VERSION:
        return False
    for key in ("checkpoint_id", "session_id", "run_id", "operation_id",
                "tool", "workspace", "path", "phase", "task_id", "reason",
                "created_at", "completed_at"):
        if not isinstance(raw.get(key), str):
            return False
    for key in ("checkpoint_id", "session_id", "run_id", "operation_id",
                "tool", "workspace", "path", "phase"):
        if not raw.get(key):
            return False
    # 来源消息 id 是后加的字段：旧记录没有（等于空），有就必须是字符串
    if not isinstance(raw.get("source_message_id", ""), str):
        return False
    # 同样是后加的：没有就按 workspace 算（那时只有项目自己）
    if not isinstance(raw.get("root", ""), str) or not isinstance(raw.get("dest_root", ""), str):
        return False
    if raw.get("phase") not in (PHASE_PREPARED, PHASE_UNDOABLE, PHASE_POST_FAILED,
                                PHASE_BACKUP_FAILED, PHASE_UNDO_FAILED, PHASE_UNDONE):
        return False
    undo = raw.get("undo")
    if not isinstance(undo, dict) or not all(
            isinstance(undo.get(k), str) for k in ("at", "result", "detail", "restored_sha256")):
        return False
    # pre 必须逐字段严格校验：existed 缺失绝不能被解释成"原本不存在"——
    # 那会让撤销把原有文件直接删掉。损坏的记录宁可整体作废。
    pre = raw.get("pre")
    if not isinstance(pre, dict):
        return False
    existed = pre.get("existed")
    if not isinstance(existed, bool):
        return False
    sha = pre.get("sha256")
    size = pre.get("size")
    blob = pre.get("blob")
    read_error = pre.get("read_error")
    if not isinstance(read_error, str):
        return False
    kind = raw.get("kind", KIND_WRITE)
    if kind not in (KIND_WRITE, KIND_DELETE, KIND_MOVE):
        return False
    if existed:
        if blob:
            if not isinstance(blob, str) or not isinstance(sha, str) \
                    or not _HEX64.match(sha):
                return False
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                return False
        elif read_error:
            # 存在但读不了（任何类型的 backup_failed）：必须带读失败原因，
            # 且不得声称任何指纹或大小
            if sha or size:
                return False
        elif kind == KIND_MOVE:
            # 移动不存整份备份：材料是 dest 处的文件本身，记录里只留指纹 + 大小用于核对。
            if not isinstance(sha, str) or not _HEX64.match(sha):
                return False
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                return False
        else:
            # 存在、无备份、无读失败、又不是移动 → 非法（write/delete 必须有备份材料）
            return False
    else:
        # 原本不存在：不得携带任何备份、指纹或读失败说明
        if sha or size or blob or read_error:
            return False
    post = raw.get("post")
    if not isinstance(post, dict):
        return False
    post_sha = post.get("sha256")
    if post_sha is not None and (
            not isinstance(post_sha, str) or (post_sha and not _HEX64.match(post_sha))):
        return False
    post_size = post.get("size")
    if post_size is not None and (
            not isinstance(post_size, int) or isinstance(post_size, bool) or post_size < 0):
        return False
    # kind / dest 严格校验：删除与移动的"写后状态"是原路径不存在，绝不能带着写后指纹
    # （那会让 _assess 拿一个不存在的文件去比指纹）。移动必须带 dest，其余必须不带。
    # kind 的取值已在上面 pre 校验前提取并校验过。
    dest = raw.get("dest", "")
    if not isinstance(dest, str):
        return False
    if kind == KIND_MOVE:
        if not dest or not existed or post_sha:
            return False
    elif dest or (kind == KIND_DELETE and (not existed or post_sha)):
        return False
    return True


def _load_record(checkpoint_id):
    """读单条记录。返回 (record|None, 错误原因)。损坏只影响这一条撤销能力：
    校验本身对任意 JSON 输入都不抛异常（再兜一层，见 _valid_record）。"""
    path = _record_path(checkpoint_id)
    if not os.path.exists(path):
        return None, "恢复记录不存在"
    try:
        import json
        with open(path, "r", encoding="utf-8") as stream:
            raw = json.load(stream)
    except Exception as error:
        return None, f"恢复记录损坏（{error}）"
    try:
        if not _valid_record(raw):
            return None, "恢复记录结构非法（版本或必要字段缺失）"
    except Exception as error:      # pragma: no cover - 校验自身兜底
        return None, f"恢复记录结构非法（校验异常 {error}）"
    return raw, ""


def _scan_records():
    """列出全部记录。返回 [(checkpoint_id, record|None, 错误)]；坏条目原位报告，
    不删除、不牵连其它记录，更不碰聊天历史。"""
    out = []
    try:
        names = os.listdir(records_dir())
    except OSError:
        return out
    for name in sorted(names):
        if not name.endswith(".json") or name.endswith(".tmp"):
            continue
        cid = name[:-len(".json")]
        record, error = _load_record(cid)
        out.append((cid, record, error))
    return out


def _read_blob(record):
    """按记录校验并读取写前备份字节。返回 (bytes|None, 错误原因)。"""
    blob = (record.get("pre") or {}).get("blob") or ""
    if not blob:
        return None, "记录里没有写前备份"
    path = _blob_path(record["checkpoint_id"])
    if not os.path.exists(path):
        return None, "写前备份文件缺失"
    try:
        with open(path, "rb") as stream:
            data = stream.read()
    except OSError as error:
        return None, f"写前备份读取失败（{error}）"
    expected_sha = (record.get("pre") or {}).get("sha256") or ""
    if expected_sha and _sha(data) != expected_sha:
        return None, "写前备份指纹不符（材料已损坏）"
    expected_size = (record.get("pre") or {}).get("size")
    if isinstance(expected_size, int) and expected_size != len(data):
        return None, "写前备份大小不符（材料已损坏）"
    return data, ""


def _write_blob(checkpoint_id: str, data: bytes):
    if not _ensure_records_dir():
        return False, "恢复记录目录不可用"
    try:
        _atomic_write_bytes(_blob_path(checkpoint_id), data)
        return True, ""
    except OSError as error:
        return False, str(error)


def _materials_present(record) -> bool:
    """按钮启停用的便宜检查：材料文件还在不在（不校验指纹，预检再做全量核对）。"""
    pre = record.get("pre") or {}
    if not pre.get("existed"):
        return True
    if (record.get("kind") or KIND_WRITE) == KIND_MOVE:
        # 移动不存整份备份：材料就是 dest 处的文件本身，它还在才谈得上挪回来。
        dest = record.get("dest") or ""
        return bool(dest) and os.path.lexists(dest)
    return bool(pre.get("blob")) and os.path.exists(_blob_path(record["checkpoint_id"]))


def _atomic_write_bytes(path, data: bytes) -> None:
    """原始字节的原子写：同目录临时文件 → fsync → os.replace（有界重试）。
    与 memory._atomic_write_json 同一套纪律，用于 .bin 备份与恢复写回。"""
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory,
                               prefix=os.path.basename(path) + ".", suffix=".tmp")
    fd_open = True
    try:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        fd_open = False
        os.close(fd)
        for attempt in range(_REPLACE_RETRIES):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == _REPLACE_RETRIES - 1:
                    raise
                time.sleep(_REPLACE_RETRY_DELAY)
    except BaseException:
        if fd_open:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ══════════════════════════════════════════════════════════════
# 写入路径：写前记录 → 写入 → 写后定格
# ══════════════════════════════════════════════════════════════

def prepare_write(tool: str, target: str, *, expected_raw=None,
                  kind: str = KIND_WRITE, dest: str = "") -> PrepareResult:
    """用户允许写入之后、实际写盘**之前**调用：核对目标 + 建立可靠写前记录。

    - 重新核对：目标 realpath 后必须仍在当前工作区内；与确认时看到的原始字节
      （expected_raw）逐一比对，确认期间被外部改动 → abort=True，调用方必须
      停止本次写入。
    - 备份：目标当前原始字节（含 BOM/CRLF）存进数据目录并记指纹；读不了就记录
      read_error（不伪装成空文件），该改动明确不可撤销。
    - 备份失败（磁盘/权限）→ 返回 record=None + 原因；写入是否继续由调用方决定
      （工具会继续写，但在结果里如实说明不可撤销）。

    kind=delete/move 时目标是**被删/被挪走的源文件**：它必须此刻仍然存在（否则没有
    可恢复的东西），move 还要求 dest 此刻不存在且同样在工作区内（绝不覆盖）。
    """
    from .unattended import blocks
    if said := blocks(target, dest):                 # 一次改好几个文件的（改名、批量生成）只问一次，到这里才看得到每个是谁
        return PrepareResult(None, True, said)
    operation = run_records.current_operation()
    if operation is None:
        return PrepareResult(None, False,
                             "没有进行中的运行归属（operation_id 缺失），无法建立可撤销记录")
    if not getattr(operation, "run_id", ""):
        # 运行内必有 run_id（begin_run 设置）；缺失说明这不是一轮真实运行里的工具调用，
        # 按"无法归属"处理——宁可不可撤销，也不建一条没有运行身份的记录。
        return PrepareResult(None, False,
                             "本轮没有运行归属（run_id 缺失），无法建立可撤销记录")
    workspace = session_workspace()
    if not workspace:
        return PrepareResult(None, False, "无法确定当前工作区，无法建立可撤销记录")
    try:
        resolved = os.path.realpath(target)
    except OSError as error:
        return PrepareResult(None, True, f"未写入：目标路径无法解析（{error}）")
    from .tools_common import _spelled_inside, project_roots, root_of
    outside, root, dest_root = False, root_of(resolved), ""
    if not root:
        if _spelled_inside(target, project_roots()):
            return PrepareResult(None, True,
                                 "未写入：目标路径经符号链接/junction 解析后超出当前工作区，拒绝写入")
        # 项目外的新建 / 改写：必须是用户在确认卡上批准过的这个路径（确认卡记、这里取走，一次一用）。
        # 删除 / 移动不走这条，仍然只限项目里
        from .tools_common import take_outside_approval
        if kind != KIND_WRITE or not take_outside_approval(resolved):
            return PrepareResult(None, True, f"未写入：{target} 不在当前项目（{workspace}）里，拒绝写入")
        outside = True

    existed_now = os.path.lexists(resolved)
    if kind in (KIND_DELETE, KIND_MOVE):
        if not existed_now:
            return PrepareResult(None, True,
                                 "未执行：目标已不存在（可能被外部删除或移动），请重新确认后再试")
        if kind == KIND_MOVE:
            if not dest:
                return PrepareResult(None, True, "未执行：移动缺少目标路径")
            try:
                dest_resolved = os.path.realpath(dest)
            except OSError as error:
                return PrepareResult(None, True, f"未执行：目标路径无法解析（{error}）")
            dest_root = root_of(dest_resolved)
            if not dest_root:
                return PrepareResult(None, True,
                                     "未执行：移动的目标路径超出当前工作区，拒绝移动")
            if os.path.lexists(dest_resolved):
                return PrepareResult(None, True,
                                     "未执行：目标位置已经有东西了（可能被外部创建），拒绝覆盖")
    fresh = None
    read_error = ""
    if existed_now:
        try:
            with open(resolved, "rb") as stream:
                fresh = stream.read()
        except OSError as error:
            read_error = str(error)

    # 写入前核对：与确认（diff 卡）时看到的原始字节比对。
    if expected_raw is not None:
        if expected_raw is NO_FILE:
            if existed_now:
                return PrepareResult(None, True,
                                     "未写入：写入前核对失败——确认时目标不存在，现在却出现了"
                                     "（可能被外部创建）。请重新确认后再试。")
        elif fresh is None:
            return PrepareResult(None, True,
                                 f"未写入：写入前核对失败——目标当前无法读取（{read_error}），"
                                 "无法确认未被外部修改。")
        elif fresh != expected_raw:
            return PrepareResult(None, True,
                                 "未写入：写入前核对失败——目标文件在确认期间被外部修改"
                                 "（可能是您或其它程序改动了它）。请重新读取文件后重试。")

    record = {
        "version": RECORD_VERSION,
        "checkpoint_id": run_records.new_id("fh"),
        "session_id": operation.session_id,
        "run_id": operation.run_id,
        "task_id": getattr(operation, "task_id", "") or "",
        "operation_id": operation.operation_id,
        # 发起这一轮的用户消息：时间轴回退按它找出"这条消息之后"的文件改动
        "source_message_id": getattr(operation, "source_message_id", "") or "",
        "tool": tool,
        "workspace": workspace,
        "path": resolved,
        "outside": outside,          # 用户批准过的项目外写入：撤销时不按"在工作区里"核对
        # 实际落在哪个目录里：workspace 总是项目的根（撤销按它认是不是这个项目的），落在附加目录里时这里是那个附加目录
        "root": root,
        "dest_root": dest_root,
        "kind": kind,
        "dest": os.path.realpath(dest) if (kind == KIND_MOVE and dest) else "",
        "pre": {"existed": False, "sha256": "", "size": 0, "blob": "", "read_error": ""},
        "post": {"sha256": "", "size": None},
        "phase": PHASE_PREPARED,
        "reason": "",
        "created_at": _now(),
        "completed_at": "",
        "undo": {"at": "", "result": "", "detail": "", "restored_sha256": ""},
    }

    with _LOCK:
        if existed_now and fresh is None:
            # 存在但读不了：与"不存在"严格区分，记录读失败原因，明确不可撤销。
            record["pre"] = {"existed": True, "sha256": "", "size": None,
                             "blob": "", "read_error": read_error}
            record["phase"] = PHASE_BACKUP_FAILED
            record["reason"] = f"写前内容读取失败：{read_error}"
            saved = _persist(record)
            if not saved:
                return PrepareResult(None, False, "恢复记录写盘失败，本次改动不可撤销")
            return PrepareResult(record, False, record["reason"])

        if existed_now:
            if kind == KIND_MOVE:
                # 移动只挪位置、不改内容：撤销是把 dest 的文件挪回原路径，靠指纹核对即可。
                # 文件本身就在 dest，再存一份整份字节备份纯属冗余，还会反过来卡住撤销
                # （备份缺失就拒绝），所以移动只记指纹 + 大小，不落 .bin。
                record["pre"] = {"existed": True, "sha256": _sha(fresh), "size": len(fresh),
                                 "blob": "", "read_error": ""}
            else:
                ok, error = _write_blob(record["checkpoint_id"], fresh)
                if not ok:
                    return PrepareResult(None, False, f"写前备份保存失败（{error}），本次改动不可撤销")
                record["pre"] = {"existed": True, "sha256": _sha(fresh), "size": len(fresh),
                                 "blob": _blob_name(record["checkpoint_id"]), "read_error": ""}
        if not _persist(record):
            if existed_now and record["pre"].get("blob"):
                try:
                    os.unlink(_blob_path(record["checkpoint_id"]))
                except OSError:
                    pass
            return PrepareResult(None, False, "恢复记录写盘失败，本次改动不可撤销")
        _prune_locked()
        return PrepareResult(record, False, "")


def _read_bytes_now(path):
    """读当前原始字节。返回 (bytes|None, 错误)；读失败不当成空或不存在。"""
    try:
        with open(path, "rb") as stream:
            return stream.read(), ""
    except OSError as error:
        return None, str(error)


def complete_write(record, *, expected_bytes=None) -> tuple:
    """写入完成后调用：把**本次操作预期的完整写后内容**定格为写后版本，读回磁盘仅用于核对。

    - `expected_bytes` 是本次操作的预期完整文件内容：覆盖/编辑 = 新文本编码；
      追加 = 写前备份原文 + 追加字节（新建文件 = 追加字节本身）。写后指纹取自它，
      而不是读回磁盘的现状——AI 写完之后、定格之前用户/外部程序又写了内容，
      那是外部修改，绝不认领成"本次写入版本"（否则撤销会覆盖外部内容）。
    - 读回核对：磁盘现状与预期内容一致 → `undoable`；不一致（并发写入 / 部分写入）
      或读不回 → `post_failed`，明确不可撤销，写前材料保留。
    - `expected_bytes=None`（预期写后内容未知，如无备份的追加）→ 直接 `post_failed`。

    返回 (是否可撤销, 原因)。
    """
    if not record:
        return False, "没有恢复记录"
    checkpoint_id = record.get("checkpoint_id") or ""
    with _LOCK:
        current, error = _load_record(checkpoint_id)
        if current is None:
            record["phase"] = PHASE_POST_FAILED
            record["reason"] = error
            return False, f"恢复记录已无法读取（{error}），本次改动不可撤销"
        if current.get("phase") != PHASE_PREPARED:
            return False, (f"恢复记录状态为 {current.get('phase')}（写前材料不完整），"
                           "本次改动不可撤销")
        current["completed_at"] = _now()
        if expected_bytes is None:
            current["phase"] = PHASE_POST_FAILED
            current["reason"] = "写后版本未知（未取得本次操作的预期完整内容），本次改动不可撤销"
        else:
            expected = _sha(expected_bytes)
            current["post"] = {"sha256": expected, "size": len(expected_bytes)}
            readback, read_error = _read_bytes_now(current["path"])
            if readback is None:
                current["phase"] = PHASE_POST_FAILED
                current["reason"] = (f"写后核对失败：磁盘现状无法读取（{read_error}），"
                                     "本次改动不可撤销")
            elif _sha(readback) != expected:
                current["phase"] = PHASE_POST_FAILED
                current["reason"] = ("写后核对不一致：磁盘现状与本次写入的预期内容不同"
                                     "（可能有并发写入），不认领外部修改，本次改动不可撤销")
            else:
                current["phase"] = PHASE_UNDOABLE
                current["reason"] = ""
        if not _persist(current):
            record.update(current)
            return False, "写后记录保存失败，本次改动不可撤销"
        record.update(current)
        _prune_locked()
        return current["phase"] == PHASE_UNDOABLE, current["reason"]


def adopt_hook_rewrite(path: str, before: bytes, after: bytes) -> bool:
    """「改完文件后」的钩子（格式化）又改了刚写好的文件：把这次写入的写后版本改认成钩子改完的样子。

    不认的话撤销时核对写后指纹对不上，会说「文件在本次写入之后又被修改」而拒绝——可那正是这次
    写入自带的一步。只在稳妥时认：这个路径最新的一条记录是可撤销的写入、它的写后指纹恰好等于
    钩子运行前的磁盘内容（就是刚写完那份）。别的情况（记录不对应、之后还有操作）一律不动。
    撤销仍恢复写前的内容，钩子的格式化跟着这次写入一起撤掉。返回是否改认了。"""
    want = _norm(path)
    before_sha, after_sha = _sha(before), _sha(after)
    with _LOCK:
        latest, latest_key = None, ""
        for _cid, record, _error in _scan_records():
            if record is None or _norm(record.get("path")) != want:
                continue
            key = record.get("created_at") or ""
            if latest is None or key >= latest_key:
                latest, latest_key = record, key
        if latest is None or latest.get("phase") != PHASE_UNDOABLE:
            return False
        # 删除 / 移动的记录没有写后指纹（空串），对不上：这一条同时挡掉了它们
        if ((latest.get("post") or {}).get("sha256") or "") != before_sha:
            return False
        latest["post"] = {"sha256": after_sha, "size": len(after)}
        latest["post_adopted_from_hook"] = before_sha
        return _persist(latest)


def _finalize(record, *, ok: bool, reason: str) -> tuple:
    """删除/移动完成后的定格：与 complete_write 同一套纪律（锁内重载、只认 prepared、
    原子落盘、淘汰），只是"写后状态"由调用方核对好再传进来。"""
    if not record:
        return False, "没有恢复记录"
    with _LOCK:
        current, error = _load_record(record.get("checkpoint_id") or "")
        if current is None:
            record["phase"] = PHASE_POST_FAILED
            record["reason"] = error
            return False, f"恢复记录已无法读取（{error}），本次改动不可撤销"
        if current.get("phase") != PHASE_PREPARED:
            return False, (f"恢复记录状态为 {current.get('phase')}（写前材料不完整），"
                           "本次改动不可撤销")
        current["completed_at"] = _now()
        current["phase"] = PHASE_UNDOABLE if ok else PHASE_POST_FAILED
        current["reason"] = "" if ok else reason
        if not _persist(current):
            record.update(current)
            return False, "写后记录保存失败，本次改动不可撤销"
        record.update(current)
        _prune_locked()
        return ok, current["reason"]


def complete_delete(record) -> tuple:
    """删除完成后定格：原路径必须**确实不存在**了。还在（删除实际没生效 / 又被外部
    创建）→ post_failed，不认领现场，明确不可撤销。返回 (是否可撤销, 原因)。"""
    path = (record or {}).get("path") or ""
    if os.path.lexists(path):
        return _finalize(record, ok=False,
                         reason="删除后核对失败：原路径仍然存在，本次改动不可撤销")
    return _finalize(record, ok=True, reason="")


def complete_move(record) -> tuple:
    """移动完成后定格：原路径必须不存在，且新位置的内容与写前指纹一致（移动只记指纹、
    不落整份备份，文件本身就在 dest）。任一条不成立 → post_failed（不认领外部改动）。
    返回 (是否可撤销, 原因)。"""
    if not record:
        return False, "没有恢复记录"
    path, dest = record.get("path") or "", record.get("dest") or ""
    if os.path.lexists(path):
        return _finalize(record, ok=False,
                         reason="移动后核对失败：原路径仍然存在，本次改动不可撤销")
    moved, error = _read_bytes_now(dest)
    if moved is None:
        return _finalize(record, ok=False,
                         reason=f"移动后核对失败：新位置无法读取（{error}），本次改动不可撤销")
    if _sha(moved) != ((record.get("pre") or {}).get("sha256") or ""):
        return _finalize(record, ok=False,
                         reason="移动后核对不一致：新位置内容与移动前不同（可能有并发写入），"
                                "不认领外部修改，本次改动不可撤销")
    return _finalize(record, ok=True, reason="")


# ══════════════════════════════════════════════════════════════
# 查询 / 预检 / 执行
# ══════════════════════════════════════════════════════════════

def _summary(record) -> dict:
    return {
        "checkpoint_id": record["checkpoint_id"],
        "session_id": record["session_id"],
        "run_id": record["run_id"],
        "task_id": record.get("task_id") or "",
        "operation_id": record["operation_id"],
        "source_message_id": record.get("source_message_id") or "",
        "tool": record["tool"],
        "workspace": record["workspace"],
        "path": record["path"],
        "kind": record.get("kind") or KIND_WRITE,
        "dest": record.get("dest") or "",
        "phase": record["phase"],
        "reason": record.get("reason") or "",
        "created_at": record.get("created_at") or "",
        "completed_at": record.get("completed_at") or "",
        "pre": dict(record.get("pre") or {}),
        "post": dict(record.get("post") or {}),
    }


def session_baseline(session_id: str, workspace: str, path: str):
    """这个会话里 AI **第一次**写这个文件之前它是什么样——给非 Git 项目"看改动"用，不参与撤销。

    返回 (原始字节或 None, 是否有可信的改前状态)：
      (bytes, True)  第一次写之前文件存在，备份完好；
      (None, True)   第一次写之前文件不存在（是 AI 新建的）；
      (None, False)  没有这个文件的记录，或第一条记录的写前材料不完整 / 已损坏。
    只取第一条：之后的记录说明不了更早的样子，拿它当基线会把前面的改动藏掉。
    """
    if not session_id:
        return None, False
    want_ws, want_path = _norm(workspace), _norm(path)
    first, first_key = None, None
    with _LOCK:
        for _cid, record, _error in _scan_records():
            if record is None or record["session_id"] != session_id:
                continue
            if _norm(record.get("workspace")) != want_ws or _norm(record.get("path")) != want_path:
                continue
            key = record.get("created_at") or ""
            if first is None or key < first_key:
                first, first_key = record, key
        if first is None:
            return None, False
        pre = first.get("pre") or {}
        if pre.get("existed") is False and not pre.get("read_error"):
            return None, True
        data, _error = _read_blob(first)
        return (data, True) if data is not None else (None, False)


def latest_undoable(session_id: str, workspace: str):
    """(session, workspace) 下最近一条材料齐全的可撤销记录摘要；没有则 None。

    只查询指定会话与指定实际工作区——不取全局栈顶，避免误撤其它会话的改动。
    """
    if not session_id:
        return None
    want = _norm(workspace)
    best = None
    best_key = ""
    with _LOCK:
        for _cid, record, _error in _scan_records():
            if record is None or record["phase"] not in (PHASE_UNDOABLE, PHASE_UNDO_FAILED):
                continue
            if record["session_id"] != session_id:
                continue
            if _norm(record.get("workspace")) != want:
                continue
            if not _materials_present(record):
                continue
            key = record.get("completed_at") or record.get("created_at") or ""
            if key >= best_key:
                best, best_key = record, key
    return _summary(best) if best is not None else None


def _read_current(record):
    """读目标当前原始字节。返回 (bytes|None, existed, 错误)。读失败不当成不存在。"""
    path = record["path"]
    if not os.path.lexists(path):
        return None, False, ""
    try:
        with open(path, "rb") as stream:
            return stream.read(), True, ""
    except OSError as error:
        return None, True, str(error)


def _later_unresolved_records(record):
    """同工作区同一路径上、晚于该记录且**尚未撤销**的操作（任何非 undone 阶段）。

    当前内容与写后指纹一致不能证明版本链完整：v0→v1→v2→v1 之后请求撤销第一次
    操作，指纹恰好吻合但中间还有两次未撤销的修改——必须核对后续记录，不完整就拒绝。

    移动动两个路径，两侧都要查：挪走之后有人在新位置写了东西，或者有人在原位置
    新建了文件，都不能直接挪回去覆盖。
    """
    want_workspace = _norm(record.get("workspace"))
    want_paths = {_norm(record.get("path"))}
    if record.get("dest"):
        want_paths.add(_norm(record["dest"]))
    key = record.get("created_at") or ""
    out = []
    for _cid, other, _error in _scan_records():
        if other is None or other.get("checkpoint_id") == record.get("checkpoint_id"):
            continue
        if other.get("phase") == PHASE_UNDONE:
            continue
        if _norm(other.get("workspace")) != want_workspace:
            continue
        other_paths = {_norm(other.get("path"))}
        if other.get("dest"):
            other_paths.add(_norm(other["dest"]))
        if not (other_paths & want_paths):
            continue
        if (other.get("created_at") or "") > key:
            out.append(other)
    return out


def _assess(record, load_error, session_id, workspace) -> dict:
    """预检核心：核对归属、现场、材料，输出结构化状态与差异信息。"""
    base = {
        "checkpoint_id": record["checkpoint_id"] if record else "",
        "status": ST_UNSUPPORTED,
        "reason": "",
        "record": _summary(record) if record else None,
        "diff": {},
        "path": record["path"] if record else "",
        "tool": record["tool"] if record else "",
    }

    def _fail(status, reason):
        base["status"] = status
        base["reason"] = reason
        return base

    if record is None:
        status = ST_NOT_FOUND if load_error == "恢复记录不存在" else ST_UNSUPPORTED
        return _fail(status, load_error or "恢复记录不可用")
    if session_id and record["session_id"] != session_id:
        return _fail(ST_UNSUPPORTED, "该恢复记录属于其它会话，不能在本会话撤销")
    if workspace and _norm(record.get("workspace")) != _norm(workspace):
        return _fail(ST_UNSUPPORTED, "该恢复记录属于其它工作区，不能在当前工作区撤销")
    if record["phase"] == PHASE_PREPARED:
        return _fail(ST_UNSUPPORTED, "写入未确认完成（写后版本未记录），没有可安全恢复的完整证据")
    if record["phase"] == PHASE_POST_FAILED:
        return _fail(ST_UNSUPPORTED, "写后版本未能可靠记录，无法核对现场：" + (record.get("reason") or ""))
    if record["phase"] == PHASE_BACKUP_FAILED:
        return _fail(ST_UNSUPPORTED, "写前材料不完整：" + (record.get("reason") or ""))
    if record["phase"] == PHASE_UNDONE:
        return _fail(ST_UNSUPPORTED, "该次改动已经撤销过")

    path = record["path"]
    try:
        if _norm(os.path.realpath(path)) != _norm(path):
            return _fail(ST_UNSUPPORTED,
                         "目标路径的符号链接/junction 结构已改变，恢复目标不可靠")
    except OSError as error:
        return _fail(ST_UNSUPPORTED, f"目标路径无法解析（{error}）")
    if os.path.islink(path):
        return _fail(ST_UNSUPPORTED, "目标已变成符号链接，拒绝按旧记录覆盖")
    if not record.get("outside") and not _inside(path, record.get("root") or record.get("workspace") or ""):
        return _fail(ST_UNSUPPORTED, "目标路径已不在记录的工作区内")

    current, current_existed, read_error = _read_current(record)
    post_sha = (record.get("post") or {}).get("sha256") or ""
    pre = record.get("pre") or {}
    diff = {
        "target": path,
        "pre_exists": bool(pre.get("existed")),
        "current_exists": current_existed,
        "pre_sha256": pre.get("sha256") or "",
        "expected_post_sha256": post_sha,
        "current_sha256": _sha(current) if current is not None else "",
        "pre_size": pre.get("size"),
        "current_size": len(current) if current is not None else None,
        "blob_path": _blob_path(record["checkpoint_id"]) if pre.get("blob") else "",
    }
    base["diff"] = diff

    if (record.get("kind") or KIND_WRITE) != KIND_WRITE:
        return _assess_path_op(record, base, current_existed)

    if current_existed and current is None:
        return _fail(ST_UNSUPPORTED,
                     f"无法读取目标当前内容进行核对（{read_error}）；恢复材料已保留")
    if pre.get("existed"):
        blob, blob_error = _read_blob(record)
        if blob is None:
            return _fail(ST_UNSUPPORTED, f"恢复材料不可用：{blob_error}")
        if not current_existed:
            return _fail(ST_CONFLICT,
                         "目标文件已被外部删除；恢复会重新创建它，已拒绝以保留您的删除决定")
        if diff["current_sha256"] != post_sha:
            return _fail(ST_CONFLICT,
                         "文件在本次写入之后又被修改（当前内容与写后版本不一致）；"
                         "已拒绝恢复以保留后来的修改")
    else:
        if not current_existed:
            base["reason"] = "文件已不存在，无需恢复（执行时按已完成撤销处理）"
        elif diff["current_sha256"] != post_sha:
            return _fail(ST_CONFLICT,
                         "文件在本次写入之后又被修改（当前内容与写后版本不一致）；"
                         "已拒绝删除以保留后来的修改")
    # 版本链核对：后续还有未撤销的操作时，即使当前内容与写后指纹一致也拒绝——
    # 撤销必须按可靠的版本关系逐次进行，不能跳过中间修改。
    later = _later_unresolved_records(record)
    if later:
        return _fail(ST_UNSUPPORTED,
                     f"版本链不完整：此操作之后同一路径还有 {len(later)} 次未撤销的记录"
                     "操作，必须先撤销最近的一次")
    if record["phase"] == PHASE_UNDO_FAILED:
        base["reason"] = "上次撤销尝试失败，材料完整可重试：" + (record.get("reason") or "")
    else:
        base["reason"] = "现场核对通过：当前内容与本次写入版本一致"
    base["status"] = ST_RESTORABLE
    return base


def _assess_path_op(record, base, current_existed) -> dict:
    """删除 / 移动的现场核对：写后状态是"原路径不存在"，恢复就是把文件放回去。

    与改内容反过来：原路径**又出现东西**才是冲突（不能覆盖别人的新建），
    移动还要求新位置的内容仍与移动前逐字节一致。
    """
    def _fail(status, reason):
        base["status"] = status
        base["reason"] = reason
        return base

    pre = record.get("pre") or {}
    is_move = record.get("kind") == KIND_MOVE
    if not is_move:
        # 删除的恢复材料就是写前备份；移动的材料是 dest 处的文件本身（下面按指纹核对），
        # 不需要整份备份——备份缺失不该卡住移动撤销。
        blob, blob_error = _read_blob(record)
        if blob is None:
            return _fail(ST_UNSUPPORTED, f"恢复材料不可用：{blob_error}")
    if current_existed:
        return _fail(ST_CONFLICT,
                     "原路径又出现了文件（可能是您或其它程序新建的）；已拒绝覆盖以保留它")
    if is_move:
        dest = record.get("dest") or ""
        if os.path.islink(dest) or not _inside(dest, record.get("dest_root") or record.get("workspace") or ""):
            return _fail(ST_UNSUPPORTED, "新位置已变成符号链接或移出工作区，恢复目标不可靠")
        if not os.path.lexists(dest):
            return _fail(ST_CONFLICT, "新位置的文件已不存在（被外部删除或移动）；已拒绝撤销")
        moved, error = _read_bytes_now(dest)
        if moved is None:
            return _fail(ST_UNSUPPORTED,
                         f"无法读取新位置的内容进行核对（{error}）；恢复材料已保留")
        if _sha(moved) != (pre.get("sha256") or ""):
            return _fail(ST_CONFLICT,
                         "文件移动之后又被修改（新位置内容与移动前不一致）；"
                         "已拒绝恢复以保留后来的修改")
        base["diff"]["dest"] = dest
        base["diff"]["dest_sha256"] = _sha(moved)
    later = _later_unresolved_records(record)
    if later:
        return _fail(ST_UNSUPPORTED,
                     f"版本链不完整：此操作之后相关路径还有 {len(later)} 次未撤销的记录"
                     "操作，必须先撤销最近的一次")
    if record["phase"] == PHASE_UNDO_FAILED:
        base["reason"] = "上次撤销尝试失败，材料完整可重试：" + (record.get("reason") or "")
    else:
        base["reason"] = "现场核对通过：原路径为空，恢复材料完好"
    base["status"] = ST_RESTORABLE
    return base


def precheck(record_id: str, *, session_id=None, workspace=None) -> dict:
    """结构化撤销预检：restorable / conflict / unsupported / not_found + 原因与差异信息。"""
    with _LOCK:
        record, load_error = _load_record(record_id)
        return _assess(record, load_error, session_id, workspace)


def execute_undo(record_id: str, *, session_id: str, workspace: str) -> dict:
    """执行撤销：锁内**重新**做全套核对（预检之后文件可能又被改过），然后恢复。

    - 原本存在的文件 → 原始字节原子写回，恢复后按指纹校验；
    - 原本不存在的文件 → 仅当当前内容仍是本次操作的产物（指纹一致）才删除；
    - 删除（kind=delete）→ 原始字节写回原路径；
    - 移动（kind=move）→ 从新位置移回原路径；
      这两类的"写后状态"是原路径不存在，原路径又出现东西时预检先判冲突，绝不覆盖；
    - 任何失败都保留恢复材料并把记录标为 undo_failed，可重试；
    - 只动目标文件本身：不碰 Git index / 分支 / stash，不做整项目 reset。

    结果字段把「文件已经改变」与「恢复校验成功」**分开**：`changed=True` 表示
    目标文件内容已因本次恢复发生改变（os.replace 原子完成即成立，即使随后的
    读回校验失败）——调用方必须据此作废旧验证结论；`verified` 只说明读回核对
    是否完成并一致，绝不反过来否定 `changed`。

    返回 dict：status / changed / verified / restored / record_saved / reason 分开
    ——文件恢复成功而记录保存失败时，两者分别报告，不用一句"撤销成功"掩盖。
    """
    result = {
        "checkpoint_id": record_id, "path": "", "tool": "", "workspace": "",
        "status": ST_UNSUPPORTED, "changed": False, "verified": None,
        "restored": False, "record_saved": False,
        "reason": "",
    }
    with _LOCK:
        record, load_error = _load_record(record_id)
        assessment = _assess(record, load_error, session_id, workspace)
        result["status"] = assessment["status"]
        result["path"] = assessment["path"]
        result["tool"] = assessment["tool"]
        result["reason"] = assessment["reason"]
        if record is not None:
            result["workspace"] = record.get("workspace") or ""
        if assessment["status"] != ST_RESTORABLE or record is None:
            result["record_saved"] = True      # 无需写记录：材料原样保留
            return result

        pre = record.get("pre") or {}
        detail = ""
        restored_sha = ""
        if (record.get("kind") or KIND_WRITE) == KIND_MOVE:
            try:
                os.makedirs(os.path.dirname(record["path"]) or ".", exist_ok=True)
                shutil.move(record["dest"], record["path"])
            except (OSError, shutil.Error) as error:
                return _mark_undo_failed(record, result, f"移回原路径失败：{error}")
            result["changed"] = True
            readback, read_error = _read_bytes_now(record["path"])
            if readback is not None and _sha(readback) == (pre.get("sha256") or ""):
                result["verified"] = True
                detail = f"已移回原路径（{len(readback)} 字节）"
            else:
                result["verified"] = False
                detail = ("已移回原路径，但恢复后读回校验未完成"
                          f"（{read_error or '内容不一致'}）")
            restored_sha = pre.get("sha256") or ""
        elif pre.get("existed"):
            data, blob_error = _read_blob(record)
            if data is None:
                return _mark_undo_failed(record, result, f"恢复材料不可用：{blob_error}")
            try:
                os.makedirs(os.path.dirname(record["path"]) or ".", exist_ok=True)
                _atomic_write_bytes(record["path"], data)
            except OSError as error:
                return _mark_undo_failed(record, result, f"恢复写入失败：{error}")
            # 原子替换已完成：文件已经是写前内容，`changed` 在此成立且不因
            # 读回校验的成败而改变（校验只影响 verified）。
            result["changed"] = True
            readback, read_error = _read_bytes_now(record["path"])
            if readback is not None and _sha(readback) == (pre.get("sha256") or ""):
                result["verified"] = True
                detail = f"已恢复写前内容（{len(data)} 字节）"
            else:
                result["verified"] = False
                detail = (f"已恢复写前内容（{len(data)} 字节），"
                          f"但恢复后读回校验未完成（{read_error or '内容不一致'}）")
            restored_sha = pre.get("sha256") or ""
        else:
            current, existed, read_error = _read_current(record)
            if existed and current is None:
                return _mark_undo_failed(record, result, f"无法读取目标（{read_error}），已保留现场")
            if existed:
                try:
                    os.remove(record["path"])
                except OSError as error:
                    return _mark_undo_failed(record, result, f"删除本次新建的文件失败：{error}")
                result["changed"] = True
                result["verified"] = True
                detail = "已删除本次新建的文件"
            else:
                detail = "文件已不存在，无需恢复"
            restored_sha = (record.get("post") or {}).get("sha256") or ""

        record["phase"] = PHASE_UNDONE
        record["undo"] = {"at": _now(),
                          "result": "ok" if result["verified"] else "unverified",
                          "detail": detail, "restored_sha256": restored_sha}
        saved = _persist(record)
        result["status"] = "ok"
        result["restored"] = result["changed"]
        result["record_saved"] = saved
        if not saved:
            result["reason"] = detail + "；但撤销记录保存失败（下次启动将无法确认它已撤销）"
        else:
            result["reason"] = detail
        return result


def _mark_undo_failed(record, result, reason: str) -> dict:
    record["phase"] = PHASE_UNDO_FAILED
    record["reason"] = reason
    record["undo"] = {"at": _now(), "result": "failed", "detail": reason,
                      "restored_sha256": ""}
    saved = _persist(record)
    result["status"] = "error"
    result["record_saved"] = saved
    result["reason"] = reason + ("；恢复材料已保留，可重试" if saved else
                                 "；恢复材料已保留（撤销记录保存失败）")
    return result


def apply_undo_to_session(sess, undo_result) -> dict:
    """恢复成功后的会话侧簿记（撤销按钮与本模块的测试共用同一份实现）：

    - 作废受影响的当前测试 / 检查 / diff 结论（`verification.mark_dirty`）；
    - 把这次恢复接入待验证义务并随之保留；
    - 可靠保存会话快照，**保存结果单独返回**——文件恢复成功而保存失败时，
      两个事实分别报告，不用一句"撤销成功"掩盖。

    必须在 `_LOCK` 之外调用（内部会拿 memory 的保存锁）。返回：
    `{"verification_noted", "verification_error", "saved", "save_error"}`。
    """
    out = {"verification_noted": False, "verification_error": "",
           "saved": None, "save_error": ""}
    # 只有目标文件**确实改变了**才需要作废旧验证结论；恢复校验失败不能否定
    # changed（os.replace 原子完成即已改变），同样要接入义务。
    if not undo_result.get("changed"):
        return out
    path = undo_result.get("path") or ""
    workspace = undo_result.get("workspace") or ""
    try:
        from .verification import mark_dirty
        try:
            rel = os.path.relpath(path, workspace).replace("\\", "/") if workspace else path
        except ValueError:
            rel = path
        mark_dirty(getattr(sess, "verification", None) or {}, rel, abs_path=path)
        run_records.refresh_pending_verification(sess)
        out["verification_noted"] = True
    except Exception as error:
        out["verification_error"] = str(error)[:200]
    try:
        from . import memory
        save = memory.save_session_report(session=sess)
        out["saved"] = bool(getattr(save, "fully_saved", False))
        out["save_body_written"] = bool(getattr(save, "body_written", False))
        if getattr(save, "error", None) is not None:
            out["save_error"] = str(save.error)[:200]
    except Exception as error:
        out["saved"] = False
        out["save_error"] = str(error)[:200]
    return out


# ══════════════════════════════════════════════════════════════
# 时间轴回退：回到某条用户消息时，把它之后的文件改动一起恢复
# ══════════════════════════════════════════════════════════════

_UNREADABLE = "?"            # 现场读不出来：既不是"不存在"，也说不出指纹


def _disk_state(path):
    """路径现在的状态：None = 不存在，_UNREADABLE = 读不了，其余为内容指纹。"""
    if not os.path.lexists(path):
        return None
    try:
        with open(path, "rb") as stream:
            return _sha(stream.read())
    except OSError:
        return _UNREADABLE


def _post_state(record):
    """这条操作做完之后，它动过的路径应该是什么样：{路径: 状态}（状态同 _disk_state）。"""
    kind = record.get("kind") or KIND_WRITE
    pre_sha = (record.get("pre") or {}).get("sha256") or ""
    if kind == KIND_DELETE:
        return {_norm(record["path"]): None}
    if kind == KIND_MOVE:
        return {_norm(record["path"]): None, _norm(record["dest"]): pre_sha}
    return {_norm(record["path"]): (record.get("post") or {}).get("sha256") or ""}


def _pre_state(record):
    """撤销这条操作之后，它动过的路径会回到什么样。"""
    kind = record.get("kind") or KIND_WRITE
    pre = record.get("pre") or {}
    before = pre.get("sha256") if pre.get("existed") else None
    if kind == KIND_MOVE:
        return {_norm(record["path"]): before, _norm(record["dest"]): None}
    return {_norm(record["path"]): before}


def plan_rewind(session_id: str, workspace: str, message_ids) -> dict:
    """回退到某条用户消息之前，要恢复哪些文件改动、能不能恢复。**只读，不改任何文件。**

    message_ids：要回退掉的那些用户消息（回退点那条及之后）的 lingxi_message_id。
    只认本会话、本工作区、来源消息在其中的记录。按从新到旧的顺序在内存里推演一遍：
    每一步都要求路径的现状正好是这条操作做完的样子——中途被外部改过、或者后面还有
    别的会话 / 别处没撤销的改动压着，就列进 conflicts，整体不执行（不做半截恢复）。

    返回 {"records": [从新到旧的摘要], "conflicts": [{"path", "reason"}],
          "skipped": [{"path", "reason"}]}。
    skipped 是这些消息里本来就没法撤销的改动（写入没定格、备份失败、材料缺失），
    回退时照实告诉用户，不挡住其余可恢复的部分。
    """
    out = {"records": [], "conflicts": [], "skipped": []}
    ids = {m for m in (message_ids or ()) if isinstance(m, str) and m}
    if not session_id or not ids:
        return out
    want_ws = _norm(workspace)
    with _LOCK:
        mine, others = [], []
        for _cid, record, _error in _scan_records():
            if record is None or _norm(record.get("workspace")) != want_ws:
                continue
            if record.get("phase") == PHASE_UNDONE:
                continue
            if record.get("session_id") == session_id and record.get("source_message_id") in ids:
                mine.append(record)
            else:
                others.append(record)
        mine.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        for stone in _read_tombstones():
            if stone["session_id"] == session_id and stone["source_message_id"] in ids \
                    and _norm(stone.get("workspace") or workspace) == want_ws:
                out["conflicts"].append({
                    "path": stone["path"],
                    "reason": "这期间有一次改动的恢复材料已被清理（撤销记录有数量上限），没法完整恢复"})
        candidates = []
        for record in mine:
            if record["phase"] not in (PHASE_UNDOABLE, PHASE_UNDO_FAILED) \
                    or not _materials_present(record):
                out["skipped"].append({"path": record["path"],
                                       "reason": "这次改动没有完整的恢复材料，无法自动恢复"})
                continue
            candidates.append(record)
        if not candidates:
            return out
        # 回退范围之外、但比最早一条候选还晚、又动了同一路径的改动：不能越过它恢复
        oldest = candidates[-1].get("created_at") or ""
        touched = set()
        for record in candidates:
            touched |= set(_post_state(record))
        for other in others + [r for r in mine if r not in candidates]:
            if (other.get("created_at") or "") <= oldest:
                continue
            paths = {_norm(other.get("path"))}
            if other.get("dest"):
                paths.add(_norm(other["dest"]))
            hit = paths & touched
            if hit:
                reason = ("这条消息之后有一次没法自动恢复的改动压在上面" if other in mine
                          else "之后还有不在这次回退范围里的改动（比如其它会话）")
                out["conflicts"].append({"path": sorted(hit)[0], "reason": reason})
        # 从新到旧推演：每条操作撤销前，路径现状必须正好是它做完后的样子
        state = {}
        for record in candidates:
            for path, expected in _post_state(record).items():
                current = state[path] if path in state else _disk_state(path)
                if current != expected:
                    why = ("现在读不了" if current == _UNREADABLE else
                           "已被删除" if current is None else "之后被外部改过")
                    out["conflicts"].append({"path": path, "reason": f"文件{why}，和 AI 改完时不一致"})
            state.update(_pre_state(record))
            out["records"].append(_summary(record))
    return out


def rewind_files(plan: dict, *, session_id: str, workspace: str) -> dict:
    """按 plan_rewind 给出的顺序（从新到旧）逐条撤销。每条都走 execute_undo 的全套锁内复核；
    任何一条没成功就停下，不再往更早的改动走（否则会在没撤干净的新改动上叠旧内容）。

    返回 {"results": [每条 execute_undo 的结果], "stopped": 停下的原因或 ""}。
    调用方对 changed 的结果做会话簿记（apply_undo_to_session）。
    """
    results, stopped = [], ""
    if plan.get("conflicts"):
        return {"results": results, "stopped": "有冲突，未执行"}
    for summary in plan.get("records") or []:
        result = execute_undo(summary["checkpoint_id"], session_id=session_id, workspace=workspace)
        results.append(result)
        if result.get("status") != "ok":
            stopped = result.get("reason") or "恢复失败"
            break
    return {"results": results, "stopped": stopped}


# ══════════════════════════════════════════════════════════════
# 生命周期
# ══════════════════════════════════════════════════════════════

def discard_session(session_id: str) -> None:
    """删除某会话的全部恢复记录（delete_session 钩子）。只删我们自己的记录文件，
    不碰用户文件、不碰 Git。"""
    if not session_id:
        return
    with _LOCK:
        for cid, record, _error in _scan_records():
            if record is not None and record.get("session_id") == session_id:
                for path in (_record_path(cid), _blob_path(cid)):
                    try:
                        if os.path.exists(path):
                            os.remove(path)
                    except OSError as error:
                        logger.warning(f"删除恢复记录失败 {path}: {error}")
        stones = _read_tombstones()
        kept = [t for t in stones if t.get("session_id") != session_id]
        if len(kept) != len(stones):
            _write_tombstones(kept)


def _undoable_key(record):
    key = record.get("completed_at") or record.get("created_at") or ""
    return key if isinstance(key, str) else ""


def _is_latest_undoable_for_its_session(record, all_records) -> bool:
    """是不是 (session, workspace) 下最新的可撤销记录——撤销按钮只消费这一条，
    淘汰时必须保住它。更旧的可撤销记录随容量淘汰（撤销能力退化为最近约
    MAX_RECORDS 条操作，与旧 checkpoint 的栈上限同一取舍）。"""
    if record["phase"] not in (PHASE_UNDOABLE, PHASE_UNDO_FAILED):
        return False
    want_session = record.get("session_id")
    want_workspace = _norm(record.get("workspace"))
    for _cid, other, _error in all_records:
        if other is None or other is record:
            continue
        if (other.get("session_id") == want_session
                and _norm(other.get("workspace")) == want_workspace
                and other["phase"] in (PHASE_UNDOABLE, PHASE_UNDO_FAILED)
                and _undoable_key(other) > _undoable_key(record)):
            return False
    return True


def _prune_locked() -> None:
    """超出 MAX_RECORDS 时淘汰最旧的记录。保护：在途（prepared）与各
    (session, workspace, path) 最新的可撤销记录。只删自己的文件。"""
    try:
        all_records = _scan_records()
    except Exception as error:      # pragma: no cover - _scan 不抛，兜底
        logger.warning(f"扫描恢复记录失败: {error}")
        return
    excess = len(all_records) - MAX_RECORDS
    if excess <= 0:
        return
    candidates = [entry for entry in all_records if entry[1] is not None]
    candidates.sort(key=lambda entry: entry[1].get("created_at") or "")
    removed = 0
    tombstones = []
    for cid, record, _error in candidates:
        if removed >= excess:
            break
        if record["phase"] == PHASE_PREPARED:
            continue
        if _is_latest_undoable_for_its_session(record, all_records):
            continue
        if record.get("source_message_id") and record.get("phase") != PHASE_UNDONE:
            tombstones.append({"session_id": record["session_id"],
                               "source_message_id": record["source_message_id"],
                               "path": record["path"], "workspace": record.get("workspace") or ""})
        for path in (_record_path(cid), _blob_path(cid)):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError as error:
                logger.warning(f"淘汰恢复记录失败 {path}: {error}")
        removed += 1
    if tombstones:
        _write_tombstones(_read_tombstones() + tombstones)
