# 多智能体并行与 worktree 隔离

## 解决什么问题
一个大任务里常有几个**相互独立**的子任务（比如「分别改三个不相关的模块」）。串行做慢，并行做又怕多个 Agent 同时改文件互相踩踏。灵犀的解法：`spawn_agents` 把独立子任务并行派给子 Agent，**每个子 Agent 在自己的 git worktree 隔离区改代码**，跑完再把改动应用回主项目。

## 两种子代理：写代码的 vs 只读探索的
| | `spawn_agents`（`src/subagent.py`） | `explore`（`src/tools_explore.py`） |
|---|---|---|
| 干什么 | 并行改代码 | 弄清一个问题，交回带 `路径:行号` 的报告 |
| 隔离 | 每个子 Agent 一个 worktree | 不建 worktree，直接读项目（`worktree=项目根`） |
| 工具 | 全套（含写） | 只绑只读工具 `EXPLORE_TOOL_NAMES`（不含 run_command / run_tests——它们会执行项目代码） |
| 确认 | 派之前问一次 | 不问，Plan 模式也放行、可并行 |

explore 的要点：会话级字段 `allowed_tools`（`resolve_bound_llm` 只绑这些、`_execute_tool` 再硬拦一道）、`max_rounds`（quick 8 / medium 20 / thorough 40）、`system_prompt_override`。跑满上限时多调一次模型（不带工具）把已查到的写成报告，而不是只交回一句「已达上限」。遥控只读模式不放行它（子代理能读任何项目文件，会绕过敏感文件黑名单）。

## spawn_agents 的流程
1. **前置检查**（`tools.spawn_agents`）：子 Agent 不能再派子 Agent（递归深度天然封顶）；当前会话开着隔离模式时不支持（子 Agent 基于主项目 HEAD 改、合并回主项目，会绕过当前隔离）；任务列表不能为空。
2. **派之前先问用户**：确认卡列出全部子任务，并写明「它们会在各自隔离区里改文件、执行命令，不再逐条问你；做完自动合并回项目」。属于 `ALWAYS_ASK_KINDS`——每次都问、不给「记住」，只有「跳过权限确认」模式放行；无界面时默认拒绝。以前派之前不问，「手动」模式下模型派个子 Agent 就绕开了全部确认。
3. **建子会话**（`subagent.spawn`）：项目不是 git 仓库就直接返回「需 git 仓库才能并行隔离写」。每个子任务一个 `Session`，`is_subagent=True`、`agent_mode="act"`，继承父会话的模型和思考档位；`parent_run_ledger` 指向父账本。`worktree.create` 建隔离区；`HeadlessUI` 接住子 Agent 的输出，工具行带 `[子 Agent i]` 前缀转给父界面。
4. **并发与超时**：`Semaphore` 并发上限 4，整体超时 300 秒；父会话一停，监控线程把所有子会话的 `stop_flag` 置位。
5. **合并**：只有明确 `completed` 且父子都没停止才 `worktree.finish(apply_changes=True)`；失败、取消、超时都**保留隔离区**并写明原因。合并后把改过的文件标脏、清掉父会话「测试已通过」的结论——子 Agent 的改动必须重新验证。
6. 汇总成一条 ToolMessage 回到主循环：每个子任务的 `merge=ok/conflict/skipped/timeout`、改了哪些文件、摘要、详情。

## 子 Agent 里的确认与边界
- **不逐条问**：`_confirm_file_write` / `run_command` 里 `is_subagent` 直接放行（派出时已经问过），但先过 worktree 沙箱。
- **沙箱**（`tools_common`）：子 Agent 的 `_project_cwd()` 只返回自己的 worktree（没有就返回空 → 一切文件访问被拒）；`_subagent_path_rejection` 拒绝 worktree 外路径；`_subagent_command_rejection` 拒绝命令里的 `..`、盘符绝对路径、UNC、`\Windows\...` 这种盘符相对路径等。
- **浏览器不在 worktree 隔离里**：子 Agent 点下去改的是真实页面和真实数据，派出时那次同意管不到。所以有后果的浏览器动作（提交 / 删除 / 支付）**直接拒绝**，让它把这一步写进结果交回主会话；普通动作不逐条问。
- ask_user / propose_plan 在子 Agent 里不弹卡，让它把问题写进回复。
- 子 Agent 是临时会话：不落盘、不写运行记录、不发通知、不起标题。用量并入父账本、单独列一行——**worktree 隔离的是文件，不是成本**。

## worktree 隔离区（`src/worktree.py`）
- **创建**：建在 `<项目>/.lingxi-worktrees/<id>`，分支 `lingxi/<id>`，基点 `base_sha` 在创建时解析一次 HEAD，建分支和最后算净补丁用同一个 SHA。把 `.lingxi-worktrees/` 写进 `.git/info/exclude`（本地忽略，不改用户被跟踪的 `.gitignore`），否则隔离目录会出现在主项目 `git status` 里、甚至被 `git add -A` 带进提交。
- **元数据**：`lingxi-worktree.json` 存在隔离区真实的 Git admin 目录里（不进用户 diff），记 `base_sha` 和原始 `project_path`。缺失、损坏或身份对不上 → 保留隔离区、拒绝自动合并，仍允许用户显式丢弃。
- **算改动**（`changed_files`）：用临时 index（`GIT_INDEX_FILE`）`git add -A` 再 `git diff --cached base_sha`，一次拿到已提交、未提交、未跟踪的净变化，且不动真实暂存区。读取失败抛异常，**不能伪装成没有改动**。
- **应用回主项目**（`_apply_changes_to_project`）：相对 `base_sha` 的净补丁先 `git apply --check --3way --binary` 预检，再真正应用；应用失败按事先的快照恢复主项目文件，保留 worktree 并报冲突。
- **并发**：所有生命周期操作用 `_WT_LOCK`（RLock）串行化——注册表被 UI 线程、worker 线程、退出清理共享，并发 `git worktree add` 还会撞 git 的 index 锁。
- **隔离模式**：顶栏也能手动给普通会话开隔离（`header._toggle_isolation`），`Session.worktree` 让该会话所有文件 / 命令落在隔离区；关闭时把改动应用回主项目再清理。

## 为什么用 git worktree 而不是拷贝目录
- worktree 共享同一个 `.git` 对象库，开销比整目录拷贝小得多。
- 天然带分支和 diff 能力，「改了什么」「怎么应用回去」都走 git，冲突可见可控。
- 一个子 Agent 改崩了，不影响主工作区和其它子 Agent。

## 沙箱是 best-effort，不是安全边界
路径 / 命令拒绝是「防手滑越界」，不是对抗恶意代码的沙箱。代码注释里写明了已知漏掉的写法：未展开的环境变量（`%SystemRoot%` / `$HOME`）、命令替换 `$(...)`；真正的边界是 `run_command` 的 cwd = worktree。目的是**防止并行任务互相污染**，而非防入侵——面试时别把它说成安全隔离。

## 面试可讲点
- 「派之前问一次、之后不逐条问」是在吞吐和控制之间找平衡点；但隔离覆盖不到的地方（浏览器、MCP 工具）就收紧：浏览器有后果的动作直接拒绝，MCP 只放行 server 声明了只读（`readOnlyHint`）的工具（`streaming._mcp_call_refusal`，2026-12-03）。
- 合并只在「明确完成」时自动进行，其它情况一律保留现场——宁可让用户多处理一次，也不把半截改动合进主项目。
