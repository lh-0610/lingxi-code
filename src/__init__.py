"""灵犀 Code - 核心模块包（专注代码助手；语音/图片生成/视频生成已移除）

包结构：
- paths      路径常量 + 日志初始化
- config     config.json 加载
- state      运行期可变全局状态（当前模型、对话历史、停止标志等）
- models     MODEL_LIST + _create_llm + 视觉能力判断
- roles      角色卡加载与系统提示词合并
- memory     对话历史 JSON 序列化与会话管理
- projects   项目（工作区）注册 + 当前项目持久化
- images     图片 content block 跨协议格式归一化（图片输入/视觉）
- claude_code Claude Code CLI 子进程模式
- streaming  全流式调用（_stream_with_tools）+ 工具执行
- agent      主循环 agent_loop + switch_model + 启动初始化
- tools      LangChain 工具集合（read_file / edit_file / run_command 等）
- control    界面的规则：能不能发、要不要排队、卡上写什么（不碰怎么画）
- shell      窗口在 Python 这边的样子（app.ShellApp）；真窗口在 electron/，界面页在 web/
- ui         窗口的各部分，和网页来回的消息（web_protocol）
"""

__version__ = "1.0.0"

