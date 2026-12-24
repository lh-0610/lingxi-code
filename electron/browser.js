/** 侧栏浏览器：一个网站一个 WebContentsView，和界面页各用各的进程、各用各的会话（登录数据）。

    网站是不可信的：没有我们的 preload 通道、没有 Node、沙箱开着；弹窗、下载、权限、网址都先问这边。
    读页面结构用现成的 src/browser/tree.js，装在隔离的环境里——网站的脚本看不见它，也改不了它。 */
const { session, WebContentsView } = require('electron');
const { join } = require('node:path');

const PARTITION = 'persist:browse';     // 带 persist 才落盘：下次打开还登录着

class SideBrowser {
  /** hooks：blocked(网址) → 真就拦；opened(网址)、download(名字) 告诉外面一声。 */
  constructor(win, root, hooks = {}) {
    this.win = win;
    this.hooks = hooks;
    this.session = session.fromPartition(hooks.partition ?? PARTITION);
    this.session.setUserAgent(this.session.getUserAgent().replace(/ (Electron|lingxi-shell|灵犀)\/\S+/g, ''), 'zh-CN,zh');
    this.session.setPermissionRequestHandler((_c, _what, answer) => answer(false));
    this.session.setPermissionCheckHandler(() => false);
    if (!this.session.getPreloadScripts().length) {
      this.session.registerPreloadScript({ type: 'frame', id: 'lx-tree', filePath: join(root, 'src', 'browser', 'tree.js') });
      this.session.registerPreloadScript({ type: 'frame', id: 'lx-tree-calls', filePath: join(__dirname, 'browser_preload.js') });
    }
    this.session.webRequest.onBeforeRequest((d, answer) => answer({ cancel: !!hooks.blocked?.(d.url, d.resourceType) }));
    this.session.on('will-download', (event, item) => { event.preventDefault(); hooks.download?.(item.getFilename()); });
    // backgroundThrottling 关掉：窗口被挡住、最小化时内核会让页面停画，灵犀的点击就收不到了（实测）
    this.view = new WebContentsView({ webPreferences: { backgroundThrottling: false, session: this.session, sandbox: true, contextIsolation: true, nodeIntegration: false, nodeIntegrationInSubFrames: true } });
    this.web = this.view.webContents;
    this.web.setWindowOpenHandler(({ url }) => { hooks.opened?.(url); return { action: 'deny' }; });
    this.web.on('will-navigate', e => { if (!/^(https?:|about:blank)/.test(e.url)) e.preventDefault(); });
    this.calls = new Map();
    this.web.ipc.on('lx-answer', (_e, id, got) => { this.calls.get(id)?.(got); this.calls.delete(id); });
  }

  show(bounds) {
    this.win.contentView.addChildView(this.view);
    this.view.setBounds(bounds);
  }

  hide() { this.win.contentView.removeChildView(this.view); }

  open(url) { return this.web.loadURL(url); }

  /** 叫页面里 tree.js 的一个方法（snapshot / find / readText …）。frame 不给就是最外面那层。 */
  call(method, args, frame = this.web.mainFrame) {
    const id = Math.random().toString(36).slice(2);
    return new Promise((done, fail) => {
      const late = setTimeout(() => { this.calls.delete(id); fail(new Error('页面没回答')); }, 5000);
      this.calls.set(id, got => { clearTimeout(late); done(got); });
      frame.send('lx-call', id, method, args ?? {});
    });
  }

  /** 真的鼠标点击（网页里 isTrusted 是真），坐标是页面的 CSS 像素。不动系统鼠标、不抢窗口焦点。 */
  click(x, y, button = 'left') {
    for (const type of ['mouseMove', 'mouseDown', 'mouseUp']) this.web.sendInputEvent({ type, x: Math.round(x), y: Math.round(y), button, clickCount: 1 });
  }

  /** 调试协议：弹框、选文件、整页截图这些 Electron 自己的接口没有，都走它。 */
  async cdp(method, params) {
    if (!this.web.debugger.isAttached()) this.web.debugger.attach('1.3');
    return this.web.debugger.sendCommand(method, params);
  }

  close() { if (!this.web.isDestroyed()) this.web.close(); }
}

module.exports = { SideBrowser };
