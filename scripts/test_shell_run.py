"""真起一个后台进程（python -m src.shell_main），由测试扮外壳：跑通一段对话，再在有确认没回答的时候断开、杀掉。

模型是 shell_fake_model（本机、不联网），走真的 ChatOpenAI、真的主循环、真的工具。起一次后台要十来秒，所以一条用例里连着做几件。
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

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="外壳目前只在 Windows 上用")
PAGE = "page-one"


class Backend:
    """扮外壳：起后台，记下它发来的，替页面点。"""

    def __init__(self, data):
        self.work = os.path.join(data, "work")
        self.logs = os.path.join(data, "err.txt")
        self.ops, self.words, self._new = [], [], threading.Condition()
        with open(self.logs, "wb") as err:
            self.p = subprocess.Popen([sys.executable, "-m", "src.shell_main", "--page", PAGE], cwd=run_shell.ROOT, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=err, env={**os.environ, **run_shell.prepare(data)})
        threading.Thread(target=self._read, daemon=True).start()
        self.post(t="ready")                 # 页面比后台先好：说的话在管道里等着

    def _read(self):
        for line in self.p.stdout:
            msg = json.loads(line)           # 有别的东西混进来就在这里炸
            with self._new:
                self.ops += msg.get("ops", [])
                if "ops" not in msg:
                    self.words.append(msg)
                self._new.notify_all()

    def post(self, **event):
        self.p.stdin.write(json.dumps({"n": PAGE, "post": json.dumps(event, ensure_ascii=False)}).encode() + b"\n")
        self.p.stdin.flush()

    def until(self, look, what, secs=40):
        with self._new:
            assert self._new.wait_for(look, secs), f"等不到：{what}\n" + self.log()[-1500:]
            return look()

    def log(self):
        with open(self.logs, encoding="utf-8", errors="replace") as f:
            return f.read()

    def say(self, text):
        """像页面那样：报打了什么字，再按回车。先等上一轮结束。"""
        self.until(lambda: self.last("sendButton", ["", "disabled"])[1] in ("disabled", "enabled"), "上一轮结束")
        n = max([op[1] for op in self.ops if op[0] == "draft"], default=0)
        self.ops.append(["mark"])
        self.post(t="typed", n=n, text=text)
        self.post(t="enter")

    def last(self, name, default=None):
        return next((op for op in reversed(self.ops) if op[0] == name), default)

    def card(self):
        """等这一句引出来的确认卡。"""
        def look():
            since = len(self.ops) - 1 - self.ops[::-1].index(["mark"])
            return next((op[1][0] for op in self.ops[since:] if op[0] == "waitCards" and op[1]), None)
        return self.until(look, "确认卡")

    def file(self, name):
        return os.path.join(self.work, name)


def children(pid):
    out = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-CimInstance Win32_Process -Filter 'ParentProcessId={pid}').ProcessId"],
                         capture_output=True, stdin=subprocess.DEVNULL).stdout.decode()
    return [int(x) for x in out.split()]


def family(pid):
    """这个进程起的，和它们再起的。"""
    kids = children(pid)
    return kids + [k for c in kids for k in family(c)]


@pytest.fixture
def backend(tmp_path):
    b = Backend(str(tmp_path))
    yield b
    if b.p.poll() is None:
        b.p.kill()
    b.p.wait(10)


def start_something(b):
    """留一条在跑的后台命令，和一张没回答的确认卡。返回所有子进程。"""
    b.say("后台命令")
    b.post(t="cardPress", id=b.card()["id"], action="allow")
    b.until(lambda: any(op[0] == "final" and "做完了" in op[2] for op in b.ops), "后台命令起来")
    b.say("跑命令 echo x> never.txt")
    b.card()
    kids = family(b.p.pid)
    assert kids, "后台命令在跑，不然后面那条什么也没说明"
    return kids


def test_a_conversation_and_then_the_shell_is_gone(backend):
    b = backend
    b.say("写文件")
    card = b.card()
    assert card["kind"] == "edit" and "+你好，外壳" in str(card["body"]) and not os.path.exists(b.file("hello.txt"))
    b.post(t="cardPress", id=card["id"], action="allow")
    b.until(lambda: os.path.exists(b.file("hello.txt")), "写进去")
    b.say("跑命令 echo x> refused.txt")
    b.post(t="cardPress", id=b.card()["id"], action="deny")
    b.until(lambda: b.last("sendButton")[1] == "disabled", "停下")
    kids = start_something(b)
    b.p.stdin.write(b'{"n": "page-one", "post": "{\\"t\\": \\"cardPress\\"')         # 断在半句上
    t = time.monotonic()
    b.p.stdin.close()
    assert b.p.wait(12) == 0 and time.monotonic() - t < 10
    assert all(gone(k) for k in kids), "起过的一个不留"
    assert not os.path.exists(b.file("refused.txt")) and not os.path.exists(b.file("never.txt"))
    assert "Traceback" not in b.log(), b.log()[-2000:]


def test_a_dialog_nobody_answered_does_not_hold_the_exit(backend, tmp_path):
    """开着删除确认、上面又叠着一层选文件，外壳没了：马上退干净，什么都没删。"""
    b = backend
    b.say("你好")
    b.until(lambda: any(op[0] == "final" for op in b.ops) and b.last("sendButton")[1] == "disabled", "说完")       # 还在生成时「删除」是灰的
    row = b.until(lambda: next((g["rows"][0] for g in (b.last("sessions") or [0, {"groups": []}])[1]["groups"] if g["rows"]), None), "存进列表")

    def popup(kind):
        return b.until(lambda: next((op[1] for op in b.ops if op[0] == "popup" and op[1]["kind"] == kind), None), kind)
    b.post(t="sessionMenu", key=row["key"], x=100, y=100)
    menu = popup("menu")
    b.post(t="popupPress", id=menu["id"], key=next(i["key"] for i in menu["items"] if i["text"] == "删除会话"), text="")
    asked = popup("dialog")
    assert asked["danger"] and asked["buttons"][0]["key"] == asked["focus"]
    b.post(t="popupPress", id=asked["id"], key="b1", text="")                # 紧跟着的第二下：不到半秒
    b.post(t="newChat")                                                      # 底下的点击
    saved = os.path.join(str(tmp_path), "chat_memory")
    kept = [f for f in os.listdir(saved) if f.endswith(".json")]
    t = time.monotonic()
    b.p.stdin.close()
    assert b.p.wait(12) == 0 and time.monotonic() - t < 8, "嵌套的循环都停了"
    assert set(kept) <= set(os.listdir(saved)) and "Traceback" not in b.log(), b.log()[-2000:]
    assert "底下的点击没算数：newChat" in b.log()


def test_the_backend_is_killed(backend):
    b = backend
    kids = start_something(b)
    b.p.kill()
    b.p.wait(10)
    assert all(gone(k) for k in kids), "来不及收拾，也一个不留"
    time.sleep(0.5)
    assert not os.path.exists(b.file("never.txt"))


def test_a_second_one_on_the_same_data_steps_back(backend, tmp_path):
    b = backend
    b.until(lambda: b.last("setup"), "起来")
    env = {**os.environ, "LINGXI_DATA_DIR": str(tmp_path), "LINGXI_LOG_DIR": str(tmp_path), "LINGXI_CONFIG_PATH": str(tmp_path / "config.json")}
    p = subprocess.Popen([sys.executable, "-m", "src.shell_main", "--page", "x"], cwd=run_shell.ROOT, env=env, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert "refused" in json.loads(p.stdout.readline())
    assert p.wait(15) == 3 and alive(b.p.pid)
    p.stdin.close()


def test_stuck_on_the_way_out_it_still_goes(tmp_path):
    """收尾卡住了：到时候直接结束，起过的一起带走。"""
    code = ("import subprocess, sys, time, src.shell_main as m\n"
            "m.GIVE_UP_S = 1\n"
            "def stuck(*_a):\n    subprocess.Popen('ping -n 60 127.0.0.1', stdout=subprocess.DEVNULL); print('卡住', file=sys.stderr, flush=True); time.sleep(60)\n"
            "m._clean_up = stuck\n"
            "sys.exit(m.main(['--page', 'x']))")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=run_shell.ROOT, env={**os.environ, **run_shell.prepare(str(tmp_path))}, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    p.stdout.readline()                      # 起来了
    kids = []
    p.stdin.close()
    end = time.monotonic() + 8
    while p.poll() is None and time.monotonic() < end:
        kids = family(p.pid) or kids
    assert p.poll() == 1 and kids and all(gone(k) for k in kids)
