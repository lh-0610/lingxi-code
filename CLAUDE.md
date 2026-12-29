# 灵犀 Code (lingxi-code)

**Windows 桌面 AI 编码助手**：Python 后台（LangChain）+ Electron 外壳 + React 界面。
Agent 工具调用 · 写盘确认闸门 · 改完自检的验证闭环 · RAG 知识库 · MCP · worktree 隔离的并行子 Agent；任意模型可切。

> 专注代码助手；桌面宠物等娱乐属性已移除，以后另开独立应用。
> 角色卡放 `roles/*.md` 加载（仓库附 `example.md` 模板）。

## 文档地图

本文件只放每次都要知道的：怎么跑、开发约定、已知取舍。架构细节按主题拆在 `docs/architecture/`，**这些文件不会自动加载——改哪块先读哪篇**。

| 文档 | 内容 | 改这些之前先读 |
|---|---|---|
| [overview.md](docs/architecture/overview.md) | 目录与模块一览；支持的模型、自定义模型 | 找文件在哪、加模型 |
| [core.md](docs/architecture/core.md) | 对话核心、控制逻辑和界面的分工、项目（工作区）、`agent` facade、多会话并发、Prompt 缓存分层与前缀断裂检测、设置热更新、主循环边界与错误恢复、命令行无界面运行（`-p`：审批、输出、退出码、Ctrl+C） | `agent.py` `streaming.py` `session.py` `state.py` `roles.py` `cache_fingerprints.py` `llm_errors.py` `projects.py` `config.py` `config_apply.py` `ui/config_watch.py` `cli.py` `headless.py` `electron_app.py` `control/` `ui/control_host.py` |
| [runs-and-recovery.md](docs/architecture/runs-and-recovery.md) | 运行记录与中断恢复（B03）、运行账本（用量/费用/工具统计）、工具边界 inflight sidecar、运行结果卡（B06）、恢复检查与继续任务（B04） | `run_records.py` `run_ledger.py` `usage_stats.py` `control/usage_view.py` `result_view.py` `control/results.py` `recovery.py` `workspace_anchor.py` |
| [tasks-and-input-queue.md](docs/architecture/tasks-and-input-queue.md) | 任务身份与要求/计划分离（B05）、统一退出屏障（B09a）、运行中输入队列（B09b） | `task_state.py` `control/task_view.py` `input_queue.py` `control/queue_view.py` `control/send.py` `control/admission.py` `control/queue_dispatch.py` `control/task_switch.py` |
| [background.md](docs/architecture/background.md) | 后台进程管理（B10a）、后台任务面板（B10b，右侧停靠栏的「后台」标签） | `background.py` `agent_watch.py` `control/background_view.py` |
| [undo-and-verification.md](docs/architecture/undo-and-verification.md) | 文件改动的安全撤销（B11a）、验证闭环与自动修复 | `file_history.py` `file_transaction.py` `verification.py`，以及写盘工具 |
| [tools.md](docs/architecture/tools.md) | 工具列表、命令不带管理员权限、文档看一眼（转页面图、核对表格）、老格式、公式结果写进文件、列宽、计划稳定性、改后自我校验 | `tools*.py`：新增或修改工具；`win_rights.py`；`doc_convert.py` `office_host.py` `doc_sanitize.py` `sheet_check.py` `sheet_values.py` `sheet_formulas.py` `sheet_widths.py` `sheet_shift.py` `sheet_ops.py` `xlsx_keep.py` `doc_upgrade.py` `pdf_web.py` `ui/web_docs.py` |
| [subsystems.md](docs/architecture/subsystems.md) | 子 Agent 与 worktree、代码导航、持久化、会话历史、角色卡、托盘、桌面通知、定时任务、目标循环（/goal）、斜杠命令、钩子（Claude Code / Codex 同名事件、PreToolUse 决策、信任卡）、MCP、插件、RAG、长期记忆、侧栏浏览器、弹窗和右键菜单、持久化文件清单 | `subagent.py` `agent_defs.py` `worktree.py` `lsp_client.py` `codeintel.py` `memory*.py` `auto_memory.py` `mcp_client.py` `mcp_auth.py` `rag/` `ui/desktop_notify.py` `schedules.py` `watches.py` `unattended.py` `command_reach.py` `control/schedule_runs.py` `goals.py` `slash_commands.py` `ui/slash_input.py` `skills.py` `hooks.py` `plugins.py` `control/cards.py` `control/card_view.py` `control/card_forms.py` `control/remote_confirm.py` `ui/card_host.py`（确认卡） `browser/` `tools_browser.py` `electron/browser*.ts` `ui/dialogs.py` `ui/context_menus.py` |
| [web-ui.md](docs/architecture/web-ui.md) | 界面（Electron + React + TS）：工程和构建、消息协议、Python 和网页的分工、输入区、等用户点的卡、弹窗和设置、外壳（托盘 / 退出 / 重启 / 打包）、界面线程、不可信内容 | `web/` `electron/` `shell/` `shell_main.py` `open_shell.py` `loop.py` `box.py` `ui/web_*.py` `ui/shell_*.py` `scripts/web_build.py` `scripts/gen_web_protocol.py` |

`docs/architecture/` 跟代码一起改、一起提交；`docs/` 下其余资料（规格、方案、评审记录）只在本地，不进仓库。

## 运行

```bash
# 一次装齐、版本与 CI 一致（requirements.lock 由 scripts/lock_deps.py 生成，改依赖后重新生成）
pip install -r requirements-dev.txt -c requirements.lock

# 主依赖（完整清单见 requirements.txt）
pip install langchain langchain-ollama langchain-openai langchain-anthropic langchain-google-genai pypdfium2 markdown requests pillow numpy chromadb

# 界面用的 Electron（只要一次；官方发布包，核对校验值，放在用户目录的 .lingxi/electron）
python scripts/get_electron.py

# 知识库 PDF 摄取（可选；没装则只收 .md，目录里有 .pdf 会在重建索引时明确报错）
pip install pypdf

# 办公文档（可选）：read_file 读 Excel、write_excel / edit_excel 生成和修改 Excel 用 openpyxl；
# write_document / edit_document 生成和修改 Word / PPT 用 python-docx / python-pptx（PDF 用 Electron 排，不用装）。
# 没装时对应工具报错说明；read_file 读 Word / PPT 用标准库，不需要装；老格式（.doc / .xls / .ppt）要装了 Office 或 LibreOffice
pip install openpyxl python-docx python-pptx

# read_image 和右侧预览看 Word / PPT / Excel 的成品、写表格时算公式结果（可选，Windows）：用本机 Office。
# 没装 pywin32 或没装 Office 时退回 LibreOffice（装了的话，表格不核对），都没有就说明看不了、公式没算
pip install pywin32

# MCP 客户端（可选；没装则 MCP 功能静默跳过）
pip install mcp

# 代码导航（可选；多语言 LSP 最准：Python/TS/JS/Go/Rust/C-C++/Java 按扩展名选服务器 →
# Python 没有服务器退 jedi，其它语言给安装提示 → 都不可用退回 search_files）
pip install jedi python-lsp-server   # 或 pip install pyright（需 Node）；其它语言装对应服务器：typescript-language-server / gopls / rust-analyzer / clangd / jdtls

# 代码地图增强（可选；tree-sitter 多语言符号提取，没装则回退内置正则）
pip install tree-sitter tree-sitter-python tree-sitter-javascript tree-sitter-typescript

# 配置
cp config.example.json config.json   # 编辑填入密钥

# Ollama（可选）
ollama serve && ollama pull qwen3.5:latest

python main.py
python scripts/run_shell.py   # 用假模型和临时数据试界面，不碰平时的

# 改了 web/（界面）、electron/（外壳）里的 .ts 源码才需要（要装 Node）：构建产物和源码一起提交
python scripts/web_build.py
cd web && npm test

# 无界面跑一个任务就退出（不开窗口；需要确认的操作默认拒绝，--mode 放宽；细节见 core.md「命令行无界面运行」）
python main.py -p "修好 test_calc.py 里失败的用例" --project D:\some\repo --mode accept_edits --output json
#   --mode plan|manual|accept_edits|auto|bypass（默认 manual）  --output text|json|stream-json（默认 text）
#   --model 名字片段  --save（存进会话列表，默认不存）  --max-rounds N  --verbose
#   退出码：0 完成 · 1 失败 · 2 参数/配置不对 · 3 改了没验证 · 4 到轮数上限 · 130 Ctrl+C
#   打包版 exe 是窗口程序（没有控制台），命令行模式只在源码运行时用

# 测试：全量并行跑约 10 分钟（2026-12-25 用 7 个进程量的，真起 Electron 的那些占大头）；改代码时先只跑相关的测试文件
# --capture=sys 不能省：pytest 默认按文件描述符捕获输出，xdist 的工作进程会起不来（connection already closed）
# 要开真网页的用例起不露面的 Electron，没装就自动跳过
python -m pytest scripts -n 8 --dist loadfile --capture=sys
# 真 Office 用例（起停真的 Word / Excel / PPT，约 1.5 分钟）并行时自动跳过，改了 doc_convert / office_host /
# doc_sanitize / sheet_check / sheet_values / sheet_formulas / sheet_widths / sheet_shift / sheet_ops / xlsx_keep / number_text / doc_template / docx_edit / docx_toc / doc_upgrade 之后要单独跑；没装 Office 也会跳过
python -m pytest scripts/test_office_real.py --capture=sys

# 离线回放：改发送流程 / 工具输出 / 回收逻辑后跑一遍，看前缀稳定性和折算成本有没有退化
# （不联网、不改 chat_memory；system 与易变内容用当前值，成本是近似，看相对退化）
python scripts/replay_sessions.py
```

## 开发注意事项

### 通用
- **Python 3.14 环境**，`ConversationBufferMemory` 等旧版 LangChain API 不可用
- **路径**：`src/paths.py` 的 `_app_data_dir()` 在 dev 期返回 src 上一级目录（项目根），打包后返回 `%APPDATA%\灵犀`；`LINGXI_DATA_DIR` 可整体覆盖这个数据根（测试默认隔离就靠它，正常启动不设）
- **测试默认隔离，不靠用例自觉**：`scripts/conftest.py` 在导入任何 src 之前设 `LINGXI_DATA_DIR` / `LINGXI_LOG_DIR` / `LINGXI_CONFIG_PATH`，把数据根（chat_memory 下的会话/索引/主题/权限规则/RAG 索引/长期记忆）、日志、配置全指到临时目录，worker 线程也默认落在临时根。`chat_memory` 下的文件路径一律用 `paths` 的函数在**调用时**取（`memory_dir()` / `theme_config_path()` 等），**别在导入期拼成常量**——`_base.THEME_CONFIG_PATH` 就这样绕过隔离，每跑一遍全量把用户真实主题翻转一次。防回归断言在 `scripts/test_test_isolation.py`
- **测试换一台机器、换一个终端也要能跑**（CI 是英文的 Windows、从 PowerShell 起，只手动触发、隔好些天才跑一次，2026-12-25、12-29 两次都是攒了一堆才发现）：① 写文本文件写明 `encoding="utf-8"`（`write_text` / `open(…, "w")`，产品代码也一样）——没写的按系统自己的编码写，本机是中文系统写得了，英文系统（cp1252）一写中文就 `UnicodeEncodeError`；② 测试建的文件夹要让去掉管理员权限的命令进得去——带着管理员权限时新建的东西归「管理员组」，`tmp_path` / `mkdtemp` 的文件夹又只给归谁的那个，所以 `scripts/conftest.py` 一开头就把「新文件归谁」改成用户本人（`_new_files_are_mine`，要在建任何临时文件夹之前）。以前本机一直是过的，只因为是从 Git Bash 起的（它自己会这么改），从 PowerShell 跑就是 600 多条「当前目录无效」。`scripts/test_runs_elsewhere.py` 守这两条；中文放在变量里再写的、没写 encoding 去读的，它看不出来，还得靠 CI
- **写入 state**：必须 `state.X = ...`（不是 `agent.X = ...`）
- **读配置在用的时候读**：`from . import config` 后 `config.X`（或函数里 `from .config import X`），别在模块顶层 `from .config import X`——设置是热更新的（`config.reload()` 就地重算），顶层抄走的值永远是启动时的。启动时就定下来的东西（客户端、线程、子进程）要跟着变的，在 `config_apply.apply` 里加一段。测试改配置 patch `config` 模块
- **拿正则扫外面来的文字**（命令和测试的输出、依赖文件、网页、模型的回复、用户的文档）：开头没锚住的 `\s*` / `\d+` 后面再跟必须出现的东西，碰上一长串空格或数字就按长度的平方回溯；`re` 跑的时候不放 GIL，整个程序卡住，「停止」也按不动（出过三次）。前面加 `(?<!\s)` 这类回顾、`re.M` 下的 `^\s*` 写成 `^[^\S\n]*`、用占有量词，或者干脆不用正则。`scripts/test_regex_speed.py` 把 `src/` 里写死的正则都量一遍，新写的慢了它会点名
- **新增工具**：在对应领域的 `src/tools_*.py` 里用 `@tool(parse_docstring=True)` 定义（`tools.py` 只做注册表，不再往里写实现），在 `tools.py` 导入并加进 `ALL_TOOLS`（`get_tool_map()` 自动从中构建 name→tool 映射）；如果是文件类工具记得用 `_resolve_path()` 解析相对路径。**说明按 `docs/architecture/tools.md`「工具说明怎么写」来**：第一句做什么，需要时一句什么时候用 / 用哪个替代，参数写进 `Args:`（会进参数结构）；实现机制、设计理由不写进说明。`SYSTEM_PROMPT` 不再逐个列工具，只有新工具改变了跨工具的选择（「找 X 用它，别用 Y」）时才在「怎么选工具」里加一句
- **新增模型**：编辑 `src/models.py` 的 `MODEL_LIST` 元组列表，并在 `_create_llm()` 加 dispatch 分支
- **改界面**：画什么、算不算数放 `src/control/`（纯 Python，可单测），发什么放 `src/ui/web_*.py`，怎么画放 `web/src/`。加一种消息：改 `web_protocol.py` → `python scripts/gen_web_protocol.py` → `python scripts/web_build.py`，产物一起提交

### 界面相关
- **没点过就是没同意**：确认卡、弹窗、网站要用户答的，页面崩了、断线、画不出来、要退出，一律按取消 / 拒绝处理。加新的「等用户点」走 `control/cards.py` 或 `ui/web_popups.py`，别另写一套
- **网页发回来的只当「点了哪个编号」**：路径、网址、命令由 Python 查自己存的那份；模型写的、工具输出的、网站给的字一律当纯文本（回复正文除外，它按白名单重建）
- **弹窗一律用 `src/ui/dialogs.py`**；删除、跳过权限确认这类危险操作用 `confirm_danger`（默认聚焦取消、Enter 等于取消）。选文件走 `ui/desktop.py` 的 `FileDialog`，右键菜单用 `context_menus.make_menu` / `add_item`
- **工作线程不直接动界面**：经 `Signal`（`signal_bridge.py`）或 `loop.post` 排到界面线程；定时回调写 `Timer.singleShot(ms, 主人, 方法)`，带上主人，主人没了就不叫
- **别在界面线程里等工作线程**，会互相等死
- **对话区里别用 `vh` / `vw` / `position: fixed`**：那是整个窗口的，用 `cqh` / `cqw` 和 `absolute`
- **新导入的库会拖慢启动**：启动的十来秒基本是导入各家模型的 SDK，别在 `src/` 顶层再加重的导入
- **子进程不用自己加 `CREATE_NO_WINDOW`**：没有控制台时启动就装了 `win_subprocess`，所有 Popen 默认不建窗口；只有真要给子进程开一个可见控制台时才显式传 `CREATE_NEW_CONSOLE`
- **自动检查时窗口不露面**：测试一律走 `fake_shell.py`（不起 Electron）或 `live_page.py`（不露面的 Electron），不出声、不抢焦点、不碰系统剪贴板

### 配置
- `config.json` 含 API 密钥，**已 `.gitignore`，禁止提交**
- MiMo 模型走 Anthropic 兼容接口（`ChatAnthropic` + 自定义 `base_url`）
- DeepSeek 所有模型（含 `deepseek-flash`）服务端默认开思考，要显式 `extra_body={"thinking": {"type": "disabled"}}` 才能关。Chat Completions 通道（`deepseek` 类型，以及 base_url 指向 api.deepseek.com 的自定义 OpenAI 协议模型）一律关：它没有思考档位、思考内容也回传不了，不关就每轮白花思考 token（`models._deepseek_no_thinking`）；要思考走 responses 通道
- `python installer/build.py` 打包并用 Inno Setup 出安装程序：后台由 PyInstaller 打（`lingxi.spec`），外壳由 `installer/build_shell.py` 套上（`installer/lingxi.iss`，AppId 不能改）

## 已知限制与有意取舍（避免 code review 反复重提）

> 这类「单一真相」记录放在入口文件里，保证每次都会被读到（AGENTS.md 指向本文件）。

### 已接受的残留（评估后暂不修）
- **`fetch_url` 走代理时不防 DNS 重绑定**（`tools_web.py`）：直连（默认，`fetch_url_allow_proxy=false`）时请求连的就是校验过的地址（`_Pin`，2026-12-29 做的；之前这里记的「公网域名重绑定到内网、GET 有副作用」那条残留已经堵上）。开了 `fetch_url_allow_proxy` 且系统配了代理时，域名是代理那头解析的，钉不住、连上的是谁也看不到——校验只剩发请求前的那一次。要靠代理上网的人才会开，代理自己通常也到不了用户的内网。
- **Claude Code（`claude -p`）不支持图片输入**（`claude_code.py`）：print 模式无受支持的图片传入方式，只能传文本；已在 UI 明确提示而非静默丢弃。

### 有意跳过（ROI 低 / 非问题）
- **C1** claude CLI 版本探测回退：现行 CLI 早稳定支持 `--permission-mode`，每次探测多起子进程不划算。
- **B3** `projects._load` 去锁：文件极小、读极快，且写前防清空正需要锁。
- **C2** `_project_cwd` 改公开别名：纯改名无价值。
- **代码语义检索（向量索引找代码）**：做过（60aea3b）、评测后移除（2026-12-14）。灵犀 src/ 128 个文件、22 道「某行为在哪个函数」的题，DeepSeek flash：只给 grep / 读文件 / 找定义 / 代码地图 准确率 86%，再加 semantic_search 也是 86%，省 35% token、19% 轮数；纯向量 top5 只有 68%。准确率没提高，换来的是首建几分钟、每项目几十 MB 索引、改代码要增量更新、整个代码库要发给嵌入服务，模型越强 grep 越够用——和 Claude Code / Codex 不建向量索引同一取舍。知识库 RAG（`search_knowledge`，找文档）不受影响。

### 待办 backlog（真问题，按优先级排期）
`docs/glm_code_review_2026-06-19.md`（该文件本地可见、未入库）里的项已全部处理：默认模型找不到时退到能直接用的云模型（`models.fallback_model_index`）；`read_file` / `search_in_file` 按需读（`tools._read_window`）；token 估算按真实用量重新拟合并计入工具定义（`streaming._text_tokens` / `_tools_overhead_tokens`，见 `docs/architecture/core.md` 上下文长度一节）。流式错误分类和补丁写入失败回滚的边界分别见 `docs/architecture/core.md`（主循环边界与错误恢复）和 `docs/architecture/tools.md`（apply_patch）。
