"""外壳里的设置窗口和三个编辑框（src/ui/web_settings.py）：真窗口、假的外壳那头，不起 Electron。

规则（改哪项变哪项、写不进去怎样、交上来的怎么核对）在 test_settings_form.py，网页那半在 web/src/popup/settings.test.tsx，真 Electron 的在 test_shell_settings_run.py。
这里要紧的：**没点保存就什么都不写**，晚到的、重复的保存不算，密钥不出去也不进日志，开着的时候来了确认卡、换了会话会怎样。
"""
import inspect
import json
import os
import typing

import pytest

import gen_web_protocol
from card_helpers import show
from src import config, hooks, paths, permission_rules, session
from src import slash_commands as sc
from src.control import popups
from src.control import settings_form as sf
from src.loop import Timer
from src.ui import web_protocol, web_settings
from test_shell_popups import GONE, answer, click, close, enter, picks, quits, save  # noqa: F401
from test_shell_view import card_id, post, spin, ui, window  # noqa: F401
from test_web_protocol import _matches

KEY, CUSTOM = "sk-fake-abcdefgh-1234", "sk-fake-custom-7777"          # 假的
CONFIG = {"_说明": "留着", "qwen_api_key": KEY, "agent_max_rounds": 5, "mcp_servers": {}, "mcp_enabled": False,
          "custom_models": [{"name": "甲", "model_id": "a", "protocol": "openai", "api_key": CUSTOM, "context_window": 9}]}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """刚露出来那半秒只在点名的用例里等。"""
    monkeypatch.setattr(popups, "SETTLE_S", 0)


@pytest.fixture
def cfg(tmp_path, monkeypatch, isolated_memory):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
    monkeypatch.setattr("src.paths.CONFIG_PATH", str(p))
    config.reload(dict(CONFIG))
    monkeypatch.setattr("src.config_apply._restart_mcp_bg", lambda: None)
    monkeypatch.setattr("src.config_apply._restart_telegram", lambda: None)
    return p


def disk(p):
    return json.loads(p.read_text(encoding="utf-8"))


def later(w, step):
    """会再弹一个框的步骤：错开一拍再做。answer 的定时器在自己的回调里不会再响，当场弹的话没人替它答。"""
    return lambda p: Timer.singleShot(0, w, lambda: step(p))


ASKS = set("addModel editModel deleteModel newCommand editCommand deleteCommand newHook editHook deleteHook newSchedule editSchedule deleteSchedule newMemory editMemory deleteMemory browse about installPlugin installPluginZip showPlugin updatePlugin deletePlugin".split())


def do(w, what, name=None, row=0):
    """点设置里的一个按钮；name 给了就是那张列表第 row 行的。"""
    def go(p):
        key = ""
        if name:
            tables = [op[2] for op in w.wire.ops("settingsList") if op[2]["name"] == name] or [
                b["table"] for page in p.view["pages"] for b in page["blocks"] if b["kind"] == "list" and b["table"]["name"] == name]
            key = [r for g in tables[-1]["groups"] for r in g["rows"]][row]["key"]
        post(w, t="settingsDo", id=p.id, what=what, key=key)
        w.chat_area._flush()
    return later(w, go) if what in ASKS else go


def then(*steps):
    """在同一个弹窗上接着做几件事。"""
    def go(p):
        for step in steps:
            step(p)
    return go


def back(w, step):
    """这个框收起以后，在露出来的那个上接着做。"""
    return lambda _p: Timer.singleShot(0, w, lambda: step(w.web_popups.desk.top))


# ── 开、存、取消 ──

@pytest.mark.parametrize("how", ["齿轮", "点名哪一页", "不认识的页", "按钮的信号"])
def test_ways_in(ui, answer, cfg, how):  # noqa: F811
    a = answer(close(ui))
    {"齿轮": lambda: post(ui, t="openSettings"), "点名哪一页": lambda: ui._open_settings_menu("hooks"), "不认识的页": lambda: ui._open_settings_menu("没有"),
     "按钮的信号": lambda: ui._open_settings_menu(False)}[how]()
    v = a.views[0]
    assert v["kind"] == "settings" and v["pages"][v["page"]]["title"] == ("钩子" if how == "点名哪一页" else "模型")
    assert [link["what"] for link in v["links"]] == ["roles", "logs", "config", "about"]


def test_only_one_at_a_time(ui, answer, cfg):  # noqa: F811
    def again(p):
        ui._open_settings_menu()
        post(ui, t="openSettings")
        assert ui.chat_area.popups.desk.open == [p]
        close(ui)(p)
    answer(again)
    ui._open_settings_menu()


def test_saving_writes_and_takes_effect_at_once(ui, answer, cfg):  # noqa: F811
    answer(save(ui, agent_max_rounds="12", deepseek_api_key="sk-fake-ds"))
    ui._open_settings_menu()
    assert disk(cfg) == CONFIG | {"agent_max_rounds": 12, "deepseek_api_key": "sk-fake-ds"}
    assert (config.AGENT_MAX_ROUNDS, config.DEEPSEEK_API_KEY) == (12, "sk-fake-ds")
    assert ui.wire.told("toast")[-1] == "设置已保存，已生效" and ui.web_popups.settings.window is None


def test_the_same_save_counts_once(ui, answer, cfg):  # noqa: F811
    """连点两下、收起以后才到的：编号已经用过了。"""
    ids = []

    def twice(p):
        ids.append(p.id)
        save(ui, agent_max_rounds="12")(p)
        save(ui, agent_max_rounds="13")(p)
    answer(twice)
    ui._open_settings_menu()
    post(ui, t="formSave", id=ids[0], values={"agent_max_rounds": "14"})
    post(ui, t="settingsDo", id=ids[0], what="newCommand")
    post(ui, t="formReveal", id=ids[0], key="qwen_api_key")
    ui.chat_area._flush()
    assert disk(cfg)["agent_max_rounds"] == 12 and ui.wire.ops("formSecret") == [] and ui.chat_area.popups.desk.open == []


def test_a_save_in_the_first_half_second_does_not_count(ui, answer, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(popups, "SETTLE_S", 60)

    def early(p):
        save(ui, agent_max_rounds="12")(p)
        post(ui, t="settingsDo", id=p.id, what="about")
        assert not p.done and ui.chat_area.popups.desk.top is p
        close(ui)(p)
    answer(early)
    ui._open_settings_menu()
    assert disk(cfg) == CONFIG


NO = {"取消": lambda w: lambda p: post(w, t="popupPress", id=p.id, key="no", text=""), "Esc 和 ×": close, "停在「取消」上按回车": lambda w: lambda p: post(w, t="popupEnter", id=p.id, on="no", text=""),
      **{k: (lambda go: lambda w: lambda _p: go(w))(go) for k, go in GONE.items()}}


@pytest.mark.parametrize("how", NO)
def test_without_a_save_nothing_is_written(ui, answer, quits, cfg, monkeypatch, how):  # noqa: F811
    """改过一条自定义模型、填错过一次、再没点保存：config.json 一个字节都不动。"""
    raw, stamp = cfg.read_bytes(), cfg.stat().st_mtime_ns
    applied = []
    monkeypatch.setattr(ui, "_on_config_applied", lambda *a, **k: applied.append(a))
    gone = []

    def leave(p):
        gone.append(p)
        assert ui.wire.ops("settingsList")[-1][2]["groups"][0]["rows"][0]["name"] == "改过"
        NO[how](ui)(p)
    answer(do(ui, "editModel", "models"), then(save(ui, name="改过"), back(ui, leave)))
    ui._open_settings_menu()
    assert gone[0].done and cfg.read_bytes() == raw and cfg.stat().st_mtime_ns == stamp and applied == []


def test_hidden_or_from_an_old_page_does_not_count(ui, answer, cfg):  # noqa: F811
    def later(p):
        post(ui, page="别的页", t="formSave", id=p.id, values={"agent_max_rounds": "12"})
        ui.heard('{"stand": [false, false]}')
        save(ui, agent_max_rounds="12")(p)
        ui.heard('{"stand": [true, true]}')
        assert not p.done
        close(ui)(p)
    answer(later)
    ui._open_settings_menu()
    assert disk(cfg) == CONFIG


# ── 没填对、写不进去 ──

def test_a_wrong_number_says_which_and_stays(ui, answer, cfg):  # noqa: F811
    raw = cfg.read_bytes()
    a = answer(later(ui, save(ui, agent_max_rounds="很多", claude_code_model="x")), then(click(ui, "确定"), back(ui, save(ui, agent_max_rounds="8"))))
    ui._open_settings_menu()
    assert "单次交互的最大轮次：很多" in a.views[1]["detail"] and a.views[1]["tone"] == "warning"
    assert ui.wire.ops("formBad")[0][2] == ["agent_max_rounds"] and ui.wire.ops("popupNote")[0][2:] == ["还没有保存", True, True]
    assert raw != cfg.read_bytes() and disk(cfg) == CONFIG | {"agent_max_rounds": 8}, "改好以后能存，刚才那次的别的项没有混进来"


def test_when_it_cannot_be_written_it_says_so_and_stays(ui, answer, cfg, monkeypatch):  # noqa: F811
    raw = cfg.read_bytes()
    monkeypatch.setattr(sf, "_replace", lambda *a: (_ for _ in ()).throw(PermissionError(13, "正被占着")))

    def still_there(p):
        click(ui, "知道了")(p)
        Timer.singleShot(0, ui, lambda: close(ui)(ui.web_popups.desk.top))
    a = answer(later(ui, save(ui, qwen_api_key="sk-fake-justtyped-55")), still_there)
    ui._open_settings_menu()
    assert a.views[1]["title"] == "保存失败" and "正被占着" in a.views[1]["detail"] and "sk-fake-justtyped" not in json.dumps(a.views)
    assert cfg.read_bytes() == raw and config.CLOUD_API_KEY == KEY and "设置已保存" not in str(ui.wire.told("toast"))


def test_a_broken_file_is_said_up_front_and_never_overwritten(ui, answer, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sf.time, "sleep", lambda s: None)
    cfg.write_text('{"qwen_api_key": ', encoding="utf-8")

    def try_it(p):
        assert "读不出来" in p.view["banner"]
        save(ui, agent_max_rounds="12")(p)
        ui.chat_area._flush()
        assert "没有写入" in ui.wire.ops("popupNote")[-1][2] and not p.done
        close(ui)(p)
    answer(try_it)
    ui._open_settings_menu()
    assert cfg.read_text(encoding="utf-8") == '{"qwen_api_key": '


@pytest.mark.parametrize("event", [
    {"t": "formSave", "values": {"mcp_servers": {"x": {"command": "calc"}}}}, {"t": "formSave", "values": {"custom_models": "x"}}, {"t": "formSave", "values": "x"},
    {"t": "formSave", "values": {"remote_control.mode": "别的"}}, {"t": "formSave", "values": {"agent_max_rounds": 12}}, {"t": "formSave"},
    {"t": "popupPress", "key": "save", "text": "x"}, {"t": "popupEnter", "on": "save", "text": "x"}, {"t": "popupPress", "key": "save", "text": {"agent_max_rounds": "12"}, "x": 1},
    {"t": "settingsDo", "what": "revoke", "key": "r1"}, {"t": "settingsDo", "what": "没有"}, {"t": "settingsDo", "what": "__init__"}, {"t": "settingsDo", "what": ["about"]},
    {"t": "settingsDo", "what": "browse", "key": "qwen_api_key"}, {"t": "settingsDo", "what": "deleteCommand", "key": "../x"}, {"t": "settingsDo", "what": "editModel", "key": {}}])
def test_what_the_page_makes_up_does_nothing(ui, answer, cfg, event):  # noqa: F811
    permission_rules.add_rule("command", "git", None)
    raw = cfg.read_bytes()

    def forge(p):
        post(ui, id=p.id, **event)
        assert ui.chat_area.popups.desk.open == [p] and not p.done
        close(ui)(p)
    answer(forge)
    ui._open_settings_menu()
    assert cfg.read_bytes() == raw and len(permission_rules.list_rules()) == 1 and not ui.wire.told("pick") and not ui.wire.told("open")


def test_a_forms_save_does_not_answer_another_dialog(ui, answer, caplog):  # noqa: F811
    """表单的「保存」只对表单算：拿它去交「编辑固定限制」、确认删除，都不算。"""
    from src.control.pinned_limits import LimitsForm
    said = []
    form = LimitsForm(session.get_active())
    form.save = lambda text: said.append(text) or ""

    def forge(p):
        for key in ("save", "b1"):
            post(ui, t="formSave", id=p.id, values={key: "x"})
        assert not p.done
        close(ui)(p)
    answer(forge, forge)
    assert ui.web_popups.edit_limits(form) is False and said == []
    assert ui._chat_control.ui.confirm_delete_session("x") is False


# ── 密钥 ──

def said_to_page(w):
    w.chat_area._flush()
    return json.dumps(w.wire.said, ensure_ascii=False)


def test_a_key_goes_out_only_when_its_eye_is_clicked(ui, answer, cfg, caplog):  # noqa: F811
    def look(p):
        assert KEY not in said_to_page(ui) and CUSTOM not in said_to_page(ui)
        for bad in ({"id": "别的", "key": "qwen_api_key"}, {"id": p.id, "key": "claude_code_model"}, {"id": p.id, "key": "custom_models"}, {"id": p.id, "key": "没有"}):
            post(ui, t="formReveal", **bad)
        assert ui.wire.ops("formSecret") == [] and KEY not in said_to_page(ui)
        post(ui, t="formReveal", id=p.id, key="qwen_api_key")
        ui.chat_area._flush()
        assert ui.wire.ops("formSecret") == [["formSecret", p.id, "qwen_api_key", KEY]]
        do(ui, "editModel", "models")(p)

    def model(p):
        field = next(f for f in p.view["fields"] if f["key"] == "api_key")
        assert field["tail"] == CUSTOM[-4:] and field["value"] == "" and CUSTOM not in said_to_page(ui)
        post(ui, t="formReveal", id=p.id, key="api_key")
        ui.chat_area._flush()
        assert ui.wire.ops("formSecret")[-1][3] == CUSTOM
        under = ui.chat_area.popups.desk.open[0]
        post(ui, t="formReveal", id=under.id, key="qwen_api_key")
        ui.chat_area._flush()
        assert len(ui.wire.ops("formSecret")) == 2, "盖在底下的不给"
        close(ui)(p)
        Timer.singleShot(0, ui, lambda: close(ui)(ui.web_popups.desk.top))
    with caplog.at_level("DEBUG"):
        answer(look, model)
        ui._open_settings_menu()
    assert KEY not in caplog.text and CUSTOM not in caplog.text


TYPED = "sk-fake-justtyped-9876"


@pytest.mark.parametrize("trouble", ["一切正常", "处理时出错", "多了一项", "不是最上面那个", "热更新出错"])
def test_a_typed_key_never_reaches_the_log(ui, answer, cfg, caplog, monkeypatch, trouble):  # noqa: F811
    from src import config_apply
    if trouble == "处理时出错":
        monkeypatch.setattr(sf, "check", lambda values: (_ for _ in ()).throw(RuntimeError(f"坏了 {values}")))
        monkeypatch.setattr(web_settings.dialogs, "critical", lambda *a, **k: (_ for _ in ()).throw(RuntimeError(str(k))))
    if trouble == "热更新出错":
        monkeypatch.setattr(config_apply, "reload_and_apply", lambda data: (_ for _ in ()).throw(ValueError(str(data))))
    more = {TYPED: 1} if trouble == "多了一项" else {}

    def go(p):
        post(ui, t="formSave", id="别的" if trouble == "不是最上面那个" else p.id, values={"qwen_api_key": TYPED}, **more)
        if not p.done:
            close(ui)(p)
    with caplog.at_level("DEBUG"):
        answer(go)
        ui._open_settings_menu()
    assert (disk(cfg)["qwen_api_key"] == TYPED) is (trouble in ("一切正常", "热更新出错"))
    assert TYPED not in caplog.text and TYPED[:12] not in caplog.text
    if trouble in ("处理时出错", "多了一项", "热更新出错"):
        assert "没处理成" in caplog.text or "热更新失败" in caplog.text, "出过错还是要记一笔"
    assert TYPED not in said_to_page(ui)


def test_nothing_is_kept_after_it_closes(ui, answer, cfg):  # noqa: F811
    kept = []
    answer(then(kept.append, save(ui, qwen_api_key=TYPED)))
    ui._open_settings_menu()
    assert kept[0].text == "" and ui.web_popups.settings._open == {}


# ── 自定义模型：点了「保存」才写 ──

def test_models_are_edited_in_place_and_written_with_the_rest(ui, answer, cfg):  # noqa: F811
    from src import models

    def add(p):
        save(ui, name="新", model_id="")(p)
        ui.chat_area._flush()
        assert ui.wire.ops("popupNote")[-1][2] == "请填「Model ID」。" and not p.done
        save(ui, name="新", model_id="n", api_key="sk-fake-new-model")(p)
        back(ui, do(ui, "editModel", "models", 1))(p)

    def edit(p):
        assert next(f for f in p.view["fields"] if f["key"] == "api_key")["tail"] == "odel"
        save(ui, name="新的")(p)
        back(ui, do(ui, "deleteModel", "models"))(p)

    def finish(p):
        assert disk(cfg) == CONFIG, "还没点保存就写了"
        save(ui)(p)
    answer(do(ui, "addModel"), add, edit, then(enter(ui), back(ui, do(ui, "deleteModel", "models"))), then(click(ui, "删除"), back(ui, finish)))
    ui._open_settings_menu()
    assert disk(cfg)["custom_models"] == [{"name": "新的", "model_id": "n", "protocol": "openai", "api_key": "sk-fake-new-model", "supports_vision": False, "supports_thinking": False}]
    assert "⚙ 新的" in [m[0] for m in models.MODEL_LIST]


# ── 当场生效的几样 ──

def test_a_rule_is_taken_back_at_once(ui, answer, cfg):  # noqa: F811
    sess = session.get_active()
    permission_rules.add_rule("command", "git", None)
    sess.command_prefix_allowlist.add("git")

    def go(p):
        do(ui, "revoke", "rules")(p)
        assert permission_rules.list_rules() == [] and "git" not in sess.command_prefix_allowlist
        assert ui.wire.ops("settingsList")[-1][2]["empty"]
        close(ui)(p)
    answer(go)
    ui._open_settings_menu()


def test_a_rule_that_could_not_be_taken_back_is_said(ui, answer, cfg, monkeypatch):  # noqa: F811
    permission_rules.add_rule("command", "git", None)
    monkeypatch.setattr(permission_rules, "_save", lambda data: False)
    a = answer(later(ui, do(ui, "revoke", "rules")), then(click(ui, "知道了"), back(ui, close(ui))))
    ui._open_settings_menu()
    assert a.views[1]["title"] == "没撤销成" and len(permission_rules.list_rules()) == 1


def test_the_page_cannot_add_a_rule_or_trust_a_hook():
    """设置里只有撤销和 Qt 版那几样，没有放行、信任的口子。"""
    acts = {n.removeprefix("_do_") for n in vars(web_settings.SettingsWindow) if n.startswith("_do_")}
    folders = {"addFolder", "dropFolder"}            # 附加目录那个小框的：加哪个是用户在系统的对话框里选的，网页给不了路径（test_extra_folders_ui.py）
    assert not acts & folders and acts == set(typing.get_args(web_protocol.SetAction)) - folders == {
        "addModel", "editModel", "deleteModel", "revoke", "newCommand", "editCommand", "deleteCommand", "openMyCommands", "openProjectCommands", "newHook", "editHook",
        "deleteHook", "rowOn", "rowOff", "newSchedule", "editSchedule", "deleteSchedule", "runSchedule", "newMemory", "editMemory", "deleteMemory", "keepMemory", "dropMemory", "openMyHooks", "openProjectHooks", "installPlugin", "installPluginZip", "showPlugin",
        "updatePlugin", "deletePlugin", "browse", "roles", "logs", "config", "about", "usage"}


def test_commands_are_made_changed_and_deleted_at_once(ui, answer, cfg):  # noqa: F811
    sc.save("old", "旧的", "x", sc.SOURCE_MINE)

    answer(do(ui, "editCommand", "commands"), then(save(ui, name="new", body="y"), back(ui, do(ui, "deleteCommand", "commands"))),
           then(enter(ui), back(ui, then(lambda p: sc.find("new") or pytest.fail("回车也删了"), do(ui, "deleteCommand", "commands")))),
           then(click(ui, "删除"), back(ui, close(ui))))
    ui._open_settings_menu()
    assert sc.find("old") is None and sc.find("new") is None and disk(cfg) == CONFIG
    assert "/old" in ui.wire.ops("popup")[0][1]["pages"][5]["blocks"][3]["table"]["groups"][0]["rows"][0]["name"]


def test_hooks_are_switched_changed_and_deleted_at_once(ui, answer, cfg):  # noqa: F811
    hooks.save_hook(hooks.Hook("PreToolUse", "python guard.py", name="守门", match=("Bash",)), hooks.SCOPE_MINE)
    mine = lambda: hooks.all_hooks(None)[0]  # noqa: E731

    def switch(p):
        do(ui, "rowOff", "hooks")(p)
        assert mine()[0].enabled is False
        do(ui, "editHook", "hooks")(p)

    def edit(p):
        assert p.view["focus"] == "run" and {f["key"]: f.get("value") for f in p.view["fields"]}["match"] == "Bash"
        save(ui, timeout="0")(p)
        ui.chat_area._flush()
        assert "1 到 1800" in ui.wire.ops("popupNote")[-1][2] and not p.done
        save(ui, event="Stop", run="pytest -q", timeout="9")(p)
        back(ui, then(lambda _p: checked(), do(ui, "deleteHook", "hooks")))(p)

    def checked():
        h, = mine()
        assert (h.event, h.run, h.match, h.timeout, h.enabled) == ("Stop", "pytest -q", (), 9, False), "关着的改完还是关着"
    answer(switch, edit, then(click(ui, "删除"), back(ui, close(ui))))
    ui._open_settings_menu()
    assert mine() == []


def test_a_hook_that_is_gone_from_the_file_is_said(ui, answer, cfg):  # noqa: F811
    hooks.save_hook(hooks.Hook("Stop", "x"), hooks.SCOPE_MINE)

    def gone(p):
        with open(hooks.mine_path(), "w", encoding="utf-8") as f:
            f.write("{}")
        later(ui, do(ui, "rowOff", "hooks"))(p)
    a = answer(gone, then(click(ui, "知道了"), back(ui, close(ui))))
    ui._open_settings_menu()
    assert "已经没有这个钩子" in a.views[1]["text"] and ui.wire.ops("settingsList")[-1][2]["empty"]


def test_a_project_hook_still_asks_for_trust(ui, answer, cfg, tmp_path, monkeypatch):  # noqa: F811
    """在设置里存到本项目不等于信任：第一次跑之前照样要问。"""
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setattr("src.control.settings_lists.current_project", lambda: str(proj))
    answer(do(ui, "newHook"), then(lambda p: save(ui, run="x", scope="project")(p), back(ui, close(ui))))
    ui._open_settings_menu()
    path = hooks.project_path(str(proj))
    assert hooks.load_file(path, hooks.SCOPE_PROJECT)[0][0].run == "x"
    assert not hooks.is_trusted(str(proj), hooks.file_digest(path))


# ── 打开目录、选文件夹、关于 ──

@pytest.mark.parametrize("what, ends", [("roles", "roles"), ("logs", ""), ("config", ""), ("openMyCommands", "commands"), ("openMyHooks", "hooks.json")])
def test_links_open_outside(ui, answer, cfg, what, ends):  # noqa: F811
    answer(then(do(ui, what), close(ui)))
    ui._open_settings_menu()
    got = ui.wire.told("open")
    assert len(got) == 1 and got[0].endswith(ends)
    if what == "config":
        assert got[0].replace("/", "\\") == str(cfg.parent)
    if what == "roles":
        assert os.path.normpath(got[0]) == os.path.normpath(paths.roles_dir()), "用户自己的那份，不是程序目录里的"


def test_without_a_project_its_buttons_do_nothing(ui, answer, cfg):  # noqa: F811
    a = answer(then(do(ui, "openProjectCommands"), do(ui, "openProjectHooks"), close(ui)))
    ui._open_settings_menu()
    buttons = {b["what"]: b for page in a.views[0]["pages"] for block in page["blocks"] for b in block.get("buttons", ())}
    assert not buttons["openProjectCommands"]["enabled"] and not buttons["openProjectHooks"]["enabled"] and buttons["openProjectHooks"]["tip"]
    assert ui.wire.told("open") == []


def test_picking_the_workspace_folder(ui, answer, cfg):  # noqa: F811
    browse = later(ui, lambda p: post(ui, t="settingsDo", id=p.id, what="browse", key="default_workspace"))
    answer(browse, then(picks(ui, "D:\\甲"), back(ui, browse)), then(picks(ui), back(ui, close(ui))))
    ui._open_settings_menu()
    assert ui.wire.ops("formSet") == [["formSet", ui.wire.ops("popup")[0][1]["id"], "default_workspace", "D:/甲"]], "没选就不动"
    assert [p["at"] for p in ui.wire.told("pick")] == ["", "D:/甲"] and disk(cfg) == CONFIG


def test_about_is_plain_words_and_a_button(ui, answer, cfg):  # noqa: F811
    a = answer(do(ui, "about"), then(click(ui, "GitHub"), back(ui, close(ui))))
    ui._open_settings_menu()
    assert "版本：" in a.views[1]["text"] and "<" not in a.views[1]["text"] and ui.wire.told("open") == [sf.SOURCE_URL]


# ── 开着的时候别的事照来 ──

def test_a_card_that_comes_while_it_is_open(ui, answer, cfg):  # noqa: F811
    """确认卡送到了但盖在底下：点不了，不算同意也不算拒绝，底栏说一声；关掉设置就能点。"""
    got = {}

    def meanwhile(p):
        got["holder"], got["done"] = show(ui, "command", session.get_active())
        spin(lambda: ui.wire.ops("popupNote"), what="底栏说一声")
        assert ui.wire.ops("popupNote")[-1] == ["popupNote", p.id, web_settings.WAITING, False, True]
        post(ui, t="cardPress", id=card_id(ui, "command"), action="allow")
        assert not got["done"].is_set()
        close(ui)(p)
    answer(meanwhile)
    ui._open_settings_menu()
    assert not got["done"].is_set()
    a = answer(close(ui))
    ui._open_settings_menu()
    assert a.views[0]["note"] == web_settings.WAITING, "卡先来的，打开时就写着"
    post(ui, t="cardPress", id=card_id(ui, "command"), action="allow")
    assert got["holder"]["allow"] is True and ui.web_popups.settings.waiting == ""


def test_a_notice_that_comes_while_it_is_open(ui, answer, cfg, monkeypatch):  # noqa: F811
    """窗口不在最前时来了要点的：通知照弹。点了通知换到那个对话，设置还开着，接着填、接着存。"""
    went, got = [], {}
    monkeypatch.setattr(ui, "_load_session", went.append)
    monkeypatch.setattr(ui._notices, "take_target", lambda: "那个对话")

    def meanwhile(p):
        ui.heard('{"stand": [true, false]}')
        got["holder"], got["done"] = show(ui, "command", session.get_active())
        spin(lambda: ui.wire.told("notify"), what="通知")
        ui.heard('{"stand": [true, true]}')
        ui.heard('{"noticed": true}')
        assert went == ["那个对话"] and ui.chat_area.popups.desk.open == [p] and not got["done"].is_set()
        save(ui, agent_max_rounds="12")(p)
    answer(meanwhile)
    ui._open_settings_menu()
    assert disk(cfg)["agent_max_rounds"] == 12 and not got["done"].is_set()


def test_another_dialog_on_top_leaves_the_settings_alone(ui, answer, cfg):  # noqa: F811
    """设置开着时别处来了一个框：先答它，这时交上来的保存不算；答完设置还在。"""
    ctl, order = ui._chat_control.ui, []

    def another(p):
        Timer.singleShot(0, ui, lambda: order.append(ctl.confirm_delete_session("x")))

    def on_top(p):
        under = ui.web_popups.desk.open[0]
        save(ui, agent_max_rounds="12")(under)
        assert not under.done and disk(cfg) == CONFIG
        click(ui, "删除")(p)
        Timer.singleShot(20, ui, lambda: save(ui, agent_max_rounds="13")(under))
    answer(another, on_top)
    ui._open_settings_menu()
    assert order == [True] and disk(cfg)["agent_max_rounds"] == 13


def test_the_conversation_changes_underneath(ui, answer, cfg, monkeypatch, tmp_path):  # noqa: F811
    """点了通知会换会话：设置照开着，「本项目」还是打开时那个，不会存到别的项目里去。"""
    one, two = tmp_path / "one", tmp_path / "two"
    here = session.get_active()
    monkeypatch.setattr(here, "project", str(one), raising=False)
    other = session.Session()
    other.project = str(two)

    def moved(p):
        session.set_active(other)
        do(ui, "newCommand")(p)
    answer(moved, then(save(ui, name="x", body="y", source="project"), back(ui, close(ui))))
    try:
        ui._open_settings_menu()
    finally:
        session.set_active(here)
    assert (one / ".lingxi" / "commands" / "x.md").is_file() and not two.exists()


def test_quitting_while_an_editor_is_open_on_top(ui, answer, quits, cfg):  # noqa: F811
    answer(do(ui, "newHook"), lambda _p: ui.heard('{"quit": true}'))
    ui._open_settings_menu()
    assert quits and hooks.all_hooks(None)[0] == [] and disk(cfg) == CONFIG


# ── 发出去的都合协议 ──

def test_everything_sent_fits_the_protocol(ui, answer, cfg):  # noqa: F811
    permission_rules.add_rule("command", "git", None)
    sc.save("old", "", "x", sc.SOURCE_MINE)
    hooks.save_hook(hooks.Hook("Stop", "x"), hooks.SCOPE_MINE)

    def first(p):
        post(ui, t="formReveal", id=p.id, key="qwen_api_key")
        do(ui, "revoke", "rules")(p)
        do(ui, "newHook")(p)
    answer(first, then(close(ui), back(ui, do(ui, "editModel", "models"))), then(close(ui), back(ui, do(ui, "editCommand", "commands"))),
           then(close(ui), back(ui, save(ui, agent_max_rounds="x"))),
           then(click(ui, "确定"), back(ui, lambda p: post(ui, t="settingsDo", id=p.id, what="browse", key="default_workspace"))),
           then(picks(ui, "D:\\x"), back(ui, close(ui))))
    ui._open_settings_menu()
    ui.chat_area._flush()
    ops = dict(gen_web_protocol.members(web_protocol.OuterOps))
    sent = [op for m in ui.wire.said for op in m.get("ops", ()) if op[0] in ops]
    assert {"popup", "formSecret", "formSet", "formBad", "settingsList"} <= {op[0] for op in sent}
    for name, *args in sent:
        hints = typing.get_type_hints(ops[name], include_extras=True)
        for p, value in zip(inspect.signature(ops[name]).parameters, args, strict=True):
            assert _matches(value, hints[p]), f"{name} 的 {p} 不符合协议: {value!r}"[:600]


def test_trying_the_shell_with_a_real_config_works_on_a_copy(tmp_path):
    """run_shell.py --config：设置能打开了，点保存不能改到用户平时那份。"""
    import os

    import run_shell
    real, data = tmp_path / "real.json", tmp_path / "data"
    real.write_text(json.dumps(CONFIG), encoding="utf-8")
    env = run_shell.prepare(str(data), str(real))
    assert os.path.dirname(env["LINGXI_CONFIG_PATH"]) == str(data)
    sf.update(env["LINGXI_CONFIG_PATH"], lambda d: d.update(agent_max_rounds=1))
    assert disk(real) == CONFIG and disk(data / "config.json")["agent_max_rounds"] == 1
    assert run_shell.prepare(str(data), env["LINGXI_CONFIG_PATH"])["LINGXI_CONFIG_PATH"] == env["LINGXI_CONFIG_PATH"], "指的就是抄来的那份：不自己抄自己"
