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
import threading

from .. import state as _state
from .. import permission_rules as _rules
from .. import telegram_push
from .. import config as _config  # 运行时读 _config.REMOTE_TELEGRAM_CONFIRM（设置里改完即时生效，无需重启）
from .fonts import MONO_CSS, mono_font
from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout,
)


# ---------------------------------------------------------------------------
# 手机 Telegram 遥控确认注册表
# ---------------------------------------------------------------------------
# key = confirm_id, value = {"result": dict, "done": threading.Event, "msg_id": int|None}
_pending_remote_confirms: dict = {}
_pending_lock = threading.Lock()
_confirm_counter = [0]

def _trustable_path(path) -> bool:
    """能不能"信任对此文件的修改"：得是真实文件。apply_patch 的确认用占位名 "(patch)"——
    一次可能改好几个文件，信任它等于以后所有补丁、改任何文件都不再问。"""
    p = (path or "").strip()
    return bool(p) and not (p.startswith("(") and p.endswith(")"))


# 路径级操作的确认卡文案：(标题, 徽章, 图标, 手机推送标题)。
# 删除和移动**每次必问、不给"记住"**：它们让文件从这个路径上消失，是永久数据丢失那一类，
# 与危险命令 / Git 写操作同一取舍——"接受编辑 / 自动"模式也不放行。
_PATH_OP_CARDS = {
    "edit": ("确认应用修改", "需要确认", "file-pen.svg", "编辑文件确认"),
    "copy": ("确认复制文件", "需要确认", "copy_lucide.svg", "复制文件确认"),
    "delete": ("确认删除文件", "会删文件", "trash_lucide.svg", "删除文件确认"),
    "move": ("确认移动文件", "会移走文件", "file-pen.svg", "移动文件确认"),
}
_ALWAYS_ASK_PATH_OPS = ("delete", "move")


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
        return str(_confirm_counter[0])


def _resolve_remote_confirm(cid: str, allow: bool, remember: bool = False) -> bool:
    """从手机端 callback_data 解析操作确认。

    allow: 是否允许操作
    remember: 允许时是否"记住同类"（对命令：加入白名单；对编辑：加入路径白名单）
    返回 True 表示找到并处理，False 表示已过期/找不到。
    answerCallbackQuery 由调用方负责，这里不调。
    """
    with _pending_lock:
        entry = _pending_remote_confirms.pop(cid, None)
    if entry is None:
        return False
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
        # 让主线程隐藏可能还挂着的 PC 确认卡（仅 UI，不碰 result/done）。
        # 必须在 done.set() 之前 emit：dismiss 先入主线程队列，worker 唤醒后即便
        # 立刻弹下一张卡，FIFO 也保证 dismiss 先处理、不会误清掉新卡。
        ui = getattr(_state, "ui_ref", None)
        if ui is not None and hasattr(ui, "bridge"):
            try:
                ui.bridge.dismiss_confirm.emit()
            except Exception:
                pass
    entry["done"].set()
    msg_id = entry.get("msg_id")
    if msg_id:
        if allow and remember:
            label = "已记住同类并允许"
        elif allow:
            label = "已允许"
        else:
            label = "已拒绝"
        telegram_push.edit_message_text(msg_id, label)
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

    def _format_command_html(self, command: str) -> str:
        """将命令字符串转换为带语法高亮的 HTML（用于 QTextBrowser）。"""
        import html as _html
        import shlex
        import re

        is_dark = getattr(self, "theme", "light") == "dark"
        if is_dark:
            accent        = "#7c5cbf"   # 命令名（首 token）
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

        text = command.strip()

        # 检测是否为危险命令（整条命令级别）
        text_lower = text.lower()
        is_dangerous = any(dw.lower() in text_lower for dw in ConfirmBarsMixin._CMD_DANGER_WORDS)

        keywords_lower = {kw.lower() for kw in ConfirmBarsMixin._CMD_KEYWORDS}

        def _highlight_line(line: str) -> str:
            """对单行命令进行语法高亮。"""
            try:
                tokens = shlex.split(line)
            except ValueError:
                tokens = line.split()

            highlighted_parts: list[str] = []

            for i, tok in enumerate(tokens):
                tok_escaped = _html.escape(tok)
                tok_lower = tok.lower()

                line_break_after = False

                # ① 危险关键词（如 rm, -rf 等）
                if any(dw.lower() in tok_lower for dw in ("rm", "rmdir", "mkfs", "dd", "DROP", "DELETE", "FORMAT")):
                    color = danger_color
                    weight = "bold"
                # ② 管道 / 重定向 / 链接符
                elif tok in ("|", "&&", "||", ";", ">>", ">"):
                    color = sep_color
                    weight = "normal"
                    # 链接符后强制换行（重定向 >>/> 通常短，不换）
                    if tok in ("&&", "||", "|", ";"):
                        line_break_after = True
                # ③ flags（-xxx）
                elif tok.startswith("-"):
                    color = flag_color
                    weight = "normal"
                # ④ 关键词（命令名 + 工具名）
                elif tok_lower in keywords_lower or (i == 0 and tok_lower not in keywords_lower):
                    # 第一个 token 总是命令名
                    if i == 0:
                        color = accent
                        weight = "bold"
                    else:
                        color = kw_color
                        weight = "600"
                # ⑤ 路径 / URL（含 / 或 . 或 ~）
                elif ("/" in tok or tok.startswith("~") or
                      re.search(r'\.\w{1,5}$', tok) or "://" in tok):
                    color = path_color
                    weight = "normal"
                # ⑥ 引号字符串
                elif (tok.startswith('"') and tok.endswith('"')) or \
                     (tok.startswith("'") and tok.endswith("'")):
                    color = str_color
                    weight = "normal"
                else:
                    color = default_color
                    weight = "normal"

                highlighted_parts.append(
                    f'<span style="color:{color};font-weight:{weight}">{tok_escaped}</span>'
                )
                if line_break_after:
                    highlighted_parts.append("<br>")

            return " ".join(highlighted_parts)

        # 逐行处理，保留换行符（用 <br> 拼接，确保 QTextBrowser 正确渲染）
        lines = text.split("\n")
        highlighted_lines = [_highlight_line(line) for line in lines]
        result = "<br>".join(highlighted_lines)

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
        - 旧请求未解时新请求会"取代"旧请求：deny 解阻塞旧 worker，再显示新卡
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
                # base 命令放进「允许并记住」的 tooltip（如"信任所有 git 类命令"）
                base = self._extract_base_command(command)
                self._cmd_remember_btn.setToolTip(
                    f"信任所有 `{base}` 类命令，以后不再询问（设置 → 权限 可撤销）" if base
                    else "信任所有同类命令，以后不再询问（设置 → 权限 可撤销）"
                )

        # 工作目录行
        try:
            from .. import state as _st
            cwd = _st.current_project or "（无项目 · 全局工作区）"
        except Exception:
            cwd = ""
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
        self._command_confirm_result_holder = None
        self._command_confirm_done_event = None
        self.command_confirm_bar.setVisible(False)
        self.command_confirm_text.clear()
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
        self._command_confirm_result_holder = None
        self._command_confirm_done_event = None
        if hasattr(self, "command_confirm_bar"):
            self.command_confirm_bar.setVisible(False)

    # ══════════════════════════════════════
    # edit_file diff 预览条
    # ══════════════════════════════════════

    def _build_edit_confirm_bar(self):
        """AI 调 edit_file 时弹的 diff 预览卡（结构跟 command_confirm_bar 对齐，复用样式）。

        默认隐藏；点 1=允许此次 / 2=信任此文件后续编辑 / 3=拒绝。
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
        self.edit_confirm_diff.setHtml(self._format_diff_html(diff_text))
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
            # 删除/移动不接受"记住"：按钮虽然藏了，数字键 3 仍会触发 click，这里再挡一层
            if _trustable_path(p) and self._edit_confirm_op not in _ALWAYS_ASK_PATH_OPS:
                origin.edit_path_allowlist.add(p)
                _remember_persistently(_rules.KIND_EDIT_PATH, p, origin)
        self._edit_confirm_result_holder["allow"] = allow
        self._edit_confirm_result_holder["feedback"] = feedback
        self._edit_confirm_done_event.set()
        self._edit_confirm_result_holder = None
        self._edit_confirm_done_event = None
        self._edit_confirm_path = ""
        self._edit_confirm_op = "edit"
        self.edit_confirm_bar.setVisible(False)
        self.edit_confirm_diff.clear()
        self.edit_confirm_path.setText("")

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
        self._edit_confirm_result_holder = None
        self._edit_confirm_done_event = None
        if hasattr(self, "edit_confirm_bar"):
            self.edit_confirm_bar.setVisible(False)

    def _on_dismiss_confirm(self):
        """手机端已决出确认 → 主线程收掉可能还挂着的 PC 卡片。

        只动 UI + 清 UI 状态指针，**绝不碰 result/done**（已由 _resolve_remote_confirm
        写好并 set）。把 done_event 指针清成 None，使之后误点 PC 卡按钮成为 no-op
        （_resolve_command_confirm / _resolve_edit_confirm 开头有 None 守卫）。
        同一时刻只有一个确认在 pending，这里两张卡都收一遍，另一张是 no-op。
        """
        if hasattr(self, "command_confirm_bar"):
            self.command_confirm_bar.setVisible(False)
            self.command_confirm_text.clear()
        self._command_confirm_result_holder = None
        self._command_confirm_done_event = None
        self._command_confirm_destructive = False
        self._command_confirm_script_write = False
        self._command_confirm_remember_key = None
        self._command_confirm_kind = None
        self._command_confirm_browser_origin = ""
        self._command_confirm_browser_action = ""
        if hasattr(self, "edit_confirm_bar"):
            self.edit_confirm_bar.setVisible(False)
            self.edit_confirm_diff.clear()
            self.edit_confirm_path.setText("")
        self._edit_confirm_result_holder = None
        self._edit_confirm_done_event = None
        self._edit_confirm_path = ""
        self._edit_confirm_op = "edit"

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
        # 危险操作必须每次确认，永不被白名单绕过
        # 脚本里用 subprocess 调 rm -rf / git reset --hard，和直接写在命令行里一样危险
        is_destructive = kind in _pm.ALWAYS_ASK_KINDS or (
            kind == _pm.KIND_COMMAND
            and self._is_destructive_command(command + ("\n" + stdin if stdin else ""))) or (
            kind == _pm.KIND_BROWSER and browser_consequential)
        # 跑"会写文件的脚本"和 edit_file 一样是改文件操作：每次必问、不给"记住"。
        # 不然模型写个脚本批量改文件，逐处确认就全绕过了（真实任务里实测出现过）
        script_write, script_write_reason = False, ""
        if kind == _pm.KIND_COMMAND and not is_destructive:
            from ..tools_common import _shell_cwd
            script_write_reason = _pm.script_write_reason(command, stdin, _shell_cwd())
            script_write = bool(script_write_reason)
        risky = is_destructive or script_write
        # 钩子要求问（PreToolUse 返回 ask）：不看权限模式、不看"记住"过的规则，必弹卡
        hook_ask = kind == _pm.KIND_HOOK_ASK
        # 权限模式（输入框底栏的"模式"菜单）：自动放行普通命令，跳过权限确认全部放行。
        # browser 和 MCP 一样判到要问就必弹卡：问不问已由 tools_browser 按模式×动作×来源
        # 先判过（security.decide_action），这里再按模式放行会把"localhost 首次点击要问"绕掉
        if not hook_ask and _pm.allows_command(_pm.current(_sess),
                                               risky=risky or kind in (_pm.KIND_MCP, _pm.KIND_BROWSER)):
            return True, ""
        # browser 的"允许并记住"是会话级来源白名单（第 5 步接），不走命令前缀那套、更不落盘
        remember_key = ("" if risky or hook_ask or kind == _pm.KIND_BROWSER
                        else self._remember_key(command, kind, tool))
        if remember_key and remember_key in _sess.command_prefix_allowlist:
            return True, ""
        # 持久规则：重启 / 新会话后照样生效（设置 → 权限 可撤销）。risky 时 remember_key 为空，
        # 所以落盘规则同样绕不过危险判定
        if remember_key and _rules.allows_command(remember_key, _session.project_of(_sess)):
            return True, ""
        # 旧版精确白名单只认整条命令串：带 stdin 时同一条 "python -" 后面跟的是别的代码，不算
        if (not risky and kind == _pm.KIND_COMMAND and not stdin
                and self._normalize_command(command) in _sess.command_allowlist):
            return True, ""

        # 携带发起会话（主线程槽据此判断是否后台、把"记住"加对会话），以及卡片要的判定结果——
        # 卡片不再自己从文案里重新猜一遍"危险不危险"
        result = {"_session": _sess, "kind": kind, "destructive": is_destructive,
                  "script_write": script_write, "script_write_reason": script_write_reason,
                  "remember_key": remember_key, "stdin": stdin,
                  "browser_origin": browser_origin, "browser_action": browser_action}
        done = threading.Event()

        # --- 手机 Telegram 遥控确认（与 PC 卡片竞争，先点先到） ---
        remote_cid = None
        remote_msg_id = None
        if _config.REMOTE_TELEGRAM_CONFIRM:
            remote_cid = _new_confirm_id()
            with _pending_lock:
                _pending_remote_confirms[remote_cid] = {
                    "result": result, "done": done, "msg_id": None,
                }
            stdin_note = f"\n\n交给它的输入：\n{stdin[:1500]}" + ("…" if len(stdin) > 1500 else "") if stdin else ""
            remote_msg_id = telegram_push.push_confirm(
                f"执行命令？\n\n{command}{stdin_note}\n\n请点击下方按钮",
                remote_cid,
                is_destructive=risky,
            )
            if remote_msg_id:
                with _pending_lock:
                    entry = _pending_remote_confirms.get(remote_cid)
                    if entry:
                        entry["msg_id"] = remote_msg_id

        # --- PC 端内联卡片（始终弹，保证 PC 端也能操作） ---
        self.bridge.confirm_request.emit(command, result, done)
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

        # 清理远程注册表（如果远程那边还没触发）
        if remote_cid:
            with _pending_lock:
                _pending_remote_confirms.pop(remote_cid, None)
            # 仅当 PC 先点（远程消息还挂着按钮）时补一条结果文案；手机自己点的
            # 由 _resolve_remote_confirm 已改过消息，不再覆盖（避免错标"PC 端操作"）。
            if remote_msg_id and not result.get("by_remote"):
                label = "已允许" if result.get("allow") else "已拒绝"
                telegram_push.edit_message_text(remote_msg_id, f"{label}（PC 端操作）")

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
        if always_ask:
            if _pm.current(_sess) == "bypass":
                return True, ""
        else:
            if _trustable_path(path) and path in _sess.edit_path_allowlist:
                return True, ""
            if _rules.allows_edit(path, _session.project_of(_sess)):
                return True, ""
            # 权限模式：接受编辑 / 自动 / 跳过权限确认 下写文件不用问（撤销记录照样在写之前建好）
            if _pm.allows_edit(_pm.current(_sess)):
                return True, ""

        result = {"_session": _sess, "_op": op}   # 携带发起会话与操作类型（同 confirm_command）
        done = threading.Event()

        # --- 手机 Telegram 遥控确认 ---
        remote_cid = None
        remote_msg_id = None
        if _config.REMOTE_TELEGRAM_CONFIRM:
            remote_cid = _new_confirm_id()
            with _pending_lock:
                _pending_remote_confirms[remote_cid] = {
                    "result": result, "done": done, "msg_id": None,
                }
            # 截取 diff 前 800 字符（Telegram 消息有 4096 上限）
            diff_preview = (diff_text or "")[:800]
            if len(diff_text or "") > 800:
                diff_preview += "\n…(已截断)"
            remote_msg_id = telegram_push.push_confirm(
                f"{_PATH_OP_CARDS[op][3]}\n\n{path}\n\n{diff_preview}\n\n请点击下方按钮",
                remote_cid,
            )
            if remote_msg_id:
                with _pending_lock:
                    entry = _pending_remote_confirms.get(remote_cid)
                    if entry:
                        entry["msg_id"] = remote_msg_id

        # --- PC 端内联卡片 ---
        self.bridge.edit_confirm_request.emit(path or "", diff_text or "", result, done)
        done.wait()

        # 手机端点了"记住同类"——补加文件白名单（PC 路径已在 _resolve_edit_confirm 里加过）。
        # 删除/移动不接受"记住"：手机端的 inline 按钮同样可能带 remember，这里再挡一层。
        if result.get("allow") and result.get("remember") and path and not always_ask:
            _sess.edit_path_allowlist.add(path)
            _remember_persistently(_rules.KIND_EDIT_PATH, path, _sess)

        # 清理
        if remote_cid:
            with _pending_lock:
                _pending_remote_confirms.pop(remote_cid, None)
            # 同 confirm_command：手机自己点的不再覆盖文案（避免错标"PC 端操作"）
            if remote_msg_id and not result.get("by_remote"):
                label = "已允许" if result.get("allow") else "已拒绝"
                telegram_push.edit_message_text(remote_msg_id, f"{label}（PC 端操作）")

        return bool(result.get("allow", False)), result.get("feedback", "")

    # ══════════════════════════════════════
    # 静态辅助
    # ══════════════════════════════════════

    @staticmethod
    def _normalize_command(command: str) -> str:
        """允许列表用的命令规范化：去首尾空白 + 折叠中间连续空格，便于"相同命令"匹配。"""
        return " ".join((command or "").split())

    def _remember_key(self, command: str, kind: str, tool: str) -> str:
        """"记住同类"记的是什么：shell 命令记 base 命令（git / python …）；MCP 记 "mcp:工具名"
        ——以前从文案取第一个词，记住一个 MCP 工具等于以后所有 MCP 工具都不再问。"""
        from .. import permission_modes as _pm
        if kind == _pm.KIND_COMMAND:
            return self._extract_base_command(command)
        if kind == _pm.KIND_MCP and tool:
            return f"mcp:{tool}"
        return ""

    @staticmethod
    def _extract_base_command(command: str) -> str:
        """从命令字符串里抽出 base（第一个 token），用作前缀白名单的 key。

        例：
          "git status --short"   → "git"
          "  python  -m pytest"  → "python"
          "dir /b"               → "dir"
          ""                     → ""

        注意：对 `cd foo && git status` 这种复合命令，返回的是 "cd"——这是有意为之，
        让用户**不能**通过"信任 cd"绕过后面接的危险操作（destructive 判定会先把
        整个字符串扫一遍，命中就拒绝白名单短路）。
        """
        s = (command or "").strip()
        if not s:
            return ""
        # 第一个空白前的内容
        first = s.split(None, 1)[0]
        # 如果带路径前缀（如 /usr/bin/git 或 C:\Tools\python.exe），取 basename
        # 这样不同安装路径的同一工具能匹配同一前缀
        import os as _os
        return _os.path.basename(first).lower()

    @staticmethod
    def _is_destructive_command(command: str) -> bool:
        """启发式判断命令是否"危险"（永久数据丢失类）。匹配则**不**给"记住"选项。

        匹配规则保守：宁可多问一次，不要漏给 AI 永久授权后被 rm -rf。
        """
        import re as _re
        if not command:
            return False
        c = command.lower()
        c_no_sql_comments = _re.sub(r'/\*.*?\*/', ' ', c, flags=_re.S)
        patterns = [
            r'\brm\b(?=.*(?:\s|^)(?:-\w*r\w*|-\w*f\w*|--recursive|--force)\b)',
            r'\bdel\s+(?:/[sfqa]\b|/[sfqa]\s)',          # del /s /f /q
            r'\brmdir\s+(?:/s|/q)',
            r'\brd\s+(?:/s|/q)',                         # rd /s /q 是 rmdir 的简写
            r'\berase\s+(?:/[sfq]\b|/[sfq]\s)',
            # git 里丢数据、改写历史的那几条（"自动"模式靠这份清单拦，漏了就不问直接跑）：
            r'\bgit\s+clean\b(?=.*\s(?:-\w*f|--force))',  # 删掉所有没进 git 的文件
            r'\bgit\s+reset\b(?=.*--hard)',
            r'\bgit\s+checkout\b(?=.*\s(?:--(?:\s|$)|\.(?:\s|$)|-f\b|--force))',  # 丢弃工作区改动
            r'\bgit\s+restore\b',
            r'\bgit\s+push\b(?=.*\s(?:--force|-f\b|--force-with-lease|--delete|-d\b|\+\S))',
            r'\bgit\s+branch\b(?=.*\s-d\b)',             # 命令已转小写：-D 和 -d 一起拦
            r'\bgit\s+stash\s+(?:drop|clear)\b',
            r'\bgit\s+(?:filter-branch|filter-repo|update-ref\s+-d)\b',
            r'\bremove-item\b.*-(?:recurse|force)',
            r'\bformat\s+[a-z]:',                        # format C:
            r'\bmkfs\b',
            r'\bdd\s+(?:if|of)=',
            r'\bsudo\b',
            r'\brunas\b',
            r'\bshutdown\b',
            r'\breboot\b',
            r'\bchmod\s+777',
            r'>\s*/dev/sd',                              # 直接写裸盘
            r':>\s*/',                                   # truncate root
        ]
        sql_patterns = [
            r'\bdrop\s+(?:table|database|schema)\b',
            r'\btruncate\s+table\b',
        ]
        return (
            any(_re.search(p, c) for p in patterns)
            or any(_re.search(p, c_no_sql_comments) for p in sql_patterns)
        )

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

        - command confirm bar：1=允许 / 2=记住（非危险才有） / 3=拒绝 / Esc=拒绝
        - edit confirm bar：1=允许 / 2=信任 / 3=拒绝 / Esc=拒绝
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
            if key == Qt.Key_3:
                self._edit_trust_btn.click()
                return True
            if key == Qt.Key_Escape:
                self._edit_deny_btn.click()
                return True
        return False
