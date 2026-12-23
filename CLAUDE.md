# 灵犀 Code (lingxi-code)

基于 LangChain + PySide6 的 **Windows 原生 AI 编码助手**（桌面应用）。
Agent 工具调用 · 写盘确认闸门 · 改完自检的验证闭环 · RAG 知识库 · MCP · worktree 隔离的并行子 Agent；任意模型可切。

> 专注代码助手；桌面宠物等娱乐属性已移除，以后另开独立应用。
> 角色卡放 `roles/*.md` 加载（仓库附 `example.md` 模板）。

## 文档地图

本文件只放每次都要知道的：怎么跑、开发约定、已知取舍。架构细节按主题拆在 `docs/architecture/`，**这些文件不会自动加载——改哪块先读哪篇**。

| 文档 | 内容 | 改这些之前先读 |
|---|---|---|
| [overview.md](docs/architecture/overview.md) | 目录与模块一览；支持的模型、自定义模型 | 找文件在哪、加模型 |
| [core.md](docs/architecture/core.md) | 对话核心、控制逻辑和界面的分工、项目（工作区）、`agent` facade、多会话并发、Prompt 缓存分层与前缀断裂检测、设置热更新、主循环边界与错误恢复、命令行无界面运行（`-p`：审批、输出、退出码、Ctrl+C） | `agent.py` `streaming.py` `session.py` `state.py` `roles.py` `cache_fingerprints.py` `llm_errors.py` `projects.py` `config.py` `config_apply.py` `ui/config_watch.py` `cli.py` `headless.py` `control/` `ui/control_host.py` |
| [runs-and-recovery.md](docs/architecture/runs-and-recovery.md) | 运行记录与中断恢复（B03）、运行账本（用量/费用/工具统计）、工具边界 inflight sidecar、运行结果卡（B06）、恢复检查与继续任务（B04） | `run_records.py` `run_ledger.py` `result_view.py` `ui/result_card.py` `control/results.py` `recovery.py` `workspace_anchor.py` |
| [tasks-and-input-queue.md](docs/architecture/tasks-and-input-queue.md) | 任务身份与要求/计划分离（B05）、统一退出屏障（B09a）、运行中输入队列（B09b） | `task_state.py` `ui/task_panel.py` `input_queue.py` `ui/queue_panel.py` `control/send.py` `control/admission.py` `control/queue_dispatch.py` `control/task_switch.py` |
| [background.md](docs/architecture/background.md) | 后台进程管理（B10a）、后台任务面板（B10b，右侧停靠栏的「后台」标签） | `background.py` `ui/background_panel.py` |
| [undo-and-verification.md](docs/architecture/undo-and-verification.md) | 文件改动的安全撤销（B11a）、验证闭环与自动修复 | `file_history.py` `file_transaction.py` `verification.py`，以及写盘工具 |
| [tools.md](docs/architecture/tools.md) | 工具列表、文档看一眼（转页面图、核对表格）、老格式、公式结果写进文件、列宽、计划稳定性、改后自我校验 | `tools*.py`：新增或修改工具；`doc_convert.py` `office_host.py` `doc_sanitize.py` `sheet_check.py` `sheet_values.py` `sheet_formulas.py` `sheet_widths.py` `doc_upgrade.py` `ui/doc_preview.py` |
| [subsystems.md](docs/architecture/subsystems.md) | 子 Agent 与 worktree、代码导航、持久化、会话历史、角色卡、托盘、桌面通知、斜杠命令、钩子（Claude Code / Codex 同名事件、PreToolUse 决策、信任卡）、MCP、RAG、长期记忆、侧栏浏览器、主题弹窗、右键菜单、自绘标题栏、持久化文件清单 | `subagent.py` `worktree.py` `lsp_client.py` `codeintel.py` `memory*.py` `mcp_client.py` `rag/` `floating.py` `ui/desktop_notify.py` `slash_commands.py` `ui/slash_menu.py` `hooks.py` `ui/hook_trust_card.py` `ui/hook_dialog.py` `control/cards.py` `control/card_view.py` `control/card_forms.py` `control/remote_confirm.py` `ui/card_host.py` `ui/confirm_bars.py` `ui/ask_card.py` `ui/plan_card.py`（确认卡） `browser/` `tools_browser.py` `ui/browser_panel.py` `ui/dialogs.py` `ui/context_menus.py` `ui/titlebar.py` |
| [web-ui.md](docs/architecture/web-ui.md) | 网页界面（React + TS）：工程和构建、消息协议、Python 和网页的分工、输入区、等用户点的卡、不可信内容 | `web/` `ui/web_protocol.py` `ui/web_message_view.py` `ui/web_composer.py` `ui/web_cards.py` `ui/web_markdown.py` `scripts/web_build.py` `scripts/gen_web_protocol.py` |

`docs/architecture/` 跟代码一起改、一起提交；`docs/` 下其余资料（规格、方案、评审记录）只在本地，不进仓库。

## 运行

```bash
# 一次装齐、版本与 CI 一致（requirements.lock 由 scripts/lock_deps.py 生成，改依赖后重新生成）
pip install -r requirements-dev.txt -c requirements.lock

# 主依赖（完整清单见 requirements.txt）
pip install langchain langchain-ollama langchain-openai langchain-anthropic langchain-google-genai PySide6 markdown requests pillow numpy chromadb

# 知识库 PDF 摄取（可选；没装则只收 .md，目录里有 .pdf 会在重建索引时明确报错）
pip install pypdf

# 办公文档（可选）：read_file 读 Excel、write_excel / edit_excel 生成和修改 Excel 用 openpyxl；
# write_document / edit_document 生成和修改 Word / PPT 用 python-docx / python-pptx（PDF 用 Qt，不用装）。
# 没装时对应工具报错说明；read_file 读 Word / PPT 用标准库，不需要装；老格式（.doc / .xls / .ppt）要装了 Office 或 LibreOffice
pip install openpyxl python-docx python-pptx

# read_image 和右侧预览看 Word / PPT / Excel 的成品、写表格时算公式结果（可选，Windows）：用本机 Office。
# 没装 pywin32 或没装 Office 时退回 LibreOffice（装了的话，表格不核对），都没有就说明看不了、公式没算
pip install pywin32

# MCP 客户端（可选；没装则 MCP 功能静默跳过）
pip install mcp

# 侧栏浏览器放 H.264 / AAC 视频（可选；自带 ffmpeg，把网页里直接给文件的 mp4 转成 WebM 再放，见 browser/media.py）
pip install imageio-ffmpeg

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
python main.py --web-chat   # 消息区和输入区用网页版（React + TS，见 web-ui.md），默认是 Qt 版

# 改了 web/ 里的界面源码才需要（要装 Node）：构建产物和源码一起提交
python scripts/web_build.py
cd web && npm test

# 无界面跑一个任务就退出（不开窗口；需要确认的操作默认拒绝，--mode 放宽；细节见 core.md「命令行无界面运行」）
python main.py -p "修好 test_calc.py 里失败的用例" --project D:\some\repo --mode accept_edits --output json
#   --mode plan|manual|accept_edits|auto|bypass（默认 manual）  --output text|json|stream-json（默认 text）
#   --model 名字片段  --save（存进会话列表，默认不存）  --max-rounds N  --verbose
#   退出码：0 完成 · 1 失败 · 2 参数/配置不对 · 3 改了没验证 · 4 到轮数上限 · 130 Ctrl+C
#   打包版 exe 是窗口程序（没有控制台），命令行模式只在源码运行时用

# 测试：全量并行跑约 3.5 分钟（串行约 20 分钟）；改代码时先只跑相关的测试文件
# --capture=sys 不能省：pytest 默认按文件描述符捕获输出，conftest 导入 PySide6 后
# xdist 的工作进程会起不来（connection already closed）
python -m pytest scripts -n 8 --dist loadfile --capture=sys
# 真 Office 用例（起停真的 Word / Excel / PPT，约 1.5 分钟）并行时自动跳过，改了 doc_convert / office_host /
# doc_sanitize / sheet_check / sheet_values / sheet_formulas / sheet_widths / doc_upgrade 之后要单独跑；没装 Office 也会跳过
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
- **写入 state**：必须 `state.X = ...`（不是 `agent.X = ...`）
- **读配置在用的时候读**：`from . import config` 后 `config.X`（或函数里 `from .config import X`），别在模块顶层 `from .config import X`——设置是热更新的（`config.reload()` 就地重算），顶层抄走的值永远是启动时的。启动时就定下来的东西（客户端、线程、子进程）要跟着变的，在 `config_apply.apply` 里加一段。测试改配置 patch `config` 模块
- **新增工具**：在对应领域的 `src/tools_*.py` 里用 `@tool(parse_docstring=True)` 定义（`tools.py` 只做注册表，不再往里写实现），在 `tools.py` 导入并加进 `ALL_TOOLS`（`get_tool_map()` 自动从中构建 name→tool 映射）；如果是文件类工具记得用 `_resolve_path()` 解析相对路径。**说明按 `docs/architecture/tools.md`「工具说明怎么写」来**：第一句做什么，需要时一句什么时候用 / 用哪个替代，参数写进 `Args:`（会进参数结构）；实现机制、设计理由不写进说明。`SYSTEM_PROMPT` 不再逐个列工具，只有新工具改变了跨工具的选择（「找 X 用它，别用 Y」）时才在「怎么选工具」里加一句
- **新增模型**：编辑 `src/models.py` 的 `MODEL_LIST` 元组列表，并在 `_create_llm()` 加 dispatch 分支
- **新增 UI 子模块**：`src/ui/` 下放，注意从 `..` 引父包（`from .. import agent`），从 `.` 引同级（`from .theme import ...`）；`__init__.py` 只对外暴露 `ChatUI` / `SettingsDialog`

### Qt 相关
- **弹窗一律用 `src/ui/dialogs.py`**（主题卡片 + 遮罩，API 对齐 QMessageBox / QInputDialog），`src/ui/` 里不许再出现 QMessageBox / QInputDialog（有测试守着）；删除、跳过权限确认这类危险操作用 `confirm_danger`（默认聚焦取消、Enter 等于取消）。表单类对话框继承 `dialogs.CardDialog`（内容样式设到 `self.body`），不要再写自带窗框的 `QDialog`。QFileDialog 保留原生。文本控件的右键菜单由 `context_menus` 的全局过滤器统一换成中文主题菜单；自己做右键菜单用 `context_menus.make_menu` / `add_item`
- 高 DPI：`QT_ENABLE_HIGHDPI_SCALING=1` + `setHighDpiScaleFactorRoundingPolicy(PassThrough)`
- 任务栏图标：`SetCurrentProcessExplicitAppUserModelID("lingxi.ai.desktop")`
- 自绘标题栏（`ui/titlebar.py`）：主窗口是无边框 + 原生窗框样式，`nativeEvent` 接管命中测试；顶部 56px 内的空白处都能拖窗口，往顶栏加控件时用按钮 / 输入框这类会被认成「可点」的控件，纯 QLabel 会被当成拖动区。窗口按钮是顶栏这一行的最后一项，顶栏横跨对话区和右侧面板；main.py 在 Windows 上设 `QT_WIDGETS_RHI=1`（嵌入浏览器时主窗口不重建句柄，不闪、窗框样式不丢）
- QTextBrowser **不支持 `<style>`**，Markdown HTML 必须 inline 样式
- QTextBrowser 对 `<div margin>` / `<p padding>` 支持差；要给消息按钮留垂直空白用**表格 spacer**（`<table><tr><td style="height:14px">`），HTML 邮件时代的老套路最稳
- Enter 发送、Shift+Enter 换行 通过 `eventFilter` 在 `self.entry` 上拦截
- **垃圾回收只在主线程做**（`src/ui/main_thread_gc.py`，main.py 建好 QApplication 就装）：自动回收关掉，主线程定时器每 0.5 秒按阈值回收新生代、每 2 分钟完整回收一次。别在后台线程调 `gc.collect()`、别重新 `gc.enable()`——回收在哪个线程跑，循环里攥着的 Qt 对象就在哪个线程被销毁，主线程正拿它画界面就是访问违例、整个进程退出（2026-11-30 复测实测，崩溃日志里后台线程正在 Garbage-collecting）
- **看布局里有什么用 `ui/layouts.py` 的 `layout_widgets` / `sub_layouts`，别用 `QLayout.itemAt()`**（有测试守着）：它会在 PySide 里留下「这个地址是布局项」的记录，控件删掉后 Qt 收回内存、记录还在，之后新建的控件碰巧分到同一块内存就访问违例、整个进程退出，崩的地方看着和布局无关（2026-11-26 / 12-15 / 12-18 三次闪退的原因）
- **子进程不用自己加 `CREATE_NO_WINDOW`**：main.py 在没有控制台时（pythonw / 打包版）启动就装了 `win_subprocess`，所有 Popen 默认不建窗口；只有真要给子进程开一个可见控制台时才显式传 `CREATE_NEW_CONSOLE`
- **跨线程 QObject 调用必须用 Signal**：worker 直接动 `QTimer.start/stop` / `widget.update()` 会让 timer 失去 thread affinity 永久失活。范式参考 `SignalBridge.confirm_request`
- **`QTimer.singleShot` 针对窗口方法的调用必须传 receiver 上下文**：`QTimer.singleShot(ms, self, method)`——窗口销毁时 Qt 自动取消回调；不传 context 的话（`singleShot(ms, method)`），窗口销毁后未到期的回调仍会触发并打向已删除的控件树（复实测：加载会话安排最长 700ms 的滚动回调，销毁窗口后抛 `MessageView already deleted`，进程退出阶段表现为 access violation）。测试侧对应约定见 `scripts/test_sidebar_load_more.py` 的 `_destroy_ui_cleanly`：先在窗口存活时放完挂着的零秒回调，再 deleteLater + DeferredDelete 真正销毁
- `QPixmap.setDevicePixelRatio(dpr)` 后拿物理像素尺寸要用 `deviceIndependentSize()` 否则在高 DPI 上偏移
- 加载 `.ico` 当 widget icon 时**别直接 `QPixmap(path).scaled()`**——会从 .ico 多分辨率位图里随便挑一张可能拿到 16×16 那张。要用 `QIcon(path).pixmap(QSize(256,256)).scaled(...)`，QIcon 会挑最接近目标尺寸的内嵌位图

### 配置
- `config.json` 含 API 密钥，**已 `.gitignore`，禁止提交**
- MiMo 模型走 Anthropic 兼容接口（`ChatAnthropic` + 自定义 `base_url`）
- DeepSeek 所有模型（含 `deepseek-flash`）服务端默认开思考，要显式 `extra_body={"thinking": {"type": "disabled"}}` 才能关。Chat Completions 通道（`deepseek` 类型，以及 base_url 指向 api.deepseek.com 的自定义 OpenAI 协议模型）一律关：它没有思考档位、思考内容也回传不了，不关就每轮白花思考 token（`models._deepseek_no_thinking`）；要思考走 responses 通道
- PyInstaller 打包配置见 `lingxi.spec`（产物 exe 名为中文「灵犀Code」）；`python installer/build.py` 打包并用 Inno Setup 出安装程序（`installer/lingxi.iss`，AppId 不能改）

## 已知限制与有意取舍（避免 code review 反复重提）

> 这类「单一真相」记录放在入口文件里，保证每次都会被读到（AGENTS.md 指向本文件）。

### 已接受的残留（评估后暂不修）
- **`fetch_url` 对 DNS 重绑定的 GET 副作用是 blind SSRF**（`tools_web.py`）：peer IP 校验在 `requests.get()` 返回后才做，GET 请求已发出，只能挡读响应、挡不住内网 GET 的副作用。已缓解：`_ssrf_reject` 发请求前拦掉所有**静态**内网目标 + 默认直连（`fetch_url_allow_proxy=false`），残留仅「公网域名重绑定到内网 + 该端点对 GET 有副作用」，对单机本地工具很边缘。真要堵需发请求前**钉住已验证 IP**（HTTPS 要自定义 TLS adapter 保 SNI/证书，安全关键、需真实端点测试），故单独立项再做。
- **Claude Code（`claude -p`）不支持图片输入**（`claude_code.py`）：print 模式无受支持的图片传入方式，只能传文本；已在 UI 明确提示而非静默丢弃。

### 有意跳过（ROI 低 / 非问题）
- **C1** claude CLI 版本探测回退：现行 CLI 早稳定支持 `--permission-mode`，每次探测多起子进程不划算。
- **B3** `projects._load` 去锁：文件极小、读极快，且写前防清空正需要锁。
- **C2** `_project_cwd` 改公开别名：纯改名无价值。
- **代码语义检索（向量索引找代码）**：做过（60aea3b）、评测后移除（2026-12-14）。灵犀 src/ 128 个文件、22 道「某行为在哪个函数」的题，DeepSeek flash：只给 grep / 读文件 / 找定义 / 代码地图 准确率 86%，再加 semantic_search 也是 86%，省 35% token、19% 轮数；纯向量 top5 只有 68%。准确率没提高，换来的是首建几分钟、每项目几十 MB 索引、改代码要增量更新、整个代码库要发给嵌入服务，模型越强 grep 越够用——和 Claude Code / Codex 不建向量索引同一取舍。知识库 RAG（`search_knowledge`，找文档）不受影响。

### 待办 backlog（真问题，按优先级排期）
`docs/glm_code_review_2026-06-19.md`（该文件本地可见、未入库）里的项已全部处理：默认模型找不到时退到能直接用的云模型（`models.fallback_model_index`）；`read_file` / `search_in_file` 按需读（`tools._read_window`）；token 估算按真实用量重新拟合并计入工具定义（`streaming._text_tokens` / `_tools_overhead_tokens`，见 `docs/architecture/core.md` 上下文长度一节）。流式错误分类和补丁写入失败回滚的边界分别见 `docs/architecture/core.md`（主循环边界与错误恢复）和 `docs/architecture/tools.md`（apply_patch）。
