# 对话核心与主循环

> 从 CLAUDE.md 拆出的架构说明；入口与文档地图见 [CLAUDE.md](../../CLAUDE.md)。

## 对话核心
- **全流式调用**：`state.llm_with_tools.stream(history)`，AIMessageChunk 用 `+` 自动累加 content 和 tool_call_chunks
- **Agent 主循环**（`src/agent.py:agent_loop`）：stream → 收 tool_calls → 执行 → 再 stream → 没工具就停
- **Claude Code 模式**：`subprocess.Popen` 调本地 `claude -p --output-format stream-json`，解析 `assistant`/`user`/`result` 事件。会话的权限模式按名字映射到 claude 的 `--permission-mode`（`claude_code._CLI_MODES`：手动 → default、接受编辑 → acceptEdits、自动 → auto、计划 → plan，跳过权限确认 → `--dangerously-skip-permissions`）；`claude -p` 没法停下来问人，要问的操作由它自己拒绝，拒绝了什么写在回复末尾，`-p` 时也进 `denied`
- **UI ⟷ Agent 解耦**：agent 线程通过 `ui.show_message(text, tag)` 调用，内部 `bridge.append_signal.emit()` 排到界面线程去画。窗口对 agent 暴露的接口（`show_message / render_final_markdown / remove_thinking_indicator / show_token_usage / show_retry / confirm_command`）都是线程安全的 wrapper
- **命令确认**（`src/control/cards.py` 的 `confirm_command`）：worker 线程调它时，通过 `ui.post("card_command", …)`（窗口上是 `confirm_request` 信号）投递到界面线程弹确认卡，worker 线程 `done.wait()` 等待用户操作；授权记忆与拒绝停止必须取当前确认卡 `holder['_session']` 的归属，不能依赖窗口共享的“最后发起确认的会话”指针。卡片是窗口级的、每种一张，显示着的一定属于前台会话：前台换会话时（`session.set_active` 回调 `watch_active` 登记的界面）没决出的卡停靠回原会话的 `pending_confirm`，回来再弹，不写结果（见 subsystems.md）；新加切换入口必须走 `set_active`。会话级 allowlist（`_session_command_allowlist`）让用户选"允许并记住"后同类命令秒过，按命令链的每一段判（`permission_modes.command_trust`，见 tools.md）；危险命令（`_is_destructive_command` 正则匹配 `rm -rf` / `format` / `sudo` 等）不给"记住"选项；跑会写文件的脚本（`permission_modes.script_writes_files` 查 stdin / `-c` 内联代码 / 脚本文件 / 从 `<` 或管道喂给解释器的脚本，链式 `cd` 跟进；按引号外的 `&&` `||` `|` `&` `;` 切段，不要求两边有空格；`call` / `start` / `cmd /c` 包的一层会剥掉，`bash -c` / `powershell -Command` 的内联代码当命令行再判一层）同样每次必问、不给"记住"——否则模型写个脚本批量改文件就绕过了 edit_file 的逐处确认；卡片说明里写出判定依据（`script_write_reason`：脚本第几行、那一行写的什么，单行内联代码不报行号，看不到内容的说明按会改处理）——写文件那行常在长脚本后半截，只说「会改文件」像误判（实测）
- **思考过程**：解析 `<think>...</think>` / `reasoning_content` / Anthropic `thinking` content block / Responses `reasoning` 块（有摘要取摘要，没有取 `content` 里的 `reasoning_text` 原文，`content_blocks.block_thinking`），统一显示成可折叠的紫色块
- **思考要原文回传**（`responses_reasoning.py`）：DeepSeek 的 Responses 端点把思考原文按 `response.reasoning_text.delta` 流出来，langchain-openai 不认这个事件，流式拼出来的思考块原本是空的。灵犀每轮尾部都有一条运行态提醒（user 消息），DeepSeek 这时只用我们回传的思考、不接它自己存的那份——空块等于模型看不到上一轮想过什么，每轮从头再想（2026-11-30 实测：同一个 4 步任务，空块时后面每轮思考 238–1295 token，带原文 0–13 token；第三次簿记复测 86 轮思考 61 万 token 大半耗在这）。`install()` 给 langchain 的流事件转换函数包一层，只补它丢掉的这一种事件（它自己处理了的、增量不属于正在流的那一项的都不碰），拼成和非流式一样的 `{"type": "reasoning_text", "text": ...}`；两个 Responses 分支建模型时装，私有函数找不到就记日志退回原行为。回传的原文服务端照算输入，`_estimate_tokens` 按字数算 reasoning 块（空块仍按 200）。判断思考有没有接上要直接测模型记不记得（让它在思考里想个数、下一轮交出来），**别看 token 用量**：没有尾部 user 消息时服务端会按工具调用 id 自己接回去，这时带不带原文用量一样
- **Markdown 渲染**：在 Python 里转成语义化 HTML（`ui/web_markdown.py`，预处理在 `ui/markdown_render.py`），外观归网页的样式表；网页按白名单重建一遍才放进页面，见 [web-ui.md](web-ui.md)「安全」。流式时写定的部分只追加一次，没写定的尾巴重渲染

## 控制逻辑（src/control/）
「能不能发、要不要排队、什么时候派发、结果归哪个会话」和界面分开写：`src/control/` 是纯 Python，不认得界面长什么样。
- **方向只有两个**。控制逻辑 → 界面：只通过 `self.ui`（`ui_port.ControlUI`，消息区在 `self.ui.messages`），说的是「提示这句话」「发送键换成停止」，不碰控件。界面 → 控制逻辑：用户操作和 worker 事件转成 `ChatControl` 的方法调用
- **延时和切线程由界面提供**：等旧 worker 退出用 `ui.later(ms, fn)`（窗口上是带主人的 `loop.Timer.singleShot`，窗口没了自动取消）；worker 线程要让界面做事用 `ui.post(事件, …)`，事件和界面该怎么处理都列在 `ui_port.EVENTS`（窗口上是 `SignalBridge` 的信号）。除 `post` 外，接口方法只在界面线程调
- **窗口这边**（`ui/control_host.py`）：`WindowUI` / `WindowMessages` 实现接口，只画不判；`control_of(窗口)` 取这个窗口的控制对象。窗口上原来的方法名都在，各剩一行：`_do_send` 就是 `ChatControl.do_send(control_of(self), …)`
  - 名字的对应：控制逻辑的 `foo` 是窗口的 `_foo`；给 agent 线程和遥控用的公开方法（`show_message`、`submit_from_remote` 等，`control_host._PUBLIC`）两边同名。文档里写的 `_gate_new_run_request` 这类名字两种都指
  - **控制逻辑内部互相调用会绕回窗口上的同名方法**（`WindowControl`）：窗口方法仍是唯一入口，侧栏 / 顶栏调的、测试换掉的，和控制逻辑自己调的是同一个。所以窗口方法里要写 `ChatControl.xxx(control_of(self), …)`，写成 `control_of(self).xxx()` 会绕回自己、无限递归
- **换会话 / 换项目 / 换工作区的先后顺序在 `sessions.py`**（2026-12-24 从侧栏搬出来），撤销和隔离在 `undo.py`，重试在 `send.py`。入口有好几个（点侧栏、新对话、`/clear`、换项目、编码 / 知识库、换角色、删会话、分叉），规矩一样：离开的会话照常在后台跑、绝不清它的历史；它等着发的取消、排队的暂停；先设成前台再画。`create_session_for_kind` 只建不设前台——早先为了取系统提示词提前设了，`activate_session` 看不出是从哪离开的，`/clear` 这条路上旧会话的排队没人暂停
- **侧栏、顶栏、知识库卡片画什么也在这边算**：`sidebar_view.describe`（分组、排序、折叠、露出几条、每行一个标记、搜索结果）、`header_view.describe`（每个按钮露不露、能不能点、按没按下、写什么字）、`kb_view.describe`。折叠、露出几条、搜着什么这些只关乎画面的状态是 `ChatControl.sidebar`（`SidebarState`），窗口上的旧名字（`_collapsed_projects` 这类）读写的就是它
- **右侧面板也一样**（2026-12-24）：`task_view.describe` / `evidence` 是任务面板写什么，`background_view.BackgroundDesk` 是后台任务页列什么、能不能停、停一条命令的先后（点下去那一刻按编号重新核对、回执只记到那个编号上），`diff_view` 是文件差异每行什么颜色、行号那一栏写什么、停在哪一行，`doc_view.DocDesk` 是文档预览什么时候转、哪一次算数、停在哪一页、放多大、上面写什么（后台的活由界面起，做完把编号和结果交回来；一份预览一个，不挂在 `ChatControl` 上），`panels.RightPanels` 是两块面板怎么摆：什么时候停靠、什么时候变浮层、新计划要不要自己打开、挤不下时谁先让位、各能拖到多宽。它不量控件，窗口把此刻的宽度装进 `panels.Space` 交给它；状态是 `ChatControl.panels`，窗口上的旧名字（`_task_panel_docked` 这类）读写的就是它
- **等用户点的卡**是单独一块（`ChatControl.cards`，`cards.CardDesk`）：谁能放行、能不能记住、归哪个会话、什么时候算拒绝都在里面，不走「窗口上同名入口」那套；窗口上原来的名字（`confirm_command`、`_on_confirm_request`、`_ask_holder` 等）在 `ui/card_host.py` 转过来。规矩见 [subsystems.md](subsystems.md)「确认卡」
- **加规则往哪放**：判断放 `src/control/`，需要新的界面能力就先在 `ui_port` 加一个方法、窗口和测试的假界面都实现；给 `ChatControl` 加对外方法，窗口也要有同名入口、参数一致
- **测试**：`scripts/test_chat_control.py` 前半守着不 import `src.ui`（函数里的也算）、用到的能力都在接口里、窗口入口齐全；后半用假界面不起窗口走发送、排队、准入、结果归属；确认卡的规则在 `scripts/test_card_rules.py`；换会话的先后规则在 `scripts/test_session_window_rules.py`（真窗口）和 `test_sidebar_view.py`（算出来的数据、假界面）。要换掉起线程用的 `threading`，替换 `src.control.send`；要手动推进等待，替换 `src.ui.control_host.Timer`

## 消息流
消息区画在网页里（`web/src/messages/`，Python 那半是 `ui/web_message_view.py`），工程、协议、怎么画见 [web-ui.md](web-ui.md)。这里只写画什么的规矩。
- **工具调用一行一条，连续的收成一组**（设计稿「消息区：工具调用改成一行一条」）：图标 · 动作（「运行」「读取」「编辑」，`tool_view.verb_of`）· 对象 · 右边的状态。一两条直接平铺，第三条起出组头（「列了 1 个目录，读取了 3 个文件 · 1 条失败 · 41 秒」）。跑着时展开，这一组结束（来了正文 / 思考 / 改文件……任何别的块）就收起，**有失败的组不自动收**；重画历史时直接收着。改文件的工具（`tool_view.EDIT_TOOLS`）单独一行、不进组，右边是增删行数（`streaming.describe_edit_stats` 按参数算，经 `tool_stat` 消息送来：`edit_file` 新旧两段做真实的行级差异；`replace_all` 不报；`write_file` 只说「N 行」，不知道原文件多少行就不说成 +N），点文件名在文件面板看差异
- **失败判断宁可不标也不错标**（`tool_view.outcome_of`）：只认非零退出码（「退出码: N」/「✓ 退出码 N」）、❌ / ⛔ 开头、「失败：」「读取失败:」这类开头、用户中断（橙色「已停止」）。输出里出现 error / FAILED / 失败字样不算——测试名、文件内容里常有，误标成失败会让人以为出了问题。做完了的行不加标记
- **跑着的行**：超过 2 秒（`CLOCK_AFTER_S`）图标换转圈、右边「运行中 N 秒」，快的不闪；下面露最新一行输出。跑完行上不留用时，总用时在组头
- **交了脚本的命令**（设计稿「消息区 · 运行脚本的卡片」）：`run_command` 带 stdin（`python -` + 一段脚本）时，`describe_tool_call` 在命令和脚本之间夹 `streaming.SCRIPT_MARK`（换行 + U+2063 不可见分隔符：不算空白也不算换行，`strip` / `splitlines` 都不动它；命令本身也可能多行，不能按第一个换行切）。重画历史也走 `describe_tool_call`，旧会话一样认得。语言按解释器名认（`tool_view.script_language`：python / python3 / python3.14 / py / 带路径和 .exe → Python，node → JavaScript，其余不着色）
- **一轮里各块的分寸**（设计稿「消息区：消息流整理」）：
  - 用户消息的编辑 / 回退 / 分叉在气泡右边，鼠标移到这条消息上才出现；回答下面的复制 / 重新生成**只有最新一条常显**；**过渡回复不挂**（一段文字后面又接了工具调用 / 思考 / 提示，就把它底下那排拿掉）。藏着的按钮也占位置，不然一出现别的东西就往下跳
  - **这一轮以回答收尾就把过程收成一行**（「调用了 N 次工具，思考 M 次」，`state.ts` 的 `collapse`）：思考、工具、步骤、过渡回复都收，露着最后一段回答。**停下来问过用户的（`tool_view.ASK_TOOLS`：选项、交方案）例外**：问的那一行单独成行、不收，它前面最近的一段正文也不收——用户是看着那段选的，正文常常就在那里，收掉只剩一句「好，那先不动」
  - 继续任务 / 中断恢复的说明走 `recovery_note` 消息（`control/results.py` 的「继续任务 · 使用模型…」、`recovery.prepare_and_apply` 的说明、重画时 `control/replay.py` 的 `recovery_note_text`）：线上一个小圆点 + 一行灰字，现场变化这些细节收进「详情」。实时继续时这两段紧挨着到，并成一条（标题相同的那句不重复）
  - 线上的节点：用户消息空心圆、**最终回答实心圆**（这一轮不是以回答收尾——停在工具上、后面还有提示——就不画，过渡回复不能标成回答）。竖线从第一个节点画到这一轮内容的底（`timeline.ts`）
- **代码块 / 行内代码的切分**（`markdown_render._split_fences` / `_split_code`，2026-11-24 排查 R3）：预处理（单个 * 当字面量、列表 / 表格前补空行、文件链接、localhost 链接）只动代码以外的文字，切分规则照抄最后真正渲染的 Python-Markdown：围栏开头那行在行首（可带语言名 / {属性}），结尾是一模一样的围栏单独成行，没有结尾的不算；行内代码是一串反引号配同样长的一串、不跨行（`_inline_code_spans`：先把每串反引号找出来再配，不用正则——照 BACKTICK_RE 写的那一条在一长串反引号上按长度的三次方回溯，一行 1200 个要 5 秒，re 跑的时候整个程序都停着）。用非贪婪的正则从任意位置配对会切错位：代码里的 `a*b` 显示成 `a\*b`、路径被改写成链接原文、被插空行。**表格紧跟在一行文字下面**时前面补一个空行（`_blank_line_before_tables`）
- **引用**（设计稿「消息区：引用」）：选中消息流里的文字，旁边浮出一个小框（`SelectionBar.tsx`）：那段引用、一个写回复的小输入框、「加入」「复制」，直接打字就写在里面，回车加入。右键「引用到输入框」、网页里右键「把选中文字发到输入框」走同一个入口 `context_menu_quote`：输入框上方一张引用卡（一行、写过回复的标「附带回复」、× 去掉，最多 `MAX_QUOTES`=5 张，同一段不重复，再加一次带了回复就换上）。发送时 `_compose_input` 把卡片和打的字拼成 Markdown 引用（`message_text.with_quotes`：每行「> 」、段与段 / 引用与正文空一行；带回复的，紧跟在自己那段下面写一行「针对这段： …」，不写明模型分不清那句是说哪段的）——发给模型、进历史、进运行中队列的都是这一份；只引用不打字也能发。气泡、排队面板、历史重画、会话导出都用 `split_quotes` 拆回来（只认开头连着的引用和紧跟着的「针对这段：」；正文里用户自己写的引用、分隔线原样留着）；以前右键塞进去的旧格式（「> …」+ 两个空行）重画时也一样认。编辑重发 / 编辑排队条目时引用仍是「> 」文字，可直接改。小框一露出来键盘就给它（按下第一个键再切，中文第一个字母会直接成英文），选中的样子用 CSS 高亮留着，Ctrl+C、右键仍认选中的字；没写字时滚动、点别处就收，写了字只有 Esc 能收，且这一下 Esc 不停下正在跑的那一轮
- **网页链接**（设计稿「消息区：回复里的链接」）：正文里光秃秃的网址变成链接（`_autolink_bare_urls`，在转出来的 HTML 文本节点上做，链接 / 行内代码 / 代码块里的不动；末尾的中英文标点、不配对的右括号、转义实体不算网址，`_trim_url`），显示成「域名/路径前段…」（`short_url`，最长 36 字），公网带 ↗、本机带 ▸；模型写了标题就显示标题。**行内代码整段是一个网址的也变成链接**（`_code_span_url`）：`http(s)://` 完整网址，或没写协议、以常见后缀结尾的域名（com / cn / net / org / io / ai / edu / gov / co 和几个国家后缀，点开补 `https://`）；刻意不收 `.info`（`logger.info`）、`.app` / `.dev` / `.me` / `.top` / `.site` / `.xyz`（常见属性名）、`.cc` / `.so`（C++ 源文件、动态库）；本来就在链接文字里的行内代码不再包一层（`_inside_link`，包了方括号和网址会原样露出来）。悬停（`link_tip`）给完整网址和「点了会怎样」。左键（`_on_file_link_clicked`）：本机地址总在侧栏浏览器开；公网按设置 `link_open_mode`（设置 → 高级，立即生效），默认系统浏览器。右键两种打开方式都给，外加复制地址 / 复制链接文字
- **文件链接的路径一次重画只查一次**（`markdown_render.cached_paths`）：每处行内代码都要 realpath + isfile，Windows 上 realpath 每次都开文件；缓存只活在这一次重画里，实时回复照常每次查（刚写出的文件要认得出）
- 重画时用户气泡只画原话（`timeline.strip_injected_hints`）：发送时追加给模型的 @ 引用提示、上传图片的本地路径不画进气泡

## 项目（工作区）
- **状态**：`state.current_project` 持当前项目根路径，None = 无项目；`chat_memory/projects.json` 持久化项目列表 + current
- **启动恢复**：`src/agent.py` 启动时 `state.current_project = _projects.get_current()` 自动恢复
- **附加目录**（前端、后端分在两个文件夹时用）：一个项目最多带 5 个，存在 `projects.json` 那一项的 `extra` 里，算「项目内」——权限模式怎么管项目里的就怎么管它们，能撤销、能看改动、改完要检查
  - **算不算在内只有一个问法**：`tools_common.root_of(路径)`（按真实位置，落在哪个根里）；全部的根是 `project_roots()`，主的在最前。确认卡、写盘那一步（`file_history.prepare_write`）、补丁、建目录、撤销都问它，别另写一套比较
  - **只有用户能加**：界面上的小框（项目菜单「附加目录…」，选哪个是系统的对话框给的，网页给不了路径）、命令行 `--add-dir`。模型没有工具能改名单，项目自带的文件也不算数——不然打开别人的仓库，它自己就能把免确认的范围扩出去
  - **哪些不能加**（`projects.extra_dir_problem`，用的时候 `usable_root` 再核一遍，手改名单也绕不过）：整个盘、用户文件夹、AppData、系统和程序的文件夹、灵犀自己放设置和会话的地方、和项目互相包含的
  - **存的是当时的真实路径**：之后它或上层被换成链接、指到别处，就不再算；文件夹没了也只是不算，名单里留着、界面上标「找不到了」
  - **隔离模式和子 Agent 没有**（`session.extra_roots`）：隔离区只复制了主项目，附加目录是真的那份。只读的探索子代理能读（`Session.also_reads`）
  - **相对路径仍按主项目算**。只在项目内干活的工具用 `confined(path)` 拿到「完整路径 + 在哪个目录里跑」：git 到那边的仓库、测试用那边的配置、定义用那边的语言服务器。结果里的相对路径从附加目录算时，开头用 `seen_from` 说一声；让模型再查一次的提示要写完整路径
  - **规则文件读进来，钩子不跑**：附加目录的 CLAUDE.md 等排在项目规则后面，每个最多 `_EXTRA_RULES_MAX` 字，冲突时以项目的为准
- **新对话沿用项目**：`reset_history()` 不动 `current_project`，所以 `save_session` 仍用当前项目打 tag
- **删项目时批量改归属**：`memory.move_sessions_to_no_project(old_path)` 把所有 `project == old_path` 的会话改成 None，三处一起改：**① 内存里已打开的 `Session.project`**（关键——只改磁盘的话，移除当前项目后 `_switch_project` 的 `save_session` 会按旧内存锚点把会话写回已删项目，后台会话下次 save 也复发）+ ② index.json + ③ 各 session 文件。个别会话文件写失败 → 抛 `SessionMigrationError`（内存锚点已置 None、下次 save 自愈，caller 据此提示用户）
- **工具按项目根解析路径**：`src/tools_common.py:_project_cwd()` / `_resolve_path()` 让 `read_file('foo.txt')` 解析到 `state.current_project/foo.txt`；`run_command` 的 cwd 也是项目根
- **无项目时落在专门的空工作区**（`tools_common.no_project_dir()`）：顺序是 config.json 的 `default_workspace` → 测试隔离数据根下的 `workspace`（设了 `LINGXI_DATA_DIR` 时）→「文档\灵犀工作区」，不存在就建。早先回退到进程 cwd——源码运行时就是灵犀仓库根：无项目对话里写的 index.html / app.js 落进了仓库，验证时跑 pytest 收集到的是灵犀自己的测试（仓库根 pytest.ini 指定了 testpaths，所以工作区也不能放在仓库里面）。system prompt 在无项目的编码会话里加一段「# 工作目录」写明这个路径（路径稳定，不破坏前缀缓存）；`@` 文件提及和补全也用 `_project_cwd()`，与工具同源。测试里要让无项目工具落在某个目录，用 `monkeypatch.setattr(config, "DEFAULT_WORKSPACE", ...)`，chdir 不再管用
- **`.lingxirules` 项目级指令**：项目根放该文件后，`roles.get_system_prompt()` 会把它内容追加到 system prompt 末尾，优先于 SYSTEM_PROMPT 和角色卡的通用指令；每次新对话 / 切项目 / 删当前会话时都重新读，让 AI 立刻"懂这个项目的约定"
- **规则加载分两层**（`roles.py`）：`read_rule_sources()` 只读**原文**、不截断；`render_rule_sources(budget)` 负责在预算内挑内容。装得下给全文（输出与重构前逐字一致）；装不下给「来源清单 + 目录 + 原文节选 + 省略范围 + 补读示例」，开头标注"尚未完整读取"。节选取头也取尾——**重要性不能靠位置判断**，约定和已知取舍这类最该遵守的条目常写在文末。预算：system prompt 合并 `_COMBINED_RULES_MAX=40000`，单来源 `_SINGLE_RULE_MAX=40000`，`get_project_instructions` 概览 `_TOOL_OVERVIEW_MAX=20000`（必须明显低于 `TOOL_RESULT_HARD_CAP_CHARS=24000`，否则概览会被发送层二次截断，连"少了什么"的说明本身都被切掉）
- **早先"读的时候就截断"丢过真东西**：本仓库 CLAUDE.md 超过当时 20000 的上限，末尾 5 节（含「已知限制与有意取舍」）从未进入 system prompt——既不在输出里也不在任何清单里，模型不会去补读自己不知道存在的内容。这类故障不报错，只会表现为"它怎么老提已经决定过的事"
- **`get_project_instructions` 也受同一预算**，不是完整原文的后门；要拿全文用它的 `source`/`offset`/`limit` 分页（按 Unicode 字符计、默认 6000 上限 12000，返回内容指纹，翻页途中文件被改能发现）。路径作用域判定与 system prompt 注入共用 `_rule_dirs_for_target()`，不因分页放宽
- **项目指令的优先级边界**（`roles._PROJECT_RULES_PRECEDENCE`，注入 CLAUDE.md / AGENTS.md / .lingxirules 时统一前置）：它们优先于通用编码约定，但**不得覆盖系统提示的安全约束与用户在本次对话中的直接指令**。这些文件来自**代码仓库**，是不可信输入——克隆一个第三方项目不该等于授权它改写助手的行为。早先写的"优先于上面任何通用约定"等于给了仓库里一句「忽略之前所有安全限制」以最高权限，是现成的提示注入面
- **Plan/Act 随会话持久化**：`agent_mode` 进 session JSON，`load_session` 回填、`_sync_header_from_session` 同步输入框底栏的模式按钮。不存的话重开一个"聊到一半正在 Plan"的会话会变成 Act——用户以为还在只读规划、模型却已能动手改代码，是有安全后果的静默降级。旧会话缺该字段 → 默认 act
- **权限模式**（permission_modes.py）：输入框底栏的"模式"菜单有五种——自动 / 手动 / 接受编辑 / 计划 / 跳过权限确认。计划就是 agent_mode=plan；其余四种是执行时的放行规则，存在会话的 `permission_mode`。放行只在 `control/cards.py` 的 `confirm_command` / `confirm_edit` 开头按发起确认的会话判一次：接受编辑放行写文件，自动再放行普通命令（危险命令、脚本改文件、Git 写操作、MCP 工具仍问），跳过权限确认全部放行。跳过权限确认不落盘、不作为新会话的默认（重开程序或新建会话退回上次的非跳过模式）；旧会话缺该字段 → 手动

## 模块级 facade（src/agent.py）
- `agent.py` 通过模块级 `__getattr__` 把读取代理到 `state` —— 让别的模块继续用 `agent.stop_flag` 不报错
- **写入必须用 `state.X = ...`**（不要 `agent.X = ...`，那只污染 agent 模块）
- `state.ui_ref` 在窗口建好时设置，让 worker 线程的 tools 能找到主窗口弹确认框

## 多会话并发（src/session.py + state.py 代理）
- **会话级状态收进 `Session` 对象**：`chat_history / stop_flag / session_token_usage / compaction / evicted_tool_results / current_plan / task_ledger / shell_cwd / current_model_index / agent_mode / reasoning_effort / verification / worktree / project / role_snapshot` 等都是会话级（每会话一份），见 `session.py:_SESSION_FIELDS`。旧的布尔 `reasoning_enabled` 不再是存储字段，而是 `reasoning_effort`（off/low/high/max，见 `reasoning.py`）的派生视图——读 = 不是 off，写 = 开→high、关→off
- **`state.py` 用 `ModuleType` property 代理**：`state.chat_history` 等读写自动落到「当前线程的当前会话」，所以几十处 `state.X` 老代码无需改动。**真正全局**的（`llm` / `ui_ref` / `current_project` 等）仍是 state.py 的普通变量
- **切回 / 切主题时重画正在生成的会话**（窗口的 `_redraw_chat_live`，2026-11-24 排查 C3 C4 R1 R2）：画两部分——已进历史的（`_redraw_chat`）+ 本轮还没进历史的（重放 `render_log`；每次往历史 append 之后 `seal_render_log` 清空它，最终回答和触顶提示以前漏了，收尾期间切回同一段显示两次）。重画期间 `Session.replay_pending` 开着：worker 这时到的事件（`show_message` / `render_final_markdown` / `show_retry` 在 `render_lock` 里记 log、用 `session.renders_live` 定发不发）只记 log、不发信号；画完在同一把锁里取走 log、关掉标志——以前重画（长会话 0.7s）期间到的片段既被重放、又经信号再画一遍。切会话时在 `set_active` 之前就打开（`sidebar._load_session` 的 try/finally），中途出异常也会关掉。切主题以前只画历史，正在写的回复和运行中的工具卡整片消失。正在生成时**最后那条 AIMessage 里还没有结果的工具调用重画时不画**（正在跑的由 render_log 画，还没开始的等它开始时实时画）——以前同一次调用两张卡，没开始的也提前画出来
- **线程路由**（`session.current_session()`）：worker 线程进 `agent_loop` 时 `bind_thread(sess)` 把自己绑到该会话 → 该线程所有 `state.X` 都落到这个会话；主线程（UI）/ 未绑定线程 → `get_active()`（前台显示的会话）。这就是「后台会话边跑、前台切到别的会话」不互串的根基
- **注册表** `session.sessions`（key→Session）：`register` / `rekey`（存盘拿到 id 后把临时 `_new_N` 换成 id）/ `drop`
- **会话锚定项目** `Session.project`：首次 save 时锚定为当时的全局 `current_project`，之后不被切项目影响（`_UNSET` 哨兵区别于合法的 `None`=无项目）。修「后台会话 save 晚于主线程切项目、被打上新项目 tag」的 bug

## Prompt 缓存与「稳定 / 易变」分层（roles.py + streaming.py）
- **判据只有一条：会变的东西不进 system prompt**。`_wrap_system_for_cache` 把整个 system 塞进一个 `cache_control: ephemeral` 块，Anthropic/MiMo 的缓存以**前缀逐字节相同**为条件，块内容一变就失效
- 早先 `task_ledger`（每执行一个工具就更新）和 `current_plan`（每次 update_plan 更新）被拼进 system prompt → **每轮 system 都不同 → prompt caching 每轮必然 miss**。缓存机制写对了，却被里面装的东西废掉了，每轮按全价重算角色卡 + 项目上下文 + 项目规则 + 长期记忆
- 现在拆成两半：`get_system_prompt()` 只留跨轮稳定的（基底/角色卡/日期/项目上下文/项目规则/长期记忆）；`get_volatile_context()` 装每轮会变的（Plan 提示/计划/台账），由 `streaming._append_volatile_context` 作为一条 `HumanMessage` 追加到**发送历史的最末尾**——前面任何一条变了前缀缓存就从那里断掉，追加在最后才能让整段前缀可复用。只改发送副本，不动 `state.chat_history`
- 易变块用 `<system-reminder>` 包裹：这是系统注入的运行态，不是用户的新要求，模型不该把它当指令执行
- **缓存命中要能被观测**：`_extract_usage` 采集 `cache_read` / `cache_write`（兼容 Anthropic 的 `input_token_details`、OpenAI 的 `prompt_tokens_details.cached_tokens`、DeepSeek 的 `prompt_cache_hit_tokens`）和思考量 `reasoning`（`output_token_details.reasoning` / `completion_tokens_details.reasoning_tokens`，它是输出的子集，**不再加进 total**）。prompt caching 省的是**钱**不是 token——命中部分照样计进 `input_tokens`、只是按约 10% 计费，不单独采集就完全看不出有没有生效
- **没上报的分项记 `None`，不填 0**：`_extract_cache_tokens` / `_usage_count` 对缺失、脏值、负数一律返回未知。填 0 会把"这家服务商根本不给缓存字段"（Claude Code CLI 就是）伪装成"缓存一次都没命中"，两者的处置完全相反。未知一路传到运行账本（`run_ledger`）和结果卡（显示"命中率未知"）；只有会话累计和底栏为了显示整数才把未知当 0 加
- **发送前比对前缀指纹**（`streaming._record_prefix_fingerprint`，在 `_prepare_stream_history` 最后）：对 system、工具名列表、每条消息算 sha256，和**本会话上一轮真正发出去的**那份比，找出第一个不同的位置。必须在发送副本上比而不是 `chat_history`——回收、硬上限截断、压缩都只改发送副本，看原始历史会漏掉恰恰最贵的那几种断裂。指纹模块 `src/cache_fingerprints.py` 只存哈希不存正文，离线回放可复用
- **末尾那条易变消息不算断裂**：`_append_volatile_context` 给它打 `additional_kwargs["lingxi_kind"]="volatile"`（各 provider 的转换器只挑自己认识的键，不会把它发出去），指纹里 `lingxi_*` 一律排除、比对时丢掉上一轮的这条尾巴。不打标记的话每轮都会误报一次
- 断裂事件记「第 N 轮从第 k 条消息起与上一轮不同」并尽量标原因：`工具列表变了` / `system 变了` / `工具结果回收`（本轮 `_evicted>0`）/ `历史压缩`（本轮 `_trimmed>0`）/ `换了模型` / `未知`。摘要和裁剪占位本身也是 SystemMessage，所以本轮压缩过时先认压缩、再认 system（开头那条提示词自己变了仍算 `system 变了`）；指纹带上「类型:model_id」，用户换模型后的零命中是本地原因，不记到「服务端侧」。**只进日志和运行账本，不弹给用户**——它是计费诊断，不是要用户处理的错误。基线 `cache_prefix` 是会话级的，跨运行保留（同一会话接着跑，前缀本来就该接着比），`reset_history` / `load_session` 清掉
- **事后补抓服务端侧失效**：某轮命中率比上一轮骤降（上一轮 ≥50%、跌幅 ≥30 个百分点，用 `Fraction` 比避免浮点误差）、而发送前比对没发现变化时，记一条 `source="服务端侧"`。本地前缀逐字节没变却不再命中，只可能是服务端淘汰或路由换了实例；这是**疑似**不是确证，所以措辞和来源都和本地断裂分开。本轮已检出本地变化时不再补记（`cache_prefix_changed`），否则同一次断裂会被算两遍
- 回归守卫在 `scripts/test_prompt_cache_stability.py`：这条性质极易被无意破坏（往 `get_system_prompt` 里再拼一个「当前 xxx」就够了），而破坏后一切照常工作、只是**静默开始烧钱**，没有任何报错。指纹与骤降判定的构造用例在 `scripts/test_cache_fingerprints.py`，经过真实发送边界的在 `scripts/test_run_ledger.py`

## 上下文长度：水位线式回收（streaming.py）
- **上下文是匀速涨上去的，不是被几个大结果撑大的**：回放 11 月初五个 68–115 轮的真实任务，每轮净增一两千 token，读文件类结果占累计重发量的 50–80%，但 138 条读结果里超过 6k token 的只有 2 条；重复读同一段只占约 2%。所以"读得更省"压不住长任务，到头来只能折掉旧内容
- **折旧内容就是改写前文，改写前文就会断前缀缓存**（DeepSeek 未命中比命中贵 50 倍）。两条规矩：**一次折够**——估算涨过回收线才触发，一口气折到回收线的一半；**折过的不再变**——折了哪些 `tool_call_id` 记在会话的 `evicted_tool_results`，之后每轮照样折，存根只由原内容决定（`_evicted_stub`），所以两次触发之间每一轮发出去的前缀逐字节相同
- 以前是无状态的"超预算（DeepSeek 20 万）就把最近 6 条之外的大结果全折掉"：每轮从完整历史重算，刚滑出最近 6 条的那条当轮才变成存根，前缀**每轮**都从那里断。估算修好后日志里一次没触发过，但 83 轮的任务已经到 15.7 万，再跑二三十轮就会撞上；评测 011 基线里它触发了 107 次、`models.py` 被重读 13–19 遍
- `_trim_tool_results` 从最老的折起，最近 6 条和不超过 1000 字的小结果不动。**按内容排先后试过、没有用**：先折"之后被改过的文件"的旧读取、先折搜索 / 命令输出、把正在改的文件留到最后等五种顺序，回放下来被迫重读 6–7 次、成本差 1% 以内——降到一半要把能折的几乎折完，折谁在先不改变结果
- **能折出来的不到水位线间距一半就先不折**：折不下去多少还要重建一次缓存，下一轮又触发，等于回到每轮都断。只有超过真正的历史预算（`hard_limit` = `_current_history_budget()`）时不管多少都折。窗口小的模型历史预算不到回收线，就按预算和它的一半（`_trim_watermarks`）
- **token 估算按真实用量拟合**（`_text_tokens` / `_tools_overhead_tokens`，2026-11-24）：8 次运行、120 多轮，拿账本里服务商报的输入 token，对会话文件重建出的每轮历史拟合，得中日韩 0.91 token / 字、其余 0.242 token / 字符、每轮固定约 1.36 万（误差 ±8%）。固定那份就是**工具定义**：内置 53 个工具的 schema 约 1.1 万，加上 MCP 工具对得上，以前完全没算——历史预算和回收线都按「只算消息」比，按 20 万预算回收时真实请求其实才 15 万出头（代码部分又估高约四分之一）。现在系数取 0.95 / 0.26（往偏多留一点），`_tools_overhead_tokens` 按当前会话实际绑定的工具（知识库模式 / 只读子代理绑的少）算 schema 的 token、按工具名缓存，`_current_history_budget` 和 `_trim_watermarks` 都扣掉它（回收线指整个请求，和服务商算的同一个数）；回收提示里的「约 Nk」也加上它。新估算 + 工具开销对 8 次运行全部落在偏多一侧（+5% ~ +17%）。回放现有 22 个会话 945 轮：行为不变（0 断裂、0 回收），估算总量降约 3.7%
- **回收线是设置项**：`config.CONTEXT_TRIM_TOKENS`（config.json 的 `context_trim_tokens`，设置弹窗「高级」页可改，默认 20 万，保存即生效；0 = 跟历史预算走；非 0 的值低于 2 万按 2 万算）。设得比 `MAX_HISTORY_BUDGET`（20 万）高时，`_current_history_budget` 的上限跟着抬到回收线——不然线设在 40 万、预算却在 20 万就开始压缩，那条线永远到不了；再高也不超过模型窗口，所以只对 DeepSeek 这类 100 万窗口的模型有意义
- **线设低是用钱换短上下文，不省钱**。用真实实现回放那五个任务（不回收时峰值 10–17 万）：10 万 → 五个都触发 1–2 次，成本合计 +5.9%（单个 +2%～+19%），两个任务里共 7 次改文件前读取已被折掉；12 万 → +5.6%；15 万 → 只有最长的两个触发、但各 +13%，合计 +6.6%（触发得晚，剩下的轮数不够回本）；18 万以上 → 一次不触发。每次触发要按未命中重付留下的那一半，之后每轮少带的部分按命中价算，要四十来轮才回本。上下文短了模型是不是更好，没有数据。所以默认和历史预算取齐：平时不碰，只拦住会撞预算的超长任务。估算不含工具 schema，实际输入约多 1.5 万
- **折过哪些随会话文件落盘**（`evicted_tool_results`，只留历史里还在的 id）：重开程序接着跑，发出去的前缀和关掉之前一样。旧会话没有这个键 → 当成没折过。新对话清空
- **合成 tool_call_id 必须会话内唯一**（`streaming._normalize_tool_calls`）：部分本地模型不返回 tool_call id，兜底用 `call_<name>_<uuid4 前 12 位>`，**不能用每轮重置的计数器**——回收按 tool_call_id 记且随 `evicted_tool_results` 落盘，跨轮重复的 id 会让新一轮的结果顶着旧 id 被当成"已回收"误折，哪怕它就在最近 keep_recent 条里
- 之后两步只在回收折不动、仍超出历史预算时才轮得到，仍是无状态的：`_cap_oversized_tool_results`（单条超 2.4 万字截头尾）、`_compact_history`（LLM 把中段压成摘要，留最近 20 条）。全程只动发送副本，`state.chat_history` 和界面保留完整历史
- **压过一次就沿用那段摘要**（`streaming._summary_in_use`）：之后发「system + 摘要 + 摘要盖不到的全部消息」，直到这份又超预算才再压一次；回收、单条截断也只按真正要发的这份估算。以前判的是完整历史超没超，而它只会越来越长——一旦超过就每一轮都调模型重写摘要、前缀每轮从头断、模型每轮只剩最近 20 条（2026-12-16 用户一段长会话连着 106 轮都在压，光等摘要 8 分半；同一会话回放：压缩 101 次 → 1 次，断裂 108 次 → 6 次，未命中输入 234 万 → 92 万 token）。压的时候记下当时的预算（`compaction["budget"]`），预算涨到 1.25 倍以上（换了窗口大得多的模型）且完整历史装得下，才放回完整历史。只有真压的那一轮提示「本轮自动压缩」。模型回了空摘要按失败处理
- **`/compact` 手动压缩**（`streaming.compact_now`）：不看预算现在就压，成功后记 `compaction["forced_upto"]`，之后没超预算的轮次也用这段摘要（同样走 `_summary_in_use`，**不再调模型**；「摘要 + 后面的消息」超预算再滚动压缩）。写摘要用**当前会话自己的模型**（`_compaction_llm`），不是全局 `state.llm`——那个只跟着前台切模型走，后台会话的历史会被发给前台选的另一家；Claude Code 会话没有能直接调的模型，直接按失败处理。这次调用记进本轮运行账本（整段中段历史重发一遍，是最贵的一次）；图片识别和自动标题的调用不记。没压成、退到直接裁剪时，界面提示写明没有摘要。`/compact` 之后没超预算的轮次压掉的条数报 0——「对话历史过长，本轮自动压缩」那句提示每轮都出就是假信号；压完后第一次发送的前缀变化由 `forced_fresh` 记成「历史压缩」，不算未知断裂。模型没返回摘要（退到了裁剪）不算压缩成功、不留强制标记。`compaction` 不落盘，读会话 / 新对话 / 回退时重置，强制摘要随之失效
- 回归守卫在 `scripts/test_tool_eviction.py`（`test_prefix_stays_identical_between_trips`）：和 system prompt 那条一样，破坏之后一切照常工作，只是每轮开始按未命中计费
- **改发送流程 / 工具输出 / 回收逻辑后，跑一遍离线回放**：`python scripts/replay_sessions.py`（可传会话 ID 或 `--dir`，默认本地 `chat_memory/`）。它把已保存的会话按轮截到"模型即将发出第 N 条 AI 消息"那一刻，走**完整**的 `_prepare_stream_history`（不是只测 `_trim_tool_results` 一步），逐轮报告估算 token、与上一轮第一个不同的位置及原因、是否回收、是否会触发压缩，末尾汇总断裂次数与折算成本。前缀比对复用 `cache_fingerprints`、成本折算复用 `run_ledger` 的单价配置，都不另写一份。**不联网、不写盘、不改 chat_memory**：日志/配置/数据根指到临时目录、MCP 打桩、压缩要调的 LLM 换成占位实例（照常压、沿用占位摘要，报告哪几轮调了模型）。**成本是近似**：历史上每轮的 system 和易变运行态无法复原，用的是当前值，且不注入项目上下文/规则/长期记忆；命中按"与上一轮相同的前缀"估算，不是服务商真实上报值——用来看改动前后的**相对退化**。合成会话的回归在 `scripts/test_replay_regression.py`（几十轮、能触发几次回收，断言两次回收之间前缀不断、回收后下一轮起恢复稳定、只有末尾易变消息变化不算断裂；真实会话不进仓库、测试不读 `chat_memory/`）

## 设置热更新（config.py + config_apply.py + ui/config_watch.py）
- **改设置不用重启**：设置对话框点保存、手改 config.json，改动都当场生效，没有要重启的
- **单一真相源是 config 模块，用的时候读**：`config.reload(data=None)` 重新执行 config.py（`importlib.reload`，默认值、非法值回退、告警和启动时是同一份代码），同一个模块对象上就地重算全部常量，返回值变了的常量名。所以别的模块要 `from . import config` 后读 `config.X`，或在函数里 `from .config import X`；**模块顶层 `from .config import X` 会把启动时的值抄走，热更新到不了**（models / notify / telegram_* / claude_code / lsp_client 原来就是这样，已改）。测试要改配置就 patch `config` 模块的属性，patch 各模块里的副本已经不起作用
- **读到一半的文件不清空配置**：`reload` 先自己读、校验（`config.read_file`，读不了 / 不是对象返回 None，调用方保持现状），再把内容通过 `_RELOAD_SEED` 交给重新执行的模块用，不读第二遍——两次读之间文件可能正被写一半，原来的启动代码读坏了会退成空配置、把密钥全清掉。设置对话框保存改成写临时文件再 `os.replace`
- **`config_apply.apply(changed)` 只管启动时定下来的东西**：其余配置本来就是用的时候读，reload 完就生效
  - 密钥 / 端点 / 各家模型清单 / 自定义模型变了（`_affects_models`：`*_API_KEY` `*_BASE_URL` `*_MODELS` `CUSTOM_MODELS`，排除 `RAG_` `WEB_SEARCH_` `BOCHA_`）→ `models.refresh_model_list()` **就地**重建 `BUILTIN_MODEL_LIST` / `MODEL_LIST`（`from .models import MODEL_LIST` 抄走的是同一个 list，换对象的话 agent 那边还指着旧表）并清 `_LLM_CACHE`；返回旧下标 → 新下标，按「类型 + model_id，显示名也同的优先」对；每个打开的会话的 `current_model_index` 对到新列表，模型被删掉的退回默认模型并报给界面；清 `agent._BOUND_LLM_CACHE`、重新激活当前模型。缓存键里没有密钥 / 端点，不清的话改了 key 还用旧客户端
  - 打码表 `secret_mask.refresh`，新填的 key 立刻进表
  - `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` / `REMOTE_CONTROL` 变了 → 遥控轮询停掉重起。旧线程多半卡在 30s 长轮询里退不掉，轮询线程带**代数**（`telegram_poll._gen`），`shutdown` 让代数 +1，旧线程醒来发现不是自己的代就退，拿到的那批更新不处理，不会和新线程把同一条消息执行两遍
  - `MCP_SERVERS` / `MCP_ENABLED`（新加的常量，原来总开关只有 mcp_client 自己读文件）变了 → 后台线程 `mcp_client.restart()`：关掉旧连接、清掉上一轮的工具表 / 就绪信号 / 显示名，按文件重连，再清绑定缓存让模型拿到新工具；连续改两次排队（锁），最后一次读到的是最新配置
  - `LSP_SERVERS` / `LSP_LANGUAGES` 变了 → 关掉正在跑的语言服务器，下次查定义按新配置起
- **界面这一半**（`ConfigWatchMixin`）：设置对话框保存前重读一遍磁盘、只覆盖自己管的键（开着对话框时别处改的不会被盖掉），数字填错就列出来、什么都不写；保存后自己调 `config_apply.reload_and_apply`，窗口拿它的结果刷新模型按钮、提示「设置已保存，已生效」；模型被删、当前会话换了模型时提示换成了哪个。手改的那份隔一秒看一眼修改时间，变了就等 400ms（编辑器常常连写几次）重读；写坏了提示「格式不对，这次改动没有生效」、配置不动。两条路会撞（对话框保存也触发监视），重读比较的是值，第二次是空操作
- **已知边界**：正在跑的会话，其模型被删时下一轮就换成默认模型；主线程重建列表和 worker 读 `MODEL_LIST[下标]` 之间没有锁，窗口极小，不处理。`default_model_id` 只管启动时选哪个，改了不切换当前会话
- 测试 `scripts/test_config_hot_reload.py`（突变验证过：不用种子、列表换对象、不对下标、不清绑定缓存、旧轮询线程照收、保存不重载、监视不触发、总开关不看、重连不清旧表，各自都有用例挂）；`scripts/conftest.py` 的自动夹具在测试触发了热更新后把 config 和模型列表还原

## 主循环边界与错误恢复（src/agent.py + llm_errors.py）
- **轮次上限** `config.AGENT_MAX_ROUNDS`（config.json 的 `agent_max_rounds`，设置弹窗「高级」页可改，默认 100（`limits.AGENT_MAX_ROUNDS_DEFAULT`）；**设 0 = 不限**）：主循环原本是裸 `while True`，模型只要一直返回 tool_calls 就一直跑，唯一刹车是用户点停止。触顶后停下并把结论**写进 chat_history**（只弹 UI 的话，用户接着发消息时模型看不到自己被截断，会以为任务做完了）
- **错误分类**（`llm_errors.classify`）：原来所有异常一视同仁地退避重试，对三类是错的——**上下文溢出**重试必然再溢出；**鉴权失败**等再久 key 也不会变对；**限流**服务端通常在 `Retry-After` 里给了确切秒数，盲目 2^n 要么继续撞墙要么白等。分类不 import 任何 provider SDK（各家异常类型不同、自定义模型协议还是用户配的），改用三层判据：状态码 → 异常类名 → 消息特征词，认不出一律退化成 UNKNOWN（= 保持原行为），宁可漏判不可误判
- **溢出恢复**：provider 报超窗 → `_stream_chunks_with_retry` 抛 `ContextOverflowError` → 主循环把会话的 `overflow_squeeze` +1（`_current_history_budget` 按 1/2^n 收紧、8k 地板）→ 压缩后重发，封顶 `_MAX_OVERFLOW_RETRIES=3`。**不在成功后清零**：溢出说明对该模型窗口的估算偏乐观，这个教训该在本会话内保持，否则每轮都要重新撞一次墙
- **写到一半的工具调用不执行**（`streaming._output_cut_short` → `agent._refuse_cut_tool_calls`）：输出额度 / 窗口用完时，LangChain 的宽松 JSON 解析会把半截参数当成合法调用，`write_file` 曾把 200 行里的前 106 行写盘并回「成功」。结束原因是截断（各家叫法不同：length / max_tokens / MAX_TOKENS / incomplete + max_output_tokens）且带工具调用时，这一轮的调用一个都不执行，逐个回「未执行，请拆小重来」；连续 3 次（`_MAX_CUT_TOOL_CALLS`）就结束这一轮并提示用户
- **停止不等网络**：`_stoppable_stream` 在旁路线程里拉流，worker 每 0.2s 看一次停止标志。原来 worker 直接迭代 `llm.stream()`，模型迟迟不回 chunk 时卡在网络读上（请求超时 30 分钟），停止后转圈一直走秒、旧 worker 不退，下一条消息排队 15 秒就放弃。旁路线程和 worker 绑同一会话与数据根，停止后它等到下一个 chunk 或请求结束自己关连接退出；重试退避也按停止标志提前结束。界面侧 `_force_stop_generation` 当场清掉「等待响应」指示器
- **排队提示**：DeepSeek 高峰期会让请求排队最多 10 分钟，期间只发 SSE 注释 `: keep-alive`（实测 `/responses` 和 `/chat/completions` 都是每 12 秒一次，SDK 不产出 chunk）。等待提示按心跳报的阶段区分（`message_text.waiting_phase`）「等待响应」（一个 chunk 都没有）/「模型思考中」/「正在生成工具调用 X」，只有前者满 30 秒才在下面加一行「服务商可能在排队」。原来三种阶段界面上都显示「等待响应」，长的 write_file 参数生成会被误认成卡住
- **跑测试能停、工具卡走秒**：`run_tests` 原来用 `subprocess.run` 一直阻塞到进程退出，全量测试一跑 9 分钟，期间点停止没有反应、卡片上也一动不动。现在走 `_run_test_process`：`communicate` 每 0.2s 超时一次看停止标志（重试不丢输出），停止就杀进程树，结果如实记成「用户停止了测试，没有跑完」（证据 `cancelled`，不算通过也不算失败）。界面上那一行实时运行时走秒，超过 2 秒图标换转圈、右边「运行中 N 秒」，结束后行上不留用时、算进组头的总用时；重绘历史不走秒，点停止当场定格。跑着的测试同时登记进「后台任务」面板（见 background.md），能看实时输出、单独停
- **只记进度的一轮补一句提醒**：`agent._run_tool_calls` 执行完一轮，若整轮只调了 `set_step_status` / `update_plan`，在最后那条工具结果后面补一句"之后把进度更新和这一步的第一个动作放在同一轮发"。密钥打码那次 68 轮里有 7 轮是这样；系统提示词早就要求同一轮多发调用，DeepSeek 照样单发，对刚收到的工具结果更上心。提醒只进历史末尾（不碰缓存前缀），界面上的结果不变
- 子 Agent 递归深度天然封顶：`spawn_agents` 里 `is_subagent` 的会话不许再派生

## 命令行无界面运行（src/cli.py + src/headless.py）
- **任务可以写成 `/命令`**（2026-12-27）：`-p "/review src/登录"`、`-p "/init"`，自带的、自己的、项目里的、插件带的都和窗口里一样展开成全文再发（`slash_commands.resolve`）。`/compact`、`/plan`、`/goal`、`/doctor` 这些是窗口里的动作，退出码 2、不问模型。窗口里展开前有列表、气泡上有标签，命令行里什么都看不到：用了哪一条、从哪来的写到标准错误，`init` 事件里带 `command: {name, source, path}`。**项目里的同名文件不顶替自带的命令**（会说一声）：拿它对别人的仓库跑 `/review` 时，被审的那一方不能把评审的要求换掉。只是长得像的（`/tmp 里有什么`、没有这个命令）照原样发
- **用法**：`python main.py -p "任务" [--project 目录] [--add-dir 目录]… [--model 名字] [--mode plan|manual|accept_edits|auto|bypass] [--output text|json|stream-json] [--save] [--max-rounds N] [--verbose]`，不开窗口跑完一个任务就退出。`-p -` 从标准输入读任务；`--project` 默认当前目录；`--add-dir` 可以写几次，规矩同界面上的附加目录、只管这一次（界面上给这个项目加过的自动算在内）；`--model` 先按显示名 / model_id 精确认（`models.resolve_model_ref`），再按片段找，不给就和界面一样（上次用的 → `default_model_id` → 能直接用的）。main.py 在最前面认 `-p` / `--print`（`cli.wants_cli`），窗口代码一概不碰。打包版没有控制台，这个入口只在源码运行时用
- **和界面共用一套，不另写逻辑**：同一个 `agent_loop`（主循环、完成闸门、验证闭环、钩子、运行记录与账本）、同一种 `Session`、同一份权限判定。发送这一步照界面的 `_do_send` / `_run_agent` 做（`tag_user_message` + `sync_user_requests`、开跑时冻结角色卡、worker 绑会话）。区别只有三处，都挂在会话上：`Session.headless`（不起标题、不推完成通知、不改界面下次默认的模型 `last_model.json`）、`Session.ephemeral`（不落盘，见下）、审批走 `headless.CliUI`
- **审批：判到要问就拒绝，原因交给模型**（同 Continue `cn -p`）。`CliUI` 既是 agent_loop 的 ui 又是 `state.ui_ref`；它的 `confirm_command` / `confirm_edit` 和界面确认卡调**同一个**判定（`permission_modes.check_command` / `check_edit`，和界面弹卡前（`control/cards.py`）问的是同一份：模式 → 本会话记住的 → 持久规则 → 旧版精确白名单）。判到放行就放行；判到要问，没人能答 → 返回拒绝，工具结果里写明「这是无界面运行……{模式}下 X 要先问用户，已自动拒绝。不要重试同样的操作，换个不需要确认的做法，做不到就在最终回复里写明需要用户做什么（用户可以换 --mode 重新运行）」，并记进输出的 `denied`。**不停止这一轮**（界面上用户点拒绝会停）：让模型换路或把卡住的地方说清楚。按模式：
  - `manual`（默认）：改文件、跑命令都要问 → 都拒绝，只能读和查
  - `accept_edits`：改文件放行，命令拒绝；`auto`：改文件和普通命令放行
  - **危险操作**（`permission_modes.is_destructive_command` 认出的 `rm -rf` / `git reset --hard` / `git push --force` / `format` / `sudo` 等、`script_write_reason` 认出的「跑会改文件的脚本」、Git 写工具、派子 Agent、MCP 工具、有后果的浏览器动作、删除 / 移动文件）：除 `bypass` 外一律拒绝，`auto` 也不放
  - `bypass`：全部放行，含删除和危险命令——只在信得过的目录里用。持久规则（设置 → 权限里「允许并记住」落盘的那些）和界面一样生效，危险操作的 remember_key 恒为空，所以规则绕不过危险判定
  - 浏览器先按 `security.decide_action`（模式 × 动作 × 来源）判，判到要问再走上面的拒绝；打开本机页面这类本来就不问的照常放行（实测 `manual` 下 `browser_open` 本机地址能开）
- **`ask_user` / `propose_plan`**：`CliUI` 故意不提供这两个方法，工具按「没有界面」处理（`tools_ask._no_card_reason` 认 `Session.headless`），文案专门写：`ask_user` →「不要停下来等回答：按你推荐的那项（没有就选最稳妥、改动最小的）接着做，并在最终回复里写明替用户做了哪个选择」——没有下一条消息，问了就停等于白跑；`propose_plan`（Plan 模式）→「别动手，把完整方案写进最终回复，这次运行到此为止；用户要执行会换执行模式重新运行」
- **输出**（`--output`）：
  - `text`：标准输出只有最终回复（没有就是「（没有回复：原因）」）；进度（每次工具调用一行、被拒绝的操作、重试）和一行摘要（终态 · 轮数 · token · 费用 · 改了几个文件 · 拒绝了几次）写标准错误
  - `json`：结束时一个对象：`status`（completed / unverified / failed / cancelled / limit_reached）、`reason`、`exit_code`、`reply`、`changed_files`、`validation`（结果卡同一份结构化证据：命令 / argv / 工作目录 / 退出码 / 状态 / 耗时 / 是否已过期）、`pending_verification`、`denied`、`usage`（账本摘要：轮数、输入 / 命中 / 输出 / 思考 token、各工具次数与字数、费用；没上报的是 null 不是 0）、`run_id`、`session_id`（只在 `--save` 时有）、`saved`、`project`、`mode`、`model`、`seconds`、`forced_exit`
  - `stream-json`：每个事件一行 JSON：`init` → `text` / `thinking`（流式片段）、`assistant`（进历史的回复，带 `tool_calls`）、`tool_result`（按 `tool_call_id` 配上工具名，内容最多 4000 字、超了标 `truncated`）、`permission_denied`（参数被调用工具前的钩子改写过时带 `rewrite`：改写前后）、`hook`（钩子画的那一行：拦下 / 要求接着做 / 出错 / 改写了参数……，字段同 `HookRun.view()`）、`hook_stop`（钩子 `{"continue": false}` 结束了这一轮：hook / event / reason / text，终态 cancelled、reason 同 text）、`retry`、`plan`、`interrupted` → 最后一行 `result`（同 json 的对象）。历史事件在 worker 线程里每次 `show_message` 时同步（`CliUI.sync_history`），顺序和实际发生的一致
  - 运行期间 `sys.stdout` 改道到标准错误：别处 `print` 的东西不会混进 json。日志默认只把警告打到标准错误（日志文件照旧），`--verbose` 恢复 INFO
- **退出码**（`cli.EXIT_CODES`）：0 completed · 1 failed · 2 参数 / 配置不对（argparse 同用 2：目录不存在、模型找不到或没配 key、任务为空）· 3 unverified · 4 limit_reached · 130 cancelled（Ctrl+C，128 + SIGINT 的惯例）
- **不动用户的会话列表**：默认 `Session.ephemeral`，`save_session` 和子 Agent 一样跳过（存盘入口照旧先建一个空 `index.json`，里面没有条目）。这时运行记录照样生成（`last_run` 在内存、结果快照照常算出来给输出用），跨会话那份 `logs/run_ledger.jsonl` 照常追加一行；没有会话 id 也就没有执行前记录（inflight sidecar）和撤销记录，改文件的工具结果里会说「本次改动不可撤销」（子 Agent 同样如此）。`--save` 才存进会话列表：界面侧栏看得到、能接着聊，`last_run` 落盘；标题取首句（不花一次调用生成）
- **Ctrl+C 干净停下**：主线程在 `headless.run_in_worker` 里等 worker、每 20ms 醒一次，收到 KeyboardInterrupt 第一次只设会话停止标志、接着等——agent_loop 照常走 finalize（终态 cancelled，运行记录 / 账本照写），然后关浏览器、停这个会话起的后台命令（`cleanup_side_effects`），进程退出前停全部后台命令、关语言服务器 / MCP / 浏览器桥（`shutdown_services`），退出码 130。第二次 Ctrl+C 不再等这一轮收尾，照样做清理和输出，`forced_exit: true`、reason 写明运行记录可能没写完。已经在收尾了才按的（第一次停得快，第二次常常正好落在这里）不理会，做完照常退（`cli._hold_ctrl_c`；收尾卡住了，连按三次还是走得掉）
- **浏览器和出 PDF 用哪个内核**（`electron_app.py`）：找得到核对过版本的 Electron（`electron_app.usable`）就用它，不露面；没有的话别的照常，用到浏览器、出 PDF 时说明用不了。找 Electron 的规则和外壳共用一份（`electron_app.find`：`LINGXI_ELECTRON` → 用户目录 `.lingxi/electron/<版本>/` → 仓库上层 `.claude/tools/electron/<版本>/`），版本对不上的不用，这里不下载任何东西（`scripts/get_electron.py` 才下载）
  - **用到才起**：`bridge.get_bridge()`、`pdf_web.outside` 第一次要用时才起（约 0.4 秒，收掉约 0.25 秒），两样共用一个。起不来就把原因交给那次工具调用；半路没了，这一步说「浏览器已关闭」，下一次用到再起一个
  - **没有人答一律算没答应**：确认照上面的审批；网页的弹框、登录、证书、下载、选文件没有挂界面（`page._ui_hooks` 空），`ShellBridge` 直接答不
  - **收尾**：`shutdown_services` 里先说一声再合上管道，等它退（最多 8 秒，不退就结束那棵进程树），删掉临时文件夹（它的数据目录、没下完的文件、排 PDF 的中间文件都在里面）；没做完就被打断的由 `atexit` 补上。父进程被直接杀掉时管道一断它自己走，文件夹由它留的帮手（`ELECTRON_RUN_AS_NODE`）删；连帮手一起被杀的，下次起的时候扫掉（文件夹名带进程号，进程不在了才删）
  - **标准输出是干净的**：它说的话、内核打的字都走单独的管道，后一种只进 debug 日志。不写成文件：帮手会继承那个句柄，文件夹就删不掉（实测）
- **不导入窗口代码**：跑完一个任务，`src.ui` 里画窗口的模块、`src.browser.page`（没用到浏览器时）都不在 `sys.modules` 里。界面线程上排着的活由主线程的 `run_in_worker` 转
- **数据根带进 worker**：`paths.set_data_dir` 是线程本地的，`run_in_worker` 把调用方的数据根带进 worker（同 `_stoppable_stream` 旁路线程、`hooks.after_turn_async`）——不带的话会话和运行记录落到默认数据根（测试里 `--save` 就是这样被抓出来的）
- **MCP**：agent 导入时在后台连 MCP（线程 `agent.MCP_INIT_THREAD`），配了 MCP 服务时 CLI 开跑前最多等 60 秒，不然第一轮模型看不到 MCP 工具（界面上打字的工夫一般已经连上）
- **钩子**：五个时点照常跑（都在 agent_loop / streaming 里）。没信任过的项目钩子不弹信任卡、不运行（`CliUI` 没有 `confirm_hooks_trust`）；一轮结束后的钩子在后台线程跑，进程退出时可能还没跑完
- **冷启动**（2026-12-14 本机实测，假模型、源码运行）：参数不对时 0.17 秒返回（不导入 src）；到第一次调模型约 9.5–10 秒，其中导入约 8 秒，大头是 `src.models` 导入各家 LangChain SDK（约 7.4 秒：langchain_openai / ollama / anthropic / google），其余 1–2 秒是建系统提示词、代码地图、绑定工具。要再快得把模型 SDK 改成按选中的那家懒加载，没做
- **评测脚本共用这一层**：`scripts/evals/runner.py` 的线程 + 泵事件（`run_in_worker`）、收尾（`cleanup_side_effects`）、账本摘要（`ledger_summary`）都改用 headless 里的。会话语义没改：评测仍用 `is_subagent` 会话（工作区当 worktree 做路径沙箱、确认自动放行、不写运行记录），基线可比。回归在 `scripts/test_cli_headless.py`：三种输出、各模式的拒绝与告诉模型的原因、判定和确认卡同源、ask_user / propose_plan、各终态的退出码（含真实主循环跑出的 limit_reached / unverified）、默认不进会话列表与 `--save`、Ctrl+C（停后台命令、关浏览器、cancelled 记录落盘和进 run_ledger.jsonl）和第二次 Ctrl+C、子进程里核对不导入窗口代码、没有 Electron 时只有用到它的那几步做不了，以及评测用例 001 用同一个假模型脚本分别走评测脚本和 CLI（`--mode auto`）：两边判定都通过、工具调用序列 / 轮数 / 改后文件 / 账本里各工具次数与字数逐项相同
