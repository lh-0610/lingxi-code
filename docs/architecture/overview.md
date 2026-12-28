# 项目结构与模型

> 从 CLAUDE.md 拆出的架构说明；入口与文档地图见 [CLAUDE.md](../../CLAUDE.md)。

## 项目结构

```
main.py                  # 入口：开界面就起外壳（src/open_shell.py，自己随即退出）；`-p` 走命令行无界面运行（src/cli.py）
icon.ico
config.json              # API 密钥 / 路径配置（已 .gitignore）
config.example.json
lingxi.spec              # PyInstaller：只打后台（python -m src.shell_main 那个进程）；外壳由 installer/build_shell.py 套上
installer/               # 安装程序：build_shell.py（后台 + Electron 拼成 dist/灵犀Code，--check 核对里面没混进不该有的）、build.py（先拼再出安装程序）、lingxi.iss（Inno Setup，默认装到当前用户、不要管理员）+ 简体中文语言文件

src/                     # 主代码
  __init__.py
  paths.py               # 路径常量 + logger 配置（启动清理 30 天前 .log）
  config.py              # 解析 config.json，对外暴露常量（含 CUSTOM_MODELS / MCP_SERVERS）；reload() 热更新，用的时候读 config.X
  config_apply.py        # 设置热更新：按变了的常量重建模型列表 / 清客户端缓存 / 重启遥控轮询 / 重连 MCP / 重开 LSP
  limits.py              # 集中的魔法数字常量（会话上限/重试/截断/搜索分页/debug 预览长度）
  state.py               # 全局共享状态 + **会话级字段代理**：通过 ModuleType property 把 state.X 转发到「当前线程的当前会话」（见 session.py）
  session.py             # 会话级运行时状态容器（Session 对象）+ 注册表 + 线程路由（current_session / bind_thread / active）—— 多会话并发的地基
  models.py              # BUILTIN_MODEL_LIST + 自定义模型合并 → MODEL_LIST；_create_llm 工厂（带缓存）+ get_model_config_issues；model_supports_images 定哪个模型能直接收图（设置里选的图片识别模型 / 自定义模型勾了「支持图片输入」/ DeepSeek 官方端点的 flash 模型，2026-12-15 两个通道实测；其余走识图桥接）
  tool_images.py         # 工具结果带图：主模型能看图时截图 / 读图直接给原图（WithImages、发送副本里剥图、只取文字）；图另存一份给界面画缩略图（tool_images/）
  responses_reasoning.py # 补上 langchain 丢掉的 Responses 思考原文增量（reasoning_text.delta），让思考能原文回传
  agent.py               # facade（__getattr__ 代理 state）+ agent_loop 主循环 + resolve_bound_llm（按会话 model 分发/bind_tools 缓存）+ 启动拉起 MCP
  agent_result.py        # 一次运行的明确结局（主循环和调用方共用的枚举）
  headless.py            # 无界面跑 agent_loop 的公共部分（cli 和评测共用）
  open_shell.py          # 起外壳：`python main.py` 和 scripts/run_shell.py 走同一条；源码跑时界面自己的数据在 chat_memory/shell
  shell_main.py          # 外壳起的后台：整个应用在这个进程里，窗口是 shell/app.py；外壳没了就跟着退
  shell_pipe.py          # 和外壳说话的管道：标准输入收、标准输出发，一行一条 JSON，不开端口
  electron_app.py        # Electron 在哪；命令行 -p 用的那个不露面的 Electron（浏览器、出 PDF），用到才起
  cli.py                 # 命令行入口 `main.py -p`：参数、输出格式、退出码、Ctrl+C
  content_blocks.py      # 不同协议的内容块类型统一识别
  input_queue.py         # 运行中输入队列的状态与落盘形状（B09b）
  slash_commands.py      # 斜杠命令：内置的、「我的」和项目 .lingxi/commands 的
  hooks.py               # 钩子：到了时机自动跑脚本，项目钩子的信任与指纹
  secret_mask.py         # 工具结果里的密钥打码
  streaming.py           # 全流式：_prepare_stream_history / _handle_stream_chunk / _stream_with_tools + 重试退避 + _execute_tool + 历史管理（水位线式回收 → 单条截头尾 → LLM 压缩）
  permission_modes.py    # 五种权限模式（自动/手动/接受编辑/计划/跳过权限确认）各放行什么 + 模式名 + 脚本写文件识别；判定在 control/cards.py 的 confirm_command / confirm_edit 开头
  permission_rules.py    # 「允许并记住」的落盘规则
  static_checks.py       # 非 Python 的静态检查：编辑后 tree-sitter 语法提示（不拦闸门）+ check_code 跑 tsc / go vet / cargo check / Maven / Gradle / dotnet
  test_runners.py        # 认项目的测试工具（pytest / npm·pnpm·yarn / Maven / Gradle / go / cargo / dotnet）+ 认出 run_command 里跑的测试命令（退出码算测试结果）
  verification.py        # 编码任务**完成闸门** + 自动修复循环（标记 dirty/check/test 状态；check_repair_allowed 封顶修复轮次）
  tools.py               # 工具注册表：ALL_TOOLS / TOOL_DISPLAY_NAMES + build_all_tools/get_tool_map（含 MCP）；各领域实现在下面的 tools_*.py，这里原样转出其名字
  tools_read.py          # read_file / read_files（分页、按需读）/ list_directory / search_files / search_in_file
  tools_edit.py          # write_file / append_file / edit_file / apply_patch + 写盘共用路（_confirm_file_write 确认卡 → _read_pre_raw 快照 → _locked_write 锁内写盘留撤销）
  tools_fs.py            # delete_path / move_path / copy_path / make_directory
  file_transaction.py    # 多文件写入的预备与失败回滚
  tools_image.py         # read_image：看图，也看 PDF / Word / PPT / Excel 排成页的样子；主模型能看图就直接给，看不了就转文字
  tools_code.py          # run_code：模型写一小段 Python 连着调读 / 搜工具
  tools_explore.py       # explore：只读探索子代理
  tools_ask.py           # ask_user / propose_plan：要用户拍板时弹卡
  tools_exec.py          # run_command（前台 / 后台、环境变量清理、执行前后文件变化）+ 后台命令读输出 / 列表 / 停止
  tools_check.py         # run_tests / check_code + 改完文件后的自动检查 _auto_check_suffix；结果记成验证证据
  tools_nav.py           # find_definition / find_references（LSP → jedi → 退回 search_files）
  tools_plan.py          # update_plan / set_step_status / remember / forget / notify_user / get_project_instructions
  tools_agents.py        # spawn_agents / agent_status / message_agent / stop_agent（调度在 subagent.py）
  tools_common.py        # 工具共享底座（_project_cwd / _resolve_path / 子 Agent 沙箱 / 验证状态标记 / shell cwd）—— 不 import tools，避免循环
  background.py          # 后台命令唯一注册表（B10a）：冻结归属 / 结构化快照 / 有界停止 / 有界输出；工具与后续面板共用
  tools_git.py           # git 工具：git_diff/log/status/stage/unstage/commit（写操作弹确认、无 push）
  tools_web.py           # 网络只读：fetch_url（SSRF 防护 + 重定向逐跳校验 + 默认不走代理）/ web_search（Tavily）
  tools_browser.py       # 侧栏浏览器的 9 个工具（open/snapshot/find/read_text/click/type/console/close/screenshot）：确认闸门在工具内部 + ref 签发登记（核对 docId）+ 页面文字围 untrusted + 动作前后变化行 diff（文字树没变时报操作处附近的计算样式差异）+ 截图交识别模型 + 浏览器检查证据
  browser/               # 侧栏浏览器在 Python 这边（模型和人共用一个页面；用到才起；详见 subsystems.md「侧栏浏览器」节）。网页由 Electron 开，见 electron/browser*.ts
    page.py              # 此刻怎样：开着哪些标签、哪个是当前的、谁在动它、网页要用户答的归谁、哪些来源和证书放行过
    bridge.py            # 工具从这里叫它：现在用哪个浏览器（外壳里的，或命令行那个不露面的）
    security.py          # 纯逻辑：网址规则（只许 http/https）、来源授权与动作分级、有后果动作判定（提交/POST/回车）
    tree.py              # 纯逻辑：变化行 diff、untrusted 围栏（转义伪造的结束标签）、字符上限
    shell_engine.py      # ShellBridge：动作经管道交给 Electron 做，等回话、响应停止、网页要问用户时转给界面；shell_keys.py 按键名字 → 内核要的样子
  tools_codemap.py       # code_map（符号地图）/ find_tests / related_files
  llm_errors.py          # 模型请求错误分类（限流/上下文溢出/鉴权/瞬时）+ Retry-After 解析 + 重试策略
  run_records.py         # 运行身份（run_id/来源/终态）+ 统一 begin/finalize + inflight sidecar + 完成回执 + 待验证义务归一化 + 结果快照
  run_ledger.py          # 运行账本（纯逻辑）：按运行×模型累计用量/工具统计 + 只从 config 取单价算费用 + 严格校验 + JSONL 追加
  cache_fingerprints.py  # 前缀缓存指纹与比对（纯逻辑，只存哈希）：发送前找第一处不同 + 命中率骤降判定，离线回放可复用
  result_view.py         # 运行结果快照 → 给人看的结论（纯函数；标题/检查行/过期/保存提示/用量行/能否继续的判定都在这里）
  recovery.py            # 恢复检查与继续入口（B04）：主线程预检 / worker 里现场核对 / 补齐悬空调用 / 把结果未知的操作并入待验证义务 / 恢复说明
  workspace_anchor.py    # 现场锚点（B04）：涉及文件指纹 + HEAD/分支/根提交；恢复时比对，判断"还是不是那个现场、那个仓库"
  task_state.py          # 任务身份、来源追溯与边界控制（B05）：任务 ID / 白名单 / 固定限制校验 / 计划变动比对 / 新任务切换与撤销
  tools_rag.py           # search_knowledge（知识库语义检索，只读、Plan 放行、带 scope 分域参数）
  doc_formats.py         # read_file 读非纯文本文档的统一入口 read_document：Notebook、PDF（pypdf）、Excel（openpyxl，带行号列字母、公式给结果和公式）、Word / PPT（标准库解析 zip 里的 XML）
  tools_notebook.py      # notebook_edit：按单元格改 .ipynb（替换 / 插入 / 删除 / 换类型），写盘走 write_file 同一条路
  doc_writers.py         # 办公文档的生成与修改（纯函数：内容 → 字节、旧字节 + 改法 → 新字节）：Excel（openpyxl；修改前做一次不改内容的打开再保存，比对图片 / 文本框 / 迷你图等元素个数，会丢就拒绝）、Word（python-docx）、PPT（python-pptx）；render_text 把文件读成 read_file 那份文字（确认卡、git_diff 用）
  pdf_web.py             # PDF 排版：Markdown + 默认样式 + 可选 CSS → Electron 打印（不跑 JS、只放行本地文件）；@page 的纸张 / 页边距解析后交给打印参数；排不了就报错说原因，不留半份
  tools_office.py        # write_excel / edit_excel / write_document / edit_document：路径、确认卡（成品读成文字的新旧对比）、写盘走 _locked_write（new_bytes）同一条路、留撤销记录
  doc_convert.py         # 文档看一眼：Word / PPT / Excel → PDF（本机 Office → LibreOffice 兜底，带「是谁排的版」）、PDF → 页面图；按内容缓存 40 份、能停、120 秒放弃
  pdf_pages.py           # 把 PDF 的页画成图（pypdfium2）：给模型看文档、右侧预览、核对打印出来几页都用它；一把锁，一次只画一块
  pictures.py           # 图片：多大、缩放、裁剪、变成 data: 地址（Pillow）；网页那半和浏览器工具用，只认常见几种格式
  shell_print.py         # 外壳里排 PDF：交给 Electron 打印，等它回话（见 web-ui.md「外壳」）
  loop.py               # 界面线程：投递、定时器、信号、嵌套等待（test_loop.py）
  box.py                # 占着一块地方的东西：多大、在哪、露没露着；自己不画（test_box.py）
  shell/                # 窗口在 Python 这边的样子：app.py 的 ShellApp 把 ui/ 里的 mixin 拼起来，自己什么都不画。见 web-ui.md
  office_host.py         # 看不见的 Office 实例：一种程序一个线程，空闲 60 秒退；只结束自己启动的进程（进程号 + 创建时间 + 命令行），用户用上了就让给用户，异常退出后下次启动收尾
  doc_sanitize.py        # 打开前：临时副本里指向外面的引用改成指向不存在的地方、取外部内容的域换掉；表格里会联网 / 取外部数据的公式（external_source）认出来就不打开
  sheet_check.py         # 用真 Excel 核对表格：公式结果、出错的格、显示成 #### 的格（另存带格式文本再对回每一格），图表单独导出成图
  table_load.py / table_query.py   # query_table：把 Excel / CSV 读成能查的表（表头、类型、合计行）/ 内存 sqlite 里只读地查
  sheet_values.py        # 写表格时把公式算好、结果填进文件（写盘前）：Excel 只算不存，没装用 LibreOffice，都没有就说明还没有结果
  sheet_formulas.py      # 公式的平常写法 ↔ Excel 文件里的存法：新函数的前缀、LET / LAMBDA 的变量名、会铺开的公式标成动态数组
  xlsx_keep.py           # 改已有 Excel 时 openpyxl 保不住的：图表和扩展区放回去，会丢的先比出来拒绝
  sheet_shift.py / sheet_ops.py   # 插删行列时全工作簿的引用照 Excel 的规矩挪 / edit_excel 的排序、筛选、格式、合并、冻结、加图表
  session_export.py      # 会话导出成网页 / Markdown
  agent_defs.py          # 子 Agent 的定义文件（.lingxi/agents、.claude/agents、自带 agents/）
  skills.py              # 操作手册（SKILL.md）：清单进系统提示，正文用 load_skill 翻开；自带的在仓库根 skills/
  plugins.py             # 插件：一个文件夹打包命令、手册、子 Agent、钩子、MCP 服务，抄进 chat_memory/plugins 再用
  doctor.py              # /doctor：环境自检（可选的库、git、Office、语言服务器、MCP、插件、钩子……），只看不改
  tools_window.py / win_windows.py   # window_screenshot：看桌面窗口；自己起的程序直接看，别的每次都问
  notebook_run.py        # 从头跑笔记本、输出写回；不需要装 Jupyter
  tools_rename.py        # rename_symbol：按真实绑定改名，一张卡、写不成就还原
  video_frames.py        # read_image 看视频：抽几帧拼成一张标着时间的图（electron/frames.ts）
  tools_deps.py / dep_files.py   # check_dependencies：依赖有没有已知漏洞（OSV）/ 从各种锁文件里读装了哪些
  tools_schedule.py      # schedule_task：在对话里建、改、删定时任务，每次弹卡
  tools_http.py          # http_request：调接口，每个请求都问；本机地址可以记住
  tools_git_remote.py    # 换分支、推送、开 PR、看 PR 评论；每次都问、不强推
  docx_edit.py / docx_toc.py   # 改 Word：换字、段落、表格增删行、批注、页眉页脚，可以留痕（修订）/ 目录，页码问 Word
  number_text.py         # 一格数按它的数字格式显示成什么字（和 Excel 看到的一样）；人民币大写
  doc_template.py / tools_template.py   # fill_template：往 Word / PPT 模板里填字段、重复明细行 / 从表格一行出一份，一张卡问一次
  pdf_edit.py / tools_pdf.py   # edit_pdf：挑页、排顺序、旋转、合并、拆分；Word / 图片先转再拼
  sheet_widths.py        # 写表格时数字放不下（会显示成 ####）的列加宽：按数、数字格式、字体估，改已有表格时只管这次改动造成的
  doc_upgrade.py         # 老格式 .doc / .xls / .ppt → 新格式：Office 自带的隔离转换器（不联网、不跑宏）/ 看不见的 PowerPoint / LibreOffice；read_file、read_image、预览共用
  rag/                   # RAG 知识库引擎（详见 subsystems.md「RAG 知识库检索」节）
    chunk.py             # 切块：iter_markdown_chunks（按标题分层）/ iter_plain_chunks（PDF 页，不解析 Markdown）
    index.py             # 摄取 .md/.pdf → 切块 → embed → 建索引；顶层子目录名 → category 分域
    embed.py             # embedding API 调用（DashScope 兼容端点；响应严格校验防向量错位）
    store.py             # Chroma 向量库：hash 当 doc ID（增量复用 + 天然去重）+ staging 改名式事务提交
    retriever.py         # 检索：索引锚校验（fail-closed）+ 相似度阈值 + 分域配额轮转合并
    rerank.py            # 可选 cross-encoder 重排（gte-rerank-v2），失败回退向量顺序
  codeintel.py           # 代码智能（tree-sitter 符号提取 / 导入追踪；各语言通用，没语法库的退回正则）
  code_graph.py          # 文件之间的引用图（A 用到 B 定义的名字）+ PageRank，供代码地图 / related_files
  repo_map.py            # 开工前按任务挑出相关文件的代码地图
  lsp_client.py          # find_definition/find_references 的后端：LSP → jedi → 降级链
  agent_watch.py         # 派出去的子 Agent 各在干什么：给「后台」那一页看、单独停一个
  subagent.py            # 并行子 Agent（spawn_agents 实现：各自在隔离 worktree 跑、合并改动；HeadlessUI 内部协议）
  worktree.py            # git worktree 隔离区（创建/完成/清理；子 Agent 沙箱根）
  mcp_client.py          # MCP 客户端：常驻 asyncio loop 连外部 server，远程工具包成 StructuredTool 注入
  mcp_auth.py            # MCP 远程服务的登录（OAuth）：令牌存哪、只在用户要的时候开浏览器、本机回调
  tools_connect.py       # connect_mcp：在对话里看、加、删 MCP 服务，密钥由用户在弹出的框里填
  notify.py              # 统一通知入口（分级/节流/环形历史 → telegram_push）；notify_long 发完整分段
  telegram_push.py       # Telegram Bot API 推送（push/push_long 分段/push_confirm inline 按钮/answer_callback/edit_message_text）
  telegram_poll.py       # Telegram 遥控：后台长轮询 getUpdates → from.id 白名单 → 交给窗口 / 处理 inline 按钮回调
  auto_memory.py         # 聊完一轮，从用户的话里挑值得长期记的，等用户点头
  memory_store.py        # 长期记忆持久化（原子写 + RLock；remember/forget 存取，注入 system prompt）
  memory.py              # 会话历史 JSON 持久化（RLock 串行化所有读写）+ _build_ai_message + move_sessions_to_no_project（同步磁盘 + 内存锚点）
  file_history.py        # 文件改动的安全撤销底层（B11a）：写前逐文件备份 + 归属记录 + 预检/执行；edit/write/append 接入
  workspace_changes.py   # 命令 / MCP 运行期间项目里变了哪些文件
  projects.py            # 项目（工作区）管理：chat_memory/projects.json 读写（RLock + 原子写 + 损坏备份）
  roles.py               # 角色卡加载 + get_system_prompt（**只拼跨轮稳定的**：角色卡/项目上下文/项目规则/记忆）+ get_volatile_context（每轮都变的：Plan 提示/计划/台账，由 streaming 追到历史尾部）+ get_external_agent_context
  images.py              # 图片输入格式归一化（视觉/多模态，Anthropic/OpenAI/Gemini 协议差异）
  debug_log.py           # F12 调试：请求/响应 record 环形缓冲 + Signal
  crash_log.py           # 进程崩溃时把各线程堆栈写进 logs/crash_*.log
  claude_code.py         # 通过 subprocess 调本地 Claude Code CLI（五种权限模式映射到 claude 的 --permission-mode；--append-system-prompt-file + stdin 避 32K 命令行）
  single_instance.py     # 只开一个：临时目录锁文件定谁是那一个，命名管道传「把窗口拿出来」；和装着的旧版互相认得；名字按数据目录区分，源码版和安装版可同时开；重启前先 release()
  win_subprocess.py      # 没有控制台时（pythonw / 打包版）启动即给 subprocess.Popen 默认补 CREATE_NO_WINDOW：起 git、命令、测试等控制台程序不再闪黑框；有控制台（终端运行、-p）不装；调用方要新控制台 / DETACHED 的不动
  win_apart.py           # 起一个碰不到用户剪贴板的程序（单独的窗口站）：LibreOffice 用，它每转一份文档都会把剪贴板清空
  usage_stats.py         # 跨会话的用量和费用：把运行账本加起来（设置 → 用量）
  schedules.py / unattended.py   # 定时任务：有哪些、什么时候跑 / 没人看着时准做什么（开跑在 control/schedule_runs.py）
  goals.py               # /goal：检查命令没通过就接着修
  watches.py             # 「有事了就跑」看什么：项目有没有新提交、文件夹里有没有新文件
  command_reach.py       # 一条命令会不会动 Git、发出去、删东西、改系统：没人看着时跑命令前看一遍
  external_editor.py     # 用本机的编辑器打开文件、停在某一行（右键菜单）
  win_job.py             # 后台进程一没，它起的东西跟着一起没（Windows 作业对象）
  win_rights.py          # 模型跑的命令不带管理员权限（灵犀自己带着时）；归管理员组的仓库让 git 照样能用
  win_tree.py            # taskkill 来不及跑完时，自己照进程表把命令和它起的子进程一起收掉

  prefs.py               # 界面偏好持久化（面板宽度、上次的权限模式等）
  control/               # 对话的控制逻辑：能不能发、要不要排队、什么时候派发、结果归哪个会话；换会话 / 项目 / 工作区的先后顺序（sessions）、撤销和隔离（undo）；侧栏、顶栏、知识库卡片、任务面板、后台任务页、文件差异、文档预览、侧栏浏览器画什么（*_view），右侧面板怎么摆（panels），画在网页里的弹窗和菜单点的算不算数（popups），编辑固定限制怎么存（pinned_limits）。不 import src.ui（有测试守着）；怎么和界面分工见 core.md「控制逻辑」
    __init__.py          # ChatControl：把下面几块合成一个对象，一个窗口一个；状态都在这里初始化
    ui_port.py           # 控制逻辑要界面提供的能力（ControlUI / MessagesUI）和 worker 推给界面线程的事件表 EVENTS
    send.py              # 发送入口（按钮/回车/遥控）、知识库拦截、起 worker 跑 agent_loop、视觉桥接、一轮结束后的收尾、强制停止
    admission.py         # 待启动请求的准入（B09a 统一退出屏障）+ PendingRunRequest
    queue_dispatch.py    # 运行中输入队列的入队、派发与收尾（B09b）
    results.py           # 运行结果卡（B06）归谁、画不画；「继续任务」（B04）前的归属检查与项目重定位
    task_switch.py       # 撤销任务切换（等旧 worker 真正退出再撤）
    cards.py             # 等用户点的卡（确认命令 / 改文件、提问、方案、钩子信任）的规则：CardDesk
    card_view.py         # 卡上画什么，算成数据；能不能记住也在这里（remember_target）
    card_forms.py        # 用户在卡上填到哪了：意见、选了哪几项、第几题
    remote_confirm.py    # 手机（Telegram）确认的登记、推送和决出，和电脑先点先到
    message_text.py      # 消息区里的文字怎么拆、怎么说：去掉表情、等待和恢复说明、引用、链接提示；tool_view.py 一次工具调用叫什么、成没成；queue_view.py 排队面板画什么
    popups.py            # 画在网页里的弹窗和菜单：开着哪几个、点的算不算数（见 web-ui.md）
    settings_form.py     # 设置窗口有哪些页哪些项、怎么读、怎么核对、怎么存进 config.json；settings_view.py 画什么、收什么；
                         #   settings_lists.py 权限规则 / 命令 / 钩子 / 自定义模型四张列表；edit_forms.py 三个编辑框；form_view.py 字段怎么发、交上来的怎么查
    presence.py          # 外壳的窗口露没露着、在不在最前；藏着时网页发来的算不算
    debug_view.py        # 「调试」标签写什么
    layout.py            # 窗口里哪块在哪：窗口多大、各块开着没有 → 几个数，网页照着摆
    leaving.py           # 真正退出、重启之前问不问、问什么
    notices.py           # 桌面通知说什么、什么时候说
    replay.py            # 重画历史：哪些消息不画、工具卡配哪条结果、计划推演，正在生成的那一轮怎么接上
    push.py              # worker 线程推界面的入口：后台会话 / 正在重画时只记不推
    input_text.py        # 用户输入 → 发给模型的内容：图片块、追加的 @ 引用 / 图片路径提示，以及剥掉它们
    usage_text.py        # 底栏 Token 用量的文字
    context_view.py      # /context：这次对话的上下文被什么占着（估算）

  ui/                    # 窗口的各部分在 Python 这边的一半：画都在网页里，这里管「点了做什么、发什么过去」
    window_parts.py      # WindowPartsMixin：构造时的状态、接信号、听网页说什么、Esc 先收什么、开后台 / 调试标签
    window_theme.py      # WindowThemeMixin：取主题色 _t、切深浅；theme.py 是配色本身（mv_* 界面、mv_gate_* 「需要你处理」的琥珀色、dlg_* 弹窗、sb_* / kb_* 侧栏）
    control_host.py      # 窗口和 control/ 之间的转接：WindowUI / WindowMessages 实现 ui_port，control_of(窗口) 取控制对象
    signal_bridge.py     # SignalBridge：worker 线程 → 界面线程；worker_bridge.py 是往界面推东西的入口（规则在 control/push.py）
    send.py / run_admission.py / queue_dispatch.py / run_results.py / card_host.py / history_replay.py
                         #   发送、准入（B09a）、排队（B09b）、结果卡和继续任务（B06 / B04）、等用户点的卡、重画历史在窗口上的入口，每个方法转给 control/ 里的同名实现
    timeline.py          # TimelineMixin：用户气泡的编辑 / 回退 / 分叉（后端在 memory.truncate_history / rewind_session / fork_session；回退可选连文件一起恢复：file_history.plan_rewind / rewind_files）
    header.py / sidebar.py / rag_sidebar.py / side_panels.py / input_area.py / empty_state.py
                         #   顶栏、侧栏、知识库、右侧两块面板、输入区、欢迎页：按钮各做什么
    model_menu.py        # 底栏的模型按钮（模型 + 思考强度）和权限模式按钮
    mention.py / slash_input.py / quote_input.py / image_input.py
                         #   输入框里的 @文件名、斜杠命令、引用卡、图片和文件
    file_panel.py        # 文件面板（也是浏览器 / 后台 / 调试标签的停靠栏）：点改动的文件 / 正文里的文件路径开标签页，同一个文件不重复开
    config_watch.py      # 监视 config.json、设置保存后刷新界面并提示（热更新的界面一半）
    markdown_render.py   # Markdown 预处理（围栏、列表、文件路径变链接——只认真实存在的文件、网址）+ 回复渲染的窗口方法；web_markdown.py 出语义化 HTML、代码着色、流式时切出已写定的部分
    syntax_highlight.py  # 文件面板的语法高亮：tree-sitter 划出每行的「哪一段是哪一类」，只回字符范围；认不出语言 / 没语法库 / 太大就返回空（照原样显示）
    web_protocol.py      # 网页和 Python 之间消息的唯一定义，web/src/protocol.gen.ts 由它生成
    web_message_view.py  # 消息区，和整张界面页的底座（发操作、收点击）；web_thumbs.py 工具截图的缩略图和大图
    web_composer.py / web_cards.py / web_sidebar.py / web_header.py / web_task.py
                         #   输入区和排队面板、等用户点的卡、侧栏、顶栏、任务面板：发给网页、把点击按编号转回来
    web_panels.py        # 右侧面板摆在哪、文件面板的外框；web_bodies.py 文件差异、web_docs.py 文档预览（doc_jobs.py 转页面、pdf_tiles.py 按需画块）、web_background.py 后台任务、web_debug.py 调试
    web_popups.py        # 弹窗和菜单：弹出来、用嵌套事件循环等结果（dialogs.py / context_menus.py 是它的入口，规则在 control/popups.py）；web_settings.py 设置窗口和三个编辑框；edit_limits.py 编辑固定限制
    shell_view.py        # 界面页走管道的那一头：每加载一次换一个编号，旧页面的点击不收
    shell_browser.py     # 文件面板的网页标签开关、网页露在哪；shell_site.py 一个网页标签的界面：工具条、空白页、打不开的页、网站弹的框、下载、登录、「灵犀正在操作」
    shell_files.py       # 选文件 / 选文件夹 / 另存为、用系统的程序打开：由 Electron 主进程做；shell_clipboard.py 剪贴板；desktop.py 是这些的入口
    desktop_notify.py    # 窗口不在最前时的桌面通知（说什么在 control/notices.py，弹在 electron/outside.ts）
    web/                 # 网页界面的构建产物（源码在仓库根的 web/，由 scripts/web_build.py 构建；加文件要同步写进 lingxi.spec）
    fonts.py / glyphs.py / helpers.py / prefs.py / _base.py   # 字体、图标和栏宽、小工具、界面偏好的旧入口、BASE_DIR / CONFIG_PATH（chat_memory 下的路径走 paths 的函数、调用时取）

electron/                # 外壳（Electron 主进程，TypeScript）：开窗口、起后台、传话；规则都在 Python。真跑的是编译出来的 dist/（scripts/web_build.py，一起提交）
  main.ts                #   窗口、界面页、管道、关窗和退出；where.ts 东西都在哪；backend.ts 后台子进程；page.ts 界面页和它的协议（lx://app/，别的请求一律不放）；preload.ts 界面页唯一的口子
  outside.ts             #   托盘、气泡、任务栏闪、系统确认框；place.ts 窗口上次摆在哪
  browser.ts             #   侧栏浏览器：标签和操作；browser_tab.ts 一个标签、browser_rules.ts 网站不许做什么、browser_input.ts 真鼠标键盘、browser_shot.ts 截图、browser_halo.ts 「灵犀正在操作」的柔光、browser_preload.ts 网站页面里隔离的那层
  print.ts               #   排 PDF；headless.ts 命令行 -p 用的不露面版本；drive.ts 自动检查用的遥控（平时不装）
  tree.ts                #   注入到隔离世界的可访问性文字树：snapshot/find/click/type/readText/console/state/info + 动作前后的样式核对 watchPrepare/watchBaseline/watchReport，每文档一个 docId
web/                     # 网页界面的 React + TypeScript 源码（见 web-ui.md）
scripts/                 # pytest 测试套件 + conftest fixtures
  get_electron.py        #   下载 Electron（官方发布包，核对 SHA-256）到 ~/.lingxi/electron；run_shell.py 用假模型和临时数据试开外壳
  web_build.py           #   构建网页界面、编译外壳；gen_web_protocol.py 由 web_protocol.py 生成 TS 类型
  fake_shell.py          #   测试底座：真的 ShellApp、假的管道；live_page.py 真的界面页（不露面的 Electron）+ 测试进程里的窗口
  conftest.py            #   **测试默认隔离在这里、且在任何 src 导入之前**：LINGXI_DATA_DIR 把整个数据根搬进临时目录
                         #   （chat_memory 下的一切，漏开 isolated_memory 的用例也写不到用户数据），LINGXI_LOG_DIR 指向临时目录
                         #   （paths.py 一导入就接日志、清理旧日志），LINGXI_CONFIG_PATH 指向不存在的临时路径（全走代码默认值），
                         #   init_mcp 换成空函数（agent.py 一导入就开线程按真实 config 拉起 MCP 服务）；守这条线的是 test_test_isolation.py
  measure_save_cost.py   #   非 pytest：量典型/长会话的保存耗时与字节数（要不要上增量日志得先有数)
  evals/                 # **agent 行为评测集**（真调 API、不进 pytest；详见 evals/README.md）
    runner.py            #   fixture 全新副本 + HeadlessUI 驱动 + 8 类判定（含 tool_called）+ 多次取通过率
    cases/*.json         #   任务 + 判定 + 预算；含防作弊（file_unchanged）与负面用例
    fixtures/            #   给 agent 修的素材（broken-calc 必须是坏的；已从 pytest 收集排除）

roles/                   # 角色卡 .md（启动自动恢复上次激活）；安装版在 %APPDATA%\灵犀\roles
  example.md             # 角色卡模板

icons/                   # SVG 图标（Lucide 风格）
  upload_lucide.svg / settings_lucide.svg / arrow_up.svg / pause.svg / ...

chat_memory/             # 会话 JSON + index.json + projects.json + role_config.json + ui_prefs.json + theme_config.json
logs/                    # 按日期分文件的日志
docs/                    # 项目文档（含 TODO.md）
build/, dist/            # PyInstaller 产物（已 .gitignore）
```

## 支持模型

| 模型名称 | 类型 | 模型 ID | 视觉 |
|----------|------|---------|------|
| MiMo V2.5 Pro / V2.5 / V2 Pro | mimo | mimo-v2.5-pro / 2.5 / 2-pro | 否 |
| MiMo V2 Omni（多模态） | mimo | mimo-v2-omni | 是 |
| Claude Code | claude-code | 本地 `claude` CLI | 否 |
| Qwen3.5 本地 | ollama | qwen3.5:latest | 否（载入多大的上下文看 `ollama_num_ctx`，默认 65536；不说它按 4096 载入，提示会被截掉） |
| Qwen-Plus / Max / Turbo / Qwen3.5-Plus | cloud | qwen-* | 否 |
| Claude Sonnet 4 / Haiku 3.5 | anthropic | claude-sonnet-4-20250514 / claude-3-5-haiku-20241022 | 是 |
| DeepSeek V4 Flash / Pro | deepseek | deepseek-v4-flash / pro | 否 |
| 用户自定义模型 | custom | config.json `custom_models`（OpenAI / Anthropic / Responses 协议自填） | 看配置 |

> **自定义模型**：`config.json` 的 `custom_models`（list），每项 `{name, model_id, api_key, base_url, protocol, supports_vision, supports_thinking}`。设置弹窗里可视化增删改。`models.py:_build_model_list()` 把它们以 `⚙` 前缀合进 `MODEL_LIST`，`_create_llm` 按 `protocol` 分发，支持 `openai` / `anthropic` / `responses` 三种兼容接口——**多数兼容端点的模型零代码改动就能加**，只有协议不兼容或需特殊 `extra_body` 的才要动 `models.py`。
