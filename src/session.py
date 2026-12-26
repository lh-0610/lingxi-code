"""会话级运行时状态容器 + 当前会话路由。

把原本散在 state.py 的"会话级"全局变量（chat_history / stop_flag / token 统计 /
compaction / plan / shell_cwd / 会话 id·title / remote 标记）收进 Session 对象，
为多会话并发打地基。

路由规则（current_session）：
- worker 线程跑某个会话的 agent_loop 时，会 bind_thread(session) 把自己绑到该会话；
  该线程里所有 state.X 访问都落到这个会话。
- 主线程（UI）/ 未绑定的线程：返回 active session（= 前台正在显示的会话）。

state.py 通过 property 把会话级字段代理到 current_session()，所以现有几十处
state.X / agent.X 读写代码无需改动，自动按"当前线程的当前会话"工作。这就是
"全局当前会话 → 线程当前会话"重构的核心。

注意：model 选择 / agent_mode(Plan·Act) 的会话级化在后续 Phase 接入，P1 它们仍是
state.py 的全局字段（行为与重构前完全等价）。
"""
import collections
import threading
import uuid
import weakref

from . import reasoning as _reasoning


# 会话级字段名 → 默认值工厂。state.py 的代理 property 依赖这份清单（单一事实源）。
# 用工厂（callable）而非字面量，避免可变默认值（list/dict）被多个会话共享同一对象。
_SESSION_FIELDS = {
    "chat_history": list,
    "current_session_id": lambda: None,
    "current_session_title": lambda: None,
    "stop_flag": lambda: False,
    "session_token_usage": lambda: {"input": 0, "output": 0, "total": 0},
    "run_ledger": lambda: None,
    "parent_run_ledger": lambda: None,
    "run_round_index": lambda: 0,
    "cache_prefix": lambda: None,
    "cache_last_usage": lambda: None,
    "cache_prefix_changed": lambda: False,
    "compaction": lambda: {"summary": "", "covered_upto": 0},
    # 已经折成存根的工具结果（tool_call_id，按回收先后）。回收会改写发给模型的前文，折过哪些
    # 必须记住、之后每轮照样折，前缀缓存才不会每轮都断（见 streaming._trim_tool_results）。
    # 随会话文件落盘：重开程序接着跑时，发出去的前缀和关掉之前一样。
    "evicted_tool_results": list,
    # 上下文溢出的"收紧档位"：provider 明确报告超窗时 +1，让下次的历史预算按 1/2^n 收缩，
    # 强制更狠的压缩后重发。不在成功后清零——溢出说明我们对该模型窗口的估算偏乐观，这个
    # 教训应当在本会话内保持，否则每轮都要重新撞一次墙、白付一个往返。
    "overflow_squeeze": lambda: 0,
    "current_plan": list,
    "task_ledger": lambda: {"files": {}, "commands": []},   # ← 新增，自动任务台账（M1）
    "shell_cwd": lambda: None,
    "remote_session": lambda: False,
    # streaming.py 用 state._last_text_only_image_warning 记"本会话本模型是否已就
    # 文本模型收到图片提示过一次"，也是会话级。
    "_last_text_only_image_warning": lambda: None,
    # model 选择 / Plan-Act 模式 / 思考开关 —— 会话级（用户决策）。切会话时跟随该会话；
    # 在某会话改 model 只影响它。默认值会被启动 / 新建会话的"继承当前"覆盖。
    "current_model_index": lambda: 0,
    "agent_mode": lambda: "act",
    # 执行时的放行规则（manual / accept_edits / auto / bypass，见 permission_modes.py）；
    # "计划"仍由 agent_mode=plan 表示
    "permission_mode": lambda: "manual",
    # 思考强度（off / low / high / max，见 reasoning.py）。旧的布尔 reasoning_enabled
    # 不再是存储字段，而是由它派生的视图（见下面的 property），随会话一起落盘。
    "reasoning_effort": lambda: _reasoning.DEFAULT,
    # 知识库(RAG)模式 —— 会话级：前台切知识库不影响正在后台跑的编码会话的工具绑定/拦截
    "rag_mode": lambda: False,
    # 验证状态（会话级）：编码任务完成闸门——确保 AI 在声称"已完成"前先验证。
    # 延迟 import 避免循环依赖（verification.py 不 import session）。
    "verification": lambda: __import__("src.verification", fromlist=["new_verification"]).new_verification(),
    # git worktree 隔离区路径（运行期临时状态；会话文件不持久化）
    "worktree": lambda: None,
    # 只读探索子代理（tools_explore.explore）用的运行期限制，不持久化：
    # allowed_tools 非空时模型只绑定、也只能调用这些工具；max_rounds 覆盖设置里的轮次上限；
    # system_prompt_override 非空时 get_system_prompt 直接返回它（streaming 每轮都会重渲染系统提示词）。
    "allowed_tools": lambda: None,
    "max_rounds": lambda: None,
    "system_prompt_override": lambda: None,
    # 按定义文件派出去的子 Agent（agent_defs.py）：接在系统提示最后的那一段，每轮重渲染时都要带上
    "agent_prompt": lambda: "",
    # 这次任务的代码地图（repo_map.build_task_map，每条新消息开跑前重算；运行期，不持久化）
    "task_map": lambda: "",
    # ── B03 运行记录（随会话 JSON 的 progress 持久化）──
    # 上一轮运行的记录：run_id / phase / outcome / 来源 / 证据。None = 本会话还没跑过。
    # phase 是"程序有没有收到本轮结果"，outcome 是"实际返回的 AgentResult"，两者不能互推。
    "last_run": lambda: None,
    # 尚未解决的验证义务：上一轮改了但没验证的文件、追踪不完整的原因。
    # 每轮开头 reset_verification 之后**重新填回**，否则未了义务会在每轮静默蒸发。
    "pending_verification": lambda: __import__(
        "src.run_records", fromlist=["empty_pending_verification"]
    ).empty_pending_verification(),
    # 最近一次工具边界提交的完成回执，以及一个有界的历史回执环。
    # 用来辨认"结果已落盘但 inflight 标记没清"——只看 revision 变大是不够的。
    "last_committed_operation": lambda: None,
    "recent_operations": list,
    # ── B06 结果卡 ──
    # 最近一次运行的结果快照（不可变 dict）。切走再切回、或者信号排队期间前台已换会话，
    # 都从这里重绘；程序重开则由 run_records.snapshot_from_loaded 从持久化记录重建。
    # 不拿 render_log 当唯一来源——它只活在内存里，重启就没了。
    "last_result": lambda: None,
    # ── B05 任务身份、来源追溯与固定限制（随会话 JSON 的 progress 持久化）──
    # 当前任务快照（id, request_message_ids, pinned_constraints 等）。None = 尚未建立任务（普通问答）。
    "current_task": lambda: None,
    # 已归档的历史任务快照列表。
    "archived_tasks": list,
    # 最近一次新任务切换的可撤销记录。None = 无可撤销记录。
    "last_task_switch": lambda: None,
    # 任务切换修订版本号（用于安全比对，防迟到撤销）。
    "task_switch_version": lambda: 0,
    # ── B09b 运行中输入队列（随会话 JSON 的 progress 持久化）──
    # 排队等待派发的用户输入。入队不进 chat_history；派发（接纳）时沿用入队时
    # 分配的 message_id 走 _do_send。队列属于 Session，切会话/重启不丢。
    "input_queue": lambda: __import__("src.input_queue", fromlist=["new_queue"]).new_queue(),
}

# 哨兵：Session.project 的"尚未锚定"初值，区别于合法的 None（无项目/全局）。
_UNSET = object()


class Session:
    """一个会话的全部会话级运行时状态。

    会话级字段（_SESSION_FIELDS）通过 state.py 的代理被现有代码以 state.X 访问；
    is_generating / thread 是运行态，由 UI / agent 直接拿 Session 对象访问。
    """

    __slots__ = tuple(_SESSION_FIELDS) + (
        "is_generating", "thread", "key", "needs_redraw", "project",
        "command_allowlist", "command_prefix_allowlist", "edit_path_allowlist",
        "browser_origin_allowlist", "browser_open_allowlist",
        "pending_confirm", "render_log", "render_lock", "is_subagent",
        "role_snapshot", "session_kind", "rag_kb_dir",
        "snapshot_lock", "progress_revision", "progress_error",
        "active_run_id", "inflight_lock", "worker_token",
        "last_worker", "resume_pending", "model_user_choice",
        "last_run_save_failed",
        "background_owner_id", "replay_pending",
        "hooks_declined", "hooks_started", "hook_session_context", "hook_turn_context", "hook_stop",
        "child_agents", "parent_inbox",
        "headless", "also_reads", "extra_dirs", "ephemeral", "unattended", "goal",
    )

    # 旧的布尔开关保留为派生视图（不是存储字段）：读 = 档位不是 off；写 = 开→high、关→off。
    # 现有读它的代码（顶栏勾选、子代理继承、_create_llm 的回落…）因此无需改动。
    @property
    def reasoning_enabled(self):
        return _reasoning.enabled(self.reasoning_effort)

    @reasoning_enabled.setter
    def reasoning_enabled(self, value):
        # 只接受布尔：handle 一条旧调用 `reasoning_enabled = parent.x and depth != "quick"`。
        self.reasoning_effort = "high" if value else "off"

    def __init__(self):
        for name, factory in _SESSION_FIELDS.items():
            setattr(self, name, factory())
        # 运行态（不经 state 代理）
        self.is_generating = False
        self.thread = None
        # 多会话生命周期（P2）
        self.key = None           # 注册表里的键（已存盘=session_id；新会话=临时键 _new_<n>）
        # 后台进程控制只在本进程有效；保存/rekey 不变，复用为别的逻辑会话时换令牌。
        self.background_owner_id = uuid.uuid4().hex
        self.needs_redraw = False  # 后台会话跑完置 True，切回时触发重绘
        # 会话级命令/编辑白名单（用户"允许并记住"只影响本会话，不泄漏到别的会话）
        self.command_allowlist = set()         # 精确命令字符串（旧版，向后兼容）
        self.command_prefix_allowlist = set()  # base 命令前缀（"信任所有 git"）
        self.edit_path_allowlist = set()       # edit_file 路径（"信任此文件所有修改"）
        # 浏览器来源信任（scheme://host:port，§6.2）：只存内存、不落盘、不跨会话，
        # 确认卡"允许并记住"只加这里，不调 _remember_persistently
        self.browser_origin_allowlist = set()
        # 打开授权与操作授权分开：打开卡上的"记住"只免后续打开，不免点击/输入
        self.browser_open_allowlist = set()
        # 后台会话（非 active）发起的命令/编辑确认：暂存在这里，不打断前台；切到该会话时
        # 才弹卡。形如 ("command", command, result, done) 或 ("edit", path, diff, result, done)。
        self.pending_confirm = None
        # 本轮（一次用户提问到最终回复，含多轮工具）的渲染事件，供"切走→切回"时重放：
        #   ("msg", text, tag) —— 一次 show_message；("md", md_text) —— render_final_markdown
        # 前台也记（因为随时可能被切走）；新一轮开始（_run_agent）清空。render_lock 保护并发
        # append（worker 线程写）与切回时读快照（主线程）。
        self.render_log = []
        self.render_lock = threading.Lock()
        # 界面正在重画这个会话（切回来 / 切主题）：这期间的渲染事件只记进 render_log、不发给
        # 界面，重画完在 render_lock 里取走 log 并关掉它（见 ui/history_replay.py 的 _redraw_chat_live）。
        # 不这样的话重画那零点几秒里到的事件既在 log 里被重放、又经信号再画一遍
        self.replay_pending = False
        # 这次会话里说过「这次不运行」的项目钩子：项目根 → 当时 hooks.json 的指纹（运行期，不落盘）
        self.hooks_declined = {}
        # 后台子 Agent（subagent.py）：编号 → 运行记录。只在内存里，重启后不在（隔离区保留在磁盘上）
        self.child_agents = {}
        # 子 Agent 收主 Agent 消息的信箱：下一次调用模型前取出（agent._deliver_parent_messages）
        self.parent_inbox = collections.deque()
        # 「会话开始时」钩子跑过没有（这次启动后）：跑过记来源 startup / resume，会话结束时清掉（运行期，不落盘）
        self.hooks_started = ""
        # 钩子补充给模型的内容：会话开始时的整个会话都带，提交消息时的只带这一轮（运行期，不落盘）
        self.hook_session_context = ""
        self.hook_turn_context = ""
        # 钩子要求结束这一轮（{"continue": false}）：{hook, event, reason}，agent_loop 收尾时改成 cancelled 终态
        self.hook_stop = None
        # 进度快照锁：保护"计划 + 台账"这组会一起被读走存盘的状态。
        # 保存时要在同一瞬间取走它们，否则可能拍到"计划已更新、台账还没更新"的半截状态。
        # **锁序固定为 memory._LOCK → snapshot_lock**，反向获取会死锁。
        # 临界区必须短：网络、工具实际执行、等待用户、发 Signal 一律不在里面。
        self.snapshot_lock = threading.RLock()
        # 进度修订号：每次成功存盘 +1，写进 JSON 的 progress.revision。
        # 后续批次用它辨认"结果已落盘但标记没清"的中断窗口。
        self.progress_revision = 0
        # 本会话的进度为何没能恢复（空串 = 正常）。聊天历史照常加载，只有进度这部分作废。
        self.progress_error = ""
        # 当前正在跑的 run_id（纯运行态，不持久化）。收尾时比对它来拒绝旧 run 的迟到事件：
        # 后台会话刚结束的那一轮若还在收尾，而用户已经点了"继续"开了新一轮，
        # 旧 run 的结束记录绝不能盖掉新 run 的 running 状态。
        self.active_run_id = None
        # 保护 <id>.inflight.json 的读-改-写。与 snapshot_lock 分开：sidecar 的写发生在
        # 工具执行【前】，那时可能正等着用户点确认，不能占着进度快照锁。
        # 锁序：memory._LOCK → snapshot_lock，inflight_lock 不与它们嵌套持有。
        self.inflight_lock = threading.RLock()
        # 本会话当前 worker 的身份令牌（纯运行态）。`finished` 信号带上它，主线程据此
        # 分辨"这条完成事件是不是当前这一轮的"——旧 worker 的迟到 finished 不能把
        # 新一轮正在用的按钮恢复成可发送。
        self.worker_token = None
        # 最近一次为本会话起的 worker 线程（纯运行态，**结束后也不清**）。「继续任务」要等
        # 旧 worker 真正退出才起新的：is_generating 不够——强制停止会立刻把它置 False，
        # 而那时旧线程可能还在收尾、还会写这个会话。`thread` 字段在收尾时被清掉，靠不住。
        self.last_worker = None
        # 「继续任务」已点下、正在等旧 worker 退出 / 做预检（主线程独占使用）。
        # 这段时间里再点继续、再发消息都要挡住，否则就是两个 worker 抢同一个会话。
        self.resume_pending = False
        # 用户在顶栏亲手给这个会话选过模型（纯运行态）。重开的会话模型下标是从前一个会话
        # 继承来的、不是谁的选择，所以「继续任务」默认按记录找回原模型；但用户特意换过的，
        # 继续时要尊重，不能又悄悄改回去。
        self.model_user_choice = False
        # 上一轮 finalize 的正文保存是否失败（纯运行态，B09b 队列的自动推进据此暂停：
        # 即便收尾的补存成功，"本轮保存失败"这一事实也要求先暂停、由用户决定是否继续）。
        self.last_run_save_failed = False
        self.is_subagent = False
        # 命令行无界面运行（main.py -p，见 cli.py）：照常写运行记录、走权限闸门，但不起标题、
        # 不推完成通知、不改"上次用的模型"（那是给界面下次打开用的）
        self.headless = False
        # /goal 定的目标：没通过那条检查命令就接着修（goals.new）；达到了、放弃了、发了别的消息就清掉。运行期，不落盘
        self.goal = None
        # 正在跑的是没人看着的一轮（定时任务）：{id, name, access, denied}；跑完就摘掉。见 unattended.py
        self.unattended = None
        # 探索子代理（只有读和搜的工具）除了自己的根还能读的目录：派它的那个会话的附加目录
        self.also_reads = ()
        # 命令行 --add-dir 给的附加目录，只管这一次运行；项目自己存着的另算（projects.extra_dirs）
        self.extra_dirs = ()
        # 不落盘、不进会话列表（命令行没加 --save）：save_session 跳过，和子 Agent 一样
        self.ephemeral = False
        # 本轮生成开始时冻结的角色卡快照（roles.capture_active_role() 的返回 dict）。
        # None = 用全局当前角色。worker 在 _run_agent 起手拍下、finally 清回 None：
        # 让后台会话生成途中、前台换了角色卡，也不会把这个会话的人格中途换掉；
        # 空闲（非生成）会话始终读全局，前台换卡下一轮即生效。
        self.role_snapshot = None
        # 会话所属项目：首次 save 时锚定为当时的全局 current_project，之后不被项目切换
        # 影响。修"无项目会话被切项目后误归到新项目"——worker 的 save 可能晚于主线程
        # 切项目，若取全局 current_project 就会被打上新项目 tag。
        self.project = _UNSET
        # 会话分类（持久化）：编码工作区 "code" / 知识库工作区 "rag"。创建后不变——
        # 切工作区是"切到另一个会话"，不是改这个会话的 kind。旧会话缺该字段默认 code。
        self.session_kind = "code"
        # rag 会话创建时锚定的（规范化）知识库目录；code 会话为空。加载 rag 历史会话时
        # 与当前配置目录比对，不一致则提示，不静默改全局目录/不静默用别的库回答。
        self.rag_kb_dir = ""


# ── 当前会话路由 ──
_thread_local = threading.local()
_active = None
_lock = threading.RLock()
# 运行期打开的会话注册表（id → Session）。P1 先建好，多会话注册在后续 Phase 用。
sessions = {}


def get_active() -> Session:
    """主线程 / 未绑定线程看到的会话（前台显示的那个）。首次访问惰性创建。"""
    global _active
    with _lock:
        if _active is None:
            _active = Session()
        return _active


# 前台换了会话时要通知的界面：它把正显示的确认卡停靠回那张卡自己的会话（control/cards.py）。
# 登记在这里而不是让各个切换入口自己记着调——入口有好几个（点会话、切工作区、切项目、新对话），
# 漏一个，前一个会话的卡就留在别人的界面上。只有一个主窗口，只留最后登记的；弱引用，窗口没了就失效。
_active_listener = None


def watch_active(callback) -> None:
    """登记「前台会话换了」的回调：callback(原来的会话, 新的会话)，在换的那条线程上当场调。"""
    global _active_listener
    _active_listener = weakref.WeakMethod(callback)


def set_active(session: "Session") -> None:
    """切换前台显示的会话。"""
    global _active
    with _lock:
        previous, _active = _active, session
    listener = _active_listener() if _active_listener is not None else None
    if listener is not None and previous is not None and previous is not session:
        listener(previous, session)          # 锁外调：界面那边还要读会话、刷列表


def current_session() -> "Session":
    """当前线程的当前会话：worker 线程 → 它 bind 的会话；否则 → active。"""
    s = getattr(_thread_local, "session", None)
    return s if s is not None else get_active()


def get_bound() -> "Session | None":
    """本线程**显式绑定**的会话；未绑定返回 None（不回退到 active）。

    临时借用绑定的代码必须用它来存原状态：用 `current_session()` 的话，
    未绑定的主线程会拿到 active，"还原"时反而把主线程**永久绑死**在那个会话上——
    之后切到别的会话，`get_active()` 是新的、`current_session()` 还是旧的，
    所有经会话代理的保存和状态操作都会写错会话。
    """
    return getattr(_thread_local, "session", None)


def restore_bound(previous) -> None:
    """还原 `get_bound()` 取到的绑定状态：原来没绑就解绑，别绑上去。"""
    if previous is None:
        unbind_thread()
    else:
        bind_thread(previous)


def get_verification() -> dict:
    """当前会话的验证状态。给 tools.py 记录写入/测试/diff 使用。"""
    return current_session().verification


def project_of(sess):
    """指定会话锚定的项目根（_UNSET 回退全局 state.current_project；None = 无项目）。

    主线程处理后台会话的确认时用它：那时 current_session() 是前台会话，不是发起确认的那个。
    """
    p = sess.project
    if p is _UNSET:
        from . import state  # 延迟 import 避免循环（state 顶层 import session）
        p = state.current_project
    return p


def current_project():
    """当前会话锚定的项目根（_UNSET 回退全局 state.current_project；None = 无项目）。

    tools（cwd / 文件读写落点）和 roles（system prompt 的项目上下文 / .lingxirules）
    统一用这个，保证后台会话的工具落点 + 模型"以为自己在哪个项目"一致——不会因为前台
    切了项目，让正在后台跑的会话串到别的项目。
    """
    return project_of(current_session())


def extra_roots(sess=None) -> list[str]:
    """这个会话里除了项目，还算「项目内」的目录（realpath）。用户加的，见 projects.extra_dirs。

    隔离模式和子 Agent 没有：隔离区只复制了主项目，附加目录是真的那份，算进来的话「主项目零影响」就是假的。"""
    sess = sess or current_session()
    if sess.worktree or getattr(sess, "is_subagent", False):
        return []
    from . import projects
    roots = projects.extra_roots(project_of(sess))
    return roots + [real for p in sess.extra_dirs if (real := projects.usable_root(p))]


def renders_live(sess, active=None) -> bool:
    """sess 的渲染事件现在直接发给界面：它是前台会话、而且界面不在重画它。
    调用方持有 sess.render_lock（重画结束时也在这把锁里取 log、关 replay_pending）；
    active 由调用方在拿锁之前取好（get_active 要拿注册表的锁，别嵌套）。"""
    if active is None:
        active = get_active()
    return sess is active and not sess.replay_pending


def seal_render_log() -> None:
    """清空当前会话本轮的 render_log——在每次往 chat_history append 消息（AIMessage 中间轮 /
    ToolMessage）之后调。保证 render_log 只剩"还没固化到 chat_history 的当前流式部分"，
    切回时 _redraw_chat（已固化）+ 重放 render_log（未固化）不会重复渲染同一段。"""
    s = current_session()
    with s.render_lock:
        s.render_log.clear()


def bind_thread(session: "Session") -> None:
    """把当前线程绑定到某会话（worker 线程进 agent_loop 时调）。"""
    _thread_local.session = session


def unbind_thread() -> None:
    """解除当前线程的会话绑定（worker 退出时调）。"""
    _thread_local.session = None


# ── 多会话注册表 API（P2）──

def new_session_key() -> str:
    """生成一个临时 key（_new_0, _new_1, ...），用于未存盘的新会话。"""
    with _lock:
        i = 0
        while f"_new_{i}" in sessions:
            i += 1
        return f"_new_{i}"


def register(sess: Session) -> str:
    """将 Session 注册到 sessions 注册表；返回 key。

    - 若 sess 已有 key（已注册），直接返回。
    - 若 sess 有 current_session_id（已存盘），用 id 作 key。
    - 否则分配临时 key。
    """
    with _lock:
        if sess.key is not None:
            return sess.key
        key = sess.current_session_id or new_session_key()
        sess.key = key
        sessions[key] = sess
        return key


def get(key: str):
    """按 key 查注册表；找不到返回 None。"""
    with _lock:
        return sessions.get(key)


def drop(key: str) -> None:
    """从注册表移除。"""
    with _lock:
        sessions.pop(key, None)


def rekey(sess: Session, new_key: str) -> None:
    """会话存盘拿到正式 id 后，把注册表里的临时 key（_new_N）换成 id。

    不迁移的话：新会话存盘前 key 是 _new_0，存盘后 current_session_id 有了但注册表
    仍以 _new_0 为键 → load_session(id) 用 id 查注册表查不到，会重复建一个 Session，
    和内存里正在跑的那个脱节。
    """
    if not new_key:
        return
    with _lock:
        if sess.key is not None and sess.key != new_key:
            sessions.pop(sess.key, None)
        sess.key = new_key
        sessions[new_key] = sess


def live_sessions() -> list["Session"]:
    """所有"已打开"会话的【一致快照】：注册表里的 + 当前 active（可能未注册）。

    在 _lock 内一次性取、返回普通 list，调用方可安全迭代——否则并发 register/rekey/drop
    改 sessions 时直接迭代它可能抛 "dictionary changed size during iteration"。
    """
    with _lock:
        result = list(sessions.values())
        if _active is not None and _active not in result:
            result.append(_active)
        return result
