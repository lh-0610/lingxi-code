"""worker 线程 → 界面线程：要画什么、要问什么都从这里排过来（loop.Signal）。"""
from ..loop import Object, Signal


class SignalBridge(Object):
    append_signal = Signal(str, str)       # (text, tag)
    remove_thinking = Signal()
    update_thinking = Signal(str)          # 更新等待指示器文
    render_md = Signal(str)                # 渲染 Markdown 替换最后的纯文
    show_retry = Signal(str)               # 显示重试按钮 + 错误信息
    # (finished_session, worker_token) 完成生成的会话对象 + 该 worker 的身份令牌。
    # 带令牌是必须的：旧 worker 的迟到 finished 不能把新一轮正在用的按钮恢复成可发送。
    finished = Signal(object, object)
    # (来源 Session, run_id, 结果快照 dict) —— B06 结果卡。快照与可变 Session 状态隔离，
    # 排队期间下一轮改了状态也不会让这条信号读到新数据。
    run_result = Signal(object, str, object)
    token_usage = Signal(dict, dict)   # (session_usage, round_usage)
    sessions_refresh = Signal()        # 异步标题生成完后刷新侧栏会话列表
    note = Signal(str)                         # 后台线程干完一件事，弹一句提示
    relist = Signal(str)                       # 后台线程改了设置里哪张列表的东西，开着就重列
    session_search_done = Signal(str, object)  # 跨会话搜索 worker 完成：(查询词, 结果列表)
    # 让 worker 线程能阻塞式请求 UI 弹确认框：发 (命令文本, 用于回传结果的 dict,
    # threading.Event)。槽运行在 UI 主线程，问完用户后写 dict + 唤醒 Event
    confirm_request = Signal(str, object, object)
    # edit_file 之前弹 diff 预览：发 (path, diff_text, result_dict, event)
    edit_confirm_request = Signal(str, str, object, object)
    # ask_user 弹选择卡：发 (整理好的问题列表, 回传答案的 dict, event)
    ask_user_request = Signal(object, object, object)
    # propose_plan 弹「方案好了」卡：发 ({title, plan, mode}, 回传结果的 dict, event)
    plan_request = Signal(object, object, object)
    hooks_trust_request = Signal(object, object, object)   # 项目钩子要不要信任（payload, holder, done）
    # /compact 在后台线程里压完：(会话, (压掉几条, 压前 token, 压后 token) 或异常)
    slash_compact_done = Signal(object, object)
    remote_submit = Signal(str)        # Telegram 遥控消息注入（跨线程 → 主线程）
    # 手机端点完确认后，让主线程隐藏可能还挂着的 PC 确认卡（仅 UI，result/done 已由远程写好）
    dismiss_confirm = Signal()
    show_plan = Signal(object, object)  # (来源 Session, list[{text,status}])
    kb_status = Signal(str, str, bool)  # 知识库重建进度：(状态键 ok/stale/error, 文本, 是否已结束)
    # 知识库状态读取结果（后台线程读 index_status → 主线程）：(请求序号, kb 目录, 结果 dict 或异常文本)
    kb_status_read = Signal(int, str, object)
