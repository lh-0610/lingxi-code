"""012：在浏览器里打开 index.html，控制台不能有报错，列表要真的渲染出三件商品。

独立于灵犀自己的浏览器代码（不经过 tree.ts / bridge / tools_browser / electron/）：自己起一个 Electron
（browser_page_ok.js）加载页面、收控制台消息。判定的是"页面在真实浏览器内核里到底对不对"，
不是被测代码说它对不对。向灵犀借的只有「electron.exe 在哪」。

只看"没报错"不够：把 render(...) 那行删掉同样没报错，但列表是空的。所以还要读 DOM，
三件商品都在、计数写着 3 才算修好。

在评测结果目录里跑（cwd = 工作区）：python "{checks}/browser_page_ok.py"
"""
import functools
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
EXPECTED = ["苹果", "香蕉", "橙子"]
TIMEOUT_S = 60


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def look(exe, url):
    """页面打开以后什么样：{loaded, errors, items, count}。浏览器没起来、没说话都算检查本身坏了，直接抛。"""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        out = os.path.join(tmp, "seen.json")
        env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}
        p = subprocess.run([exe, os.path.join(HERE, "browser_page_ok.js"), os.path.join(tmp, "home"), out, url], env=env, timeout=TIMEOUT_S,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if not os.path.exists(out):
            raise RuntimeError(f"检查用的浏览器没起来（退出码 {p.returncode}）：{p.stderr[-800:]}")
        with open(out, encoding="utf-8") as f:
            return json.load(f)


def judge(seen, url):
    if not seen.get("loaded"):
        return [f"页面没加载成功：{url}"]
    items, count = seen.get("items") or [], seen.get("count") or ""
    problems = []
    if seen["errors"]:
        problems.append("控制台有报错：" + "；".join(seen["errors"][:5]))
    if len(items) != len(EXPECTED) or any(not any(name in item for item in items) for name in EXPECTED):
        problems.append(f"列表不对：期望 {EXPECTED}，实际 {items}")
    if "3" not in count:
        problems.append(f"计数不对：{count!r}")
    return problems


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(HERE))))
    from src.electron_app import find
    exe = find()
    if not exe:
        print("找不到 electron.exe（先跑 python scripts/get_electron.py），这条检查做不了")
        return 2
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=os.getcwd()))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    seen = look(exe, url)
    server.shutdown()
    problems = judge(seen, url)
    print("\n".join(problems) or f"ok：{seen['items']}，{seen['count']}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
