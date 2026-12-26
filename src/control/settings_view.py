"""开着的一次设置：画什么、交上来的怎么存。弹窗怎么开、怎么问由 ui/web_settings.py 管。

- 填到一半的字在网页里，自定义模型改到一半的在这里（ModelsDraft）；点「保存」以前 config.json 一个字节都不动。
- 哪个项目打开时就定了：开着的时候对话换到别的项目，「本项目」仍然是打开时那个。
- 列表里每一行有个编号，重列一次就全换新的：晚到的点击落不到别的行上。
"""
from .. import hooks
from .. import slash_commands as sc
from . import form_view as fv
from . import settings_form as sf
from . import settings_lists as lists

BROKEN = "config.json 现在读不出来（格式不对，或者正被别的程序占着），下面显示的是默认值。改好它之前不能保存。"


class SettingsSheet:
    def __init__(self, path):
        self._path = path
        data = sf.read_disk(path)[1]
        self.broken = BROKEN if data is None else ""
        self.config = data or {}
        self.models = sf.ModelsDraft(self.config)
        self.project = lists.current_project()
        self.fields, self.secrets = [], {}
        self._things, self._n = {}, 0

    # ── 画什么 ──

    def view(self) -> list:
        self.fields.clear()
        return [{"title": page.title, "icon": page.icon, "blocks": [b for block in page.blocks for b in self._blocks(block)]} for page in sf.PAGES]

    def _blocks(self, block) -> list:
        if isinstance(block, sf.Title):
            return [{"kind": "title", "text": block.text}]
        if isinstance(block, sf.Note):
            return [{"kind": "note", "text": block.text.replace("**", "")}]
        if isinstance(block, sf.Card):
            return [{"kind": "card", "text": block.title, "hint": block.hint, "note": block.note, "fields": [self._field(i) for i in block.items]}]
        if isinstance(block, sf.Item):
            return [{"kind": "field", "fields": [self._field(block)]}]
        if isinstance(block, sf.Usage):
            return [{"kind": "usage"}]
        table = {"kind": "list", "table": self.table(block.name)}
        if block.name == "models":
            return [table, {"kind": "buttons", "buttons": [_button("addModel", "+ 添加自定义模型")]}, {"kind": "note", "text": sf.MODEL_TIP}]
        if block.name == "rules":
            return [table]
        if block.name == "memories":
            return [{"kind": "buttons", "buttons": [_button("newMemory", "＋ 记一条")]}, table]
        if block.name == "plugins":
            return [{"kind": "buttons", "buttons": [_button("installPlugin", "＋ 从文件夹安装…"), _button("installPluginZip", "＋ 从压缩包安装…")]}, table]
        if block.name == "schedules":
            return [{"kind": "buttons", "buttons": [_button("newSchedule", "＋ 新建定时任务")]}, table]
        if block.name == "commands":
            words, mine, theirs = ("newCommand", "＋ 新建命令"), ("openMyCommands", "打开我的命令文件夹"), ("openProjectCommands", "打开本项目命令文件夹")
            there = bool(sc.project_dir(self.project))
        else:
            words, mine, theirs = ("newHook", "＋ 新建钩子"), ("openMyHooks", "打开我的配置文件"), ("openProjectHooks", "打开本项目配置文件")
            there = bool(hooks.project_path(self.project))
        return [{"kind": "buttons", "buttons": [_button(*words), _button(*mine), _button(*theirs, "" if there else lists.NO_PROJECT, there)]}, table]

    def _field(self, item) -> dict:
        f = self._draw(item)
        self.fields.append(f)
        return f

    def _draw(self, item) -> dict:
        c, key, label = self.config, item.key, item.label
        if item.kind == "bool":
            return fv.tick(key, label, sf.bool_of(c, key, item.default))
        if item.kind == "model":
            return fv.pick(key, label, sf.model_of(c, key), sf.model_options(item.hint), note=item.note)
        if item.kind == "pick":
            now, offered = sf.raw_of(c, key, None), [value for _text, value in item.options]
            return fv.pick(key, label, now if now in offered else offered[0], item.options)
        if item.kind == "lines":
            return fv.lines(key, label, sf.lines_of(c, key), item.hint, item.height)
        now = sf.text_of(c, key, item.default)
        if item.kind == "secret":
            self.secrets[key] = now
            return fv.secret(key, label, now, item.hint)
        return {**fv.text(key, label, now, item.hint), "kind": "folder" if item.kind == "folder" else "text"}

    def table(self, name) -> dict:
        """一张列表现在的样子。之前发出去的编号都作废。"""
        self._things = {key: got for key, got in self._things.items() if got[0] != name}
        return lists.view(name, lambda thing: self._key(name, thing), project=self.project, models=self.models.rows)

    def _key(self, name, thing) -> str:
        self._n += 1
        key = f"{name}{self._n}"
        self._things[key] = (name, thing)
        return key

    def thing(self, name, key):
        """编号是 key 的那一行是什么；没有这一行、不是这张列表的都是 None。"""
        got = self._things.get(key)
        return got[1] if got is not None and got[0] == name else None

    # ── 存 ──

    def save(self, values) -> tuple[dict | None, list]:
        """返回 (写下的内容, [(项, 哪儿不对)])：有填错的就什么都不写。对不上这张表单、别处刚改过抛 Refused，写不进去抛 OSError。"""
        changes, bad = sf.check(fv.take(self.fields, values))
        if bad:
            return None, bad

        def change(data):
            sf.put(data, changes)
            sf.check_together(data, changes)
            self.models.merge(data)
        return sf.update(self._path, change, missing=self.config), []


def _button(what, text, tip="", enabled=True) -> dict:
    return {"what": what, "text": text, "tip": tip, "enabled": enabled}
