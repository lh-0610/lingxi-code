"""网站动不动得了剪贴板：真的写、真的读。只能在自己的窗口站里跑（hidden_desktop.py --clipboard），由 test_shell_browser.py 起。"""
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
os.environ["QT_QPA_PLATFORM"] = "offscreen"


def main(data):
    import win32clipboard as wc
    import win32service

    from PySide6.QtWidgets import QApplication
    assert "WinSta0" not in str(win32service.GetUserObjectInformation(win32service.GetProcessWindowStation(), 2)), "这是用户的剪贴板，不许跑"
    app = QApplication(["x", "-platform", "offscreen"])
    from shell_browser_host import Host
    from test_shell_browser import Handler, serve

    def put(text):
        wc.OpenClipboard()
        wc.EmptyClipboard()
        wc.SetClipboardText(text, wc.CF_UNICODETEXT)
        wc.CloseClipboard()

    def get():
        wc.OpenClipboard()
        try:
            return wc.GetClipboardData(wc.CF_UNICODETEXT) if wc.IsClipboardFormatAvailable(wc.CF_UNICODETEXT) else None
        finally:
            wc.CloseClipboard()
    Handler.cross_base = ""
    server = serve()
    host = Host(data)
    box = {}

    def check():
        call = host.engine.call
        put("用户原来的")
        call("open", url=f"http://127.0.0.1:{server.server_port}/form.html")
        call("show")
        host.page_js("document.body.innerHTML = '<input id=i value=网站的字><button id=b style=\"position:absolute;left:300px;top:10px\">复制</button>';"
                     "b.onclick = () => { i.select(); window.r = document.execCommand('copy') }; 1")
        call("mouse", x=310, y=20)
        time.sleep(0.3)
        assert host.page_js("typeof r") == "boolean", "按钮真点到了"
        assert get() == "用户原来的", "网站的复制按钮"
        # 自己塞东西的写法，和冒充用户按了 Ctrl+C
        host.page_js("addEventListener('copy', e => { e.clipboardData.setData('text/plain', '塞的'); e.preventDefault() }); 1")
        host.page_js("dispatchEvent(new KeyboardEvent('keydown', { key: 'c', ctrlKey: true, bubbles: true })); 1")
        call("mouse", x=310, y=20)
        time.sleep(0.3)
        assert get() == "用户原来的", "网站自己造的按键不算用户按的"
        got = host.run("return browser.tab.web.executeJavaScript(\"navigator.clipboard.writeText('写').then(() => '写了', e => e.name)\", true)")
        assert got == "NotAllowedError" and get() == "用户原来的"
        # 用户按 Ctrl+C：照常
        call("open", url=f"http://127.0.0.1:{server.server_port}/form.html?2")
        host.page_js("document.body.innerHTML = '<input id=i value=用户要的>'; i.focus(); i.select(); 1")
        call("key", key="Control+c")
        time.sleep(0.3)
        assert get() == "用户要的"
        box["ok"] = True
    t = threading.Thread(target=check, daemon=True)
    t.start()
    while t.is_alive():
        app.processEvents()
        time.sleep(0.005)
    host.end()
    print("OK" if box.get("ok") else "不对")


if __name__ == "__main__":
    main(sys.argv[1])
