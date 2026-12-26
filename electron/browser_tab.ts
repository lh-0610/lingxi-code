/** 一个网页标签：页面、导航到哪了、控制台、问页面话、弹框和选文件。

    - **导航按「哪一次」算**：nav 每开始一次加一。打开网页成没成，听的是那次导航自己的回话（Page.navigate）；事件分不清是哪一次的，
      同一个网址刚失败又重开，上一次迟到的「失败」会落到这一次头上，所以换上新文档时把之前记的都作废。
    - **问页面话**（ask）：编号只用一次，只收问的那个框架答的；问完页面换了文档，马上算没问到，不傻等。
    - 接着调试协议（debugger）：跨站子框架里的真点击、网页要选文件、整页截图，Electron 自己的接口都做不到。它和开发者工具能同时开。 */
import {
  BrowserWindow, View, WebContentsView, webFrameMain, type BaseWindow, type HandlerDetails, type WebContents, type WebFrameMain,
} from 'electron';
import { randomBytes } from 'node:crypto';
import { guardTab, guardTools, toolPrefs } from './browser_rules';
import type { Browser, Job } from './browser';
import type { Dialogs, Size } from './types';

/** 做完回给后台的一包；ok 不成的时候 error 写着为什么。 */
export interface Reply { ok: boolean; error?: string | null; [more: string]: any }          // eslint-disable-line -- 别的几样各个动作不同，后台那边认
export interface Given { opener?: number | null; web?: WebContents | null }
export interface Note { level: string; text: string; t: number; nav: number }

const CONSOLE_CAP = 200, TEXT_CAP = 2000;
const LEAVE_MS = 5000;                  // 我们自己要离开这一页以后，多久内的「确定离开吗」放行
const ACTIVE_MS = 5000;                 // 用户点过、按过键以后，多久内弹新窗口算他要的（Chromium 自己也是这个数）
const LEVELS: Record<string, string> = { error: 'error', warning: 'warn' };
const ICON_MAX = 256 * 1024;            // 网站的图标最多要这么大
const BOXES = 8, BOXES_MS = 10000;       // 这么久里最多问这么多个弹框：网站一直循环弹的话，后面的直接取消，不拿去烦人
const LEAVE_TEXT = '确定离开这个页面吗？页面上有没保存的修改。';
// 只读的问话：问的时候页面正好换了文档，再问新的那份就是；动手的不重来，免得做两遍
const READS = new Set('snapshot find readText console state frameBoxes focusInfo watchReport size'.split(' '));
const UNCHOOSE = `function () {
  const had = this.files.length; this.value = '';
  for (const kind of had ? ['input', 'change'] : ['cancel']) this.dispatchEvent(new Event(kind, { bubbles: true }));
}`;
const EMPTY_ERROR = 'ERR_HTTP_RESPONSE_CODE_FAILURE';         // 服务器回了 4xx / 5xx、什么内容也没给
const GONE = Symbol('换了文档');
// 手机版报的标识：安卓上的 Chrome，版本和内核对得上
const CHROME = process.versions.chrome.split('.')[0];
const PHONE = {
  userAgent: `Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${CHROME}.0.0.0 Mobile Safari/537.36`, acceptLanguage: 'zh-CN,zh', platform: 'Linux armv81',
  userAgentMetadata: { brands: ['Chromium', 'Google Chrome'].map(brand => ({ brand, version: CHROME })), platform: 'Android', platformVersion: '10.0.0', architecture: '', model: 'K', mobile: true },
};

export const wait = (ms: number) => new Promise<void>(done => setTimeout(done, ms));

export class Tab {
  browser!: Browser;
  id!: number;
  opener!: number | null;
  view: WebContentsView;
  web: WebContents;
  box: View;
  nav: number;
  at: string;
  committed: number;
  loading: boolean;
  failed: { code: number; text: string; crashed?: boolean } | null;
  status: number;
  cert: { url: string; desc: string } | null;
  sink: Note[];
  asks: Map<string, { frame: WebFrameMain; node: number; done: (got: string | typeof GONE) => void }>;
  here: Set<string>;
  drawn: boolean;
  held: boolean;
  subs: Set<string>;
  leaveUntil: number;
  activeAt: number;
  upload: { files: string[]; taken: boolean } | null;
  tools: WebContentsView | null;
  phone: Size | null;
  going: string;
  idle: (() => void)[];
  boxes: number[];
  ready: Promise<void>;
  in?: BaseWindow;                      // 这会儿画在哪个窗口里
  room!: Size;                          // 给它留的地方多大
  up?: boolean;                         // 没露着、为了干活叫醒着
  fitted?: string | null;
  lastScale?: number;
  icon?: string;
  modelMenuAt?: number;
  opening?: Job | null;
  poll?: ReturnType<typeof setInterval> | null;
  popped?: BrowserWindow | null;

  /** web：网站自己要开的新窗口，内核已经建好的那个；没有就是我们开的空白标签。 */
  constructor(browser: Browser, id: number, { opener = null, web = null }: Given = {}) {
    Object.assign(this, { browser, id, opener });
    // 设置各用一份：交给 Electron 的那份它会偷偷记上这个网页，共用的话之后「新」开的标签拿到的还是它
    this.view = new WebContentsView({ webPreferences: { ...browser.prefs }, ...(web ? { webContents: web } : {}) });
    this.web = this.view.webContents;
    this.box = new View();                      // 露出来的那块：比网页窄的时候只是裁掉，网页不重排
    this.box.addChildView(this.view);
    this.nav = 0;
    this.at = '';                               // 最后知道的地址
    this.committed = 0;                         // 哪一次已经换上新文档了
    this.loading = false;
    this.failed = null;                         // 这一次没加载成：{ code, text }
    this.status = 0;
    this.cert = null;
    this.sink = [];
    this.asks = new Map();
    this.here = new Set();                      // 哪些框架里有我们那一层（报过到的）
    this.drawn = false;                         // 现在这份文档确认画出来过
    this.held = false;                          // 让它以为自己有焦点，见 hold
    this.subs = new Set();                      // 跨站子框架在调试协议里的通道
    this.leaveUntil = this.activeAt = 0;
    this.upload = null;                         // browser_upload 放好的文件：{ files, taken }
    this.tools = null;                          // 停靠在网页下面的开发者工具
    this.phone = browser.tabs.get(opener!)?.phone ?? null;       // 手机版：多大一块屏 { width, height }。网页自己开的新窗口跟着它（标识内核会带过去）
    this.going = '';
    this.idle = [];
    this.boxes = [];                            // 最近几个弹框是什么时候的
    this.web.setZoomMode('isolated');           // 缩放只管这一个标签：默认是同一个网站的都跟着变
    this.listen();
    guardTab(this);
    this.ready = web ? this.attach() : this.web.loadURL('about:blank').then(() => this.attach());
  }

  async attach() {
    const bug = this.web.debugger;
    bug.attach('1.3');
    bug.on('message', (_e, name, params, session) => this.heard(name, params, session));
    // 手机版先说：网页自己开的新窗口已经在加载了，它一上来就看「能不能触摸」
    await Promise.all([this.phone && this.mimic(), this.watch()]);
  }

  /** session：跨站子框架自己的那条通道，没有就是网页本身（空串它不认）。 */
  cdp(method: string, params: object = {}, session = ''): Promise<any> { return this.web.debugger.sendCommand(method, params, session || undefined); }

  /** 网页要选文件时先告诉我们，不弹系统的对话框。跨站的子框架在别的进程里，各要说一遍，它们里面再套着的也是。 */
  watch(session?: string) {
    const say = (method: string, params?: object) => this.cdp(method, params, session);
    return Promise.all([
      say('Page.enable'), say('Page.setInterceptFileChooserDialog', { enabled: true }),
      say('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: false, flatten: true, filter: [{ type: 'iframe' }, { exclude: true }] }),
    ]);
  }

  heard(name: string, params: any, session?: string) {
    if (name === 'Target.attachedToTarget') {
      this.subs.add(params.sessionId);
      this.watch(params.sessionId).catch(() => {});
      if (this.held) this.pretend(true, params.sessionId);
      if (this.phone) this.mimic(params.sessionId).catch(() => {});
    } else if (name === 'Target.detachedFromTarget') this.subs.delete(params.sessionId);
    else if (name === 'Page.fileChooserOpened') this.choose(params, session);
  }

  // ── 手机版 ──

  /** 换成手机版（size 是多大一块屏，后台给）、换回电脑（null）。标识、触摸、屏幕参数都按安卓手机报，和浏览器 F12 里的设备模拟一样；
      网页实际多宽由后台摆（shell_site.spot）。网站多半是服务器那头就按标识分的，重新加载过才算换过来。 */
  async setPhone(size: Size | null) {
    this.phone = size;
    this.browser.suit(this);
    this.web.setUserAgent(size ? PHONE.userAgent : this.browser.session.getUserAgent());         // 跨站子框架接上调试协议之前先看见的是这个
    await Promise.all([this.mimic(), ...[...this.subs].map(session => this.mimic(session).catch(() => {}))]);
    this.browser.changed();
  }

  /** session：跨站子框架各要说一遍。屏幕和「鼠标当手指」只跟整个网页走。 */
  async mimic(session?: string) {
    const on = !!this.phone;
    await this.cdp('Emulation.setUserAgentOverride', on ? PHONE : { userAgent: '' }, session);
    await this.cdp('Emulation.setTouchEmulationEnabled', { enabled: on, maxTouchPoints: on ? 5 : 1 }, session);
    if (session) return;
    await this.screen();
    await this.finger(on);
  }

  /** 网页以为的屏幕。view：临时把视口拉到这么大（整页截图），不给就是它实际多大。手机版的多宽多高要明说：藏着的网页改了大小，内核不会
      告诉它，一打开还照着原来的宽度排（实测）。 */
  screen(view?: object) {
    if (!this.phone && !view) return this.cdp('Emulation.clearDeviceMetricsOverride');
    const { width, height } = this.view.getBounds(), phone = this.phone && { width, height, screenWidth: this.phone.width, screenHeight: this.phone.height };
    this.fitted = view ? null : `${width}x${height}`;
    return this.cdp('Emulation.setDeviceMetricsOverride', { deviceScaleFactor: 0, mobile: !!phone, ...phone, ...view });
  }

  /** 摆的地方变了：手机版的跟着再说一次多大。正拉大着截图的不动，截完会说。 */
  refit() {
    const { width, height } = this.view.getBounds();
    if (this.phone && this.fitted && this.fitted !== `${width}x${height}`) this.screen().catch(() => {});
  }

  /** 用户的鼠标当手指用：按住拖就是滑。 */
  finger(enabled: boolean) { return this.cdp('Emulation.setEmitTouchEventsForMouse', { enabled, configuration: 'mobile' }); }

  /** 手机版里灵犀动手（点、拖）的时候，先别把鼠标当手指，做完再开：开着时从调试协议按鼠标一直没有回话；从那里发过触摸，用户的
      鼠标又不再当手指了，要重新说（都是实测）。 */
  async byHand(act: () => Promise<void>) {
    if (!this.phone) return act();
    await this.finger(false);
    try { return await act(); } finally { await this.finger(true).catch(() => {}); }
  }

  /** 页面上一个像素（CSS）在屏幕上多大。手机版里没为手机写的网页会整页缩小，和手机上一样。 */
  async scale() {
    const zoom = this.web.getZoomFactor() || 1;
    const shrunk = this.phone ? Number((await this.ask(this.frame(), 'js', { code: 'visualViewport.scale' }))?.value) || 1 : 1;
    return this.lastScale = zoom * shrunk;
  }

  // ── 导航 ──

  listen() {
    const web = this.web, changed = () => this.browser.changed();
    web.on('did-start-navigation', ({ url, isMainFrame, isSameDocument }) => {
      if (!isMainFrame || isSameDocument) return;
      this.nav += 1;
      this.loading = true;
      this.failed = this.cert = null;
      this.status = 0;
      this.going = url;
      this.leaveUntil = 0;                      // 真的开始走了，离开确认已经问过：剩下的放行收回来
      changed();
    });
    web.on('did-navigate', (_e, url, status) => {
      Object.assign(this, { committed: this.nav, status, at: url, drawn: false, failed: null, loading: web.isLoadingMainFrame() });
      if (this.icon) { this.icon = ''; this.browser.tell({ icon: [this.id, ''] }); }
      changed();
    });
    // 框架换上了新文档：问旧文档的话没人答了
    web.on('did-frame-navigate', (_e, _url, _code, _text, _main, process, routing) => {
      const node = webFrameMain.fromId(process, routing)?.frameTreeNodeId;
      for (const [id, ask] of [...this.asks]) if (ask.node === node) this.settle(id, GONE);
    });
    web.on('page-favicon-updated', (_e, urls) => this.fetchIcon(urls));       // 拿不到就用默认的
    web.on('zoom-changed', (_e, way) => web.setZoomFactor(Math.max(0.25, Math.min(5, web.getZoomFactor() * (way === 'in' ? 1.1 : 1 / 1.1)))));     // 按住 Ctrl 滚
    web.on('context-menu', (_e, at) => {
      if (Date.now() - (this.modelMenuAt ?? 0) < 1000) { this.modelMenuAt = 0; return; }       // 灵犀右键点的：要的是网页自己的菜单
      const { x, y, linkURL: link, selectionText: text, isEditable: edit, editFlags: can } = at;
      this.browser.tell({ menu: { tab: this.id, x, y, link, text, edit, can } });
    });
    web.on('did-navigate-in-page', changed);
    web.on('page-title-updated', changed);
    web.on('did-finish-load', () => { if (this.committed === this.nav) this.stopped(); });
    for (const name of ['did-fail-load', 'did-fail-provisional-load'] as const) {     // 后一个：还没换上新文档就被停下的
      web.on(name as 'did-fail-load', (_e, code, text, url, main) => {
        if (!main || (code === -3 && url !== this.going)) return;           // -3：被停下、被顶替的。顶替它的那次还在走
        this.failed = { code, text };
        this.stopped();
      });
    }
    web.on('did-stop-loading', () => { if (!web.isLoadingMainFrame()) this.stopped(); });
    web.on('will-prevent-unload', event => {
      if (Date.now() < this.leaveUntil) { this.leaveUntil = 0; event.preventDefault(); } else this.browser.tell({ event: ['confirm', this.url(), LEAVE_TEXT] });
    });
    web.on('console-message', ({ level, message, lineNumber, sourceId }) => {
      if (/^(%c)?Electron Security Warning/.test(message)) return;          // 不是网站说的，混进去模型会当成网站的问题
      this.note(LEVELS[level] ?? 'info', `${message} @ ${sourceId}:${lineNumber}`);
    });
    web.on('input-event', (_e, { type }) => {
      if (type === 'mouseDown' || type === 'rawKeyDown' || type === 'touchStart') this.activeAt = Date.now();
    });
    web.on('render-process-gone', (_e, { reason }) => {
      this.failed = { code: 0, text: `网页崩溃了（${reason}）`, crashed: true };
      this.note('error', this.failed.text);
      for (const id of [...this.asks.keys()]) this.settle(id, GONE);
      this.stopped();
      changed();
    });
    web.on('destroyed', () => this.browser.gone(this));
    web.setWindowOpenHandler((details: HandlerDetails) => this.browser.popup(this, details));
    // 弹框都从这里过，不用 Electron 自带的处理：它会真弹一个系统框
    (web as unknown as Dialogs).on('-cancel-dialogs', () => this.browser.unask(this));
    web.removeAllListeners('-run-dialog');
    (web as unknown as Dialogs).on('-run-dialog', ({ dialogType, messageText, defaultPromptText }, answer) => {
      this.dialog(dialogType, messageText, defaultPromptText).then(([ok, text]) => answer(ok, text));
    });
    web.ipc.on('lx-prompt', (event, message: string, value: string) => {
      this.dialog('prompt', message, value).then(([ok, text]) => { event.returnValue = ok ? text : null; });
    });
    web.ipc.on('lx-here', event => {
      if (event.senderFrame) this.here.add(event.senderFrame.frameToken);
      if (this.here.size > 2000) this.here.delete(this.here.values().next().value!);         // 最早的早就没了
    });
    web.ipc.on('lx-answer', (event, id: string, text: string) => { if (this.asks.get(id)?.frame === event.senderFrame) this.settle(id, text); });
  }

  stopped() {
    if (this.loading) { this.loading = false; this.browser.changed(); }
    for (const go of this.idle.splice(0)) go();
  }

  /** 等到没有在加载的了。 */
  async settled() { while (this.loading) await new Promise<void>(done => this.idle.push(done)); }

  /** 页面真正的地址，内核说的：不信页面自己报的。崩掉的网页一读就抛错，用最后知道的那个。 */
  url(frame?: WebFrameMain) {
    try { return (frame ?? this.web.mainFrame).url; } catch { return frame ? '' : this.at; }
  }

  /** 页面里所有的框架，连它自己；崩掉了一个都没有。 */
  every() { try { return this.web.mainFrame.framesInSubtree; } catch { return []; } }

  leaving() { this.leaveUntil = Date.now() + LEAVE_MS; }

  /** 打开一个网址，等它加载完。改过的代码要跑新的，所以先丢掉留着的旧脚本。 */
  async open(url: string, job: Job): Promise<Reply | null> {
    const t0 = performance.now(), say = (ok: boolean, more?: object): Reply => ({
      ok, loaded: true, url: this.url(), title: this.web.getTitle(), loadMs: Math.round(performance.now() - t0), error: null, nav: this.nav, tab: this.id, phone: !!this.phone, ...more,
    });
    await this.ready;
    this.opening?.end({ ok: false, error: '被新的导航取代' });
    this.browser.unask(this);           // 弹着框的网页是停着的，要去别处就不等人答了
    this.opening = job;
    job.onStop(() => { if (!this.web.isDestroyed()) this.web.stop(); });
    const late = setTimeout(() => job.end(say(false, { loaded: false, error: '加载超时（DOM 可能不完整）' })), job.secs * 1000);
    try {
      const at = this.url(), first = at === '' || at === 'about:blank';
      if (!first && !await this.forget() && !job.over) await this.unstick();
      if (job.over) return null;
      this.leaving();
      const mine = this.nav + 1;
      const same = new URL(url).hash && at.split('#')[0] === url.split('#')[0];
      const got = await this.cdp('Page.navigate', { url });
      if (same && !got.loaderId) {              // 只差 #：内核当成页内跳转，不重新加载；「打开」要的是重新开
        for (let n = 0; this.url() !== url && n < 100; n += 1) await wait(10);
        this.leaving();
        await this.reload();
      }
      if (got.isDownload) return say(false, { error: '这个地址是下载文件，不是网页' });
      const text = (got.errorText ?? '').replace('net::', ''), moved = this.nav > mine;        // moved：网页自己又转走了，看后来那次
      if (!text) { this.failed = null; this.loading = this.web.isLoadingMainFrame(); }         // 换上新文档了：之前记的是上一次的
      await Promise.race([this.settled(), ...(text && !moved ? [wait(1000)] : [])]);
      if (job.over) return null;
      if (first) this.dropBlank();
      const why = text && !moved ? text : this.failed?.text;
      // 服务器回 4xx / 5xx：有没有内容都算打开了，把状态码说清楚
      if (why === EMPTY_ERROR || (!why && this.status >= 400)) return say(true, { httpStatus: this.status });
      if (why === 'ERR_ABORTED') return say(false, { error: '加载被停止（面板里点了停止？）' });
      return why ? say(false, { error: `没打开：${why}` }) : say(true);
    } finally {
      clearTimeout(late);
      if (this.opening === job) this.opening = null;
    }
  }

  /** 整页重新加载，不用缓存。等到真的开始了才返回。 */
  async reload() {
    const was = this.nav;
    this.web.reloadIgnoringCache();
    for (let n = 0; this.nav === was && n < 100; n += 1) await wait(10);
  }

  /** 建标签时垫的那张空白页不留在历史里，不然第一页也能「后退」。 */
  dropBlank() {
    const history = this.web.navigationHistory;
    if (history.length() > 1 && history.getEntryAtIndex(0)?.url === 'about:blank') history.removeEntryAtIndex(0);
  }

  /** 丢掉留着的旧脚本。返回页面答没答。 */
  async forget() {
    await this.browser.session.clearCache();
    return Promise.race([Promise.all(this.every().filter(f => this.known(f)).map(f => this.ask(f, 'forget'))).then(() => true), wait(500).then(() => false)]);
  }

  /** 页面转死了（死循环）：离开它要它先点头，它点不了，一直走不掉——接着调试协议的时候内核不管这个。再等一会儿，还没反应就结束它。
      和别的标签共用一个进程的不动。 */
  async unstick() {
    if (await Promise.race([this.ask(this.frame(), 'size').then(() => true), wait(2500).then(() => false)])) return;
    const pid = this.web.getOSProcessId();
    if ([...this.browser.tabs.values()].some(t => t !== this && t.web.getOSProcessId() === pid)) return;
    const gone = new Promise(done => this.web.once('render-process-gone', done));
    this.web.forcefullyCrashRenderer();
    await Promise.race([gone, wait(2000)]);     // 真没了再走：早一步的话，这次导航会跟着它一起断
  }

  // ── 问页面 ──

  /** f / f.0 / f.0.1：第几个子框架。 */
  frame(path?: string): WebFrameMain | null {
    try {
      let at: WebFrameMain | undefined = this.web.mainFrame;
      for (const i of path ? path.split('.').slice(1) : []) at = at?.frames[Number(i)];
      return at && !at.isDestroyed() ? at : null;
    } catch { return null; }
  }

  settle(id: string, got: string | typeof GONE) {
    const ask = this.asks.get(id);
    this.asks.delete(id);
    ask?.done(got);
  }

  /** 这个框架里有没有我们那一层：报过到的才有。空的、被拦下的框架一直不会有。 */
  known(frame: WebFrameMain) { try { return this.here.has(frame.frameToken); } catch { return false; } }

  /** 文档刚换上的话稍等一下。 */
  async arrived(frame: WebFrameMain) {
    for (let n = 0; !this.known(frame); n += 1) {
      if (n === 15) return false;
      await wait(20);
    }
    return true;
  }

  /** 问一个框架一句话，回它答的。框架没了、换了文档：只读的再问一次新的，其余说没问到。 */
  async ask(frame: WebFrameMain | null, how: string, what?: { method?: string; args?: object; code?: string }, again = true): Promise<Reply> {
    if (!frame) return { ok: false, error: this.failed?.text ?? '页面没了' };
    if (!await this.arrived(frame)) return { ok: false, error: '__lx 未注入' };
    const id = randomBytes(12).toString('hex');
    let node: number | undefined;
    const text = await new Promise<string | typeof GONE>(done => {
      try {
        node = frame.frameTreeNodeId;
        this.asks.set(id, { frame, node, done });
        frame.send('lx-ask', id, how, what);
      } catch { this.asks.delete(id); done(GONE); return; }          // 正好没了
      this.poll ??= setInterval(() => this.sweep(), 200);
    });
    if (text !== GONE) return JSON.parse(text);
    const now = this.frame();
    if (again && READS.has(what?.method ?? how) && now?.frameTreeNodeId === node) return this.ask(now, how, what, false);
    return { ok: false, error: this.failed?.text ?? '页面正好换了，没问到' };
  }

  /** 框架整个没了的，没有谁会来答。 */
  sweep() {
    for (const [id, { frame }] of [...this.asks]) if (frame.isDestroyed() || frame.detached) this.settle(id, GONE);
    if (!this.asks.size) { clearInterval(this.poll!); this.poll = null; }
  }

  async lx(method: string, args: object, path?: string) {
    const frame = this.frame(path);
    if (!frame) return { ok: false, error: `frame 不存在 ${path}` };
    const got = await this.ask(frame, 'lx', { method, args });
    if (got && typeof got === 'object') {
      got.qtUrl = path ? this.url(this.frame(path) ?? frame) : this.url();         // 判来源、写围栏用的地址，工具层认这个名字
      if (got.nextSeq) this.browser.seed = Math.max(this.browser.seed, Number(got.nextSeq) || 0);
    }
    return got;
  }

  /** 第一帧画出来了才收得到点击。 */
  async painted(ms = 3000) {
    if (this.drawn) return;
    const nav = this.nav;
    if (await Promise.race([this.ask(this.frame(), 'drawn').then(got => got.ok), wait(ms)]) && nav === this.nav) this.drawn = true;
  }

  // ── 控制台、弹框、选文件 ──

  note(level: string, text: string) {
    this.sink.push({ level, text: String(text).slice(0, TEXT_CAP), t: Date.now() / 1000, nav: this.nav });
    if (this.sink.length > CONSOLE_CAP) this.sink.shift();
  }

  async dialog(kind: string, message: string, value = ''): Promise<[boolean, string]> {
    if (kind === 'alert') this.note('warn', `alert: ${message}`);
    this.boxes = this.boxes.filter(at => Date.now() - at < BOXES_MS);
    this.boxes.push(Date.now());
    const [ok, text]: [boolean, string] = (this.boxes.length <= BOXES && await this.browser.ask({ kind, url: this.url(), text: message, value }, this) as [boolean, string] | null) || [false, ''];
    if (kind !== 'alert') this.note(ok ? 'info' : 'warn', `${kind}（${ok ? (kind === 'confirm' ? '用户同意了' : '用户填了') : '已取消'}）: ${message}`);
    return [ok, text];
  }

  /** 网页要选文件：browser_upload 放好了就给它；没放的问后台——模型弄出来的不选，用户自己点的开系统对话框。 */
  async choose({ mode, backendNodeId }: { mode: string; backendNodeId: number }, session?: string) {
    const many = mode === 'selectMultiple';
    let files = this.upload?.files;
    if (files) this.upload!.taken = true;
    else files = await this.browser.ask({ kind: 'files', url: this.url(), many }, this) as string[] | null ?? [];
    if (this.web.isDestroyed()) return;
    try {
      if (files.length) { await this.cdp('DOM.setFileInputFiles', { files: many ? files : files.slice(0, 1), backendNodeId }, session); return; }
      // 没选：原来选着的跟着清掉，和在系统对话框里点取消一样（给它一个空单子它不理）
      const { object } = await this.cdp('DOM.resolveNode', { backendNodeId }, session);
      await this.cdp('Runtime.callFunctionOn', { objectId: object.objectId, functionDeclaration: UNCHOOSE }, session);
    } catch (e) { this.note('warn', `文件没交给网页: ${(e as Error).message}`); }
  }

  /** 网站的图标：用网站自己的会话去拿，只要一小份，原样交给后台解开、缩小、重新编码。界面页不联网，也见不到网站给的文件。 */
  async fetchIcon(urls: string[]) {
    const nav = this.nav;
    for (const url of urls.filter(u => u.length < ICON_MAX * 2 && /^(https?:|data:image\/)/i.test(u) && !/^data:image\/svg|\.svg([?#]|$)/i.test(u)).slice(0, 4)) {
      const icon = await this.fetchSmall(url).catch(() => null);
      if (nav !== this.nav || this.web.isDestroyed()) return;
      if (!icon) continue;
      this.icon = icon.toString('base64');
      this.browser.tell({ icon: [this.id, this.icon] });
      return;
    }
  }

  async fetchSmall(url: string) {
    if (/^data:/i.test(url)) {                  // 写在网址里的：fetch 不认，自己解
      const at = url.indexOf(','), icon = /;base64$/i.test(url.slice(0, at)) ? Buffer.from(url.slice(at + 1), 'base64') : null;
      return icon?.length && icon.length <= ICON_MAX ? icon : null;
    }
    const got = await this.browser.session.fetch(url, { credentials: 'omit', signal: AbortSignal.timeout(10000) }), parts: Uint8Array[] = [];
    let size = 0;
    for await (const part of (got.ok ? got.body : []) as AsyncIterable<Uint8Array>) {
      size += part.length;
      if (size > ICON_MAX) return null;
      parts.push(part);
    }
    return size ? Buffer.concat(parts) : null;
  }

  // ── 开发者工具 ──

  /** 停靠在网页下面 / 收掉。内容是内核自带的那一套，画在单独一层里，和网页、界面都不是一个会话。 */
  dock(on: boolean) {
    if (on === !!this.tools || (on && this.web.isDestroyed())) return;
    if (!on) {
      const { tools } = this;
      this.tools = null;
      if (!this.web.isDestroyed()) this.web.closeDevTools();
      if (!this.browser.win.isDestroyed()) this.browser.win.contentView.removeChildView(tools!);
      if (!tools!.webContents.isDestroyed()) tools!.webContents.close();
      return;
    }
    this.unpop();
    const tools = this.tools = new WebContentsView({ webPreferences: { ...toolPrefs(), focusOnNavigation: false } }), web = tools.webContents;
    web.on('focus', () => this.browser.focused?.(this, true));
    web.on('before-input-event', (event, key) => { this.browser.focused?.(this, true); this.browser.shortcut(this, web, event, key); });
    guardTools(web);
    tools.setVisible(false);
    this.browser.win.contentView.addChildView(tools);
    this.web.setDevToolsWebContents(web);
    this.web.openDevTools({ mode: 'detach', activate: false });
    this.browser.lay(this);
  }

  /** 弹成单独的窗口。同一个网页只能挂一份，停靠的那份先收掉。 */
  popTools() {
    this.dock(false);
    if (this.browser.quiet) { this.browser.did.push('poptools'); return; }
    if (this.popped) { this.popped.focus(); return; }
    const win = this.popped = new BrowserWindow({ width: 900, height: 700, title: '开发者工具', autoHideMenuBar: true, webPreferences: toolPrefs() });
    win.on('closed', () => { if (this.popped === win) this.unpop(); });
    guardTools(win.webContents);
    this.web.setDevToolsWebContents(win.webContents);
    this.web.openDevTools({ mode: 'detach' });
  }

  unpop() {
    const win = this.popped;
    if (!win) return;
    this.popped = null;
    if (!this.web.isDestroyed()) this.web.closeDevTools();
    if (!win.isDestroyed()) win.destroy();
  }

  /** 键盘在这个网页，或者它的开发者工具里。 */
  focused() { return [this.web, this.tools?.webContents].some(web => web && !web.isDestroyed() && web.isFocused()); }

  // ── 露不露着 ──

  /** 叫醒：标签没露出来、窗口收着、最小化时，页面照样排版、画、收点击。 */
  wake(on: boolean) {
    this.up = on;
    if (this.web.isDestroyed()) return;
    this.web.setBackgroundThrottling(!on);
    this.browser.lay(this);
  }

  /** 灵犀操作它的时候，让网页以为自己有焦点。键盘其实在灵犀的输入框里：不说的话，网页要等点下去才「拿到焦点」，按钮这时冒出
      焦点框，会被当成点击的效果报给模型——其实什么都没变。只在露着、叫醒的时候开：开着的网页不肯睡。 */
  async hold(on: boolean) {
    if (this.held === on || this.web.isDestroyed()) return;
    this.held = on;
    await Promise.all(['', ...this.subs].map(session => this.pretend(on, session)));
  }

  pretend(enabled: boolean, session?: string) { return this.cdp('Emulation.setFocusEmulationEnabled', { enabled }, session).catch(() => {}); }

  /** 用户刚在这一页点过、按过键：接着弹的一个新窗口算他要的。 */
  takeActive() {
    const ok = Date.now() - this.activeAt < ACTIVE_MS;
    this.activeAt = 0;
    return ok;
  }

  close() {
    this.unpop();
    clearInterval(this.poll!);
    for (const id of [...this.asks.keys()]) this.settle(id, GONE);
    if (!this.web.isDestroyed()) this.web.close();
  }
}
