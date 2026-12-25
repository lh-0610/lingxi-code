"""假语言服务器（test_rename.py 用）：按正文里的字给答案，不真的懂代码。

- 诊断：正文里每个 `BAD:xxx` 报一个错误「xxx」，每个 `WARN:xxx` 报一个警告；先推一次空的（像只查完语法），再推全的。
- 改名：照项目里 plan.json 说的回；没有就把所有打开过的文件里的整词换掉。
"""
import json
import os
import re
import sys
import threading
import time

docs, lock = {}, threading.Lock()
SLOW = float(os.environ.get("FAKE_LSP_SLOW") or 0)


def send(msg):
    data = json.dumps(dict(msg, jsonrpc="2.0")).encode()
    with lock:
        sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
        sys.stdout.buffer.flush()


def push(uri, version):
    def later():
        text = docs[uri]
        send({"method": "textDocument/publishDiagnostics", "params": {"uri": uri.replace(":/", "%3A/", 1).replace("file%3A", "file:") if "win" in sys.platform else uri, "version": version, "diagnostics": []}})
        time.sleep(.1 + SLOW)
        found = []
        for n, line in enumerate(text.split("\n")):
            for m in re.finditer(r"(BAD|WARN):(\w+)", line):
                found.append({"range": {"start": {"line": n, "character": m.start()}, "end": {"line": n, "character": m.end()}}, "severity": 1 if m[1] == "BAD" else 2, "message": m[2]})
        send({"method": "textDocument/publishDiagnostics", "params": {"uri": uri, "version": version, "diagnostics": found}})
    threading.Thread(target=later, daemon=True).start()


def rename(p):
    if os.path.exists("plan.json"):
        with open("plan.json", encoding="utf-8") as f:
            return json.load(f)
    uri, at = p["textDocument"]["uri"], p["position"]
    line = docs[uri].split("\n")[at["line"]].encode("utf-16-le")
    start = len(line[:at["character"] * 2].decode("utf-16-le"))
    word = re.match(r"\w+", line.decode("utf-16-le")[start:])
    if not word:
        return {"error": {"code": -32600, "message": "这里没有能改名的东西"}}
    edits = []
    for n, one in enumerate(docs[uri].split("\n")):
        for m in re.finditer(rf"\b{word[0]}\b", one):
            a, b = (len(one[:x].encode("utf-16-le")) // 2 for x in m.span())
            edits.append({"range": {"start": {"line": n, "character": a}, "end": {"line": n, "character": b}}, "newText": p["newName"]})
    return {"result": {"changes": {uri: edits}}}


while True:
    size = 0
    while (head := sys.stdin.buffer.readline()) not in (b"\r\n", b""):
        if head.lower().startswith(b"content-length"):
            size = int(head.split(b":")[1])
    if not size:
        break
    msg = json.loads(sys.stdin.buffer.read(size))
    method, params = msg.get("method"), msg.get("params") or {}
    if method in ("textDocument/didOpen", "textDocument/didChange"):
        doc = params["textDocument"]
        docs[doc["uri"]] = doc["text"] if "text" in doc else params["contentChanges"][0]["text"]
        push(doc["uri"], doc["version"])
    elif method == "textDocument/rename":
        send({"id": msg["id"], **rename(params)})
    elif method == "exit":
        break
    elif "id" in msg:
        send({"id": msg["id"], "result": None})
