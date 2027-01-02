"""真起 Electron 外壳（屏幕外、不抢焦点）：设置窗口用真鼠标、真键盘走一遍，存完当场生效，密钥哪儿也不落。

没有 electron.exe 就跳过。规则在 test_settings_form.py，窗口那半在 test_shell_settings.py，网页组件在 web/src/popup/settings.test.tsx。
"""
import glob
import json
import os
import sys
import time

import pytest

import run_shell
from test_shell_electron import EXE, Shell

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not EXE, reason="没有 electron.exe")
OLD, NEW, THIRD = "sk-fake-already-there-4321", "sk-fake-typed-in-the-box-8765", "sk-fake-for-the-new-model-2468"          # 假的


class Settings(Shell):
    def config(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def at(self, find):
        # 每一页的框都在页面里，没轮到的那页藏着：刚点了换页、还没画出来就量，量到的是左上角，点了个空
        # （「远程」页的开关十次里有三四次没点上，2027-01-02 量的；改之前的版本也一样）。等它露出来再量
        self.until(f"(e => !!e && e.getClientRects().length > 0)({find})")
        return self.js(f"(e => {{ e.scrollIntoView({{ block: 'nearest' }}); const r = e.getBoundingClientRect(); "
                       f"return [r.left + r.width / 2, r.top + r.height / 2].map(Math.round); }})({find})")

    def mouse(self, *events):
        self.ask("mouse", events=[{"button": "left", "clickCount": 1, **e} for e in events])

    def hit(self, find):
        x, y = self.at(find)
        self.mouse(*({"type": t, "x": x, "y": y} for t in ("mouseMove", "mouseDown", "mouseUp")))

    def button(self, text, within="#popups"):
        """刚露出来的半秒里点了不算：等过去再点。"""
        time.sleep(0.55)
        self.hit(f"[...document.querySelectorAll({json.dumps(within + ' button')})].filter(b => b.innerText.trim() === {json.dumps(text)} && b.offsetParent).at(-1)")

    def field(self, key):
        return f"document.querySelector('#popups [data-field=\"{key}\"]')"

    def fill(self, key, text):
        """真点进框里、全选、打字。"""
        self.hit(self.field(key))
        self.js(f"({self.field(key)}.select(), 1)")
        self.ask("ime", word=text)
        self.until(f"{self.field(key)}.value === {json.dumps(text)}")

    def open(self):
        self.hit("document.querySelector('#side .gear')")
        self.until("!!document.querySelector('#popups .settings')")

    def gone(self, what=".settings"):
        self.until(f"!document.querySelector('#popups {what}')")

    def written(self, secs=8):
        """等到 config.json 变了，返回新的内容。"""
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if self.config() != self.before:
                return self.config()
            time.sleep(0.03)
        raise AssertionError("没有写进去")


@pytest.fixture
def shell(tmp_path, monkeypatch):
    real = run_shell.prepare

    def prepare(data, *a, **k):
        env = real(data, *a, **k)
        path = os.path.join(data, "config.json")
        with open(path, encoding="utf-8") as f:
            config = json.load(f)
        config |= {"_说明": "不认识的项", "qwen_api_key": OLD, "mcp_enabled": False, "mcp_servers": {"docs": {"command": "没有这个程序"}}}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        return env
    monkeypatch.setattr(run_shell, "prepare", prepare)
    s = Settings(str(tmp_path))
    s.data, s.path = str(tmp_path), str(tmp_path / "config.json")
    s.before = s.config()
    s.ready()
    s.ask("ime")                             # 当窗口有焦点（不去抢用户的），键盘才到得了页面
    yield s
    if s.p.poll() is None:
        s.ask("close")
        s.p.stdin.close()
        s.p.wait(15)


def everywhere(s):
    """外壳和后台写下的日志，还有状态里记着的。"""
    text = json.dumps(s.ask("state"), ensure_ascii=False)
    logs = [p for p in glob.glob(os.path.join(s.data, "logs", "**", "*"), recursive=True) if os.path.isfile(p)]
    assert logs
    for path in logs:
        with open(path, encoding="utf-8", errors="replace") as f:
            text += f.read()
    return text


def test_a_whole_round(shell):
    s = shell
    s.open()
    page = s.js("document.documentElement.outerHTML + [...document.querySelectorAll('input')].map(i => i.value).join()")
    assert OLD not in page and "末四位 4321" in page
    # 眼睛：要来了、收起来就没了
    eye = f"{s.field('qwen_api_key')}.parentElement.querySelector('.fside')"
    s.hit(eye)
    s.until(f"{s.field('qwen_api_key')}.value === {OLD!r}")
    s.hit(eye)
    s.until(f"{s.field('qwen_api_key')}.value === ''")
    assert OLD not in s.js("document.documentElement.outerHTML")
    s.fill("deepseek_api_key", NEW)
    s.button("远程")
    s.hit(s.field("notify.enabled"))
    s.button("高级")
    s.fill("agent_max_rounds", "很多")
    # 加一个自定义模型：叠在设置上的框
    s.button("模型")
    s.button("+ 添加自定义模型")
    s.until("!!document.querySelector('#popups .small')")
    s.fill("name", "新加的")
    s.ask("key", code="Tab")
    s.ask("ime", word="new-id")
    s.fill("api_key", THIRD)
    s.button("保存", "#popups .small")
    s.gone(".small")
    s.until("[...document.querySelectorAll('#popups .srow b')].some(b => b.innerText === '新加的')")
    # 数字填错：说清楚，翻到那一页，什么都不写
    s.button("保存")
    s.until("!!document.querySelector('#popups .pcard')")
    assert "很多" in s.js("document.querySelector('#popups .pcard').innerText") and s.config() == s.before
    s.button("确定", "#popups .pcard")
    s.gone(".pcard")
    assert s.js("document.activeElement.dataset.field") == "agent_max_rounds" and "还没有保存" in s.js("document.querySelector('#popups .ffoot').innerText")
    s.fill("agent_max_rounds", "1,234")
    time.sleep(0.55)
    s.ask("key", code="Enter")               # 框里按回车就是保存
    got = s.written()
    s.gone()
    models = s.before["custom_models"] + [{"name": "新加的", "model_id": "new-id", "protocol": "openai", "api_key": THIRD, "supports_vision": False, "supports_thinking": False}]
    assert got == s.before | {"deepseek_api_key": NEW, "notify": {"enabled": True}, "agent_max_rounds": 1234, "custom_models": models}
    # 不用重启：模型菜单里马上就有
    s.hit("[...document.querySelectorAll('#composer button')].find(b => b.innerText.includes('假模型'))")
    s.until("document.querySelector('#composer').innerText.includes('新加的')")
    s.ask("key", code="Escape")
    # 再打开：显示的是刚存的
    s.open()
    assert s.js(f"[{s.field('agent_max_rounds')}.value, {s.field('notify.enabled')}.checked, {s.field('deepseek_api_key')}.placeholder]") == ["1234", True, "已填，末四位 8765；不改就留着"]
    s.ask("key", code="Escape")
    s.gone()
    said = everywhere(s)
    assert not [k for k in (OLD, NEW, THIRD) if k in said]


def test_wheel_drag_and_arrows(shell):
    """滚轮经过下拉框不改选中项、页面照滚；多行框能拖高；并排几块用方向键换。"""
    s = shell
    s.open()
    s.button("高级")
    pick = s.field("link_open_mode")
    x, y = s.at(pick)
    s.js(f"({pick}.focus(), 1)")
    top = s.js("document.querySelector('.spage:not([hidden])').scrollTop")
    for _ in range(3):
        s.mouse({"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": -120, "canScroll": True})
        time.sleep(0.05)
    s.until(f"document.querySelector('.spage:not([hidden])').scrollTop !== {top}")
    assert s.js(f"{pick}.value") == "system"
    s.button("模型")
    tall = "document.querySelector('.spage:not([hidden]) textarea')"
    s.until(f"!!{tall}")                                 # 点了以后页面要过一帧才换过来：机器忙的时候当场去量，量到的还是上一页（没有这个框）
    left, top, width, height = s.js(f"(e => {{ e.scrollIntoView({{ block: 'center' }}); const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height].map(Math.round); }})({tall})")
    gx, gy = left + width - 5, top + height - 5
    s.mouse({"type": "mouseMove", "x": gx, "y": gy}, {"type": "mouseDown", "x": gx, "y": gy})
    for d in (20, 50, 80):
        s.mouse({"type": "mouseMove", "x": gx, "y": gy + d})
    s.mouse({"type": "mouseUp", "x": gx, "y": gy + 80})
    now = s.js(f"{tall}.getBoundingClientRect().height")
    assert height == 56 and 120 < now < 150
    s.button("钩子")
    s.button("模型")
    assert s.js(f"{tall}.getBoundingClientRect().height") == now, "翻页回来还是拖过的那么高"
    s.button("钩子")
    s.button("＋ 新建钩子")
    s.until("!!document.querySelector('#popups .small')")
    chosen = "[...document.querySelectorAll('#popups .fparts :checked')].at(-1).value"
    assert s.js(chosen) == "project"
    s.js("([...document.querySelectorAll('#popups .fparts :checked')].at(-1).focus(), 1)")
    s.ask("key", code="Left")
    s.until(f"{chosen} === 'mine'")
    s.ask("key", code="Escape")
    s.gone(".small")
    s.ask("key", code="Escape")
    s.gone()
    assert s.config() == s.before


def test_long_names_and_a_small_window(shell):
    """名字很长时命令不会被挤成一列一个字；窗口最小时也没有哪块横着撑出去。"""
    s = shell
    hook = {"name": "守门" * 12, "run": "python D:/很长的目录名/" + "一层又一层的文件夹/" * 9 + "x.py"}
    with open(os.path.join(s.data, "chat_memory", "hooks.json"), "w", encoding="utf-8") as f:
        json.dump({"PreToolUse": [hook]}, f, ensure_ascii=False)
    for size in ("平常", "最小"):
        if size == "最小":
            s.ask("size", width=600, height=400)
            s.until("innerWidth < 700")
        s.open()
        s.button("钩子")
        s.until("document.querySelector('#popups .hooks .stext')?.getBoundingClientRect().width > 0")       # 机器忙时切过去要等一会儿
        assert s.js("document.querySelector('#popups .hooks .stext').getBoundingClientRect().width") >= 110, size
        wide = "[...document.querySelectorAll('#popups :is(.spage, .srow, .fbody, nav, footer)')].filter(e => e.offsetParent && e.scrollWidth > e.clientWidth + 1).map(e => e.className)"
        assert s.js(wide) == [], size
        s.button("编辑", "#popups .hooks")
        s.until("!!document.querySelector('#popups .small')")
        assert s.js(wide) == [], size
        for box in (".small", ".settings"):
            s.ask("key", code="Escape")
            s.gone(box)
            time.sleep(0.1)


@pytest.mark.parametrize("what", ["renderer", "backend"])
def test_it_dies_with_unsaved_changes(shell, what):
    """填到一半页面崩了、后台没了：什么都不写；页面回来以后还能再打开。"""
    s = shell
    s.open()
    s.fill("deepseek_api_key", NEW)
    s.button("删除", "#popups .models")
    s.button("删除", "#popups .pcard")
    s.gone(".pcard")
    s.until("document.querySelector('#popups .models').innerText.includes('还没有自定义模型')")
    s.ask("kill", what=what)
    if what == "backend":
        s.until("document.body.innerText.includes('后台进程没了')", 15)
    else:
        s.until("!document.querySelector('#popups .settings') && !!document.querySelector('#side .gear')", 20)
        time.sleep(0.5)
        s.open()
        assert "假模型" in s.js("document.querySelector('#popups .models').innerText") and s.js(f"{s.field('deepseek_api_key')}.value") == ""
        s.button("取消")
        s.gone()
    assert s.config() == s.before and NEW not in everywhere(s)
    assert [n for n in os.listdir(s.data) if n.startswith("config.json")] == ["config.json"]


def test_a_scheduled_task_from_the_form_to_the_answer(shell):
    """设置 → 定时：新建一个、现在跑一次；关了设置，左侧多出它的会话，点进去就是结果。"""
    s, shots = shell, os.environ.get("LINGXI_SHOTS")                     # 给了文件夹就顺便存几张图

    def shot(name):
        if shots:
            time.sleep(0.3)
            s.ask("shot", path=os.path.join(shots, f"{name}.png"))

    def pick(key, value):
        s.js(f"(e => {{ e.value = {json.dumps(value)}; e.dispatchEvent(new Event('change', {{ bubbles: true }})); return 1; }})({s.field(key)})")
    s.open()
    s.button("定时")
    s.button("＋ 新建定时任务")
    s.until("!!document.querySelector('#popups .small')")
    s.fill("name", "每周周报")
    s.fill("prompt", "写周报")
    assert s.js(f"!{s.field('weekday')} && !{s.field('day')}"), "每天跑的不用选星期几"
    pick("repeat", "weekly")
    s.until(f"!!{s.field('weekday')} && !{s.field('day')}")
    pick("repeat", "files")
    s.until(f"!!{s.field('folder')} && !!{s.field('match')} && !{s.field('at')} && !{s.field('weekday')}")
    shot("folder")
    pick("repeat", "weekly")
    s.until(f"!!{s.field('weekday')} && !!{s.field('at')}")
    pick("weekday", "4")
    s.fill("at", "18:00")
    shot("form")
    s.button("保存", "#popups .small")
    s.until("document.querySelector('#popups .stable.schedules')?.innerText.includes('每周五 18:00')")
    s.button("现在跑一次")
    s.until("/做完了|没跑完|没能/.test(document.querySelector('#popups .stable.schedules').innerText)", 20)
    shot("list")
    said = s.js("document.querySelector('#popups .stable.schedules').innerText")
    assert "做完了" in said, said
    assert s.js("(b => b.scrollWidth <= b.clientWidth)(document.querySelector('#popups .stable.schedules').parentElement)"), "一行太长，把按钮挤到外面去了"
    s.button("取消")
    s.gone()
    s.hit("[...document.querySelectorAll('#side *')].filter(e => !e.children.length && e.textContent.startsWith('每周周报 · ')).at(-1)")
    s.until("document.querySelector('#col').innerText.includes('写周报')")
    shot("chat")
