# MCP 客户端集成

## 是什么
MCP（Model Context Protocol）让灵犀连接**外部工具 server**（filesystem / fetch / context7 等），把远程工具给 AI 用。代码在 `src/mcp_client.py`。**没装 `mcp` 包 / 没配 `mcp_servers` 时整段静默跳过**（零回归）。默认**按需加载**：远程工具不直接进工具表，模型要用时先查说明、再转发调用（见下）。

## 配置
`config.json` 的 `mcp_servers`（dict，key = server 名）：
- `transport`：`stdio`（command + args，如 `npx -y @modelcontextprotocol/server-memory`）、`sse`（url）、`streamable_http`（url）；代码里还认 `auto`（先试 Streamable HTTP，失败退回 SSE）。
- `load`：`"on_demand"`（默认）或 `"always"`；`description` 是按需目录里那一行说明。
- 开关：`mcp_enabled: false` 整体关掉；单个 server 写 `"enabled": false`（或别家客户端常用的 `"disabled": true`）就不连它。
- 不用密钥的远程服务连得快（不起 npx），例如 DeepWiki（问任意 GitHub 仓库）、Kiwi 机票。

## 核心难点：同步 agent × 异步 SDK
mcp SDK 是 asyncio 异步的，灵犀的 agent 主循环是同步的。桥接方案：
1. 起**一个常驻后台守护线程跑 asyncio event loop**（`_background_thread`）。
2. 每个 server 一个常驻协程 `_server_loop`：在协程里进入 `AsyncExitStack`（transport + `ClientSession`），`list_tools()` 拉回工具后 `await _shutdown_event.wait()` 挂住保活。
3. **绝不能把 session 交出去后退出上下文**：上下文一退，连接就断。所以协程必须挂在上下文里，直到关机。
4. 工具调用从 agent 线程走 `run_coroutine_threadsafe(session.call_tool(...), loop)` 投进 loop：每 0.3 秒分片等一次结果、顺便查 `stop_flag`（用户点停止能立刻生效），最长 120 秒超时。

## 致命坑（已避开）
**不要在 loop 自己的线程上，对同一个 loop 用 `run_coroutine_threadsafe().result()`——会自死锁**（在 loop 线程里同步等 loop 里的任务，而任务永远等不到这个线程让出）。所以 `_build_mcp_tools` 是纯同步的：只读 `_server_loop` 提前缓存好的 `_server_tools`。

## 按需加载（2026-12-02）
- **问题**：工具说明每次请求都整份带上。实测 6 个服务 22 个工具共 10,177 token（kiwi 2980、12306 2313、huggingface 2079、context7 1404、microsoft-learn 1077、deepwiki 322）。
- **做法**：按需服务的工具不进工具表；系统提示里只列一行目录（`catalog_text`：名字 + 配置的 description，`roles.get_system_prompt` 拼进去）；工具表里加两个**固定的转发工具**：
  - `describe_mcp_tools(server)`：返回这个服务的工具名、说明、原始参数结构（去掉 `$schema`）。
  - `call_mcp_tool(server, tool, arguments)`：按 server + 原名找到包装好的工具并调用；参数不对就回「哪个参数错在哪」+ 参数结构，让模型改了再调。
- `"load": "always"` 的服务工具照旧直接进工具表；全是常驻服务时不加转发工具。
- **效果**：每次请求只带 485 token（转发工具 279 + 目录 206），用到哪个服务才多一次查说明（313–3498 token）。
- **工具表一直是那一份**：目录只看配置（`init_mcp` 一开始记下的 `_configured`），**连没连上都不变**。服务晚连上、或用到才往工具表里加工具，都会改请求前缀、让后面整段对话的提示缓存失效。
- `build_all_tools()` 是发出去的那份，`get_tool_map()` 是能执行的那份（多了按需服务的包装工具，历史里直接调过的也认得）。前缀指纹按发出去的那份算（`streaming._bound_tools`）——以前用 `get_tool_map` 算，按需服务一连上就报一次**假的前缀断裂**。

## 工具包装（`_wrap_mcp_tool`）
- 工具名 `mcp_{server}_{tool}`（非法字符换成 `_`，防撞内置工具）；同一 server 里清洗后撞名的加数字后缀，不让后者悄悄覆盖前者。`metadata` 里存 server、原名、原始说明和参数结构，供 describe 原样给模型看。
- 逐个包装，**一个出错只跳过它并记日志**：异常冒到守护线程会让整个 loop 退出，已连上的 server 一起断。
- 调用前剔除值为 None 的参数（pydantic 给可选字段填的 None 发给 server 会被当错误类型校验）；结果 `is_error` 时返回「MCP 工具报错：…」，不然模型会把报错文字当正常结果。

## 版本兼容与报错信息
- `requirements` 是 `mcp>=1.9`。1.x 字段是驼峰（`inputSchema` / `isError`），2.x 是下划线（`input_schema` / `is_error`），统一走 `_field` 两种都认。
- Streamable HTTP：mcp 2.x 叫 `streamable_http_client`、返回 2 个值，1.x 叫 `streamablehttp_client`、返回 3 个，`_connect_http` 两个都认。锁定的 2.3.0 里只有新名，以前只认旧名时**远程 MCP 全连不上**。
- **记录连接失败原因**（`_server_errors`）：缺 url / 缺 command / 找不到启动命令 / 连接失败的异常。stdio 启动前先查命令存不存在，免得只看到一句 `[WinError 2]`。describe / call 时把「没配置 / 没连上（原因）/ 还在启动」直接告诉模型，不然它只知道「没有」。

## 安全确认
- MCP 工具能干任意事，**执行前一律确认**，「自动」模式也要问（`KIND_MCP`），只有「跳过权限确认」放行。
- **子 Agent 只能调声明了只读的 MCP 工具**：子 Agent 的确认是自动放行的，改文件没问题（它在自己的 worktree 里），但 MCP 工具不在隔离里、调一下就作用于真实数据。所以只放行 server 在工具注解里写了 `readOnlyHint: true` 的（这是 server 的自述，没写 / 写错都算没声明，宁可少放），其余拒绝、让它交回主会话确认。
- **完全没有确认界面时默认拒绝**，和写盘同一个口径（`tools._no_ui_refusal`）；以前这种情况不问直接调。
- 判断「这次实际会调哪个 MCP 工具」统一用 `mcp_client.forwarded_tool_name`：直接调 `mcp_*` 就是它自己；`call_mcp_tool` 能找到工具且 arguments 是对象时，按**真实工具**算——确认卡显示真实工具名和它的参数，「记住」只记这一个工具，本地改动追踪也按它。转发找不到工具时什么都不调、也不问。
- 以前「记住」从确认文案取第一个词，记住一个 MCP 工具等于以后所有 MCP 工具都不再问——现在按工具名记。
- Plan 模式下 MCP 工具当写工具拦截；`describe_mcp_tools` 只读本地已拉到的说明，进 Plan 只读白名单、可并行。

## 生命周期
- 启动时 `agent.py` 起后台线程调 `init_mcp()`，工具就绪后清 `_BOUND_LLM_CACHE`，让下次 stream 重新 `bind_tools`。
- 设置里改了 `mcp_servers` / `mcp_enabled`，由设置热更新（`config_apply`）在后台 `mcp_client.restart()` 重连。
- 关窗时 `main.py` 调 `shutdown()`。

## 打包注意
`lingxi.spec` 用 `collect_submodules('mcp')` + `collect_data_files('jsonschema_specifications')`——mcp 是懒导入 + 带数据文件，PyInstaller 的静态分析抓不到，不显式收集会打包后缺文件。

## 面试可讲点
- 「同步世界接入异步生态」：常驻 loop 线程 + 保活协程 + 线程安全投递，把异步 SDK 封装成同步可用的能力，并且优雅降级。
- 「按需加载」是工具多了以后的上下文成本问题：把每次都付的 1 万 token 变成用到才付；同时**工具表保持不变**，不为省 token 打断提示缓存——两种成本要一起算。
