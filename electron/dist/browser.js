"use strict";
var __createBinding = (this && this.__createBinding) || (Object.create ? (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    var desc = Object.getOwnPropertyDescriptor(m, k);
    if (!desc || ("get" in desc ? !m.__esModule : desc.writable || desc.configurable)) {
      desc = { enumerable: true, get: function() { return m[k]; } };
    }
    Object.defineProperty(o, k2, desc);
}) : (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    o[k2] = m[k];
}));
var __setModuleDefault = (this && this.__setModuleDefault) || (Object.create ? (function(o, v) {
    Object.defineProperty(o, "default", { enumerable: true, value: v });
}) : function(o, v) {
    o["default"] = v;
});
var __importStar = (this && this.__importStar) || (function () {
    var ownKeys = function(o) {
        ownKeys = Object.getOwnPropertyNames || function (o) {
            var ar = [];
            for (var k in o) if (Object.prototype.hasOwnProperty.call(o, k)) ar[ar.length] = k;
            return ar;
        };
        return ownKeys(o);
    };
    return function (mod) {
        if (mod && mod.__esModule) return mod;
        var result = {};
        if (mod != null) for (var k = ownKeys(mod), i = 0; i < k.length; i++) if (k[i] !== "default") __createBinding(result, mod, k[i]);
        __setModuleDefault(result, mod);
        return result;
    };
})();
Object.defineProperty(exports, "__esModule", { value: true });
exports.Browser = exports.Job = exports.MAX_TABS = void 0;
const electron_1 = require("electron");
const node_crypto_1 = require("node:crypto");
const promises_1 = require("node:fs/promises");
const node_path_1 = require("node:path");
const browser_tab_1 = require("./browser_tab");
const browser_halo_1 = require("./browser_halo");
const input = __importStar(require("./browser_input"));
const shot = __importStar(require("./browser_shot"));
const browser_rules_1 = require("./browser_rules");
const PARTITION = 'persist:browse';
exports.MAX_TABS = 10;
const MODEL_MS = 1500;
const GO_S = 3600;
const UNSHOW_MS = 150;
const HANDS = new Set(['mouse', 'key', 'drag']), LX_HANDS = new Set(['click', 'type', 'act']);
const UNDO = new Set([...HANDS, 'grab_full']);
const SIZE = { width: 760, height: 800 };
class Job {
    constructor(secs) {
        this.secs = secs;
        this.over = false;
        this.ended = new Promise(done => { this.finish = done; });
        this.stops = [];
    }
    onStop(stop) { this.stops.push(stop); }
    end(got) {
        if (this.over)
            return;
        this.over = true;
        for (const stop of this.stops)
            stop();
        this.finish(got);
    }
}
exports.Job = Job;
class Browser {
    constructor({ win, tell, focused, still = () => { }, downloads = electron_1.app.getPath('downloads'), muted = false, quiet = false, apart = false, partition = PARTITION }) {
        Object.assign(this, { win, tell, focused, still, downloads, muted, quiet, apart });
        this.board = '';
        this.halo = new browser_halo_1.Halo(win);
        this.session = electron_1.session.fromPartition(partition, { cache: false });
        this.prefs = { ...(0, browser_rules_1.prefs)(this.session), ...(apart ? { additionalArguments: ['--lx-apart'] } : {}) };
        if (!this.session.getPreloadScripts().length) {
            this.session.registerPreloadScript({ type: 'frame', id: 'lx-tree', filePath: (0, node_path_1.join)(__dirname, 'tree.js') });
            this.session.registerPreloadScript({ type: 'frame', id: 'lx-tree-calls', filePath: (0, node_path_1.join)(__dirname, 'browser_preload.js') });
            (0, browser_rules_1.guardSession)(this.session, { tabOf: web => this.tabOf(web), download: (tab, item) => this.download(tab, item) });
        }
        this.fresh();
        this.last = 0;
        this.seed = 0;
        this.asked = 0;
        this.asking = new Map();
        this.leftovers = new Set();
        this.stills = 0;
        this.did = [];
    }
    fresh() {
        this.tabs = new Map();
        this.current = null;
        this.place = null;
        this.awake = null;
        this.dozy = null;
        this.jobs = new Map();
        this.trusted = new Set();
        this.modelAt = 0;
    }
    get tab() { return this.tabs.get(this.current); }
    tabOf(web) { return [...this.tabs.values()].find(t => t.web === web); }
    hear(words) {
        if ('op' in words)
            this.run(words);
        else if ('cancel' in words)
            this.jobs.get(words.cancel)?.end(null);
        else if ('answer' in words)
            this.answered(words.answer, words.value);
        else if ('place' in words)
            this.put(words.place);
        else if ('drive' in words)
            this.drive(words).catch(e => console.error('面板上点的没做成：', e));
        else if ('halo' in words)
            this.beam(words.halo);
        else if ('trust' in words)
            this.trusted.add(words.trust);
        else if ('select' in words) {
            if (this.tabs.has(words.select))
                this.current = words.select;
        }
        else if ('shutTab' in words) {
            const tab = this.tabs.get(words.shutTab);
            if (tab)
                this.gone(tab);
        }
        else if ('shut' in words)
            this.shut();
        if ('n' in words) {
            this.heard = words.n;
            this.changed();
        }
    }
    async run({ id, op, args = {}, secs = 30 }) {
        const job = new Job(secs);
        this.jobs.set(id, job);
        const work = (async () => {
            if (this.leftovers.size) {
                await Promise.race([Promise.allSettled([...this.leftovers]), (0, browser_tab_1.wait)(2000)]);
                this.leftovers.clear();
            }
            if (!this.tabs.size && !NO_TAB.has(op))
                this.add();
            await this.tab?.ready;
            if (!OWN.has(op))
                job.tab = this.tab;
            if (job.tab && this.lit())
                await job.tab.hold(true);
            if (HANDS.has(op) || (op === 'lx' && LX_HANDS.has(args.method)))
                this.modelAt = Date.now();
            return job.over ? null : OPS[op].call(this, args, job);
        })().catch(e => ({ ok: false, error: `浏览器出错：${e.message}` }));
        const got = await Promise.race([work, job.ended]);
        if (job.over && UNDO.has(op)) {
            this.leftovers.add(work);
            work.finally(() => this.leftovers.delete(work));
        }
        job.over = true;
        if (this.jobs.get(id) === job)
            this.jobs.delete(id);
        if (got === null)
            return;
        this.push();
        this.tell({ id, got });
    }
    ask(what, tab) {
        const id = ++this.asked;
        return new Promise(done => { this.asking.set(id, { done, tab, kind: what.kind }); this.tell({ ask: id, tab: tab?.id ?? null, ...what }); });
    }
    answered(id, value) {
        this.asking.get(id)?.done(value);
        this.asking.delete(id);
    }
    unask(tab, gone = false) {
        for (const [id, ask] of [...this.asking]) {
            if (ask.tab !== tab || (ask.kind === 'download' && !gone))
                continue;
            this.answered(id, null);
            this.tell({ unask: id });
        }
    }
    beam({ tab: id, cursor, ...rest }) {
        const tab = this.tabs.get(id), zoom = tab && !tab.web.isDestroyed() ? (tab.phone && tab.lastScale) || tab.web.getZoomFactor() : 1;
        if (rest.on)
            this.beamed = id;
        this.halo.set({ ...rest, cursor: cursor && { ...cursor, x: cursor.x * zoom, y: cursor.y * zoom } });
        this.changed();
    }
    async drive({ drive: what, tab: id, url, x, y, size }) {
        const tab = this.tabs.get(id) ?? (what === 'go' ? this.tab ?? this.add() : null);
        if (!tab)
            return;
        await tab.ready;
        const { web } = tab, history = web.navigationHistory;
        if (['go', 'back', 'forward', 'reload'].includes(what)) {
            this.unask(tab);
            tab.leaving();
        }
        if (what === 'go') {
            this.modelAt = tab.activeAt = 0;
            if ((0, browser_rules_1.topOk)(url))
                await tab.open(url, new Job(GO_S));
        }
        else if (what === 'back') {
            if (history.canGoBack())
                history.goBack();
        }
        else if (what === 'forward') {
            if (history.canGoForward())
                history.goForward();
        }
        else if (what === 'phone') {
            await tab.setPhone(size ?? null);
            if (tab.failed && (0, browser_rules_1.topOk)(tab.going))
                return tab.open(tab.going, new Job(GO_S));
            if (tab.url() === 'about:blank')
                return;
            await tab.forget();
            web.reloadIgnoringCache();
        }
        else if (what === 'reload') {
            if (tab.failed && (0, browser_rules_1.topOk)(tab.going))
                return tab.open(tab.going, new Job(GO_S));
            await tab.forget();
            tab.leaving();
            web.reloadIgnoringCache();
        }
        else if (what === 'stop')
            web.stop();
        else if (what === 'tools')
            tab.dock(true);
        else if (what === 'untools')
            tab.dock(false);
        else if (what === 'poptools')
            tab.popTools();
        else if (what === 'inspect') {
            tab.dock(true);
            web.inspectElement(x, y);
        }
        else if (['undo', 'redo', 'cut', 'copy', 'paste', 'selectAll'].includes(what)) {
            if (this.quiet && ['cut', 'copy', 'paste'].includes(what)) {
                this.did.push(what);
                return;
            }
            if (what === 'cut' || what === 'copy')
                await tab.ask(web.focusedFrame ?? tab.frame(), 'copy');
            web[what]();
        }
    }
    add(given = {}, front = true) {
        const tab = new browser_tab_1.Tab(this, ++this.last, given);
        this.tabs.set(tab.id, tab);
        if (front || this.current === null)
            this.current = tab.id;
        tab.room = this.size ?? SIZE;
        tab.box.setBounds({ x: 0, y: 0, width: 0, height: 0 });
        tab.view.setBounds({ x: 0, y: 0, ...this.sized(tab) });
        this.win.contentView.addChildView(tab.box);
        tab.in = this.win;
        tab.box.setVisible(false);
        tab.web.setAudioMuted(this.muted);
        tab.web.on('focus', () => this.focused?.(tab, true));
        tab.web.on('before-input-event', (event, key) => { this.focused?.(tab, true); this.shortcut(tab, tab.web, event, key); });
        this.changed();
        return tab;
    }
    popup(from, { url, disposition }) {
        const wanted = from.takeActive() || Date.now() - this.modelAt < MODEL_MS;
        const full = this.tabs.size >= exports.MAX_TABS;
        if (!wanted || full || !(0, browser_rules_1.topOk)(url || 'about:blank')) {
            from.note('warn', !wanted ? `已拦截页面自己弹出的新窗口: ${url}` : full ? `标签已开满 ${exports.MAX_TABS} 个，新窗口没打开: ${url}` : `已拦截非 http(s) 新窗口: ${url}`);
            this.tell({ event: ['popup', from.url(), url] });
            return { action: 'deny' };
        }
        return {
            action: 'allow', outlivesOpener: true, overrideBrowserWindowOptions: { webPreferences: { ...this.prefs } },
            createWindow: (({ webContents }) => this.add({ web: webContents, opener: from.id }, disposition !== 'background-tab').web),
        };
    }
    shortcut(tab, web, event, { type, key, alt, control, shift, meta }) {
        if (type === 'keyDown' && control && shift && !alt && !meta && key.toLowerCase() === 'm' && web.isFocused()) {
            event.preventDefault();
            this.tell({ press: [tab.id, 'phone'] });
            return;
        }
        if (type !== 'keyDown' || control || shift || meta || !web.isFocused())
            return;
        const what = alt ? { ArrowLeft: 'back', ArrowRight: 'forward' }[key] : { F5: 'reload', F12: 'tools' }[key];
        if (!what)
            return;
        event.preventDefault();
        if (what === 'tools')
            this.tell({ press: [tab.id, what] });
        else
            this.drive({ drive: what, tab: tab.id }).catch(() => { });
    }
    gone(tab) {
        if (this.tabs.get(tab.id) !== tab)
            return;
        this.tabs.delete(tab.id);
        if (!tab.in.isDestroyed())
            tab.in.contentView.removeChildView(tab.box);
        this.empty();
        if (this.current === tab.id)
            this.current = this.tabs.has(tab.opener) ? tab.opener : [...this.tabs.keys()].at(-1) ?? null;
        if (this.place?.tab === tab.id)
            this.put(null);
        if (this.awake === tab)
            this.awake = null;
        this.unask(tab, true);
        tab.dock(false);
        for (const job of this.jobs.values())
            if (job.tab === tab)
                job.end({ ok: false, error: this.tabs.size ? '这个标签已关闭' : '浏览器已关闭' });
        if (!this.tabs.size)
            this.trusted.clear();
        tab.close();
        this.changed();
    }
    async shut(mine) {
        for (const tab of [...this.tabs.values()])
            this.gone(tab);
        for (const job of this.jobs.values())
            if (job !== mine)
                job.end({ ok: false, error: '浏览器已关闭' });
        for (const { done } of this.asking.values())
            done(null);
        this.asking.clear();
        this.halo.set({ on: false });
        await this.keep();
    }
    async keep() {
        this.session.clearAuthCache().catch(() => { });
        this.session.flushStorageData();
        await Promise.race([this.session.cookies.flushStore().catch(() => { }), (0, browser_tab_1.wait)(1500)]);
    }
    download(tab, item) {
        const name = item.getFilename(), url = item.getURL(), part = (0, node_path_1.join)(electron_1.app.getPath('temp'), `lingxi-${(0, node_crypto_1.randomBytes)(6).toString('hex')}.part`);
        const finished = new Promise(done => item.once('done', (_e, how) => done(how)));
        item.setSavePath(part);
        item.pause();
        this.ask({ kind: 'download', url, text: name, size: item.getTotalBytes(), folder: this.downloads }, tab).then(async (answer) => {
            const to = answer;
            const drop = () => (0, promises_1.rm)(part, { force: true, maxRetries: 5, retryDelay: 100 }).catch(() => { });
            if (!to) {
                item.cancel();
                tab?.note('warn', `下载已拦下: ${name}`);
                await finished;
                for (const ms of [0, 300, 1500]) {
                    await (0, browser_tab_1.wait)(ms);
                    await drop();
                }
                return;
            }
            item.resume();
            const ok = await finished === 'completed' && await (0, promises_1.rename)(part, to).catch(() => (0, promises_1.copyFile)(part, to)).then(() => true, () => false);
            if (ok)
                await (0, promises_1.writeFile)(`${to}:Zone.Identifier`, '[ZoneTransfer]\r\nZoneId=3\r\n').catch(() => { });
            await drop();
            this.tell({ saved: [to, ok] });
        });
    }
    put(place) {
        const was = this.tabs.get(this.place?.tab), tab = this.tabs.get(place?.tab), under = !!this.place?.under;
        const had = was && (was !== tab || place.under) && was.focused();
        this.place = tab ? place : null;
        if (tab) {
            const [width, height] = (place.room ?? place.page.slice(2));
            tab.room = this.size = { width, height };
        }
        if (was && was !== tab)
            this.lay(was);
        if (tab)
            this.lay(tab);
        if (had)
            this.focused?.(was, false);
        if (tab && place.under)
            this.freeze(tab);
        else
            this.thaw(was !== tab || !under);
        this.changed();
    }
    async freeze(tab) {
        const n = ++this.stills, shoot = async (web) => {
            const image = web && !web.isDestroyed() ? await Promise.race([web.capturePage().catch(() => null), (0, browser_tab_1.wait)(1000)]) : null;
            return image && !image.isEmpty() ? `data:image/jpeg;base64,${image.toJPEG(85).toString('base64')}` : '';
        };
        const got = await Promise.all([shoot(tab.web), shoot(tab.tools?.webContents)]);
        if (n !== this.stills || !this.place?.under)
            return;
        this.frozen = true;
        this.still(...got, tab.view.getBounds().width);
    }
    thaw(now) {
        const n = ++this.stills;
        if (this.frozen)
            setTimeout(() => { if (n === this.stills) {
                this.frozen = false;
                this.still('', '', 0);
            } }, now ? 0 : 200);
    }
    sized(tab, { width, height } = tab.room) { return { width: Math.min(width, tab.phone?.width ?? Infinity), height: Math.min(height, tab.phone?.height ?? Infinity) }; }
    suit(tab) {
        tab.view.setBounds({ ...tab.view.getBounds(), ...this.sized(tab) });
        if (tab.in === this.spare)
            this.spare.setContentSize(...Object.values(this.sized(tab)));
    }
    lay(tab) {
        if (this.win.isDestroyed())
            return;
        const away = tab.up && !this.seen(tab), to = away ? this.outside() : this.win, spot = this.place?.tab === tab.id ? this.place : null, open = !!spot && !spot.under;
        if (tab.in !== to) {
            tab.in?.contentView.removeChildView(tab.box);
            to.contentView.addChildView(tab.box);
            tab.in = to;
            tab.drawn = false;
        }
        const rect = ([x, y, width, height]) => ({ x, y, width, height }), { width, height } = this.sized(tab, spot ? { width: spot.page[2], height: spot.page[3] } : tab.view.getBounds());
        if (away) {
            tab.view.setBounds({ x: 0, y: 0, width, height });
            tab.box.setBounds({ x: 0, y: 0, width, height });
            this.spare.setContentSize(width, height);
        }
        else if (spot) {
            tab.view.setBounds({ ...rect(spot.page), width, height });
            tab.box.setBounds(rect(spot.box));
        }
        tab.refit();
        tab.box.setVisible(away || open);
        if (tab.tools) {
            if (spot?.tools)
                tab.tools.setBounds(rect(spot.tools));
            tab.tools.setVisible(open && !!spot.tools);
        }
        this.empty();
    }
    empty() { if (this.spare && !this.spare.isDestroyed() && ![...this.tabs.values()].some(t => t.in === this.spare))
        this.spare.hide(); }
    outside() {
        if (!this.spare || this.spare.isDestroyed())
            this.spare = new electron_1.BaseWindow({ width: 100, height: 100, show: false, frame: false, skipTaskbar: true, focusable: false, type: 'toolbar' });
        const { x, y } = electron_1.screen.getDisplayMatching(this.win.getBounds()).bounds;
        this.spare.setPosition(x, y - 20000);
        if (!this.spare.isVisible())
            this.spare.showInactive();
        return this.spare;
    }
    seen(tab) { return !!tab && this.place?.tab === tab.id && !this.place.under && this.win.isVisible() && !this.win.isMinimized(); }
    hasFocus() { return [...this.tabs.values()].some(t => t.focused()); }
    changed() { this.dirty ??= setImmediate(() => this.push()); }
    push() {
        clearImmediate(this.dirty);
        this.dirty = null;
        for (const tab of this.tabs.values()) {
            if (tab.held && !this.seen(tab) && tab !== this.awake && tab !== this.dozy)
                tab.hold(false);
            if (tab.up && (tab.in === this.spare) === this.seen(tab))
                this.lay(tab);
        }
        const tabs = [...this.tabs.values()].filter(t => !t.web.isDestroyed()).map(t => ({
            id: t.id, url: t.url(), title: t.web.getTitle(), loading: t.loading, opener: t.opener, nav: t.nav,
            failed: t.failed && ![-3, -379].includes(t.failed.code) ? t.failed.text : '',
            crashed: !!t.failed?.crashed, going: t.going, cert: t.cert, back: t.web.navigationHistory.canGoBack(), forward: t.web.navigationHistory.canGoForward(), phone: !!t.phone,
        }));
        this.halo.follow(this.place?.tab === this.beamed && this.seen(this.tabs.get(this.beamed)) ? this.place.glow : null);
        const now = { tabs, current: this.current, seen: this.seen(this.tab) || (!!this.awake && this.awake === this.tab) }, said = JSON.stringify(now) + this.heard;
        if (said === this.said)
            return;
        this.said = said;
        this.tell({ now, n: this.heard });
    }
}
exports.Browser = Browser;
const NO_TAB = new Set(['close', 'settle', 'tab_new', 'clear', 'tabs', 'tab_close']);
const OWN = new Set(['close', 'tab_close', 'clear']);
const unseen = (what) => ({ ok: false, error: `浏览器面板没显示，${what}` });
const list = (browser) => ({ ok: true, tabs: [...browser.tabs.values()].map(t => ({ id: t.id, url: t.url(), title: t.web.getTitle(), loading: t.loading, opener: t.opener })), current: browser.current });
const OPS = {
    async open({ url, phone }, job) {
        if (!(0, browser_rules_1.topOk)(url))
            return { ok: false, error: '只能打开 http / https 的网址' };
        if (phone !== undefined && !!phone !== !!this.tab.phone)
            await this.tab.setPhone(phone);
        this.modelAt = this.tab.activeAt = 0;
        return this.tab.open(url, job);
    },
    js({ code }) { return this.tab.ask(this.tab.frame(), 'js', { code }); },
    async lx({ method, args, frame }) {
        const given = ['snapshot', 'find', 'describeAt'].includes(method) ? { ...args, __seed: this.seed } : args ?? {}, tab = this.tab;
        const got = await tab.lx(method, given, frame);
        if (method === 'watchPrepare' && this.lit())
            await Promise.race([tab.ask(tab.frame(frame), 'drawn'), (0, browser_tab_1.wait)(1000)]);
        return got;
    },
    async frames() {
        const found = [], walk = (frame, path) => frame.frames.forEach((child, i) => { found.push([`${path}.${i}`, child]); walk(child, `${path}.${i}`); });
        const top = this.tab.frame();
        if (top)
            walk(top, 'f');
        const frames = await Promise.all(found.map(async ([path, frame]) => {
            const url = this.tab.url(frame), got = await Promise.race([this.tab.ask(frame, 'size'), (0, browser_tab_1.wait)(1000)]);
            return { path, url, w: got?.ok ? got.w : -1, h: got?.ok ? got.h : -1 };
        }));
        return { ok: true, frames };
    },
    qturl({ frame }) {
        const at = this.tab.frame(frame);
        if (frame && !at)
            return { ok: false, error: `frame 不存在 ${frame}` };
        return { ok: true, url: this.tab.url(frame ? at : undefined), loading: this.tab.loading, tab: this.tab.id, nav: this.tab.nav };
    },
    async console({ clear }) {
        const { sink, nav } = this.tab, entries = [...sink];
        if (clear)
            sink.length = 0;
        const got = await this.tab.lx('console', { clear: !!clear }), seen = new Set(entries.map(e => `${e.level}|${e.text}|${e.nav}`));
        for (const e of got?.entries ?? [])
            if (!seen.has(`${e.level}|${e.text}|${nav}`)) {
                seen.add(`${e.level}|${e.text}|${nav}`);
                entries.push({ ...e, nav });
            }
        return { ok: true, entries: entries.sort((a, b) => (a.t || 0) - (b.t || 0)), nav, url: this.tab.url(), tab: this.tab.id };
    },
    upload_prepare({ files }) { this.tab.upload = { files: files ?? [], taken: false }; return { ok: true }; },
    upload_done({ peek }) {
        const taken = !!this.tab.upload?.taken;
        if (!peek)
            this.tab.upload = null;
        return { ok: true, taken };
    },
    history({ action }) {
        const back = action === 'back', { navigationHistory: h } = this.tab.web;
        if (!(back ? h.canGoBack() : h.canGoForward()))
            return { ok: false, error: back ? '没有可后退的页面' : '没有可前进的页面' };
        this.tab.leaving();
        if (back)
            h.goBack();
        else
            h.goForward();
        return { ok: true };
    },
    grab(args) { return this.lit() ? shot.grab(this.tab, args) : unseen('截不到页面'); },
    grab_full(args, job) { return this.lit() ? shot.grabFull(this.tab, args, job) : unseen('截不到页面'); },
    mouse(args) { return this.lit() ? input.click(this.tab, args) : unseen('收不到鼠标事件'); },
    key(args, job) { return this.lit() ? input.press(this.tab, args, job) : unseen('收不到键盘 / 鼠标事件'); },
    drag(args, job) { return this.lit() ? input.drag(this.tab, args, job) : unseen('收不到键盘 / 鼠标事件'); },
    wheel(args) { return this.lit() ? input.wheel(this.tab, args) : unseen('收不到键盘 / 鼠标事件'); },
    cursor() { return { ok: true }; },
    async show() {
        if (this.seen(this.tab))
            return { ok: true, borrowed: false };
        const tab = this.awake = this.tab;
        clearTimeout(this.dozing);
        tab.wake(true);
        await tab.painted();
        return { ok: true, borrowed: true };
    },
    unshow() {
        const tab = this.dozy = this.awake;
        this.awake = null;
        if (tab)
            this.dozing = setTimeout(() => { this.dozy = null; if (this.awake !== tab)
                tab.wake(false); this.changed(); }, UNSHOW_MS);
        return { ok: true };
    },
    tabs() { return list(this); },
    tab_select({ id }) {
        if (!this.tabs.has(id))
            return { ok: false, error: `没有标签 #${id}` };
        this.current = id;
        return list(this);
    },
    tab_close({ id }) {
        const tab = this.tabs.get(id), last = this.tabs.size <= 1;
        if (!tab)
            return { ok: false, error: `没有标签 #${id}` };
        this.gone(tab);
        return last ? this.keep().then(() => ({ ok: true, last })) : { ok: true, last };
    },
    tab_new() { return this.tabs.size >= exports.MAX_TABS ? { ok: false, error: `标签已开满 ${exports.MAX_TABS} 个` } : { ok: true, id: this.add().id }; },
    settle({ ms = 800 }) { return (0, browser_tab_1.wait)(ms).then(() => ({ ok: true })); },
    zoom({ factor }) {
        const zoom = this.tab.web.getZoomFactor() || 1;
        if (factor)
            this.tab.web.setZoomFactor(Math.max(0.25, Math.min(5, Number(factor))));
        return { ok: true, zoom };
    },
    close(_args, job) { return this.shut(job).then(() => ({ ok: true })); },
    async clear() {
        await this.session.clearStorageData();
        await Promise.all([this.session.clearCache(), this.session.clearAuthCache(), this.session.clearCodeCaches({})]);
        await this.keep();
        return { ok: true };
    },
};
Browser.prototype.lit = function lit() { return this.seen(this.tab) || (!!this.awake && this.awake === this.tab); };
