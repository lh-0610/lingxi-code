"""控制逻辑要界面提供的能力（src/control/ 的唯一出口）。

控制逻辑只说「提示这句话」「把发送键换成停止」「过 100 毫秒再叫我」，怎么画、用什么定时器由
界面自己定。窗口的实现是 src/ui/control_host.py；测试里的假界面见 scripts/test_chat_control.py。

除了 `ControlUI.post`，所有方法都只在界面线程调用。会话、图片、队列条目都是 src/ 里现成的数据，
不为界面另包一层；结果卡（card）对控制逻辑是个不透明的把手，见 `ControlUI.show_result_card`。
"""
from abc import ABC, abstractmethod

# worker 线程（或遥控线程）推给界面线程的事件：名字 → 参数，以及界面线程收到后该做什么。
# 顺序必须和推的顺序一致：「finished」要排在这一轮最后一段正文后面。
EVENTS = {
    "message": "(text, tag) → messages.append(text, tag)",
    "thinking": "(text) → 改「等待响应」那一行的字",
    "thinking_removed": "() → 收掉「等待响应」",
    "retry": "(error_msg) → 画报错和重试按钮",
    "token_usage": "(session_usage, round_usage) → 底栏用量，文字用 usage_text.token_usage_text",
    "sessions_changed": "() → 重新列会话",
    "sessions_found": "(text, results) → ChatControl.on_session_search_done",
    "note": "(text) → toast(text, 3500)：后台线程干完一件事说一声",
    "plan": "(sess, items) → ChatControl.on_plan_update",
    "run_result": "(sess, run_id, snapshot) → ChatControl.on_run_result",
    "finished": "(sess, token) → ChatControl.on_finished_sess",
    "remote_input": "(text) → ChatControl.on_remote_submit",
    # 等用户点的卡（cards.py）：worker 停在 done.wait() 上，界面线程交给 cards.request(种类, 请求, holder, done)
    "card_command": "(command, holder, done) → cards.request(\"command\", (command,), …)",
    "card_edit": "(path, diff_text, holder, done) → cards.request(\"edit\", (path, diff_text), …)",
    "card_ask": "(questions, holder, done) → cards.request(\"ask\", (questions,), …)",
    "card_plan": "({title, plan, mode}, holder, done) → cards.request(\"plan\", (payload,), …)",
    "card_hooks_trust": "(payload, holder, done) → cards.request(\"hooks_trust\", (payload,), …)",
    "card_decided": "() → cards.dismiss_decided：手机上决出了一张，收掉它",
}


class MessagesUI(ABC):
    """消息区。append 的 text / tag 沿用现有的渲染协议（user_label、tool_tag、recovery_note……）。"""

    @abstractmethod
    def append(self, text, tag): ...

    @abstractmethod
    def append_user_text(self, text): ...

    @abstractmethod
    def append_user_command(self, label, text):
        """斜杠命令：气泡里放小标签，text 是展开后的全文。"""

    @abstractmethod
    def append_user_images(self, images):
        """刚发送的图片：[(本地路径, base64), …]。"""

    @abstractmethod
    def append_history_image(self, data: bytes):
        """历史里的图片：原始文件内容。"""

    @abstractmethod
    def add_user_actions(self, index):
        """给刚画的用户气泡挂编辑 / 回退 / 分叉；index 是它在 chat_history 里的下标。"""

    @abstractmethod
    def render_markdown(self, text):
        """重放本轮已经写完、还没进历史的一段回复。"""

    @abstractmethod
    def append_history_reply(self, text, copyable):
        """历史里的一段回复。copyable=False：后面紧跟工具卡的过渡回复，不挂复制按钮。"""

    @abstractmethod
    def plan_step(self, items):
        """计划到了这一步：当前步骤换了就插一个步骤分段。"""

    @abstractmethod
    def clear(self): ...

    @abstractmethod
    def replaying(self):
        """上下文管理器：里面画的是历史（不起秒表、一次排版）。"""

    @abstractmethod
    def collapse_answered(self):
        """已经答完的最后一轮收起过程。"""

    @abstractmethod
    def show_empty_state(self): ...

    @abstractmethod
    def hide_empty_state(self): ...

    @abstractmethod
    def scroll_to_bottom(self): ...

    @abstractmethod
    def run_stopped(self):
        """用户点了停止，worker 可能还在收尾：不再等响应，工具卡停表。"""

    @abstractmethod
    def run_ended(self):
        """这一轮真正结束：用时定格，开着的思考 / 工具卡收尾。"""


class ControlUI(ABC):
    messages: MessagesUI

    # ── 时间和线程 ──

    @abstractmethod
    def later(self, ms, fn):
        """ms 毫秒后在界面线程调一次 fn；界面没了就不调。不许阻塞着等。"""

    @abstractmethod
    def post(self, event, *args):
        """任何线程都能调：把 EVENTS 里的一件事交给界面线程，按调用顺序处理。"""

    @property
    @abstractmethod
    def agent_ui(self):
        """交给模型循环（agent.agent_loop）的那个对象：show_message、确认卡等都找它要。"""

    # ── 提示、按钮、列表 ──

    @abstractmethod
    def toast(self, text, ms=1500): ...

    @abstractmethod
    def set_send_button(self, state):
        """"stop"（在跑）/ "enabled"（有东西可发）/ "disabled"。"""

    @abstractmethod
    def refresh_sessions(self): ...

    @abstractmethod
    def refresh_undo_button(self): ...

    @abstractmethod
    def refresh_role(self):
        """换了角色卡，顶栏的角色按钮跟上。"""

    @abstractmethod
    def sync_header(self):
        """前台换了会话，或者它的模型 / 模式被改了：顶栏、底栏和侧栏上半截跟上。"""

    @abstractmethod
    def refresh_project(self):
        """前台会话的项目、隔离区变了，显示跟上。"""

    @abstractmethod
    def refresh_usage(self):
        """底栏的 Token 用量换成前台会话的累计。"""

    @abstractmethod
    def reset_view(self):
        """换会话前，清掉只对上一个会话有意义的画面状态（消息区、计划面板、放大的浏览器……）。"""

    # ── 侧栏 ──

    @abstractmethod
    def sync_workspace(self):
        """「编码 / 知识库」的选中态、知识库卡片跟上前台会话。"""

    @abstractmethod
    def refresh_kb(self):
        """重新读一遍知识库索引的状态，画到卡片上。"""

    @abstractmethod
    def clear_search_box(self):
        """清空侧栏搜索框里的字，不触发搜索。"""

    @abstractmethod
    def ask_export_file(self, name):
        """问导出到哪。返回完整路径；取消是空串。"""

    def ask_session_title(self, old):
        """改名的输入框：返回新标题，取消返回 None。"""

    @abstractmethod
    def confirm_delete_session(self, name) -> bool:
        """删了找不回来：危险确认，默认是取消。"""

    @abstractmethod
    def confirm_remove_project(self, name, path) -> bool: ...

    @abstractmethod
    def notify_finished(self, sess):
        """这个会话的一轮跑完了：用户不在灵犀前面就说一声。"""

    # ── 定时任务 ──

    @abstractmethod
    def notify_schedule(self, sess, ok, text):
        """一个定时任务跑完了 / 没跑成（sess 是它的会话，没跑起来是 None）：用户在灵犀前面就短提示一下，不在就弹通知。"""

    @abstractmethod
    def notify_missed(self, names):
        """有定时任务错过了、现在又不好问：用户不在灵犀前面就弹通知，窗口出来再问。每看一眼都会叫，同一批只弹一次。"""

    @abstractmethod
    def can_ask(self) -> bool:
        """现在能不能弹一个不是用户自己点出来的框：窗口露着、没有别的弹窗和等着点的卡。"""

    @abstractmethod
    def ask_missed(self, rows) -> bool:
        """这几个错过了，要不要现在补跑。None：没人能点（页面没了），不算问过。"""

    @abstractmethod
    def schedules_changed(self):
        """定时任务的结果、下一次变了：设置里那一页开着就重列。"""

    @abstractmethod
    def sync_mode(self):
        """当前会话的权限模式被改了（批准了方案），底栏的模式按钮跟上。"""

    # ── 等用户点的卡 ──

    @abstractmethod
    def show_card(self, card):
        """画出这张卡（cards.Card），画什么用 card_view.describe(card)。画不出来就抛异常：会按没同意处理。
        用户填的随时写回 card.form，切走再回来照着它画。"""

    @abstractmethod
    def hide_card(self, card):
        """收起这张卡。它已经决出、被放掉或停靠走了，之后的点击都不算。"""

    @abstractmethod
    def notify_waiting(self, sess, kind, detail):
        """这个会话在等用户（kind：confirm / ask）：用户不在灵犀前面就说一声。"""

    @abstractmethod
    def bring_to_front(self):
        """要用户点卡了：把窗口叫到前面。"""

    @abstractmethod
    def release_cards(self, sess):
        """停掉这个会话：显示着的和停靠在它身上的卡都放掉（cards.release_all、release_docked），等于没同意。
        worker 停在卡上等用户，不放掉它看不到停止标志。"""

    # ── 输入框 ──

    @property
    @abstractmethod
    def has_input(self) -> bool:
        """有字、有引用或有图。"""

    @abstractmethod
    def compose_text(self) -> str:
        """引用卡 + 打的字，拼成要发的那份文字。"""

    @abstractmethod
    def pending_images(self) -> list:
        """待发送的图片 [(路径, base64), …] 的一份拷贝。"""

    @abstractmethod
    def clear_command(self):
        """内置命令执行完：清掉打的字。"""

    @abstractmethod
    def clear_input(self):
        """文字、引用、图片都已发出或入队：全部清空，发送键跟着变（在跑就是停止）。"""

    @abstractmethod
    def discard_sent(self, clear_text, images):
        """等了一阵才发出去的那份：clear_text 时清文字和引用，图片逐个去掉、后加的留着。"""

    @abstractmethod
    def is_compacting(self, sess) -> bool: ...

    @abstractmethod
    def run_builtin(self, name, args) -> bool:
        """执行内置斜杠命令；没执行（比如正在干活不能压缩）返回 False。"""

    # ── 任务面板、排队面板 ──

    @abstractmethod
    def render_plan(self, items) -> bool:
        """画当前会话的计划；步骤标题和上次画的不一样（是份新计划）返回 True。"""

    @abstractmethod
    def open_task_panel(self, titles):
        """收到新计划：面板收着就临时打开，不改用户的选择。"""

    @abstractmethod
    def refresh_task_panel(self): ...

    @abstractmethod
    def show_queue(self, queue): ...

    # ── 结果卡和它引出的对话框 ──

    # 消息区里已经画过结果卡的 run_id（跟着消息区一起清空）
    shown_result_run_id: str

    @abstractmethod
    def show_result_card(self, view):
        """画结果卡，按钮接到 ChatControl.on_result_*。「继续任务」把卡一起传回来，控制逻辑只用它的
        view、set_continue_busy(busy)、mark_continued()；卡已经随重画没了时这两个方法抛 RuntimeError。"""

    @abstractmethod
    def open_file(self, path, work_dir):
        """在右侧看这个文件此刻的差异（只读）。"""

    @abstractmethod
    def files_opened(self):
        """一批文件开完了：面板对齐一次。"""

    @abstractmethod
    def show_text(self, title, text): ...

    @abstractmethod
    def warn(self, title, text, detail="", detail_label=""): ...

    @abstractmethod
    def fail(self, title, text, detail=""):
        """报错：detail 是可以复制的原始错误。"""

    @abstractmethod
    def choose(self, title, text, actions, bullets):
        """几个出口选一个。actions：[(key, 文案, "primary" | "secondary" | "text"), …]；关掉返回 None。"""

    @abstractmethod
    def pick_directory(self, title) -> str: ...

    @abstractmethod
    def confirm_relocate(self, why, path) -> bool:
        """认不出是不是同一个项目：问用户仍要改到 path 吗。"""

    @abstractmethod
    def copy_text(self, text): ...
