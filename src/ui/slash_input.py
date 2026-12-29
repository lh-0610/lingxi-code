"""斜杠命令在窗口上的那一半：什么时候弹列表、按键归谁、执行内置命令、展开自定义命令发出去。
列表画在网页里（web_composer）；命令本身（读文件、展开 $ARGUMENTS、存 / 删）在 src/slash_commands.py。

窗口（shell/app.py 的 ShellApp）的 mixin；方法里的 self 就是窗口。
"""
import threading

from .. import slash_commands as sc
from . import dialogs


MAX_ROWS = 30              # 列表最多列这么多条（能滚动），再多让你接着打字筛。自带的就有十来条，卡得太少自己写的命令就看不见了


class SlashCommandsMixin:
    def _init_slash_commands(self):
        self._compacting = set()            # 正在 /compact 的会话
        self.bridge.slash_compact_done.connect(self._on_compact_done)


    def _set_entry_text(self, text):
        self.entry.setPlainText(text)

    def _slash_activate(self, payload):
        """列表里选了一项：内置命令直接执行；要参数的自定义命令补成「/名字 」等你接着打；
        其余发出去。没匹配上（None）照原样发。"""
        if isinstance(payload, sc.Command):
            if sc.ARGS_TOKEN in payload.body:
                self._set_entry_text(f"/{payload.name} ")
                return
            self._set_entry_text(f"/{payload.name}")
        self._send_message()

    def _new_slash_command(self, prefix):
        """列表最后一行「新建命令…」：已经打的那几个字能当名字就先填上。"""
        self._open_command_dialog(name=prefix if not sc.validate_name(prefix) else "")

    def _resolve_slash_input(self, text: str):
        return sc.resolve(text)

    # ── 内置命令 ──

    def _run_builtin(self, name: str, args: str = "") -> bool:
        """执行内置命令。执行了返回 True（输入框清掉）；没执行（比如正在干活不能压）返回 False。"""
        from .. import session as _session
        from .. import permission_modes as _pm
        sess = _session.get_active()
        if name == "compact":
            return self._compact_now(sess)
        if name == "clear":
            self._new_chat()
            return True
        if name == "plan":
            self._choose_mode(_pm.PLAN)
            return True
        if name == "act":
            self._choose_mode(_pm.normalize(getattr(sess, "permission_mode", _pm.DEFAULT)))
            return True
        if name == "goal":
            return self._set_goal(sess, args)
        if name == "help":
            self._clear_empty_state()
            self.chat_area.notice(sc.help_text())
            self._scroll_to_bottom()
            return True
        if name == "context":
            from ..control import context_view
            self._clear_empty_state()
            self.chat_area.notice(context_view.text(sess))
            self._scroll_to_bottom()
            return True
        if name == "doctor":
            return self._doctor()
        if name == "mcp":
            return self._mcp(args)
        return False

    def _mcp(self, args: str) -> bool:
        """/mcp：看 MCP 服务的状态。/mcp login 名字：登录（开系统浏览器，等用户在里面登录、同意）；/mcp logout 名字：退出登录。
        登录和退出要重连，在后台线程里做，做完回界面线程说一句。"""
        from .. import config_apply, mcp_client
        from .. import paths as _paths
        from .. import session as _session
        from ..loop import loop
        from . import shell_files
        words = (args or "").split()

        def say(text):
            self._clear_empty_state()
            self.chat_area.notice(text)
            self._scroll_to_bottom()

        if not words:
            say(mcp_client.overview())
            return True
        if words[0] not in ("login", "logout", "reconnect") or (len(words) < 2 and words[0] != "reconnect"):
            say("用法：/mcp（看状态）　/mcp login 名字　/mcp logout 名字　/mcp reconnect [名字]（重连，不写名字是全部）")
            return True
        if getattr(self, "_mcp_busy", False):
            self._show_toast("上一个还没做完，稍等一下", 2500)
            return True
        if getattr(_session.get_active(), "is_generating", False):          # 这个服务要重连，正在调它的会断；模型也要按新的工具重新绑定
            self._show_toast("灵犀正在干活，这一轮做完再来（要重连这个 MCP 服务）", 3000)
            return False
        self._mcp_busy = True
        action, name, root = words[0], " ".join(words[1:]), _paths.get_data_dir()      # 名字里可以有空格
        if action == "login":
            self._show_toast("正在打开浏览器，在里面登录并同意…", 4000)
        elif action == "reconnect":
            self._show_toast("正在重连…", 2500)

        def done(text):
            self._mcp_busy = False
            say(text)

        def work():
            _paths.set_data_dir(root)
            try:
                text = (mcp_client.login(name, shell_files.open_url, config_apply.restart_mcp) if action == "login"
                        else mcp_client.reconnect_one(name, config_apply.restart_mcp) if action == "reconnect"
                        else mcp_client.logout(name, config_apply.restart_mcp))
            except Exception as e:          # noqa: BLE001  出了什么事都要回一句，不能一直占着
                text = f"没做成：{type(e).__name__} {e}"
            finally:
                _paths.set_data_dir(None)
            loop.post(lambda: done(text))

        threading.Thread(target=work, daemon=True, name="mcp-login").start()
        return True

    def _doctor(self) -> bool:
        """/doctor：要问 git、gh 的版本号，翻注册表找 Office，在后台线程里查，查完回界面线程说。"""
        from .. import doctor
        from .. import paths as _paths
        from .. import session as _session
        from ..loop import loop
        import time
        if time.monotonic() - getattr(self, "_doctoring", -1e9) < 60:      # 上一次还没回来。过了一分钟还没回来的不再等它，重新查
            self._show_toast("正在检查，稍等一下", 2000)
            return True
        mine = self._doctoring = time.monotonic()
        self._show_toast("正在检查环境…", 2000)
        root, project = _paths.get_data_dir(), _session.current_project() or None

        def say(text):
            if getattr(self, "_doctoring", None) != mine:                  # 等太久、已经重新查过了：这一份不要了
                return
            self._doctoring = -1e9
            self._clear_empty_state()
            self.chat_area.notice(text)
            self._scroll_to_bottom()

        def work():
            _paths.set_data_dir(root)
            try:
                text = doctor.report(project)
            except Exception as e:          # noqa: BLE001  查不成也要回一句，不能一直「正在检查」
                text = f"环境自检没做完：{type(e).__name__} {e}"
            finally:
                _paths.set_data_dir(None)
            loop.post(lambda: say(text))

        threading.Thread(target=work, daemon=True, name="doctor").start()
        return True

    def _goal_problem(self, sess) -> str:
        """现在用不了 /goal 的原因。"""
        from .. import models
        from .. import permission_modes as _pm
        return ("灵犀正在干活，这一轮做完再 /goal" if getattr(sess, "is_generating", False) else "正在压缩上下文，压完再发" if sess in self._compacting
                else "知识库模式只能检索，用不了 /goal" if getattr(sess, "rag_mode", False) else "Plan 模式不动手改，先切到 Act" if _pm.current(sess) == _pm.PLAN
                else "Claude Code 自己管自己的收尾，用不了 /goal，换个模型" if models.MODEL_LIST[sess.current_model_index][1] == "claude-code" else "")

    def _set_goal(self, sess, args) -> bool:
        """/goal：第一行是检查命令，后面是要做的事。真开跑了才清输入框。"""
        from .. import goals
        command, what = goals.parse(args)
        if not command:
            self._clear_empty_state()
            self.chat_area.notice(goals.USAGE)
            self._scroll_to_bottom()
            return False
        if busy := self._goal_problem(sess):
            self._show_toast(busy, 2500)
            return False
        return self._do_send(goals.message(command, what), command=sc.display_label("goal", command), goal=goals.new(command))

    def _compact_now(self, sess) -> bool:
        from ..streaming import HISTORY_KEEP_RECENT
        if getattr(sess, "is_generating", False):
            self._show_toast("灵犀正在干活，这一轮做完再 /compact", 2500)
            return False
        if sess in self._compacting:
            self._show_toast("正在压缩上下文，稍等一下", 2000)
            return False
        history = list(sess.chat_history)
        if len(history) - HISTORY_KEEP_RECENT <= 1:
            self._show_toast("对话还很短，没什么可压的", 2500)
            return True
        self._compacting.add(sess)
        self._show_toast("正在压缩上下文…", 2500)
        from .. import paths as _paths
        from .. import session as _session
        root = _paths.get_data_dir()

        def work():
            _paths.set_data_dir(root)
            _session.bind_thread(sess)
            try:
                from ..streaming import compact_now
                result = compact_now(history)
            except Exception as e:          # noqa: BLE001  结果交回主线程如实说
                result = e
            finally:
                _session.unbind_thread()
                _paths.set_data_dir(None)
            self.bridge.slash_compact_done.emit(sess, result)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _on_compact_done(self, sess, result):
        self._compacting.discard(sess)
        from .. import session as _session
        stopped = getattr(sess, "hook_stop", None)
        if stopped and not getattr(sess, "is_generating", False):
            # 压缩上下文前的钩子 {"continue": false}：这次 /compact 取消了
            sess.hook_stop = None
            from .. import hooks as _hooks
            self._show_toast(f"压缩取消了：{_hooks.stop_text(stopped)}", 4000)
            return
        if isinstance(result, Exception) or not result or not result[0]:
            self._show_toast("压缩没成功（模型没返回摘要），对话没动", 3500)
            return
        dropped, before, after = result
        if sess is _session.get_active():
            self.chat_area.notice(
                f"已压缩：前 {dropped} 条 → 摘要（约 {before / 1000:.1f}k → {after / 1000:.1f}k token）。"
                "之后发给模型的是摘要加后面的对话，界面上的记录不变。")
            self._scroll_to_bottom()
        else:
            self._show_toast("后台那个对话的上下文压缩好了", 2500)

    # ── 新建 / 存成命令 ──

    def _open_command_dialog(self, **kwargs) -> str:
        from .. import session as _session
        kwargs["project"] = _session.current_project() or None
        name = dialogs.page.settings.edit_command(**kwargs)
        if name:
            self._show_toast(f"已存成 /{name}，打 / 就能用", 2500)
        return name

    def _on_user_save_command(self, index):
        """消息气泡上「存成命令」：内容填好（这条消息原文），起个名字就行。"""
        msg = self._human_at(index)
        if msg is None:
            return
        self._open_command_dialog(body=self._user_message_text(msg))
