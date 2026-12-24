"""键盘归谁：真外壳、真焦点。只能在隐藏桌面里跑（hidden_desktop.py），由 test_shell_browser_ui.py 起；都对就打一行 OK。"""
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

from test_shell_browser_ui import FORM, Browsing, serve  # noqa: E402

CLAIMED = "!!document.querySelector('.gate.keys')"
CARD = "!!document.querySelector('.gate')"


def main(data):
    t0 = time.monotonic()
    step = lambda what: print(f"{time.monotonic() - t0:5.1f} 秒  {what}")       # noqa: E731 - 没过的时候看停在哪
    s = Browsing(data, closes="ask")
    try:
        s.ready()
        s.site("win.setBounds({ x: 100, y: 60, width: 1200, height: 800 }); win.show(); win.focus(); win.webContents.focus()")
        focus = lambda: s.site("return [win.webContents.isFocused(), site.hasFocus()]")       # noqa: E731
        s.wait(lambda: focus() == [True, False], "窗口拿到焦点")
        base = serve()
        step("窗口拿到焦点")
        # 灵犀打开、点、填：键盘一直在界面上
        s.tell("试网页 " + base + FORM)
        assert focus() == [True, False], "灵犀操作网页，键盘还在界面上"

        step("灵犀操作完了")
        # 没人在打字时来的卡，照旧接快捷键（对照：下面那条不接，不是因为别的）
        s.js("(i => { i.focus(); document.execCommand('insertText', false, '写文件'); return 1; })(document.querySelector('#input'))")
        time.sleep(2.2)
        s.js("(document.querySelector('#send').click(), 1)")
        s.until(CARD)
        s.until(CLAIMED)
        step("闲着时来的卡接了快捷键")
        # 用户点进网页：那张卡不再接快捷键
        s.site("site.tab.web.focus()")
        s.wait(lambda: focus() == [False, True], "键盘进了网页")
        s.until("!" + CLAIMED)
        time.sleep(0.6)
        s.click("拒绝")
        s.until("!" + CARD)
        step("点进网页，卡不接了")
        # 键盘在网页里时来的卡：不接
        s.js("(i => { i.focus(); document.execCommand('insertText', false, '写文件'); return 1; })(document.querySelector('#input'))")
        time.sleep(2.2)
        s.js("(document.querySelector('#send').click(), 1)")
        s.until(CARD)
        time.sleep(0.5)
        assert focus() == [False, True] and not s.js(CLAIMED), "键盘在网页里，来的卡不接快捷键"
        time.sleep(0.3)
        s.click("拒绝")

        step("键盘在网页里，新来的卡不接")
        # 正在网页里打字时来了弹窗：网页让开，键盘两秒以后才给界面，而且不停在按钮上
        key = "for (const type of ['keyDown', 'keyUp']) site.tab.web.sendInputEvent({ type, keyCode: 'k' })"
        s.site(key)
        typed = time.monotonic()
        s.ask("x")                               # 不是在界面上点出来的弹窗：点 × 时问的那句
        s.until("!!document.querySelector('#popups .pcard')")
        assert s.site("return site.place.under"), "网页让开了"
        while time.monotonic() - typed < 1.5:
            assert focus()[0] is False, "还算在打字：键盘不能落到弹窗上"
            time.sleep(0.1)
        s.wait(lambda: focus() == [True, False], "停手以后键盘给界面", 4)
        s.until("document.querySelector('#popups').contains(document.activeElement)")
        assert s.js("document.activeElement.tagName") != "BUTTON", "不停在按钮上"
        step("弹窗等停手才拿键盘")
        s.ask("key", code="Return")
        time.sleep(0.3)
        assert s.js("!!document.querySelector('#popups .pcard')"), "回车这时不算"
        s.ask("key", code="Escape")
        s.wait(lambda: s.site("return !site.place.under"), "弹窗收了，网页回来")

        step("弹窗收了，网页回来")
        # 正在地址栏里打字时来的卡：不接快捷键，按的 1 落在地址栏里
        s.js("(i => { i.focus(); document.execCommand('insertText', false, '写文件'); return 1; })(document.querySelector('#input'))")
        time.sleep(2.2)
        s.js("(document.querySelector('#send').click(), document.querySelector('#file .saddr').focus(), 1)")
        s.until(CARD)
        time.sleep(0.7)
        s.ask("key", code="1")
        time.sleep(0.3)
        assert s.js(CARD) and not s.js(CLAIMED) and s.js("document.querySelector('#file .saddr').value") == "1", "按的 1 是网址里的字"
        s.click("拒绝")
        s.until("!" + CARD)
        # 离得远的菜单开着，点到网页里去：菜单收起来
        s.ask("key", code="Escape")
        step("地址栏里打字，卡不接")
        s.js("(document.querySelector('#foot button').click(), 1)")
        s.until("!!document.querySelector('#popups .pmenu')")
        s.site("site.tab.web.focus()")
        s.until("!document.querySelector('#popups .pmenu')")
        # 开发者工具：键盘在网页里按 F12 也开，再按收
        f12 = "const at = site.tab.tools?.webContents.isFocused() ? site.tab.tools.webContents : site.tab.web; for (const type of ['keyDown', 'keyUp']) at.sendInputEvent({ type, keyCode: 'F12' })"
        s.site(f12)
        s.wait(lambda: s.site("return !!site.tab.tools?.getVisible()"), "F12 开了开发者工具")
        s.site("site.tab.web.focus()")
        s.site(f12)
        s.wait(lambda: s.site("return !site.tab.tools"), "再按收起来")
        step("F12 开、收")
        # 弹成单独的窗口（隐藏桌面里才真开）；在那里关掉窗口，或者又停靠回来，都只剩一份
        tools = lambda: s.site("return process.getBuiltinModule('module').createRequire(process.execPath)('electron').webContents.getAllWebContents().filter(w => w.getURL().startsWith('devtools://')).length")       # noqa: E731
        s.site("site.quiet = false; await site.drive({ drive: 'poptools', tab: site.tab.id })")
        s.wait(lambda: tools() == 1 and s.site("return !!site.tab.popped?.isVisible()"), "单独的窗口开了")
        s.site("site.tab.popped.close()")
        s.wait(lambda: tools() == 0 and s.site("return !site.tab.popped"), "关了")
        s.site("await site.drive({ drive: 'poptools', tab: site.tab.id })")
        s.wait(lambda: tools() == 1, "又开")
        s.site("await site.drive({ drive: 'tools', tab: site.tab.id })")
        s.wait(lambda: tools() == 1 and s.site("return !!site.tab.tools && !site.tab.popped"), "停靠回来，单独的那份收了")
        s.site("site.quiet = true; await site.drive({ drive: 'untools', tab: site.tab.id })")
        s.wait(lambda: tools() == 0, "都收了")
        step("单独窗口")
        print("OK")
    finally:
        s.last("close")
        try:
            s.p.wait(15)
        except Exception:
            s.p.kill()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp())
