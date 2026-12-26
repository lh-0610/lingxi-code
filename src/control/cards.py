"""等用户点的卡：确认命令、确认改文件、提问、方案、信任项目钩子。写文件、跑命令之前的最后一道闸。

worker 线程调 `confirm_command` 这类入口，把请求交给界面线程，自己停在 `done.wait()` 上等结果；
界面线程弹卡，用户点了（或手机点了）写结果、唤醒 worker。规矩：

- **没点过的卡既不算同意也不算拒绝**。停止、关窗、退出、删会话、被同一个会话的新请求取代，一律放掉
  （`_let_go`）：命令 / 改文件按拒绝算，其余不写结果。任何出错的路都不许变成同意。
- **卡跟着会话走**：每种卡最多显示一张，显示着的一定属于前台会话；后台会话的请求停靠在它自己的
  `pending_confirm` 上，切过去再弹，填了一半的内容跟着走。
- **能不能记住只看 `card_view.remember_target`**：卡上有没有这一项、按下去记什么、手机上点「记住」算不算，同一份。
- **编号只用一次**：每弹一次换一个。网页报回来的点击要对得上（`press`），对不上、或那张卡没给这一项，整个当没点。

卡上画什么在 card_view.py，手机那头在 remote_confirm.py。
"""
import secrets
import threading

from .. import config as _config
from .. import permission_modes as _pm
from .. import permission_rules as _rules
from .. import session as _session
from .. import unattended
from ..paths import logger
from . import card_view
from .card_forms import new_form
from .remote_confirm import _finish_remote_confirm, _pending_lock, _push_remote_confirm, _register_remote_confirm


class Card:
    """正显示着的一张卡。args 是请求本身（命令 / 路径和差异 / 问题…），form 是用户在上面填了什么。"""
    __slots__ = ("id", "kind", "args", "holder", "done", "form")

    def __init__(self, kind, args=("", ""), holder=None, done=None, form=None):
        self.id = secrets.token_hex(8)
        self.kind = kind
        self.args = args
        self.holder = holder
        self.done = done
        self.form = form or new_form(kind, args)


def _remember_persistently(kind: str, value: str, sess) -> None:
    """"允许并记住"除了会话白名单，再落一条持久规则，重启和新会话不用重新授权。

    范围跟着发起确认的那个会话的项目走（后台会话的确认在界面线程处理，
    那时 current_session() 是前台会话，不能用它）。
    """
    _rules.add_rule(kind, value, _session.project_of(sess) if sess is not None else None)


def _remember(kind, args, holder, sess) -> None:
    """用户选了「记住」：记进发起会话的白名单，命令和文件再落一条持久规则。这张卡没给这一项就什么都不记。"""
    target = card_view.remember_target(kind, args, holder)
    if target is None or not target[1]:
        return
    scope, value = target
    if scope == "browser_open":
        # 浏览器来源只进会话白名单，不落盘、不跨会话；打开与操作分开授权（§6.2）
        sess.browser_open_allowlist.add(value)
    elif scope == "browser":
        sess.browser_origin_allowlist.add(value)
    elif scope == "command":
        sess.command_prefix_allowlist.add(value)
        _remember_persistently(_rules.KIND_COMMAND, value, sess)
    else:
        sess.edit_path_allowlist.add(value)
        _remember_persistently(_rules.KIND_EDIT_PATH, value, sess)


def _let_go(kind, holder, done) -> None:
    """放掉一张没点过的卡，唤醒 worker：命令 / 改文件按拒绝算；其余不写结果，工具回「没等到回答」。

    写结果和唤醒要在同一把锁里：中间留缝的话，手机恰好这一刻点了「允许」会把拒绝盖掉，停止就成了放行。"""
    with _pending_lock:
        if kind in ("command", "edit") and isinstance(holder, dict):
            holder["allow"] = False
        done.set()


def _run_dir(kind: str) -> str:
    """这次操作实际会在哪个目录执行：shell 命令跟随 cd，其余按会话的项目根 / 隔离区。"""
    from ..tools_common import _project_cwd, _shell_cwd
    return _shell_cwd() if kind in (_pm.KIND_COMMAND, _pm.KIND_ADMIN) else _project_cwd()


class CardDesk:
    """一个窗口一个（`ChatControl.cards`）。"""

    def __init__(self, ui):
        self.ui = ui
        self.open = {}              # 种类 → 正显示着的 Card，按弹出的先后
        self.closed = False         # 界面彻底没了（见 shut）

    # ══════════════════════════════════════
    # worker 线程：弹卡、等结果
    # ══════════════════════════════════════

    def confirm_command(self, command: str, kind: str = "command", tool: str = "",
                        stdin: str = "", browser_origin: str = "",
                        browser_consequential: bool = False,
                        browser_action: str = "") -> tuple[bool, str]:
        """等用户在确认卡上选择，返回 (允许吗, 意见)。拒绝时意见用来告诉模型怎么调整，允许时也可以附。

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
        电脑和手机竞争，先点先到。

        无限等待，由用户点击、停止或关窗唤醒。
        """
        sess = _session.current_session()       # 发起确认的会话（worker 线程绑的）
        # 用不用问：危险命令 / 脚本改文件 / Git 写 / 派子 Agent 永远问（跳过权限确认除外），
        # 其余看模式、记住过的同类、持久规则。判定在 permission_modes，无界面运行（-p）共用同一份
        chk = _pm.check_command(sess, command, kind=kind, tool=tool, stdin=stdin,
                                browser_consequential=browser_consequential)
        if sess.unattended:                    # 定时任务：没有人会来点，不弹卡、不推手机
            return unattended.command(sess, chk, command, kind, stdin, tool)
        if chk.allowed:
            return True, ""
        # 携带发起会话（界面线程据此判断是否后台、把"记住"加对会话），以及卡片要的判定结果——
        # 卡片不再自己从文案里重新猜一遍"危险不危险"
        from .. import hooks as _hooks
        result = {"_session": sess, "kind": kind, "destructive": chk.destructive,
                  "script_write": chk.script_write, "script_write_reason": chk.script_write_reason,
                  "remember_key": chk.remember_key, "stdin": stdin,
                  "browser_origin": browser_origin, "browser_action": browser_action,
                  # 这次调用的参数被调用工具前的钩子改写过：卡片上标出来、列改动前后（worker 线程上取）
                  "rewrite": _hooks.rewrite_note(),
                  # 实际会在哪个目录执行：只有这条线程绑着发起的会话，卡片那边算不出来
                  "cwd": _run_dir(kind)}
        done = threading.Event()
        # 手机遥控确认与电脑卡片竞争，先点先到。先登记、先弹电脑上的卡，再推手机
        cid = self._register_phone(result, done)
        self.ui.post("card_command", command, result, done)
        if cid:
            stdin_note = f"\n\n交给它的输入：\n{stdin[:1500]}" + ("…" if len(stdin) > 1500 else "") if stdin else ""
            # 手机上的「记住同类」和电脑卡片同一个条件：危险的、没有可记的都不给
            target = card_view.remember_target("command", (command,), result)
            _push_remote_confirm(cid, f"{'用管理员权限执行命令' if kind == _pm.KIND_ADMIN else '执行命令'}？\n\n{command}{stdin_note}\n\n请点击下方按钮",
                                 is_destructive=not (target and target[1]))
        return self._wait("command", (command,), result, done, cid, sess)

    def confirm_edit(self, path: str, diff_text: str, op: str = "edit") -> tuple[bool, str]:
        """等用户审批写文件 / 路径操作的差异预览，返回 (允许吗, 意见)。

        op：edit（改内容）/ copy（复制出新文件）/ delete（删文件）/ move（挪文件）。
        delete 与 move **每次必问、不给"记住"**，"接受编辑 / 自动"模式也不放行——
        文件从路径上消失属于永久数据丢失那一类，只有"跳过权限确认"才免问。

        用户主动选过"信任所有对此文件的修改"的话直接放行：先查本会话内存白名单，
        再查落盘的持久规则（重启 / 新会话后照样生效，设置 → 权限 可撤销）。
        手机遥控同 confirm_command。
        """
        sess = _session.current_session()       # 发起编辑确认的会话（worker 线程绑的）
        op = op if op in _pm.PATH_OPS else "edit"
        # 信任过的文件、持久规则、接受编辑 / 自动 / 跳过权限确认模式：不用问（判定与无界面运行共用）
        allowed = _pm.check_edit(sess, path, op)
        if sess.unattended:
            return unattended.edit(sess, allowed, path, op)
        if allowed:
            return True, ""
        from .. import hooks as _hooks
        # 携带发起会话与操作类型（同 confirm_command）；参数被钩子改写过的话卡片上标出来
        result = {"_session": sess, "_op": op, "rewrite": _hooks.rewrite_note()}
        done = threading.Event()
        path, diff_text = path or "", diff_text or ""
        cid = self._register_phone(result, done)
        self.ui.post("card_edit", path, diff_text, result, done)
        if cid:
            # 截取 diff 前 800 字符（Telegram 消息有 4096 上限）
            preview = diff_text[:800] + ("\n…(已截断)" if len(diff_text) > 800 else "")
            _push_remote_confirm(cid, f"{card_view.PATH_OPS[op].phone}\n\n{path}\n\n{preview}\n\n请点击下方按钮")
        return self._wait("edit", (path, diff_text), result, done, cid, sess)

    def _register_phone(self, result, done) -> str:
        """开了手机确认就登记，返回编号；没开返回空串。"""
        if not _config.REMOTE_TELEGRAM_CONFIRM:
            return ""
        return _register_remote_confirm(result, done, lambda: self.ui.post("card_decided"))

    @staticmethod
    def _wait(kind, args, result, done, cid, sess) -> tuple[bool, str]:
        done.wait()
        if result.get("allow") and result.get("remember"):
            # 手机端点了"记住同类"（电脑上点的已在 confirm 里记过）。按钮不该给的情况这里再挡一层
            _remember(kind, args, result, sess)
        if cid:
            _finish_remote_confirm(cid, result)
        return bool(result.get("allow", False)), result.get("feedback", "")

    def ask_user(self, questions: list) -> dict:
        """弹提问卡，等到用户答完 / 跳过 / 停止。
        返回 holder：答了有 "answers"（每题 {"picked": [...], "other": str} 或 None），停止了没有。"""
        holder, done = {"_session": _session.current_session()}, threading.Event()
        self.ui.post("card_ask", questions, holder, done)
        done.wait()
        return holder

    def propose_plan(self, title: str, plan: str, mode: str) -> dict:
        """弹方案卡，等到用户选完 / 停止。返回 holder：
        decision = approve / revise / cancel（停止了没有这个键），approve 带 mode，revise 带 feedback。"""
        holder, done = {"_session": _session.current_session()}, threading.Event()
        self.ui.post("card_plan", {"title": title, "plan": plan, "mode": mode}, holder, done)
        done.wait()
        return holder

    def confirm_hooks_trust(self, payload: dict):
        """（hooks._project_allowed 调）弹信任卡，等到用户选完 / 停止。
        返回 "trust" / "skip"，停止了（没选）返回 None。"""
        holder, done = {"_session": _session.current_session()}, threading.Event()
        self.ui.post("card_hooks_trust", payload, holder, done)
        done.wait()
        return holder.get("decision")

    # ══════════════════════════════════════
    # 界面线程：弹卡、停靠、放掉
    # ══════════════════════════════════════

    def request(self, kind, args, holder, done) -> None:
        """来了一个请求（或停靠着的要弹回来）。"""
        if self.closed:
            _let_go(kind, holder, done)
            return
        active, origin = _session.get_active(), holder.get("_session")
        # 你不在灵犀前面：右下角说一声。要在把窗口叫到前面之前判断
        self.ui.notify_waiting(origin or active, *card_view.notice(kind, args))
        if origin is not None and origin is not active:
            # 后台会话发起的：不弹前台、不取代当前的卡，停在它自己身上，切过去再弹
            self._park(origin, (kind, *args, holder, done))
            self.ui.refresh_sessions()              # 侧栏给该会话标「待确认」
            return
        self.dock(active)
        self.release(kind)                          # 同一个会话的旧请求被新的取代：放掉
        self.ui.bring_to_front()
        card = Card(kind, args, holder, done, form=holder.pop("_draft", None))
        self.open[kind] = card
        try:
            self.ui.show_card(card)
        except Exception:
            # 画不出来就没人能点：放掉（不是同意），别让 worker 一直等
            logger.exception(f"{kind} 卡没画出来，按没同意处理")
            self.release(kind)

    @staticmethod
    def _park(sess, pending) -> None:
        old, sess.pending_confirm = sess.pending_confirm, pending
        if old is not None:                         # 同一个会话只停得下一条：被取代的放掉，它的 worker 才走得了
            _let_go(old[0], old[-2], old[-1])

    def dock(self, current) -> None:
        """不属于 current 的卡停靠回各自的会话，收起界面。**不写结果、不唤醒 worker**。"""
        for card in list(self.open.values()):
            origin = card.holder.get("_session")
            if origin is None or origin is current:
                continue
            if not card.done.is_set():
                card.holder["_draft"] = card.form
                self._park(origin, (card.kind, *card.args, card.holder, card.done))
            self._close(card)

    def switched(self, current) -> None:
        """前台换成了 current：别人的卡停靠回去；它自己有停靠着的，等这次切换的界面都画完再弹。"""
        self.dock(current)
        if current.pending_confirm is not None:
            self.ui.later(0, self.show_docked)

    def show_docked(self) -> None:
        """前台会话有停靠着的卡就弹出来。worker 一直停在 done.wait()，点完才继续。"""
        sess = _session.get_active()
        pending = sess.pending_confirm
        if pending is None:
            return
        sess.pending_confirm = None
        kind, *args, holder, done = pending
        if not done.is_set():                       # 停靠期间已经在手机上决出的不再弹
            self.request(kind, tuple(args), holder, done)
        self.ui.refresh_sessions()

    def release(self, kind) -> None:
        """放掉显示着的这种卡（没有就什么都不做）。"""
        card = self.open.get(kind)
        if card is not None:
            _let_go(kind, card.holder, card.done)
            self._close(card)

    def release_all(self) -> None:
        """停止、关窗、退出：显示着的都放掉。"""
        for kind in list(self.open):
            self.release(kind)

    def shut(self) -> None:
        """界面彻底没了（外壳断线、正在退出）：显示着的、停靠在各个会话上的都放掉，之后再来的当场放掉。"""
        self.closed = True
        self.release_all()
        for sess in _session.live_sessions():
            self.release_docked(sess)

    @staticmethod
    def release_docked(sess) -> None:
        """停止 / 删除会话：放掉停靠在它身上的。"""
        pending = getattr(sess, "pending_confirm", None)
        if pending is not None:
            sess.pending_confirm = None
            _let_go(pending[0], pending[-2], pending[-1])

    def dismiss_decided(self) -> None:
        """手机上决出了：收掉**那一张**。结果和唤醒手机那边都做完了，这里只收界面。

        认的是结果上的 by_remote：几个会话能同时各有一条确认在等，手机批的可能是后台会话那条。
        见卡就收的话，前台那张没决出的卡没了、它的 worker 还在等，停止也放不掉；而后台会话停靠着的
        那张已经决出，切过去又弹出来，点拒绝会停掉它正在跑的这一轮。
        """
        for card in list(self.open.values()):
            if card.holder.get("by_remote"):
                self._close(card)
        docked = [s for s in _session.live_sessions()
                  if s.pending_confirm is not None and s.pending_confirm[-2].get("by_remote")]
        for sess in docked:
            sess.pending_confirm = None
        if docked:
            self.ui.refresh_sessions()              # 侧栏的「待确认」跟着去掉

    def _close(self, card) -> None:
        """收起一张卡。不碰结果：决定权在调用方。"""
        self.open.pop(card.kind, None)
        try:
            self.ui.hide_card(card)
        except Exception:
            logger.exception(f"{card.kind} 卡没收干净")      # 结果已经定了；后面还有卡等着放掉，不能停在这里

    # ══════════════════════════════════════
    # 界面线程：用户点了
    # ══════════════════════════════════════

    def confirm(self, kind, allow: bool, remember: bool = False) -> None:
        """命令 / 改文件卡决出了。意见取卡上填的。"""
        card = self.open.get(kind)
        if card is None:
            return
        feedback = card.form.feedback.strip()
        origin = card.holder.get("_session")
        with _pending_lock:                         # 和手机先点先到：同一刻只有一边能写结果
            if card.holder.get("by_remote"):
                return                              # 手机已经决出，这张卡只是还没来得及收
            if origin is not None:                  # 归属只认卡上带的会话，没有就谁也不停、什么也不记
                if not allow and not feedback:
                    origin.stop_flag = True         # 只有不写意见的拒绝才停掉本轮；写了就让模型据此调整
                elif allow and remember:
                    _remember(kind, card.args, card.holder, origin)
            card.holder.update(allow=allow, feedback=feedback)
            card.done.set()
        self._close(card)

    def answer(self, skipped: bool) -> None:
        """提问卡交了。skipped：整张跳过（每题都是 None）。"""
        card = self.open.get("ask")
        if card is not None:
            self._settle(card, answers=card.form.answers(skipped))

    def decide_plan(self, decision: str) -> None:
        """方案卡：approve 切到 Act（卡上选的执行模式）/ revise 按意见改 / cancel 先不做，这一轮停下。"""
        card = self.open.get("plan")
        if card is None:
            return
        form, origin = card.form, card.holder.get("_session")
        feedback = form.feedback.strip()
        result = {"decision": decision}
        if decision == "approve":
            sess = origin or _session.get_active()
            _pm.apply(sess, form.mode)              # Plan 的限制在执行时才拦，下一步就放行
            result["mode"] = form.mode
            if sess is _session.get_active():
                self.ui.sync_mode()
        elif decision == "revise":
            if not feedback:
                return
            result["feedback"] = feedback
        elif origin is not None:
            origin.stop_flag = True
        self._settle(card, **result)

    def decide_trust(self, decision: str) -> None:
        """信任卡：trust / skip。"""
        card = self.open.get("hooks_trust")
        if card is not None:
            self._settle(card, decision=decision)

    def view_hooks_file(self) -> None:
        """信任卡上的「查看 hooks.json」：在右边的文件面板里打开，卡留着。"""
        card = self.open.get("hooks_trust")
        path = card.args[0].get("path") if card is not None else None
        if path:
            self.ui.open_file(path, None)
            self.ui.files_opened()

    def find(self, card_id):
        """编号对应的那张、正显示着的卡；已经决出、换过或停靠走了的都找不到。"""
        return next((c for c in self.open.values() if c.id == card_id), None)

    def press(self, card_id, action) -> bool:
        """网页点了编号为 card_id 的卡上的 action。编号对不上、或这张卡此刻没给这一项：整个当没点。

        一律不猜、不降级：没给「记住」的卡上来一个 remember，不能当成「允许」。"""
        card = self.find(card_id)
        if card is None or action not in card_view.offered(card):
            logger.warning(f"确认卡的点击没算数：{action!r}（{'这张卡没有这一项' if card else '卡已经不在了'}）")
            return False
        if card.kind in ("command", "edit"):
            self.confirm(card.kind, action != "deny", remember=action == "remember")
        elif card.kind == "plan":
            self.decide_plan(card.form.primary() if action == "enter" else action)
        elif action == "view":
            self.view_hooks_file()
        elif card.kind == "hooks_trust":
            self.decide_trust(action)
        elif action == "skip":
            self.answer(skipped=True)
        elif action == "prev":
            card.form.go(card.form.idx - 1)
        elif card.form.next():
            self.answer(skipped=False)
        return True

    def _settle(self, card, **result) -> None:
        card.holder.update(result)
        card.done.set()
        self._close(card)
