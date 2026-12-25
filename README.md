# 灵犀 Code

> **Windows 原生 AI 编码助手** —— Agent 工具调用 · 写盘确认闸门 · 改完自检的验证闭环 · RAG 知识库 · MCP · worktree 隔离的并行子 Agent · 侧栏浏览器 · Word / Excel / PPT / PDF 读写。任意模型可切。

<!-- 演示 GIF / 截图位 —— 用 ScreenToGif 录一段 20s 的"发消息 → AI 规划 → 工具调用确认卡 → 改代码 → 自动校验" 放这里，效果比文字强 10 倍 -->

## 为什么不用现有工具？

只想聊天 → [chatbox](https://github.com/Bin-Huang/chatbox) / [NextChat](https://github.com/ChatGPTNextWeb/NextChat) / [lobe-chat](https://github.com/lobehub/lobe-chat) 更成熟。

灵犀 Code 做的是**别的项目通常只覆盖其中一两块**的组合：

| 同类项目 | 灵犀 Code 的不同 |
|---|---|
| 多模型 chat（Electron / Web） | 也是 Electron 外壳 + React 界面，但干活的是本机的 **Python 后台**：读写文件、跑命令、操作侧栏浏览器，界面只负责画，能不能放行都由后台定 |
| 纯聊天 App | **完整 Agent 工具调用**（文件 / 命令 / 代码导航 / 跑测试）；写盘/命令执行前**输入框上方弹内联确认卡**，松紧由五种权限模式决定 |
| Cursor / Cline（绑定某家模型） | **模型无关**：MiMo / Qwen / DeepSeek-V4 / Claude / 自定义 OpenAI·Anthropic 协议任意切；含改完自检的**验证闭环** + LSP 代码导航 |
| OpenAI / Claude 海外模型 | MiMo / Qwen / DeepSeek-V4 思考块解析 / 本地 **Claude Code CLI** 子进程模式 |

如果你**只**想要其中一项，用更专业的工具更好；如果想要**所有这些**装在一起、Windows 原生、能本地跑，灵犀 Code 是个还行的选择。

> 仓库附一份角色卡模板（`roles/example.md`），照着填就能用，也可换成任意 SillyTavern 风格的 .md。

## 功能一览

### 对话核心
- **多模型切换**：MiMo / Qwen / Claude / DeepSeek / 本地 Ollama / 本地 Claude Code CLI，**还可在设置里自填任意 OpenAI / Anthropic 兼容的自定义模型**
- **多模态**：支持图片输入（自动切到视觉模型 / 多模态模型）
- **工具调用**：文件读写、命令执行、代码导航等。**run_command 执行前在输入框上方弹内联确认卡**（含命令预览 + 1/2/3 数字快捷键 + Esc 取消），危险命令（`rm -rf` / `format` / `sudo` / `drop table` 等）不给"记住"选项。**确认卡无超时**（睡一觉回来还在等你）；**拒绝时可附一句文字反馈**（如"换 async 写法"），AI 据此调整重做，留空则直接停止后续重试
- **会话历史**：自动保存、侧边栏切换、智能生成标题
- **多会话并发**：多个对话能**同时在后台跑**，切走不中断、切回自动重放本轮输出；每个会话的模型 / Plan-Act 模式 / 命令白名单各自独立互不干扰
- **思考过程显示**：折叠/展开模型的 reasoning 内容
- **Token 用量统计**：实时显示每轮和会话累计用量
- **prompt caching + system prompt 拆分**：长指令按需注入，Anthropic/MiMo 走 `cache_control` 省 token

### 编码能力
- **`edit_file` 智能容错替换**：改大文件局部，比全量覆盖安全省 token；**写盘前弹蓝色 diff 预览卡**让你审改动。**分层匹配 L1-L4**(精确 → 行尾空白 → 缩进重对齐 → difflib 模糊),模型缩进风格不一致、tab/空格混用都能自动修正;实在匹配不上时**返回最接近片段+行号让模型自纠重试**——弱模型也能稳定改文件
- **`search_files` 跨文件正则搜索**（ripgrep 风格，忽略噪声目录）+ `read_file` 行号分页
- **任务计划面板**：≥3 步的任务，AI 先用 `update_plan` 列出完整步骤、之后用 `set_step_status` **按序号增量推进状态**（不重发整份、计划面板不漂移），**聊天区右上角浮层实时显示进度**（待办空心圆 / 进行中 loading / 完成勾选），长任务不漏步（对标 Codex / Claude Code）
- **并行工具调用**：同一轮里多个只读工具（读文件 / 搜索 / 导航）并行执行，多文件场景明显提速
- **LSP 代码导航**：`find_definition` 跳转定义、`find_references` 找全部引用，优先用语言服务器（pyright/pylsp，懂作用域/import/继承）→ 自动降级 jedi → 退回正则搜，比纯文本搜索准
- **自我校验闭环**：`edit_file` / `write_file` 成功后自动跑 ruff（正确性）/ mypy（类型，抓臆造 API/参数错）/ 语法检查，把发现的问题**追加进同一条工具返回**，模型当轮就去修（不用你提醒）；长任务还有**上下文管理**（任务台账 + 按模型预算 + 大工具结果回收，长对话不丢"改过哪些文件/跑过什么测试"）
- **更多编码工具**：`run_tests`（pytest）/ `check_code`（静态检查）/ `apply_patch`（多文件补丁，写入失败回滚）/ `git_diff`·`git_log`·`git_status`（只读）+ `git_stage`·`git_commit`·`git_push`·`create_pr`（git 写，**执行前强制弹确认卡、不强推**）/ `fetch_url`·`web_search`（联网查资料）/ `http_request`（调接口，每次都问）
- **五种权限模式**（底栏切换，每个会话各自记着）：

  | 模式 | 改文件 | 跑命令 |
  |---|---|---|
  | 计划 | 不能 | 不能（只调研、给方案，批准后接着做） |
  | 手动（默认） | 问 | 问 |
  | 接受编辑 | 放行 | 问 |
  | 自动 | 放行 | 按规则判断，危险命令、Git 写操作、MCP 工具仍会问 |
  | 跳过权限确认 | 放行 | 放行 |

- **钩子**：改完文件后、执行命令前、一轮结束后等时机自动跑你写的脚本，事件名和 Claude Code / Codex 一致；项目自带的钩子第一次要你点头才运行
- **斜杠命令**：输入框开头打 `/` 弹列表，可以把常用提示存成自己的或项目的命令（`.lingxi/commands`）
- ↶ **撤销**：edit/write/append 写盘前自动备份原始内容（file_history），顶栏一键撤销 AI 最近一次文件修改；文件之后又被改过则拒绝覆盖，不碰 Git 暂存区和 stash
- **隔离模式（Git worktree）**：顶栏一键把 AI 的改动关进独立 worktree，主项目零影响；满意点「恢复」把改动合并回主项目（AI 在隔离区里 commit 过的也算），冲突时保留 worktree 不污染主项目。需 git 项目
- **并行子 Agent**：任务能拆成 3 个以上【相互独立、改不同文件】的子任务时，`spawn_agents` 派生多个子 Agent，各自在独立 worktree 并行写代码，仅成功完成且未取消的子任务自动合并；失败或未验证时保留隔离区（有依赖 / 改同一文件的不并行，退回顺序执行）
- **`.lingxirules` 项目级指令**：项目根放一个文件写项目约定，自动注入、优先级最高

### 侧栏浏览器
- 模型和你看同一个页面：它能打开网址、读页面、点击、输入、拖拽、截图、看控制台报错，改完前端自己看效果；登录、验证码这类由你在同一个面板里接手
- 点「删除」「提交订单」这类有后果的操作每次都问；本机 dev server 默认放行，公网网站第一次要你同意

### 办公文档
- `query_table` 用 SQL 查 Excel / CSV / SQLite 数据库：筛选、汇总、几张表对着查，几十万行也行，不用写脚本；合计行、不是数字的格这些会说清楚怎么算的
- `read_file` 直接读 Excel / Word / PPT / PDF；Markdown 一步生成 Word、PPT、PDF，也能改已有的 Excel / Word / PPT（保留原来的格式）
- `fill_template` 照 Word / PPT 模板填内容，Excel 里一行出一份（通知书、合同、工资条）；`write_document` 也能照公司模板的版面写
- **专门的子 Agent**：一份 `.md` 写清谁、什么时候用、能用哪些工具，派活时点名；自带「审查代码」「查安全」（打 `/review`、`/security-review` 直接叫），Claude Code 的 `.claude/agents` 也能用
- **操作手册（Skills）**：把一套做法存成 `SKILL.md`，同类任务自动照着做；自带审合同、做表格、做 PPT，Claude Code 的 skill 也能用
- 改 Word 可以留痕：改动用修订标出来，在 Word 里逐条接受或拒绝；能加批注、回复批注、重做目录（审合同、改稿子）
- `edit_pdf` 合并、拆分、抽页、旋转 PDF；Word、PPT、Excel、照片可以直接拼进来或转成 PDF

### 命令行（不开窗口）
- `python main.py -p "修好失败的测试" --project D:\repo --mode accept_edits --output json`：跑完就退出，退出码说明结果，适合放进脚本

### MCP 客户端（可选）
- **连外部 MCP server**（filesystem / fetch / context7 文档 / memory 等），远程工具自动注入、跟内置工具一样被 AI 调用，**不改一行代码就能扩展能力**
- config.json 配 `mcp_servers`，支持 stdio / SSE / streamable_http；没装 `mcp` 包则静默跳过

### 长期记忆（跨会话）
- **角色"天生记得"你**：AI 用 `remember` 存下你的个人信息/偏好/项目约定，新对话自动注入 system prompt，开口就记得（`forget` 删除）
- 原子写 + 损坏/瞬时错误区分，珍贵记忆抗崩溃

### 项目（工作区）
- **多项目管理**：把不同的工作目录加为项目，会话按项目分组显示
- **附加目录**：前端、后端分在两个文件夹时，把另一个也加进来（点输入框下面的项目名 → 附加目录），里面的文件和项目里的一样能改、能撤销、能看改动
- **启动自动恢复**：上次激活的项目下次打开继续在那
- **输入框下方实时显示当前项目路径**，点击弹切换菜单
- **新对话沿用当前项目**：在 A 项目点+新对话 → 仍在 A；切到 B → 新对话归 B
- **所有文件工具自动用项目根作为相对路径基准**（`read_file`、`run_command` 等）
- **`.lingxirules` 项目级指令**：项目根放一个 `.lingxirules` 文件（纯文本 / md），里面写项目约定（"测试用 pytest"、"格式化用 black"、"提交信息用 conventional commits"），新对话时自动注入 system prompt 末尾，优先级**高于**默认指令
- **移除项目时把它的会话批量改为"无项目"**，不会残留游离记录

### 角色卡
- **Markdown 系统提示词**：放进角色卡目录即可加载（设置 → 打开角色卡目录；安装版在 `%APPDATA%\灵犀\roles`，升级不会动它）
- 内置一份角色卡模板（`roles/example.md`），照着结构填写即可
- 启动时自动恢复上次激活的角色

### 系统托盘
- 点 × 只**收进系统托盘**（同 Codex），对话和命令在后台照常跑；托盘**单击**唤起窗口，**右键菜单**（打开对话 / 退出）
- 只有托盘右键「退出」才真正退出；还有对话或后台命令在跑时先确认（默认按钮是取消，误点不会杀任务）
- 唤起时**保留最大化/全屏状态**（不会缩回默认尺寸）

> 桌面宠物（GIF 立绘 / 动画）已移除——本应用专注代码助手，娱乐属性以后另开独立应用。

### 远程通知 / 手机遥控（Telegram，可选）
- **PC → 手机推送**：任务完成 / 报错 / 等待确认时推到你的 Telegram（分级 + 节流去重），完整回复分段发回不截断
- **手机 → PC 遥控**：手机发消息让灵犀干活，三档安全分级（`chat_only` 纯对话 / `safe_readonly` 只读代码且敏感文件黑名单 / `unrestricted` 不设防），白名单 chat_id 锁死、回调按 `from.id` 校验
- **手机审批操作**：run_command / edit_file / MCP 的确认同步推手机 inline 按钮（允许 / 拒绝 / 记住同类），人离开电脑也能远程批；PC 卡与手机按钮**先点先到**，杜绝双重执行
- 配 `notify` / `remote_control`（含 `telegram_confirm`）开启；不配则整段静默跳过

### 系统级
- **设置弹窗**：所有 API 密钥、模型、自定义模型等可视化编辑
- **退出确认**：从托盘退出时如果还有任务在跑，先问一句
- **高 DPI 锐利渲染**

## 支持的对话模型

| 名称 | 类型 | 模型 ID | 支持图片 |
|------|------|---------|---------|
| MiMo V2.5 Pro | mimo | mimo-v2.5-pro | 否 |
| MiMo V2.5 | mimo | mimo-v2.5 | 是 |
| MiMo V2 Pro | mimo | mimo-v2-pro | 否 |
| MiMo V2 Omni | mimo | mimo-v2-omni | 是 |
| Claude Code | claude-code | claude (本地 CLI) | 否 |
| Qwen3.5 本地 | ollama | qwen3.5:latest | 否 |
| Qwen3.5-Plus 云端 | cloud | qwen3.5-plus | 否 |
| Qwen-Max / Plus / Turbo | cloud | qwen-* | 否 |
| Claude Sonnet 4 API | anthropic | claude-sonnet-4-20250514 | 是 |
| Claude Haiku 3.5 API | anthropic | claude-3-5-haiku-20241022 | 是 |
| DeepSeek V4 Flash / Pro | deepseek | deepseek-v4-* | 否 |
| 自定义模型 | custom | config.json `custom_models` 自填（OpenAI/Anthropic 协议） | 看配置 |

## 快速开始

### 1. 安装 Python 依赖

```bash
# 推荐：按 requirements.lock 里验证过的版本一次装齐（含下面的可选依赖）
pip install -r requirements.txt -c requirements.lock

# 或者只装主程序依赖，可选功能按需补装（同样建议带上 -c requirements.lock）
pip install -c requirements.lock langchain langchain-ollama langchain-openai langchain-anthropic langchain-google-genai pypdfium2 markdown requests pillow numpy chromadb

# MCP 客户端依赖（可选，没装则 MCP 功能静默跳过）
pip install mcp

# 代码导航依赖（可选，装语言服务器走 LSP 最准 → 没有退 jedi → 都没有退回 search_files）
pip install jedi python-lsp-server   # 或 pip install pyright（需 Node）
```

### 2. 下载界面用的 Electron（只要一次）

```bash
python scripts/get_electron.py
```

从 Electron 官方发布页下载（约 140 MB），核对过校验值才解开，放在用户目录的 `.lingxi/electron/` 里。用安装包装的不用做这一步。

### 3. 填一个模型的 API Key

**最省事的方式**：先直接启动（见第 5 步）。没填 key 时主界面会提示「还没有可用模型」并给一个
**「打开设置」按钮** → 在设置面板里填你手头某个模型的 key → 保存，立即生效，不用重启。
**不必填全**，只填你有的那一个就够用（没填的模型切过去才会提示，不影响别的）。

> 嫌点界面麻烦也可以手动：`cp config.example.json config.json`，在 `config.json` 里填 key（运行中改了也会自动重新读取）。

### 4. （可选）启动 Ollama

```bash
ollama serve
ollama pull qwen3.5:latest
```

### 5. 运行

```bash
python main.py
```

预期：弹出主聊天窗口。**首次没填 key 时**会显示「填个 API key 就能开始」引导 + 「打开设置」按钮，照着填完就能用。点 × 会问收进系统托盘还是退出（可以记住选择；收进托盘后点图标再唤起）。

### 6.（可选）配置 MCP 工具扩展

MCP（Model Context Protocol）让灵犀连接**外部工具服务器**，把它们的工具（读写文件 / 抓网页 / 查文档 / GitHub 等）动态加进 AI 的工具箱，**不改一行代码就能扩展能力**。

> **MCP 是高级可选功能，默认关闭。** 不配它灵犀照常用（内置工具已覆盖日常）。MCP 跟 Claude Desktop / Cursor / Cline 同款协议，门槛也一样：**stdio 类型的 server 需要你的机器装 [Node.js](https://nodejs.org/)**。

**配置步骤：**

1. **装 Node.js**（用 stdio 类型 server 才需要；SSE 类型不用）：[nodejs.org](https://nodejs.org/) 下载装好，确认 `npx -v` 能用

2. **在设置里开启 MCP**：主界面 → 设置（齿轮）→ MCP 区域 → 勾选「启用 MCP」

3. **编辑 `config.json` 的 `mcp_servers`**，加你要的 server。两种类型：

   > **config.json 在哪？**
   > - 源码运行：项目根目录 `config.json`
   > - 打包 exe 版：`%APPDATA%\灵犀\config.json`（即 `C:\Users\你\AppData\Roaming\灵犀\`）
   > - **最快**：设置弹窗左下角点「config」按钮，直接打开它所在目录


   ```jsonc
   "mcp_enabled": true,
   "mcp_servers": {
     // stdio 类型：本地拉起 server 子进程，需要 Node.js
     "filesystem": {
       "transport": "stdio",
       "command": "npx",
       "args": ["-y", "@modelcontextprotocol/server-filesystem", "D:/你的目录"],
       "env": {}
     },
     // sse 类型：连一个已经在运行的 HTTP 服务，不需要 Node.js
     "context7": {
       "transport": "sse",
       "url": "http://localhost:8010/sse"
     }
   }
   ```

4. **保存后自动连接**，不用重启。日志（`%APPDATA%\灵犀\logs\` 或项目 `logs/`）里搜 `[MCP]`，看到这个就是连上了：
   ```
   [MCP] filesystem: 已连接，N 个工具: [...]
   [MCP] 共注册 N 个远程工具: [mcp_filesystem_xxx, ...]
   ```

5. **用**：跟 AI 说人话触发，比如「列一下 D:/你的目录 下的文件」，AI 会调 `mcp_filesystem_*` 工具（调用前弹确认卡）。

**常见问题：**

| 现象 | 原因 / 解决 |
|---|---|
| `[MCP] xxx: Connection closed` + 手动跑报 `Cannot find module 'ajv'` | npx 缓存损坏（npm 通病）。删 `%LOCALAPPDATA%\npm-cache\_npx` 后重试 |
| `[MCP] xxx: 启动失败` | 先**手动**在终端跑那条 `npx ...` 命令看真实报错（路径不存在 / 缺 token / 没装 Node） |
| stdio server 路径无效 | filesystem 的目录参数必须是**真实存在**的路径 |
| 想临时关掉 MCP | 设置里取消勾选「启用 MCP」（或 config.json 设 `"mcp_enabled": false`） |
| 只关某一个 server | config.json 里该 server 设 `"enabled": false`（或 `"disabled": true`）；日志会写「已在配置里关掉，不启动」 |

> stdio server 第一次 `npx -y` 会联网下载包，慢一点正常；之后走缓存就快了。

## 文件结构

```
main.py               主入口（起外壳；-p 走命令行）
src/                  主代码：对话主循环、工具、模型、会话、权限、验证、MCP、子 Agent ……
src/control/          界面的规则：能不能发、要不要先问、卡上写什么
src/ui/  src/shell/   窗口在 Python 这边的一半
electron/             外壳：窗口、托盘、侧栏浏览器的网页
web/                  界面页（React + TypeScript）
src/browser/          侧栏浏览器的工具
src/rag/              知识库
scripts/              测试、评测和维护脚本
roles/                角色卡（example.md 是模板）
docs/architecture/    架构文档
installer/            安装程序（Inno Setup）和打包脚本
config.example.json   配置模板，复制成 config.json 使用
chat_memory/  logs/   运行时生成：会话、记忆、设置；日志
```

每个模块做什么见 [docs/architecture/overview.md](docs/architecture/overview.md)。

## 使用说明

### 文本聊天

1. 输入框输入文字 → Enter 发送（Shift+Enter 换行）
2. 顶栏下拉切换模型
3. 部分模型支持"思考模式"开关

### 图片输入

- 拖拽图片到聊天窗口 / 点击输入框左下角的「+」 / Ctrl+V 粘贴截图
- 应用会自动切到支持视觉的模型（如 MiMo V2 Omni / Claude）

### 系统托盘

| 操作 | 反应 |
|------|------|
| 关闭主窗口（× / Alt+F4） | 收进系统托盘、后台常驻（不退出，第一次会冒气泡提示） |
| 托盘单击 | 唤起主对话窗口（保留最大化/全屏状态） |
| 托盘右键 | 菜单（打开对话 / 退出）；还有任务在跑时「退出」先确认 |

### 角色卡

- 切换角色：主界面 → 角色按钮 → 选一张；要加新的，放进角色卡目录（设置 → 打开角色卡目录）
- 自定义：把 SillyTavern 的 Character Card V2 json 的 `description / personality / mes_example` 整理成 .md 放进去

## 配置项详解（`config.json`）

```json
{
  "ollama_base_url":          "http://127.0.0.1:11434",
  "qwen_api_key":             "sk-...",
  "anthropic_api_key":        "sk-ant-...",
  "mimo_api_key":             "tp-...",
  "deepseek_api_key":         "sk-...",
  "google_api_key":           "AIza...",

  "custom_models": [
    {
      "name": "我的私有模型", "model_id": "xxx",
      "api_key": "sk-...", "base_url": "https://.../v1",
      "protocol": "openai", "supports_vision": false, "supports_thinking": false
    }
  ],
  "mcp_enabled":              true,
  "mcp_servers": {
    "filesystem": { "transport": "stdio", "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "D:/你的真实目录"] },
    "context7":   { "transport": "sse", "url": "http://localhost:8010/sse" }
  },

  "web_search_api_key":       "tvly-...",
  "auto_check_after_edit":    true
}
```

## 内置工具

| 用途 | 工具 |
|------|------|
| 读和搜 | `read_file` `read_files` `read_image` `window_screenshot` `list_directory` `search_in_file` `search_files` |
| 代码导航 | `code_map` `find_definition` `find_references` `rename_symbol` `related_files` `find_tests`（语言服务器优先，没有就退 jedi，再退文本搜索） |
| 省上下文 | `explore`（派只读子代理去查一个问题）`run_code`（一轮里连着读、搜，只交回结果） |
| 改文件 | `edit_file`（分层容错匹配）`apply_patch`（多文件，失败回滚）`write_file` `append_file` `notebook_edit` `notebook_run` |
| 文件操作 | `delete_path` `move_path` `copy_path` `make_directory` |
| 办公文档 | `write_excel` `edit_excel` `write_document` `edit_document` `fill_template` `edit_pdf` |
| 命令 | `run_command`（默认 5 分钟超时，`background=True` 转后台）`read_background_output` `send_input` `list_background_commands` `stop_background_command` |
| 检查 | `run_tests`（自动认 pytest / npm / Maven / Gradle / go / cargo / dotnet）`check_code` |
| Git | `git_diff` `git_log` `git_status` `git_stage` `git_unstage` `git_commit` `git_switch` `git_push`（不强推） `create_pr` `read_pr` |
| 子 Agent | `spawn_agents` `agent_status` `message_agent` `stop_agent` |
| 计划和沟通 | `update_plan` `set_step_status` `propose_plan` `ask_user` `notify_user` |
| 联网 | `web_search` `fetch_url` |
| 侧栏浏览器 | `browser_open` `browser_snapshot` `browser_find` `browser_read_text` `browser_click` `browser_type` `browser_fill_form` `browser_steps` `browser_press_key` `browser_scroll` `browser_screenshot` `browser_console` 等 |
| 记忆和知识 | `remember` `forget` `search_knowledge` `get_project_instructions` |

改文件和跑命令要不要先问，由当前的权限模式决定；写盘前都会备份，可以在顶栏撤销。

> 另外接外部 MCP server 后，远程工具以 `mcp_{server}_{tool}` 形式自动加入（调用前弹确认卡）。

## 打包

先装好 PyInstaller 和 Inno Setup 6，再一条命令打包并做安装程序：

```bash
python -m pip install pyinstaller
winget install JRSoftware.InnoSetup
python installer/build.py
```

- `dist/LingxiCode-Setup-<版本>.exe`：安装程序。默认装到当前用户（`%LOCALAPPDATA%\Programs\灵犀Code`），不用管理员权限；装完有开始菜单入口和可选的桌面快捷方式，「设置 → 应用」里能卸载。配置和会话存在 `%APPDATA%\灵犀`，覆盖升级和卸载都不会动它们
- `dist/灵犀Code/`：Electron 外壳 + PyInstaller 打出的后台（`灵犀Code.exe` + `backend/`），安装程序装的就是它，也可以直接打 zip 发。要先跑过上面的 `python scripts/get_electron.py`
- 版本号取 `src/__init__.py` 的 `__version__`
- 安装程序没做代码签名：第一次运行时 Windows 会提示「已保护你的电脑」，点「更多信息 → 仍要运行」
- 项目目录如果被沙箱工具（比如 Codex）打了低完整性标签（`icacls` 能看到 `Low Mandatory Level`），`dist/` 里的 exe 会以低权限运行，安装程序报「无法创建目录 …\Temp\is-….tmp，拒绝访问」：把安装程序复制到别处（比如桌面）再运行

## 已知约束

- **Python 3.14** 环境：旧版 LangChain API（如 `ConversationBufferMemory`）不可用，主程序已绕开
- `config.json` 含 API 密钥，**已加入 `.gitignore`**，不要提交
- MiMo 模型通过 Anthropic 兼容接口调用

## License

[MIT](LICENSE)：可以自由使用、修改和分发（包括商用），保留版权声明即可。

## 致谢

- [LangChain](https://github.com/langchain-ai/langchain)
- [Electron](https://www.electronjs.org/)
- [React](https://react.dev/)

## 作者寄语

我本身是 Java 开发，对 Python 其实并不算熟。这个项目 99% 的代码，都是在 Claude Code 和 GPT 的帮助下写出来的。

这个项目最初是根据我个人的开发习惯和使用需求做出来的。它不一定适合所有人，但对我来说，它是一次把想法变成真实工具的尝试。

很庆幸自己生活在这个时代，可以借助 AI 把脑子里的想法一点点做成真正能用的作品。

接下来，我会继续完善这个项目，让它在一次次迭代中变得更稳定、更好用，也更接近我心中理想的 AI 助手。
