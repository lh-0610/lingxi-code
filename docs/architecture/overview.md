# 项目结构与模型

> 从 CLAUDE.md 拆出的架构说明；入口与文档地图见 [CLAUDE.md](../../CLAUDE.md)。

## 项目结构

```
main.py                  # 入口：高 DPI 配置 + 启动 Qt + 单实例检查（在加载界面之前）+ 创建 ChatUI + 系统托盘
icon.ico
config.json              # API 密钥 / 路径配置（已 .gitignore）
config.example.json
lingxi.spec              # PyInstaller 打包配置（产物 exe 名：灵犀Code）
installer/               # 安装程序：lingxi.iss（Inno Setup，默认装到当前用户、不要管理员）+ build.py（打包 + 出安装程序）+ 简体中文语言文件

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
  browser/               # 侧栏浏览器（模型和人共用一个页面；懒加载，顶层不 import WebEngine；详见 subsystems.md「侧栏浏览器」节）
    page.py              # 常驻 off-the-record profile（NoCache）+ 注入 tree.js + ConsolePage（控制台按加载序号 nav 记、弹框/下载/非 http(s) 一律拦）+ 多标签（Browser.tabs / 当前标签、新窗口请求按发起方开标签或拦下，close_tab）+ get_browser/close_browser + HTTP 缓存闸门（load_url：清缓存和导航绝不重叠）
    bridge.py            # worker ↔ 主线程的非阻塞桥（Signal 投递 + Event 分片等待、响应停止）；open 前清渲染进程内存缓存；ref 编号种子跨文档单调递增
    security.py          # 纯逻辑：网址规则（只许 http/https）、来源授权与动作分级、有后果动作判定（提交/POST/回车）
    tree.py              # 纯逻辑：变化行 diff、untrusted 围栏（转义伪造的结束标签）、字符上限
    media.py             # H.264 / AAC 视频转成 WebM 再交给页面
    shell_engine.py      # 外壳里替 bridge + page 站着的那一套：动作经管道交给 Electron 做；shell_keys.py 按键名字 → 内核要的样子
    tree.js              # 注入到隔离世界的可访问性文字树：snapshot/find/click/type/readText/console/state/info + 动作前后的样式核对 watchPrepare/watchBaseline/watchReport，每文档一个 docId
  tools_codemap.py       # code_map（符号地图）/ find_tests / related_files
  llm_errors.py          # 模型请求错误分类（限流/上下文溢出/鉴权/瞬时）+ Retry-After 解析 + 重试策略
  run_records.py         # 运行身份（run_id/来源/终态）+ 统一 begin/finalize + inflight sidecar + 完成回执 + 待验证义务归一化 + 结果快照
  run_ledger.py          # 运行账本（纯逻辑、不依赖 Qt）：按运行×模型累计用量/工具统计 + 只从 config 取单价算费用 + 严格校验 + JSONL 追加
  cache_fingerprints.py  # 前缀缓存指纹与比对（纯逻辑、不依赖 Qt，只存哈希）：发送前找第一处不同 + 命中率骤降判定，离线回放可复用
  result_view.py         # 运行结果快照 → 给人看的结论（纯函数、不依赖 Qt；标题/检查行/过期/保存提示/用量行/能否继续的判定都在这里）
  recovery.py            # 恢复检查与继续入口（B04）：主线程预检 / worker 里现场核对 / 补齐悬空调用 / 把结果未知的操作并入待验证义务 / 恢复说明
  workspace_anchor.py    # 现场锚点（B04）：涉及文件指纹 + HEAD/分支/根提交；恢复时比对，判断"还是不是那个现场、那个仓库"
  task_state.py          # 任务身份、来源追溯与边界控制（B05）：任务 ID / 白名单 / 固定限制校验 / 计划变动比对 / 新任务切换与撤销
  tools_rag.py           # search_knowledge（知识库语义检索，只读、Plan 放行、带 scope 分域参数）
  doc_formats.py         # read_file 读非纯文本文档的统一入口 read_document：Notebook、PDF（pypdf）、Excel（openpyxl，带行号列字母、公式给结果和公式）、Word / PPT（标准库解析 zip 里的 XML）
  tools_notebook.py      # notebook_edit：按单元格改 .ipynb（替换 / 插入 / 删除 / 换类型），写盘走 write_file 同一条路
  doc_writers.py         # 办公文档的生成与修改（纯函数：内容 → 字节、旧字节 + 改法 → 新字节）：Excel（openpyxl；修改前做一次不改内容的打开再保存，比对图片 / 文本框 / 迷你图等元素个数，会丢就拒绝）、Word（python-docx）、PPT（python-pptx）、PDF 简易排版（Qt QTextDocument + QPdfWriter，浏览器排版用不了时的退路）；render_text 把文件读成 read_file 那份文字（确认卡、git_diff 用）
  pdf_web.py             # PDF 浏览器排版：Markdown + 默认样式 + 可选 CSS → 主线程离屏 QWebEnginePage.printToPdf（不跑 JS、只放行本地文件）；@page 的纸张 / 页边距解析后交给打印参数；用不了退回 doc_writers 的简易排版
  tools_office.py        # write_excel / edit_excel / write_document / edit_document：路径、确认卡（成品读成文字的新旧对比）、写盘走 _locked_write（new_bytes）同一条路、留撤销记录
  doc_convert.py         # 文档看一眼：Word / PPT / Excel → PDF（本机 Office → LibreOffice 兜底，带「是谁排的版」）、PDF → 页面图；按内容缓存 40 份、能停、120 秒放弃
  pdf_pages.py           # 把 PDF 的页画成图（pypdfium2，不碰 Qt）：给模型看文档、右侧预览、核对打印出来几页都用它；一把锁，一次只画一块
  pictures.py           # 图片：多大、缩放、裁剪、变成 data: 地址（Pillow，不碰 Qt）；网页那半和浏览器工具用，只认常见几种格式
  shell_print.py         # 外壳里排 PDF：交给 Electron 打印，等它回话（见 web-ui.md「外壳」）
  loop.py               # 界面线程的定时器、信号、嵌套等待从哪拿：Qt 的（默认）或自己的 loop_plain.py（不带 Qt 时用，两套过同一组测试 test_loop.py）
  box.py                # 占着一块地方的东西（多大、在哪、露没露着）从哪拿：Qt 的控件或自己的 box_plain.py，和 loop.py 一样由 PLAIN 定（test_box.py）
  shell/                # 外壳的后台里那个窗口：app.py 的 ShellApp（不继承 Qt 类）；no_qt.py 保证进程里没有 Qt。见 web-ui.md「后台里没有 Qt」
  office_host.py         # 看不见的 Office 实例：一种程序一个线程，空闲 60 秒退；只结束自己启动的进程（进程号 + 创建时间 + 命令行），用户用上了就让给用户，异常退出后下次启动收尾
  doc_sanitize.py        # 打开前：临时副本里指向外面的引用改成指向不存在的地方、取外部内容的域换掉；表格里会联网 / 取外部数据的公式（external_source）认出来就不打开
  sheet_check.py         # 用真 Excel 核对表格：公式结果、出错的格、显示成 #### 的格（另存带格式文本再对回每一格），图表单独导出成图
  sheet_values.py        # 写表格时把公式算好、结果填进文件（写盘前）：Excel 只算不存，没装用 LibreOffice，都没有就说明还没有结果
  sheet_formulas.py      # 公式的平常写法 ↔ Excel 文件里的存法：新函数的前缀、LET / LAMBDA 的变量名、会铺开的公式标成动态数组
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
  subagent.py            # 并行子 Agent（spawn_agents 实现：各自在隔离 worktree 跑、合并改动；HeadlessUI 内部协议）
  worktree.py            # git worktree 隔离区（创建/完成/清理；子 Agent 沙箱根）
  mcp_client.py          # MCP 客户端：常驻 asyncio loop 连外部 server，远程工具包成 StructuredTool 注入
  notify.py              # 统一通知入口（分级/节流/环形历史 → telegram_push）；notify_long 发完整分段
  telegram_push.py       # Telegram Bot API 推送（push/push_long 分段/push_confirm inline 按钮/answer_callback/edit_message_text）
  telegram_poll.py       # Telegram 遥控：后台长轮询 getUpdates → from.id 白名单 → 注入 ChatUI / 处理 inline 按钮回调
  memory_store.py        # 长期记忆持久化（原子写 + RLock；remember/forget 存取，注入 system prompt）
  memory.py              # 会话历史 JSON 持久化（RLock 串行化所有读写）+ _build_ai_message + move_sessions_to_no_project（同步磁盘 + 内存锚点）
  file_history.py        # 文件改动的安全撤销底层（B11a）：写前逐文件备份 + 归属记录 + 预检/执行；edit/write/append 接入
  workspace_changes.py   # 命令 / MCP 运行期间项目里变了哪些文件
  projects.py            # 项目（工作区）管理：chat_memory/projects.json 读写（RLock + 原子写 + 损坏备份）
  roles.py               # 角色卡加载 + get_system_prompt（**只拼跨轮稳定的**：角色卡/项目上下文/项目规则/记忆）+ get_volatile_context（每轮都变的：Plan 提示/计划/台账，由 streaming 追到历史尾部）+ get_external_agent_context
  images.py              # 图片输入格式归一化（视觉/多模态，Anthropic/OpenAI/Gemini 协议差异）
  debug_log.py           # F12 调试：请求/响应 record 环形缓冲 + Qt Signal
  crash_log.py           # 进程崩溃时把各线程堆栈写进 logs/crash_*.log
  claude_code.py         # 通过 subprocess 调本地 Claude Code CLI（五种权限模式映射到 claude 的 --permission-mode；--append-system-prompt-file + stdin 避 32K 命令行）
  floating.py            # 系统托盘 create_tray（关窗收进托盘 + 单击唤起 + 退出前确认 + _restore_window 保留最大化）；show_window 托盘和单实例共用
  single_instance.py     # 只开一个：临时目录锁文件（QLockFile）定谁是那一个，本地服务传「把窗口拿出来」；名字按数据目录区分，源码版和安装版可同时开；设置里重启前先 release()
  win_subprocess.py      # 没有控制台时（pythonw / 打包版）启动即给 subprocess.Popen 默认补 CREATE_NO_WINDOW：起 git、命令、测试等控制台程序不再闪黑框；有控制台（终端运行、-p）不装；调用方要新控制台 / DETACHED 的不动
  win_apart.py           # 起一个碰不到用户剪贴板的程序（单独的窗口站）：LibreOffice 用，它每转一份文档都会把剪贴板清空
  win_tree.py            # taskkill 来不及跑完时，自己照进程表把命令和它起的子进程一起收掉

  prefs.py               # 界面偏好持久化（面板宽度、上次的权限模式等），不碰 Qt
  control/               # 对话的控制逻辑：能不能发、要不要排队、什么时候派发、结果归哪个会话；换会话 / 项目 / 工作区的先后顺序（sessions）、撤销和隔离（undo）；侧栏、顶栏、知识库卡片、任务面板、后台任务页、文件差异、文档预览、侧栏浏览器画什么（*_view），右侧面板怎么摆（panels），画在网页里的弹窗和菜单点的算不算数（popups），编辑固定限制怎么存（pinned_limits）。不 import Qt（有测试守着）；怎么和界面分工见 core.md「控制逻辑」
    __init__.py          # ChatControl：把下面几块合成一个对象，一个窗口一个；状态都在这里初始化
    ui_port.py           # 控制逻辑要界面提供的能力（ControlUI / MessagesUI）和 worker 推给界面线程的事件表 EVENTS
    send.py              # 发送入口（按钮/回车/遥控）、知识库拦截、起 worker 跑 agent_loop、视觉桥接、一轮结束后的收尾、强制停止
    admission.py         # 待启动请求的准入（B09a 统一退出屏障）+ PendingRunRequest
    queue_dispatch.py    # 运行中输入队列的入队、派发与收尾（B09b）
    results.py           # 运行结果卡（B06）归谁、画不画；「继续任务」（B04）前的归属检查与项目重定位
    task_switch.py       # 撤销任务切换（等旧 worker 真正退出再撤）
    cards.py             # 等用户点的卡（确认命令 / 改文件、提问、方案、钩子信任）的规则：CardDesk
    card_view.py         # 卡上画什么，算成数据；能不能记住也在这里（remember_target）。Qt 卡和网页卡共用
    card_forms.py        # 用户在卡上填到哪了：意见、选了哪几项、第几题
    remote_confirm.py    # 手机（Telegram）确认的登记、推送和决出，和电脑先点先到
    message_text.py      # 消息区里的文字怎么拆、怎么说：去掉表情、等待和恢复说明、引用、链接提示；tool_view.py 一次工具调用叫什么、成没成；queue_view.py 排队面板画什么。两版共用
    popups.py            # 画在网页里的弹窗和菜单：开着哪几个、点的算不算数（外壳用，见 web-ui.md）
    settings_form.py     # 设置窗口有哪些页哪些项、怎么读、怎么核对、怎么存进 config.json（两版共用）；settings_view.py 网页版画什么、收什么；
                         #   settings_lists.py 权限规则 / 命令 / 钩子 / 自定义模型四张列表；edit_forms.py 三个编辑框；form_view.py 字段怎么发、交上来的怎么查
    presence.py          # 外壳的窗口露没露着、在不在最前；藏着时网页发来的算不算
    debug_view.py        # 「调试」标签写什么
    layout.py            # 窗口里哪块在哪：窗口多大、各块开着没有 → 几个数（外壳里的窗口照着摆，和 Qt 布局一个像素不差）
    leaving.py           # 真正退出、重启之前问不问、问什么
    notices.py           # 桌面通知说什么、什么时候说（Qt 版和外壳共用）
    replay.py            # 重画历史：哪些消息不画、工具卡配哪条结果、计划推演，正在生成的那一轮怎么接上
    push.py              # worker 线程推界面的入口：后台会话 / 正在重画时只记不推
    input_text.py        # 用户输入 → 发给模型的内容：图片块、追加的 @ 引用 / 图片路径提示，以及剥掉它们
    usage_text.py        # 底栏 Token 用量的文字

  ui/                    # UI 包（chat_window.py 用 mixin 拆分）
    __init__.py          # 导出 ChatUI / SettingsDialog
    chat_window.py       # ChatUI 主窗口：__init__ / _build_ui、对话区与「回到底部」、窗口事件（按键 / 缩放 / 关闭 / 标题栏 / 托盘退出）、轻提示、调试面板、重试；组装下列 mixin（方法互不重名，顺序不影响生效）
    window_parts.py      # WindowPartsMixin：ChatUI 和外壳的 ShellApp 都要的——构造时的状态、接信号、Esc 先收什么、开后台 / 调试标签
    desktop.py           # 剪贴板、选文件、用系统的程序打开：Qt 版用 Qt 的，外壳里用 shell_clipboard.py / shell_files.py
    window_theme.py      # WindowThemeMixin：取主题色 _t、切主题、全局 QSS、提示框配色、设置弹窗入口、SVG 图标（缓存挂在具体窗口类上）
    control_host.py      # Qt 窗口和 control/ 之间的转接：QtControlUI / QtMessagesUI 实现 ui_port，control_of(窗口) 取控制对象
    history_replay.py    # HistoryReplayMixin：换会话时清渲染状态；重画历史的入口（规则在 control/replay.py）
    empty_state.py       # EmptyStateMixin：没有消息时的欢迎页与建议卡片
    side_panels.py       # SidePanelsMixin：右侧任务面板 / 文件面板的停靠与浮层、宽度分配、浏览器放大；点链接在哪个面板打开
    input_area.py        # InputAreaMixin：输入框与输入栏、底栏（项目指示 / Token 位置）、发送键状态、「+」菜单
    image_input.py       # ImageInputMixin：待发送图片与预览、点图看大图（外壳里是 web_popups.picture）、拖放文件或图片
    mention.py           # MentionMixin：@文件名 补全
    model_menu.py        # ModelMenuMixin：底栏模型按钮（模型 + 思考强度）与权限模式菜单
    worker_bridge.py     # WorkerBridgeMixin：后台线程推界面的入口（show_message / show_plan / show_retry / 等待提示 / Token 用量，规则在 control/push.py）、任务面板与底栏用量的渲染
    send.py              # SendMixin：发送、起 worker、停止在窗口上的入口；和下面三个一样每个方法只有一行，转给 control/ 里的同名实现
    run_admission.py     # RunAdmissionMixin：待启动请求（B09a）的入口
    queue_dispatch.py    # QueueDispatchMixin：输入队列（B09b）的入口 + 编辑排队消息的对话框
    run_results.py       # RunResultMixin：结果卡（B06）与「继续任务」（B04）的入口
    browser_dialogs.py   # 侧栏浏览器里网页弹的框、下载、Basic 登录：问用户的主题卡片（browser/page.py 同步调）
    config_watch.py      # ConfigWatchMixin：监视 config.json、设置保存后刷新界面并提示（热更新的界面一半）
    timeline.py          # TimelineMixin：用户气泡的编辑/回退/分叉（后端在 memory.truncate_history/rewind_session/fork_session；回退可选连文件一起恢复：file_history.plan_rewind/rewind_files）
    message_view.py      # 消息流时间线 MessageView：每轮一条线串起用户消息、思考、工具调用（一行一条，连续的收成可折叠的组）、计划步骤分段和结果卡；新一轮开始时上一轮的过程收成一行；搜索、定位步骤。下面三个部件模块的名字在这里原样转出
    mv_base.py           # 消息流底层：配色 _P、栏宽常量、样式表 mv_qss、图标渲染与缓存、正文 BodyText 等基础控件、展开 / 收起的布局同步（_ViewRoot 标记，免得反过来导入 message_view）
    mv_tool_cards.py     # 工具行 / 工具卡 ToolCallCard、钩子行 HookRow、工具折叠组 _ToolGroup
    mv_turns.py          # 一轮对话：圆角卡 _Round、UserTurn、AssistantTurn、思考块 ThinkingChip、步骤头、等待提示、恢复说明
    web_message_view.py  # 网页版消息区（`main.py --web-chat` 才用）：WebMessageView，对外接口同 MessageView；说明见 web-ui.md
    web_message_qt.py    # 它在 --web-chat 里和 Qt 有关的那一半：QtWebEngine 的页面、铺满窗口、盖边；外壳里那一半在 shell_view.py
    web_composer.py      # 网页版输入区（和消息区同一页）：WebComposer / WebEntry（窗口上的 entry）/ 排队面板 / @ 逐层列文件；说明见 web-ui.md
    web_cards.py         # 网页版等用户点的卡：发给网页、把点击按编号转给确认台、网页画不了时退回 Qt 卡
    web_popups.py        # 外壳里画在网页上的弹窗和菜单：弹出来、用嵌套事件循环等结果；规则在 control/popups.py，说明见 web-ui.md
    web_settings.py      # 外壳里画在网页上的设置窗口和三个编辑框（自定义模型、命令、钩子），见 web-ui.md「设置窗口」
    shell_browser.py     # 外壳里文件面板的网页标签开关、网页露在哪（ShellFilePanel.place_site）、界面页报来的 site… 分给哪个标签
    shell_site.py        # 外壳里一个网页标签的界面（SitePane）：工具条、空白页、打不开的页、网站弹的框、下载、登录、右键菜单、「灵犀正在操作」
    shell_files.py       # 外壳里的选文件 / 选文件夹 / 另存为：FileDialog 四个静态函数，由 Electron 主进程开系统的对话框；用系统的程序打开也走它
    web_sidebar.py       # 网页版侧栏：会话列表和编号、菜单、搜索框、知识库卡片
    web_header.py        # 网页版顶栏；窗口最上面那一条哪儿能拖（blank_at）
    web_panels.py        # 网页版右侧面板摆在哪、文件面板的外壳（WebFilePanel）；标签里的 Qt 内容等网页画好了再挪
    web_thumbs.py        # 工具截图的缩略图：后台线程里画，画过的留着
    web_bodies.py        # 网页版文件差异，和差异、文档预览共用的那部分：每开一份一个编号
    web_docs.py          # 网页版文档预览
    doc_jobs.py          # 文档预览的两件后台活（转页面、对比改动），Qt 版和网页版共用
    pdf_tiles.py         # 把 PDF 按需画成一块块图给网页：排队、只留最新要的，画和压都在一个后台线程，退出前停干净。真正画的是 pdf_pages.py
    web_task.py          # 网页版任务面板
    web_background.py    # 网页版「后台任务」页：输出只发新增的那一截
    web_debug.py         # 网页版「调试」标签（F12）
    web_protocol.py      # 网页和 Python 之间消息的唯一定义，web/src/protocol.gen.ts 由它生成
    web_markdown.py      # 网页版用的 Markdown → 语义化 HTML（预处理复用 markdown_render）、代码着色、流式时切出已写定的部分
    web/                 # 网页界面的构建产物（源码在仓库根的 web/，由 scripts/web_build.py 构建；加文件要同步写进 lingxi.spec）
    fonts.py             # 字体族与字号（界面 / 等宽），全界面唯一来源
    result_card.py       # 运行结果卡控件（只画 result_view 算好的结论；判断在那边、画在这边）
    queue_panel.py       # 输入队列面板（B09b）：排队 N 条 / 暂停横幅 / 编号列表 / 已发送折叠，只画不判
    background_panel.py  # 后台任务面板（B10b）的 Qt 画法，规则在 control/background_view.py
    ask_card.py          # 选择卡（ask_user）的 Qt 画法
    plan_card.py         # 「方案好了」卡（propose_plan）的 Qt 画法
    hook_trust_card.py   # 「这个项目带了钩子，要运行吗？」卡的 Qt 画法
    hook_dialog.py       # 新建 / 编辑钩子的对话框
    slash_menu.py        # 斜杠命令的列表与参数提示
    slash_input.py       # SlashCommandsMixin：什么时候弹列表、按键归谁、执行内置命令
    quotes.py            # 消息区的引用（选中文字引用、气泡里的引用样式）
    quote_input.py       # 输入框里的引用卡
    desktop_notify.py    # 窗口不在最前时的桌面通知：Qt 版怎么弹（说什么在 control/notices.py）
    rag_sidebar.py       # 侧栏「编码 / 知识库」入口与知识库管理
    task_panel.py        # 停靠在窗口右侧的任务面板与限制编辑对话框（B05）：要求/计划/执行状态/验证证据，可撤销横幅，硬预算校验
    browser_panel.py     # 文件面板里的浏览器标签（设计稿「浏览器面板 · 三种状态」）：工具栏（后退/前进/刷新、地址胶囊带来源标签、F12、更多）+ 加载条 + 空白页（后台任务里的本机服务、最近打开）/ 嵌入 page.get_browser().view（和模型操作同一个页面；模型操作时描边 + 底部状态卡带「停止」）/ 自己的连不上页；开发者工具停靠在页面下方
    file_panel.py        # 停靠在对话区右侧的文件面板（也是浏览器 / 后台 / 调试标签的停靠栏，后两者走 open_widget_tab：控件常驻复用，关标签只摘下隐藏）：点改动的文件 / 点正文里的文件路径开标签页（同一个文件不重复开），顶部路径、正文带行号、新增绿/删除红，带行号打开时滚到那一行，只画不判（差异由 ChatUI 用 tools_git.file_diff_lines 取好交进来）
    file_panel_parts.py  # 文件面板里只有 Qt 版才画的小控件（标签条、差异正文、浏览器标签上的字），外壳不导入
    doc_preview.py       # 文档预览（文件面板里的标签）：成品页面翻页缩放、「改动」文字对比、文件变了自动刷新；页面来自 doc_convert，和模型看的是同一份
    syntax_highlight.py  # 文件面板的语法高亮：tree-sitter 划出每行的「哪一段是哪一类」，只回字符范围不碰 Qt / 主题；Python / JS / TS / TSX 用单语言包的 highlights.scm，其余语言按节点类型名分类，认不出语言 / 没语法库 / 太大就返回空（照原样显示）
    confirm_bars.py      # ConfirmBarsMixin：命令确认卡、改文件确认卡的 Qt 画法
    card_host.py         # CardHostMixin：五种等用户点的卡在窗口上的入口（worker 调的、信号槽、换会话），转给 control/cards.py
    markdown_render.py   # MarkdownRenderMixin：_md_to_html / render_final_markdown / 思考块管理；行内代码里的项目文件路径在这里变成 lingxi-file: 链接（只认真实存在的文件，代码块不处理）
    search_overlay.py    # SearchOverlayMixin：Ctrl+F 对话内搜索条（查找本身在 MessageView.find_text：命中在收起的过程 / 卡片里会先展开；气泡里的引用块也搜，命中在收起的行里时临时展开）
    sidebar.py           # SidebarMixin：侧栏 + 会话列表（按项目分组，行右侧一个状态 / 时间，悬停「⋯」菜单重命名 / 删除）+ 项目添加/切换/移除 + 底栏后台任务数量 + 跨会话搜索框（标题/正文，worker 扫描经 bridge.session_search_done 回主线程渲染结果，点击跳转）
    header.py            # HeaderMixin：顶栏（撤销/隔离/角色/搜索/深浅色/任务面板，样式在 theme.py 的 #header 段）+ 按顶栏宽度分三档收文字 + 角色卡多卡扫描。模型与思考强度已挪到输入框底栏的模型按钮（model_btn / _show_model_menu）。计划|执行同样在底栏的模式按钮
    debug_inspector.py   # 调试面板（请求/响应/usage 可视化）：右侧停靠栏的「调试」标签，F12 打开 / 收起（原来是独立置顶窗口）
    dialogs.py           # 主题弹窗的入口（不碰 Qt，控件在 dialog_cards.py）（取代原生 QMessageBox / QInputDialog）：遮罩 + 宽 440 圆角 14 的卡片，question / confirm_danger / success / critical / information / warning / choose（多出口）/ get_text（输入），返回值对齐 QMessageBox；CardDialog = 表单对话框的窗内卡片外框（标题栏 + body + 底部操作栏），TextViewerDialog = 只读长文本；详见 subsystems.md「主题弹窗」节
    titlebar.py          # 自绘标题栏（Windows）：FramelessWindowHint + 把原生窗框样式加回来，nativeEvent 处理 NCCALCSIZE / NCHITTEST / 最大化键；三个窗口按钮是顶栏最后一项（顶栏横跨对话区和右侧面板）；config native_title_bar 退回系统标题栏（也不再设 QT_WIDGETS_RHI）
    context_menus.py     # 中文、跟随主题的右键菜单：QApplication 级过滤器把文本类控件（输入框 / 只读文本 / 聊天记录的 QLabel）的默认英文菜单换掉；make_menu / add_item 给网页菜单等复用
    main_thread_gc.py    # 垃圾回收只在主线程做：关自动回收，主线程定时器按阈值回收新生代、每 2 分钟完整回收（后台线程回收会销毁正在画的 Qt 对象，进程崩）
    layouts.py           # 看布局里有哪些控件 / 子布局，代替 QLayout.itemAt()（用它会随机闪退，原因见文件开头）
    theme.py             # THEMES dict（mv_* 是新界面用的 token，mv_gate_* 是"需要你处理"的琥珀色，dlg_* 是主题弹窗的）+ build_stylesheet + color()/set_active_theme + load/save_theme_choice
    widgets.py           # DragDrop（粘贴强制纯文本）/ HistoryRow（悬停显隐）/ GroupHeader / ElidedButton（按宽度省略）/ QuitConfirmDialog（危险样式主题弹窗）/ FileCompleter（@ 补全）/ DescribedMenuItem（带说明的菜单项）
    signal_bridge.py     # SignalBridge：worker 线程 → 界面线程
    glyphs.py            # 图标（SVG 文字）和消息栏的几个宽度，两版画的是同一份
    settings_dialog.py   # 设置弹窗（CardDialog 800×620：左侧分类导航 + 可滚动表单 + 底部取消 / 保存；provider 卡片式 API key + 自定义模型增删改）
    helpers.py           # _make_button_icon / _escape
    prefs.py             # 界面偏好的旧入口，实现在 src/prefs.py
    _base.py             # 共享 BASE_DIR / CONFIG_PATH 常量（chat_memory 下的文件路径走 paths 的函数、调用时取，别在这里拼常量）

web/                     # 网页界面的 React + TypeScript 源码（见 web-ui.md）
scripts/                 # pytest 测试套件 + conftest fixtures
  conftest.py            #   **测试默认隔离在这里、且在任何 src 导入之前**：LINGXI_DATA_DIR 把整个数据根搬进临时目录
                         #   （chat_memory 下的一切，漏开 isolated_memory 的用例也写不到用户数据），LINGXI_LOG_DIR 指向临时目录
                         #   （paths.py 一导入就接日志、清理旧日志），LINGXI_CONFIG_PATH 指向不存在的临时路径（全走代码默认值），
                         #   init_mcp 换成空函数（agent.py 一导入就开线程按真实 config 拉起 MCP 服务）；守这条线的是 test_test_isolation.py
  measure_save_cost.py   #   非 pytest：量典型/长会话的保存耗时与字节数（要不要上增量日志得先有数)
  evals/                 # **agent 行为评测集**（真调 API、不进 pytest；详见 evals/README.md）
    runner.py            #   fixture 全新副本 + HeadlessUI 驱动 + 8 类判定（含 tool_called）+ 多次取通过率
    cases/*.json         #   任务 + 判定 + 预算；含防作弊（file_unchanged）与负面用例
    fixtures/            #   给 agent 修的素材（broken-calc 必须是坏的；已从 pytest 收集排除）

roles/                   # 角色卡 .md（启动自动恢复上次激活）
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
| Qwen3.5 本地 | ollama | qwen3.5:latest | 否 |
| Qwen-Plus / Max / Turbo / Qwen3.5-Plus | cloud | qwen-* | 否 |
| Claude Sonnet 4 / Haiku 3.5 | anthropic | claude-sonnet-4-20250514 / claude-3-5-haiku-20241022 | 是 |
| DeepSeek V4 Flash / Pro | deepseek | deepseek-v4-flash / pro | 否 |
| 用户自定义模型 | custom | config.json `custom_models`（OpenAI / Anthropic / Responses 协议自填） | 看配置 |

> **自定义模型**：`config.json` 的 `custom_models`（list），每项 `{name, model_id, api_key, base_url, protocol, supports_vision, supports_thinking}`。设置弹窗里可视化增删改。`models.py:_build_model_list()` 把它们以 `⚙` 前缀合进 `MODEL_LIST`，`_create_llm` 按 `protocol` 分发，支持 `openai` / `anthropic` / `responses` 三种兼容接口——**多数兼容端点的模型零代码改动就能加**，只有协议不兼容或需特殊 `extra_body` 的才要动 `models.py`。
