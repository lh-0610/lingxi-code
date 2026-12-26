"""假模型：一个只听本机的 OpenAI 兼容接口，给外壳原型和自动检查用，不联网、不花钱。

灵犀把它当普通的自定义模型（真的 ChatOpenAI 客户端、真的流式、真的工具调用），程序里不用留任何测试开关。
照最后一句话里的词决定回什么：写文件 / 跑命令 / 后台命令 / 提问 / 长回复 / 看图（工作目录里的 shot.png）/ 做 PDF，和侧栏浏览器的几样（见 _browse）；工具跑完就说一句结果。
"""
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "shell-fake"

LONG = "\n\n".join(
    f"## 第 {i} 节\n\n这一段是假模型写的，用来看**流式**、`行内代码`和排版。\n\n- 第一点，说得长一些好换行\n- 第二点\n\n"
    f"```python\ndef step_{i}(items):\n    \"\"\"第 {i} 步\"\"\"\n    return [x * {i} for x in items if x % 2 == 0]\n```" for i in range(1, 9))


def config(url) -> dict:
    """配给灵犀用的 config.json。"""
    return {"custom_models": [{"name": "假模型（不联网）", "model_id": MODEL, "protocol": "openai", "api_key": "test-only", "base_url": url,
                               "supports_vision": True}],
            "default_model_id": MODEL, "vision_model_id": MODEL}


def _call(name, **args):
    return {"tool": name, "args": args}


def _said(message) -> str:
    """用户自己打的那几个字：灵犀垫在后面的提醒不算。"""
    text = message.get("content")
    if isinstance(text, list):
        text = "\n".join(p.get("text", "") for p in text if isinstance(p, dict))
    return re.sub(r"<(\S+?)[^>]*>.*?</\1>", "", str(text or ""), flags=re.S).strip()


def _plain(content) -> str:
    """工具结果里的字；带着的图只说有几张。"""
    if not isinstance(content, list):
        return str(content or "")
    pictures = sum(p.get("type") == "image_url" for p in content)
    return "\n".join(p.get("text", "") for p in content) + f"\n（附 {pictures} 张图）"


def _browse(text) -> list:
    """侧栏浏览器：几步操作，一次回复做一步。「打开网页 网址」「点 名字」「填 名字 = 字」「截图」「读网页」「关网页」，
    或者「试网页 网址」：在本机测试页（scripts/browser_fixtures/form.html）上把打开、填、点、截图、读走一遍。"""
    if m := re.search(r"(试|打开)网页\s*(\S+)", text):
        go = [_call("browser_open", url=m[2])]
        return go if m[1] == "打开" else [*go, _call("browser_steps", steps=[{"action": "type", "name": "用户名", "text": "灵犀"}, {"action": "click", "name": "添加一行"}]),
                                         _call("browser_screenshot", question="页面上有什么"), _call("browser_read_text")]
    if m := re.match(r"点\s*(\S+)", text):
        return [_call("browser_steps", steps=[{"action": "click", "name": m[1]}])]
    if m := re.match(r"填\s*(\S+)\s*=\s*(.+)", text):
        return [_call("browser_steps", steps=[{"action": "type", "name": m[1], "text": m[2]}])]
    return {"截图": [_call("browser_screenshot", question="页面上有什么")], "读网页": [_call("browser_read_text")], "关网页": [_call("browser_close")]}.get(text, [])


def answer(messages) -> list:
    """给出这一次回复：字符串是正文，_call 是工具调用。"""
    asked = max((i for i, m in enumerate(messages) if m["role"] == "user" and _said(m)), default=0)
    results = [m for m in messages[asked + 1:] if m["role"] == "tool"]
    text = _said(messages[asked])
    steps = _browse(text)
    if len(results) < len(steps):
        return [f"第 {len(results) + 1} 步。", steps[len(results)]]
    if results:
        return [f"工具说：{_plain(results[-1].get('content'))[:200]}\n\n做完了。"]
    if "写文件" in text:
        return ["好，写一个文件。", _call("write_file", path="hello.txt", content="你好，外壳\n第二行\n")]
    if "后台命令" in text:
        return ["起一个后台命令。", _call("run_command", command="ping -n 600 127.0.0.1", background=True)]
    if "跑命令" in text:
        rest = text.split("跑命令", 1)[1].strip(" ：:\n")
        return ["好，跑一条命令。", _call("run_command", command=rest.splitlines()[0] if rest else "echo hello-shell> made-by-command.txt")]
    if "定时" in text:
        return ["好，建一个。", {"tool": "schedule_task", "args": {
            "action": "create", "name": "提交小结", "prompt": "看这个项目前一天的 Git 提交，写三到五句话的小结：改了什么、还有什么没做完。没有提交就说没有。", "repeat": "weekdays", "at": "09:30"}}]
    if "提问" in text:
        return [_call("ask_user", questions=[{"question": "选哪个？", "header": "选择", "options": [
            {"label": "甲", "description": "第一个"}, {"label": "乙", "description": "第二个"}]}])]
    if "做 PDF" in text:
        return [_call("write_document", path="out.pdf", content="# 报告\n\n中文正文 body\n\n---\n\n第二页")]
    if "看图" in text:
        return [_call("read_image", path="shot.png")]
    if "长回复" in text:
        return [LONG]
    return ["我是假模型，只会几样：说「写文件」「跑命令 dir」「后台命令」「提问」「长回复」试试。写文件和跑命令会弹确认卡。侧栏浏览器：「打开网页 https://www.bilibili.com」，开了以后「点 名字」「填 名字 = 字」「截图」「读网页」「关网页」。"]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    pause = 0.01                 # 每个字块之间停多久

    def log_message(self, *_args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        parts = answer(body["messages"]) if body.get("tools") else ["外壳里的一段对话"]       # 不带工具的是起标题那种小活
        if not body.get("stream"):
            text = "".join(p for p in parts if isinstance(p, str))
            data = json.dumps({"id": "x", "object": "chat.completion", "created": 0, "model": MODEL, "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def say(delta, reason=None):
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": MODEL,
                     "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()
        try:
            say({"role": "assistant", "content": ""})
            calls = 0
            for part in parts:
                if isinstance(part, str):
                    for i in range(0, len(part), 6):
                        say({"content": part[i:i + 6]})
                        time.sleep(self.pause)
                else:
                    say({"tool_calls": [{"index": calls, "id": f"call_{time.time_ns()}", "type": "function",
                                         "function": {"name": part["tool"], "arguments": json.dumps(part["args"], ensure_ascii=False)}}]})
                    calls += 1
            say({}, "tool_calls" if calls else "stop")
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass                     # 那边停了


def serve() -> str:
    """在后台线程里开着，返回网址。端口由系统挑，只听 127.0.0.1。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="fake-model", daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/v1"
