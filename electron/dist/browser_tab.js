"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.Tab = exports.wait = void 0;
const electron_1 = require("electron");
const node_crypto_1 = require("node:crypto");
const browser_rules_1 = require("./browser_rules");
const CONSOLE_CAP = 200, TEXT_CAP = 2000;
const LEAVE_MS = 5000;
const ACTIVE_MS = 5000;
const LEVELS = { error: 'error', warning: 'warn' };
const ICON_MAX = 256 * 1024;
const BOXES = 8, BOXES_MS = 10000;
const LEAVE_TEXT = '确定离开这个页面吗？页面上有没保存的修改。';
const READS = new Set('snapshot find readText console state frameBoxes focusInfo watchReport size'.split(' '));
const UNCHOOSE = `function () {
  const had = this.files.length; this.value = '';
  for (const kind of had ? ['input', 'change'] : ['cancel']) this.dispatchEvent(new Event(kind, { bubbles: true }));
}`;
const EMPTY_ERROR = 'ERR_HTTP_RESPONSE_CODE_FAILURE';
const GONE = Symbol('换了文档');
const CHROME = process.versions.chrome.split('.')[0];
const PHONE = {
    userAgent: `Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${CHROME}.0.0.0 Mobile Safari/537.36`, acceptLanguage: 'zh-CN,zh', platform: 'Linux armv81',
    userAgentMetadata: { brands: ['Chromium', 'Google Chrome'].map(brand => ({ brand, version: CHROME })), platform: 'Android', platformVersion: '10.0.0', architecture: '', model: 'K', mobile: true },
};
const wait = (ms) => new Promise(done => setTimeout(done, ms));
exports.wait = wait;
class Tab {
    constructor(browser, id, { opener = null, web = null } = {}) {
        Object.assign(this, { browser, id, opener });
        this.view = new electron_1.WebContentsView({ webPreferences: { ...browser.prefs }, ...(web ? { webContents: web } : {}) });
        this.web = this.view.webContents;
        this.box = new electron_1.View();
        this.box.addChildView(this.view);
        this.nav = 0;
        this.at = '';
        this.committed = 0;
        this.loading = false;
        this.failed = null;
        this.status = 0;
        this.cert = null;
        this.sink = [];
        this.asks = new Map();
        this.here = new Set();
        this.drawn = false;
        this.held = false;
        this.subs = new Set();
        this.leaveUntil = this.activeAt = 0;
        this.upload = null;
        this.tools = null;
        this.phone = browser.tabs.get(opener)?.phone ?? null;
        this.going = '';
        this.idle = [];
        this.boxes = [];
        this.web.setZoomMode('isolated');
        this.listen();
        (0, browser_rules_1.guardTab)(this);
        this.ready = web ? this.attach() : this.web.loadURL('about:blank').then(() => this.attach());
    }
    async attach() {
        const bug = this.web.debugger;
        bug.attach('1.3');
        bug.on('message', (_e, name, params, session) => this.heard(name, params, session));
        await Promise.all([this.phone && this.mimic(), this.watch()]);
    }
    cdp(method, params = {}, session = '') { return this.web.debugger.sendCommand(method, params, session || undefined); }
    watch(session) {
        const say = (method, params) => this.cdp(method, params, session);
        return Promise.all([
            say('Page.enable'), say('Page.setInterceptFileChooserDialog', { enabled: true }),
            say('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: false, flatten: true, filter: [{ type: 'iframe' }, { exclude: true }] }),
        ]);
    }
    heard(name, params, session) {
        if (name === 'Target.attachedToTarget') {
            this.subs.add(params.sessionId);
            this.watch(params.sessionId).catch(() => { });
            if (this.held)
                this.pretend(true, params.sessionId);
            if (this.phone)
                this.mimic(params.sessionId).catch(() => { });
        }
        else if (name === 'Target.detachedFromTarget')
            this.subs.delete(params.sessionId);
        else if (name === 'Page.fileChooserOpened')
            this.choose(params, session);
    }
    async setPhone(size) {
        this.phone = size;
        this.browser.suit(this);
        this.web.setUserAgent(size ? PHONE.userAgent : this.browser.session.getUserAgent());
        await Promise.all([this.mimic(), ...[...this.subs].map(session => this.mimic(session).catch(() => { }))]);
        this.browser.changed();
    }
    async mimic(session) {
        const on = !!this.phone;
        await this.cdp('Emulation.setUserAgentOverride', on ? PHONE : { userAgent: '' }, session);
        await this.cdp('Emulation.setTouchEmulationEnabled', { enabled: on, maxTouchPoints: on ? 5 : 1 }, session);
        if (session)
            return;
        await this.screen();
        await this.finger(on);
    }
    screen(view) {
        if (!this.phone && !view)
            return this.cdp('Emulation.clearDeviceMetricsOverride');
        const { width, height } = this.view.getBounds(), phone = this.phone && { width, height, screenWidth: this.phone.width, screenHeight: this.phone.height };
        this.fitted = view ? null : `${width}x${height}`;
        return this.cdp('Emulation.setDeviceMetricsOverride', { deviceScaleFactor: 0, mobile: !!phone, ...phone, ...view });
    }
    refit() {
        const { width, height } = this.view.getBounds();
        if (this.phone && this.fitted && this.fitted !== `${width}x${height}`)
            this.screen().catch(() => { });
    }
    finger(enabled) { return this.cdp('Emulation.setEmitTouchEventsForMouse', { enabled, configuration: 'mobile' }); }
    async byHand(act) {
        if (!this.phone)
            return act();
        await this.finger(false);
        try {
            return await act();
        }
        finally {
            await this.finger(true).catch(() => { });
        }
    }
    async scale() {
        const zoom = this.web.getZoomFactor() || 1;
        const shrunk = this.phone ? Number((await this.ask(this.frame(), 'js', { code: 'visualViewport.scale' }))?.value) || 1 : 1;
        return this.lastScale = zoom * shrunk;
    }
    listen() {
        const web = this.web, changed = () => this.browser.changed();
        web.on('did-start-navigation', ({ url, isMainFrame, isSameDocument }) => {
            if (!isMainFrame || isSameDocument)
                return;
            this.nav += 1;
            this.loading = true;
            this.failed = this.cert = null;
            this.status = 0;
            this.going = url;
            this.leaveUntil = 0;
            changed();
        });
        web.on('did-navigate', (_e, url, status) => {
            Object.assign(this, { committed: this.nav, status, at: url, drawn: false, failed: null, loading: web.isLoadingMainFrame() });
            if (this.icon) {
                this.icon = '';
                this.browser.tell({ icon: [this.id, ''] });
            }
            changed();
        });
        web.on('did-frame-navigate', (_e, _url, _code, _text, _main, process, routing) => {
            const node = electron_1.webFrameMain.fromId(process, routing)?.frameTreeNodeId;
            for (const [id, ask] of [...this.asks])
                if (ask.node === node)
                    this.settle(id, GONE);
        });
        web.on('page-favicon-updated', (_e, urls) => this.fetchIcon(urls));
        web.on('zoom-changed', (_e, way) => web.setZoomFactor(Math.max(0.25, Math.min(5, web.getZoomFactor() * (way === 'in' ? 1.1 : 1 / 1.1)))));
        web.on('context-menu', (_e, at) => {
            if (Date.now() - (this.modelMenuAt ?? 0) < 1000) {
                this.modelMenuAt = 0;
                return;
            }
            const { x, y, linkURL: link, selectionText: text, isEditable: edit, editFlags: can } = at;
            this.browser.tell({ menu: { tab: this.id, x, y, link, text, edit, can } });
        });
        web.on('did-navigate-in-page', changed);
        web.on('page-title-updated', changed);
        web.on('did-finish-load', () => { if (this.committed === this.nav)
            this.stopped(); });
        for (const name of ['did-fail-load', 'did-fail-provisional-load']) {
            web.on(name, (_e, code, text, url, main) => {
                if (!main || (code === -3 && url !== this.going))
                    return;
                this.failed = { code, text };
                this.stopped();
            });
        }
        web.on('did-stop-loading', () => { if (!web.isLoadingMainFrame())
            this.stopped(); });
        web.on('will-prevent-unload', event => {
            if (Date.now() < this.leaveUntil) {
                this.leaveUntil = 0;
                event.preventDefault();
            }
            else
                this.browser.tell({ event: ['confirm', this.url(), LEAVE_TEXT] });
        });
        web.on('console-message', ({ level, message, lineNumber, sourceId }) => {
            if (/^(%c)?Electron Security Warning/.test(message))
                return;
            this.note(LEVELS[level] ?? 'info', `${message} @ ${sourceId}:${lineNumber}`);
        });
        web.on('input-event', (_e, { type }) => {
            if (type === 'mouseDown' || type === 'rawKeyDown' || type === 'touchStart')
                this.activeAt = Date.now();
        });
        web.on('render-process-gone', (_e, { reason }) => {
            this.failed = { code: 0, text: `网页崩溃了（${reason}）`, crashed: true };
            this.note('error', this.failed.text);
            for (const id of [...this.asks.keys()])
                this.settle(id, GONE);
            this.stopped();
            changed();
        });
        web.on('destroyed', () => this.browser.gone(this));
        web.setWindowOpenHandler((details) => this.browser.popup(this, details));
        web.on('-cancel-dialogs', () => this.browser.unask(this));
        web.removeAllListeners('-run-dialog');
        web.on('-run-dialog', ({ dialogType, messageText, defaultPromptText }, answer) => {
            this.dialog(dialogType, messageText, defaultPromptText).then(([ok, text]) => answer(ok, text));
        });
        web.ipc.on('lx-prompt', (event, message, value) => {
            this.dialog('prompt', message, value).then(([ok, text]) => { event.returnValue = ok ? text : null; });
        });
        web.ipc.on('lx-here', event => {
            if (event.senderFrame)
                this.here.add(event.senderFrame.frameToken);
            if (this.here.size > 2000)
                this.here.delete(this.here.values().next().value);
        });
        web.ipc.on('lx-answer', (event, id, text) => { if (this.asks.get(id)?.frame === event.senderFrame)
            this.settle(id, text); });
    }
    stopped() {
        if (this.loading) {
            this.loading = false;
            this.browser.changed();
        }
        for (const go of this.idle.splice(0))
            go();
    }
    async settled() { while (this.loading)
        await new Promise(done => this.idle.push(done)); }
    url(frame) {
        try {
            return (frame ?? this.web.mainFrame).url;
        }
        catch {
            return frame ? '' : this.at;
        }
    }
    every() { try {
        return this.web.mainFrame.framesInSubtree;
    }
    catch {
        return [];
    } }
    leaving() { this.leaveUntil = Date.now() + LEAVE_MS; }
    async open(url, job) {
        const t0 = performance.now(), say = (ok, more) => ({
            ok, loaded: true, url: this.url(), title: this.web.getTitle(), loadMs: Math.round(performance.now() - t0), error: null, nav: this.nav, tab: this.id, phone: !!this.phone, ...more,
        });
        await this.ready;
        this.opening?.end({ ok: false, error: '被新的导航取代' });
        this.browser.unask(this);
        this.opening = job;
        job.onStop(() => { if (!this.web.isDestroyed())
            this.web.stop(); });
        const late = setTimeout(() => job.end(say(false, { loaded: false, error: '加载超时（DOM 可能不完整）' })), job.secs * 1000);
        try {
            const at = this.url(), first = at === '' || at === 'about:blank';
            if (!first && !await this.forget() && !job.over)
                await this.unstick();
            if (job.over)
                return null;
            this.leaving();
            const mine = this.nav + 1;
            const same = new URL(url).hash && at.split('#')[0] === url.split('#')[0];
            const got = await this.cdp('Page.navigate', { url });
            if (same && !got.loaderId) {
                for (let n = 0; this.url() !== url && n < 100; n += 1)
                    await (0, exports.wait)(10);
                this.leaving();
                await this.reload();
            }
            if (got.isDownload)
                return say(false, { error: '这个地址是下载文件，不是网页' });
            const text = (got.errorText ?? '').replace('net::', ''), moved = this.nav > mine;
            if (!text) {
                this.failed = null;
                this.loading = this.web.isLoadingMainFrame();
            }
            await Promise.race([this.settled(), ...(text && !moved ? [(0, exports.wait)(1000)] : [])]);
            if (job.over)
                return null;
            if (first)
                this.dropBlank();
            const why = text && !moved ? text : this.failed?.text;
            if (why === EMPTY_ERROR || (!why && this.status >= 400))
                return say(true, { httpStatus: this.status });
            if (why === 'ERR_ABORTED')
                return say(false, { error: '加载被停止（面板里点了停止？）' });
            return why ? say(false, { error: `没打开：${why}` }) : say(true);
        }
        finally {
            clearTimeout(late);
            if (this.opening === job)
                this.opening = null;
        }
    }
    async reload() {
        const was = this.nav;
        this.web.reloadIgnoringCache();
        for (let n = 0; this.nav === was && n < 100; n += 1)
            await (0, exports.wait)(10);
    }
    dropBlank() {
        const history = this.web.navigationHistory;
        if (history.length() > 1 && history.getEntryAtIndex(0)?.url === 'about:blank')
            history.removeEntryAtIndex(0);
    }
    async forget() {
        await this.browser.session.clearCache();
        return Promise.race([Promise.all(this.every().filter(f => this.known(f)).map(f => this.ask(f, 'forget'))).then(() => true), (0, exports.wait)(500).then(() => false)]);
    }
    async unstick() {
        if (await Promise.race([this.ask(this.frame(), 'size').then(() => true), (0, exports.wait)(2500).then(() => false)]))
            return;
        const pid = this.web.getOSProcessId();
        if ([...this.browser.tabs.values()].some(t => t !== this && t.web.getOSProcessId() === pid))
            return;
        const gone = new Promise(done => this.web.once('render-process-gone', done));
        this.web.forcefullyCrashRenderer();
        await Promise.race([gone, (0, exports.wait)(2000)]);
    }
    frame(path) {
        try {
            let at = this.web.mainFrame;
            for (const i of path ? path.split('.').slice(1) : [])
                at = at?.frames[Number(i)];
            return at && !at.isDestroyed() ? at : null;
        }
        catch {
            return null;
        }
    }
    settle(id, got) {
        const ask = this.asks.get(id);
        this.asks.delete(id);
        ask?.done(got);
    }
    known(frame) { try {
        return this.here.has(frame.frameToken);
    }
    catch {
        return false;
    } }
    async arrived(frame) {
        for (let n = 0; !this.known(frame); n += 1) {
            if (n === 15)
                return false;
            await (0, exports.wait)(20);
        }
        return true;
    }
    async ask(frame, how, what, again = true) {
        if (!frame)
            return { ok: false, error: this.failed?.text ?? '页面没了' };
        if (!await this.arrived(frame))
            return { ok: false, error: '__lx 未注入' };
        const id = (0, node_crypto_1.randomBytes)(12).toString('hex');
        let node;
        const text = await new Promise(done => {
            try {
                node = frame.frameTreeNodeId;
                this.asks.set(id, { frame, node, done });
                frame.send('lx-ask', id, how, what);
            }
            catch {
                this.asks.delete(id);
                done(GONE);
                return;
            }
            this.poll ??= setInterval(() => this.sweep(), 200);
        });
        if (text !== GONE)
            return JSON.parse(text);
        const now = this.frame();
        if (again && READS.has(what?.method ?? how) && now?.frameTreeNodeId === node)
            return this.ask(now, how, what, false);
        return { ok: false, error: this.failed?.text ?? '页面正好换了，没问到' };
    }
    sweep() {
        for (const [id, { frame }] of [...this.asks])
            if (frame.isDestroyed() || frame.detached)
                this.settle(id, GONE);
        if (!this.asks.size) {
            clearInterval(this.poll);
            this.poll = null;
        }
    }
    async lx(method, args, path) {
        const frame = this.frame(path);
        if (!frame)
            return { ok: false, error: `frame 不存在 ${path}` };
        const got = await this.ask(frame, 'lx', { method, args });
        if (got && typeof got === 'object') {
            got.qtUrl = path ? this.url(this.frame(path) ?? frame) : this.url();
            if (got.nextSeq)
                this.browser.seed = Math.max(this.browser.seed, Number(got.nextSeq) || 0);
        }
        return got;
    }
    async painted(ms = 3000) {
        if (this.drawn)
            return;
        const nav = this.nav;
        if (await Promise.race([this.ask(this.frame(), 'drawn').then(got => got.ok), (0, exports.wait)(ms)]) && nav === this.nav)
            this.drawn = true;
    }
    note(level, text) {
        this.sink.push({ level, text: String(text).slice(0, TEXT_CAP), t: Date.now() / 1000, nav: this.nav });
        if (this.sink.length > CONSOLE_CAP)
            this.sink.shift();
    }
    async dialog(kind, message, value = '') {
        if (kind === 'alert')
            this.note('warn', `alert: ${message}`);
        this.boxes = this.boxes.filter(at => Date.now() - at < BOXES_MS);
        this.boxes.push(Date.now());
        const [ok, text] = (this.boxes.length <= BOXES && await this.browser.ask({ kind, url: this.url(), text: message, value }, this)) || [false, ''];
        if (kind !== 'alert')
            this.note(ok ? 'info' : 'warn', `${kind}（${ok ? (kind === 'confirm' ? '用户同意了' : '用户填了') : '已取消'}）: ${message}`);
        return [ok, text];
    }
    async choose({ mode, backendNodeId }, session) {
        const many = mode === 'selectMultiple';
        let files = this.upload?.files;
        if (files)
            this.upload.taken = true;
        else
            files = await this.browser.ask({ kind: 'files', url: this.url(), many }, this) ?? [];
        if (this.web.isDestroyed())
            return;
        try {
            if (files.length) {
                await this.cdp('DOM.setFileInputFiles', { files: many ? files : files.slice(0, 1), backendNodeId }, session);
                return;
            }
            const { object } = await this.cdp('DOM.resolveNode', { backendNodeId }, session);
            await this.cdp('Runtime.callFunctionOn', { objectId: object.objectId, functionDeclaration: UNCHOOSE }, session);
        }
        catch (e) {
            this.note('warn', `文件没交给网页: ${e.message}`);
        }
    }
    async fetchIcon(urls) {
        const nav = this.nav;
        for (const url of urls.filter(u => u.length < ICON_MAX * 2 && /^(https?:|data:image\/)/i.test(u) && !/^data:image\/svg|\.svg([?#]|$)/i.test(u)).slice(0, 4)) {
            const icon = await this.fetchSmall(url).catch(() => null);
            if (nav !== this.nav || this.web.isDestroyed())
                return;
            if (!icon)
                continue;
            this.icon = icon.toString('base64');
            this.browser.tell({ icon: [this.id, this.icon] });
            return;
        }
    }
    async fetchSmall(url) {
        if (/^data:/i.test(url)) {
            const at = url.indexOf(','), icon = /;base64$/i.test(url.slice(0, at)) ? Buffer.from(url.slice(at + 1), 'base64') : null;
            return icon?.length && icon.length <= ICON_MAX ? icon : null;
        }
        const got = await this.browser.session.fetch(url, { credentials: 'omit', signal: AbortSignal.timeout(10000) }), parts = [];
        let size = 0;
        for await (const part of (got.ok ? got.body : [])) {
            size += part.length;
            if (size > ICON_MAX)
                return null;
            parts.push(part);
        }
        return size ? Buffer.concat(parts) : null;
    }
    dock(on) {
        if (on === !!this.tools || (on && this.web.isDestroyed()))
            return;
        if (!on) {
            const { tools } = this;
            this.tools = null;
            if (!this.web.isDestroyed())
                this.web.closeDevTools();
            if (!this.browser.win.isDestroyed())
                this.browser.win.contentView.removeChildView(tools);
            if (!tools.webContents.isDestroyed())
                tools.webContents.close();
            return;
        }
        this.unpop();
        const tools = this.tools = new electron_1.WebContentsView({ webPreferences: { ...(0, browser_rules_1.toolPrefs)(), focusOnNavigation: false } }), web = tools.webContents;
        web.on('focus', () => this.browser.focused?.(this, true));
        web.on('before-input-event', (event, key) => { this.browser.focused?.(this, true); this.browser.shortcut(this, web, event, key); });
        (0, browser_rules_1.guardTools)(web);
        tools.setVisible(false);
        this.browser.win.contentView.addChildView(tools);
        this.web.setDevToolsWebContents(web);
        this.web.openDevTools({ mode: 'detach', activate: false });
        this.browser.lay(this);
    }
    popTools() {
        this.dock(false);
        if (this.browser.quiet) {
            this.browser.did.push('poptools');
            return;
        }
        if (this.popped) {
            this.popped.focus();
            return;
        }
        const win = this.popped = new electron_1.BrowserWindow({ width: 900, height: 700, title: '开发者工具', autoHideMenuBar: true, webPreferences: (0, browser_rules_1.toolPrefs)() });
        win.on('closed', () => { if (this.popped === win)
            this.unpop(); });
        (0, browser_rules_1.guardTools)(win.webContents);
        this.web.setDevToolsWebContents(win.webContents);
        this.web.openDevTools({ mode: 'detach' });
    }
    unpop() {
        const win = this.popped;
        if (!win)
            return;
        this.popped = null;
        if (!this.web.isDestroyed())
            this.web.closeDevTools();
        if (!win.isDestroyed())
            win.destroy();
    }
    focused() { return [this.web, this.tools?.webContents].some(web => web && !web.isDestroyed() && web.isFocused()); }
    wake(on) {
        this.up = on;
        if (this.web.isDestroyed())
            return;
        this.web.setBackgroundThrottling(!on);
        this.browser.lay(this);
    }
    async hold(on) {
        if (this.held === on || this.web.isDestroyed())
            return;
        this.held = on;
        await Promise.all(['', ...this.subs].map(session => this.pretend(on, session)));
    }
    pretend(enabled, session) { return this.cdp('Emulation.setFocusEmulationEnabled', { enabled }, session).catch(() => { }); }
    takeActive() {
        const ok = Date.now() - this.activeAt < ACTIVE_MS;
        this.activeAt = 0;
        return ok;
    }
    close() {
        this.unpop();
        clearInterval(this.poll);
        for (const id of [...this.asks.keys()])
            this.settle(id, GONE);
        if (!this.web.isDestroyed())
            this.web.close();
    }
}
exports.Tab = Tab;
