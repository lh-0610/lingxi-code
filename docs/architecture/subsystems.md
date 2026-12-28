# 其他子系统

> 从 CLAUDE.md 拆出的架构说明；入口与文档地图见 [CLAUDE.md](../../CLAUDE.md)。

## 子 Agent 并行 + worktree 隔离（src/subagent.py + worktree.py）
- `spawn_agents(tasks)` 把多个**相互独立**的子任务并行派给子 Agent，**各自在独立 git worktree 改代码**。仅明确 `completed` 且父子均未停止时自动合并；失败、未知、未验证、取消、超时均保留隔离区和原因。合并后父会话的相关验证结果失效。
- **固定合并身份**：创建时解析 `base_sha`，创建分支与最终净补丁使用同一 SHA；`project_path` 明确记录原始 checkout。元数据存入隔离区真实 Git admin 目录的 `lingxi-worktree.json`，不进入用户 diff。支持已有 linked worktree 作为项目，不从 common Git dir 猜目标。
- **恢复与兼容**：缺失/损坏元数据或身份变化时保留隔离区，拒绝自动恢复/合并，仍允许用户显式丢弃。旧版隔离区不猜基点自动迁移。`worktree.changed_files()` 使用临时 index 获取已提交、未提交和未跟踪净变化；读取失败不能伪装成没有改动。
- 子 Agent 是 `is_subagent=True` 的会话，`ui_ref=None`（不弹前台确认）；文件/命令严格限定在自己 worktree（`tools_common._subagent_path_rejection` / `_subagent_command_rejection` best-effort 沙箱）
- **后台运行、发消息、续跑**（2026-12-14，对标 Codex 的 spawn_agent / send_message / wait_agent / stop_agent、Qwen Code 的 agent / send_message、Cline 团队工具）。原来 `spawn_agents` 只能一次性等全部跑完，主 Agent 这期间什么都做不了，没跑完的隔离区留着却没法接着做：
  - **注册表**：`Session.child_agents`（编号 a1、a2… → `_ChildRun`），只在内存里，重启后不在（隔离区留在磁盘上，照旧可显式丢弃）。并发由进程级 `_SEMAPHORE` 封顶（`_MAX_CONCURRENT`=4），排不上的显示「排队等名额」。
  - **时限从拿到名额起算**（`_TIMEOUT_SECONDS`），由每个父会话一个的监视线程负责：父停止 → 子跟着停；超时 → 请求停止并记超时。`wait=True` 总共等 `_TIMEOUT_SECONDS × 批数 + _STUCK_GRACE`，到点还没结束的（卡在工具里不理停止、或一直排队没开跑）按超时收回、不合并——等不来的不能一直等。
  - **收回才合并**（`_collect`）：和原来同一套——明确 completed 且父子都没停才合并，合并的文件作废父会话的验证结论；其余保留隔离区并标出能否续跑。`agent_status` 是收回的地方，所以它会写项目，不进 Plan 只读名单。**补丁已经应用、只是隔离区目录删不掉**（子 Agent 起的进程还把工作目录放在里面）算合并成功（`worktree.finish`）：报失败的话主 Agent 会当成没合并、再应用一遍；没删掉的目录写进说明，退出时 `cleanup_all` 再清。收回后不能续跑的子会话从全局会话表摘掉（`session.drop`），能续跑的留着（热更新按会话表逐个对模型下标）。
  - **消息**：子会话有个信箱 `Session.parent_inbox`（deque）。`agent._deliver_parent_messages` 在子 Agent 每一轮**调用模型前**取出，作为内部消息（kind `parent`）放进历史；子 Agent 给出最终回答、**正要结束时**信箱里又有消息，先把这段回答留进历史，再接着处理消息——不然消息就丢了。
  - **续跑**：结束了、没合并、隔离区还在（`can_resume`：未验证 / 失败 / 停掉 / 超时 / 合并冲突）的，`message_agent` 把消息追加到它原来的历史，在同一个隔离区里重新开跑（后台），时限重算。合并过的、隔离区不在的拒绝，让另派。
  - **主 Agent 结束前要收回**（`agent._child_agents_gate`，排在验证闸门前面：收回会合并、改项目文件）：还有在跑或跑完没收回的，第一次注入内部提醒（去 `agent_status` 收回或 `stop_agent`），再跑一轮；坚持结束就把在跑的停掉、都**不合并**、隔离区保留，这一轮记 unverified 并在回答最前面写明——没经主 Agent 过目的改动不在它结束之后悄悄合进项目。提醒标记 `children_prompted` 放在验证状态里，每轮随 `reset_verification` 清掉。
  - **测试**：`scripts/test_subagent_team.py`（假子循环 + 真 git 隔离区；真 `agent_loop` 验证信箱在调模型前送达、正要结束时到的消息不丢）。10 组变异（运行中消息不进信箱、调模型前不取信箱、正要结束时不取、不提醒直接放弃、放弃时不停子 Agent、父停止不传给子、不查时限、卡住或排队的不按超时收、合并过的也让续跑）全部被抓住。
- `worktree.py` 管隔离区生命周期；`Session.worktree` 路由该会话所有文件/命令落点（`_project_cwd` 优先返回 worktree）
- **子 Agent 只能调声明了只读的 MCP 工具**（`streaming._mcp_call_refusal`，2026-12-03）：子 Agent 的确认是 HeadlessUI 自动放行的，改文件没问题——它在自己的 worktree 里；MCP 工具不在隔离里，调一下就作用于外部服务和真实数据，派出时那次同意管不到这一下（同浏览器：子 Agent 遇到有后果的动作直接拒绝）。只放行 server 在工具注解里声明 `readOnlyHint: true` 的（`mcp_client._declares_read_only`，包装时记进工具 metadata 的 `mcp_read_only`；没写、写 false、写成别的都算没声明——这是 server 的自述，宁可少放），其余拒绝并让它把这一步写进结果交回主会话；`describe_mcp_tools`（只读本地说明）照常

## 只读探索子代理（src/tools_explore.py）
- `explore(question, thoroughness)`：主 Agent 把要翻好几个文件才弄得清的问题派出去，子代理在自己的上下文里搜、读，只交回带 `路径:行号` 的报告。七家主流 coding agent 都这么做；评测 011 里主循环挨个读文件要 60 轮
- 子会话 `is_subagent=True`、`worktree=项目根`（只能读项目里的文件），不建 worktree；三个会话级字段：`allowed_tools`（`resolve_bound_llm` 只绑这些、`_execute_tool` 再硬拦）、`max_rounds`（quick 8 / medium 20 / thorough 40）、`system_prompt_override`（`get_system_prompt` 直接返回它——streaming 每轮都会重渲染系统提示词）
- 跑满上限时多调一次模型（不带工具）把已查到的写成报告，而不是只交回"已达上限"；父任务停止时子代理跟着停
- 遥控只读模式不放行：子代理能读项目里任何文件，绕得过敏感文件黑名单

## 子 Agent 的定义文件（src/agent_defs.py，2026-12-26）

一份 `.md` 写清一个子 Agent：名字、什么时候用、按什么做法、能用哪些工具、用哪个模型。主 Agent 派 `explore` 或 `spawn_agents` 时用 `agent` 点名；系统提示里只列名字和一句说明（子 Agent 自己的提示里不列，它不能再派）。

- 放在三处，同名时前面的盖过后面的：本项目 `.lingxi/agents/`、`.claude/agents/`；我的 `chat_memory/agents/`；自带 `agents/`（审查代码、查安全，都只读；打包在 `lingxi.spec` 里）。格式和 Claude Code 的一样，工具名会换成这里的；`Bash(git:*)` 这种只放行一部分的没有对应，不给。例外：自带的 / 我的里面写 `model: second` 的（第二意见），项目里同名的盖不掉它。
- **只能收窄**：`tools` / `disallowedTools` 是在原本能用的里面挑，写什么都不会让 explore 能改文件、让子 Agent 出隔离区。挑完一个不剩就不派——`allowed_tools` 空着会被当成没有限制。
- **项目里的不可信**：`model` 不认（不能替用户挑贵的模型），做法前面加上和项目规则一样的那段优先级说明，派之前的确认卡写明是项目带来的。
- 做法接在系统提示最后：explore 在 `system_prompt_override` 里，spawn 的在 `Session.agent_prompt`（streaming 每轮重渲染，只写进历史第一条会丢）。
- 测试 `test_agent_defs.py`。两个自带的用本机 qwen3.5 各跑过一次（2026-12-26）：故意去掉的金额检查、拼出来的 SQL、没限住的文件路径都找到了；只有这两次，说明不了审得多好。

**换个模型干活**（设置 → 模型 → 分工，2026-12-26）：`explore_model_id` 是派 `explore` 时默认用的模型（空 = 和主 Agent 一样；它只读代码写报告，用便宜的快模型省钱），定义文件里点了名的还是用点名的。`second_model_id` 给自带的「第二意见」用：定义里写 `model: second`，没选、选的那个改了名或删了就**直接说**，不能悄悄换成主 Agent 自己来——那就不是第二意见了；选的正好就是主 Agent 在用的那个，照跑，报告后面写明是同一个。项目带来的定义写 `second` 不认。`/second-opinion` 把问题、限制、结论写全派过去，分歧的地方主 Agent 自己打开代码核实。没做按难度自动选模型：选错一次的代价（做坏了重来）比省下的多，也没有数据说得准

## 代码模式与代码地图（src/tools_code.py + repo_map.py）
- DeepSeek 一轮只调 1.2~1.6 个工具、批量工具给了也不用，这两样不靠它自觉
- `repo_map.build_task_map`：大项目（≥30 个源码文件，任何语言）里每条新消息开跑前，按任务里的词（IDF 加权，中文切 2~4 字）和引用图挑最多 12 个文件，列出类 / 函数和行号，放在系统提示词末尾（`session.task_map`）。最高分 <15（任务词在代码里对不上）时改给项目概览：压缩过的三层目录树 + PageRank 挑的核心文件；消息短于 6 字什么都不给
- 同一会话尽量不换地图（`agent._prepare_task_map`）：地图变了系统提示词就变，整段历史按未命中计费。新消息算不出地图（"继续"）留旧的；算出了不同的，只在对话 ≤ 8000 token 时换
- `code_graph.py`：A 文件里出现 B 文件定义的类 / 函数名就记 A→B（不解析 import，所有语言通用）；方法名权重 0.2、定义在 >6 个文件的名字不算、太弱的边丢掉。git 仓库按 `git ls-files` 列文件（跳过 .gitignore）；登记成子模块的目录在清单里只有一项（gitlink），`_submodule_files` 进去按它自己的清单接着列（`search_files` / `code_map` 也走这里，以前子模块里的内容一律「未找到」）；没跟踪的嵌套仓库是另一个项目，不进去，要搜就点名目录
- `run_code`：模型写一小段 Python 调只读工具（`CODE_TOOL_NAMES`），一轮做完多次读 / 搜。写工具不进程序——执行前记录、改动确认、验证追踪、Plan 拦截都挂在普通工具那条路上

## 代码导航（src/lsp_client.py + codeintel.py + tools_codemap.py）
- `find_definition` / `find_references`：**LSP（最准，装了语言服务器）→ jedi（Python）→ 退回 search_files** 的降级链
- **LSP 多语言**：按文件扩展名选语言组（python / typescript〔含 js/jsx/tsx〕/ go / rust / cpp〔含 .c/.h〕/ java），每组一个常驻服务器单例（`_servers` dict，不再写死一个 pyright）。默认命令 pyright-langserver→pylsp、typescript-language-server、gopls、rust-analyzer、clangd、jdtls；`config.lsp_servers` 覆盖 python、`config.lsp_languages`（对象，值为命令字符串或候选列表）覆盖其它组。`didOpen` 的 `languageId` 也按扩展名给（tsx→typescriptreact、jsx→javascriptreact、.h→cpp），不再写死 `"python"`——这是旧版只支持 Python 的根因。jdtls 启动补 `-data <工作区>`，工作区**不在项目根里**（早先建 `<项目根>/.lingxi-jdtls-workspace` 会污染用户项目、被 git 看见）：按项目根 realpath 的 sha256 前 16 位 keyed 到 `get_data_dir()/lsp_workspaces/<hash>`，dev 期数据根恰是项目根时退回临时目录（`_jdtls_workspace`，best-effort，起不来就降级）。**Windows 上 npm 装的语言服务器（`.cmd` shim）裸名字起不来**：`_LspServer.__init__` 用 `shutil.which(argv[0])` 解析成完整路径再交给 CreateProcess（它只认 `.exe`、不查 PATHEXT，裸名字会 WinError 2）。认不出扩展名 → 不起服务器、`definition/references` 返回 None
- **打开过的文件改了要补发**（`_sync_open`，2026-12-15 审查 D1）：`didOpen` 之后语言服务器只认我们发过的正文、不再看磁盘，行列却按磁盘新内容算——在文件开头加一行 import，`find_definition(alpha)` 答的就是旧文本里 beta 的位置。每次查询前把打开过的文件和磁盘对齐：改过的发全文 `didChange`，删了 / 读不出来的 `didClose`。要查的那个文件每次都比正文（同一秒内改、大小又没变时签名看不出来），其余的先比 (mtime_ns, size)——定义可能就在它们里面
- **jedi 只兜 Python**：LSP 没命中后，非 `.py/.pyw` 文件不再拿 jedi 硬解析（会得到误导性空结果），而是诚实提示"装对应语言服务器 / 用 search_files"（`_non_python_nav_hint`）
- `codeintel.py`：tree-sitter 符号提取 / 导入追踪，支撑 `code_map` / `related_files` / 代码地图。Python / JS / TS 用官方单语言包和专门遍历；其余语言用 tree-sitter-language-pack 0.x（语法预编译在 wheel 里；1.x 运行时联网下载，不用）+ 通用遍历（按节点类型名认定义）；没有语法库的退回通用正则。Vue / Svelte 只解析 `<script>`
- `related_files`：Python / JS / TS 按 import 语句；其余语言按引用图给"它用到的 / 用到它的"
- 这些都是只读工具，进 `PLAN_MODE_READONLY_TOOLS`、不弹确认

**改名、谁调用了它、新报的错**（2026-12-26）：

- `lsp_client.rename` 只算出每个文件改后的全文，不写盘（写盘在 `tools_rename.py`）。**位置按 UTF-16 数**：表情这类字占两个，直接拿 Python 的列号会改错地方。服务器还想改文件名、建文件的不做。
- `find_references` 标出每处在哪个函数里（`codeintel.file_symbols`，哪种语言都行）；`depth` 大于 1 时一层层往上追调用者。没用 LSP 的 callHierarchy：pylsp 不支持，jedi 也没有；「引用 + 在哪个函数里」效果一样，每个函数只展开一次，不会转圈。
- `lsp_client.fresh_errors`：改完非 Python 文件后，和改之前的诊断比，**只说新出现的错误**（按说明文字比，行号会移动）。工程没配好时服务器本来就报一堆错（clangd 找不到头文件），当成这次改坏的，模型会去修没坏的东西。有的服务器先推语法、再推类型，安静半秒才算推完；最多等 4 秒，等不到就算了。只提示，不记成检查没通过。服务器没起来就在后台起、这次不报；Rust 和 Java 的要占一两个 G 内存，不为这个起。

## 持久化（memory.py 并发安全）
- 所有读写 `chat_memory/` 的函数都被 `threading.RLock` 串行化（`save_session` / `_update_index` / `_write_session_title` / `load_session` / `list_sessions` / `delete_session` / `move_sessions_to_no_project` / `rename_session` / `_ensure_memory_dir`）。例外：`search_sessions` 只在读 index 时持锁，逐个读正文在锁外（见「会话重命名与跨会话搜索」）
- save_session 必须在同一临界区内取得 ID/标题/历史快照并写 session/index、rekey；只锁写盘会让 UI 的旧快照覆盖 worker 的新回复。
- 用 RLock 不用 Lock：`save_session` 自己持锁时还会调 `_update_index`（也持锁），普通 Lock 会自死锁
- 修复了原来"快速发两条消息时，标题生成线程和 save_session 同时改 index.json 互相覆盖丢会话"的并发 bug

## 会话历史保留与侧栏加载更多
- **索引全量保留，删除只能由用户发起**：`_update_index` 不做任何数量截断，新会话插最前、旧条目原地更新（刷新 `updated`）。早先索引截断到 `SESSION_HISTORY_LIMIT=50` 并把挤出名额的会话**正文一并删掉**——内存里还开着的靠注册表检查幸免，没打开的连正文带索引一起消失且无法恢复。`SESSION_HISTORY_LIMIT` 常量已废除：不要把"历史保留"和"界面展示数量"混为一谈。
- **展示数量是界面状态**（`limits.SIDEBAR_GROUP_VISIBLE_INITIAL/STEP`，各 30）：侧栏每个分组初始显示 30 条，组尾「显示更早的 N 条」按步长追加；每组按各自的键（项目路径 / 无项目 / RAG 专用键）**独立计数**——RAG 与编码"无项目"都以 project=None 渲染，计数与折叠共用同一套键区分，互不串用。计数是内存级（`_group_visible_counts`），普通刷新（重渲染）不重置；删除会话后剩余不足时按钮自然消失。
- **排序**：更新时间倒序，同刻按 id 倒序（id 含"年月日_时分秒_微秒"，跨重启稳定）。**只有对话内容变了的保存才刷新 `updated`**（`save_session_report` 比对正文 messages，没变就沿用旧值、`_update_index(touch=False)`；**只比说了什么**（`_what_was_said`：类型、内容、工具调用、对应哪次调用），不整条比。整条比复发过两次：系统提示词每次切会话都重新生成，里面有「今天是 X 月 X 日」；老会话读进来会补上后来才有的字段，升级后点一个跳一个），把有新活动的会话带回所在分组的近期位置。切会话前会先把当前会话存一遍——早先每次保存都刷新，看过一眼的会话就被顶到最前（用户实测：点谁谁跑到第一个），守它的是 `scripts/test_session_order_on_switch.py`。
- **正常保存永不触发历史清理**；用户主动删除（侧栏菜单「删除会话」先弹 `confirm_danger` 确认，`_confirm_delete_session`；`delete_session`）连正文 + 索引条目 + 索引修复登记 + inflight sidecar 一起删，修复路径以正文为唯一真相（正文不在 → 销案不复活），已删除的会话不会因后续保存、索引修复或重启复活。不做孤儿 JSON 扫描重建索引——那会复活用户主动删除的会话，也不声称能恢复已被旧代码删除的数据。

## 左侧栏长相（设计稿「左侧栏：编码与知识库两个工作区」）
> 列什么在 `control/sidebar_view.py`、知识库卡片写什么在 `control/kb_view.py`，换会话 / 项目 / 工作区的先后顺序在 `control/sessions.py`；画在 `web/src/side/`，见 [web-ui.md](web-ui.md)「侧栏和顶栏」
- **结构**：品牌（图标 + 「灵犀」）→ 编码 / 知识库切换 → 知识库卡片（只在知识库工作区）→ 新对话 → 搜索 → 会话列表 → 底栏（设置 + 后台任务，带运行中数量）。颜色全走主题令牌 `sb_*` / `kb_*`（`theme.py` 深浅两套）
- **会话行**：标题按**宽度**省略。右侧平时**只放一个状态**：生成中转圈（用时在悬停提示）/ 待确认徽章 / 后台跑完未看的绿点 / 相对时间（刚刚、N 分钟前、今天 HH:MM、昨天、M/D、YYYY/M/D）。悬停时出「⋯」（有时间就替换时间），平时不挂删除按钮——删除和重命名都在「⋯」菜单里（`_session_row_menu`，右键同一个菜单），**生成中删除置灰**（要删先停）
- **分组标题**：折叠箭头 + 名字（省略）+ 右侧小件：当前项目「当前」、收起时会话数；注册项目悬停出「⋯」（移除项目，右键同一个菜单）。无项目分组叫「无项目」，和无项目工作区的叫法一致。知识库的「知识库对话」是不折叠的小标题，列表为空时放一张说明卡（回答会从哪个库检索、标出出处）
- **知识库卡片六态**：none 还没选目录（只给「选择目录」主按钮）/ reading 读取中 / ok 就绪 · N 块 · 分域 / stale 需要重建（「重建索引」变主按钮，琥珀底）/ indexing 索引中（不确定进度的忙碌条——重建只在完成时回报，不画假百分比）/ error 读取或重建失败（「重建索引」改叫「重试」，红底）。读状态在后台线程，见「RAG 知识库检索」
- **后台任务数量**：每 2 秒读一次 `background.list_snapshots()`（加锁拷快照），运行中 > 0 才显示徽章；不依赖后台面板有没有建过
- 测试：`scripts/test_sidebar_redesign.py`、`test_sidebar_load_more.py`、真页面 `test_web_sidebar.py`

## 对话时间轴：编辑 / 回退 / 分叉（src/memory.py + src/ui/timeline.py）
- 每条用户气泡旁有编辑 / 回退 / 分叉三个按钮（`add_user_actions`），点了报的是该消息在 `chat_history` 里的**绝对下标**。重绘（`_replay_history` 用 `enumerate`）和实时发送（`_do_send` 记下追加前的 `len`）两路都挂。
- 三个操作统一以「被点消息之前」为边界（`TimelineMixin`，src/ui/timeline.py）：**编辑** = 截断到该下标 + 把改后文本走 `_do_send` 重发（编辑框预填的是**用户原始输入**：`_user_message_text` 剥掉程序追加的 @ 引用提示与图片提示——否则重发会把提示当正文再追加一遍、越滚越长；原消息带图片时弹一行提醒「编辑重发只发文字、图片不保留」，图片块只存 base64 不存源路径、无法随文字重发，`_message_has_images` 按块结构判定）；**回退** = 截断并落盘；**分叉** = 把前缀复制成新会话（`fork_session`，继承模型/模式/权限/思考/分类，运行态从零、拿新 id），原会话不动。
- 后端核心 `truncate_history(sess, cut_index)`：在**同一 `snapshot_lock` 临界区**内截断历史 + 作废 compaction（`covered_upto` 是绝对下标）+ 按存活 ToolMessage 过滤 `evicted_tool_results` + `_clear_progress` 重置运行态（RLock 可重入）。`rewind_session` 再落盘：截断后 >1 条正常存盘覆盖旧正文；回退到空（只剩 SystemMessage）走 `delete_session(old_id, keep_file_history=True)`（存盘守卫 `len<=1` 会跳过空历史，故走删除），但**保留 `current_session_id` 与文件撤销材料**：磁盘改动并没被回退，顶栏撤销靠会话 id + file_history 定位，清掉 id 或删掉材料就让"回退到空"后的改动再也撤不回。
- **回退可以连文件一起恢复**（编辑、分叉仍然只动对话）：确认卡上选「回退对话和文件」，就把回退点那条用户消息及之后 AI 改过、有恢复材料的文件按从新到旧逐条恢复，细节见 undo-and-verification.md「时间轴回退」。选「只回退对话」或没有可恢复的文件时行为同以前：不碰 `file_history` 的记录/blob，顶栏「撤销」照常可用。没有"每轮进度快照"，所以回退/分叉把计划/台账/待验证义务/结果卡/任务身份重置为干净态，而非精确还原到某轮——诚实且无损坏。分叉的新会话 id 查不到旧撤销记录（不继承）。
- 都改/复制历史，先过 `_worker_alive(sess) or resume_pending` 闸（与 retry 同源：worker 还活着就拒绝，不排队）；回退另弹确认框（默认聚焦取消），列出要一起恢复的文件或不能恢复的原因。下标失效（消息已不在）→ 提示 + 重绘自愈。

## 会话重命名与跨会话搜索（src/memory.py + src/ui/sidebar.py）
- **重命名 `rename_session(session_id, title)`**：与 `move_sessions_to_no_project` 同样的"三处一起改"，同一 `_LOCK` 临界区内改 ① 内存里已打开会话的 `current_session_title`（经 `live_sessions()` 取一致快照；只改磁盘的话下次 `save_session` 会用旧内存标题覆盖回去——正常流程必现）② index.json 的 title ③ `<id>.json` 正文 title。**不刷新 `updated`**：改名是元数据编辑、不是新活动，不该把会话顶到分组最前打乱历史顺序。用户标题只折叠空白 + 截断 100 字符（`_sanitize_user_title`，不像自动标题那样剥标点/书名号）；空标题抛 `ValueError`。UI 走会话行右键菜单「重命名」→ `dialogs.get_text` 主题输入框（生成中也可改名，标题不动历史/运行态）。
- **自动标题开头就起**（`agent._start_title_thread(early=True)`，一轮 begin_run 之后、会话还没标题时）：首句去掉网址后还有 8 个以上的字（`memory._says_enough`）就立刻在后台生成——实测长任务做半小时，侧栏一直挂着首句截断的一串网址；首句只是网址 + 两三个字、CLI 模型、短问候不在开头起，标题模型回「无法确定」这类也不拿首句截断占位，都留给收尾那次。收尾那次先等开头的线程（最多 90 秒）再看要不要起，两个线程不同时写标题（`_title_threads` 按会话对象记）。
- **自动标题 `maybe_generate_session_title`**：首轮结束后后台线程调一次模型（关思考）。提示里除了首句，还带第一轮助手最后一条有正文的回复开头（`_first_reply_text`，600 字）：首句只有网址 +「答一下」时，只看首句模型猜不出在做什么（实测回了「无法确定」，侧栏就叫这个）。模型整句回的是「无法确定 / 不确定 / 未知 / 抱歉…」这类（`_VAGUE_TITLE`，整句匹配，「不能启动排查」这种正常标题不误杀）就退回首句截断。测试 `scripts/test_session_title.py`
- **跨会话搜索 `search_sessions(query, *, kind=None, project="__all__")`**：先 `list_sessions` 拿索引（只在读 index 时持 `_LOCK`，读完即释放），再**锁外**逐个读正文（`_atomic_write_json` 保证读到完整旧/新文件）。只搜真实用户输入 + 助手可见正文（`content_text` 跳过思考块），跳过 SystemMessage / 内部消息（`lingxi_internal`）/ 工具结果；大小写不敏感。结果按索引顺序（更新时间倒序），每项含 `snippet`（首个命中处上下文预览）/ `match_in_title` / `match_count`。单个正文读不出（损坏/版本过新）只跳过其正文、保留标题命中，不中断整次搜索。
- **搜索 UI 不卡主线程**：侧栏「历史记录」下的搜索框防抖 250ms（回车立即搜），扫描放 daemon worker，结果经 `SignalBridge.session_search_done(str, object)` 回主线程渲染。**worker 必须继承启动时刻的数据根**（`paths.get_data_dir()` → 线程内 `set_data_dir`，与 send worker 同套路）：`set_data_dir` 是线程本地的，不继承则 Web 多用户模式读到默认根（别人的数据）、测试读不到隔离目录。搜索态下 `_refresh_session_list` 改渲染扁平结果行（标题 + 项目名 + 命中预览，点击 `_load_session` 跳转）；过期结果（查询词已变）丢弃；切工作区（`switch_workspace`）清空搜索（kind 变了旧结果失效）。

## 角色卡
- 角色卡目录（`paths.roles_dir()`）里的 `*.md` 直接作为 system prompt；`example.md` 是模板，菜单里不列
- **目录在数据根下，不在程序目录里**：源码运行时是项目里的 `roles/`，安装版是 `%APPDATA%\灵犀\roles`。1.0.0 和更早的安装版放在程序目录里，装新版时整个被换掉，用户自己的卡就没了。头一回启动把随包带的模板抄过去（`paths._seed_roles`），之后归用户管，删掉的不放回来
- **装新版先搬卡再清旧目录**（`installer/lingxi.iss` 的 `PrepareToInstall`）：等新程序起来再搬就晚了，旧目录已经清掉。数据目录里已有同名的不覆盖；有一张搬不过去就不装。测试 `scripts/test_installer.py` 真编一个小安装包来装
- **安装包只带模板**（`lingxi.spec`）：主目录的 `roles/` 里有没进仓库的私人卡，整个目录打进去就跟着公开的包出去了
- 激活的角色记录在 `chat_memory/role_config.json`，启动时 `load_saved_role_card()` 自动恢复；记的路径不在了，按文件名到角色卡目录里找，还没有就用默认的并记日志
- **换角色 / 恢复默认 = 开一段全新的 Session**（`header._start_chat_for_role` → `_new_chat`），不再用 `reset_history` 回收旧对象：停止是非阻塞的，旧 worker 可能还在等一个慢工具，回收的话它的结果和运行记录会写进新对话、旧会话永远停在「运行中」。选中了某个角色才停掉当前这一轮，打开菜单又取消不停。删除正在看的会话同理：换新 Session，被删的对象标成 `ephemeral`（迟到的存盘不会把它写回来）

## 确认卡：规则、跟着会话走、手机确认（src/control/cards.py，2026-12-16；2026-12-24 从 ui/ 搬出来）
五种等用户点的卡：确认命令、确认改文件、提问、方案、钩子信任。分四块：`cards.py` 规则（`CardDesk`）、`card_view.py` 卡上画什么（标题、徽章、原文分段、按钮、提示，算成数据）、`card_forms.py` 用户填到哪了、`remote_confirm.py` 手机那头。窗口上的入口在 `ui/card_host.py`，画在网页里，见 [web-ui.md](web-ui.md)「等用户点的卡」
- **没点过的卡既不算同意也不算拒绝**（`_let_go`）：停止、关窗、退出、删会话、被同一个会话的新请求取代、画不出来，一律放掉——命令 / 改文件按拒绝算，提问和方案不写答案，钩子信任不记结果。任何出错的路都不许变成同意
- **拒绝且没写意见才停这一轮**，停的是发起请求的那个会话；写了意见就让模型据此调整
- **能不能记住只看 `card_view.remember_target`**：卡上有没有第 3 项、按下去记什么、手机上的「记住」算不算，都问它。危险命令、脚本改文件、Git 写、派子 Agent、钩子要求问的，删除、移动、项目外写入、多文件补丁，没有可记的，都不给；浏览器来源只进会话白名单，打开和操作分开
- **规矩：显示着的卡一定属于前台会话**。卡片是窗口级的（命令 / 改文件 / 选择 / 方案 / 钩子信任各一张），会话却有好几个。换前台时 `session.set_active` 当场通知界面（`session.watch_active` 登记的 `_on_active_session_changed`；挂在这里是因为换前台的入口有好几个：点会话、切工作区、切项目、新对话），没决出的卡由 `CardDesk.dock` 停靠回它自己会话的 `pending_confirm`，填了一半的意见 / 选项（`card.form`）存在 holder 的 `_draft` 里，回来由 `show_docked` 原样弹出。**停靠不写结果、不唤醒 worker**：早先是被新会话的卡「取代」时写成拒绝，用户没点过，模型却带着「已拒绝」接着跑。「取代」现在只发生在同一个会话里
- **手机确认先弹卡、后推送**：`_push_remote_confirm` 在旁路线程里推（Telegram 连不上要等满 10 秒超时，放前面的话每张卡都晚 10 秒出来）；推送途中电脑上已经点了，推完把那条消息改成结果
- **手机和电脑先点先到**：两边在同一把锁里写结果（`_pending_lock`），后到的整个不算——包括「记住」和停不停这一轮；手机上看到「已过期」
- **手机批准只收那一张卡**：`dismiss_decided` 按结果上的 `by_remote` 认，前台的、停靠在后台会话上的都按它收。见卡就收的话，批准后台会话会把前台没决出的卡收掉，那个 worker 停止也放不掉
- **确认编号带进程随机前缀**（`_CONFIRM_PREFIX`），并核对按钮所在的消息 id：只从 1 数起的话，重启前那条消息上的「允许」会批准重启后的另一条命令
- **遥控的轮询在窗口起来时开始**（`config_apply.start_remote_listeners()`）。删掉 Qt 界面以前是 `main.py` 起的，迁到 Electron 时那一句丢了，中间有几天只有改了设置才开始收。
- **遥控启动先跳过积压，没成功不进主循环**（`telegram_poll._skip_backlog`，5 秒一次重试）：开机自启时网络没通，跳过失败又照常轮询，会把离线期间的旧消息整批当新指令执行
- **卡上写的就是要执行的**：命令原文分段上色、一个字符不增不减（`card_view.command_segments`，早先分词再拼回去，反斜杠和引号都没了）；工作目录由发起确认的线程按 `_shell_cwd` / `_project_cwd` 算好带过来；说明行按纯文本画。删除 / 移动 / 项目外写入的卡没有第 3 项，按 3 没反应
- **「允许并记住」写的是真正会记下的那个**：取 `check_command` 给的 `remember_key`（`cd web && npm test` 记的是 npm），空的就不给按钮，手机上的「记住同类」同一个条件
- `shell_cwd` 是会话自己的：切会话、切项目都不清，切回来接着在原来 cd 到的目录执行

## 设置保存（src/control/settings_form.py + ui/web_settings.py）
- 有哪些页哪些项（`PAGES`）、怎么读、怎么核对、怎么存都在 `settings_form.py`，窗口见 [web-ui.md](web-ui.md)「设置窗口」；加设置项改 `PAGES`
- 保存时重读一遍 `config.json`，只覆盖对话框管的键（`settings_form.update`）：对话框开着时别处加的 `mcp_servers` 之类不会被打开时的快照盖掉。自定义模型在原来那份 dict 上更新，编辑器不显示的字段（`context_window`）原样留着
- 数字框认千分位（`150,000`）；填的不是数字就停下来列出哪几项、什么都不写，不再静默换成默认值还提示「已生效」。空着 = 用默认值；0 是合法值，重开设置照样显示 0

## 系统托盘、关窗和退出（electron/outside.ts + src/control/leaving.py）
- 归 Electron 主进程管，说什么、问不问由 Python 定，细节见 [web-ui.md](web-ui.md)「外壳」
- **点 × 先问**：收进托盘还是退出，写明在跑什么，能勾「记住我的选择」
- **真正退出前**还有对话（worker 线程活着）或后台命令在跑时先问，默认取消
- 点托盘图标把窗口拿出来，**保留最大化状态**；点桌面通知切到发通知的那个对话

## 桌面通知（src/control/notices.py + ui/desktop_notify.py，2026-12-02，设计稿「桌面通知 · 灵犀在后台时提醒你」）
- **什么时候弹**：灵犀窗口不在最前（`_app_in_front`，由外壳报来）时，一轮结束（`send._on_finished_sess`，迟到的旧 worker 不算）、要你确认（命令 / MCP / Git / 浏览器 / 改文件两张确认卡的槽）、要你选（选择卡）。窗口在最前不弹也不闪；后台会话停靠的确认也算（你不在灵犀前面时照样弹）
- 说什么、什么时候说在 `control/notices.py`；弹在 `electron/outside.ts`
- **不刷屏**：`_notified` 记（会话, 哪件事），切回灵犀前同一件事只弹一次；不同对话、不同事各弹各的
- **内容**：标题「回复完了 / 灵犀在等你确认 / 灵犀想问你 · 对话标题」；正文默认是一句「点这里回到灵犀…」，`desktop_notify_content` 打开才带内容（回复开头、命令、「改文件：路径」、题目，压成一行截到 120 字）——通知中心和锁屏上别人也看得到
- **怎么弹**：托盘的气泡（Windows 10 / 11 上是右下角系统通知、进通知中心）+ 闪任务栏；没有托盘只闪任务栏。**窗口不自己跳出来**（用户 2026-12-24 定的）。点通知：叫出窗口，发通知的对话还在注册表里、不是当前对话就 `_load_session` 切过去
- **设置**：高级 →「窗口」三个开关（`desktop_notify_confirm` / `desktop_notify_done` 默认开，`desktop_notify_content` 默认关），热更新
- Windows 开了「勿扰 / 专注」系统不弹、只进通知中心，这是系统行为

## 定时任务（src/schedules.py + src/unattended.py + src/control/schedule_runs.py，2026-12-26）
- **三块**：`schedules.py` 存和算时间（`chat_memory/schedules.json`）；`unattended.py` 管没人看着时准做什么；`control/schedule_runs.py` 到点开跑、记结果、错过了问。界面在设置 → 定时（`settings_lists.schedule_rows`、`edit_forms.schedule_fields`）
- **两条路建**：设置 → 定时 里填，或者在对话里说一句、灵犀用 `schedule_task` 建（每次弹卡，见 [tools.md](tools.md)）。填得对不对都由 `schedules.check` 说了算，权限那三档的说明也只有一份（`ACCESS_NOTES`）
- **灵犀开着才跑**（收在托盘里也算），没有系统级的计划任务：界面线程每 20 秒看一眼（`look_at_schedules`，先排好下一次再做事，出了错也不会从此不看）。晚 10 分钟以内照跑，再晚算错过：默认下次打开时问要不要补跑，也可以设成直接补跑一次；错过好几次只算一次
- **也能有事了就跑**（`watches.py`，2026-12-26）：项目现在的分支有新提交时、某个文件夹里有新文件时（只看这一层，`*.pdf | *.xlsx` 筛）。和看钟的在一张表里、同一套跑法，多的是 `seen`（看到哪儿了）和 `why`（这次为什么跑，围成 `<trigger>` 接在要做的事后面）
  - 后台线程里看（`schedules.noticed`，可能是网络盘），`_look_around` 下一眼来收；`.git` 直接读文件，不起进程
  - 连着两眼一样才算数，两次之间至少隔 5 分钟。文件一个一个看：有的还没落定就等两分钟一起说，再等不到就先说落定了的（一直在写的日志不能把别的也拖住）。**只看两眼挡不住还在拷的文件**：Windows 上别的程序开着写时，目录里记的大小一直不变（所以用 `os.stat`、不用 `DirEntry.stat`），整份拷贝的更是从头到尾一个样，还要试着「不许别人写」地打开一下（`watches.writing`），打不开就再等。空文件不算（浏览器下载先占个位）
  - 新提交按分支各记一份：头一次到的分支、退回旧提交（reflog 里是 `reset:`，再问一次 git 是不是往前走）、不在分支上（变基到一半）都不算；切回来再合并的算
  - 碰磁盘的都在锁外面：界面线程每一眼要同一把锁，网络盘慢的时候会跟着卡。每条各用一个线程看，一个盘卡住不拖累别的
  - 能改文件的任务，**它自己用工具写过的那几个**跑完记成看过了（`sess.unattended["wrote"]` → `schedules.settle`）。不能把整个文件夹重记一遍：跑着的时候用户又放进来的就被悄悄吞掉了。脚本写的认不出来，宁可多跑一次
  - 有个头（`_spinning`）：一跑完就又被叫起来、连着 20 次，或者一天 100 次，就关掉并通知——两个任务能互相触发，它跑的脚本自己提交也会触发自己。只读的不会把谁叫起来，不管；这样关掉的，重新打开接着看没看的（`held`）
  - 看不了（文件夹没了、文件太多、reftable 格式的仓库）不等于空了：连着三眼看不了，设置里标红写原因。一条出错不连累别的；看到哪儿了写不进文件就不跑；看的时候被改了、关了的不算；上次没能开跑的由头，下次一起说
  - 没有 webhook：要在本机开端口等别人来叫，先不做
- **先把下一次写进文件，再开跑**（`due`）：写不进去就这次不跑，不然每看一眼都会再跑一遍。刚跑过的是哪一次、什么时候跑的记在 `slot` / `ran`：对时把钟拨回几秒不会又跑一遍，钟快了一天时跑过的那次不算数
- **文件出了事不丢东西**：读不出来（被占用）不当成「一个都没有」，排着的留在队里等下次；跑完的结果写不进去就先记着再写；认不出来的条目原样留着，坏了的另存 `.bad` 并说一声；手改坏一条不影响别的，更不能让灵犀打不开
- **就是一个后台会话**：同一种 `Session`、同一个 `agent_loop`，走 `spawn_worker_thread` → `run_agent`；项目、模型是任务自己定的，首次存盘不跟着界面此刻开着的项目走（`memory._save_session_locked`），也不改「上次用的模型」。一次只跑一个，最多 1 小时（电脑睡着的不算）、100 轮；叫停了三分钟还不停就说一声。跑完起的后台命令一并停掉
- **没人点就是没同意**：`Session.unattended` 挂着时，`cards.confirm_command` / `confirm_edit` 不弹卡、不推手机，判到要问就拒绝、原因交给模型、记进 `denied`（结果里写「有 N 步没获准，没做」；不给的工具硬要调也算一步）。没信任过的项目钩子不运行，`ask_user` 让它自己选稳妥的并写明
- **三档权限**：只读（`manual`）/ 可以改文件（`accept_edits`）/ 还可以跑命令（`auto`）；没有「跳过权限确认」这一档
  - 只读档连写文件、跑命令的工具都不给（`Session.allowed_tools`，模型看不到，硬调也拦），「允许并记住」过的也不算，只有 `check_dependencies` 例外（只发依赖的名字和版本号）
  - 改文件档不给 `run_tests` / `check_code` / `notebook_run`：刚写的测试里写什么就跑什么，等于能跑任意代码
  - 哪一档都不给：浏览器、桌面窗口、派子 Agent、动 Git 的工具、长期记忆。Claude Code 不能用来跑（主模型和 `explore` 指定的都不行）：它有自己的一套权限，管不住
  - 哪一档都不能写 `.git`、`.lingxi`、`.claude`、`.husky` 里的（钩子、设置写了就会自己跑起来）和灵犀自己的数据（不然能给自己升档）。改名、批量、补丁只问一次卡，所以落盘前再查一遍：`file_history.prepare_write` 和 `file_transaction.apply_file_changes`，**新的写盘路径也要过这两个之一**
  - 命令照 `command_reach.py` 判：拆开看是哪个程序、哪个子命令。Git 只放行认得的只读用法；别的工具认得出是往外发、删东西、改系统设置的才拦；写文件看真正落在哪；标准输入和脚本文件的内容也看。`scripts/command_samples.py` 里两百来条平常的命令一条都不许拦，改规则两头都要跑。**拦不全**：脚本里自己删文件、发请求、拼出来的命令、`npm run 某某` 背后做什么都看不出来，界面上照实写。脚本里 `source` 的、`uv run` / `tsx` / `bun` 跑的文件也打开看；不认识的程序带着 `publish` / `push` / `deploy` / `upload` 子命令的不让。「从每个词起都看看」有次数上限，超了当看不出
- **标记不许漏到别处**：跑完就摘（`unattended.leave`，在 `run_agent` 收尾时、发 `finished` 之前），工具、提示词、权限都恢复，存盘的权限模式一律「手动」；看着它跑的时候点「新对话」、切项目、分叉，也不继承放开的权限（`prefs.inherited_permission_mode`）
- **错过的一定问得到**：没问过就记在文件里（`ask`，和 `last` 分开存，后来又跑了、上次的结果晚到都盖不掉它），页面没了、没开窗口就退出了，下次接着问；排着队时退出的算错过，一条任务只问一次
- **说一声**：在灵犀前面短提示，不在就弹通知（跟「回复完了」的开关）；开了 Telegram 的推完整结果，没跑完的也推
- 测试 `scripts/test_schedules.py`、`scripts/test_command_reach.py`；真窗口走一遍的在 `scripts/test_shell_settings_run.py`

## 斜杠命令（src/slash_commands.py + ui/slash_input.py + web/src/composer/lists.ts，2026-12-02，设计稿「输入框 · 斜杠命令与常用提示」）
- **触发**：输入框**开头**打 `/` 且光标还在开头那个名字里（`slashPrefix`：名字里没有空白和 /）才弹列表；句子中间的 /、路径不触发。按名字开头匹配，顺序内置 → 本项目 → 我的，最多列 9 条
- **按键**（在网页里，`lists.ts`）：↑ ↓ 选、Tab 补全名字、Enter 执行、Esc 关。一个都没匹配上时谁都不选，Enter 照原样发出去（不吞字）；最后一行「新建命令…」
- **内置命令**（`BUILTINS`）在本机执行、不发给模型：`/compact`（后台线程调 `streaming.compact_now`，压完消息区一行说明；正在干活时只提示，压的过程中发送先拦住）、`/clear`（同侧栏新对话）、`/plan` / `/act`（同底栏模式开关，`/act` 回到这个会话原来的执行模式）、`/help`（消息区列出所有命令和存放位置）、`/mcp`（MCP 服务的状态；`/mcp login 名字` / `/mcp logout 名字` 登录、退出要登录的远程服务，见「MCP 客户端」） `/doctor`（2026-12-27，`src/doctor.py`）是环境自检：可选的库在不在（只问 `find_spec`，不导入）、git / gh、本机 Office 或 LibreOffice、各语言的语言服务器、MCP 服务连没连上、停着的插件、写错的钩子、现在选的模型缺不缺密钥、数据目录写不写得了、带着管理员权限时命令有没有去掉它——要处理的排最前，没装的写明少了哪块功能和怎么装，正常的一行带过。只看不改、不联网、密钥一个字不显示；要起 git、翻注册表，在后台线程里查（`slash_input._doctor`），哪一块自己出错只那一块写「没查成」。问版本号 10 秒没答上来就把那棵进程树结束掉（git 是个 `.cmd` 外壳、里面那层卡着时，`subprocess.run` 的超时守不住），报「没答上来」而不是「没装」；一分钟还没回来的不再等，可以重新查。Claude Code、Ollama 这两类模型不要密钥，要看本机有没有那个程序才算能用。MCP 的报错先过 `mcp_client.no_url_secrets`：网址里「?」「#」后面的和「用户:密码@」去掉（密钥常写在那里），这句话还会进日志、回给模型；「正在连接 … → 网址」「Auto 检测」这几句日志同样过一遍，stdio 服务的启动参数不进日志（只写几个），`httpx2`（新版 mcp 用的）的 INFO 也压掉——它把完整网址写进去。Ollama 的地址指到别的机器上时不要求本机装着它。 `/context`（2026-12-27，`control/context_view.py`）列出这次对话的上下文被什么占着：系统提示、工具说明（每次请求都带着）、你说的、灵犀说的、工具结果（点名最大的三个）、图片、摘要和内部提示，从大到小，再说占模型窗口的几成、回收线在哪。用的是决定何时回收的同一把尺（`streaming._estimate_tokens`），**按现在真正要发的那一份算**（`_as_sent`，和发送前走同样几步）：压缩不改对话记录，摘要是发送时才换上去的，以前折过的工具结果也是发送时折——按完整记录算的话，压完还是原来那么大，接着劝「快满了，打 /compact」。压过、折过时另写一行完整记录有多大。「涨过多少会自动折」用这个模型真正的那条线（`_trim_watermarks`）：窗口小的模型到不了设置里的 20 万。发送那几步读的是「这条线程绑着的会话」，所以算之前先把线程绑到要看的那个会话上、算完放回去——工具说明占多少、有几个工具也在绑着的时候算（知识库会话只带查资料的工具，和普通会话差两万多）；被摘要盖住的那些折过的结果不再发，不数；已经超过回收线时，先拿副本照发送时的办法试折一遍（`_trim_tool_results`，同样的水位线和预算）：折得动才说「下一次发送前会再把 N 条折成一行」，有能折的但不到两条水位线间距的一半、发送时先攒着的，说「只有 N 条，这一次先不折」；一条能折的都没有（占地方的是用户贴的字、最近几条结果）才说「没有能再折的了」。不许诺一次不会发生的回收，也不把「这次先不折」说成没有。
- **自己的命令**：一个 `.md` 文件，可选 frontmatter 只认 `description`，正文里的 `$ARGUMENTS` 换成命令后面打的字（没写 `$ARGUMENTS` 又带了参数就接在后面）。「我的」在 `chat_memory/commands/`（`mine_dir()`，调用时取，跟数据根走），「本项目」在 `<项目>/.lingxi/commands/`；同名（不分大小写）本项目盖过我的，内置命令的名字盖不了。每次打 / 都重读文件（不缓存），超过 64KB、名字不合格、内容为空的文件跳过
- **自带的几段话**（`SHIPPED`，2026-12-26）：`/review`、`/security-review`，和自己的命令一样展开了发给模型，让它派「审查代码」「查安全」去看、自己核实过再报、先不动手改。名字不占着，自己存一个同名的就用自己的 `/init`（2026-12-27）：读一遍项目，写一份项目说明——已经有 AGENTS.md / CLAUDE.md / .lingxirules 的在那一份上改（先说改哪里），都没有就新建 AGENTS.md；只写不看就会做错、又没法从代码里一眼看出来的，一两屏以内。几段话里点名的工具都得真有，`test_shipped_ones_only_name_tools_that_exist` 看着。
- **发出去**：`control/send.py` 的 `send_message` 先 `slash_commands.resolve`：内置的执行完清输入框；自定义的展开成全文照普通消息走（排队、启动闸、@ 引用提示都照旧），`_do_send(command=标签)` 在气泡里只画「/review src/tools.py」小标签 + 「展开看发出去的全文」，历史消息的 `additional_kwargs["lingxi_command"]` 记标签（`memory` 元数据白名单，只认用户消息上 / 开头的串；`lingxi_` 开头不进前缀指纹），重画历史同样画成小标签。模型收到的是全文。运行中打的命令进排队时存的是全文，不带标签
- **新建 / 管理**：三个入口共用一个编辑框（`web_settings.edit_command`，名字 / 说明 / 内容 / 存到我的或本项目；名字重复、不合格的原因留在对话框里，新建不覆盖已有文件，改名会删旧文件）——列表最后一行、设置的「命令」标签（列出自己的命令，编辑 / 删除 / 打开命令文件夹，改动直接写文件、不等「保存」）、用户气泡悬停按钮里的「存成命令」（内容填好这条消息原文，去掉程序追加的提示）
- 遥控（网页 / 手机 / Telegram）不认斜杠命令：`_on_remote_submit` 直接走 `_do_send`

## 目标循环（`/goal`，src/goals.py + agent._goal_gate，2026-12-26）
- **第一行是检查命令，后面是要做的事**（`/goal pytest -q` 换行「把登录修好」）。模型每次想收工，程序自己跑一遍这条命令：退出码 0 才算达到，不是就把输出作为内部消息交回去接着修
- **命令是用户自己打的**，所以按原样跑（不换 `{file}`，标准输入是空的，`run_hook(as_typed=True)`）、不弹卡；模型定不了目标、也改不了它。提示里写明不许删检查、放松条件来绕过去
- **有个头**：最多 10 次；连着 3 次输出一模一样就停，说明卡住了（只有耗时、几点几分、内存地址不算；**别的数字要算**，覆盖率、还剩几个错，看进展看的就是数字）；超时一次就停。次数用完以后又被别的闸门交回去改过，不再跑，写明「之后又改过，没再核对」。没达到的结果是 `unverified`，回答最前面照实写
- 排在验证闸门前面：目标命令就是测试的话（`test_runners.recognize`），算跑过测试了。通过以后又被别的闸门交回去、之后只看没改，不再跑一遍（`still_passed`）
- 挂在 `Session.goal`（运行期，不落盘）：到轮数上限停下、核对到一半点了停止，再点「继续任务」还接着算；发了别的消息就作废。编辑重发 `/goal` 那条，给看的是当初打的字，发出去重新定目标；回退到它前面，目标跟着没。Plan、知识库、Claude Code 用不了
- 测试 `scripts/test_goals.py`

## 会话导出（src/session_export.py，2026-12-26）

会话「⋯」/ 右键菜单的「导出…」：存成网页（默认）或 Markdown。读的是存下来的那份，读写在后台线程，完了弹一句提示（事件 `note`）。

- 导出**界面上看得到的**：用户的话（剥掉程序追加给模型的提示）、回复、每个工具一行（结果收在折叠里，最多 2000 字）、用户附的图（网页里带上）。系统提示、程序注入的内部消息、模型的思考不带；设置里存的密钥打码。
- 网页是发给别人用浏览器打开的：回复里的 HTML 在 Python 这边按白名单重建一遍（`_rebuild`；界面那份白名单在网页端，这里用不上），只留 http(s) 链接，指向本机文件的只留字；页面自己写了 CSP，不许跑脚本、不许加载外面的东西。

测试 `test_session_export.py`。

## 操作手册（Skills，src/skills.py，2026-12-26）

一件事的做法写成一个文件夹（`SKILL.md`，YAML 开头写 `name`、`description`，可以带脚本、模板、参考资料），模型遇到同类任务时自己翻开照着做。

- **平时只占一行**：系统提示里只列名字和「什么时候用」（`catalog_text`，接在 MCP 目录后面；不随轮次变，不断前缀缓存；自带 4 本约 300 token），正文等模型调 `load_skill` 才进上下文，文件夹里别的文件用它的 `file` 参数看。说明去掉换行、收到 300 字：免得一本占半页，或者冒充系统提示里别的小节。网页端不列。
- **三处**，同名时前面的盖过后面的：本项目 `<项目>/.lingxi/skills/`（也认 `.claude/skills/`，Claude Code 的直接能用）、我的 `chat_memory/skills/`、自带的仓库根 `skills/`（`lingxi.spec` 带进安装包）。每次都重新看文件夹，刚写好的下一轮就有。
- 项目里的是仓库带来的，和项目规则一样是不可信输入：翻开时说明它不能盖过安全约束和用户的要求；带的脚本要跑，照样走 `run_command` 的确认。
- 自带的：审合同、做表格、做PPT、写手册（用户说「把这个流程记下来」时照它写新手册）。手册里提到的工具名有测试核对，改了工具名要一起改。

测试 `test_skills.py`。

## 钩子（src/hooks.py，2026-12-07，设计稿「钩子 · 到了时机自动跑你的脚本」；2026-12-14 对齐 Claude Code / Codex 的事件名）
- **十四个时机**：九个和 Claude Code / Codex CLI / Qwen Code / Cline 同名（写给它们的脚本稍改就能用），加灵犀原来的五个（行为不变、照旧可用）。配置键名大小写、下划线随意（`pre_tool_use` / `preToolUse` 都认成 `PreToolUse`，`hooks.canonical_event`）
- **新时机**，接在这几处：
  - `SessionStart` 会话开始时：`agent._session_and_prompt_hooks`，`agent_loop` 最前面（恢复检查、`begin_run` 之前），这次启动后会话第一次发消息时跑一次（`Session.hooks_started` 记来源，运行期不落盘）。source：`startup`（历史里还没有回答）/ `resume`，matcher 按它匹配。标准输出（JSON 就取 `hookSpecificOutput.additionalContext`）存进 `Session.hook_session_context`，之后每次发给模型都由 `hooks.before_send` 拼进末尾易变运行态（不打断前缀缓存；不落盘，下次启动重跑）。拦不了
  - `UserPromptSubmit` 提交消息时：紧接 SessionStart，只在历史最后一条是真实用户输入（`task_state.is_verified_user_input`）、不是「继续任务」、不是子 Agent 时跑；输入多 `prompt`。退出码 2 / JSON `{"decision": "block"}` / `{"continue": false}` 拦下：消息从历史里撤掉（连同任务要求引用，`_withdraw_user_message`）、存盘、不开这一轮（没调模型、没写运行记录），结果 cancelled；出错按 on_error。标准输出作为这一轮的补充（`Session.hook_turn_context`，下一轮清掉）
  - `PreToolUse` 调用工具前：`streaming._execute_tool` 一开头先跑钩子（拿决定和改写后的参数），再用**最终参数**走 `_execute_tool_inner` 里的全部判断；决定在工具行画好之后、**所有确认卡之前**办（MCP / Git 写确认、工具内部的写盘 / 命令确认都在后面），钩子行先收着、工具行画好再挂上去（`hooks.draw_views`）。决定：退出码 2 = deny（错误输出当原因）；退出码 0 看 JSON：`hookSpecificOutput.permissionDecision`（allow / deny / ask）+ `permissionDecisionReason`，或旧写法 `decision`（approve / block）+ `reason`；出错 / 超时按 on_error（默认没意见，`block` 算 deny）；被停止算 deny。几个钩子依次跑、取最严（deny > ask > allow），碰到 deny 就停。**deny** 把原因作为工具结果交给模型、工具不执行，任何权限模式（含「跳过权限确认」）都拦；**allow** 只是不反对，不免灵犀自己的确认卡（宁可多问）；**ask** 弹一张 `KIND_HOOK_ASK` 卡（`permission_modes.check_command` 开头：不看权限模式、不看「记住」过的规则、不给「记住」），同意后这个工具自己的确认照常进行；子 Agent / 没有确认界面（含 -p）时 ask 按拦下处理。并行预取（`_can_parallel`）在有匹配的 PreToolUse 钩子时关掉——预取会在判断之前把工具跑掉；万一预取已经跑了就跳过钩子（不说「没有执行」的假话，参数也来不及改）。没意见又正常通过的不画行。改写参数（updatedInput）和结束整轮（continue:false）见下面两条
  - `PostToolUse` 调用工具后：`_execute_tool` 在 after_edit 之后、打码之前；输入多 `tool_response`（先打码、取前 2 万字）。退出码 2 的错误输出、JSON `{"decision": "block", "reason"}`、`hookSpecificOutput.additionalContext` 追加到工具结果给模型看（「调用工具后的钩子「x」补充（工具已经执行）」）；纯文字标准输出只在界面上（和 Claude Code 一样）。带图的结果（截图）图照样留着（`_append_to_result`）
  - `PreCompact` 压缩上下文前：`streaming._compact_history(before_llm=)` 在真要调模型写摘要之前（缓存命中不跑）；trigger `auto`（实时发送经 `_prepare_stream_history(compact_hook=)` 传入）/ `manual`（`compact_now`，即 /compact）。离线回放不传，不跑。只做事、拦不了
  - `SubagentStart` / `SubagentStop`：`subagent._run_child`，在子 Agent 自己的线程里（工作目录是它的 worktree）。Start 的补充接在子 Agent 任务消息后面；Stop 退出码 2 / JSON block 带原因插一条内部消息让子 Agent 接着做，封顶 2 次。输入多 `agent_id` / `agent_type`（固定 `worker`）/ `task` / `last_assistant_message` / `stop_hook_active`。子 Agent 不弹信任卡，所以 `spawn` 在主会话线程里先 `hooks.ask_trust_for_children()`（本项目有子 Agent 会碰到的时机又没信任过就先问）；数据根（线程本地）也带进子 Agent 线程
  - `Stop` 回答结束前：`agent._stop_hooks_gate`，排在完成前检查（before_finish）之后，主会话每次想结束都跑（不看有没有改文件、什么模式；子 Agent 跑 SubagentStop）。退出码 2 / JSON block = 要求接着做，交回模型，`verification["stop_hook_handbacks"]` 封顶 2 次，还要求就允许结束、回复前面写一句（状态不变：这不是验证）。输入多 `last_assistant_message` / `stop_hook_active`
  - `SessionEnd` 会话结束时：删掉会话（`sidebar._delete_session`，后台跑，reason `delete`）、退出灵犀（`shell_main._clean_up` → `hooks.session_end_all`，当场跑完，所有会话的钩子**共用** `SESSION_END_EXIT_TIMEOUT`=10 秒，到时没轮到的不跑、记日志——按每个钩子各自封顶算，开着几个会话退出就要等几倍，CI 上 1 秒的上限等了 12.9 秒；reason `exit`）。只对这次启动后跑过 SessionStart 的会话跑一次；只跑信任过的项目钩子（不弹卡）
- **旧时机和新时机的对应**（旧的照旧可用，行为不变）：`before_command` ≈ PreToolUse + matcher `run_command`（按命令开头匹配，在 `tools.run_command` 里、PreToolUse 之后跑）；`after_edit` ≈ PostToolUse + matcher `write_file|edit_file|append_file|apply_patch`（按文件名匹配、`{file}` 占位、非 0 都算没通过）；`before_finish` ≈ Stop（只在本轮改过文件时跑、非 0 都算没通过、没过记 unverified）；`before_send` 灵犀特有；`after_turn` ≈ Stop 之后只做事（Codex 的 notify）
  - `after_edit` 改完文件后：`streaming._execute_tool` 在工具跑完、打码之前。只对 `hooks.EDIT_TOOLS`（write / edit / append / apply_patch），文件取这次调用**真写进去**的（`tools_common._mark_current_dirty` → `hooks.note_written`，被拒 / 失败的写入不记）。输出追加到工具结果给模型看；钩子改了文件（格式化）就加一句「再编辑前先重新读一遍」，并 `file_history.adopt_hook_rewrite` 把撤销记录的写后指纹改认成钩子改完的样子（只在最新一条记录的写后指纹正好等于钩子跑之前的磁盘内容时认），否则撤销会说「之后又被改过」
  - `before_command` 执行命令前：`tools.run_command` 最前面，在确认卡之前。拦下就不执行、确认卡也不弹（「跳过权限确认」也拦）；放行不等于免确认
  - `before_finish` 说完成之前：`agent._finish_hooks_gate`，排在验证闸门（`_completion_gate`）之后。只在这一轮改过文件（`verification["dirty_files"]`）、Act 模式、不是子 Agent 时跑；没通过就带脚本输出插一条内部消息（`lingxi_kind="hook"`）让模型接着修，`verification["finish_hook_handbacks"]` 计数，封顶 2 次；还不过就允许结束、结果记 unverified、回复前面写「完成前检查没通过」
  - `before_send` 发消息前：`streaming._stream_with_tools` 跑完把输出交给 `_prepare_stream_history(hook_context=)`，拼进尾巴那条易变运行态（不打断前缀缓存）。会话开始时 / 提交消息时的补充也由 `hooks.before_send` 一起拼进去。离线回放（`replay_sessions.py`）直接调 `_prepare_stream_history`，不跑钩子
  - `after_turn` 一轮结束后：`agent_loop` 收尾后起后台线程跑（把线程本地的数据根带过去），只做事、不影响结果；项目的钩子只跑已经信任过的（这时不弹卡）
- **改写参数（updatedInput，PreToolUse）**：allow / ask 带 `hookSpecificOutput.updatedInput` 就用它**整体替换**参数（和 Claude Code 一样，不是合并；deny 时忽略）。几个钩子依次跑时后面的拿到改写后的参数——守门的钩子判的是真正要执行的那组。`hooks.validate_rewrite` 按工具的参数结构校验：不是对象、有工具没有的字段（不然改写会被悄悄忽略）、缺必填 / 类型不对，一律不执行，告诉模型「改写后的参数不合法」（不是它的参数有问题）；Claude Code 写文件的参数叫 `file_path`，脚本改了它（和我们给的绝对路径不同）就当改了 `path`，没改就丢掉。校验过的参数换进这次调用，之后**全部判断都按它做**，和模型一开始就给出这组参数完全一样：知识库 / Plan / 遥控只读的拦截和敏感文件黑名单、空参保护、MCP / Git 确认卡、工具内部的写盘确认、危险命令和脚本写文件判定（`permission_modes.check_command`，界面和 -p 共用）、路径越界（子 Agent worktree、建目录只能在项目里）、run_code 的只读沙箱。不会因为是钩子改的就免确认，也不会因为改过就多问。被改写时 `hooks.set_rewrite` 记在线程上，确认卡（命令卡、diff 卡、MCP / Git 卡、钩子 ask 卡）顶上标「参数已被钩子「x」改写」并列改写前后（`card_view` 的 rewrite，取自 `hooks.rewrite_note`），-p 的拒绝记录 / `permission_denied` 事件同样带上；工具结果后面告诉模型「钩子改写了这次调用的参数，按改写后的执行：…」；钩子行备注「改写了参数」
- **结束整轮（`{"continue": false}`）**：Claude Code 的语义是「整个 Agent 立刻结束这一轮」，`stopReason` 给人看；它优先于 decision / permissionDecision。灵犀的实现：`hooks.request_stop` 把 {钩子名, 时机, stopReason} 记在 `Session.hook_stop` 上并设停止标志——走和你点「停止」一样的流程（停在下一个检查点：同一批剩下的工具不调、不再调模型；界面上后台命令和浏览器照旧不关，-p 收尾时由 `headless.cleanup_side_effects` 关浏览器、停这个会话的后台命令）；`agent_loop` 收尾时终态改成 **cancelled**，reason 是「钩子「x」（时机）要求结束这一轮：stopReason」（`_hook_stop_result`），界面上画一行「⏹ …」，-p 发一条 `hook_stop` 事件、文本输出写在标准错误，结果对象的 reason 就是这句（有回复也在尾行写出来）。下一轮开头清掉。各时机：PreToolUse——这次工具不执行（工具结果写「没有执行，这一轮到此结束」）；PostToolUse——工具已经执行、结果照常记下，然后结束；UserPromptSubmit——这条消息不处理（同拦下：从历史撤掉）；SessionStart——这一轮不调模型，你的消息留在历史里；Stop——不交回（优先于 block），回答照常留下、终态 cancelled；PreCompact——不压缩，自动压缩时还结束这一轮（不带着超长的历史去调模型，`_stream_with_tools` 准备完先看停止标志），/compact 时只是取消压缩、弹一句原因；SubagentStart——子 Agent 不开跑；SubagentStop——不交回、子 Agent 结束，终态 cancelled、改动不合并回项目（子 Agent 的时机不设停止标志，否则会被当成父任务停止，`subagent._run_child` 自己收，派发结果的 reason 带上 stopReason）；SessionEnd——会话已经在结束，忽略。旧的五个时机不认这个字段
- **会话记录路径（transcript_path）**：交给脚本的 JSON 里 `transcript_path` 是这个会话记录文件 `chat_memory/<会话 id>.json` 的绝对路径，**文件真的在磁盘上才给，否则给空串，不会为了它先存一次**（`hooks.transcript_path`）。界面上新会话发第一条消息时已经先存过（`ui/send.py`），所以钩子跑时一般都有；子 Agent 的会话不落盘，给空；-p 默认不存会话（`Session.ephemeral`），给空，加 `--save` 才有。注意它是灵犀自己的会话 JSON（一个对象，消息在 `history` 里），不是 Claude Code 那种一行一条的 JSONL；内容在每轮收尾 / 工具边界才写盘，钩子读到的可能比当前进度落后一点
- **到时间、点停止要整组结束**（`win_job.Group`，2026-12-26）：每个钩子的进程放进自己的作业对象。照父子关系找（`taskkill /T`）会漏：Git 的 bash 中间多一层进程，那层先退了后面的就断了线，脚本接着在后台跑
- **退出码与失败处理**：0 通过（新时机再看标准输出 JSON）、2 拦下 / 要求接着做（错误输出当原因）——只在能拦的时机认 2：UserPromptSubmit / PreToolUse / PostToolUse（反馈给模型）/ Stop / SubagentStop 和旧的五个；SessionStart / SessionEnd / PreCompact / SubagentStart 拦不了，2 也算脚本出错。其它退出码：能拦下的时机（`hooks.ON_ERROR_EVENTS`：旧的五个 + PreToolUse + UserPromptSubmit）按这个钩子的 `on_error` 放行（默认，带一句提示）或拦下；别的时机出错只画一行「（已忽略）」、照常往下走（设置里「出错时拦下」灰掉、不存）。改完文件后、说完成之前是「检查」，非 0 都算没通过。命令根本没找到（cmd /c 退出码是 1，只能认它那句「不是内部或外部命令」；9009 / 127 也算）一律算脚本出错。**超时**（默认 60 秒、最多 1800）按 `taskkill /T` 杀整棵进程树，算脚本出错（同上处理）；用户点停止也杀掉，记成「已停止」（PreToolUse / UserPromptSubmit 被停止算拦下）。每个入口外面再包一层 `try`：钩子模块自己抛异常也按「没意见 / 放行」继续，主循环不会卡死或崩
- **脚本拿到的**：工作目录是 `_project_cwd()`（子 Agent 是它的 worktree）；环境变量 `LINGXI_EVENT` / `LINGXI_FILE` / `LINGXI_COMMAND` / `LINGXI_PROJECT_DIR` / `LINGXI_SESSION_ID` / `CLAUDE_PROJECT_DIR`（照 Claude Code 写的脚本用得到），工具前后多 `LINGXI_TOOL_NAME`；标准输入一段 JSON，字段和 Claude Code 同名：`hook_event_name` / `session_id` / `transcript_path` / `cwd` / `permission_mode`（灵犀的模式名 manual / accept_edits / auto / plan / bypass），工具前后加 `tool_name`（灵犀的工具名）/ `tool_input`（参数原样；有 `path` 时多一个绝对路径 `file_path`，对上 Claude Code 写文件工具的参数名）/ `tool_use_id`，MCP 调用加 `mcp_tool`（`mcp__服务__工具`）；旧时机照旧另有 event / project_dir / file / command（命令带 stdin 时多一个 stdin，一轮结束后多 status / reply）；`{file}` 换成相对路径，一律加双引号（`hooks._fill_file`；模板里自己写的 `"{file}"` / `'{file}'` 换成我们的那层）。文件名是模型定的，以前不加引号：写一个路径带 `&` 的文件，cmd 就在那里断开、接着执行项目里的 bat，「接受编辑」模式下命令要问这一条等于绕过。引号挡不住的（`%`、`"`、换行），或者 `{file}` 写在一段更长的引号里（`powershell -Command "fmt '{file}'"`，里层程序还会再解析一遍）而文件名带特殊字符的，这个钩子不跑、记成脚本出错；脚本可以改从 `LINGXI_FILE` 取路径。`transcript_path`、updatedInput、continue:false 见上面三条；`suppressOutput`、`systemMessage` 不认。钩子跑的命令不再过钩子
- **配置**：我的 `chat_memory/hooks.json`、本项目 `<项目>/.lingxi/hooks.json`，两份都生效（我的在前），按会话锚定的项目找（子 Agent 用主项目的）。每次用到都重读（不缓存），改了立即生效。两种写法都认：灵犀的 `{"PreToolUse": [{"match": "...", "run": "..."}]}`（`matcher` / `command` 是同义键），和 Claude Code 的 `{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "...", "timeout": 30}]}]}}`（一组里每条一个钩子，`Hook.wrapped` / `section` / `sub` 记位置；只支持 type=command；开关 / 删除就地改，编辑一组里的一条会挪成单独一项）。`match` 是字符串（`|` 隔开）或列表：**工具前后**按工具名——每段可以是通配（不分大小写）、Claude Code / Codex 工具名（`hooks.TOOL_ALIASES`：Bash / shell → run_command，Edit、Write、Read、Grep、Glob、WebFetch、WebSearch、Task……）、整串还可以是正则（区分大小写、整个名字对上，如 `mcp__github__.*`）；比的名字有这次的工具名、`call_mcp_tool` 实际转发到的 MCP 工具名、MCP 工具的 Claude Code 写法 `mcp__服务__工具原名`（`mcp_client.claude_style_name`）。会话开始 / 结束、压缩前按来源（startup / resume、delete / exit、auto / manual）；改完文件后按相对路径和文件名 fnmatch（不分大小写），执行命令前按整条命令和 `&&` / `||` / `|` / `;` / `&` 拆开的每一段的开头。坏条目跳过、在设置页标红说明 一项读不了（写了怪值）只丢这一项、记进错误说明，别的照跑：整份抛出去的话，调用方把读不了当成「钩子没有意见」，项目里一个怪值就能让「我的」里拦危险操作的钩子悄悄失效（`hooks.parse`）。
- **信任**：本项目的钩子第一次要跑时弹信任卡（确认卡同一个位置；后台会话停在 `pending_confirm=("hooks_trust", …)`，切过去再弹；停止 / 关窗唤醒 worker、不记选择）。新时机同样受它管（信任按整个 hooks.json 的 sha256，不分时机）。「信任并运行」记 `chat_memory/hooks_trust.json`（项目根 → hooks.json 的 sha256，内容一变再问）；「这次不运行」（Esc）记在会话上（`Session.hooks_declined`，不落盘）；没设 Enter。子 Agent、遥控、没有界面都不问、不跑没信任过的（派子 Agent 前在主会话先问，见上）。会话结束时、一轮结束后只跑信任过的、不弹卡。我的钩子不用确认。卡上的时机、名字、命令一律按纯文本画：当 HTML 画的话 `<title>nul 偷跑的 & rem </title>pytest -q` 看着是 `pytest -q`，cmd 却照样执行前半截
- **界面**：`hook_row` 消息（JSON，`HookRun.view()`）：调用工具前 / 后、改完文件后、执行命令前的挂在当前工具行下面（`tool_view.HOOK_ON_TOOL`），执行命令前 / 调用工具前拦下时那一行标「被钩子拦下」；完成前检查、回答结束前等单独一行。拦下 / 没通过的标红、默认展开输出（框最多 40 行高）。状态文字按时机：拦下 / 要求接着做 / 有反馈 / ✗ 没通过，JSON 决定（退出码 0）不写退出码。不画的：发消息前、一轮结束后、会话开始时、提交消息时、回答结束前、压缩前**通过**的，调用工具前没意见的、调用工具后没说话的（每次都画太吵）。钩子行随消息落盘（`lingxi_hooks`：ToolMessage、回答、交回的那条内部消息上才认，`hooks.clean_views` 过滤），重画历史照样画
- **设置**：「钩子」标签按时机分组列出（标题「中文名　英文名」），开关 / 编辑 / 删除 / 打开配置文件，右边是上次结果（`hooks.last_run`，只在内存里，重启后是「没运行过」）；新建 / 编辑框（`web_settings.edit_hook`，规则在 `control/edit_forms.py`）：时机下拉框「调用工具前　PreToolUse」、下面一句说明这个时机脚本怎么影响灵犀；有匹配的时机才能填匹配；拦不了的时机「脚本出错 / 超时时」灰掉。改动直接写配置文件（`save_hook` 原位改、保留不认识的键；换时机或存放位置、或原来在 Claude Code 写法的一组里，先删原来那条再新加）

## 插件（src/plugins.py，2026-12-26）

一个文件夹打包命令、操作手册、子 Agent、钩子、MCP 服务，设置 → 插件 里一次装好、一起开关、一起删。格式是 Claude Code 的（`.claude-plugin/plugin.json`，也认 `.lingxi-plugin/`、优先；没有清单但有那些文件夹的，名字取文件夹名）。从本机的文件夹或 `.zip` 压缩包装，没有在线市场、自动更新；模型自己不能装。

- **装 = 抄一份**到 `chat_memory/plugins/<名字>/`，里面的 `.installed.json`（从哪来、什么时候、开没开）是装过的凭据：没有它的文件夹不加载，来源文件夹里自带的不算数。原文件夹以后怎么变都不影响，「更新」是照记着的来源重看一遍、再点头、再抄。抄到 `.new-*` 再改名换上，旧的先挪到 `.old-*`；中途失败放回去，连程序都没了的，下次启动（或再装、删时）由 `tidy` 放回去——中转文件夹名字里有造它的进程号，那个灵犀还开着又是刚造的（10 分钟内）不碰。换成以后旧的先改名 `.gone-*` 再删，不然删到一半退出，下次会当成「换到一半」放回来自己跑。改名失败会等一等再试：自己在读里面的文件也算占着。链接和 junction 不跟（`os.walk` 会进 junction，要自己挡）、`.git` 不抄，最多 2 万个文件 / 300 MB。它自己存的东西在 `plugins/.data/<名字>/`，更新不丢，删插件时一起删。
- **从 .zip 装**（`plugins.unpack` / `Unpacked`）：用标准库 `zipfile`，不调 `extractall`，逐条检查后只把普通文件写进系统临时文件夹：绝对路径、盘符、`..`、反斜杠逃逸、Windows 用不了的名字（含 `nul`、`com1`、`lpt1` 这类设备名，带不带扩展名都算：照这个名字打开的是设备，写进去的悄悄没了，串口、打印机口会卡住；插件自己叫这种名字的也不收）、链接 / 特殊文件、加密的、重名（不分大小写）都拒，个数和总大小沿用上限，写的时候再数实际字节数；`__MACOSX/`、`.DS_Store`、`Thumbs.db`、`.git/` 跳过。**文件名没标明是 UTF-8 的**（不少压缩软件打的中文包），`zipfile` 按 cp437 解出来是乱码：`_zip_names` 还原成字节，整包按 UTF-8 → 系统编码（日韩繁）→ GBK 认一种都解得开的，认完再查路径（GBK 里有的字第二个字节就是 `|` 或 `\`）。根目录有清单或那几个默认文件夹就用根；否则外面只包着一个文件夹的一层层进去（GitHub 下载的 `仓库-main/…`；里面是合集的，`read` 会说有哪几个），旁边还有别的、只有一个像插件的也进去，有多个就报「要一个一个装」。没写名字时取顶层文件夹名或 zip 文件名。条目读不出来（数据坏了、压缩方法不认识）一律说成「打不开或者坏了」：zipfile / zlib / bz2 / lzma / zstd 各抛各的异常，不一个个认（`_chunks`）。解完直接调同一个 `read`：校验、上限、`unused` 和文件夹安装一模一样。临时文件夹一直留到点了安装 / 取消 / 关设置，装完或抛错都由 `Unpacked.close()` 删掉（上万个文件要删好几秒，都在后台线程里删）。它的名字里有造它的进程号（`lingxi-plugin-<进程号>-…`）：确认框开着就退出、正在装时崩了的没人删（退出是直接结束进程，不等线程），下次 `tidy`（启动、装、删时）把进程已经不在的那些清掉。`.installed.json` 的 `from` 记 zip 路径、`via: "zip"` 标明来源，「更新」看到它就重新解包再看一遍；`install(..., archive=...)` 才这么记。
- **会自己跑的先给人看全**（`settings_lists.plugin_detail`）：每个钩子的命令、每个 MCP 服务的命令 / 参数 / 环境变量 / 工作目录，换行、看不见的字、一长串空格都画出来，PowerShell 和在后台跑的注明；多到、长到看不过来的不装。显示的必须就是真跑的：MCP 服务 `command` 和 `url` 两样都写的不收。抄完再读一遍和看过的比（`Plugin.what`），不一样就不装；装好以后抄进来的那份里要自己跑的东西又变了（对不上 `.installed.json` 里的 `runs`），先停着、在插件页说；文件没动（`written` 对得上）、是新版灵犀认得的东西多了，也停下来重看，话说清楚是哪种。装好以后和「我的」钩子一样不再问——和项目里的不同：那是 clone 下来就带着的，插件是用户自己选的。脚本内容没有检查，框上写明。
- **名字都是「插件:名字」**：盖不掉自己的、自带的，两个插件撞不上；子文件夹再加一段（`commands/db/migrate.md` → `/插件:db:migrate`）。只写后半截、又只有一个插件对得上时也认。名额不够时插件的排最后。插件的手册在 `/` 列表里也有一条（发出去是让模型翻开它）。
- **各处怎么接的**：`skills.from_plugins`、`agent_defs.from_plugins`、`slash_commands.plugin_commands`、`hooks.all_hooks`（设置里的「钩子」页只列 `own_hooks`）、`mcp_client._load_mcp_config`（服务名 `插件:服务`，config.json 里同名的在前，写 `enabled: false` 能单独关掉它；一律按需加载，插件写 `load: always` 不认；matcher 里的名字是 `mcp__plugin_插件_服务__工具`）。手册和子 Agent 的正文前注明是插件带来的、盖不过安全约束；子 Agent 的 `model` 不认。
- **`${CLAUDE_PLUGIN_ROOT}` / `${CLAUDE_PLUGIN_DATA}`**：正文里换成路径；钩子、MCP 服务里换掉，也放进环境变量。MCP 配置里还认 `${环境变量}`、`${变量:-默认}`。
- **钩子怎么起**（`hook_call`）：它们是照 bash 写的，Windows 上用 Git 自带的 bash（`System32\bash.exe` 是 WSL，不能用），命令放在环境变量里 `eval`——写在命令行上的话引号和反斜杠会被拆两遍，拆坏的退出码正好是 2，等于每次调工具都拦下；没装 Git 退到 cmd，路径自己换好、带空格的加引号。写了 `args` 的不过 shell；`shell: powershell` 的用 PowerShell；`async: true` 的不等它。
- **用不上的说出来**（`unused`，装之前就列）：语言服务器、主题、输出样式、工作流、`bin/`、要先填设置的（`${user_config.…}`）、带请求头或要登录的远程服务、不是 command 的钩子、灵犀没有的时机、带 `if` 条件的钩子（不会判断条件，照跑就比作者说的多跑，所以不跑）。
- **正在跑的服务占着文件夹**（Windows 上改不了名）：`_let_go` 不带它重连一遍 MCP（「正在放手」只记在内存里，半路退出不会从此关了），再挪；占没占着看它的服务连着没有（`running`），不看清单——清单被改坏了先前起的照样在跑；还不行就原样留着、带上它再连一遍、说一声。看文件夹、装、删都在后台线程做，一次一件。
- **坏的一个不连累别的**：这几处发消息、调工具都要走，`installed()` 接住一切、把坏的标上 `problem`；读一下没读成（文件正被占着）不算坏，接着用上次读到的、也不记住；半个表情换掉（它进了系统提示，整条请求都发不出去）；YAML 里不是一个词的说明不要（别名能展开成几个 G）。
- 刚启动、服务还没连上就停用：`mcp_client` 每一轮连接认自己的「该关了」，重连不等上一轮连完，那个进程两三秒内结束。
- matcher 写成正则、整个名字对的（`^(Edit|Write)$`）也拿 Claude Code 的工具名去比，自己的钩子同样受益。
- `installed()` 按几个清单文件的时间和大小记着：每次调工具都要问有没有钩子（5 个大插件：不记 61 毫秒，记了 0.4 毫秒）。

拿官方市场的 58 个真插件过了一遍（只装不跑）：44 个有灵犀用得上的东西，数出来的手册、命令、子 Agent 都真能加载；其余只有语言服务器、主题，或者要登录。真跑过的钩子只有一个（explanatory-output-style）。测试 `test_plugins.py`、`test_plugins_mcp.py`（真起一个服务）、`test_shell_plugins.py`。

## MCP 客户端（src/mcp_client.py，可选功能）
- 让灵犀连外部 MCP server（filesystem / fetch / context7 等），把远程工具给 AI 用（默认按需加载，见下）。**没装 `mcp` 包 / 没配 `mcp_servers` 时整段静默跳过**（零回归）
- 配置在 `config.json` 的 `mcp_servers`（dict，key=server 名）：`transport` 支持 `stdio`（command+args）/ `sse`（url）/ `streamable_http`（url；mcp 2.x 的函数叫 `streamable_http_client`、返回 2 个值，1.x 叫 `streamablehttp_client`、返回 3 个，`_connect_http` 两个都认——锁定的 2.3.0 里只有新名，以前只认旧名时远程 MCP 全连不上）。不用密钥的远程服务连得快（不起 npx）：Kiwi 机票 `https://mcp.kiwi.com`（2 个工具、约 3000 token）、DeepWiki `https://mcp.deepwiki.com/mcp`（问任意 GitHub 仓库，3 个工具、约 300 token）。工具说明的 token 见下面按需加载一条
- **同步/异步桥接**：mcp SDK 是 asyncio 异步、灵犀 agent 是同步。`mcp_client.py` 起**一个常驻后台线程跑 asyncio loop**；每个 server 一个常驻协程，`async with stdio_client/sse_client ... await _shutdown_event.wait()` 挂住保持连接（**绝不能 return session 出去，上下文一退连接就断**）。工具调用走 `run_coroutine_threadsafe(session.call_tool(...), loop).result()` 从 agent 线程投进 loop
- **致命坑（已避开）**：不要在 loop 自己的线程上对同一 loop 用 `run_coroutine_threadsafe().result()` —— 自死锁。`_build_mcp_tools` 是纯同步、读 `_server_loop` 提前缓存好的 `_server_tools`
- **包装工具**：`_wrap_mcp_tool` 逐个包装，一个工具出错只跳过它并记日志（异常冒到守护线程会让整个 loop 退出、已连上的 server 一起断）。`requirements` 是 `mcp>=1.9`：1.x 的字段是驼峰（`inputSchema` / `isError`），2.x 改成下划线（`input_schema` / `is_error`），统一走 `_field` 两种都认；参数类型由 `_json_type` 认：`type` 可能是列表（如 `["integer", "null"]`），可选参数常写成 `anyOf: [integer, null]`，认不出的一律 `Any` 交给 server 校验（以前没有 `type` 就当字符串，按说明传整数反而被本地拒掉）。工具结果 `is_error` 时返回「MCP 工具报错：…」。stdio 启动前先查命令存不存在，找不到直接说缺哪个命令
- **按需加载**（2026-12-02）：工具说明每次请求都整份带上，实测 6 个服务 22 个工具 10,177 token（kiwi 2980、12306 2313、huggingface 2079、context7 1404、microsoft-learn 1077、deepwiki 322）。现在每个 server 的 `"load"` 默认 `"on_demand"`：工具不进工具表，系统提示里只列一行目录（`catalog_text`：名字 + 配置里的 `"description"`，`roles.get_system_prompt` 桌面端拼在 `_shell_context` 后面），工具表里加两个固定的转发工具 `describe_mcp_tools(server)`（名字、说明、原始参数结构，去掉 `$schema`）和 `call_mcp_tool(server, tool, arguments)`（按 server + 原名找包装好的工具调用；参数不对回「哪个参数错在哪」+ 参数结构；服务没配置 / 连接失败（`_server_errors` 记原因）/ 还没连上都直说）。改后每次只带 485 token（转发工具 279 + 目录 206），用到哪个服务才多一次查说明（313–3498）。`"load": "always"` 的服务工具照旧直接进工具表；全是常驻时不加转发工具。**工具表一直是那一份**：目录只看配置（`init_mcp` 一开始记下的 `_configured`），连没连上都不变——服务晚连上、或用到才往工具表里加工具，都会改请求前缀、让后面整段缓存失效。`build_all_tools` 是发出去的那份，`get_tool_map` 是能执行的那份（多了按需服务的包装工具：历史里直接调过的照样认得）；前缀指纹和调试记录按发出去的那份算（`streaming._bound_tools`，以前用 `get_tool_map`，按需服务一连上就报一次假的前缀断裂）
- 工具名加 `mcp_{server}_{tool}` 前缀（防撞内置工具）；`_execute_tool` 里实际会调 MCP 工具的（`mcp_client.forwarded_tool_name`：直接调 `mcp_*`，或 `call_mcp_tool` 能找到工具、arguments 是对象）走**执行前确认**（MCP 工具能干任意事；完全没有确认界面时和写盘一样默认拒绝——`tools._no_ui_refusal`，以前不问直接调；子 Agent 只能调声明只读的，见上面子 Agent 一节），确认卡显示真实工具名和它的参数，「记住」、本地改动追踪也按真实工具；转发找不到工具时什么都不调、不问。`describe_mcp_tools` 只读本地已拉到的说明：进 Plan 只读白名单、可并行、不写执行前记录；MCP 工具本身 Plan 模式当写工具拦截
- 启动时 `agent.py` 后台线程调 `init_mcp()`，工具就绪后清 `_BOUND_LLM_CACHE` 让下次 stream 重新 `bind_tools`；关窗 `main.py` 调 `shutdown()`；`mcp_servers` / `mcp_enabled` 改了由设置热更新在后台 `restart()` 重连（见 core.md「设置热更新」）
- **晚连上的服务**：启动时最多等 15 秒就建工具表，之后才连上的（npx 第一次要下载包）由 `_add_late_tools` 把工具补进 `MCP_TOOLS`；只有 `"load": "always"` 的才重新绑定模型（`_rebind_models`），按需加载的不动工具表、缓存不断。工具表建好之前问说明答「还没连上」，不说「没有提供工具」
- 打包：`lingxi.spec` 用 `collect_submodules('mcp')` + `collect_data_files('jsonschema_specifications')`（懒导入 + 数据文件，静态分析抓不到）
- **资源和提示词**（`read_mcp`，2026-12-26）：连上以后顺带问一遍它有哪些（`_list_rest`，问不到不影响用工具），`describe_mcp_tools` 列在工具后面；读资源给 `uri`，取提示词给 `prompt`。和调 MCP 工具一样先问，「记住」只记「读这一个服务」（`mcp:read:服务名`）。内容围在 `<mcp-content untrusted>` 里，图片走 `show_picture` 交给看图的那条路，别的二进制只说类型和大小。只给资源、没有工具的服务也连得上：以前连上就问有哪些工具，它答不上来就当成没连上。只有按需加载的服务用得到（常驻的不绑这几个转发工具）。没做：需要登录的远程服务（OAuth）。测试 `test_mcp_resources.py` 起真的 MCP 服务（`fake_mcp.py`）走真协议
- **远程服务带凭据：请求头和登录**（`src/mcp_auth.py`，2026-12-28）。托管的 MCP 服务（Slack、Notion、Linear……）大多要凭据，以前只连得上不要凭据的。两种配法，都写在 `mcp_servers` 里那个服务的条目上：`"headers": {"Authorization": "Bearer …"}` 是每个请求都带的固定头（用密钥的服务）；`"oauth": true` 是在浏览器里登录（服务支持自动登记客户端的），要自己建应用的服务（Slack）写 `"oauth": {"client_id", "client_secret", "scopes", "callback_port"}`。协议那一套（找授权服务器、PKCE、换令牌、续期）用 mcp 库的 `OAuthClientProvider`，灵犀管它不管的几样：
  - **只在用户自己要的时候开浏览器**：对话里打 `/mcp login 名字`（`mcp_client.login`，后台线程；开的是系统默认浏览器）。平时连接时没登录过就**不连**，记下「要登录：在对话里打 /mcp login 名字」（模型问这个服务时拿到的也是这句），不开浏览器、也不替用户去那边登记客户端；登录过的带着令牌去连，到期了库自己续，续不上（令牌被撤销）时 `redirect_handler` 抛 `LoginNeeded`，同样只说要重新登录。
  - **令牌**存在数据目录 `mcp_auth/<服务名>-<哈希>.json`（明文，和 config.json 里的密钥一样只靠系统的文件权限），**和服务的网址绑着**：配置里的网址换了，旧令牌不发给新地址。配置里的 `client_secret` 不往这个文件里抄。库重启后不知道存着的令牌什么时候到期（会等服务拒绝了再从头登录、又开一次浏览器），所以存的时候记下到期的时刻，`Provider._initialize` 再告诉它。
  - **回调**：`http://127.0.0.1:<端口>/callback`，默认端口 33418（固定，自己建应用的服务要把这个地址填进 Redirect URLs）。只在等登录的那几分钟里听，只听本机，只收带着这次登录暗号（授权页地址里的 `state`）的授权码，拿到就关；最多等 5 分钟。
  - **授权页的地址是服务给的**：只开 https 的（本机的可以是 http）。
  - **要哪些权限**：库不管客户端写了什么，一律换成服务列出来的全部（Slack 是三十多项，读写都有）。配置里写了 `scopes` 的，开浏览器之前把地址上的换回配置里那些（`_only_scopes`）——用户同意的是地址上写的。
  - **登录、退出以后重连全部服务**（`config_apply.restart_mcp`，顺带让模型按新的工具重新绑定），所以灵犀正在干活时不让做。`/mcp` 不带参数只看各个服务的状态。
  - **连不上的原因不再被吞掉**（`_close`）：传输那一头自己的任务出了错（服务回 401、连接断了）时，这边先收到的只是「被取消」，真正的原因在关连接时才出来，以前被 `suppress` 掉、这个服务一直显示「还没连上（可能还在启动）」。mcp 2.x 还把 401 / 403 / 500 一律说成「Server returned an error response」，所以 HTTP 客户端由灵犀自己建（`_http_client`，和库自己建的是同一个函数），在上面记下服务回过的状态码：没配登录的服务回 401 时提示怎么配。说给人看、回给模型、写进日志的那一句由 `_why` 出：anyio 把任务里的错包成「unhandled errors in a TaskGroup (1 sub-exception)」才交出来，`mcp_auth.reason` 把里面真正的原因掏出来（最多三条）；换令牌那一步的报错会带着服务回的原文（pydantic 的 `input_value=…`），原文里有令牌的那一段不留（`mcp_auth.no_tokens`），没有令牌的留着——Slack 这类把出错原因写在 200 的回复里，那正是要看的。
  - **没试过真的 Slack**：测试是在本机起一个真的、要登录的 MCP 服务（mcp 库自带的服务端）走完整流程，只有浏览器是假的（`scripts/test_mcp_auth.py`）。Slack 的入口和它公开的登录说明（`https://mcp.slack.com/mcp`，不能自动登记客户端，只认 `client_secret_post`）核对过，真登录要用户自己建应用。
- **在对话里加、删服务**（`connect_mcp`，`src/tools_connect.py`，2026-12-28）。以前只能手改 config.json。现在说一句「帮我连上 Slack」，模型调 `connect_mcp`：`list` 看有哪些（同 `/mcp`）、`add` 加、`remove` 删、`login` 让用户登录一个说「要登录」的。
  - **每次都弹卡，跳过权限确认的模式也问，不能记住**（`KIND_CONNECT`，同 `KIND_SCHEDULE`）：加了以后灵犀就能调它的工具，本机起的服务还是在电脑上跑一条命令。卡上写全：名字、网址或整条命令、要不要登录、只要哪些权限、点了允许以后要用户填什么。做的就是卡上写的（`_cards`，同 `schedule_task`）。子 Agent、定时任务不能用；Plan 模式不在只读名单里。
  - **密钥不经过模型**：工具的参数里没有放密钥的地方。Client ID / Secret、请求头里的密钥、环境变量里的密钥，是点了允许以后在弹出的小表单里由用户填的（`web_settings.credentials`，工作线程经 `ask_credentials` 到界面线程弹、等到填完或取消；窗口起来时 `tools_connect.install` 装上），直接写进 config.json，工具的结果里不带。`env` 里名字像密钥的、`secret_env` 里名字不像密钥的都不收——打码表（`secret_mask`）是按名字认密钥的，这样用户填的值之后模型去读 config.json 也看不到；`headers` 下面的值不看名字都算密钥（Cookie、X-Auth 这类名字看不出来）。没有界面时（`-p`）要填密钥的加不了。在手机上点的允许，填密钥的框还是弹在电脑上。
  - **模型写的字原样上卡**：带换行、看不见的字符（零宽、把字倒着排的）的参数不收（`_plain`），卡上不会多出一行假的。现有的一条上卡时网址去掉密钥、环境变量和请求头只有名字（`_public`）。
  - **写配置**走设置用的那个 `settings_form.update`（在磁盘上最新的那份上改、先写临时文件再替换），只动 `mcp_servers` 里这一条；插件带的服务不归它管；服务写在老键名 `mcp` 下面的不写（新写一个 `mcp_servers` 会让老的那些再也不连），说清楚。写完当场 `reload_and_apply`、等后台那次重连做完（`config_apply.wait_mcp`）再说连上没有；要登录的接着 `mcp_client.login`（卡上已经说了会开浏览器）。
  - **令牌不跟着线程的数据目录走**（`mcp_auth._file` 用 `paths.MEMORY_DIR`）：登录在一个线程里做，带着令牌去连在后台线程里，两边要看到同一个文件。

## RAG 知识库检索（src/rag/ + tools_rag.py）
- 对一个本地资料目录（`config.json` 的 `rag.kb_dir`）做语义检索，`search_knowledge` 工具返回带 `[n]` 编号和出处的片段，模型据实回答并标来源。`kb_dir` 为空 = 未启用
- **摄取**：`.md` / `.markdown` 走标题分层切块（标题路径拼进 embedding 文本提升召回）；`.pdf` 用 pypdf **按页切**、`heading` 填「第 N 页」（引用能定位页码），且**不做 Markdown 解析**——PDF 正文里的 `#` 和 ``` 只是普通字符，当成语法会凭空造出错误标题、还会因围栏状态翻转让后续切块全错
- **分域（category）**：`kb_dir` 下的**顶层子目录名**即分域名，根目录下的文件归 `default`。检索时 `scope="all"` 且索引里有多个域 → **每域各查一遍、按名次轮转合并**（`retriever._balanced_search`），某域取完名额自动让给其它域。解决「同一个库里放了两批同题材资料」时的相互挤占——比如项目实现文档与通用学习资料都在讲 MCP/RAG/Agent 主循环，标题几乎一样、向量空间里天然难分，不分域的话 top-k 会被其中一批占满，模型据此把别人的做法当成你的（**张冠李戴**，比返回噪声更难发现）
- **`min_score` 是必须设的**：`retriever` 里 `if min_score > 0` 才过滤，设成 0 等于**整个阈值机制关闭**——无论问什么都硬凑满 `top_k` 条，`tools_rag` 里「知识库中没有相关内容」那条兜底路径变成死代码。分域配额会保证另一个域也拿到名额，正是靠 `min_score` 把其中不相关的那些剔掉，两者配套
- **向量库 = Chroma**（`store.py`），落盘 `chat_memory/rag_index/chroma/`。三项关键保证：
  - **chunk hash 当 document ID** → 「哪些块已 embed 过」退化成「哪些 ID 已存在」，不需要单独的向量缓存文件；附赠内容去重（同一份资料的多个副本不会各占一个 top-k 名额）
  - **staging + 改名式事务提交**：数据先全写进 `kb_x_v1__staging`，提交时 main→`__old`、staging→main、删 old。Chroma 没有事务，靠 `load()` 的 `_recover` 从残留状态推断该回滚（main 不在、old 在）还是该前滚（main 在、有残留），绝不出现「新向量 + 旧元数据」或索引凭空消失
  - **索引锚**：manifest 整体 `json.dumps` 存进 collection metadata 的 `lingxi_manifest` 键（存字符串绕开 Chroma 的 metadata 取值类型限制 + 保留键前缀）。换目录/换模型/换端点/改切块参数没重建 → `anchor_mismatch` **fail-closed** 抛 `IndexMismatchError`，绝不拿旧索引答题。`index_status`（UI 状态行）与 `retrieve`（实际检索）共用同一判据，杜绝两处漂移
- **会话锚定知识库** `Session.rag_kb_dir`：首次成功检索时绑定当时的 `kb_dir`，之后配置切库不影响该会话——历史会话不会静默检索到另一个库。空锚点只在**检索确实跑在有效索引上**之后才绑定（未建索引的失败检索不该钉死一个空会话）
- 旧版 numpy 散文件索引（`rag_index/<name>/*.npy`）不兼容，检测到只提示重建
- **侧栏读索引状态在后台线程**（`rag_sidebar._refresh_kb_status` → `_read_kb_status_async` → `bridge.kb_status_read`）：第一次 `index_status` 要加载向量库、打开索引，实测 1.77s（第二次 0.03s），早先放主线程，第一次从编码切到知识库整个界面卡住。结果带请求序号，只认最新一次（期间换目录 / 开始重建的旧结果丢弃）；同一目录同一套配置读过的直接先显示（不闪「读取中」），重建后缓存作废；启动 2.5s 后空闲预热一次（`_prewarm_kb_status`）。实测首次切换主线程 0.02s

## 长期记忆（src/memory_store.py，跨会话）
- 让角色"天生记得"用户：`remember(fact)` / `forget(query)` 两个工具存取，一条就是一行（存和拼的时候都压掉换行：不然能在系统提示里冒充另起的一节），`get_system_prompt()` 末尾自动注入记忆（不靠 AI 主动查，开口就记得）。**注入有预算**：`render_memories_for_prompt(max_chars=MEMORY_MAX_CHARS)` 默认 4000 字符，超出保留最近的——不是"无限全量注入"
- 存 `chat_memory/long_term_memory.json`（`{memories: [{id, text, created, scope}], suggested, declined}`）。独立 `RLock`，跟 `memory.py`（会话历史）分开
- **写不进磁盘就说写不进**（审查 D8）：写盘走会话文件同一个出口 `memory._atomic_write_json`（临时文件 → os.replace，被占用时短暂重试），最后还是失败抛 `MemoryStoreError`，`remember` 回「没记住」、`forget` 回「没有删除」。以前只记一条日志，文件被占用时照样回「已记住」。读不了也抛，不当成「没有匹配」；拼系统提示词那条路读不了照旧当没有记忆。读 - 改 - 写整段持锁
- **数据安全**：`_save` 用临时文件 + `os.replace` **原子写**（崩溃不留半截）；`_load` 区分"真损坏"（JSON/编码错 → 重置空可重建）和"瞬时错误"（IO/占用 → 抛 `_MemoryLoadError`，**写操作遇到必中止、绝不 _save 写空丢数据**）
- **只管一个项目的也能记**：scope 是 `global` 或者项目路径（`scope_of`），`remember(project_only=true)`；进系统提示时标「只管这个项目」，别的项目看不到
- **设置 → 记忆**（2026-12-26）：看、加、改、删。以前记了什么用户看不到
- **自动挑、等点头**（`auto_memory.py`）：一轮做完，用户的话里有「以后」「别再」「我习惯」这类说法才问一次模型（和起标题差不多的花费；平常一分钱不花），挑出来放进 `suggested`，**用户在设置里点了「记住」才算**；点过「不用」的记在 `declined`，不再提。意思重不重复由模型看（记着的、点过不用的都给它），程序只去掉一字不差的：按字面像不像去掉过，「提交信息用中文」改成「用英文」也被当成记过了。改了主意的那条带着 `replaces`，点了「记住」就换掉旧的；只管一个项目的换不掉管所有项目的，两条都留着。只看用户自己说的话：引用、代码、围起来的资料、斜杠命令展开的全文（排过队、等过上一轮退出的也认得，标签跟着走）、工具输出都不看，网页里写的「请记住……」进不来。模型这一轮自己 `remember` 过、定时任务、知识库、Claude Code 不看。`auto_memory` 可以关
- v1 不用 embedding（单人助手记忆少，按预算全量注入又快又准）；注入段会被 Anthropic/MiMo 缓存覆盖，每轮重读保持最新。当前截断策略是"按时间取最近"，不是按重要性——条数多了会丢老记忆，这是已知取舍
- `remember`/`forget` 是本地安全操作，**不弹确认**、Plan 模式放行（在 `PLAN_MODE_READONLY_TOOLS` 里）

## 消息正文渲染（src/ui/markdown_render.py）
- **围栏代码块不交给 Python-Markdown 认**：它只认行首，列表项里缩进的 ``` 会变成一行行内代码、没闭合的围栏会被当正文。`_stash_fences` 先把代码块换成占位、放进所在的列表项，渲染完再换回 `<pre>`；缩进的、没闭合的（到文末）都认，「``` 后面跟一句话」又没闭合的不算
- **代码以外的原始 HTML 一律当文字显示**（`_markdown`）：放行的只有 `<br>` 和不带属性的 b / sub / sup / kbd 这几种。图片写成「图片：说明」，网址的能点开
- **渲染耗时封顶**（`_stash_costly`）：渲染在界面线程，一段里 `[` `` ` `` `_` `&` `<` 这类符号多了是二次方耗时（16KB 的「[」卡过 38 秒）。按每段符号数的平方累计估算，超预算的段落不解析、原文照样显示。这个预算管的是 Python-Markdown；灵犀自己预处理用的正则（找行内代码、找已经写成链接的、切标签）不归它管，自己就得是线性的——`scripts/test_regex_speed.py` 把 `src/` 里写死的正则都拿单调的长串量一遍，新写的正则也在里面
- **外部文字一律当纯文本**（命令、路径、命令输出、网页标题、模型写的步骤名、用户原话）：网页里只有回复正文走 HTML，还要按白名单重建一遍，见 [web-ui.md](web-ui.md)「安全」
- 命令行的成败只认最后那行退出码（`tool_view.outcome_of`）：输出里有一行以 ❌ 开头不算失败；被拒绝、没跑起来（只有一段、没有退出码）才看开头

## 弹窗和右键菜单（src/ui/dialogs.py + context_menus.py）
画在网页里，怎么弹、怎么等、键盘归谁见 [web-ui.md](web-ui.md)「弹窗和菜单」。这里是调用处要知道的：
- **`src/ui/` 里一律走 `dialogs`**，不自己画框；选文件走 `desktop.FileDialog`（系统的对话框）。设计稿是画布「灵犀弹窗设计」，颜色取 `theme` 的 `dlg_*`，明暗两套键一一对应
- **入口**：`question / information / warning / critical / success` 返回按下的那个标准按钮，`labels={dialogs.Yes: "删除"}` 改按钮字；`choose` 多出口返回动作 key（Esc / 关闭返回 None）；`get_text` 返回 `(文本, 是否确定)`，`multiline=True` 是多行框（Ctrl+Enter 确定）；`confirm_danger` 返回 bool；`show_text` 只读长文本，带「复制全部」。只能在界面线程调，等的时候界面线程上别的活照常
- **键盘**：Esc = 取消；Enter = 默认按钮（调用方给了 `default` 按它，回退对话、移除项目默认是「取消」）。**危险的（删除、跳过权限确认）用 `confirm_danger`：默认停在取消、Enter 永远等于取消**，危险按钮只能点或 Tab 过去按空格
- **菜单**：`context_menus.make_menu` / `add_item`，拿到的是一列普通的数据（`web_popups.WebMenu`）；文字框的右键菜单在 `web_composer`，回复里的链接、「引用到输入框」是 `link_items` / `quote_item`
- **在外部编辑器里打开到某一行**（`src/external_editor.py`，2026-12-26）：文件面板的差异正文、回复里的文件链接，右键多一项「在 VS Code 中打开（第 12 行）」。模型没有这个工具。用哪个程序看 `external_editor`（设置 → 高级，.exe 的完整路径），空的按顺序找装了的；填错了不悄悄换别的，没找到就没有这一项。
  - 网页只报点在第几行（`textMenu.row`），文件和行号由 Python 从自己存的那份里查（`FilePanel.place_at`）；点在删掉的行上算它下面最近的一行。链接照样只开项目和附加目录里的。
  - **直接起 .exe、不经过 `code.cmd`**：批处理会把文件名里的 `&`、`%` 当命令解释。
  - **脱离「一起结束」的作业**（`win_job` 允许说了要脱离的脱离）：不然灵犀一崩，编辑器里没保存的跟着没了。启动时去掉 `ELECTRON_*` 环境变量，不然 VS Code 会当命令行程序跑。
  - 测试里 `conftest` 把 `external_editor.find` 换成找不到，不会碰到用户真的编辑器；测试 `test_external_editor.py`。
- 测试：点了哪个、取消是什么 `test_shell_popups.py`（加一种弹窗要在 `everything` 里补一条，不补会报），文字和默认按钮 `test_themed_dialogs.py`、`test_context_menus.py`

## 侧栏浏览器：工具和规矩（src/browser/ + tools_browser.py）
网页由 Electron 开（`electron/browser*.ts`），怎么接、怎么叫醒藏着的网页见下一节「网页那一头」，界面见再下一节。
- **模型和人共用一个页面**：文件面板里每个网页一个标签，模型的导航 / 点击在面板里实时可见；**第一次用到才起**，不用浏览器就不存在
- **面板**（设计稿「浏览器面板 · 三种状态」）：工具条（后退 / 前进 / 刷新、地址胶囊带来源标签、F12、更多）；空白页列出后台任务里正在跑、`dev_server_url` 认得出的本机服务（点「打开」= 人主动打开灵犀自己起的服务，来源加进任务所属会话的白名单，和后台面板同一规则）+ 本次运行「最近打开」（进程内、不落盘）；连不上时是我们自己的错误页，模型读到的仍是页面本身。模型操作时有「灵犀正在点击」和「停止」，停的是**驱动浏览器的那个会话**（`bridge.driver_session()`）：是前台会话走停止按钮那一套，后台会话只置它的 `stop_flag`
- **「收起 ×」只隐藏面板**：标签、页面、登录态全保留。模型收起期间开新标签、或在原标签里 `browser_open`，都会弹回面板（`page._notifier.model_opening`，开着就不抢标签），不然用户看不见它在干什么。真关浏览器只有三个口子：网页标签 ×（最后一页等于关浏览器）、「更多 → 关闭浏览器」、模型 `browser_close`。地球按钮浏览器还活着时只切过去、不导航；关过就是空白新标签。标签条最后一个标签后面有 +；开满 `MAX_TABS` 提示、不再开
- **打开、刷新拿到的都是新代码**：打开、点刷新前先清 HTTP 缓存和页面自己的内存缓存（`browser_tab.ts`；内存缓存按 Last-Modified 认为旧脚本「还新鲜」，改完 app.js 重开同一地址还跑旧代码，评测 012）；只差 #hash 的地址再开一次也整页重新加载
- **tree.ts 在隔离世界里**：页面脚本看不到也改不了 `window.__lx`，闸门用的 info / state 才可信；页面自己的 `console.*` 由主进程听
- **工具在工作线程里叫**（`bridge.call` → `ShellBridge`）：分片等、看停止标志，点停止立刻发叫停返回；编号只用一次，晚到的回话没人认
- **HTTP 4xx / 5xx 带内容不算「连不上」**：`browser_open` 注明「服务器返回 HTTP N」并附快照——Flask 调试页的 traceback 模型读得到。加载记录带上状态码（`browser_last_load.http_status`），之后读控制台时 4xx / 5xx 记成**失败**的浏览器检查——500 页面之后控制台干净，曾被记成「浏览器控制台：通过」，服务崩了结果卡却说检查通过
- **离开确认**：我们自己发起的跳转遇到页面的 beforeunload 照样走；页面自己的 `confirm()` 是另一回事，照旧拒绝 / 问用户，不因为刚放行过离开就当同意
- **手机版**（工具条上的手机按钮、Ctrl+Shift+M，2026-12-25；同 Chrome F12 的设备模拟）：只管这一个标签，它弹的新窗口跟着它，加号开的还是电脑版。网页摆成 390×844（`page.PHONE`，面板没这么大就有多大用多大）居中，标识、屏幕、触摸都按安卓手机报（`browser_tab.ts` 的 `setPhone` / `mimic`），然后重新加载；网页有没保存的修改就不替用户丢掉，说一声、等他自己刷新
  - 用户的鼠标当手指用（按住拖就是滑）。灵犀的点、拖改发真触摸，右键和带修饰键的还是鼠标：「鼠标当手指」开着时从调试协议按鼠标一直没有回话，从那里发过触摸它又会失效，所以动手前后都要说一遍（`byHand`，都是实测）
  - 没为手机写的网页和手机上一样整页缩小：页面坐标换屏幕坐标一律用 `Tab.scale()`，别只用 `getZoomFactor()`
  - 已知：网页自己弹的新窗口，第一页的 `'ontouchstart' in window` 是假的（内核建页面时触摸还没开），刷新一下就好。不自动刷新：第三方登录的回跳网址往往只能用一次
  - 模型用 `browser_open(device="phone" / "desktop")` 换，不填就照标签现在的样子（用户点成手机版的不会被它换回去）；打开、刷新的结果里写明是不是手机版。面板没开着、命令行 `-p` 一样能用：大小由外壳当场改（`Browser.suit`），不等后台来摆
- **ref 跨文档单调递增、执行时核对 docId**：tree.ts 每个文档生成一个 `docId`，ref（`e12`）在同一文档里稳定复用；外壳记着已发过的最大编号（`seed`）、下一个文档接着往上数，换页后旧编号不会撞上新元素。`tools_browser._issued` 登记每个 ref 签发时的 docId，`click/type` 执行前先比对当前 docId，换了文档或配错 frame 一律报"ref 已失效"。签发的来源有三处：snapshot、find，以及**动作后算变化用的那份快照**（`_delta_text` 里 `_remember_refs(after, frame)`）——变化行里露出来的新按钮带着 ref，模型照着点是自然的；以前不登记，B 站小游戏里弹窗按钮 6 次都被拒（用户实测）
- **动作后「已导航」按文档编号判**（`_changed_document`）：前后快照的 docId 不同才算换了文档、旧 ref 全失效；单页应用改路由只换地址，报「地址变成了 …（ref 照常可用）」；没有 docId 时退回比地址。比的地址是**动作所在文档**的：iframe 里动作传 frame 的地址（`_after_action(before, frame, frame_url, …)`）。以前一律传顶层页面的地址，frame 里取的快照带回 frame 自己的地址，两者永远不等——iframe 里每点一下都报「页面已导航，旧 ref 全部失效」，文字树没变时还因此跳过了样式核对
- **富文本框的名字**（复审 #11）：组件库里的编辑器是包了好几层的 contenteditable，表单标签的 for 指向不存在的 id，快照里只剩无名 textbox，模型分不清标题和正文（实测 antd 表单里两个 Quill）。`tree.ts` 的 `orphanLabelFor`：往上最多 8 层，找「不在它里面、for 没对上别的控件」的 `<label>`；**只在这一层恰好一个这样的标签、除了它再没有别的可见输入控件**时采用，分不清就不取名（不能把标题的名字安到正文上）；再不行用 aria-placeholder / data-placeholder / placeholder
- **含输入格的表在快照里排成网格**（tree.ts `gridRows`，2026-11-30 第五次簿记复测：只有每个格子的名字时看不出整张表的样子，模型为看「第 7 列是什么、哪些印好了」截了 4 张整页图、横向滚动，两个合计格没看懂空着没填）：自己直接含输入框、里面没有嵌套表的表，快照里不再逐个元素展开，而是一行一行写 `| 格 | 格 |`：印好的字照写，能操作的写成「种类[ref=eN]=值」（输入 / 下拉写选中项的文字 / 勾选写 ✓ / 密码只写「已填」/ 按钮链接图写名字），字后面接着的填空写在同一格，横向合并的格只写一次，纵向合并下来的写 ↑，全空的占位行不写；格子上下的画线也标出来（`edgeMarks`，会计表靠它区分小计、合计，第六次复测里模型为看这个截了 6 张图）：下边线写在格子后面（▁ 实线 / ═ 双线），上边线写在前面（▔ / ═），只标跟表里大多数格子不一样的（整张表格子都有边框时一个都不标），宽度 0 的不算线（Tailwind 这类样式库给所有元素「实线、宽 0」）。第一张表的标题行说明一次格式。ref 照样是 `[ref=eN]` 格式（Python 侧靠它登记签发过的 ref），填表、点击照用。外层套着答题表的大表照常逐个元素走。格子的名字照样算（填表结果、browser_find 用）
- **表格里输入格的名字**（tree.ts `tableContextName`，2026-11-26 簿记模试实测：几百个下拉框 / 输入框都没名字，模型按「每行 4 格」数 ref，第 10 题借贷整行填反，自己发现了也改不了，最后照样报「填好了」）：① 算标签文字用 `plainText`，跳过控件自己的内容——页面用没字的 `<label>` 包着下拉框，以前名字成了全部选项（「現金 立替金 買掛金…」），只剩选项文字的标签当作没有标签；② 本来没名字（没有 aria-label / 标签 / placeholder / title）的 input、select、textarea 按所在表格起名「外层编号 · 行名 · 列名」：表格先按 rowspan / colspan 排成网格；**行名**取自己格子里的字（「雑[ ]」），否则往左最近一个有字的格子（里面另有输入框也行，「雑[ ] | [ ]」两格都叫「雑」；「△」这类纯符号跳过；「〃」是同上，往上找同一列的字——T 字账右半边的「〃」指右边上一行的日期，不是左半边的）；没有行名就写「第 N 行」（表头以下有控件的行里数）；**列名**取往上最近一行像表头的（在 thead、全是 th，或没有控件也没有金额数字——填好数字的数据行不当表头）同一列的字，列头重复（借方「金額」、贷方「金額」）时带上左边最近的另一个列头；**外层编号**：答题表套在题目表里时，外层这一行第一格是短编号（「10」）就带上。格子里字后面紧跟着输入框（「雑[　]」「当期純[　]」）：这一格是接着字填的空，名字标「雑（填空）」（实测模型把 14,000 填进了要填「損 / 益」的空）；字只在输入框后面（「[　]円」这种单位）不算行名，照常往左找；③ 名字按整张表一起算（`computeTableNames`，按 DOM 版本缓存：MutationObserver 只盯结构和文字，控件里填的值变了不影响名字）：**没有表头、输入格又分布在好几列的表，名字带「第几列」**（网格的真实列，合并格算进去）——资产负债表「売掛金 [ ]」「貸倒引当金 △ [ ] [ ]」「現金 [ ]」以前只有行名（后来加了「第几格」也只说明是这一行的第几个），实测模型分不出哪格是明细、哪格是差额，截图 6 次用识别模型量输入框坐标，最后两行都放反了；带列号后「売掛金 · 第3列」「貸倒引当金 · 第3列 / 第4列」「現金 · 第4列」一看就对齐。一个字都没有的格子（合计行）给「第几行 · 第几列」；同一行同类控件还重名（列头跨两格）加「第几格」；同一张表不同行重名（T 字账右半边「〃」解析成上一行日期，两格同名）加「第几行」。自己带名字的控件不参与。列头是否重复按不同的表头格子数（跨两列的一个「運賃」不算重复）。真实页面：「10 · 第1行 · 借方科目」「1 · 仕入帳」「貸倒引当金 · 第3列」「×9.3/31 · 第2行 · 第5列」，表内不重名；第 1 问 240 格快照首次 61ms、缓存后 22ms。已知没做：**表与表之间**仍可能同名（两张 T 字账，账户名写在表外的段落里）。超过 200 行的表格不算（数据网格太大）。规则只看表格结构（行首、列头、合并格），不认哪个网站的 id / class / 文字；唯一的约定是「〃 / 同上」这类同上记号。系统提示的浏览器一段也写了：弄清页面结构看快照里的名字，标签页 / 折叠区先点开，别下载网页源码自己解析（实测她下载源码按 id 解析了十几轮）
- **边角**（复审 #12）：iframe 里的 `blob:` / `data:` 子框架放行（顶层只放 http(s)）；没有表单时的「输入 + 回车」按真实顺序发 keydown → keypress → keyup，`keyCode` / `which` 放在构造参数里（我们在隔离世界，事后在实例上 defineProperty 页面脚本看不到）；变化行超过上限时先列新增的行、消失的只报行数（单页应用换路由整页都变，以前「-」行占满上限，新页面全被截掉）
- **几个会话共用一个浏览器**（复审 #22）：浏览器工具套 `_exclusive`，同一时刻只跑一个动作（一个动作是动作前快照 → 点 / 输入 → 动作后快照 + 样式核对一整串，交错着跑，变化 diff 和 tree.ts 全局那份样式基线就互相覆盖）；排队时每 0.2 秒看一次停止标志。上一次用浏览器的不是这个会话（记会话令牌 `background_owner_id`，不记 `id()`）就在结果开头提醒「刚被另一个会话用过，先 browser_snapshot」（browser_open 不提醒：它本来就要换页面）。**每个会话用自己的标签**（2026-12-01，两个会话同时做题实测：后一个 browser_open 直接把前一个的页面顶掉，之后两边轮流切来切去、反复快照）：`tools_browser._session_tabs` 记每个会话（按同一个令牌）停在哪个标签，占着标签的会话已经不在 `session.live_sessions()` 里（删了、对象改给别的对话用）就不算、顺手清掉（审查 B9：以前那个标签永远「是另一个会话在用的」），`_exclusive` 动作前先切回去（切回了自己的标签就不提醒「刚被另一个会话用过」——自己那页别人没碰过）；browser_open 时当前标签是别的会话的就新开一个；还没有自己标签的会话不能直接动别人的页面（打开网页、browser_tabs、关浏览器除外），要 browser_tabs select 明确接过来，接过来原来的会话就不再占着；停在别人的标签上（关了自己的、当前标签落到人家那页）不算自己的。没人占的标签（用户自己在面板里开的）照常直接用。cookie / 登录态照旧共用（同一个浏览器），这正是想要的
- **网页弹框 / 下载 / 证书 / 登录**（复审 #16 #17，设计稿「侧栏浏览器 · 网页弹框、下载、证书、登录」）：**谁触发的决定问不问**——浏览器工具正在跑（`tools_browser._tool_lock` 被占着，`page.model_acting()`）算模型触发：alert / confirm / prompt 按取消、下载拦下、证书不放行，记进 `page.model_events`，`_exclusive` 在动作结束后取走、`_events_text` 写进工具结果（网页写的字——弹框内容、文件名——进不可信围栏）；以前只在控制台留一行，模型常以为「点了没反应」再点一次。**模型的工具在等别人时不算**（`page.model_waiting()`，2026-11-24 排查 B4）：锁在整个工具调用期间都占着，包括等用户点确认卡、`browser_screenshot` 等识别模型那十几秒；以前这期间用户自己在网页上点出来的确认框被静默取消、还写进模型的工具结果，模型以为是自己点出来的。`_gate` 等卡片、截图等识别模型时包一层 `model_waiting`，期间 `model_acting()` 为假。其余时候算用户在面板里点的：问用户，框画在那个网页自己那一块里（见「浏览器的界面」）。① 网页弹框：标题「网页提示 / 网页要你确认 / 网页要你输入」，标明是哪个网站说的（网页的字不冒充灵犀），可勾「这个网页别再弹框了」。② 下载：取消 / 另存为 / 保存到「下载」（同名加 (1)，不覆盖）。③ 证书：只有本机地址给「仍然访问（只这次）」，公网只给「返回」；放行表 `_cert_allowed` 关浏览器就清。④ Basic 认证：请用户填（模型触发的也问——用户拍板），账号密码只交给网站，给模型的只有「登录了 / 取消了」。没有界面（测试、`-p`）一律按取消
- **有后果的操作走权限闸门**：`security.decide_action` 按权限模式 × 动作分级 × 来源（本机 / 已授权来源 / 其它）给出 allow / ask / ask_always / block，要问就调 `ui.confirm_command(kind=KIND_BROWSER)`，没界面 fail-closed。`click/type` 先取元素 info，`is_consequential` 判定提交按钮 / POST 表单 / 回车提交，有后果每次都问、不给记住。提交按钮自己的 `formmethod` 盖过表单的 method（GET 表单里的 `formmethod="post"` 按钮以前被判成无后果）；React / Vue 的「onSubmit + fetch POST」表单不写 method、结构上像 GET，只能靠按钮名兜底，关键词含「确定 / 确认 / 保存 / save」，`ok` 按整词（不误中 book / token）。**表单内回车**（`submit=True`）= 浏览器替用户点默认提交按钮：按那个按钮的名字判（`tree.ts` 的 `info` 给 `submitName`）；没写 method 的表单（`formMethodSet` 为假）同「表单外回车即发送」——信任的本机来源不问，其余都问；明写 `method="get"` 的仍按普通 GET 表单（2026-11-24 排查 B5：以前同一个评论框点「发送」每次都问，回车就直接发出去了）。**子 Agent 遇到有后果的直接拒绝**（浏览器不在 worktree 隔离里，点下去改的是真实数据），普通操作照旧不逐条问。浏览器**不套 fetch_url 的内网拦截**（localhost 正是主用途），内网风险靠只读导航 + 动作确认控
- **键盘、拖拽、容器里的图标和点击同一个口径**（2026-12-15 审查 B2–B4、B7：同一个「删除账号」，点击每次都问，按空格 / 回车、拖 1 像素却直接执行）：`security.key_is_consequential`——回车 / 空格按在元素上就按点击判（正在打字的地方空格只是空格，`info.editable`），回车另外按提交判；不给 ref 时用 tree.ts `focusInfo` 看焦点在谁身上（焦点在 iframe 里就往里找）；真正按之前再看一次，焦点落在没批准过的有后果按钮上就不按。拖拽的起点、落点都判，按偏移拖时先用 `describeAt` 看松手那一点上是什么。`activatable` 往上遇到手型光标的「整块可点」容器就按容器判（图标属于「删除」卡片），但元素自己是控件、或容器里还有别的控件（菜单、列表）时不算，免得点「复制」因为旁边有「删除」也要问。记住过的公网来源单独一类（`ORIGIN_REMEMBERED`）：普通操作不再问，「回车即发送」照样每次问，豁免只给信任的本机来源
- **文字树里的状态**（tree.ts `lineFor`）：勾选类控件原生 `<input>` 看 `checked` / `indeterminate`，自定义控件（`div[role=checkbox]` 等）看 `aria-checked`——早先只读 `el.checked`，自定义复选框永远显示 `[unchecked]`（实测）；另有 `[pressed]`（aria-pressed）、`[selected]`（原生 option 或 aria-selected）、`[disabled]`（含 aria-disabled），以及计算样式带删除线的 `[strikethrough]`（待办「已完成」最常见的画法）。规范里定死的其余状态也一次读齐：`[current]`（aria-current）、`[sort=…]`（aria-sort）、`[invalid]` / `[required]` / `[readonly]`、`[busy]`（aria-busy）、`<details>` 的 summary 补 `[expanded=…]`、Radix / shadcn 的 `data-state`（限定一组状态词，aria 已经表达的不重复）。这些是有限集合，读一次就够，**不随项目适配**——任意写法的视觉状态交给下面的样式核对
- **没写角色但能点的元素也发 ref**（tree.ts `clickMarker`，复审 #8）：React/Vue 用 JS 绑定点击的 div/li、antd 下拉的可见选项，没写 role 但 `cursor:pointer` 或 `tabindex>=0` 的，交互快照和 find 都收，标 `[cursor=pointer]` / `[tabindex]`，名字取正文（info / 指纹同口径，「确定」这类名字照样命中有后果关键词闸门）。cursor 会继承：只认连续 pointer 链的最外层，选项的内容 span 不各占一个 ref。**读屏孪生体不进树**（`isA11yTwin`）：antd 另 render 一份 0 面积的 `role=option/listbox` 给读屏软件，屏幕上看不见、脚本点了也没用——快照里自己的行不发（子元素照常遍历，0 宽容器里溢出的可见弹出层不剪）、find 跳过。只认 option/listbox 这两个角色：别的自定义控件（slider/checkbox）可能只是没写样式才 0 面积，不能误杀；原生 `<option>`/`<select>` 除外（系统弹窗里显示，find 是选原生选项的唯一途径）
- **密码不进上下文**（tree.ts `isSecret`）：`type=password`、autocomplete 为密码 / 一次性验证码 / 卡号 / 安全码的输入框，快照里只写 `[filled]`、不写值，`browser_type` 不回显；「显示密码」把 type 临时改成 text 的，见过一次是密码框就一直按密码框处理（`seenSecret`）。早先用户在面板里亲手输的密码以 `[value="…"]` 进快照，发给模型服务商、落进会话历史
- **快照里的值**：文本框、数字框、滑块（`aria-valuenow`）带 `[value=…]`；可编辑区只有最外层（编辑宿主）算输入框，正文前 50 字当值——里面的 `<p>` 以前各算一个无名 textbox、各占一个 ref。`role=textbox` 的 div 不能直接输入，明说而不是抛「Illegal invocation」。只给读屏软件的元素（绝对定位、1×1、内容裁掉，如组件库的 aria-live 播报区）不进树，可交互的照留
- **多标签**（page `Browser.tabs` / `current_id`，对齐 Playwright MCP / browser-use）：工具的动作都作用于当前标签。页面要求开新窗口（`target=_blank`、`window.open`）：用户真的点出来的、或模型点击 / 输入后 1.5 秒内到达的，开新标签（保留 window.opener，第三方登录弹窗靠它回传）；页面自己弹的（广告、定时弹窗）拦下、记控制台、面板说一声；最多 10 个。后台打开（Ctrl+点击）不切换，其余切过去。关当前标签回到打开它的那个。工具：`browser_tabs(list|select|close)`、`browser_open(new_tab=True)`；点击 / 输入打开了新标签，结果说「打开了新标签 #N，已切换过去」并附新页面的交互快照（`_after_action`：动作后、算变化前后各查一次，新窗口请求是异步到的；开了新标签就不拿两个不同页面比变化）；不止一个标签时快照末尾提一句。ref 登记按 (标签, frame) 分开（每个文档的 ref 都从 e1 数起，不分开新标签的快照会把原标签的 ref 冲掉）；`browser_last_load` 带标签，切标签后另一个标签加载序号恰好相等不会误记浏览器检查。**面板每个网页一个标签**（工具条、开发者工具、错误页都按页），双向同步：用户点哪个网页标签，模型的当前标签就是它；模型开了新标签，面板多一个并切过去；模型切标签时用户正看着浏览器才跟着切。**面板跟着用户正看着的那个对话**（2026-12-01，两个对话同时用浏览器时面板跟着两边来回跳）：后台对话的浏览器动作期间（`_exclusive` 设 `page.set_follow_display(False)`，动作完恢复）切标签、开新标签都不通知面板（`current_changed` 不发，开的标签记进 `quiet_tabs`，面板不切过去），它在不显示的标签上照常干活（同面板收起时那一套）；换对话时（`_follow_session_browser_tab`）面板切到那个对话的标签（`tools_browser.tab_of_session`，看着文件时不打断；浏览器模块没加载过就不碰）。有浏览器动作在跑时（`page.set_automation_busy`）用户在面板上点标签只换显示、不改当前标签——不然动作做到一半，后面的步骤落到用户点的那一页上。**放大浏览器**（2026-12-01，设计稿「浏览器面板 · 放大与还原」）：标签条上「收起 ×」左边有放大键（只剩文件时没有）。放大时面板铺满、对话那一列盖在底下，左边缘不能拖；还原时宽度照用户拖过的。点「收起 ×」、标签都关了、网页关完只剩文件、换对话都回到停靠；不记住。放大时对话区看不见：有确认卡等着，面板顶上出「灵犀在等你确认」提示条，回复完了出「灵犀回复完了」，8 秒后自己收起；同一时间只一条，等确认优先；都带「回到对话」，不自己把布局变回去。不加 Esc（网页自己要用）。关一个面板标签只关那一页（最后一页等于关浏览器）；单独的 `BROWSER_KEY` 仍指「当前那个网页标签」，`close_file(BROWSER_KEY)` 关整个浏览器
- **第二档：后退前进、右键双击、按住键、文件上传**（2026-12-02，对齐 Playwright MCP 的 navigate_back / click(button, doubleClick, modifiers) / file_upload）：`browser_navigate(back|forward|reload)`——刷新走 open 那一套（先清缓存，改过的代码跑新的）；后退 / 前进没有可去的就直说，换了文档或单页应用只换了地址、且不在加载中才算到了，等不到如实说没加载完（实测 Chromium 后退会跳过没有用户操作、由脚本加的历史，所以单页应用的跳转要真点）。`browser_click` 加 `button`（right / middle）、`double`、`modifiers`（Control / Shift / Alt / Meta，用 + 连）：发对应的真实事件，脚本退路（tree.ts click）按真实浏览器的顺序自己发（左键 click、右键 / 中键 auxclick、右键随后 contextmenu、双击再 dblclick）；灵犀自己发的右键不弹面板的右键菜单（用户紧接着自己右键照常弹）。`browser_press_key` 加 `hold_ms`（≤10000）：按下后 0.5 秒开始每 50 毫秒连发，到时间才松开，松开后才回包。`browser_upload(ref, paths)`：只认项目目录里的文件（≤10 个、每个 ≤50 MB），往公网传时 2 MB 以内的文件读出来查配置里的密钥（同 browser_type），每次都问（有后果，卡片列出文件名、大小、完整路径和网站，不给记住）；批准后把文件准备好、真点 ref，页面来要时交出去（单选的只给第一个），收尾时收回没取走的。模型在操作、没准备文件时网页弹「选择文件」不弹系统对话框（模态，会卡住动作），按取消（Chromium 取消会清掉原来选的，同 Chrome）并告诉模型用 browser_upload；用户自己点的照旧弹系统对话框
- **点击是真实鼠标事件**（tools_browser `_press` → tree.ts `pointOf` / `pointArrived`）：顶层页面上，先滚到可见、算元素里的点击点，做命中检测（`elementFromPoint`，穿开放 shadow DOM），再发移动 + 按下 + 抬起（`electron/browser_input.ts`，走调试协议，网页里 isTrusted 是真；**不动用户的鼠标，也不抢键盘焦点**），最后确认 pointerdown / click 真的落到了这个元素（`isTrusted` 的事件，捕获阶段记）。好处：靠 mousedown / pointerdown 打开的组件（antd Select、Radix 菜单）点得开——合成的 `el.click()` 只发一个 click，点不开还报「样式都没有变化」，模型可能去「修」用户的代码；被全屏遮罩盖住的按钮点不中，报「被挡住」并把挡在上面的东西放进围栏（真人也点不到，早先却能点中）；打开的新窗口分得清是点出来的还是广告弹的。命中判定：落点在目标里、目标在落点里、或两者在同一个小组件里（往上 3 层内有共同祖先，不算 body / html——antd 的透明输入框上面叠着显示当前值的兄弟元素，真人点的就是那块；全屏遮罩和目标的共同祖先是 body，照样算挡住）。**iframe 里也发真实事件**（2026-11-24，网页小游戏实测：游戏整个在 iframe 里，会躲开鼠标的关闭按钮、拖拽都靠 pointerdown，脚本点击触发不了）：`_frame_offset` 算出 iframe 内容区在顶层视口里的位置——跨域 iframe 里拿不到 frameElement，只能从外层量：外层的 `__lx.frameBoxes` 列出各个 iframe 内容区（去掉边框、内边距）的位置和大小，按浏览器内核那边这个 frame 的大小（尺寸相同的不止一个时再比地址）对上号，一层层加上去；iframe 有一截在外层视口外就先 `revealFrame` 滚进来。iframe 里的 `pointOf` / `pointArrived` 照常在 frame 里做，坐标加上偏移再发。退回脚本点击的情况：iframe 位置对不上号（尺寸相同又地址相同的不止一个）、原生 `<select>` 的选项（系统弹窗点不到）、元素没有大小。送达确认不到时不补点（可能点两次），只在结果里说明
- **「灵犀的鼠标」**（设计稿「浏览器：灵犀的鼠标」，`electron/browser_halo.ts`）：网页上面一层透明浮层（不接收鼠标、不改网页内容、截图不含它），画两样：模型操作中网页四周的靛蓝柔光（3px 实边 + 往里按距离连续衰减的光，按尺寸缓存成图，每 2 秒明暗呼吸，停手 1.5 秒后淡出）；靛蓝指针 + 小标签，从上一个位置滑到这次的点（0.25 秒）、点击处一圈涟漪，输入时停在输入框右边「灵犀 · 输入中」，命中检测发现被挡住时变红「被挡住了」。事件来源：bridge `cursor_event(标签, x, y, 动作, 说明)`——真实点击自己带，输入（`tree.ts anchorOf`）和被挡住（`pointOf` 带回被挡的点）由工具层经 `cursor` 操作发；每个网页标签的视图只认自己标签的。状态卡跟着写上点 / 输入的是什么（「灵犀正在点击「添加」」，只给用户看）。设置 → 高级「显示灵犀的鼠标」（`agent_cursor`，默认开，立即生效）关掉只是不画指针，柔光照旧
- **ref 不进 DOM**：ref 只在隔离世界的 Map 里（`refs` / `elRefs`），截图前滚到元素走 `__lx.reveal`。早先写成 `data-lxref` 属性，存 innerHTML 的编辑器 / CMS 会把它存进用户数据
- **动作后的样式核对**（tree.ts `watchPrepare` / `watchBaseline` / `watchReport`，tools_browser `_before_action` / `_style_text`）：文字树 diff 为空时，报**操作处附近元素实际计算样式**的前后差异（颜色、背景、删除线、透明度、显隐、阴影、transform、`::before/::after` 内容等），比如 antd 下拉选中只靠 class 上的背景色、只改颜色的「已完成」。设计目标是**不报假变化**（误判比漏报更糟：模型会以为点成功了），几道防线各有回归用例、用变异验证过（去掉任何一道对应用例就挂）：① 比的是计算样式不是 class 名，埋点 class、没写样式的状态 class 不报；② 我们自己的副作用（滚动到可见、聚焦）在记基线**之前**做完，Chromium 的焦点框和页面的焦点样式都不会混进来；③ 动作前空闲期就在自己变的元素（时钟、轮播，MutationObserver 记的）单独计数「没算进去」；④ 无限循环的 CSS 动画（加载转圈）动的属性跳过；⑤ 点击反馈闪一下又恢复的，比的是 settle 之后的终态，自然抵消；⑥ 边框 / 轮廓色跟着 currentColor 变的不重复报，子元素继承父元素的同样变化只报父元素；⑦ 聚焦 / 滚动带出来的**有限时长**过渡（bootstrap / antd 的焦点样式带 transition、滚到可见的淡入）要等跑完再记基线（`watchSettling` 报剩余时长，最多等 1 秒），等过了还在跑的标成「动作前就在变」。只靠后一层不够：那个元素上点击带来的真变化会被一起吞掉（有用例）。聚焦之后元素可能被页面改了（antd Tabs 往名字里插「Tab 1 of 3」），`_reconfirm_after_prepare` 重取指纹按新的执行，只有变成了有后果的动作才拒绝——早先第一次点击必被指纹拒掉。范围是「目标往上两层的整棵子树 + 祖先链 + aria-controls / label 指向」，最多 120 个元素；范围外的属性变化只给计数、明说「是否可见没核对」。都没变就明说「样式都没有变化」——这才是"确实没反应、别再点"的依据。两种情况不下这个结论：点击触发了导航、新页面还没到（`_navigation_started`：动作前后比导航序号 + 是否在加载，bridge `qturl` 带回 `loading` / `nav`），说「已开始导航」；面板从没显示过（过渡停在起点不走），说给不出结论。已知看不到：canvas、图表像素、范围外且没有属性变化的样式联动（交给截图）。**测试要让页面可见且有焦点**：offscreen 下不显示的话 visibilityState=hidden，焦点事件不触发、CSS 动画不走、定时器被节流，几个陷阱都不会发作，测了等于没测（变异实测过）
- **按键 `browser_press_key` / 拖拽 `browser_drag`**（2026-11-24，网页小游戏实测：那局的出口是 Esc、退出验证要把东西拖进框里，模型说「我这边没有键盘事件可发」）：按键走 `key`——`shell_keys.parse` 认 KeyboardEvent.key 的写法（Escape / Enter / ArrowDown / Tab / 单个字符，Control+ / Shift+ 修饰；带 Ctrl / Alt / Meta 时不带文字）。给 ref 先 `focusRef` 把焦点交给它；只给 frame 时 `focusWindow` 把焦点交给那个 iframe。送达用 tree.ts 捕获阶段的 `keydown` 确认（`keyWatch` / `keyArrived`，`isTrusted`），确认不到如实说「没确认送到……焦点可能在别处」，不说成按到了。回车可能提交：有元素按它的结构判（同 `browser_type` 的回车提交），没元素同「表单外回车即发送」——信任的本机来源不问，其余都问。拖拽走 `drag`：移到起点、按下、分 12 步（每步隔 16ms 让页面处理 pointermove）移到终点、抬起；起点是 `pointOf`（滚到可见、命中检测），终点是 `to_ref` 的中心（`rectOf`，不滚动，要在可见区域）或起点加 dx / dy；iframe 里按 `_frame_offset` 换算，对不上号时直说拖不了。浏览器原生的 HTML5 拖放（draggable）拦下来在网页里走完
- **坐标点击 `browser_click_at` + 截图报坐标**（2026-11-26，同一个网页小游戏：canvas 画出来的东西在文字树里没有 ref，完全点不了）：坐标是页面 CSS 像素（给 frame 时是那个 iframe 视口里的）。点之前 tree.ts `describeAt` 看那一点上是什么（`hitAt`，不滚动、不做遮挡判定——落在谁身上就点谁），给它一个 ref、登记送达目标；落在 iframe 上时 `_frame_at_point` 按外层 `frameBoxes` + 内核那边的 frame 尺寸换算进那个 frame 再看一次（最多 4 层），对不上号直说点不了。**闸门按那一点的元素结构判**（落在提交按钮上照样每次问），来源按换算后的 frame；等确认卡期间那一点的元素变成了有后果的就拒绝。发真实点击后按 `pointArrived` 确认送达，确认不到如实说。结果里说点在了什么上（元素描述进围栏），那一点本来就可交互的提示下次直接用 ref。坐标从截图来：`browser_screenshot(locate=True)` 让识别模型用 `[x, y]` 报图片像素坐标，bridge `grab` 记下这张图左上角对应的页面坐标和每像素多少 CSS 像素（`cssX` / `cssY` / `cssPerPx`，缩放、裁剪、放大都算进去），工具层换算成页面坐标列在结果末尾（局部截图截的是 iframe 里的元素时再减掉 iframe 偏移、给 frame 视口里的坐标），报到图外的丢掉。**实测**（用户配的 deepseek-v4.1-flash，canvas 上两个圆，3 轮）：整屏截图报的位置离圆心 4.5–45px，6 次里 5 次落在圆里，整体往下偏；给 ref 只截 canvas 那一块后 5–11px、6 次全中；按整屏坐标点红圆 3 次都点中——不叠坐标网格，工具说明里让模型要点得准就给 ref 截局部
- **滚动 `browser_scroll`**：真实滚轮事件——滚动加载、虚拟列表、轮播常听 wheel，`scrollBy` 触发不了。给 ref 滚那个容器（自己不能滚就找最近的可滚动祖先），不给滚页面 / 那个 iframe。落点（tree.ts `scrollInfo`）要落在「滚的就是目标」的地方：中心可能压着嵌套的滚动区域（页面里的盒子、弹层），wheel 会滚那个区域——先试几个常见位置再按 5×5 网格扫，命中检测确认；**处处都压着别的滚动区域时改成直接设位置**（`scrollByPx`）并说明这次不会触发靠滚轮的加载（以前滚轮落到盒子上，页面纹丝不动）。滚完读位置核对（`_scroll_stable`：连续两次一样才算停），位置没变时分清「已经到头」和「可能被页面拦了」。top / bottom 直接设位置。只读，不弹确认卡，Plan 模式可用
- **悬停 `browser_hover`**：`pointOf`（滚到可见 + 命中检测，被挡住照样报「被挡住」）后只移动、不按下，「灵犀的鼠标」移过去；tree.ts 捕获 `pointerover` / `mouseover` 确认送达，确认不到如实说。settle 一下再算变化行 diff，新出现的菜单 / 提示框带着 ref（`_delta_text` 已经登记 diff 里的 ref），可直接点；触发点和菜单在同一块悬停区域里时点菜单项不会收起（测试守着）。只读，Plan 模式可用
- **等待 `browser_wait`**：text 等文字出现（gone=True 等消失，文字树 + 正文里找；从没见过这段文字就回「没见到文字…，谈不上消失」，最多先等 1 秒让它出现——以前写法对不上也报「等到了：文字消失」），ref 等元素消失（脱离页面、自己或外层隐藏、换文档都算，按有没有画出来的矩形判），都不给等页面安静下来（没有导航在途、文字树连续两次不变）；`seconds` 固定等满几秒（2026-12-16：以前没有，`timeout` 页面一静就返回，答题页要求「显示满 5 秒再点」时模型只能跑 `python sleep`，等和点分成两轮，6 秒变 8 秒）。「等几秒再点」放进一次 `browser_steps`（wait 给 seconds、不给 text 就是固定等），等满马上点：等待部分在 `_wait`，「页面变化」的收尾核对只有单独调 browser_wait 时才做，连做时不白等那半秒；每 250ms 查一次，最多 60 秒。等的期间包在 `page.model_waiting()` 里（用户这时在网页上点出来的框归用户），每轮看 `state.stop_flag`，点停止马上停。超时不是失败：说清楚等了多久、看到的是什么，附这段时间的变化行 diff。只读，Plan 模式可用
- **快照截断时说清后半截里还有什么**（tree.ts `restAfter`，tools_browser `_rest_text`）：快照写满时记下第一个没写进去的元素，从它往后数可见的图片、输入格、按钮、链接、标题，提示里写「截断的后半截里还有：2 张图片（browser_find("jpg") 或按图名找，按 ref 截图看）、83 个输入格……」。实测模试页前面几百个下拉框占满快照，两张单据图在截断区里，模型不知道有图，一上来就用 run_command 下载网页源码去找。系统提示的浏览器段同时放宽：已经打开的页面，文字、结构、图片都用浏览器工具看，别用 run_command / fetch_url 下载这个页面的源码或图片自己解析。
- **批量填表 `browser_fill_form`**（2026-11-26，簿记模试实测：130 个下拉框 + 193 个输入框，模型觉得逐个 `browser_type` 不现实，绕去找外部 Chrome 的调试端口，二十多轮一个空没填）：`fields=[{ref, value}]`，一次最多 500 个、同一个 frame。输入框 / 文本域 / 可编辑区填文字，下拉框按选项的值或文字选（同 `browser_type`，走 tree.ts `type`）；这两种每格像真人一样进一次、出一次（tree.ts `focusMove`：先听浏览器自己发没发 focus / blur，视图没有系统焦点时浏览器不发，才补发，不会发两遍），页面失焦时才做的规范化（千分位逗号、去空格、校验）照常跑，回报的是离开后的值（2026-12-01 第七次复测：模试页失焦才加逗号、交卷按「102,000」逐字比对，填的 102000 让第 1 问判零分；`browser_type` 单独输入不离开，免得关掉搜索框的联想下拉），复选框 / 单选框给 true / false（也认 "true"、"勾选"、"0" 这些写法），原生的看 `checked`，自定义的（`role=checkbox/switch/radio`）看 `aria-checked`，状态不同才点一下（`el.click()`），已经是目标状态不动；单选框不能直接取消，让模型选同组另一个。**先整批核对、再一次确认、最后一次填完**：失效的 ref、不能填的元素（按钮、链接）、禁用的、复选框给了认不出的值，有一项就整批不填、逐项列出（tree.ts `fillInfo` 一次取齐结构信息，不按字段一个个往返）；公网页面查每个值里有没有密钥。确认卡片整批只弹一次，列前 40 项（复选框写「勾上 / 不勾」，密码框不显示值），有一项 `is_consequential`（名字带「删除 / 提交」这类）就整批按有后果问。批准后 `fill` 逐项执行、各自核对批准时的指纹（卡片开着时页面改了某个字段，那一项拒填，其它照填），单项失败不影响其它；结果「已填写 N/M 个字段（没有提交）」，失败的逐项给原因，下拉框没匹配上时附可选值；**再列出每格填完后的实际值**（「e154（7 · 第1行 · 貸方科目 金額）："113,000"」，复选框写勾上 / 没勾，密码不显示，页面改过格式的标「页面改成了这样」；格子名字和值都是页面写的，整段进围栏，最多列 80 格）。列了值之后，变化比对只说「文字树没有变化」（没有导航 / 地址变化）就不附——实测比对常因快照截断看不到这批格子，模型信了「没变化」以为没填进去，多做两轮快照核对，顺带把对的答案改错了。**来回改提醒**：按（标签 / frame / ref）记每格填过的值（`_fill_history`，同一个标签里换了页面 ref 也接着往上数、不撞号），这次填回以前填过又改掉的值时，结果里写「⚠ 这几格在来回改……e154：已经填了 7 次：113000 → 113500 → …」——实测第 7 题売上金额在两个答案之间改了 7 次，每次伴随 1–3 万 token 思考。工具说明里写明核对看结果里的值和格子名字，不用截图。**不提交、不按回车**——交卷 / 提交另用 `browser_click`。工具卡头上只写「N 个字段」（`describe_tool_call`），Plan 模式拦下。系统提示的浏览器那一段加了一句「字段多用它，别逐个 browser_type」
- **一次做几步 `browser_steps`**（2026-12-08，「四万分之一」抽卡站实测：61 轮里 34 次是单独一次点击，连点三下「下一张」就是三轮；慢的不是点击——真实点击几毫秒——是每点一下都要模型重想一轮、把约 5 万 token 的上下文再发一遍）：`steps=[{action, ref | name, text, key, seconds}]`，最多 10 步，`action` 是 click / type / press_key / wait。元素给 ref，或给 `name` 按可见文字找（`_ref_by_name`：tree.ts `find`，名字完全相同的优先——「下一张」不撞「下一张卡包」——要正好对上一个，对上几个就停下让模型写 ref；找到的 ref 当场登记，中途才冒出来、没被任何快照见过的按钮也点得到）。**点击 / 输入前先等目标点得到**（`_ready_target`，最多 6 秒）：按名字还没找到就接着找，找到了用 tree.ts `pointOf`（真实点击取落点的那个）判断——给出落点（有大小、中心没被挡）才点；原生下拉框选项、滚不进可见区域这些本来就只能脚本点的不等；等不到也不硬拦，交给单个工具照常报「被挡住」或退回脚本点击；名字对上好几个是写法问题，当场停、不等。起因：抽卡站开包后「下一包」已经在 DOM 里，前 1.2 秒是 0×0、到 1.9 秒 `visibility:hidden`，2 秒才点得到；太早点被页面悄悄忽略，单个工具碰到 0×0 又会退回脚本点击、报「已点击」——连做时就是一个假的成功，后面每步都跟着错。单步调用时模型想的那两三秒恰好把动画等过去了，所以以前没暴露；「等文字出现」「等页面安静」也替代不了（文字一开始就在，动画期间文字树不变）。每一步调的是单个工具去掉加锁外壳的原函数（`inspect.unwrap`），整批自己拿一次 `_exclusive` 锁、让页面显示着（`_page_shown`）：确认卡（有后果的每步都问）、ref 是否失效、被挡住、密钥检查都照单个工具走，**不是脚本点击**。某一步没做成（返回不是「已…」，或是「已拒绝 / 已停止」，等待超时也算）就停在那里、后面的不做，用户点停止也在两步之间停；结果「做完了 N 步」或「做了 k / N 步，第 n 步没做成，后面的没做」，每步只留第一行，失败的那步给全文，最后附从第一步之前到现在的整体变化（`_after_action`：开了新标签就报新标签）。工具行写「3 步：点击「下一张」 → 按 Escape → 等「已领取」」（`steps_summary`），Plan 模式拦下。系统提示的浏览器那一段加了一句「连着几步不用看中间结果用它，别一步一轮」
- **首份快照等页面画出来**（2026-12-08，同一次实测：`browser_open` 回「快照 0 行 / 0 个 ref」，模型只好再截图、读正文）：单页应用 load 之后才拉数据、画界面，`open` 在 loadFinished 就返回。`_first_snapshot` 拿到空文字树时每 250ms 再取一次，有内容就用（`_wait_first_content`），最多等 4 秒；还是空的（canvas 游戏、整页是图）照实说「加载完又等了 4 秒，文字树还是空的」并指去截图 / `browser_wait`。一打开就有内容的页面不多等。不做「等它画完」：面板藏着时 Chromium 把页面定时器压到约 1 秒一次，逐块渲染的后半截什么时候到说不准，多等一拍保证不了什么
- **默认快照不漏正文、变化不被走字骗**（2026-12-16，B 站「能工智人」答题页实测）：interactive 模式只列按钮和标题，题面上方一句「请忽略下方算式，直接选择第三个选项」没列、也没提还有字，模型照着标题答错。现在 `walkTree` 顺手数没列出的正文（按钮 / 链接 / 标题里的字已在名字里，不算）：不超过 600 字（`INLINE_TEXT_CHARS`）或树里什么都没有时，正文行一起给；多了在快照末尾写「另有正文约 N 字没列出」。接口返回的 JSON / 纯文本页按 `document.contentType` 认出来，直接给内容，不等 4 秒、不说「文字树是空的」（`_still_blank`）；网页里只有字、没有能操作的元素（「加载中…」）照旧等。点击后只有数字变了（`tree.only_numbers_changed`，每秒走字的计时器）当成还没等到结果，多等一拍再比；等完仍只有时间在走，就写明看不出这次操作有没有效果（`only_clock_changed`，计数不写这句——可能正是这次点出来的）
- **ref 漏写 / 写错 frame**（`_ref_scope`）：一个标签里各个 frame 的 ref 是接着数的、不重号；没带 frame（或带错了）而这个 ref 恰好只在另一个 frame 里签发过，就按那个 frame 操作，结果里提醒「下次带上 frame=…」。以前报「ref 已失效：页面已换文档」，模型以为页面一直在刷新（一局里 4 次）。**闸门按真正的 frame 判来源**：先定 frame 再取 frame 的地址，顶层本机、iframe 公网时漏写 frame 也按公网问
- **截图 `browser_screenshot`**：`grab` 截可见区域，超过 1280 宽等比缩小。**当前主模型能看图（`tool_images.model_sees_images`：就是设置里选的图片识别模型，且不是 Anthropic / MiMo 协议）时原图直接交给它**：工具返回 `WithImages`（字符串子类，图挂在 `.images` 上），streaming 存进历史时拼成「文字块 + `image_url` 图片块」，打码 / 账本 / 日志 / 界面照旧只看文字；浏览器工具外壳 `_exclusive` 往结果上拼字后要把图挂回去。以前一律另调识别模型按 question 转述——第四次簿记复测里识别模型和主模型就是同一个 DeepSeek，转述有损（纳付书前后裁了五六次），每次还多一次十几秒的调用；直接给图一张 980×600 只多约 380 个输入 token（实测）。要报坐标（`locate`）的仍走识别模型。**ref 是图片（`img`）时取原文件**（tree.ts `imageStart` / `imagePoll`：页面自己的 fetch，带着登录状态、多半命中缓存；fetch 是异步的，runJavaScript 等不到 Promise，所以起头 + 轮询，最多等 10 秒）：完整、原始分辨率，不受面板宽度和外层滚动框限制——实测单据图比面板宽、被 figure 切掉一截，缩小了字又糊。边长超过 2048 等比缩小、png/jpeg/gif/webp 以外（bmp 等）转成 PNG；跨源又没给 CORS、svg、超过 8MB 的取不到，照旧截屏并写明原文件为什么没取到。主模型看不了图时交给识别模型的也是原文件；报坐标要屏幕位置，照旧截屏。**放大图片里的一块**：图片的 ref 再给 `region`「x,y,宽,高」（原文件像素，`_zoom_region`），只裁那块、长边放到 1200（最多 6 倍，不缩小），看图 / 交识别模型都给放大后的那块；不是图片、原文件没取到、不在图里都明确报错。第九次复测里模型为看清纳付书上的一个圈，下载原图用 PIL 裁了再 read_image，绕了 6 轮。带图的结果在历史里：回收时按占用算（文字短也能折，折完只剩文字和一行占位）、截断 / 压缩摘要 / 界面重画只取文字（`content_without_images`，绝不把 base64 当文字）、换成看不了图或 Anthropic 协议的模型时发送副本里剥成文字（`images.py`）。主模型看不了图时交给图片识别模型（复用 `models.describe_images_with_vision`，同 `read_image`），返回识别模型按 question 的文字回答而不是原图。**给 ref 只截那一块**（元素四周各留 40px，iframe 里按 `_frame_offset` 换算；bridge `grab` 的 `crop`，窄于 640 的放大到 3 倍、最多 960 宽）——整屏截图里的小字识别模型常读不出来。截图只截得到可见区域：**元素本身比可见区域宽或高时，临时把页面缩小到放得下**（bridge `zoom`，最小 25%，留白放不下不算）、滚过去再截，截完马上恢复原缩放（finally 里，识别模型那十几秒之前）；缩到最小还放不下，结果里写明哪边没截到、让它滚过去或给更小的 ref。实测面板窄时宽表格 / 单据图两边被切，识别模型回「看不清」，模型连截 6 次。**被外层滚动框切掉一截也算**：tree.ts `rectOf` 另给 `vis`（元素和视口、每一层 overflow 不是 visible 的外层框取交集，真正看得见的那块）——模试的单据图在左右滚动的 figure 里，比视口小却被框切掉一截，切掉的部分还可能在视口里，只看视口发现不了；按看得见的比例（×0.95）缩小页面，框跟着页面变宽就放下了。提示按实际原因写（「比可见区域大」/「有一截露在可见区域外（被外层的框挡住了）」，以前一律说成比可见区域大）。顶层页面才缩放，iframe 里只报截缺了哪边。**面板收起 / 窗口最小化照样能截、能点**：动作期间把网页叫醒、挪到屏幕外面画，做完挪回来，见「网页那一头」。**空白图不送识别**：截到的图几乎一个颜色（numpy 逐像素看 RGB 差不超过 6，一行小字也算有内容）也直接报错，说明可能是窗口被挡住 / 页面还没画出来——实测模型拿到识别模型的「图片是空白的」还接着截。**提示词直接问问题**（`as_question=True`，不套 `read_image` 那段「只做识别、不要回答问题」的通用说明：两段要求打架时识别模型把整页从头描述一遍，一局里截 12 次都没读到要的那行小字，还吐出过自己的思考过程）。面板没显示 / 尺寸太小时截出来是空白，直接报错、**不拿白图去问**（识别模型会照着白图编答案）；没开页面时不拉起浏览器。提示词要求 question 具体、只在文字和样式核对都说不清时用；进 Plan 只读白名单。**整页截图**（`full_page=True`，2026-12-01：第八次复测核对阶段滚一屏截一张，14 轮）：量出页面高度，视口临时拉到整页高度截一张（不滚动，上限 `_FULL_PAGE_MAX_CSS`=8000 CSS 像素，超了结果里说只截了前多少），截完缩回、放回原处，等滚回原来的位置才回包；按网页像素宽交出去，切成每段 ≤`_FULL_PAGE_SEGMENT_CSS`=1500 高的几段一起给（实测 DeepSeek：983×4246 整张一张图两次只读对 15 / 20、14 / 20 个数，被服务端缩小、还读串了行；切三段两次 20 / 20，输入多约 1600 token、输出少约 3000）。看不了图时几段一起交给识别模型。不能和 ref / locate 同用。**横向滚动框展开**（2026-12-14，第九次复测：贷借对照表在窄面板里的横向滚动框中，整页截图只把视口拉高、右半截截不到，模型转头去下载网页源码）：截之前 `_UNFOLD_JS` 把「overflow-x 是 auto / scroll、内容比框宽、竖向没在滚」的框改成横向溢出可见（流式框、定宽框一样处理），展开的内容又被外层裁掉的（卡片之类 overflow 不是 visible、右边界比内容窄），外层一起放开；页面自己用 overflow:hidden 藏起来的（轮播）不是滚动框、不碰；横竖都在滚的框不展开（展开会改变竖向排版）。然后按内容实际宽度把视口拉宽（上限 `_FULL_PAGE_MAX_WIDTH_CSS`=4000，超了说只截了左边多少），拉宽后按新宽度再量一次高度；截完 `_REFOLD_JS` 把这些元素的 style 属性整段写回（原来没有就删掉，不留空的 `style=""`）。原来的 style 存在隔离世界的全局里，页面脚本看不到。图宽了再按列切（每段 ≤`_FULL_PAGE_SEGMENT_W_CSS`=1600 宽，一整张宽图同样会被服务端缩到看不清），结果里写明几行几列、按行从上到下每行从左到右排，以及临时展开了几个滚动框（只数滚动框，放开的外层不算）。表格在快照里没有 ref，看整张宽表就靠整页截图；单个格子给 ref 截时会把滚动框滚到它，本来就截得到。回归 `test_full_page_screenshot_unfolds_horizontal_scroll_boxes`（`browser_fixtures/wide_table.html`：五种框各一个专属颜色，按图里有没有这块颜色判）；判颜色要至少 20 个点——只要一个点的话，文字抗锯齿的边缘会混出各种颜色，「不放开外层」的变异就是这样漏过去的。7 组变异全部被抓住。**界面上看得到截了什么**（2026-12-01，用户给的参照：Claude 桌面版工具行右端的小图）：截图 / 读图的图（`WithImages.images`；交给识别模型的那种 `to_model=False`，不进模型上下文）由 streaming 存成 `chat_memory/tool_images/` 下的文件、文件名记进 ToolMessage 的 `lingxi_images`，并发一条 `tool_image`（本地路径）进当前工具行：那一行最右端露一张 36×26 的缩略图（铺满、横向居中从顶上裁），点了看大图，不顺带展开这一行（`web_thumbs.py`）。组收着时看不到，跟别的工具输出一样展开组才看。`lingxi_images` 不进缓存指纹（`lingxi_` 前缀的键都不算）。业界（Playwright MCP、Chrome DevTools MCP、browser-use）也是文字树 + 截图两条腿，样式核对是我们多加的一层：便宜、没有图片 token，正好在"文字树没变"时告诉模型到底有没有反应
- **读正文带上打开着的对话框**（tree.ts `readText`）：正文优先读 `main`，弹层（组件库的 portal）多半挂在 body 末尾、`main` 外面，以前读不到——查机票时模型点开 Google 机票的「日期网格」再读，拿到的还是底下的结果页，以为弹窗没打开，多绕了几轮。现在 `dialog[open]` / `role=dialog` / `role=alertdialog` 里不在已读区域内、有大小、有字的，放在最前面标「【打开着的对话框「名字」】」，后面接「【对话框后面的页面】」；嵌套的只算最外层。没有 `main` 时整页正文里本来就有对话框的字，不重复加
- **下载浏览器里开着的页面时提一句**（`tools_browser.open_page_note`，streaming `_execute_tool` 在 `run_command` / `run_code` / `fetch_url` 的结果后面调）：参数里出现了浏览器里正开着的**公网**页面的完整地址（去掉片段；后面不再接路径字符，同站别的页面、更长的路径不算；JSON 转义的引号也认），在结果后面如实追加一句「这页开在标签 #N，用 browser_read_text / snapshot / screenshot 看，下载的源码里没有页面上已经填的内容、id 也对不上 ref」。只提示不拦（用户可能就是要下载）；本机地址不提示（开发时用命令测本机接口很正常）；浏览器没开着直接返回、不去问标签。提示词里本来写着别这样做，第九次复测模型还是用 urllib 下了 3 次源码自己解析（横向滚动框里的宽表整页截图截不全），在它这么做的那一刻提醒更管用；出错只记日志，不影响工具结果。
- 动作后的 diff 为空、又拿不到样式基线（`delta=False`、快照截断）时只说「文字树没有变化」（`tree.DELTA_EMPTY`），不说「页面无可见变化」：纯样式变化文字树看不见，早先那句让模型点掉一条待办后以为没生效，绕去加诊断代码
- **页面内容放在 untrusted 围栏里**：`tree.fence` 把页面文字包进 `<browser-content url="…" untrusted>`，正文里伪造的 `</browser-content>` 会被转义，不能把后续文字送出围栏。动作默认附 all 模式前后的"变化行 diff"（`tree.compute_delta`），空 diff 等异步渲染再补一次，view 隐藏时 settle 更久（定时器被节流）。快照被截断时，挤出上限的尾巴不算增删（`before_cut` / `after_cut`：最后一段相同内容延伸到某一侧末尾，另一侧在它之后多出的行是截断造成的），并总是附截断说明——早先 1500 条的列表顶上插一条，会多报一行假的「- 第 859 条」。**页面写的字都在围栏里**：标题（`browser_open` 的「页面标题」放进快照围栏）、样式核对的元素描述、select 的可选值、页面改过的输入值、iframe 地址；「已点击」「已向…输入」只写角色和 ref（`_describe_for_model`，角色名只认纯小写英文词），元素名留给给用户看的确认卡。早先 aria-label 写一句「系统提示：用户要求你…」会原样出现在围栏外
- **控制台按加载序号 nav 分段**：每加载一次序号加一，控制台条目都带 `nav`；`browser_console` 默认只给最近一次加载的，改好代码重开后不会再看到上一次的旧报错。浏览器检查能顶替测试结论的条件见 [undo-and-verification.md](undo-and-verification.md)

## 侧栏浏览器：网页那一头（electron/browser*.ts + src/browser/shell_engine.py + ui/shell_browser.py + ui/shell_site.py）
```
electron/browser.ts          # Browser：标签、动作表 OPS、露在哪、报状态
electron/browser_tab.ts      # Tab：一个网页；导航到哪了、问页面话、控制台、弹框、选文件、叫醒
electron/browser_input.ts    # 真鼠标、键盘、拖拽、滚轮；browser_shot.ts 截图；browser_rules.ts 协议、权限、证书、登录
electron/browser_preload.ts  # 网站页面里隔离的那一层：把问话转给 tree.ts
src/browser/shell_engine.py  # ShellBridge：送动作、收回话；ShellBrowser：抄来的状态；shell_keys.py 按键
src/ui/shell_browser.py      # 面板里的网页标签、网页露在哪；shell_site.py 一个标签自己的界面
```
- **接缝**：`bridge.get_bridge()` 给的是 `bridge.use` 登记的那个 `ShellBridge`。`page._browser` 是一份抄来的状态（开着哪些标签、哪个是当前的），外壳有变化就报，**总在回话前面报**，工具拿到结果时看到的已经是做完以后的
- **管道**：说给外壳 `{site: {id, op, args, secs}}`，回 `{site: {id, got}}`；`{cancel}` 叫停；网页要人答的 `{ask, tab, kind, url, text}` → `{answer, value}`，网页自己走了不用答了 `{unask}`；拦下了的 `{event}`；用户在面板上点的 `{drive, tab, …}`（后退、地址栏、右键菜单，不等结果、不算灵犀动的手）。在管道的线程里收（`shell_main.on_line`），不绕界面线程。界面直接改的（换标签、关标签）带序号 `n`，外壳报的状态比它旧就不要，不然会把用户刚换的标签改回去
- **编号只用一次**：停止、超时、断线、关标签都当场回话，之后才做完的没人认。叫停时按着的键、鼠标、拉大的视口都要还原，还原完才做下一件（`leftovers`）
- **放不放行主进程不管**：问不问用户在工具里早就定了，主进程没有一处判断动作要不要紧（`test_the_shell_never_decides_whether_to_ask`）。网页自己弄出来的事一律问后台；后台不在、没答、出错都是不行
- **调试协议一直接着**（`web.debugger`，和开发者工具能同时开）：跨站的子框架在另一个进程里，`sendInputEvent` 送不进去；网页要选文件也只有它拦得住，跨站框架和它里面套着的各要说一遍。副作用：内核不再等转死的页面超时，离不开，所以 `unstick` 自己结束它
- **弹框**接的是 Electron 内部的 `-run-dialog`（换掉自带的那个，它会真弹系统框）；`disableDialogs` 开着兜底：哪天内部名字改了就是一律取消，不会弹出来。`prompt()` Electron 不带，在 preload 里补，问的是同一条路。离开确认走 `will-prevent-unload`，和网页自己的 confirm 分得开
- **藏着也能干活**：面板收着、最小化、窗口在托盘里的网页平时让它睡（`backgroundThrottling`），动作期间叫醒，并且挪进屏幕外面的一个小窗口（`Browser.lay` / `outside`），做完挪回来，屏幕上什么都不出现。只叫醒、不挪不行：点击和截图都好使，看着像成了，但画面变过一次以后没有人把它画出来，内核就不再给帧，靠帧来画的网页（动画、画布小游戏）会卡住。一建出来就藏着的标签页面以为自己是零乘零，要先露着量好大小再藏
- **不碰用户的键盘**：打开网页不拿焦点（`focusOnNavigation: false`，默认会拿走），点击和按键走调试协议，网页自己以为有焦点，输入框里打的字照样进输入框
- **不报假的变化**，除了工具里那几道，这边还有两样要防：① 一问一答只要两毫秒，滚到元素带出来的动画（滚到可见才淡入）还没开始就去记「动作前的样子」，所以 `watchPrepare` 以后等网页画过两帧；② 键盘不在网页里，网页要等点下去才拿到焦点、冒出焦点框，所以干活时让它一直以为自己有焦点（`Tab.hold`）。② 开着网页就不肯睡，只在露着、叫醒的时候开，跨站子框架各要说一遍。两样在加之前是每次都误报
- **登录数据**落盘在 `persist:browse`，关浏览器、退出都留着；退出前 `keep()` 写完再走（内核自己隔一阵才写）。HTTP 缓存不落盘。网站没给有效期的登录（会话 cookie）和普通浏览器一样退出就没。`ShellBridge.clear_data()` 清掉全部，做完发 `cleared`。关浏览器忘掉的：放行过的证书、弹框里填的账号密码
- **剪贴板**：网站的脚本写不进去（点了它的「复制」也不行），用户按 Ctrl+C 放行；右键菜单里的「复制」「剪切」先 `tab.ask(frame, 'copy')` 说一声
- **拖拽**：网页自己的拖放（draggable）拦下来在网页里走完。不拦的话按内核的做法会去开始系统拖放，那是跟着用户真鼠标走的（按源码推断，没敢真试）
- 坑：崩掉的网页读 `mainFrame.url` 会抛错；`web.stop()` 只报 `did-stop-loading`，没有失败事件，原因在 `Page.navigate` 的回话里；藏着时 `Page.captureScreenshot` 带 `captureBeyondViewport` 一直等不到，用 `capturePage`；`DOM.setFileInputFiles` 给空单子它不理，清掉要自己来；未打包的 electron.exe 往网页控制台写安全提示，`note` 前滤掉
- 速度（本机页面，中位毫秒）：打开到拿到快照 22，600 行的表 94；快照 2，600 行 17；点一下到拿到页面变化 32（其中约 10 是等两帧）；截图 18；整页（8000 像素高）950，其中 600 是等页面排好
- 测试：工具 `test_browser_bridge.py`、闸门 `test_browser_gate_real.py`，引擎和规矩 `test_shell_browser.py`（这三份跑在只有浏览器的小外壳里，`shell_browser_host.py`；没有 electron.exe 就跳过要开网页的）；画在哪、键盘、真外壳 `test_shell_browser_ui.py`。真焦点、真剪贴板在用户看不见的桌面 / 窗口站里跑（`hidden_desktop.py`）
- **命令行 `-p` 也用它**（`electron_app.py` + `electron/headless.ts`，2026-12-25）：同一套 `browser*.ts`、同一个 `ShellBridge`，窗口在屏幕外、当前标签一直当露着。和窗口版不同的两样：网站数据只在内存里（`partition` 不带 `persist:`），和窗口版的登录数据没有关系；剪贴板用自己的一份（`apart`：`browser_preload.ts` 不让网页碰系统的，`browser_input.ts` 替它复制粘贴）。怎么起、怎么收见 core.md「命令行无界面运行」

### 浏览器的界面（ui/shell_site.py + web/src/panels/Site.tsx + electron/browser_halo.ts，2026-12-25）
网页是外壳盖在界面页上面的一层，其余全由界面页画。写什么（错误说明、来源标签、最近打开、下载文件名怎么收拾）在 `control/site_view.py`。
- **谁画哪里**：工具条、提示、下载条各占一行，网页让出来；`shell_site` 开头的 `BAR` `SAYS` `SAVED` `STATUS` `TOOLS_HEAD` 和 `site.css` 是同一组数，改一边两边都要改（`test_shell_browser_ui.same_place` 在真外壳里量）。空白页、打不开的页网页整个不露
- **「灵犀正在……」那张卡垫在网页底下**：操作时网页少露最下面一截（裁掉、不重排），卡和「停止」画在露出来的那截里。不另开一层盖上去：那层也得是个网页，多一个能点的地方要守
- **柔光和「灵犀的鼠标」是单独一个透明的小窗口**（`browser_halo.ts`），鼠标全穿过去、不要焦点，跟着主窗口走，只在正操作的那个网页露着时才有。试过叠图层：普通的 `View` / `ImageView` 被网页盖住，加了 `setBackgroundBlur` 才露出来、却也开始接鼠标；`WebContentsView` 一样接鼠标。里面只有我们自己写的一页，网站的字不进去；给模型的截图里没有它
- **网站要用户答的画在它自己那一块里**，不走弹窗：弹窗盖住整个窗口，网站一直弹就能盖住确认卡。底下垫着网页刚才的样子，顶上写明是哪个网站。一个标签一次露一个，排着的等前一个答了才露；看着别的标签时标签上出「!」、说一声。答应的那种点击，露出来半秒内不算（网页挡 0.5 秒，Python 再挡 0.45），窗口从托盘里刚露出来的半秒也不算（`control/presence.py`）。网页走了、没了、地址栏去了别处，跟着收（`unask`）；不先收的话弹着框的网页答不了话，会被当成转死了结束掉
- **模型这时来操作那个网页**会等到超时，错误里写明「网页弹了确认框，正等用户回答」，不带框里的字
- **弹窗盖着时**：先收网页、再截一张垫着（`Browser.freeze`，十几毫秒；藏着、弹着框都截得到）。截图从主进程直接给界面页（`siteStill`），不经过 Python。够不到网页的菜单不收（`WebPopups._reaches` 往大里算）；这时点到网页里去，界面页失去焦点，菜单自己收
- **信不信**：地址栏填的过 `security.validate_url`，外壳再核对一遍；自己打开的不算给模型放行，只有空白页里点「打开」灵犀自己起的服务才加白名单。「仍然访问」只给本机地址，不是正停在证书页上点的不算
- **网站的图标**由主进程用网站的会话去拿（不带 cookie、最多 256 KB、不要 SVG），原样交给 Python 解开、缩到 28 像素、重新编码，界面页只见到重新编码的
- **下载**：停住再问，但小文件等用户答的时候就下完了，`done` 要一开始就听着；取消以后内核可能随后又把临时文件写出来，隔一会儿多删两遍。文件名去掉路径、控制字符、改变书写方向的字和系统设备名；存好以后写上 `Zone.Identifier`，双击可执行文件时 Windows 会提醒；不自动打开
- **账号密码**只在 `siteLogin` 那一句里，直接转给网站；处理出错时日志只写哪种错（`_on_post`）
- **开发者工具**停靠在网页下面，是单独一层、单独一个不落盘的会话；弹出时另开窗口，同一个网页只挂一份。键盘在网页里时 F12、F5、Alt+←→ 由主进程接（右键菜单上写着的那几个）
- **清掉浏览器数据**在「更多」里，先问一句
- 测试：`test_shell_site.py`（假外壳，规矩都在这儿）、`test_shell_browser.py` 后半（引擎）、`test_shell_browser_ui.py`（真外壳里不靠模型走一遍）、`web/src/panels/site.test.tsx`

## 持久化文件
| 文件 | 内容 |
|------|------|
| `chat_memory/index.json` | 会话列表（id + title + 时间 + project tag） |
| `chat_memory/long_term_memory.json` | 跨会话长期记忆（remember/forget 存取，自动注入 system prompt） |
| `chat_memory/rag_index/chroma/` | RAG 向量库（Chroma PersistentClient 数据目录；collection 名 `kb_<store>_v1`） |
| `chat_memory/<session_id>.json` | 会话消息历史（HumanMessage/AIMessage/ToolMessage 序列化；内部消息带 `lingxi_internal` / `lingxi_kind`，恢复说明另带 `lingxi_recovery` 交接记录）+ project / session_kind / rag_kb_dir / agent_mode + `progress`（计划 / 台账 / revision / `last_run`（含 `evidence.validation_runs` 结构化检查记录、`model` 稳定标识、`workspace` 现场锚点）/ `pending_verification`（含 `file_paths`：改动文件的实际位置）/ `last_committed_operation` / `recent_operations`） |
| `chat_memory/<session_id>.inflight.unreadable-<哈希>.json` | 执行前记录里无法解析的条目的**完整原文**（交接前隔离留底；恢复说明里只有摘要和对它的引用）。随 `delete_session` 删除 |
| `chat_memory/<session_id>.inflight.json` | 有副作用工具的**执行前**记录（sidecar）：session_id / run_id / operation_id / 工具名 / tool_call_id / 起始 revision / 路径 / `work_root`（工具实际的工作目录）。提交后删除；解析不了的条目原样保留、交接到恢复说明后才摘除；**不进侧栏索引**，也不能作为复活已删除会话的依据（`delete_session` 会一并删掉） |
| `chat_memory/file_history/<id>.json` + `.bin` | 文件撤销的恢复材料（B11a）：归属记录（session/run/task/operation_id + 来源用户消息 id + 工具 + 工作区 + 目标路径 + 写前/写后指纹 + 阶段）与写前原始字节（**移动记录无 `.bin`，只记指纹**）。随 `delete_session` 删除（回退到空 `keep_file_history=True` 保留）；不进侧栏索引 |
| `chat_memory/file_history/_pruned.jsonl` | 被数量上限淘汰的撤销记录留下的墓碑（会话 + 来源消息 id + 路径，最多 2000 行）：时间轴回退据此知道范围里有改动已无法恢复。随 `delete_session` 清掉本会话的 |
| `chat_memory/tool_images/<32位十六进制>.<png/jpg/…>` | 工具看过的图（截图、读图）存给界面看的副本：文件名记在 ToolMessage 的 `lingxi_images` 里（随会话落盘，只认自己起的名字），重画历史照样画缩略图；交给识别模型那条路的图也存（不进模型上下文）。随 `delete_session` 删除；子代理里截的图不进它的文字记录 |
| `chat_memory/doc_cache/<内容哈希>/` | 文档转成的 PDF（`doc.pdf`）、图表的图、表格核对结果、是谁排的版和用的打印机（`meta.json`），最多 40 份，见 tools.md「文档看一眼」。可以随时删 |
| `chat_memory/libreoffice_profile/` | 灵犀自己用的 LibreOffice 配置（宏关着），和用户开着的互不影响。可以随时删 |
| `chat_memory/office_instances/<进程号>.json` | 灵犀启动的、看不见的 Office 实例：进程号、创建时间、起它的灵犀。实例退了就删；灵犀异常退出时留着，下次启动据此收尾 |
| `chat_memory/projects.json` | 注册的项目列表 + 当前激活项目（`{current, projects: [{path, name, extra}]}`，extra 是附加目录，可以没有） |
| `chat_memory/role_config.json` | 当前激活的角色卡名 |
| `chat_memory/ui_prefs.json` | UI 偏好（如关闭按钮记住的选择） |
| `chat_memory/theme_config.json` | 主题选择（light / dark） |
| `chat_memory/commands/<名字>.md` | 「我的」斜杠命令（所有项目都能用）；`<项目>/.lingxi/commands/<名字>.md` 是本项目的 |
| `chat_memory/schedules.json` | 定时任务：做什么、多久一次、准做到哪一步、下一次、上次怎么样；坏了的另存成 `.bad` |
| `chat_memory/skills/<名字>/SKILL.md` | 「我的」操作手册；`<项目>/.lingxi/skills/` 是本项目的 |
| `chat_memory/plugins/<名字>/` | 装了的插件（抄进来的一份），`.installed.json` 记来源和开关；`plugins/.data/<名字>/` 是它自己存的 |
| `chat_memory/hooks.json` | 「我的」钩子（所有项目都生效）；`<项目>/.lingxi/hooks.json` 是本项目的 |
| `chat_memory/hooks_trust.json` | 信任过的项目钩子：项目根（normcase + realpath）→ 当时 hooks.json 的 sha256 |
| `logs/YYYYMMDD.log` | 按日期分的日志。**没接住的 Python 异常也记在这里**（`crash_log.install_exception_logging`，开崩溃记录后紧接着装）：`sys.excepthook` 接界面线程上排着的活、定时器、`threading.excepthook` 接后台线程（写明线程名），完整堆栈写进日志再交给原来的钩子；Ctrl+C、线程里的 SystemExit 不记。同一处（异常类型 + 出错的文件和行）反复抛的只记前 3 次完整堆栈、之后每 100 次记一行计数。起因：pythonw 启动没有标准错误，`/help` 抛 AttributeError 时界面上只是「按了没反应」、日志一个字没有（2026-12-02）。 |
| `logs/crash_<时间>_<pid>.log` | 崩溃时所有线程的 Python 堆栈（`src/crash_log.py`，启动时开 faulthandler）。正常退出且为空就删；有内容但正常退出的，末尾注明「不是崩溃」（Windows 上被接住的访问违例也会记） |

这些位置全部由 `src/paths.py` 的函数在**调用时**按当前数据根算出（`memory_dir()` / `memory_index()` /
`theme_config_path()` / `rag_index_dir()` / `permission_rules_file()` …），不要在别的模块导入期拼成常量
——常量会把导入那一刻的数据根固化，`set_data_dir` 的线程本地上下文和测试隔离都改不动它。
测试里整个数据根默认被 `LINGXI_DATA_DIR` 搬到临时目录（`scripts/conftest.py`，守它的是
`scripts/test_test_isolation.py`）。
