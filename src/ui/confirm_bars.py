"""edit_file / run_command 内联确认条（mixin for ChatUI）。

从 chat_window.py 抽出来的两个对称子系统：

- run_command 确认条：worker 线程要执行命令时弹卡片让用户允许/拒绝，配套
  危险命令正则、base 命令前缀白名单
- edit_file diff 预览条：worker 线程要改文件时弹 diff 让用户审，配套路径白名单

两者都是 Signal → 主线程弹卡 → worker `done.wait()` 同步等待 的模式。

手机遥控模式下，同时把确认推到 Telegram inline 按钮（双向确认，先点先到）。

作为 ChatUI 的 mixin 接入。依赖宿主提供：
- `self._t(key)` 主题色查表
- `self._svg_icon(filename, color)` 单色 SVG 图标
- `self.bridge.confirm_request` / `edit_confirm_request` 跨线程 Signal
- 会话级白名单在 Session 上（`command_prefix_allowlist` / `edit_path_allowlist`）；
  跨会话/跨重启的那层在 `permission_rules.py`，撤销入口是设置 → 权限
- QMainWindow 的 `show / raise_ / activateWindow`
"""
import re
import secrets
import threading

from .. import state as _state
from .. import permission_rules as _rules
from .. import telegram_push
from .. import config as _config  # 运行时读 _config.REMOTE_TELEGRAM_CONFIRM（设置里改完即时生效，无需重启）
from .fonts import MONO_CSS, mono_font
from PySide6.QtCore import Qt, QSize, QTimer
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout,
)


# ---------------------------------------------------------------------------
# 手机 Telegram 遥控确认注册表
# ---------------------------------------------------------------------------
# key = confirm_id, value = {"result": dict, "done": threading.Event, "msg_id": int|None, "label": str}
# label 是决出后要写到手机那条消息上的结果文案：推送还没回来（不知道消息 id）时先记着
_pending_remote_confirms: dict = {}
_pending_lock = threading.Lock()
_confirm_counter = [0]
# 确认编号的进程前缀。只用从 1 数起的计数，重启后编号会重复：手机上旧消息的「允许」
# 会批准这次运行里编号相同的另一条命令
_CONFIRM_PREFIX = secrets.token_hex(6)


def _trustable_path(path) -> bool:
    """能不能"信任对此文件的修改"（判据在 permission_modes.trustable_path，无界面运行共用）。"""
    from ..permission_modes import trustable_path
    return trustable_path(path)


# 路径级操作的确认卡文案：(标题, 徽章, 图标, 手机推送标题)。
# 删除和移动每次必问、不给"记住"（permission_modes.ALWAYS_ASK_PATH_OPS）。
_PATH_OP_CARDS = {
    "edit": ("确认应用修改", "需要确认", "file-pen.svg", "编辑文件确认"),
    "copy": ("确认复制文件", "需要确认", "copy_lucide.svg", "复制文件确认"),
    "delete": ("确认删除文件", "会删文件", "trash_lucide.svg", "删除文件确认"),
    "move": ("确认移动文件", "会移走文件", "file-pen.svg", "移动文件确认"),
    "outside": ("确认写入项目外的文件", "项目外", "file-pen.svg", "项目外写入确认"),
}
from ..permission_modes import ALWAYS_ASK_PATH_OPS as _ALWAYS_ASK_PATH_OPS  # noqa: E402


def _remember_persistently(kind: str, value: str, sess) -> None:
    """"允许并记住"除了会话白名单，再落一条持久规则，重启和新会话不用重新授权。

    范围跟着发起确认的那个会话的项目走（后台会话的确认在主线程处理，
    那时 current_session() 是前台会话，不能用它）。
    """
    from .. import session as _session
    project = _session.project_of(sess) if sess is not None else None
    _rules.add_rule(kind, value, project)


def _new_confirm_id() -> str:
    with _pending_lock:   # 多会话并发确认时 counter 自增不原子会撞 id，覆盖彼此的 pending 条目
        _confirm_counter[0] += 1
        return f"{_CONFIRM_PREFIX}{_confirm_counter[0]}"


def _register_remote_confirm(result: dict, done) -> str:
    """登记一条等手机决出的确认，返回编号。"""
    cid = _new_confirm_id()
    with _pending_lock:
        _pending_remote_confirms[cid] = {"result": result, "done": done, "msg_id": None, "label": ""}
    return cid


def _push_remote_confirm(cid: str, text: str, is_destructive: bool = False) -> None:
    """把确认推到手机，在旁路线程里做：Telegram 连不上时推送要等满 10 秒超时，
    放在弹卡之前的话，每张电脑上的确认卡都得晚 10 秒才出来。"""
    with _pending_lock:
        entry = _pending_remote_confirms.get(cid)
    if entry is None:
        return

    def _run():
        if entry["done"].is_set():
            return                              # 电脑上已经点了，不用再推
        msg_id = telegram_push.push_confirm(text, cid, is_destructive=is_destructive)
        with _pending_lock:
            entry["msg_id"] = msg_id
            label = entry["label"]
        if msg_id and label:                    # 推送途中已经决出：把按钮换成结果
            telegram_push.edit_message_text(msg_id, label)

    threading.Thread(target=_run, daemon=True, name="telegram-confirm").start()


def _finish_remote_confirm(cid: str, result: dict) -> None:
    """确认已决出：摘掉登记。电脑上点的，给手机那条消息补上结果；手机自己点的
    由 _resolve_remote_confirm 改过了，不再覆盖（避免错标"PC 端操作"）。"""
    with _pending_lock:
        entry = _pending_remote_confirms.pop(cid, None)
        if entry is None or result.get("by_remote"):
            return
        label = ("已允许" if result.get("allow") else "已拒绝") + "（PC 端操作）"
        entry["label"] = label
        msg_id = entry["msg_id"]
    if msg_id:
        # 同样放旁路：手机消息改得慢不该拖住已经批准的命令
        threading.Thread(target=telegram_push.edit_message_text, args=(msg_id, label),
                         daemon=True, name="telegram-confirm").start()


def _resolve_remote_confirm(cid: str, allow: bool, remember: bool = False, msg_id=None) -> bool:
    """从手机端 callback_data 解析操作确认。

    allow: 是否允许操作
    remember: 允许时是否"记住同类"（对命令：加入白名单；对编辑：加入路径白名单）
    msg_id: 被点的按钮在哪条消息上；和这条确认推出去的消息对不上就不认（推送还没回来时没有可比的）
    返回 True 表示找到并处理，False 表示已过期/找不到。
    answerCallbackQuery 由调用方负责，这里不调。
    """
    with _pending_lock:
        entry = _pending_remote_confirms.get(cid)
        if entry is None or (msg_id and entry["msg_id"] and msg_id != entry["msg_id"]):
            return False
        del _pending_remote_confirms[cid]
    # 只有 done 还没被设置时才写入结果（PC 端可能已经先处理了——先点先到）
    won = not entry["done"].is_set()
    if won:
        entry["result"]["allow"] = allow
        entry["result"]["by_remote"] = True  # 标记本次由手机决出，worker 清理时不再覆盖文案
        if remember:
            entry["result"]["remember"] = True
        # 手机端明确拒绝 = 停掉本次生成（与 PC 端 _resolve_command_confirm 行为一致），
        # 否则远程 agent 被拒后会继续往下试别的、反复弹手机确认。
        # 关键：停的是【发起确认的那个会话】（result 里携带的 _session），不是当前 active——
        # 否则在前台聊别的会话时，手机拒绝会误杀前台那个无辜会话。
        if not allow:
            _req_sess = entry["result"].get("_session")
            if _req_sess is not None:
                _req_sess.stop_flag = True
        # 让主线程收掉这张卡（前台显示着的，或停靠在后台会话上的；靠 by_remote 认，只收这一张）。
        # 必须在 done.set() 之前 emit：dismiss 先入主线程队列，worker 唤醒后即便
        # 立刻弹下一张卡，FIFO 也保证 dismiss 先处理、不会误清掉新卡。
        ui = getattr(_state, "ui_ref", None)
        if ui is not None and hasattr(ui, "bridge"):
            try:
                ui.bridge.dismiss_confirm.emit()
            except Exception:
                pass
    entry["done"].set()
    if allow and remember:
        label = "已记住同类并允许"
    elif allow:
        label = "已允许"
    else:
        label = "已拒绝"
    with _pending_lock:
        entry["label"] = label
        pushed_id = entry["msg_id"]
    if pushed_id:
        telegram_push.edit_message_text(pushed_id, label)
    return True


class ConfirmBarsMixin:
    """两个内联确认条的全部 UI + 状态机 + worker 同步逻辑。"""

    # ══════════════════════════════════════
    # run_command 确认条
    # ══════════════════════════════════════

    def _build_command_confirm_bar(self):
        """AI 调 run_command 时显示在输入框上方的内联确认卡片。

        样式参考 Claude Code CLI：单卡内含标题、命令预览、3 个堆叠的选项行
        （1/2/3 数字快捷键），整体看起来"一体"。第 2 项"允许并记住"只在
        非危险命令下显示，避免给 AI 永久授权后被 rm -rf。
        """
        bar = QFrame()
        bar.setObjectName("commandConfirmBar")
        bar.setVisible(False)
        bar.setFixedWidth(920)  # _resize_input_container 会同步

        v = QVBoxLayout(bar)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)

        # ── 标题行：图标 + 标题 +「需要确认」徽章 ──
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self._cmd_confirm_icon = QLabel()
        self._cmd_confirm_icon.setFixedSize(16, 16)
        self._cmd_confirm_title = QLabel("确认执行命令")
        self._cmd_confirm_title.setObjectName("commandConfirmTitle")
        self._cmd_confirm_badge = QLabel("需要确认")
        self._cmd_confirm_badge.setObjectName("commandConfirmBadge")
        title_row.addWidget(self._cmd_confirm_icon)
        title_row.addWidget(self._cmd_confirm_title, 1)
        title_row.addWidget(self._cmd_confirm_badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        v.addLayout(title_row)

        # ── 描述行（_on_confirm_request 按命令类型设具体文案） ──
        self._cmd_confirm_desc = QLabel("灵犀想运行下面的命令，确认后执行。")
        self._cmd_confirm_desc.setObjectName("commandConfirmDesc")
        self._cmd_confirm_desc.setWordWrap(True)
        v.addWidget(self._cmd_confirm_desc)

        # ── 命令预览（等宽 + 内嵌灰底盒子） ──
        self.command_confirm_text = QTextBrowser()
        self.command_confirm_text.setObjectName("commandConfirmText")
        self.command_confirm_text.setMinimumHeight(96)
        self.command_confirm_text.setMaximumHeight(280)
        self.command_confirm_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.command_confirm_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.command_confirm_text.setOpenExternalLinks(False)
        cmd_font = mono_font(12)
        self.command_confirm_text.setFont(cmd_font)
        v.addWidget(self.command_confirm_text)

        # ── 工作目录行 ──
        self._cmd_confirm_cwd = QLabel("")
        # 说明里会带脚本原文（「依据：…」那行），按纯文本画：像 HTML 的内容不能被当标签吃掉
        self._cmd_confirm_desc.setTextFormat(Qt.PlainText)
        self._cmd_confirm_cwd.setTextFormat(Qt.PlainText)
        self._cmd_confirm_cwd.setObjectName("commandConfirmCwd")
        self._cmd_confirm_cwd.setWordWrap(True)
        v.addWidget(self._cmd_confirm_cwd)

        # ── 反馈输入框（拒绝时说明原因，AI 据此调整） ──
        self.command_confirm_feedback = QLineEdit()
        self.command_confirm_feedback.setObjectName("commandConfirmFeedback")
        self.command_confirm_feedback.setPlaceholderText(
            "可选：说明该怎么改，AI 会据此调整；留空 = 直接拒绝")
        self.command_confirm_feedback.setMinimumHeight(30)
        # 在反馈框里按 Enter = 直接拒绝并把反馈带给 AI
        self.command_confirm_feedback.returnPressed.connect(
            lambda: self._resolve_command_confirm(False))
        v.addWidget(self.command_confirm_feedback)

        # ── 按钮行（水平，右对齐）：1 允许 / 2 拒绝 / 3 允许并记住 ──
        def _make_btn(num: str, label: str, object_name: str, on_click):
            btn = QPushButton(f"{num}  {label}")
            btn.setObjectName(object_name)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(34)
            btn.clicked.connect(on_click)
            return btn

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(10)
        btn_row.addStretch(1)
        self._cmd_allow_btn = _make_btn(
            "1", "允许", "commandConfirmAllowBtn",
            lambda: self._resolve_command_confirm(True, remember=False))
        self._cmd_deny_btn = _make_btn(
            "2", "拒绝", "commandConfirmDenyBtn",
            lambda: self._resolve_command_confirm(False))
        self._cmd_remember_btn = _make_btn(
            "3", "允许并记住", "commandConfirmRememberBtn",
            lambda: self._resolve_command_confirm(True, remember=True))
        btn_row.addWidget(self._cmd_allow_btn)
        btn_row.addWidget(self._cmd_deny_btn)
        btn_row.addWidget(self._cmd_remember_btn)
        v.addLayout(btn_row)

        # 等待回调的状态
        self._command_confirm_result_holder = None
        self._command_confirm_done_event = None
        self._command_confirm_command = ""        # 卡上那条命令的原文（停靠回会话时要用）
        # 当前请求是否危险命令 / 脚本改文件（决定第 2 行显示与否）
        self._command_confirm_destructive = False
        self._command_confirm_script_write = False
        self._command_confirm_remember_key = None
        self._command_confirm_kind = None
        self._command_confirm_browser_origin = ""
        self._command_confirm_browser_action = ""

        # 装事件过滤器接 1 / 2 / 3 / Esc 键
        bar.installEventFilter(self)
        bar.setFocusPolicy(Qt.StrongFocus)

        self.command_confirm_bar = bar
        self._style_command_confirm_bar()
        # 前台换会话时，正显示的卡停靠回它自己的会话
        from .. import session as _session
        _session.watch_active(self._on_active_session_changed)

    def _style_command_confirm_bar(self):
        """根据当前主题刷确认卡片配色 + 图标。_apply_theme 里调。"""
        if not hasattr(self, "command_confirm_bar"):
            return
        accent = self._t("ai_label")  # 跟 AI 名牌一致的强调色
        self._cmd_accent = accent  # 存起来给 HTML 格式化用
        divider = self._t("input_border")
        text = self._t("text")
        text_dim = self._t("text_dim")
        # 选项 hover 背景：在 input_bg 和 history_hover_bg 之间挑个能看出来的
        hover_bg = self._t("history_hover_bg")

        primary = self._t("send_active_bg")          # 主按钮(允许)蓝填充
        primary_hover = self._t("send_active_hover")
        primary_text = self._t("send_text")
        warn = self._t("warn")                        # 拒绝红
        deny_hover = self._t("del_btn_hover_bg")      # 拒绝 hover 浅红底
        badge_bg = self._t("badge_warn_bg")
        badge_fg = self._t("badge_warn_text")
        badge_bd = self._t("badge_warn_border")

        self.command_confirm_bar.setStyleSheet(
            # 卡片整体：圆角 + 中性边框（强调色留给徽章/危险态）
            f"QFrame#commandConfirmBar {{"
            f"  background: {self._t('input_bg')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 12px;"
            f"}}"
            # 标题
            f"QLabel#commandConfirmTitle {{"
            f"  color: {text}; font-size: 14px; font-weight: 600;"
            f"  letter-spacing: 0.3px; background: transparent;"
            f"}}"
            # 「需要确认」徽章
            f"QLabel#commandConfirmBadge {{"
            f"  background: {badge_bg}; color: {badge_fg}; border: 1px solid {badge_bd};"
            f"  border-radius: 9px; padding: 1px 9px; font-size: 12px;"
            f"}}"
            # 描述
            f"QLabel#commandConfirmDesc {{"
            f"  color: {text_dim}; font-size: 12px; background: transparent;"
            f"}}"
            # 命令预览（等宽 + 内嵌灰底盒子）
            f"QTextBrowser#commandConfirmText {{"
            f"  background: {self._t('md_pre_bg')};"
            f"  color: {self._t('md_pre_text')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 8px; padding: 10px 14px;"
            f"  font-family: {MONO_CSS};"
            f"  font-size: 13px;"
            f"  white-space: pre-wrap;"
            f"}}"
            # 工作目录
            f"QLabel#commandConfirmCwd {{"
            f"  color: {text_dim}; font-size: 12px; background: transparent;"
            f"  font-family: {MONO_CSS};"
            f"}}"
            # 主按钮(允许)：蓝填充
            f"QPushButton#commandConfirmAllowBtn {{"
            f"  background: {primary}; color: {primary_text}; border: none;"
            f"  border-radius: 8px; padding: 6px 18px; font-size: 13px; font-weight: 600;"
            f"}}"
            f"QPushButton#commandConfirmAllowBtn:hover {{ background: {primary_hover}; }}"
            # 拒绝：红描边
            f"QPushButton#commandConfirmDenyBtn {{"
            f"  background: transparent; color: {warn}; border: 1px solid {warn};"
            f"  border-radius: 8px; padding: 6px 16px; font-size: 13px;"
            f"}}"
            f"QPushButton#commandConfirmDenyBtn:hover {{ background: {deny_hover}; }}"
            # 允许并记住：素描边
            f"QPushButton#commandConfirmRememberBtn {{"
            f"  background: transparent; color: {text_dim}; border: 1px solid {divider};"
            f"  border-radius: 8px; padding: 6px 16px; font-size: 13px;"
            f"}}"
            f"QPushButton#commandConfirmRememberBtn:hover {{ background: {hover_bg}; color: {text}; }}"
            # 反馈输入框：跟命令预览框同底色，聚焦时强调色描边
            f"QLineEdit#commandConfirmFeedback {{"
            f"  background: {self._t('md_pre_bg')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 6px; padding: 6px 9px;"
            f"  color: {text}; font-size: 12px;"
            f"  font-family: {MONO_CSS};"
            f"}}"
            f"QLineEdit#commandConfirmFeedback:focus {{ border-color: {accent}; }}"
        )
        # 终端图标
        icon = self._svg_icon("code_lucide.svg", accent)
        if not icon.isNull():
            self._cmd_confirm_icon.setPixmap(icon.pixmap(QSize(16, 16)))

    # ── command text HTML 格式化 ─────────────────────────────────────
    # 关键词高亮列表
    _CMD_KEYWORDS = (
        # 包管理
        "pip", "install", "uninstall", "upgrade", "npm", "yarn", "pnpm", "bun",
        "apt", "apt-get", "brew", "choco", "scoop", "winget", "pacman", "yum", "dnf",
        # Python / 运行时
        "python", "python3", "py", "uv", "poetry", "conda", "mamba", "pipenv",
        "pytest", "unittest", "mypy", "ruff", "black", "isort", "flake8", "pylint",
        # Node / JS
        "node", "npx", "ts-node", "tsx", "deno", "bun",
        # 版本控制
        "git", "svn", "hg",
        # 构建 / 部署
        "make", "cmake", "cargo", "go", "dotnet", "mvn", "gradle", "sbt",
        "docker", "docker-compose", "podman", "kubectl", "helm",
        # 系统关键
        "sudo", "su", "chmod", "chown", "mount", "umount", "systemctl", "service",
        "shutdown", "reboot", "kill", "killall", "pkill",
        # Shell
        "bash", "sh", "zsh", "fish", "powershell", "pwsh", "cmd",
        # 常见子命令
        "add", "remove", "run", "build", "test", "start", "stop", "restart",
        "push", "pull", "clone", "checkout", "merge", "rebase", "reset", "clean",
        "init", "create", "new", "generate",
    )
    # 需要高亮为"危险"的标志词
    _CMD_DANGER_WORDS = (
        "rm -rf", "rm -fr", "rmdir", "DROP", "DELETE", "FORMAT",
        "mkfs", "fdisk", "dd if=", ":(){", "shutdown", "reboot",
        "sudo rm", "sudo chmod 777", "--force", "-f",
    )

    # 逐段切开一行命令：空白、引号里的整段、分隔符、其它。每个字符都落在某一段里，
    # 拼回来就是原文——确认卡给用户看的必须是真正要执行的那条
    _CMD_TOKEN_RE = re.compile(r'''\s+|"[^"]*"|'[^']*'|&&|\|\||>>|[|;<>&]|[^\s"'|;<>&]+|["']''')
    _CMD_SEPARATORS = frozenset({"&&", "||", "|", ";", "&"})
    _CMD_DANGER_TOKENS = frozenset({"rm", "rmdir", "mkfs", "dd", "drop", "delete", "format", "-rf", "-fr"})

    def _format_command_html(self, command: str) -> str:
        """将命令字符串转换为带语法高亮的 HTML（用于 QTextBrowser）。

        只给原文分段上色，一个字符都不增不减。早先用 POSIX 规则分词再用空格拼回去，
        Windows 路径的反斜杠和引号都没了：卡上写的和实际执行的不是同一条命令。"""
        import html as _html

        is_dark = getattr(self, "theme", "light") == "dark"
        if is_dark:
            accent        = "#7c5cbf"   # 命令名（每段的第一个词）
            kw_color      = "#c084fc"   # 关键字（命令名/工具名）
            danger_color  = "#f87171"   # 危险词（rm、format、dd 等）
            flag_color    = "#60a5fa"   # flag (-xxx)
            sep_color     = "#94a3b8"   # 分隔符 (|, &&, ;, > 等)
            path_color    = "#34d399"   # 路径 / URL
            str_color     = "#fbbf24"   # 引号字符串
            default_color = "#e2e8f0"   # 其它默认
        else:
            accent        = "#7c3aed"
            kw_color      = "#7e22ce"
            danger_color  = "#dc2626"
            flag_color    = "#1d4ed8"
            sep_color     = "#475569"
            path_color    = "#15803d"
            str_color     = "#b45309"
            default_color = "#1f2937"

        # 检测是否为危险命令（整条命令级别）
        text_lower = command.lower()
        is_dangerous = any(dw.lower() in text_lower for dw in ConfirmBarsMixin._CMD_DANGER_WORDS)

        keywords_lower = {kw.lower() for kw in ConfirmBarsMixin._CMD_KEYWORDS}

        def _color_of(tok: str, first: bool) -> tuple[str, str]:
            low = tok.lower()
            if low in ConfirmBarsMixin._CMD_DANGER_TOKENS:
                return danger_color, "bold"
            if tok in ConfirmBarsMixin._CMD_SEPARATORS or tok in (">", ">>", "<"):
                return sep_color, "normal"
            if tok[0] in "\"'":
                return str_color, "normal"
            if first:
                return accent, "bold"
            if tok.startswith("-"):
                return flag_color, "normal"
            if low in keywords_lower:
                return kw_color, "600"
            if "/" in tok or "\\" in tok or tok.startswith("~") or re.search(r"\.\w{1,5}$", tok):
                return path_color, "normal"
            return default_color, "normal"

        def _highlight_line(line: str) -> str:
            parts, first = [], True              # first：这一段命令的第一个词还没出现
            for tok in ConfirmBarsMixin._CMD_TOKEN_RE.findall(line):
                if tok.isspace():
                    parts.append(tok)
                    continue
                color, weight = _color_of(tok, first)
                first = tok in ConfirmBarsMixin._CMD_SEPARATORS
                parts.append(f'<span style="color:{color};font-weight:{weight}">{_html.escape(tok)}</span>')
            return "".join(parts)

        result = "<br>".join(_highlight_line(line) for line in command.split("\n"))

        # 危险命令在开头加醒目警告
        if is_dangerous:
            result = (
                self._inline_svg_img("triangle-alert.svg", danger_color, 13, "⚠") + " "
                + result
            )

        return result

    def _on_confirm_request(self, command, result_holder, done_event):
        """UI 主线程槽：把命令灌进确认卡片 + 显示。点击时再唤醒 worker。

        - 危险命令（rm -rf / format / sudo 等）会隐藏"允许并记住"行，避免被
          AI 永久授权后造成数据损失
        - 同一个会话旧请求未解时新请求会"取代"旧请求：deny 解阻塞旧 worker，再显示新卡。
          别的会话的卡不取代，停靠回那个会话
        - 卡片显示后强制 raise + activateWindow，避免被其它窗口遮
        """
        if not hasattr(self, "command_confirm_bar"):
            result_holder["allow"] = False
            done_event.set()
            return
        # 后台会话（非 active）发起的确认：不弹前台、不取代当前卡——存到该会话，切过去再弹
        from .. import session as _session
        _origin = result_holder.get("_session")
        # 你不在灵犀前面：右下角说一声。要在下面 show() 把窗口叫出来之前判断
        self._desktop_notify(_origin or _session.get_active(), "confirm", command)
        if _origin is not None and _origin is not _session.get_active():
            _origin.pending_confirm = ("command", command, result_holder, done_event)
            self._refresh_session_list()   # 侧栏给该会话标「待确认」
            return
        self._dock_open_cards(_session.get_active())
        if self._command_confirm_done_event is not None:
            # 旧请求被新的取代：先 deny 解阻塞旧 worker，再走新流程显示新卡
            try:
                if self._command_confirm_result_holder is not None:
                    self._command_confirm_result_holder["allow"] = False
                self._command_confirm_done_event.set()
            except Exception:
                pass
            self._command_confirm_result_holder = None
            self._command_confirm_done_event = None

        self.show()
        self.raise_()
        self.activateWindow()

        self._command_confirm_result_holder = result_holder
        self._command_confirm_done_event = done_event
        self._command_confirm_command = command
        # 危险与否、什么类型由 confirm_command 判好传进来（按调用方给的 kind），卡片不再
        # 从文案里重新猜；没带这些键的旧调用退回按命令内容判断
        from .. import permission_modes as _pm
        holder = result_holder if isinstance(result_holder, dict) else {}
        kind = holder.get("kind", _pm.KIND_COMMAND)
        self._command_confirm_destructive = bool(holder.get(
            "destructive", self._is_destructive_command(command)))
        self._command_confirm_script_write = bool(holder.get("script_write"))
        self._command_confirm_script_reason = holder.get("script_write_reason") or ""
        self._command_confirm_remember_key = holder.get("remember_key")
        self._command_confirm_kind = kind
        self._command_confirm_browser_origin = holder.get("browser_origin", "")
        self._command_confirm_browser_action = holder.get("browser_action", "")

        # MCP / Git 写 / 派子 Agent 的说明是 JSON 或成段文字，用 <pre> 纯文本渲染，不走 shell 高亮
        if kind != _pm.KIND_COMMAND:
            import html as _html
            body_html = (
                f'<pre style="font-family: {MONO_CSS}; '
                'white-space: pre-wrap; word-wrap: break-word; '
                'margin: 0; font-size: 12px; line-height: 1.45;">'
                + _html.escape(command)
                + '</pre>'
            )
        else:
            body_html = (
                '<div style="white-space:pre-wrap;word-wrap:break-word;">'
                + self._format_command_html(command)
                + '</div>'
            )
            stdin = holder.get("stdin") or ""
            if stdin:
                # 交给命令的脚本原样列在命令下面：用户同意的是这段代码，不只是"python -"
                import html as _html
                body_html += (
                    f'<div style="margin-top:8px; color:{self._t("text_dim")}; font-size:12px;">'
                    '交给它的输入：</div>'
                    f'<pre style="font-family: {MONO_CSS}; white-space: pre-wrap; word-wrap: break-word; '
                    'margin: 2px 0 0 0; font-size: 12px; line-height: 1.45;">'
                    + _html.escape(stdin) + '</pre>'
                )
        rewrite = holder.get("rewrite") or ""
        if rewrite:
            body_html = self._rewrite_notice_html(rewrite) + body_html
        self.command_confirm_text.setHtml(body_html)

        # 标题 / 描述 / 徽章按操作类型设
        if kind == _pm.KIND_MCP:
            self._cmd_confirm_title.setText("确认调用外部工具")
            self._cmd_confirm_desc.setText("灵犀想调用一个 MCP 外部工具，确认后执行。")
        elif kind == _pm.KIND_GIT_WRITE:
            self._cmd_confirm_title.setText("确认 Git 写操作")
            self._cmd_confirm_desc.setText("灵犀想执行下面的 Git 写操作，确认后执行。")
        elif kind == _pm.KIND_SPAWN:
            self._cmd_confirm_title.setText("确认派出并行子 Agent")
            self._cmd_confirm_desc.setText("子 Agent 改文件、执行命令都不会再逐条问你，做完后改动会合并回项目。")
        elif kind == _pm.KIND_BROWSER:
            self._cmd_confirm_title.setText("确认浏览器操作")
            self._cmd_confirm_desc.setText("灵犀想在浏览器里执行下面的操作，确认后执行。")
        elif kind == _pm.KIND_HOOK_ASK:
            self._cmd_confirm_title.setText("钩子要求先问你")
            self._cmd_confirm_desc.setText("你设置的「调用工具前」钩子要求这一步先问你。同意后，这个工具自己的确认照常进行。")
        else:
            self._cmd_confirm_title.setText("确认执行命令")
            self._cmd_confirm_desc.setText("灵犀想运行下面的命令，确认后执行。")

        # 危险命令：标题标红警示 + 隐藏「允许并记住」（不给永久授权）+ 徽章改「危险操作」
        if self._command_confirm_destructive:
            self._cmd_confirm_title.setText(self._cmd_confirm_title.text() + " · 危险")
            self._cmd_confirm_badge.setText("危险操作")
            self._cmd_remember_btn.setVisible(False)
        elif kind == _pm.KIND_HOOK_ASK:
            # 钩子要求问：每次都问，不给"记住"
            self._cmd_confirm_badge.setText("钩子要求确认")
            self._cmd_remember_btn.setVisible(False)
        elif self._command_confirm_script_write:
            # 脚本改文件：同样不给"记住"——记住一条 python 等于以后所有脚本改文件都不问
            self._cmd_confirm_title.setText(self._cmd_confirm_title.text() + " · 会改文件")
            self._cmd_confirm_badge.setText("脚本改文件")
            desc = "这条命令会运行脚本修改项目文件，改动不会再逐条问你。"
            if self._command_confirm_script_reason:
                # 点出是哪一行：写文件的那行常在长脚本后半截，不说就像误判（实测）
                desc += "\n依据：" + self._command_confirm_script_reason
            self._cmd_confirm_desc.setText(desc)
            self._cmd_remember_btn.setVisible(False)
        else:
            self._cmd_confirm_badge.setText("需要确认")
            self._cmd_remember_btn.setVisible(True)
            if kind == _pm.KIND_BROWSER:
                # browser 的"记住"是会话级来源信任：不落盘、会话结束即失效（§6.2）。
                # 打开卡只免后续打开；操作卡才免点击/输入
                origin = self._command_confirm_browser_origin
                if self._command_confirm_browser_action == "open":
                    tip = (f"信任来源 {origin}，本会话内打开不再询问"
                           "（点击/输入仍会问；不落盘，会话结束即失效）" if origin
                           else "信任此来源，本会话内打开不再询问（点击/输入仍会问）")
                else:
                    tip = (f"信任来源 {origin}，本会话内普通点击/输入不再询问"
                           "（不落盘，会话结束即失效）" if origin
                           else "信任此来源，本会话内不再询问（不落盘，会话结束即失效）")
                self._cmd_remember_btn.setToolTip(tip)
            else:
                # 写真正会记下的那个（check_command 定的）：`cd web && npm test` 记的是 npm，
                # 按第一个词写会说成「信任 cd」。没带这个键的旧调用才退回取第一个词
                key = self._command_confirm_remember_key
                if key is None:
                    key = self._extract_base_command(command)
                # 空 = 这条没有可记的（往文件里写输出、拆不出命令名）：给了按钮点下去也什么都不记，藏起来
                self._cmd_remember_btn.setVisible(bool(key))
                self._cmd_remember_btn.setToolTip(
                    f"信任 MCP 工具 `{key[4:]}`，以后不再询问（设置 → 权限 可撤销）" if key.startswith("mcp:")
                    else f"信任所有 `{key}` 类命令，以后不再询问（设置 → 权限 可撤销）")

        # 工作目录行：发起确认的线程算好带过来的实际执行目录（跟随 cd、隔离区、会话自己的项目），
        # 不能在这里读全局当前项目——cd 过、或会话属于别的项目时，写的和真正执行的不是一个目录
        cwd = holder.get("cwd") or _state.current_project or "（无项目 · 全局工作区）"
        self._cmd_confirm_cwd.setText(f"工作目录  {cwd}" if cwd else "")
        # browser 卡片正文已带页面 URL，工作目录行无关，隐藏
        self._cmd_confirm_cwd.setVisible(bool(cwd) and kind != _pm.KIND_BROWSER)

        self.command_confirm_bar.setVisible(True)
        # 清空反馈输入框
        self.command_confirm_feedback.clear()
        # 注：手机确认推送由 confirm_command 的 push_confirm 接管（完整命令 + inline 按钮），
        # 不再额外发截断的"等待确认"文本通知（之前 command[:120] 会切断，且与按钮卡冗余）
        # 把焦点交给 bar 本身，1/2/3/Esc 由 eventFilter 接管
        self.command_confirm_bar.setFocus()

    def _resolve_command_confirm(self, allow: bool, remember: bool = False):
        """按钮点击：写结果、（必要时）把 base 命令加进前缀白名单、唤醒 worker、隐藏卡片。

        remember=True 仅在 allow=True 且命令非危险时生效——危险命令的第 2 行
        本来就是隐藏的，但加一道防御保险。
        """
        if self._command_confirm_done_event is None:
            return  # 已被处理过 / 状态被清

        from .. import permission_modes as _pm
        feedback = self.command_confirm_feedback.text().strip()
        origin = self._command_confirm_result_holder.get("_session")

        if not allow:
            # 只有纯拒绝（无反馈）才停掉本轮；有反馈则让 AI 据此调整
            if not feedback and origin is not None:
                origin.stop_flag = True

        if (allow and remember and not self._command_confirm_destructive
                and not self._command_confirm_script_write and origin is not None):
            if self._command_confirm_kind == _pm.KIND_BROWSER:
                # browser 来源信任只进会话白名单，不落盘、不跨会话（§6.2）。
                # 有后果动作 destructive=True，上面的守卫已挡住，这里不再判一次。
                # 打开与操作分开授权：打开卡的记住只免后续打开
                browser_origin = getattr(self, "_command_confirm_browser_origin", "")
                if browser_origin:
                    if getattr(self, "_command_confirm_browser_action", "") == "open":
                        origin.browser_open_allowlist.add(browser_origin)
                    else:
                        origin.browser_origin_allowlist.add(browser_origin)
            else:
                # 记什么由 confirm_command 定好（shell 命令记 base 命令，MCP 记工具名）；
                # 没带这个键的旧调用退回从卡片文字取第一个词
                base = getattr(self, "_command_confirm_remember_key", None)
                if base is None:
                    base = self._extract_base_command(self.command_confirm_text.toPlainText())
                if base:
                    origin.command_prefix_allowlist.add(base)
                    _remember_persistently(_rules.KIND_COMMAND, base, origin)
                    logger_log = getattr(self, "_logger", None)  # 不强依赖；只是 best-effort
                    if logger_log:
                        try:
                            logger_log.info(f"加入前缀白名单: {base}")
                        except Exception:
                            pass

        self._command_confirm_result_holder["allow"] = allow
        self._command_confirm_result_holder["feedback"] = feedback
        self._command_confirm_done_event.set()
        self._clear_command_card()

    def _clear_command_card(self):
        """收起命令卡、清掉指针。不碰 result / done：决定权在调用方。"""
        self._command_confirm_result_holder = None
        self._command_confirm_done_event = None
        self._command_confirm_command = ""
        if hasattr(self, "command_confirm_bar"):
            self.command_confirm_bar.setVisible(False)
            self.command_confirm_text.clear()
            self.command_confirm_feedback.clear()
        self._command_confirm_destructive = False
        self._command_confirm_script_write = False
        self._command_confirm_remember_key = None
        self._command_confirm_kind = None
        self._command_confirm_browser_origin = ""
        self._command_confirm_browser_action = ""

    def _release_pending_confirm(self):
        """关窗 / 退出时唤醒任何挂在 confirm_command 上的 worker，避免无限挂起。
        当作"用户拒绝"处理，agent 收到 False 后会优雅结束这一轮工具调用。
        """
        if self._command_confirm_done_event is None:
            return
        try:
            if self._command_confirm_result_holder is not None:
                self._command_confirm_result_holder["allow"] = False
            self._command_confirm_done_event.set()
        except Exception:
            pass
        self._clear_command_card()

    # ══════════════════════════════════════
    # edit_file diff 预览条
    # ══════════════════════════════════════

    def _build_edit_confirm_bar(self):
        """AI 调 edit_file 时弹的 diff 预览卡（结构跟 command_confirm_bar 对齐，复用样式）。

        默认隐藏；1=接受并写入 / 2=拒绝 / 3=接受并信任此文件（删除、移动、项目外写入没有这项）。
        diff 用 unified diff 格式，加号绿色 / 减号红色。
        """
        bar = QFrame()
        bar.setObjectName("editConfirmBar")
        bar.setVisible(False)
        bar.setFixedWidth(920)

        v = QVBoxLayout(bar)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)

        # ── 标题行：图标 + 标题 +「需要确认」徽章 ──
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self._edit_confirm_icon = QLabel()
        self._edit_confirm_icon.setFixedSize(16, 16)
        self._edit_confirm_title = QLabel("确认应用修改")
        self._edit_confirm_title.setObjectName("editConfirmTitle")
        self._edit_confirm_badge = QLabel("需要确认")
        self._edit_confirm_badge.setObjectName("editConfirmBadge")
        title_row.addWidget(self._edit_confirm_icon)
        title_row.addWidget(self._edit_confirm_title, 1)
        title_row.addWidget(self._edit_confirm_badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        v.addLayout(title_row)

        # ── 文件路径 ──
        self.edit_confirm_path = QLabel("")
        self.edit_confirm_path.setObjectName("editConfirmPath")
        self.edit_confirm_path.setWordWrap(True)
        self.edit_confirm_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.edit_confirm_path)

        # diff 用 QTextBrowser 渲染（带行颜色）。
        # 给固定的最小/最大高度 + 强制竖向滚动条：否则在底部窄条里会被挤成几行、
        # 长 diff 看不全也滚不动。min 200 保证至少十几行可见，max 360 封顶（再长就滚）。
        self.edit_confirm_diff = QTextBrowser()
        self.edit_confirm_diff.setObjectName("editConfirmDiff")
        self.edit_confirm_diff.setMinimumHeight(200)
        self.edit_confirm_diff.setMaximumHeight(360)
        self.edit_confirm_diff.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.edit_confirm_diff.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.edit_confirm_diff.setOpenExternalLinks(False)
        diff_font = mono_font(12)
        self.edit_confirm_diff.setFont(diff_font)
        v.addWidget(self.edit_confirm_diff)

        # ── 反馈输入框（拒绝时说明原因，AI 据此调整） ──
        self.edit_confirm_feedback = QLineEdit()
        self.edit_confirm_feedback.setObjectName("editConfirmFeedback")
        self.edit_confirm_feedback.setPlaceholderText(
            "可选：说明该怎么改，AI 会据此调整；留空 = 直接拒绝")
        self.edit_confirm_feedback.setMinimumHeight(30)
        # 在反馈框里按 Enter = 直接拒绝并把反馈带给 AI
        self.edit_confirm_feedback.returnPressed.connect(
            lambda: self._resolve_edit_confirm(False))
        v.addWidget(self.edit_confirm_feedback)

        # ── 按钮行（水平，右对齐）：1 接受并写入 / 2 拒绝 / 3 接受并信任此文件 ──
        def _make_btn(num, label, obj_name, on_click):
            btn = QPushButton(f"{num}  {label}")
            btn.setObjectName(obj_name)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(34)
            btn.clicked.connect(on_click)
            return btn

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(10)
        btn_row.addStretch(1)
        self._edit_allow_btn = _make_btn(
            "1", "接受并写入", "editConfirmAllowBtn",
            lambda: self._resolve_edit_confirm(True, remember=False))
        self._edit_deny_btn = _make_btn(
            "2", "拒绝", "editConfirmDenyBtn",
            lambda: self._resolve_edit_confirm(False))
        self._edit_trust_btn = _make_btn(
            "3", "接受所有", "editConfirmTrustBtn",
            lambda: self._resolve_edit_confirm(True, remember=True))
        self._edit_trust_btn.setToolTip("信任对此文件的所有后续修改（设置 → 权限 可撤销）")
        btn_row.addWidget(self._edit_allow_btn)
        btn_row.addWidget(self._edit_deny_btn)
        btn_row.addWidget(self._edit_trust_btn)
        v.addLayout(btn_row)

        # 等待回调的状态（worker 阻塞用的 Event 和结果 dict）
        self._edit_confirm_result_holder = None
        self._edit_confirm_done_event = None
        self._edit_confirm_path = ""  # 当前待批 path，按钮 callback 用
        self._edit_confirm_diff_text = ""   # diff 原文（停靠回会话时要用）
        self._edit_confirm_op = "edit"   # edit / delete / move / copy，决定标题与能否"记住"

        # 装事件过滤器接 1 / 2 / 3 / Esc 键
        bar.installEventFilter(self)
        bar.setFocusPolicy(Qt.StrongFocus)

        self.edit_confirm_bar = bar
        self._style_edit_confirm_bar()

    def _style_edit_confirm_bar(self):
        """diff 预览卡的主题配色——蓝色调，跟红色（命令）/橙色（AI）区分开。"""
        if not hasattr(self, "edit_confirm_bar"):
            return
        accent = self._t("user_label")  # 用户色调，跟工具调用强调色区分
        divider = self._t("input_border")
        text = self._t("text")
        text_dim = self._t("text_dim")
        hover_bg = self._t("history_hover_bg")

        primary = self._t("send_active_bg")
        primary_hover = self._t("send_active_hover")
        primary_text = self._t("send_text")
        warn = self._t("warn")
        deny_hover = self._t("del_btn_hover_bg")
        badge_bg = self._t("badge_warn_bg")
        badge_fg = self._t("badge_warn_text")
        badge_bd = self._t("badge_warn_border")

        self.edit_confirm_bar.setStyleSheet(
            f"QFrame#editConfirmBar {{"
            f"  background: {self._t('input_bg')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 12px;"
            f"}}"
            f"QLabel#editConfirmTitle {{"
            f"  color: {text}; font-size: 14px; font-weight: 600;"
            f"  background: transparent;"
            f"}}"
            f"QLabel#editConfirmBadge {{"
            f"  background: {badge_bg}; color: {badge_fg}; border: 1px solid {badge_bd};"
            f"  border-radius: 9px; padding: 1px 9px; font-size: 12px;"
            f"}}"
            f"QLabel#editConfirmPath {{"
            f"  color: {text_dim}; font-size: 12px;"
            f"  font-family: {MONO_CSS};"
            f"  background: transparent; padding: 0;"
            f"}}"
            f"QTextBrowser#editConfirmDiff {{"
            f"  background: {self._t('md_pre_bg')};"
            f"  color: {self._t('md_pre_text')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 8px; padding: 8px 10px;"
            f"}}"
            # 主按钮(接受并写入)：蓝填充
            f"QPushButton#editConfirmAllowBtn {{"
            f"  background: {primary}; color: {primary_text}; border: none;"
            f"  border-radius: 8px; padding: 6px 18px; font-size: 13px; font-weight: 600;"
            f"}}"
            f"QPushButton#editConfirmAllowBtn:hover {{ background: {primary_hover}; }}"
            # 拒绝：红描边
            f"QPushButton#editConfirmDenyBtn {{"
            f"  background: transparent; color: {warn}; border: 1px solid {warn};"
            f"  border-radius: 8px; padding: 6px 16px; font-size: 13px;"
            f"}}"
            f"QPushButton#editConfirmDenyBtn:hover {{ background: {deny_hover}; }}"
            # 接受所有(信任此文件)：素描边
            f"QPushButton#editConfirmTrustBtn {{"
            f"  background: transparent; color: {text_dim}; border: 1px solid {divider};"
            f"  border-radius: 8px; padding: 6px 16px; font-size: 13px;"
            f"}}"
            f"QPushButton#editConfirmTrustBtn:hover {{ background: {hover_bg}; color: {text}; }}"
            # 反馈输入框：跟 diff 预览框同底色，聚焦时强调色描边
            f"QLineEdit#editConfirmFeedback {{"
            f"  background: {self._t('md_pre_bg')};"
            f"  border: 1px solid {divider};"
            f"  border-radius: 6px; padding: 6px 9px;"
            f"  color: {text}; font-size: 12px;"
            f"  font-family: {MONO_CSS};"
            f"}}"
            f"QLineEdit#editConfirmFeedback:focus {{ border-color: {accent}; }}"
        )
        icon = self._svg_icon("edit_lucide.svg", accent)
        if icon.isNull():
            icon = self._svg_icon("file_text_lucide.svg", accent)
        if not icon.isNull():
            self._edit_confirm_icon.setPixmap(icon.pixmap(QSize(16, 16)))

    def _rewrite_notice_html(self, note: str) -> str:
        """确认卡顶上那段：参数已被钩子改写，列改动前后（琥珀色，纯文本转义）。"""
        import html as _html
        head, _, rest = note.partition("\n")
        return (f'<div style="color:{self._t("mv_orange")}; font-weight:600;">⚠ {_html.escape(head)}</div>'
                f'<pre style="font-family: {MONO_CSS}; white-space: pre-wrap; word-wrap: break-word; '
                f'margin: 2px 0 8px 0; font-size: 12px;">{_html.escape(rest)}</pre>')

    def _on_edit_confirm_request(self, path, diff_text, result_holder, done_event):
        """UI 主线程槽：把 diff 灌进 edit 卡片 + 显示。"""
        if not hasattr(self, "edit_confirm_bar"):
            result_holder["allow"] = False
            done_event.set()
            return
        # 后台会话（非 active）发起的编辑确认：不弹前台，存到该会话，切过去再弹
        from .. import session as _session
        _origin = result_holder.get("_session")
        self._desktop_notify(_origin or _session.get_active(), "confirm", f"改文件：{path}")
        if _origin is not None and _origin is not _session.get_active():
            _origin.pending_confirm = ("edit", path, diff_text, result_holder, done_event)
            self._refresh_session_list()
            return
        self._dock_open_cards(_session.get_active())
        if self._edit_confirm_done_event is not None:
            # 旧请求被新的取代：先 deny 解阻塞旧 worker，再走新流程显示新卡
            try:
                if self._edit_confirm_result_holder is not None:
                    self._edit_confirm_result_holder["allow"] = False
                self._edit_confirm_done_event.set()
            except Exception:
                pass
            self._edit_confirm_result_holder = None
            self._edit_confirm_done_event = None

        self.show()
        self.raise_()
        self.activateWindow()

        self._edit_confirm_result_holder = result_holder
        self._edit_confirm_done_event = done_event
        self._edit_confirm_path = path
        self._edit_confirm_diff_text = diff_text
        op = result_holder.get("_op") or "edit"
        self._edit_confirm_op = op
        title, badge, icon, _push = _PATH_OP_CARDS.get(op, _PATH_OP_CARDS["edit"])
        self._edit_confirm_title.setText(title)
        self._edit_confirm_badge.setText(badge)
        # 补丁一次可能改好几个文件，确认卡上只有一个占位名"(patch)"：不给"信任此文件"。
        # 删除/移动同样不给：记住一条路径等于以后随便删它。
        self._edit_trust_btn.setVisible(
            _trustable_path(path) and op not in _ALWAYS_ASK_PATH_OPS)

        import html as _html_mod
        self.edit_confirm_path.setTextFormat(Qt.RichText)
        self.edit_confirm_path.setText(
            self._inline_svg_img(icon, self._t("mv_indigo"), 14, title)
            + " " + _html_mod.escape(path)
        )
        # diff 渲染：加号绿色 / 减号红色 / 头部信息灰色
        rewrite = result_holder.get("rewrite") or ""
        self.edit_confirm_diff.setHtml((self._rewrite_notice_html(rewrite) if rewrite else "")
                                       + self._format_diff_html(diff_text))
        self.edit_confirm_bar.setVisible(True)
        self.edit_confirm_bar.setFocus()
        # 清空反馈输入框
        self.edit_confirm_feedback.clear()
        # 注：手机确认推送由 confirm_edit 的 push_confirm 接管（文件 + diff + inline 按钮），
        # 不再额外发"等待编辑确认"文本通知（与按钮卡冗余）

    def _resolve_edit_confirm(self, allow: bool, remember: bool = False):
        """按钮点击：写结果 / 加路径白名单 / 隐藏卡片 / 唤醒 worker。"""
        if self._edit_confirm_done_event is None:
            return
        feedback = self.edit_confirm_feedback.text().strip()
        origin = self._edit_confirm_result_holder.get("_session")
        if not allow:
            # 只有纯拒绝（无反馈）才停掉本轮；有反馈则让 AI 据此调整
            if not feedback and origin is not None:
                origin.stop_flag = True
        if allow and remember and origin is not None:
            p = self._edit_confirm_path
            # 删除/移动不接受"记住"：按钮和数字键 3 都已挡住，这里再挡一层
            if _trustable_path(p) and self._edit_confirm_op not in _ALWAYS_ASK_PATH_OPS:
                origin.edit_path_allowlist.add(p)
                _remember_persistently(_rules.KIND_EDIT_PATH, p, origin)
        self._edit_confirm_result_holder["allow"] = allow
        self._edit_confirm_result_holder["feedback"] = feedback
        self._edit_confirm_done_event.set()
        self._clear_edit_card()

    def _clear_edit_card(self):
        """收起改文件卡、清掉指针。不碰 result / done：决定权在调用方。"""
        self._edit_confirm_result_holder = None
        self._edit_confirm_done_event = None
        self._edit_confirm_path = ""
        self._edit_confirm_diff_text = ""
        self._edit_confirm_op = "edit"
        if hasattr(self, "edit_confirm_bar"):
            self.edit_confirm_bar.setVisible(False)
            self.edit_confirm_diff.clear()
            self.edit_confirm_path.setText("")
            self.edit_confirm_feedback.clear()

    def _release_pending_edit(self):
        """关窗 / 退出时唤醒挂着的 edit confirm 请求，避免 worker 无限挂起。"""
        if self._edit_confirm_done_event is None:
            return
        try:
            if self._edit_confirm_result_holder is not None:
                self._edit_confirm_result_holder["allow"] = False
            self._edit_confirm_done_event.set()
        except Exception:
            pass
        self._clear_edit_card()

    def _on_dismiss_confirm(self):
        """手机端已决出确认 → 主线程收掉**那一张** PC 卡片。

        只动 UI + 清 UI 状态指针，**绝不碰 result/done**（已由 _resolve_remote_confirm
        写好并 set）。把 done_event 指针清成 None，使之后误点 PC 卡按钮成为 no-op
        （_resolve_command_confirm / _resolve_edit_confirm 开头有 None 守卫）。

        认的是结果上的 by_remote：几个会话能同时各有一条确认在等，手机批的可能是后台会话那条。
        见卡就收的话，前台那张没决出的卡没了、它的 worker 还在等，停止也放不掉；而后台会话停靠着的
        那张已经决出，切过去又弹出来，点拒绝会停掉它正在跑的这一轮。
        """
        def decided(holder):
            return isinstance(holder, dict) and bool(holder.get("by_remote"))

        if decided(self._command_confirm_result_holder):
            self._clear_command_card()
        if decided(self._edit_confirm_result_holder):
            self._clear_edit_card()
        from .. import session as _session
        docked = [s for s in _session.live_sessions()
                  if s.pending_confirm is not None and decided(s.pending_confirm[-2])]
        for sess in docked:
            sess.pending_confirm = None
        if docked:
            self._refresh_session_list()      # 侧栏的「待确认」跟着去掉

    # ══════════════════════════════════════
    # 卡片跟着会话走
    # ══════════════════════════════════════
    # 卡片是窗口级的（每种一张），会话却可以有好几个。规矩：显示着的卡一定属于前台会话；
    # 离开会话时没决出的卡停靠回那个会话的 pending_confirm，回来再弹。没点过的卡既不算同意也不算拒绝。

    def _on_plan_request(self, payload, holder, done):
        """方案卡只记得结果和事件，停靠回会话还要方案原文：在这里顺手记下，其余照 PlanCardMixin。"""
        super()._on_plan_request(payload, holder, done)
        if getattr(self, "_plan_holder", None) is holder:      # 真弹出来了（不是停到后台会话）
            self._plan_payload = payload

    def _open_cards(self) -> list:
        """正显示着、还挂着请求的卡：[(种类, 停靠用的参数, 结果 dict, 完成事件, 收起函数)]。"""
        cards = [
            ("command", (self._command_confirm_command,), self._command_confirm_result_holder,
             self._command_confirm_done_event, self._clear_command_card),
            ("edit", (self._edit_confirm_path, self._edit_confirm_diff_text),
             self._edit_confirm_result_holder, self._edit_confirm_done_event, self._clear_edit_card),
            ("ask", (getattr(self, "_ask_questions", None),), getattr(self, "_ask_holder", None),
             getattr(self, "_ask_done", None), self._ask_clear),
            ("plan", (getattr(self, "_plan_payload", None),), getattr(self, "_plan_holder", None),
             getattr(self, "_plan_done", None), self._plan_clear),
            ("hooks_trust", (getattr(self, "_hook_trust_payload", None),),
             getattr(self, "_hook_trust_holder", None), getattr(self, "_hook_trust_done", None),
             self._hook_trust_clear),
        ]
        return [c for c in cards if c[3] is not None and isinstance(c[2], dict)]

    def _on_active_session_changed(self, previous, current):
        """前台换了会话（session.set_active 当场回调）：前一个会话的卡停靠回去；
        新会话有停靠着的，等这次切换的界面都画完再弹。"""
        import shiboken6
        if threading.current_thread() is not threading.main_thread() or not shiboken6.isValid(self):
            return
        self._dock_open_cards(current)
        if current.pending_confirm is not None:
            QTimer.singleShot(0, self, self._show_docked_card)

    def _dock_open_cards(self, current):
        """不属于 current 的卡停靠回各自的会话，收起界面。**不写结果、不唤醒 worker**。"""
        for kind, args, holder, done, clear in self._open_cards():
            origin = holder.get("_session")
            if origin is None or origin is current:
                continue
            if not done.is_set():
                holder["_draft"] = self._card_draft(kind)
                origin.pending_confirm = (kind, *args, holder, done)
            clear()

    def _show_docked_card(self):
        """前台会话有停靠着的确认 / 选择 / 方案卡就弹出来。worker 一直阻塞在 done.wait()，点完才继续。"""
        from .. import session as _session
        sess = _session.get_active()
        pc = sess.pending_confirm
        if pc is None:
            return
        sess.pending_confirm = None
        if not pc[-1].is_set():               # 停靠期间已经在手机上决出的不再弹
            show = {"command": self._on_confirm_request, "edit": self._on_edit_confirm_request,
                    "ask": self._on_ask_user_request, "plan": self._on_plan_request,
                    "hooks_trust": self._on_hooks_trust_request}[pc[0]]
            show(*pc[1:])
            self._restore_card_draft(pc[0], pc[-2].pop("_draft", None))
        self._refresh_session_list()

    def _card_draft(self, kind):
        """离开时卡上已经填了一半的内容（选了哪几项、写了什么意见），回来照样填上。"""
        if kind == "command":
            return self.command_confirm_feedback.text()
        if kind == "edit":
            return self.edit_confirm_feedback.text()
        if kind == "ask":
            return (self._ask_idx, self._ask_picked, self._ask_other, self._ask_saved_pick)
        if kind == "plan":
            return (self._plan_mode, self._plan_feedback.text())
        return None

    def _restore_card_draft(self, kind, draft):
        if not draft:
            return
        if kind == "command":
            self.command_confirm_feedback.setText(draft)
        elif kind == "edit":
            self.edit_confirm_feedback.setText(draft)
        elif kind == "ask":
            idx, self._ask_picked, self._ask_other, self._ask_saved_pick = draft
            self._ask_go(idx)
        elif kind == "plan":
            mode, feedback = draft
            self._plan_mode_btns[mode].setChecked(True)
            self._plan_mode_changed(mode)
            self._plan_feedback.setText(feedback)
            self._plan_sync_buttons()

    @staticmethod
    def _release_docked_confirm(sess):
        """停止 / 删除会话：放掉停靠在它身上的确认（按拒绝算；选择卡不写答案，工具回「没等到回答」）。"""
        pc = getattr(sess, "pending_confirm", None)
        if pc is None:
            return
        sess.pending_confirm = None
        # 各种挂起请求的元组最后两项都是 (回传结果的 dict, event)
        if isinstance(pc[-2], dict):
            pc[-2]["allow"] = False
        pc[-1].set()

    # ══════════════════════════════════════
    # worker 线程同步等待入口
    # ══════════════════════════════════════

    def confirm_command(self, command: str, kind: str = "command", tool: str = "",
                        stdin: str = "", browser_origin: str = "",
                        browser_consequential: bool = False,
                        browser_action: str = "") -> tuple[bool, str]:
        """从 worker 线程同步等待用户在主线程的内联确认条上选择。

        kind 由调用方明说是什么操作（permission_modes.KIND_*）：shell 命令 / Git 写 / MCP 工具 /
        派子 Agent / 浏览器动作。判定按类型来，不从文案开头去猜。tool 是 MCP 工具名（"记住"只记这一个工具）。
        stdin 是要交给命令标准输入的内容（`python -` 加一段脚本）：卡片上原样列出，危险判定也看它。
        browser_origin / browser_consequential 仅 KIND_BROWSER 用：来源串（scheme://host:port）供
        "允许并记住"加会话来源白名单（不落盘）；有后果动作按危险处理——永远问、不给记住。
        browser_action（open / interact）决定记住进哪个白名单：打开卡只免后续打开，
        操作卡才免点击/输入（两者分开授权）。

        放行优先级：
          1. Git 写、派子 Agent、命令被"危险"判定、或脚本会写文件 → 永不绕过白名单，
             必须弹卡片（只有"跳过权限确认"模式放行）
          2. 记住过的同类操作 → 直接放行（shell 命令按 base 命令，如"信任所有 git 类"；
             MCP 按工具名）。先查本会话内存白名单，再查落盘的持久规则
          3. 精确字符串命中旧版白名单 → 放行（向后兼容，仅 shell 命令）
          4. 其它 → 弹卡片让用户选

        开了 REMOTE_TELEGRAM_CONFIRM（设置 → 远程「命令确认推送到手机」）就同时把确认推到
        Telegram inline 按钮，不分电脑还是手机发起的（人在电脑前走开也能掏手机批），
        PC ↔ Telegram 双向竞争，先点先到。

        done.wait() 无限等待，由用户点击按钮或关窗 _release 唤醒。

        返回 (allowed, feedback)：allowed 为是否允许；feedback 是用户附带的
        文字反馈（允许时也可附反馈；拒绝时反馈用于告知 AI 如何调整）。
        """
        from .. import permission_modes as _pm
        from .. import session as _session
        _sess = _session.current_session()      # 发起确认的会话（worker 线程绑的）
        # 用不用问：危险命令 / 脚本改文件 / Git 写 / 派子 Agent 永远问（跳过权限确认除外），
        # 其余看模式、记住过的同类、持久规则。判定在 permission_modes，无界面运行（-p）共用同一份
        chk = _pm.check_command(_sess, command, kind=kind, tool=tool, stdin=stdin,
                                browser_consequential=browser_consequential)
        if chk.allowed:
            return True, ""
        is_destructive, risky, remember_key = chk.destructive, chk.risky, chk.remember_key
        script_write, script_write_reason = chk.script_write, chk.script_write_reason

        # 携带发起会话（主线程槽据此判断是否后台、把"记住"加对会话），以及卡片要的判定结果——
        # 卡片不再自己从文案里重新猜一遍"危险不危险"
        from .. import hooks as _hooks
        result = {"_session": _sess, "kind": kind, "destructive": is_destructive,
                  "script_write": script_write, "script_write_reason": script_write_reason,
                  "remember_key": remember_key, "stdin": stdin,
                  "browser_origin": browser_origin, "browser_action": browser_action,
                  # 这次调用的参数被调用工具前的钩子改写过：卡片上标出来、列改动前后（worker 线程上取）
                  "rewrite": _hooks.rewrite_note(),
                  # 实际会在哪个目录执行：只有这条线程绑着发起的会话，卡片那边算不出来
                  "cwd": self._confirm_cwd(kind)}
        done = threading.Event()

        # 手机 Telegram 遥控确认与 PC 卡片竞争，先点先到。先登记、先弹电脑上的卡，再推手机
        remote_cid = _register_remote_confirm(result, done) if _config.REMOTE_TELEGRAM_CONFIRM else None
        self.bridge.confirm_request.emit(command, result, done)
        if remote_cid:
            stdin_note = f"\n\n交给它的输入：\n{stdin[:1500]}" + ("…" if len(stdin) > 1500 else "") if stdin else ""
            # 手机上的「记住同类」和电脑卡片同一个条件：危险的、没有可记的都不给
            can_remember = not risky and (bool(browser_origin) if kind == _pm.KIND_BROWSER else bool(remember_key))
            _push_remote_confirm(remote_cid, f"执行命令？\n\n{command}{stdin_note}\n\n请点击下方按钮",
                                 is_destructive=not can_remember)
        done.wait()

        # 手机端点了"记住同类"——补加白名单（PC 路径已在 _resolve_command_confirm 里加过）。
        # browser 来源只加会话白名单、不落盘；有后果动作不接受记住（按钮虽藏，这里再挡一层）
        if result.get("allow") and result.get("remember"):
            if kind == _pm.KIND_BROWSER:
                if browser_origin and not browser_consequential:
                    if browser_action == "open":
                        _sess.browser_open_allowlist.add(browser_origin)
                    else:
                        _sess.browser_origin_allowlist.add(browser_origin)
            elif remember_key:
                _sess.command_prefix_allowlist.add(remember_key)
                _remember_persistently(_rules.KIND_COMMAND, remember_key, _sess)

        if remote_cid:
            _finish_remote_confirm(remote_cid, result)

        return bool(result.get("allow", False)), result.get("feedback", "")

    def confirm_edit(self, path: str, diff_text: str, op: str = "edit") -> tuple[bool, str]:
        """从 worker 线程同步等待用户审批写文件 / 路径操作的 diff 预览。

        op：edit（改内容）/ copy（复制出新文件）/ delete（删文件）/ move（挪文件）。
        delete 与 move **每次必问、不给"记住"**，"接受编辑 / 自动"模式也不放行——
        文件从路径上消失属于永久数据丢失那一类，只有"跳过权限确认"才免问。

        用户主动选过"信任所有对此文件的修改"的话直接放行：先查本会话内存白名单，
        再查落盘的持久规则（重启 / 新会话后照样生效，设置 → 权限 可撤销）。
        否则弹 diff 预览卡（参考命令确认卡的非模态机制）。

        手机遥控模式下同时推 Telegram inline 确认（与 PC 卡片竞争）。

        done.wait() 无限等待，由用户点击按钮或关窗 _release 唤醒。
        """
        from .. import permission_modes as _pm
        from .. import session as _session
        _sess = _session.current_session()      # 发起编辑确认的会话（worker 线程绑的）
        op = op if op in _PATH_OP_CARDS else "edit"
        always_ask = op in _ALWAYS_ASK_PATH_OPS
        # 信任过的文件、持久规则、接受编辑 / 自动 / 跳过权限确认模式：不用问（判定与无界面运行共用）
        if _pm.check_edit(_sess, path, op):
            return True, ""

        from .. import hooks as _hooks
        # 携带发起会话与操作类型（同 confirm_command）；参数被钩子改写过的话卡片上标出来
        result = {"_session": _sess, "_op": op, "rewrite": _hooks.rewrite_note()}
        done = threading.Event()

        # 手机 Telegram 遥控确认：同 confirm_command，先弹电脑上的卡再推手机
        remote_cid = _register_remote_confirm(result, done) if _config.REMOTE_TELEGRAM_CONFIRM else None
        self.bridge.edit_confirm_request.emit(path or "", diff_text or "", result, done)
        if remote_cid:
            # 截取 diff 前 800 字符（Telegram 消息有 4096 上限）
            diff_preview = (diff_text or "")[:800]
            if len(diff_text or "") > 800:
                diff_preview += "\n…(已截断)"
            _push_remote_confirm(remote_cid,
                                 f"{_PATH_OP_CARDS[op][3]}\n\n{path}\n\n{diff_preview}\n\n请点击下方按钮")
        done.wait()

        # 手机端点了"记住同类"——补加文件白名单（PC 路径已在 _resolve_edit_confirm 里加过）。
        # 删除/移动不接受"记住"：手机端的 inline 按钮同样可能带 remember，这里再挡一层。
        if result.get("allow") and result.get("remember") and path and not always_ask:
            _sess.edit_path_allowlist.add(path)
            _remember_persistently(_rules.KIND_EDIT_PATH, path, _sess)

        if remote_cid:
            _finish_remote_confirm(remote_cid, result)

        return bool(result.get("allow", False)), result.get("feedback", "")

    # ══════════════════════════════════════
    # 静态辅助
    # ══════════════════════════════════════

    @staticmethod
    def _confirm_cwd(kind: str) -> str:
        """这次操作实际会在哪个目录执行：shell 命令跟随 cd，其余按会话的项目根 / 隔离区。"""
        from ..permission_modes import KIND_COMMAND
        from ..tools_common import _project_cwd, _shell_cwd
        return _shell_cwd() if kind == KIND_COMMAND else _project_cwd()

    # 下面几个判定搬到了 permission_modes（无界面运行共用），这里留同名入口给界面和测试用
    @staticmethod
    def _normalize_command(command: str) -> str:
        from ..permission_modes import normalize_command
        return normalize_command(command)

    def _remember_key(self, command: str, kind: str, tool: str) -> str:
        from ..permission_modes import remember_key
        return remember_key(command, kind, tool)

    @staticmethod
    def _extract_base_command(command: str) -> str:
        from ..permission_modes import base_command
        return base_command(command)

    @staticmethod
    def _is_destructive_command(command: str) -> bool:
        from ..permission_modes import is_destructive_command
        return is_destructive_command(command)

    @staticmethod
    def _format_diff_html(diff_text: str) -> str:
        """把 unified diff 文本转成带颜色的 HTML。"""
        from .theme import color as _c   # 静态方法：直接按当前主题取色
        def esc(s):
            return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        lines = []
        for ln in (diff_text or "").splitlines():
            color = None
            # 颜色取当前主题（深色下用亮一些的绿 / 红）
            if ln.startswith("+") and not ln.startswith("+++"):
                color = _c("mv_ok")        # 新增
            elif ln.startswith("-") and not ln.startswith("---"):
                color = _c("mv_bad")       # 删除
            elif ln.startswith("@@"):
                color = _c("mv_indigo")    # hunk 头
            elif ln.startswith("---") or ln.startswith("+++"):
                color = _c("mv_muted")     # 文件头
            if color:
                lines.append(f'<span style="color:{color};">{esc(ln)}</span>')
            else:
                lines.append(esc(ln))
        return (
            f'<pre style="font-family:{MONO_CSS};font-size:12px;'
            'margin:0;white-space:pre-wrap;word-wrap:break-word;">'
            + "\n".join(lines)
            + "</pre>"
        )

    # ══════════════════════════════════════
    # 键盘事件分发（被 ChatUI.eventFilter 调用）
    # ══════════════════════════════════════

    def _handle_confirm_bar_keys(self, obj, event) -> bool:
        """eventFilter 把确认条相关按键派发到这里。处理掉返回 True。

        - command confirm bar：1=允许 / 2=拒绝 / 3=允许并记住（这张卡给了才有） / Esc=拒绝
        - edit confirm bar：1=接受 / 2=拒绝 / 3=接受并信任此文件（这张卡给了才有） / Esc=拒绝
        """
        if (hasattr(self, 'command_confirm_bar')
                and obj == self.command_confirm_bar
                and event.type() == event.Type.KeyPress
                and self.command_confirm_bar.isVisible()):
            key = event.key()
            if key == Qt.Key_1:
                self._cmd_allow_btn.click()
                return True
            if key == Qt.Key_2:
                self._cmd_deny_btn.click()
                return True
            if key == Qt.Key_3 and self._cmd_remember_btn.isVisible():
                self._cmd_remember_btn.click()
                return True
            if key == Qt.Key_Escape:
                self._cmd_deny_btn.click()
                return True
        if (hasattr(self, 'edit_confirm_bar')
                and obj == self.edit_confirm_bar
                and event.type() == event.Type.KeyPress
                and self.edit_confirm_bar.isVisible()):
            key = event.key()
            if key == Qt.Key_1:
                self._edit_allow_btn.click()
                return True
            if key == Qt.Key_2:
                self._edit_deny_btn.click()
                return True
            # 藏起来的按钮按 3 不算数：删除 / 移动 / 项目外写入的卡上只有 1 和 2，
            # 不看可见性的话按一个不存在的选项等于同意
            if key == Qt.Key_3 and self._edit_trust_btn.isVisible():
                self._edit_trust_btn.click()
                return True
            if key == Qt.Key_Escape:
                self._edit_deny_btn.click()
                return True
        return False
