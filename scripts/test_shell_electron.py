"""真起 Electron 外壳（窗口在屏幕外、不抢焦点、不碰剪贴板）：接得通，和各种「没了」的时候没回答的确认都不算同意。

没有 electron.exe（CI、别人的机器）就跳过，见 run_shell.electron。规则本身在 test_shell_view.py，管道和后台在
test_shell_pipe.py / test_shell_run.py。
"""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

import run_shell
from test_shell_pipe import alive, gone
from test_shell_run import family

EXE = run_shell.electron()
pytestmark = pytest.mark.skipif(sys.platform != "win32" or not EXE, reason="没有 electron.exe")


class Shell:
    """quiet：窗口在所有屏幕外面、不进任务栏、不要焦点。"""

    def __init__(self, data):
        self.work = os.path.join(data, "work")
        self.p = run_shell.launch(EXE, data, run_shell.prepare(data), drive=True, quiet=True, window={"width": 1200, "height": 800})
        self._n, self._got, self._new = 0, {}, threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            if line.startswith(b"{"):
                msg = json.loads(line)
                with self._new:
                    self._got[msg["id"]] = msg
                    self._new.notify_all()

    def ask(self, do, **what):
        with self._new:
            self._n += 1
            n = self._n
            self.p.stdin.write(json.dumps({"id": n, "do": do, **what}).encode() + b"\n")
            self.p.stdin.flush()
            assert self._new.wait_for(lambda: n in self._got, 15), f"外壳没回答：{do}"
            msg = self._got.pop(n)
        assert "error" not in msg, msg["error"]
        return msg["got"]

    def js(self, code):
        return self.ask("js", code=code)

    def until(self, code, secs=10):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            try:
                got = self.js(code)
            except AssertionError:
                got = None                   # 正在换页
            if got:
                return got
            time.sleep(0.03)
        raise AssertionError(f"等不到：{code}")

    def ready(self):
        self.until("!!document.querySelector('#input') && document.querySelectorAll('#top button').length > 0", 100)      # 后台要加载十来秒，几份测试同时跑时更久

    def say(self, text):
        """打字、点发送。不用回车：窗口没有焦点时，换过渲染进程以后按键到不了页面。"""
        self.until("!document.querySelector('#send').classList.contains('stop')")
        self.js(f"(i => {{ i.focus(); document.execCommand('insertText', false, {json.dumps(text)}); return 1; }})(document.querySelector('#input'))")
        self.until("document.querySelector('#send').classList.contains('enabled')")
        self.js("(document.querySelector('#send').click(), 1)")
        self.until("!!document.querySelector('.gate')")

    def click(self, text):
        x, y = self.js(f"(r => [r.left + r.width / 2, r.top + r.height / 2].map(Math.round))([...document.querySelectorAll('.gate button')]"
                       f".find(b => b.innerText.includes({json.dumps(text)})).getBoundingClientRect())")
        self.ask("mouse", events=[{"type": t, "x": x, "y": y, "button": "left", "clickCount": 1} for t in ("mouseMove", "mouseDown", "mouseUp")])

    def leave_a_question(self):
        """一条在跑的后台命令，一张没回答的确认卡；返回后台和它起的所有进程。"""
        self.say("后台命令")
        time.sleep(0.7)                      # 刚弹出来半秒内的点击不算
        self.click("允许")
        self.until("document.querySelector('#col').innerText.includes('做完了')")
        self.say("跑命令 echo x> never.txt")
        back = self.ask("state")["pid"]
        kids = family(back)
        assert kids
        return [back, *kids]

    def nothing_left(self, pids):
        assert all(gone(p, 12) for p in pids), [p for p in pids if alive(p)]
        assert not os.path.exists(os.path.join(self.work, "never.txt"))


@pytest.fixture
def shell(tmp_path):
    s = Shell(str(tmp_path))
    s.ready()
    yield s
    if s.p.poll() is None:
        s.p.kill()
    s.p.wait(10)


def test_nothing_half_drawn_shows_while_it_starts(tmp_path):
    """窗口一秒就开，后台要十来秒：这期间只有启动画面，露不出没颜色、没图标的框架，按键也落不到它们上面（用户截图反馈）。"""
    s = Shell(str(tmp_path))
    try:
        s.until("!!document.querySelector('#side .brand') && !!document.querySelector('#boot')", 30)
        assert s.js("document.body.classList.contains('boot')"), "后台这么快就好了？那这条没试到"
        seen = "[...document.querySelectorAll('body *')].filter(e => e.checkVisibility({ visibilityProperty: true }) && [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim())).map(e => e.innerText)"
        assert s.js(seen) == ["灵", "正在启动…", "还在准备，刚装好的第一次会久一些"]
        assert s.js("(document.querySelector('#side button').focus(), document.activeElement === document.body)")
        s.ready()
        assert not s.js("document.querySelector('#boot').checkVisibility()") and "正在启动" not in "".join(s.js(seen))
        s.until("document.activeElement === document.querySelector('#input')", 5)       # 打开就能打字
    finally:
        s.ask("close")
        s.p.stdin.close()
        s.p.wait(20)


def test_the_page_is_closed_off_and_a_card_works(shell):
    s = shell
    at = s.ask("state")["bounds"]
    assert at["x"] + at["width"] < 0, "检查时窗口在屏幕外面，不打扰正在用电脑的人"
    assert s.js("[typeof require, typeof process, typeof qt, Object.keys(lxShell).sort().join()]") == ["undefined", "undefined", "undefined", "listen,post"]
    assert s.js("fetch('https://example.com').then(() => 'got', () => 'no')") == "no"
    assert s.js("new Promise(r => { const i = new Image(); i.onload = () => r('got'); i.onerror = () => r('no'); i.src = 'lx://app/x.png'; })") == "no"
    assert s.js("window.open('https://example.com') === null")
    url = s.ask("state")["url"]
    for where in ("https://example.com/", "file:///C:/", "lx://app/?n=other", "lx://app/do/quit", "lx://app/do/restart"):
        s.js(f"(location.href = {where!r}, 1)")
        time.sleep(0.1)
        assert s.ask("state")["url"] == url and s.js("!!document.querySelector('#input')"), where
    s.js("(location.href = 'about:blank', 1)")           # 这个内核不问就跳：马上换回自己的页面
    s.until(f"location.href.startsWith('lx://app/') && location.href !== {url!r}")
    s.ready()
    back = s.ask("state")["pid"]
    s.say("写文件")
    s.js("(lxShell.post('{\"t\":\"x\"}\\n{\"quit\":true}'), 1)")          # 夹带换行，冒充外壳说「退出」
    s.click("接受并写入")
    time.sleep(0.2)
    assert s.ask("state")["alive"] and s.ask("state")["pid"] == back
    assert s.js("!!document.querySelector('.gate')"), "刚弹出来的半秒里不算"
    time.sleep(0.6)
    s.click("接受并写入")
    s.until("document.querySelector('#col').innerText.includes('做完了')")
    assert os.path.exists(os.path.join(s.work, "hello.txt"))
    pids = s.leave_a_question()
    s.ask("close")
    s.p.stdin.close()
    s.nothing_left(pids)
    assert s.p.wait(10) == 0


def test_the_keys_go_to_the_card_while_the_box_keeps_the_input_method(shell):
    """新来的卡接快捷键时焦点还在输入框里：接着打中文第一个字母就在选字；没打字时按 1 照旧算数。"""
    s = shell
    held = "!!document.querySelector('.gate.keys') && document.activeElement.id === 'input'"
    s.say("写文件")
    assert not s.js(held), "刚发出去还算在打字"
    s.js("(document.querySelector('.gate').focus(), document.querySelector('.chead').click(), 1)")
    s.until(held)
    s.ask("ime", picking="ni")
    s.until("document.querySelector('#input').value === 'ni' && !document.querySelector('.gate.keys')")
    time.sleep(0.6)
    s.ask("key", code="1")
    s.ask("ime", picking="", word="你")
    s.until("document.querySelector('#input').value.includes('你')")
    assert s.js("!!document.querySelector('.gate')") and not os.path.exists(os.path.join(s.work, "hello.txt"))
    s.js("(i => { i.focus(); i.select(); document.execCommand('delete'); return 1; })(document.querySelector('#input'))")
    s.js("(document.querySelector('.gate').focus(), document.querySelector('.chead').click(), 1)")
    s.until(held)
    time.sleep(0.6)
    s.ask("key", code="1")
    s.until("document.querySelector('#col').innerText.includes('做完了')")
    assert os.path.exists(os.path.join(s.work, "hello.txt")) and s.js("document.querySelector('#input').value") == ""


def center(s, find):
    return s.js(f"(r => [r.left + r.width / 2, r.top + r.height / 2].map(Math.round))(({find}).getBoundingClientRect())")


def tap(s, find, button="left"):
    x, y = center(s, find)
    s.ask("mouse", events=[{"type": t, "x": x, "y": y, "button": button, "clickCount": 1} for t in ("mouseMove", "mouseDown", "mouseUp")])


def named(selector, words):
    return f"[...document.querySelectorAll({json.dumps(selector)})].filter(e => e.innerText.includes({json.dumps(words)})).at(-1)"


def test_menus_and_dialogs_really_work(shell, tmp_path):
    """真页面、真鼠标键盘事件：菜单 → 改名，菜单 → 删除（回车是取消、点了才删），选文件走主进程，弹窗开着时底下点不到。"""
    s = shell
    menu, dialog = "#popups .pmenu > div", "#popups .pbtn"
    shut = "!document.querySelector('#popups > *')"
    s.say("写文件")                                               # 留一张没回答的确认卡
    row = "document.querySelector('#side .srow')"
    s.until(f"!!{row}")

    def pick(words):
        tap(s, row, "right")
        s.until(f"!!({named(menu, words)})")
        tap(s, named(menu, words))
        s.until("!!document.querySelector('#popups .pcard')")
    pick("重命名")
    assert s.js("document.activeElement.className") == "pinput"
    s.js("(document.execCommand('insertText', false, '<b>新名字</b>'), 1)")
    tap(s, named(".gate button", "接受并写入"))                       # 盖着呢
    time.sleep(0.6)
    s.ask("key", code="Return")
    s.until(f"{shut} && {row}.innerText.includes('<b>新名字</b>')")
    assert s.js("!!document.querySelector('.gate')") and not os.path.exists(os.path.join(s.work, "hello.txt"))
    tap(s, named(".gate button", "接受并写入"))
    time.sleep(0.2)
    assert not os.path.exists(os.path.join(s.work, "hello.txt")), "刚重新露出来的半秒里不算"
    time.sleep(0.5)
    tap(s, named(".gate button", "接受并写入"))
    s.until("!document.querySelector('.gate') && !document.querySelector('#send').classList.contains('stop')")
    assert os.path.exists(os.path.join(s.work, "hello.txt"))

    pick("删除会话")
    tap(s, named(dialog, "删除"))                                     # 刚弹出来
    time.sleep(0.7)
    assert not s.js(shut)
    s.ask("key", code="Return")
    s.until(shut)
    assert s.js(f"!!{row}"), "回车是取消"
    pick("删除会话")
    time.sleep(0.7)
    tap(s, named(dialog, "删除"))
    s.until(f"{shut} && !{row}")

    folder = str(tmp_path / "另一个项目")
    os.makedirs(folder)
    s.ask("picks", next=[[folder]])
    tap(s, "document.querySelector('#foot button')")
    s.until(f"!!({named(menu, '添加项目')})")
    tap(s, named(menu, "添加项目"))
    s.until("document.querySelector('#foot button').innerText.includes('另一个项目')")
    assert s.ask("state")["marks"]["asked"] == [{"what": "folder", "title": "选择项目根目录"}], "没有真弹系统的对话框"

    tap(s, row.replace(".srow", ".brand"))                             # 菜单开着时关窗口：马上退干净
    tap(s, "document.querySelector('#foot button')")
    s.until(f"!!({named(menu, '添加项目')})")
    pids = [s.ask("state")["pid"]]
    s.ask("close")
    s.p.stdin.close()
    s.nothing_left(pids)
    assert s.p.wait(10) == 0


def test_search_and_the_large_picture(shell):
    """真页面、真键盘鼠标：Ctrl+F 搜、F3 跳、Esc 只收搜索；点缩略图看大图，大图盖着时底下按不到。"""
    from PIL import Image
    s = shell
    Image.new("RGB", (3000, 1500), "#336699").save(os.path.join(s.work, "shot.png"))
    idle = "!document.querySelector('#send').classList.contains('stop')"
    bar, count = "document.querySelector('#finder')", "document.querySelector('#finder span').innerText"

    def say(words):
        s.until(idle)
        s.js(f"(i => {{ i.focus(); document.execCommand('insertText', false, {json.dumps(words)}); return 1; }})(document.querySelector('#input'))")
        s.until("document.querySelector('#send').classList.contains('enabled')")
        s.js("(document.querySelector('#send').click(), 1)")
    say("长回复")
    s.until("document.querySelector('#col').innerText.includes('step_8')")
    s.until(idle)
    s.ask("key", code="F", mods=["control"])
    s.until(f"!!{bar} && document.activeElement.closest('#finder') !== null")
    s.js("(document.execCommand('insertText', false, '第 3 节'), 1)")
    s.ask("key", code="Return")
    s.until(f"{count} === '1 / 1'")
    assert s.js("(r => r.top > 0 && r.bottom < innerHeight)([...CSS.highlights.get('current')][0].getBoundingClientRect())"), "滚到眼前了"
    s.js("(document.activeElement.select(), document.execCommand('insertText', false, '第二点'), 1)")
    assert s.js(f"{count}") == ""
    s.ask("key", code="F3")
    s.until(f"{count} === '1 / 8'")
    s.ask("key", code="F3", mods=["shift"])
    s.until(f"{count} === '8 / 8'")
    assert s.js("document.querySelector('#input').value") == "", "打的字没落进输入框"
    s.ask("key", code="Escape")
    s.until(f"!{bar} && document.activeElement.id === 'input' && !CSS.highlights.has('found')")
    tap(s, "document.querySelector('#top [title^=\"在对话中搜索\"]')")
    s.until(f"!!{bar} && document.activeElement.closest('#finder') !== null")
    s.ask("key", code="F", mods=["control"])
    s.until(f"!{bar}")

    say("看图")
    s.until("!!document.querySelector('.thumb[src^=\"data:\"]')")
    s.until(idle)
    s.js("(t => { if (!t.classList.contains('unfolded')) t.querySelector('.sum')?.click(); return 1; })(document.querySelector('.thumb').closest('.turn'))")
    s.until("document.querySelector('.thumb').getBoundingClientRect().height > 20")
    s.js("(document.querySelector('.thumb').scrollIntoView({ block: 'center', behavior: 'instant' }), 1)")
    layer = "document.querySelector('#popups .ppic')"
    tap(s, "document.querySelector('.thumb')")
    s.until(f"!!{layer}?.querySelector('img')?.naturalWidth")
    wide, high, real, ratio = s.js(f"(i => [i.offsetWidth, i.offsetHeight, i.naturalWidth, devicePixelRatio])({layer}.querySelector('img'))")
    assert abs(wide - 0.85 * s.js("innerWidth")) <= 1 and abs(high * 2 - wide) <= 1 and abs(real - wide * ratio) <= 2, "按窗口缩好了，屏幕上一个像素对一个像素"
    assert s.js(f"""(i => {{ const c = document.createElement('canvas'); c.width = c.height = 1; const x = c.getContext('2d'); x.drawImage(i, 0, 0, 1, 1);
        return [...x.getImageData(0, 0, 1, 1).data]; }})({layer}.querySelector('img'))""") == [0x33, 0x66, 0x99, 255]
    s.ask("key", code="A")
    time.sleep(0.6)
    assert s.js("document.querySelector('#input').value") == "" and s.js(f"!!{layer}")
    tap(s, layer)
    s.until(f"!{layer}")
    tap(s, "document.querySelector('.thumb')")
    s.until(f"!!{layer}")
    s.ask("key", code="Escape")
    s.until(f"!{layer}")


def test_the_page_crashes_with_a_dialog_open(shell):
    s = shell
    tap(s, "document.querySelector('#foot button')")
    s.until(f"!!({named('#popups .pmenu > div', '从列表移除当前项目')})")
    tap(s, named("#popups .pmenu > div", "从列表移除当前项目"))
    s.until("!!document.querySelector('#popups .pcard')")
    s.ask("kill", what="renderer")
    s.ready()
    assert s.js("document.querySelectorAll('#popups > *').length") == 0
    assert "work" in s.js("document.querySelector('#foot button').innerText"), "没移除"
    tap(s, "document.querySelector('#foot button')")
    s.until("!!document.querySelector('#popups .pmenu')")


def test_the_window_process_is_killed(shell):
    pids = shell.leave_a_question()
    shell.p.kill()
    shell.nothing_left(pids)
    with open(os.path.join(os.path.dirname(shell.work), "logs", "shell-backend.log"), encoding="utf-8") as f:
        assert "外壳那头断开了，退出" in f.read(), "后台是自己收尾退的，不是跟着一起被杀的"


def test_the_page_crashes_then_the_backend_dies(shell):
    s = shell
    pids = s.leave_a_question()
    s.ask("kill", what="renderer")
    s.ready()
    s.until("document.querySelector('#col').innerText.includes('never.txt')")
    time.sleep(1)
    assert not os.path.exists(os.path.join(s.work, "never.txt")) and all(alive(p) for p in pids[1:]), "只是页面崩了，后台命令接着跑"
    subprocess.run(["taskkill", "/PID", str(pids[0]), "/F"], capture_output=True, stdin=subprocess.DEVNULL)
    s.nothing_left(pids)
    s.until("document.body.innerText.includes('后台进程没了')")
    assert not s.js("!!document.querySelector('.gate')")
    s.js("(document.querySelector('a[href$=restart]').click(), 1)")
    s.ready()
    assert s.ask("state")["pid"] != pids[0]


def test_a_scheduled_task_made_in_the_chat(shell):
    """对话里说一句：弹确认卡，点了允许，设置 → 定时 里就有了。"""
    s, shots = shell, os.environ.get("LINGXI_SHOTS")                     # 给了文件夹就顺便存两张图

    def shot(name):
        time.sleep(0.6)
        if shots:
            s.ask("shot", path=os.path.join(shots, f"{name}.png"))
    s.say("帮我建个定时")
    card = s.js("document.querySelector('.gate').innerText")
    for word in ("确认定时任务", "新建定时任务「提交小结」", "周一到周五 09:30，下一次", "只读", "到点做什么", "写三到五句话的小结"):
        assert word in card, word
    assert "记住" not in s.js("[...document.querySelectorAll('.gate button')].map(b => b.innerText).join()"), "每次都问"
    shot("schedule_card")
    s.click("允许")
    s.until("document.querySelector('#col').innerText.includes('建好了')")
    s.js("(document.querySelector('#side .gear').click(), 1)")
    s.until("!!document.querySelector('#popups .settings')")
    s.js("([...document.querySelectorAll('#popups button')].find(b => b.innerText.trim() === '定时').click(), 1)")
    s.until("document.querySelector('#popups').innerText.includes('提交小结')")
    shot("schedule_list")
