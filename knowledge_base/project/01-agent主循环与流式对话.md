# Agent 主循环与流式对话

## Agent 主循环长什么样
核心在 `src/agent.py:agent_loop`(本体是 `_agent_loop_body`)。它是一个手写的 ReAct 式循环,不用 LangChain 的高层 AgentExecutor(可控性更强)。每一轮分四步:

```
取样 _stream_round   → 全流式调用,累加 AIMessageChunk(content + tool_call_chunks)
解析                 → 去掉内联 <think>,拿到正文和 tool_calls
执行 _run_tool_calls → 逐个执行工具,结果作为 ToolMessage 追加进历史;失败时 _maybe_inject_repair 注入修复提示
闸门 _completion_gate → 没有工具调用、想结束时核对验证义务;有缺口就催一次再跑一轮
```

关键点:`state.llm_with_tools.stream(history)` 返回 `AIMessageChunk`,用 `+` 运算符可以自动累加 content 和 tool_call_chunks——LangChain 重载了 chunk 的加法,把分片的工具调用参数拼成完整 JSON。

**终态契约**:`agent_loop` 返回不可变的 `AgentResult(status, reason)`,status 只有 `completed / failed / cancelled / unverified / limit_reached` 五种。"线程跑完了""工具返回了""任务做完了"是三件不同的事,评测和结果卡都看这个状态,不凭"文件改了"断言成功。

## 为什么手写循环而不用 AgentExecutor
- 需要在循环的每个缝里插手:流式渲染、工具执行前的确认卡、Plan 模式拦写工具、修复提示注入、完成闸门、上下文回收与压缩、溢出后收紧重发。这些在高层封装里很难做。
- 面试可讲点:"我实现的是可中断、可确认、带完成闸门、出错会分类处理的 agent loop,而不是黑盒 executor。"

## 一轮里的几个小设计
- **只读工具并行**:同一轮里全是只读无副作用的工具时(`streaming._can_parallel`),先并行 invoke 取结果,再按原顺序串行渲染、追加 ToolMessage,保证顺序不乱;混进写类 / 要确认的工具就全部串行。
- **声明要调工具却没给可执行的调用**(结束原因是 tool_calls,但工具名缺失或不存在):不再当成"连接中断"整轮失败,而是补一条提示请模型重发一次(`_ask_to_redo_tool_call`,每次运行只给一次机会)。
- **空回复分两种报**(`_empty_reply_result`):输出额度用尽(`max_tokens` / `length`,常是思考把额度吃光)和真空流(服务端 / 代理 idle 超时)提示不同,不一律甩锅"连接被中断"。
- **只记进度的一轮补一句提醒**:整轮只调了 `set_step_status` / `update_plan`,就在最后那条工具结果后补一句"把进度更新和下一步动作放在同一轮发"。提醒只进历史末尾,不碰缓存前缀。

## 刹车:轮次上限
- `config.AGENT_MAX_ROUNDS`(设置「高级」页可改,默认 100,**0 = 不限**)。原来是裸 `while True`,模型一直返回 tool_calls 就一直跑。
- 触顶时把结论**写进 chat_history** 而不只弹 UI——否则用户接着发消息,模型看不到自己被截断,会以为做完了。
- 跑满不等于打转:`_repeating_tool_call` 看最近 15 次调用里有没有完全相同的调用反复出现(只读类 3 次、其它 4 次),有才说"像是卡住了",否则说"还没做完,可以点继续任务"。

## 错误分类与重试(`src/llm_errors.py`)
原来所有异常一视同仁地指数退避重试,对三类是错的:上下文溢出重试必然再溢出;鉴权失败等多久 key 也不会变对;限流时服务端常在 `Retry-After` 里给了确切秒数。
- `classify` 分成 限流 / 上下文溢出 / 鉴权 / 瞬时错误 / 其余 4xx / 未知。**不 import 任何 provider SDK**,按 状态码 → 异常类名 → 消息特征词 三层判,认不出就是 UNKNOWN(保持原来的退避重试),宁可漏判不可误判。
- `retry_plan`:鉴权、溢出、其余 4xx、配置不全直接不重试;限流按 `Retry-After`(单次封顶 60 秒,防服务端给出离谱的数把界面挂死);其它按 2^n 退避,最多 `STREAM_RETRY_ATTEMPTS = 3` 次。
- **已经吐过 chunk 就不重试**(`_stream_chunks_with_retry`):界面上已经显示了半截回复,重试会让内容重复。
- 给用户看的是中文白话(`describe`),服务商英文原文只进日志。

## 上下文溢出恢复
provider 报超窗 → 抛 `ContextOverflowError` → 主循环把会话的 `overflow_squeeze` +1,`_current_history_budget` 按 1/2^n 收紧(8k 地板)→ 压缩后重发,最多 `_MAX_OVERFLOW_RETRIES = 3` 次。**成功后不清零**:溢出说明对这个模型窗口的估算偏乐观,这个教训在本会话内保持,否则每轮都要重新撞一次墙。

## 停止不等网络
`streaming._stoppable_stream` 在旁路线程里拉流,worker 每 0.2 秒看一次停止标志。原来 worker 直接迭代 `llm.stream()`,模型迟迟不回 chunk 时卡在网络读上,停止后转圈一直走秒、旧 worker 不退。旁路线程和 worker 绑同一个会话和数据根,停止后它等到下一个 chunk 或请求结束自己关连接退出;重试退避也按停止标志提前结束。

## 流式处理(`src/streaming.py`)
- `_prepare_stream_history`:发送前整理历史——重渲染 system、尾部追加易变运行态、工具结果回收 / 硬上限 / 压缩、补齐 tool_use 配对、比对前缀指纹(见 08、14 篇)。全程只改发送副本。
- `_handle_stream_chunk`:处理单个 chunk,分离正文、思考、工具调用分片。
- `_stream_with_tools`:串起来的主流程;`_execute_tool` 负责实际调用工具。
- **排队提示**:DeepSeek 高峰期请求会排队,期间只发 SSE 心跳注释、不出 chunk。等待指示器区分「等待响应」/「模型思考中」/「正在生成工具调用 X」,只有前者满 30 秒才加一行"服务商可能在排队",免得长参数生成被误认成卡住。

## 思考过程(reasoning)
- **统一解析**:`<think>...</think>`、`reasoning_content` 字段、Anthropic `thinking` block、Responses 的 `reasoning` 块,统一显示成可折叠的紫色思考块。
- **思考强度档位**(`src/reasoning.py`):会话字段 `reasoning_effort` 存 `off / low / high / max`,旧的布尔 `reasoning_enabled` 只是它的派生视图。`supported_efforts()` 按模型类型给能力:Responses 协议(含自定义 protocol=responses)分四档,Ollama 只能开关,其余类型不给档位——各家字段不一,宁可不显示也不乱猜字段。
- **DeepSeek 思考要原文回传**(`responses_reasoning.py`):DeepSeek 的 Responses 端点把思考原文按一种 langchain-openai 不认的事件流出来,拼出来的思考块是空的。灵犀每轮尾部有一条运行态 user 消息,这时 DeepSeek 只认我们回传的思考——空块等于模型看不到上一轮想过什么、每轮从头再想。修法是给 langchain 的流事件转换函数包一层,只补它丢掉的那一种事件。实测同一个 4 步任务:空块时后面每轮思考 238–1295 token,带原文后 0–13 token。
- 踩坑经验:判断思考有没有接上要**直接测模型记不记得**(让它在思考里想个数、下一轮交出来),别看 token 用量——没有尾部 user 消息时服务端会自己接回去,用量看不出差别。

## Markdown 渲染的坑
- 流式过程中显示纯文本,完成后用 `markdown` 库一次性转 HTML 替换。
- **QTextBrowser 不支持 `<style>` 标签**,所有样式必须 inline。
- QTextBrowser 对 `<div margin>` / `<p padding>` 支持差,要给消息按钮留垂直空白得用**表格 spacer**——HTML 邮件时代的老套路最稳。

## Claude Code 模式(特殊分支)
选中"Claude Code"模型时不走 LangChain,而是 `subprocess.Popen` 调本地 `claude -p --output-format stream-json`,解析 `assistant` / `user` / `result` 事件。permission-mode 映射 Plan/Act。已知限制:print 模式不支持图片输入(UI 明确提示而非静默丢弃);它的外部验收灵犀核实不了,即使 CLI 报 success 也只返回 `unverified`;知识库模式下直接拒绝(CLI 用不了知识库检索)。

## 命令确认的线程模型
- worker 线程要弹确认卡时,通过 `confirm_request = Signal(str, object, object)` 投递到主线程,UI 显示内联确认卡,worker `done.wait()` **无限等待**用户点完(`src/ui/confirm_bars.py:confirm_command`)。
- 不会永远挂住:用户点停止(`ui/send.py:_force_stop_generation`)或真正退出程序时,调 `_release_pending_confirm` 把结果置为"拒绝"并唤醒 worker,agent 按拒绝优雅结束这一轮。点窗口 × 默认只收进托盘,等你确认的请求原样留着。
- 会话级白名单(`Session.command_prefix_allowlist`)让"允许并记住"的同类命令秒过,跨会话的那层存在 `permission_rules.py`;危险命令(`rm -rf` / `format` / `sudo` 等)和会写文件的脚本每次必问、不给"记住"——否则模型写个脚本批量改文件就绕过了逐处确认。

## 面试可讲点
"主循环本身很短,难的是边界:什么时候停(轮次上限、停止标志、完成闸门)、出错怎么分(溢出压缩重发、鉴权不重试、限流按 Retry-After),以及每一步都只改发送副本、不污染真实历史。"
