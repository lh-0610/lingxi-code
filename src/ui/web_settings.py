"""设置窗口和三个编辑框（自定义模型、命令、钩子）画在网页里时，Python 这边的一半（外壳用，接在 WebPopups 上：`popups.settings`）。

也是弹窗：编号只用一次、没点保存就是取消、页面没了当场算取消、弹窗开着时底下的点击不算，都用 control/popups.py 那一套。
画什么、怎么核对、怎么存在 control/settings_view.py 和 edit_forms.py；这里只管开、问、转一手。

- **密钥**：已经存着的不发给网页，点了眼睛才单独给那一个（`formReveal`）；交上来的不进日志（web_message_view._on_post 认得 formSave）。
- 命令、钩子、权限规则、插件改了当场生效，不等「保存」；自定义模型和表单里的项点了「保存」才写。
"""
import itertools
import os
import threading
from datetime import date

from .. import __version__, config_apply, hooks, memory_store, paths, plugins, projects, schedules, usage_stats
from .. import slash_commands as sc
from ..control import edit_forms as ef
from ..control import form_view as fv
from ..control import settings_form as sf
from ..control import settings_lists as lists
from ..control import usage_view
from ..control.popups import Popup
from ..control.settings_view import SettingsSheet
from ..loop import Object, Signal, loop
from . import desktop, dialogs
from .control_host import control_of
from .desktop import FileDialog as QFileDialog

NOT_SAVED = "还没有保存"
WAITING = "灵犀在等你确认，关掉设置就能点"


class Form:
    """开着的一张表单。fields 画的那几项，交上来的照它核对；secrets：{项: 现在存着的}；save(每一项的值) 存，没成抛 ValueError / OSError。"""

    def __init__(self, kind, view, *, fields=(), secrets=None, save=None):
        self.fields, self.secrets, self._save = fields, secrets or {}, save
        self.popup = Popup(kind, {"buttons": [{"key": "no", "text": "取消", "look": "secondary"}, {"key": "save", "text": "保存", "look": "primary"}], **view},
                           {"no": False, "save": True}, no=False, submit=self.submit)

    def submit(self, values) -> str:
        """没存成返回原因，框留着。"""
        try:
            self._save(fv.filled(self.fields, fv.take(self.fields, values)))
        except (ValueError, OSError) as e:
            return str(e) or type(e).__name__
        return ""


class FolderWindow(Form):
    """项目的附加目录：加、移除当场生效，没有「保存」。"""

    def __init__(self, host, project, name):
        self._host, self._w, self.project = host, host._w, project
        self._things = {}
        self._n = itertools.count(1)
        super().__init__("form", {
            "title": "附加目录", "focus": "", "foot": f"最多 {projects.EXTRA_MAX} 个；隔离模式下不算在内",
            "buttons": [{"key": "no", "text": "完成", "look": "primary"}],
            "blocks": [{"kind": "note", "text": f"灵犀改这些文件夹里的文件，和改「{name}」里的一样对待：能改、能撤销、能看改动。"},
                       {"kind": "list", "table": self._table()},
                       {"kind": "buttons", "buttons": [{"what": "addFolder", "text": "＋ 添加文件夹…", "tip": "", "enabled": True}]}]})

    def _table(self):
        self._things.clear()                     # 重列一次编号就全换新的：晚到的点击落不到别的行上
        return lists.view("folders", self._key, project=self.project)

    def _key(self, path):
        key = f"d{next(self._n)}"
        self._things[key] = path
        return key

    def submit(self, values) -> str:
        return ""

    def do(self, what, key):
        if what == "addFolder":
            path = QFileDialog.getExistingDirectory(self._w, "选择要附加的文件夹", os.path.dirname(self.project))
            if path and (why := control_of(self._w).add_extra_folder(self.project, path)):
                dialogs.warning(self._w, "没加上", why + "。", detail=path, detail_label="选择的文件夹")
        elif what == "dropFolder" and key in self._things:
            if not control_of(self._w).drop_extra_folder(self.project, self._things[key]):
                dialogs.warning(self._w, "没移除成", "名单没能写进文件（磁盘或权限问题），它还在生效。")
        else:
            return
        if not self.popup.done:
            self._host.send("settingsList", self.popup.id, self._table())


class ScheduleForm(Form):
    """定时任务的框：比别的多一个「浏览」。"""

    def __init__(self, host, view, **how):
        self._host = host
        super().__init__("form", view, **how)

    def do(self, what, key):
        if what == "browse" and key == "folder":
            path = QFileDialog.getExistingDirectory(self._host._w, "选择要看着的文件夹", "")
            if path and not self.popup.done:
                self._host.send("formSet", self.popup.id, key, path)


class SettingsWindow(Form):
    def __init__(self, host, page):
        self._host, self._w = host, host._w
        self.sheet = SettingsSheet(paths.CONFIG_PATH)
        self.applied = None                      # 存完热更新的结果
        self._picked = {}                        # 点「浏览」选过的文件夹
        self._range, self._runs = "", None       # 用量：看的是哪一段、数出来的 (运行, 会话)
        names = [p.name for p in sf.PAGES]
        super().__init__("settings", {
            "title": "设置", "foot": sf.HINT, "note": host.waiting, "banner": self.sheet.broken, "pages": self.sheet.view(),
            "page": names.index(page) if page in names else 0,
            "links": [{"what": what, "text": text, "icon": icon, "tip": tip} for what, text, icon, tip in sf.LINKS]})
        self.secrets = self.sheet.secrets

    def submit(self, values) -> str:
        try:
            written, bad = self.sheet.save(values)
        except sf.Refused as e:
            return str(e)
        except Exception as e:
            dialogs.critical(self._w, "保存失败", "配置没能写入 config.json，请检查文件权限。原来的内容没有动。", detail=str(e))
            return NOT_SAVED
        if bad:
            self._send("formBad", [key for key, _line in bad])
            dialogs.warning(self._w, sf.BAD_TITLE, "下面几项要改好再保存。还没有写入任何设置。", detail="\n".join(line for _key, line in bad),
                            detail_label=sf.BAD_LABEL)
            return NOT_SAVED
        self.applied = sf.apply_now(written)
        return ""

    def _send(self, op, *args):
        if not self.popup.done:                  # 问话的时候页面没了，设置跟着收了
            self._host.send(op, self.popup.id, *args)

    def _relist(self, name):
        self._send("settingsList", self.sheet.table(name))

    # ── 点了设置里的一个按钮。key：哪一行、哪一项 ──

    def do(self, what, key):
        act = getattr(self, f"_do_{what}", None)
        if act is not None:
            act(key)

    def _do_addModel(self, _key):
        cm = self._host.edit_model({})
        if cm is not None:
            self.sheet.models.add(cm)
            self._relist("models")

    def _do_editModel(self, key):
        row = self.sheet.thing("models", key)
        cm = self._host.edit_model(row[1]) if row is not None else None
        if cm is not None:
            row[1] = cm
            self._relist("models")

    def _do_deleteModel(self, key):
        row = self.sheet.thing("models", key)
        if row is not None and self._sure("models", row[1]):
            self.sheet.models.drop(row)
            self._relist("models")

    def _do_revoke(self, key):
        rule = self.sheet.thing("rules", key)
        if rule is None:
            return
        if not lists.revoke(rule["id"]):
            from .. import permission_rules
            if any(r["id"] == rule["id"] for r in permission_rules.list_rules()):
                dialogs.critical(self._w, "没撤销成", "权限规则没能写进文件，它还在生效。请检查文件权限后再试。")
        self._relist("rules")

    def _do_newCommand(self, _key):
        self._host.edit_command(project=self.sheet.project)
        self._relist("commands")

    def _do_editCommand(self, key):
        cmd = self.sheet.thing("commands", key)
        if cmd is not None:
            self._host.edit_command(name=cmd.name, description=cmd.description, body=cmd.body, source=cmd.source, project=self.sheet.project, editing=cmd)
            self._relist("commands")

    def _do_deleteCommand(self, key):
        self._delete("commands", key, sc.delete)

    def _do_newHook(self, _key):
        self._host.edit_hook(project=self.sheet.project)
        self._relist("hooks")

    def _do_editHook(self, key):
        hook = self.sheet.thing("hooks", key)
        if hook is not None:
            self._host.edit_hook(project=self.sheet.project, editing=hook)
            self._relist("hooks")

    def _do_deleteHook(self, key):
        self._delete("hooks", key, hooks.delete_hook)

    def _memory(self, work, *args):
        """改一下长期记忆，再重列。"""
        try:
            work(*args)
        except memory_store.MemoryStoreError as e:
            dialogs.critical(self._w, "没改成", f"长期记忆的文件读写不了：{e}")
        self._relist("memories")

    def _do_newMemory(self, _key):
        text, ok = dialogs.get_text(self._w, "记一条", "一句话写清一件事", placeholder="提交信息用中文写", ok_text="记住", multiline=True, rows=3)
        if ok and text.strip():
            self._memory(memory_store.add_memory, " ".join(text.split()))

    def _kept_memory(self, key) -> tuple[str, str]:
        """这一行记着的那条：(编号, 字)。是等着点头的、已经没了、文件读不了，字是空的。"""
        waiting, mem_id = self.sheet.thing("memories", key) or (True, "")
        try:
            return mem_id, "" if waiting else next((m["text"] for m in memory_store.all_kept() if m["id"] == mem_id), "")
        except memory_store.MemoryStoreError as e:
            dialogs.critical(self._w, "读不了", f"长期记忆的文件读不了：{e}")
            return mem_id, ""

    def _do_editMemory(self, key):
        mem_id, old = self._kept_memory(key)
        if not old:
            return
        text, ok = dialogs.get_text(self._w, "改这一条", "一句话写清一件事", old, ok_text="保存", multiline=True, rows=3)
        if ok and text.strip() and text != old:
            self._memory(memory_store.rewrite, mem_id, " ".join(text.split()))

    def _do_deleteMemory(self, key):
        mem_id, text = self._kept_memory(key)
        if text and self._sure("memories", text):
            self._memory(memory_store.delete_memory, mem_id)

    def _do_keepMemory(self, key, keep=True):
        waiting, mem_id = self.sheet.thing("memories", key) or (False, "")
        if waiting:
            self._memory(memory_store.settle, mem_id, keep)

    def _do_dropMemory(self, key):
        self._do_keepMemory(key, False)

    def _do_newSchedule(self, _key):
        self._host.edit_schedule(project=self.sheet.project)
        self._relist("schedules")

    def _schedule(self, key):
        """点的那一行现在的样子。读不出来的说一声，当没点。"""
        try:
            return schedules.get(self.sheet.thing("schedules", key))
        except schedules.Unreadable as e:
            dialogs.warning(self._w, "现在读不出来", str(e))
            return None

    def _do_editSchedule(self, key):
        task = self._schedule(key)
        if task is not None and self._host.edit_schedule(project=self.sheet.project, editing=task):
            control_of(self._w).unqueue_schedule(task["id"], "排着队的时候改了")
        self._relist("schedules")

    def _do_deleteSchedule(self, key):
        task = self._schedule(key)
        if task is not None and self._sure("schedules", task):
            try:
                schedules.drop(task["id"])
                control_of(self._w).unqueue_schedule(task["id"])
            except (OSError, schedules.Unreadable) as e:
                dialogs.critical(self._w, "没删掉", str(e))
        self._relist("schedules")

    def _do_runSchedule(self, key):
        task_id = self.sheet.thing("schedules", key)
        if task_id is not None and (said := control_of(self._w).run_schedule_now(task_id)):
            self._send("popupNote", said, False, True)

    # ── 插件：看文件夹、抄文件、等它的服务放手都可能要好一会儿，在后台线程里做，一次一件 ──

    def _do_installPlugin(self, _key):
        if not self._plugin_free():
            return
        if path := QFileDialog.getExistingDirectory(self._w, "选插件的文件夹", self._picked.get("plugin", "")):
            self._picked["plugin"] = os.path.dirname(path)
            self._install_plugin(path)

    def _do_installPluginZip(self, _key):
        if not self._plugin_free():
            return
        path, _kind = QFileDialog.getOpenFileName(self._w, "选插件的压缩包", self._picked.get("pluginZip", ""), "zip 压缩包 (*.zip)")
        if path:
            self._picked["pluginZip"] = os.path.dirname(path)
            self._install_plugin_zip(path)

    def _do_updatePlugin(self, key):
        p = plugins.find(self.sheet.thing("plugins", key))
        if p is not None and p.source and self._plugin_free():
            if p.via == "zip":
                self._install_plugin_zip(p.source, p.name)
            else:
                self._install_plugin(p.source, p.name)

    def _install_plugin(self, folder, name=""):
        """看一遍里面有什么，点了才装。name：更新的是哪个，那边改了名就不是它了。"""
        def look():
            new = plugins.read(folder)
            if name and new.name.casefold() != name.casefold():
                raise ValueError(f"那里现在是另一个插件「{new.name}」，要装它就从文件夹安装")
            return new

        def ask(new, error):
            if self.popup.done:                          # 等的时候把设置关了：不装了
                return
            if error is not None:
                dialogs.warning(self._w, "没装上", lists.plain(error), detail=folder, detail_label="选择的文件夹")
                return
            old = plugins.find(new.name)
            if dialogs.confirm_danger(self._w, **lists.install_words(new, old)):
                self._in_back("正在装…", lambda: plugins.install(folder, new, config_apply.restart_mcp), self._plugin_done("没装上"),
                              new.servers or old and (old.servers or plugins.running(old.name)))
        self._in_back("正在看里面有什么…", look, ask)

    def _install_plugin_zip(self, archive, name=""):
        """从 .zip 装（更新时也用）：先解到系统临时文件夹里看一遍有什么，点了才装，之后删掉临时文件夹。"""
        def look():
            u = plugins.unpack(archive)
            try:
                new = u.read()
                if name and new.name.casefold() != name.casefold():
                    raise ValueError(f"那里现在是另一个插件「{new.name}」，要装它就从压缩包安装")
                return new, u
            except BaseException:
                u.close()
                raise

        def ask(got, error):
            new, u = got if error is None and got is not None else (None, None)
            # 文件多时要删好几秒，不在界面线程里删。没删完就退出了的（退出不等线程）、崩了的，下次启动由 plugins.tidy 清
            drop = threading.Thread(target=u.close, name="plugins") if u is not None else None
            if self.popup.done:                          # 等的时候把设置关了：不装了，解出来的也删掉
                if drop is not None:
                    drop.start()
                return
            if error is not None:
                dialogs.warning(self._w, "没装上", lists.plain(error), detail=archive, detail_label="选择的压缩包")
                return
            try:
                old = plugins.find(new.name)
                sure = dialogs.confirm_danger(self._w, **lists.install_words(new, old))
            except BaseException:                        # 问都没问成：解出来的不能就这么留着
                drop.start()
                raise
            if not sure:
                drop.start()
                return

            def work():
                try:
                    return plugins.install(u.folder, new, config_apply.restart_mcp, archive=u.archive)
                finally:
                    u.close()
            self._in_back("正在装…", work, self._plugin_done("没装上"), new.servers or old and (old.servers or plugins.running(old.name)))
        self._in_back("正在看里面有什么…", look, ask)

    def _do_deletePlugin(self, key):
        p = plugins.find(self.sheet.thing("plugins", key))
        if p is not None and self._plugin_free() and self._sure("plugins", p):
            self._in_back("正在删…", lambda: plugins.remove(p.name, config_apply.restart_mcp), self._plugin_done("没删掉"))
        else:
            self._relist("plugins")

    def _do_showPlugin(self, key):
        if (p := plugins.find(self.sheet.thing("plugins", key))) is not None:
            dialogs.information(self._w, f"插件「{lists.label(p.title) or p.name}」", lists.label(p.about) or "（它没写自己是做什么的）", detail=lists.plugin_detail(p),
                                detail_label="里面有什么", informative=f"从 {p.source} 装的" if p.source else "")

    def _switch_plugin(self, name, on):
        p = plugins.find(name)
        if p is not None and self._plugin_free():
            self._in_back("", lambda: plugins.switch(name, on), self._plugin_done("没改成"), p.servers or plugins.running(p.name))
        else:
            self._relist("plugins")

    def _plugin_free(self) -> bool:
        if self._host.plugin_busy:
            self._send("popupNote", "上一件还没做完，稍等一下", False, True)
        return not self._host.plugin_busy

    def _plugin_done(self, failed):
        def done(_got, error):
            self._relist("plugins")
            if error is not None:
                busy = isinstance(error, OSError)
                dialogs.critical(self._w, failed, "有文件正被别的程序占着，或者没有权限。过一会儿再试。" if busy else lists.plain(error), detail=str(error) if busy else "")
        return done

    def _in_back(self, doing, work, then, servers=None):
        """后台做 work，回界面线程叫 then(结果, 错误)。servers：做完 MCP 要重连。"""
        self._host.plugin_busy = True
        if doing:
            self._send("popupNote", doing, False, True)
        root = paths.get_data_dir()

        def back(got, error):
            self._host.plugin_busy = False
            self._send("popupNote", self._host.waiting, False, True)
            then(got, error)

        def run():
            paths.set_data_dir(root)
            got = error = None
            try:
                got = work()
            except (OSError, ValueError) as e:
                error = e
            except Exception as e:                       # 不能让「正在装…」一直挂着
                paths.logger.exception("插件")
                error = ValueError(f"{type(e).__name__}：{e}")
            loop.post(lambda: back(got, error))
            if servers and error is None:
                config_apply.restart_mcp()
            paths.set_data_dir(None)
        threading.Thread(target=run, daemon=True, name="plugins").start()

    def _switch_schedule(self, task_id, on):
        try:
            schedules.switch(task_id, on)
            if not on:
                control_of(self._w).unqueue_schedule(task_id)
        except (ValueError, OSError, schedules.Unreadable) as e:
            dialogs.critical(self._w, "没改成", str(e))
        self._relist("schedules")

    def _do_rowOn(self, key, on=True):
        if (task_id := self.sheet.thing("schedules", key)) is not None:
            self._switch_schedule(task_id, on)
            return
        if (name := self.sheet.thing("plugins", key)) is not None:
            self._switch_plugin(name, on)
            return
        hook = self.sheet.thing("hooks", key)
        if hook is None:
            return
        try:
            lists.switch_hook(hook, on)
        except (ValueError, OSError) as e:
            dialogs.critical(self._w, "没改成", str(e))
            self._relist("hooks")

    def _do_rowOff(self, key):
        self._do_rowOn(key, False)

    def _do_usage(self, key):
        """翻到「用量」、换了一段时间。账本可能有十几兆，第一次放后台线程读。"""
        first, self._range = not self._range, key
        if self._runs is not None:
            self.show_usage(self._runs)
        elif first:
            threading.Thread(target=self._count, daemon=True, name="usage-stats").start()

    def _count(self):
        try:
            sessions = usage_view.index()
        except (OSError, ValueError, KeyError, TypeError):       # 会话列表读不出来：没有标题，数照样有
            sessions = {}
        self._host.counted.emit(self, (usage_stats.read(), sessions))

    def show_usage(self, runs):
        self._runs = runs
        self._send("settingsUsage", usage_view.view(runs[0], date.today(), self._range, runs[1]))

    def _sure(self, name, thing) -> bool:
        return dialogs.confirm_danger(self._w, confirm_text="删除", glyph="trash", **lists.delete_words(name, thing))

    def _delete(self, name, key, delete):
        thing = self.sheet.thing(name, key)
        if thing is None or not self._sure(name, thing):
            return
        try:
            delete(thing)
        except (OSError, ValueError) as e:
            dialogs.critical(self._w, "没删掉", str(e))
        self._relist(name)

    def _do_browse(self, key):
        item = sf.ITEMS.get(key)
        if item is None or item.kind != "folder":
            return
        path = QFileDialog.getExistingDirectory(self._w, item.label, self._picked.get(key) or sf.text_of(self.sheet.config, key))
        if path:
            self._picked[key] = path
            self._send("formSet", key, path)

    # ── 打开目录和文件：交给系统的程序（外壳去开）──

    def _open(self, path):
        if path and os.path.exists(path):
            desktop.open_path(path)
        elif path:
            dialogs.warning(self._w, "找不到", "路径不存在。", detail=path, detail_label="路径")

    def _open_made(self, make, *where):
        try:
            self._open(make(*where, self.sheet.project))
        except OSError as e:
            dialogs.critical(self._w, "没建好", "要打开的文件夹、配置文件还没有，也没能建出来。", detail=str(e))

    def _do_openMyCommands(self, _key):
        self._open_made(lists.make_commands_dir, sc.SOURCE_MINE)

    def _do_openProjectCommands(self, _key):
        self._open_made(lists.make_commands_dir, sc.SOURCE_PROJECT)

    def _do_openMyHooks(self, _key):
        self._open_made(lists.make_hooks_file, hooks.SCOPE_MINE)

    def _do_openProjectHooks(self, _key):
        self._open_made(lists.make_hooks_file, hooks.SCOPE_PROJECT)

    def _do_roles(self, _key):
        self._open(sf.folder("roles"))

    def _do_logs(self, _key):
        self._open(sf.folder("logs"))

    def _do_config(self, _key):
        self._open(sf.folder("config"))

    def _do_about(self, _key):
        lines = ["多模型 AI 桌面客户端", "", f"版本：{__version__}", *(f"{head}：{text}" for head, text in sf.ABOUT)]
        got = dialogs.choose(self._w, "灵犀 AI 助手", "\n".join(lines), [("source", "GitHub 源码", dialogs.SECONDARY), ("ok", "知道了", dialogs.PRIMARY)],
                             tone="info", stacked=False)
        if got == "source":
            desktop.open_url(sf.SOURCE_URL)


class WebSettings(Object):
    counted = Signal(object, object)             # 用量数好了：(哪个设置窗口, (运行, 会话))

    def __init__(self, popups, window):
        super().__init__(popups)
        self.counted.connect(self._on_counted)
        self._popups, self._w = popups, window
        self._open = {}                          # 开着的：编号 → Form
        self.window = None                       # 开着的设置窗口
        self.plugin_busy = False                 # 正在装、删插件
        self.waiting = ""                        # 有要点的卡在等：设置盖着看不见，在底栏说一声

    def send(self, *op):
        self._popups._view._send(*op)

    def _run(self, form) -> bool:
        """弹出来，等到存了或者取消了。"""
        popup = form.popup
        self._open[popup.id] = form
        try:
            return self._popups.wait(popup).result
        finally:
            del self._open[popup.id]
            popup.text = ""                      # 交上来的里面可能有密钥，不留着

    # ── 开 ──

    def open(self, page=""):
        """打开设置，停在 page 那一页（settings_form.PAGES 的 name；不认识的就是第一页）。已经开着就不再开一个。"""
        if self.window is not None:
            return
        self.window = SettingsWindow(self, page)
        try:
            saved = self._run(self.window)
            applied = self.window.applied
        finally:
            self.window = None
        if not saved:
            return
        self._w._on_config_applied(applied, from_settings=True)

    def edit_model(self, cm) -> dict | None:
        """编辑一条自定义模型（{} 是新建）。返回改好的，取消是 None。这里不写盘。"""
        made = []
        ok = self._run(Form("form", {"title": "自定义模型", "focus": "name", "fields": (fields := ef.model_fields(cm))}, fields=fields,
                            secrets={"api_key": str(cm.get("api_key") or "")}, save=lambda values: made.append(ef.save_model(values, cm))))
        return made[-1] if ok else None

    def credentials(self, title, fields, optional=()) -> dict | None:
        """让用户填几样凭据（connect_mcp 加服务时的 Client ID / Secret、密钥）。除了 optional 里的那几项（按 key），每一样都要填；
        返回 {项: 值}（没填的是空串），取消是 None。这里不写盘。"""
        made = []

        def save(values):
            for f in fields:
                if f["key"] not in optional and not str(values.get(f["key"]) or "").strip():
                    raise fv.Refused(f"请填「{f['label']}」。")
            made.append({f["key"]: str(values.get(f["key"]) or "").strip() for f in fields})
        view = {"title": title, "focus": fields[0]["key"], "fields": fields,
                "buttons": [{"key": "no", "text": "取消", "look": "secondary"}, {"key": "save", "text": "填好了", "look": "primary"}]}
        ok = self._run(Form("form", view, fields=fields, save=save))
        return made[-1] if ok and made else None

    def ask_credentials(self, title, fields, optional=()) -> dict | None:
        """工具在工作线程里叫：到界面线程弹 credentials，等到填完或取消。没人能填（页面没了、正在退出）是 None。"""
        box, done = {}, threading.Event()

        def show():
            try:
                box["got"] = self.credentials(title, fields, optional)
            except Exception:
                paths.logger.warning("填凭据的框没弹出来", exc_info=True)
            finally:
                done.set()
        loop.post(show)
        while not done.wait(0.5):
            if loop.quitting:
                return None
        return box.get("got")

    def edit_command(self, *, project=None, editing=None, **filled) -> str:
        """新建 / 编辑命令，存好了返回命令名，取消返回空串。filled：先填好的几项。"""
        saved = []

        def save(v):
            sc.save(v["name"], v["description"], v["body"], v["source"], project=project, replace=editing)
            saved.append(v["name"].strip())
        fields = ef.command_fields(project=project, **filled)
        view = {"title": "编辑命令" if editing is not None else "新建命令", "foot": ef.COMMAND_HINT, "focus": "body" if filled.get("name") else "name", "fields": fields}
        return saved[-1] if self._run(Form("form", view, fields=fields, save=save)) else ""

    def edit_hook(self, *, project=None, editing=None) -> str:
        """新建 / 编辑钩子，存好了返回写进的配置文件，取消返回空串。"""
        saved = []
        fields, swaps = ef.hook_fields(project, editing)
        view = {"title": "编辑钩子" if editing is not None else "新建钩子", "foot": ef.HOOK_HINT, "focus": "run" if editing is not None else "event",
                "fields": fields, "swaps": swaps}
        return saved[-1] if self._run(Form("form", view, fields=fields, save=lambda v: saved.append(ef.save_hook(v, project, editing)))) else ""

    def edit_schedule(self, *, project=None, editing=None) -> str:
        """新建 / 编辑定时任务，存好了返回编号，取消返回空串。"""
        saved = []
        fields, swaps = ef.schedule_fields(project, editing)
        view = {"title": "编辑定时任务" if editing is not None else "新建定时任务", "foot": ef.SCHEDULE_HINT, "focus": "prompt" if editing is not None else "name",
                "fields": fields, "swaps": swaps}

        def save(values):
            try:
                saved.append(ef.save_schedule(values, editing))
            except schedules.Unreadable as e:
                raise ValueError(str(e)) from e
        return saved[-1] if self._run(ScheduleForm(self, view, fields=fields, save=save)) else ""

    def relist(self, name):
        """别处把列表里的东西改了：设置开着就重列。"""
        if self.window is not None:
            self.window._relist(name)

    def edit_folders(self, project, name):
        """管理项目的附加目录。"""
        self._run(FolderWindow(self, project, name))

    def card_waits(self, on):
        """有没有要点的卡在等（ShellCards 说的）。"""
        said = WAITING if on else ""
        if said != self.waiting:
            self.waiting = said
            if self.window is not None and not self.window.popup.done:
                self.send("popupNote", self.window.popup.id, said, False, True)

    def _on_counted(self, window, runs):
        window.show_usage(runs)                  # 关了的那个发不出去（SettingsWindow._send）

    # ── 网页报上来的 ──

    def _got_formSave(self, id, values):
        if id in self._open:
            self._popups.desk.press(id, "save", values)

    def _got_formReveal(self, id, key):
        form, top = self._open.get(id), self._popups.desk.top
        if form is not None and top is form.popup and key in form.secrets:
            self.send("formSecret", id, key, form.secrets[key])

    def _got_settingsDo(self, id, what, key=""):
        w = self._open.get(id)
        if hasattr(w, "do") and (what == "usage" or self._popups.desk.counts(id)):       # 看用量只是读，刚打开的半秒也算
            w.do(what, key)
