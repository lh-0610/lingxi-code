"""外壳日常几样的规则（src/control/notices.py、leaving.py、presence.py，electron/place.ts）：不起 Electron 窗口。

接在窗口上的样子在 test_shell_tray.py，真 Electron 的在 test_shell_daily.py。窗口接上去的样子另见 test_desktop_notify.py、test_close_to_tray.py。
"""
import json
import os
import re
import shutil
import subprocess

import pytest

import run_shell
from src import config, session
from src.control import leaving, notices, presence

ELECTRON = os.path.join(run_shell.ROOT, "electron")               # 源码（.ts）；编译出来、真跑的在 dist/


# ── 窗口藏着 ──

def test_nothing_done_on_a_hidden_window_counts():
    p = presence.Presence()
    p.tell(False, False)
    for event in ("cardPress", "askNext", "enter", "sendClick", "escape", "newChat", "popupPress", "popupEnter", "popupClose", "openSession", "没见过的"):
        for action in (None, "allow", "deny"):
            assert not p.lets_in(event, action), event
    for event in ("typed", "cardText", "cardDrawn", "popupDrawn", "ready", "painted"):
        assert p.lets_in(event), "报打了什么字、画好了没有这类照收，不然两边对不上"


def test_half_a_second_after_it_shows_again(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(presence.time, "monotonic", lambda: now[0])
    p = presence.Presence()
    assert p.lets_in("cardPress", "allow"), "一直露着：不用多等"
    assert p.tell(False, False) == (True, False)
    now[0] += 600
    assert p.tell(True, True) == (True, True)
    now[0] += 0.3
    for event, action in (("cardPress", "allow"), ("cardPress", "remember"), ("cardPress", "enter"), ("cardPress", ["deny"]), ("askNext", None), ("askPick", None)):
        assert not p.lets_in(event, action), (event, action)
    for no in ("deny", "cancel", "skip"):
        assert p.lets_in("cardPress", no), "拒绝随时都算"
    assert p.lets_in("openSession")
    assert p.tell(True, True) == (False, False), "说第二遍不重新等"
    now[0] += 0.2
    assert p.lets_in("cardPress", "allow")


def test_what_the_page_writes_there_cannot_break_it():
    p = presence.Presence()
    p.tell(False, False)
    for odd in ({"a": 1}, ["ready"], None, 7):
        assert not p.lets_in(odd, odd)


def test_python_waits_a_little_less_than_the_page():
    """比网页长的话，用户在网页上点得着、这边却不认。"""
    with open(os.path.join(run_shell.ROOT, "web", "src", "composer", "Cards.tsx"), encoding="utf-8") as f:
        page = int(re.search(r"SETTLE_MS = (\d+)", f.read())[1])
    assert 0.8 * page <= presence.SETTLE_S * 1000 < page


# ── 退出、重启前问一句 ──

class Shell:
    """扮外壳和界面。answers：一次次问的时候怎么答；是函数就叫它（问着的时候又发生了什么）。"""

    def __init__(self, busy="1 个对话还在运行", *answers):
        self.busy, self.answers, self.told, self.asked, self.shown = busy, list(answers), [], [], 0
        self.leaving = leaving.Leaving(lambda: self.busy, self.show, self.ask, lambda what, how, words: self.told.append((what, how, words)))

    def show(self):
        self.shown += 1

    def ask(self, spec):
        self.asked.append(spec)
        got = self.answers.pop(0)
        return got() if callable(got) else got

    def said(self):
        return [t[0] for t in self.told]


@pytest.mark.parametrize("how", ["quit", "restart"])
def test_nothing_running_just_goes(how):
    s = Shell("")
    s.leaving.want(how)
    assert s.told == [("go", how, {})] and not s.asked and not s.shown


@pytest.mark.parametrize("how", ["quit", "restart"])
def test_running_work_is_asked_about_first(how):
    s = Shell("2 个对话还在运行", False, True)
    s.leaving.want(how)
    assert s.said() == ["asking"] and s.shown == 1, "没答应就什么都不变"
    s.leaving.want(how)
    assert s.said() == ["asking", "asking", "go"] and s.told[-1][1] == how
    assert s.asked[0]["text"].startswith("2 个对话还在运行") and s.asked[0]["danger"] and s.asked[0]["escape"] == "cancel"


def test_asking_again_and_again_never_means_yes():
    s = Shell("1 个对话还在运行")

    def meanwhile():
        for _ in range(3):
            s.leaving.want("quit")
        assert len(s.asked) == 1 and s.said() == ["asking"] * 4 and s.shown == 4, "只是把框再拿到眼前"
        return False
    s.answers = [meanwhile]
    s.leaving.want("quit")
    assert "go" not in s.said()
    s.answers = [True]
    s.leaving.want("quit")
    assert s.said()[-1] == "go", "上一次问完了，这次重新问"


def test_when_nobody_can_answer_the_shell_asks_instead():
    s = Shell("1 个后台命令还在运行", None)
    s.leaving.want("quit")
    assert s.said() == ["asking", "outside"]
    words = s.told[-1][2]
    assert "1 个后台命令" in words["text"] and words["yes"] == "仍然退出" and "退出" in words["title"]


def test_already_on_the_way_out():
    s = Shell("1 个对话还在运行")

    def closed():                            # 问着的时候断线了
        s.leaving.over = True
        return None
    s.answers = [closed]
    s.leaving.want("quit")
    s.leaving.want("quit")
    assert s.said() == ["asking"]


def test_an_unknown_wish_is_ignored():
    s = Shell("")
    s.leaving.want("format")
    assert not s.told


@pytest.mark.parametrize("chats,commands,words", [(0, 0, ""), (2, 0, "2 个对话还在运行"), (0, 1, "1 个后台命令还在运行"), (2, 1, "2 个对话、1 个后台命令还在运行")])
def test_how_the_work_is_counted(chats, commands, words):
    assert leaving.running_work(chats, commands) == words


# ── 通知 ──

@pytest.fixture
def notes(monkeypatch):
    for name, on in (("CONFIRM", True), ("DONE", True), ("CONTENT", False)):
        monkeypatch.setattr(config, f"DESKTOP_NOTIFY_{name}", on)
    return notices.Notices()


def talk(title="对话"):
    s = session.Session()
    s.current_session_title = title
    return s


def test_what_is_said_and_when(notes, monkeypatch):
    s = talk("东京\n飞哈尔滨 <b>机票</b>")
    assert notes.make(s, "done", "密码是 123", True) is None, "你正看着"
    assert notes.make(s, "done", "密码是 123", False) == ("回复完了 · 东京 飞哈尔滨 <b>机票</b>", "点这里回到灵犀看看"), "默认不带内容"
    assert notes.make(s, "done", "又一次", False) is None, "回来之前同一件事只说一次"
    assert notes.make(s, "confirm", "x", False) and notes.make(talk(), "done", "x", False), "别的事、别的对话照说"
    notes.came_back()
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONTENT", True)
    assert notes.make(s, "ask", "第一行\n第二行", False)[1] == "第一行 第二行"
    assert len(notes.make(s, "done", "字" * 500, False)[1]) == notices.DETAIL_CHARS
    monkeypatch.setattr(config, "DESKTOP_NOTIFY_CONFIRM", False)
    notes.came_back()
    assert notes.make(s, "confirm", "x", False) is None and notes.make(s, "ask", "x", False) is None


def test_seeing_it_does_not_use_it_up(notes):
    s = talk()
    notes.make(s, "confirm", "x", True)
    assert notes.make(s, "confirm", "x", False), "在最前时没弹，不算弹过"


def test_where_a_click_leads(notes):
    s = talk()
    s.current_session_id = "20261224_000000"
    session.register(s)
    try:
        notes.make(s, "done", "", False)
        assert notes.take_target() == "20261224_000000" and notes.take_target() == "", "只用一次"
        notes.make(s, "ask", "", False)
        session.drop(s.key)
        assert notes.take_target() == "", "那个对话已经不在了"
    finally:
        session.drop(s.key)


# ── 窗口上次摆在哪 ──

def node(code):
    """跑一段 Node：借 electron.exe 当 Node 用（不开窗口），没有就用装着的 Node。"""
    exe = run_shell.electron() or shutil.which("node")
    if not exe:
        pytest.skip("没有 electron.exe，也没有 Node")
    out = subprocess.run([exe, "-e", code], cwd=os.path.join(ELECTRON, "dist"), env={**os.environ, "ELECTRON_RUN_AS_NODE": "1"}, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    assert out.returncode == 0, out.stderr.decode("utf-8", "replace")
    return json.loads(out.stdout)


def test_the_window_comes_back_where_it_was():
    here, right = {"x": 0, "y": 0, "width": 1700, "height": 1000}, {"x": 1700, "y": 0, "width": 1900, "height": 1040}
    usual = {"x": 300, "y": 80, "width": 1200, "height": 820}
    cases = {
        "照旧": (usual, [here], usual),
        "在旁边那块屏上": ({**usual, "x": 2000}, [here, right], {**usual, "x": 2000}),
        "那块屏拔了：只留大小": ({**usual, "x": 2000}, [here], {"width": 1200, "height": 820}),
        "标题栏在屏幕上边外面：拖不动，不照旧": ({**usual, "y": -200}, [here], {"width": 1200, "height": 820}),
        "只剩一条边看得见": ({**usual, "x": 1650}, [here], {"width": 1200, "height": 820}),
        "掉到底下去了": ({**usual, "y": 990}, [here], {"width": 1200, "height": 820}),
        "左边出去一半，拖得动": ({**usual, "x": -700}, [here], {**usual, "x": -700}),
        "换了小屏幕": ({**usual, "width": 3000, "height": 2000}, [here], {"x": 300, "y": 80, "width": 1700, "height": 1000}),
        "太小了": ({**usual, "width": 50, "height": 10}, [here], {**usual, "width": 600, "height": 400}),
        "没存过": (None, [here], None),
        "存坏了": ({"x": "a", "y": None}, [here], None),
        "坏数字": ({**usual, "width": None}, [here], None),
    }
    got = node(f"const {{ fit }} = require('./place.js'); console.log(JSON.stringify({json.dumps([c[:2] for c in cases.values()])}"
               ".map(([saved, areas]) => fit(saved, areas, { width: 600, height: 400 }))))")
    assert dict(zip(cases, got)) == {name: want for name, (_s, _a, want) in cases.items()}


def test_the_first_picture_wears_last_times_colours(tmp_path):
    """后台就绪之前的启动画面用上次主题的颜色。存着的会写进页面的样式里：不是颜色的一律不要。"""
    first = {"back": "#ffffff", "ink": "#222838"}
    cases = [('{"back":"#16181d","ink":"#E7E9EE"}', {"back": "#16181d", "ink": "#E7E9EE"}), ("", first), ("null", first), ("坏了", first),
             ('{"back":"#16181d"}', first), ('{"back":"#fff}</style><script>1</script>","ink":"#222838"}', first), ('{"back":["#16181d"],"ink":"#222838"}', first)]
    for i, (text, _want) in enumerate(cases):
        (tmp_path / f"{i}.json").write_text(text, encoding="utf-8")
    where, root = json.dumps(str(tmp_path)), json.dumps(run_shell.ROOT)
    got = node(f"""const {{ loadLook, saveLook }} = require('./place.js'), {{ pageHtml }} = require('./page.js'), {{ join }} = require('node:path');
        const read = [...Array({len(cases)}).keys(), 'none'].map(i => loadLook(join({where}, i + '.json')));
        saveLook(join({where}, 'new.json'), read[0]);
        const html = pageHtml({root}, read[0]);
        console.log(JSON.stringify([read, loadLook(join({where}, 'new.json')), html.includes(':root{{--boot-back:#16181d;--boot-ink:#E7E9EE}}'), /<body class="boot">/.test(html)]))""")
    assert got == [[want for _text, want in cases] + [first], cases[0][1], True, True]


def test_the_tray_menu_offers_to_ask_again_only_when_remembered():
    got = node("""
        const load = require('node:module')._load, set = [];
        class Tray { getBounds() { return { width: 32 }; } setToolTip() {} setContextMenu(m) { set.push(m.map(i => i.label ?? '-')); } on() {} destroy() {} }
        require('node:module')._load = (what, ...more) => (what === 'electron' ? { Tray, Menu: { buildFromTemplate: x => x }, dialog: {} } : load(what, ...more));
        const { Outside } = require('./outside.js'); const o = new Outside({ icon: 'x', quiet: false, noTray: false, answers: [] }, { click() {}, quit() {}, ask() {} });
        o.closes('tray'); o.open(); o.closes('ask'); o.closes('quit'); console.log(JSON.stringify(set));
    """)
    full, short = ["打开对话", "点 × 时重新问我", "-", "退出"], ["打开对话", "-", "退出"]
    assert got == [full, short, full]


# ── 不该碰的 ──

def test_the_shell_never_touches_electrons_own_notifications():
    """碰一下 Notification（连 isSupported 都算），Electron 就往用户的开始菜单和注册表里写东西。"""
    found = []
    for name in os.listdir(ELECTRON):
        if name.endswith(".ts"):
            with open(os.path.join(ELECTRON, name), encoding="utf-8") as f:
                code = re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", f.read(), flags=re.S)
            found += [(name, m) for m in re.findall(r"\bNotification\b|writeShortcutLink|setToastActivatorCLSID|setLoginItemSettings|setAsDefaultProtocolClient|setJumpList|setUserTasks", code)]
    assert found == []


def test_what_shows_on_the_desktop_goes_through_one_place():
    """托盘、气泡、闪任务栏、系统的框只在 outside.ts 里做：那里统一管着「自动检查时一样也不真做」。"""
    for name in os.listdir(ELECTRON):
        if name.endswith(".ts") and name != "outside.ts":
            with open(os.path.join(ELECTRON, name), encoding="utf-8") as f:
                assert not re.findall(r"new Tray|displayBalloon|flashFrame|showMessageBox|showErrorBox", f.read()), name


def test_an_icon_windows_did_not_take_is_not_a_tray():
    """Windows 不收图标时 Electron 不报错，照样给一个对象。当真的话，点 × 窗口就没了、也找不回来（用户遇到过）。
    taken：每次问「占着位置吗」的回答。返回 [open 的结果, 手里有没有, 建了几个, 拆了几个]。"""
    got = node("""
        const run = (taken, then) => {
          let made = 0, gone = 0;
          class Tray { constructor() { made++; } getBounds() { return { x: 0, y: 0, width: taken.shift() ? 32 : 0, height: 0 }; } setToolTip() {} setContextMenu() {} on() {} destroy() { gone++; } }
          const load = require('node:module')._load; delete require.cache[require.resolve('./outside.js')];
          require('node:module')._load = (what, ...more) => (what === 'electron' ? { Tray, Menu: { buildFromTemplate: x => x }, dialog: {} } : load(what, ...more));
          const { Outside } = require('./outside.js'); require('node:module')._load = load; console.error = () => {};
          const o = new Outside({ icon: 'x', quiet: false, noTray: false, answers: [] }, { click() {}, quit() {} }), first = o.open(), second = then ? o.open() : null;
          return [first, second, !!o.tray, made, gone];
        };
        console.log(JSON.stringify([run([1]), run([0]), run([1, 1], true), run([1, 0, 1], true), run([1, 0, 0], true), run([0, 1], true)]));
    """)
    assert got == [[True, None, True, 1, 0],          # 挂上了
                   [False, None, False, 1, 1],        # 没收：不留着，关窗口照退出办
                   [True, True, True, 1, 0],          # 还在：不重建
                   [True, True, True, 2, 1],          # 后来没了（资源管理器重启过）：重挂一个
                   [True, False, False, 2, 2],        # 重挂也不行
                   [False, True, True, 2, 1]]         # 刚开机没挂上，点 × 的时候再试一次就行了


def test_checking_never_shows_anything_for_real():
    """quiet 时把 outside.js 的每一样都做一遍：真的托盘、气泡、闪、框一下也没碰。"""
    got = node("""
        const touched = [], trap = name => new Proxy(function () {}, { construct() { touched.push(name); return trap(name + '#'); }, apply() { touched.push(name); }, get: (_t, k) => (k === 'then' ? undefined : k === 'getBounds' ? () => ({ width: 32 }) : trap(name + '.' + String(k))) });
        require('node:module')._load = (load => (what, ...more) => (what === 'electron' ? { Tray: trap('Tray'), Menu: trap('Menu'), dialog: trap('dialog') } : load(what, ...more)))(require('node:module')._load);
        const { Outside } = require('./outside.js'), win = { flashFrame: trap('flashFrame') };
        const go = async quiet => {
          touched.length = 0;
          const o = new Outside({ icon: 'x', quiet, noTray: false, answers: [true] }, { click() {}, quit() {} });
          o.open(); o.tip('a'); o.balloon('t', 'x', () => {}); o.clicked(); o.flash(win, true); o.flash(win, false);
          await Promise.resolve(o.ask({ title: 'a', text: 'b', yes: 'c', signal: new AbortController().signal })).catch(() => {});
          o.close();
          return [...touched];
        };
        go(true).then(async quiet => console.log(JSON.stringify([quiet, (await go(false)).length])));
    """)
    assert got[0] == [] and got[1] >= 6, "不 quiet 的时候是真做的，不然上面什么也没说明"
