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
const electron_1 = require("electron");
const node_fs_1 = require("node:fs");
const node_crypto_1 = require("node:crypto");
const node_path_1 = require("node:path");
const page_1 = require("./page");
const backend_1 = require("./backend");
const browser_1 = require("./browser");
const outside_1 = require("./outside");
const paper = __importStar(require("./print"));
const film = __importStar(require("./frames"));
const place = __importStar(require("./place"));
const where_1 = require("./where");
const opts = (0, where_1.where)(), { root } = opts;
const t0 = process.getCreationTime();
if (opts.quiet)
    process.on('uncaughtException', e => { console.error(e); electron_1.app.exit(70); });
if (electron_1.app.isPackaged && process.argv.some(a => /^--?remote-debugging/i.test(a)))
    electron_1.app.exit(64);
if (opts.userData)
    electron_1.app.setPath('userData', opts.userData);
electron_1.app.enableSandbox();
electron_1.app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');
electron_1.app.setAppUserModelId('lingxi.ai.desktop.shell');
electron_1.protocol.registerSchemesAsPrivileged([{ scheme: page_1.SCHEME, privileges: { standard: true, secure: true } }]);
if (!electron_1.app.requestSingleInstanceLock())
    electron_1.app.exit(0);
const ANSWER_MS = opts.answerMs ?? 4000;
const PLACE = (0, node_path_1.join)(electron_1.app.getPath('userData'), 'window.json'), LOOK = (0, node_path_1.join)(electron_1.app.getPath('userData'), 'look.json');
const MIN = { width: 600, height: 400 };
let win, backend, page = '', html = '';
let site;
let look = place.loadLook(LOOK);
let leaving = false;
let then = null;
let over = false;
let refused = false;
let waiting = null, wish = '';
let closing = null;
let box = null;
let out;
let offered = [];
const marks = {};
const mark = (name) => { marks[name] ??= Math.round(Date.now() - t0); };
const address = () => `${page_1.SCHEME}://app/?n=${page}`;
function show(newPage, content, buttons = []) {
    page = newPage;
    offered = buttons;
    html = content;
    if (win && !win.isDestroyed())
        win.loadURL(address()).catch(() => { });
}
const freshId = () => (0, node_crypto_1.randomBytes)(8).toString('hex');
const say = (text, ms = 2500) => {
    if (win.isDestroyed())
        return;
    const left = site?.place?.box[0] ?? win.getContentBounds().width;
    win.webContents.send('toast', text, ms, left > 500 ? { left: left / 2, bottom: 150, width: left - 24 } : { top: 10 });
};
const explain = (title, text, buttons) => show(freshId(), (0, page_1.plainPage)(title, text, buttons), buttons.map(([name]) => name));
const BUTTON = 46;
const HEARD = {
    load: (id) => show(id, (0, page_1.pageHtml)(root, look)),
    paint: (color, { ink }) => {
        win.setBackgroundColor(color);
        win.setTitleBarOverlay({ color: '#00000000', symbolColor: ink, height: BUTTON });
        if (color !== look.back || ink !== look.ink)
            place.saveLook(LOOK, look = { back: color, ink });
    },
    toast: (text, { ms }) => say(text, ms),
    blocked: (name) => say(`原型里还没有「${name}」，按取消处理`, 3500),
    clip: (text) => { if (opts.quiet)
        marks.clip = text;
    else
        electron_1.clipboard.writeText(text); },
    front: () => reveal(),
    emerge: () => { marks.emerge = (marks.emerge ?? 0) + 1; if (win.isMinimized())
        out.flash(win, true);
    else if (!opts.stay)
        reveal(); },
    notify: ([title, text]) => { if (!inFront()) {
        out.balloon(title, text, () => { reveal(); backend.tell({ noticed: true }); });
        out.flash(win, true);
    } },
    closes: how => out.closes(how),
    waiting: (on) => out.waits(on && !shows()),
    out: (verdict, { how, title, text, yes }) => {
        clearTimeout(closing);
        closing = null;
        if (how === 'close') {
            if (verdict === 'tuck')
                tuck();
            return;
        }
        clearTimeout(waiting);
        waiting = null;
        dropBox();
        if (verdict === 'outside')
            askOutside(how, title, text, yes);
        else if (verdict === 'go')
            go(how);
    },
    open: (target) => {
        if (opts.quiet)
            marks.open = target;
        else if (/^https?:\/\//i.test(target))
            electron_1.shell.openExternal(target);
        else if ((0, node_fs_1.existsSync)(target))
            electron_1.shell.openPath(target);
    },
    pick: (request) => pick(request),
    print: (request) => { const from = backend; paper.print(request).then(got => from.tell({ printed: request.id, ...got })); },
    frames: (request) => { const from = backend; film.frames(request).then(got => from.tell({ printed: request.id, ...got })); },
    unprint: (id) => { paper.stop(id); film.stop(id); },
    site: (words) => site.hear(words),
    lost: (why) => {
        explain('对话页面画不出来了', `${why}。等着你确认的操作都已经按「没同意」处理。`, [['reload', '重新加载'], ['quit', '退出']]);
        trouble('灵犀的对话页面画不出来了', '等着你确认的操作都已经按「没同意」处理。点这里看看。');
    },
    refused: (why, { came }) => { refused = true; if (came)
        leave();
    else
        explain('没能打开', why, [['restart', '再试一次'], ['quit', '退出']]); },
};
let pretend = false, stood = '';
const shows = () => win.isVisible() && !win.isMinimized();
const inFront = () => shows() && (opts.quiet ? pretend : win.isFocused());
function stand(anyway = false) {
    const now = [shows(), inFront()], said = JSON.stringify(now);
    if (now[1])
        out.flash(win, false);
    if (now[0])
        out.waits(false);
    if (said === stood && !anyway)
        return;
    stood = said;
    backend?.tell({ stand: now });
    site.changed();
}
function reveal() {
    if (win.isMinimized())
        win.restore();
    if (opts.quiet)
        win.showInactive();
    else
        win.show();
}
function trouble(title, text) {
    if (inFront())
        return;
    out.balloon(title, text, reveal);
    out.flash(win, true);
}
const bye = () => { over = true; electron_1.app.quit(); };
const begin = () => { leaving = false; out.open(); start(); };
function tuck() {
    keepPlace();
    win.hide();
}
function leave() {
    keepPlace();
    win.hide();
    out.close();
    site.shut();
    wrapUp(bye);
}
function restart() {
    site.shut();
    explain('正在重新启动', '等刚才的收拾完，马上就好。', []);
    wrapUp(begin);
}
function wrapUp(next) {
    then = next;
    if (leaving)
        return;
    leaving = true;
    clearTimeout(waiting);
    clearTimeout(closing);
    waiting = closing = null;
    dropBox();
    backend.tell({ quit: true });
    backend.end().then(() => site.keep()).then(() => then());
}
const go = (how) => (how === 'restart' ? restart() : leave());
function wantOut(how = 'quit') {
    if (leaving || refused || backend.gone || !backend.up)
        return go(how);
    if (box)
        return;
    wish = how;
    backend.tell({ out: how });
    waiting ??= setTimeout(() => { waiting = null; askOutside(how); }, ANSWER_MS);
}
function dropBox() {
    box?.abort();
    box = null;
}
async function askOutside(how, title = '灵犀没有反应，仍然退出？', text = '不知道还有没有任务在跑。退出会中断它们，等着你确认的操作一律不会执行。', yes = '仍然退出') {
    if (box || leaving)
        return;
    const mine = box = new AbortController();
    const sure = await out.ask({ title, text, yes, signal: mine.signal });
    if (box !== mine)
        return;
    box = null;
    if (sure && !leaving)
        go(how);
}
const picks = opts.picks ?? [], asked = marks.asked = [];
async function pick({ id, what, title, at, filters }) {
    const given = { title: title || undefined, defaultPath: at ? (0, node_path_1.normalize)(at) : undefined, filters: filters.length ? filters : undefined };
    const from = backend;
    let paths = [];
    try {
        if (opts.quiet) {
            asked.push({ what, ...given });
            paths = picks.shift() ?? [];
        }
        else if (what === 'save')
            paths = [(await electron_1.dialog.showSaveDialog(win, given)).filePath].filter(Boolean);
        else
            paths = (await electron_1.dialog.showOpenDialog(win, { ...given, properties: [what === 'folder' ? 'openDirectory' : 'openFile', ...(what === 'opens' ? ['multiSelections'] : [])] })).filePaths;
    }
    catch (e) {
        console.error(e);
    }
    from.tell({ picked: id, paths });
}
const TYPING_MS = 2000;
let siteKeyAt = 0, handing;
function siteFocus(tab, on) {
    if (on) {
        if (!tab.web.isFocused())
            return;
        siteKeyAt = Date.now();
        clearTimeout(handing);
        win.webContents.send('elsewhere');
        backend.tell({ site: { focus: true } });
        return;
    }
    clearTimeout(handing);
    handing = setTimeout(() => { if (win.isFocused() && !site.hasFocus())
        win.webContents.focus(); }, Math.max(0, siteKeyAt + TYPING_MS - Date.now()));
}
function heard(line) {
    backend.up = true;
    const tail = `,"n":"${page}"}`;
    if (line.subarray(0, 7).toString() === '{"ops":') {
        if (line.subarray(-tail.length).toString() === tail) {
            mark('ops');
            win.webContents.send('ops', line.toString('utf8', 7, line.length - tail.length));
        }
        return;
    }
    const words = JSON.parse(line);
    for (const [name, act] of Object.entries(HEARD))
        if (name in words)
            act(words[name], words);
}
function start() {
    mark('spawn');
    refused = false;
    site.heard = 0;
    out.tip();
    const env = { ...process.env };
    delete env.ELECTRON_RUN_AS_NODE;
    const { width, height } = win.getContentBounds();
    const id = freshId();
    backend = new backend_1.Backend({
        command: opts.backend, home: opts.home, logs: opts.logs ?? (0, node_path_1.join)(electron_1.app.getPath('userData'), 'logs'), env,
        args: ['--page', id, '--scale', String(electron_1.screen.getDisplayMatching(win.getBounds()).scaleFactor), '--size', String(width), String(height), ...(opts.quiet ? ['--quiet'] : [])],
    }, {
        line: heard,
        gone: why => {
            paper.stopAll();
            film.stopAll();
            site.shut();
            if (leaving || refused)
                return;
            if (waiting)
                return go(wish);
            explain('后台进程没了', `${why}。没做完的事都停了，等着你确认的操作一律没有执行。`, [['restart', '重新启动'], ['quit', '退出']]);
            out.waiting = false;
            out.tip('灵犀的后台停了（点击查看）');
            trouble('灵犀的后台停了', '没做完的事都停了，等着你确认的操作一律没有执行。点这里看看。');
        },
    });
    stand(true);
    show(id, (0, page_1.pageHtml)(root, look));
}
const DO = { restart, reload: () => backend.tell({ reload: true }), quit: () => wantOut() };
const ours = (event) => event.sender === win?.webContents && event.senderFrame === win.webContents.mainFrame;
electron_1.ipcMain.on('lx', (event, id, raw) => {
    if (!ours(event) || id !== page || typeof raw !== 'string')
        return;
    if (raw.startsWith('{"t":"ready"'))
        mark('ready');
    stand();
    backend.tell({ n: id, post: raw });
});
electron_1.ipcMain.on('drop', (event, id, paths) => { if (ours(event) && id === page)
    backend.tell({ drop: paths.map(String) }); });
const aside = () => (opts.quiet ? Math.min(...electron_1.screen.getAllDisplays().map(d => d.bounds.x)) - 8000 : 0);
let shift = 0, settling, wide = false;
let untouched;
function keepPlace() {
    clearTimeout(settling);
    const now = win.getNormalBounds(), { x, y, width, height } = place.same(now, untouched?.seen) ? untouched.put : now;
    if (!win.isMinimized())
        wide = win.isMaximized();
    place.save(PLACE, { x: x - shift, y, width, height, maximized: wide });
}
const placed = () => { clearTimeout(settling); settling = setTimeout(keepPlace, 1000); };
function open() {
    const ui = electron_1.session.fromPartition('lx-ui');
    (0, page_1.closeOff)(ui, () => html);
    const last = place.load(PLACE), main = electron_1.screen.getPrimaryDisplay().workArea;
    const areas = [main, ...electron_1.screen.getAllDisplays().map(d => d.workArea).filter(a => a.x !== main.x || a.y !== main.y)];
    const at = { width: 1200, height: 820, ...opts.window, ...place.fit(last, areas, MIN) };
    shift = aside();
    if (opts.quiet) {
        marks.place = { ...at, maximized: !!last?.maximized };
        at.x = (at.x ?? 0) + shift;
        at.y ??= 0;
    }
    win = new electron_1.BrowserWindow({
        ...at, minWidth: MIN.width, minHeight: MIN.height, skipTaskbar: !!opts.quiet, show: false, title: '灵犀', icon: (0, node_path_1.join)(root, 'icon.ico'),
        titleBarStyle: 'hidden', titleBarOverlay: { color: '#00000000', symbolColor: look.ink, height: BUTTON }, backgroundColor: look.back,
        webPreferences: {
            preload: (0, node_path_1.join)(__dirname, 'preload.js'), session: ui, sandbox: true, contextIsolation: true, nodeIntegration: false,
            webviewTag: false, navigateOnDragDrop: false, spellcheck: false, devTools: !!opts.devTools,
        },
    });
    mark('window');
    win.removeMenu();
    if (at.x !== undefined) {
        win.setBounds(at);
        untouched = { put: at, seen: win.getNormalBounds() };
    }
    site = new browser_1.Browser({
        win, muted: !!opts.quiet, quiet: !!opts.quiet, tell: words => backend.tell({ site: words }), focused: siteFocus,
        downloads: opts.quiet ? electron_1.app.getPath('userData') : electron_1.app.getPath('downloads'),
        still: (...images) => { if (!win.isDestroyed())
            win.webContents.send('ops', JSON.stringify([['siteStill', ...images]])); },
    });
    win.once('ready-to-show', () => { mark('shown'); if (leaving)
        return; if (last?.maximized && !opts.quiet)
        win.maximize(); reveal(); });
    const size = () => { const { width, height } = win.getContentBounds(); if (!win.isMinimized())
        backend.tell({ size: [width, height] }); };
    win.on('resize', size);
    for (const name of ['resize', 'move', 'maximize', 'unmaximize'])
        win.on(name, placed);
    win.on('maximize', () => { wide = true; });
    win.on('unmaximize', () => { if (!win.isMinimized())
        wide = false; });
    for (const name of ['show', 'hide', 'minimize', 'restore', 'maximize', 'unmaximize', 'focus', 'blur'])
        win.on(name, () => stand());
    const web = win.webContents;
    web.on('focus', () => backend?.tell({ site: { focus: false } }));
    const stay = (event) => {
        event.preventDefault();
        const name = event.url.match(/^lx:\/\/app\/do\/(\w+)$/)?.[1];
        if (offered.includes(name))
            DO[name]();
    };
    web.on('will-navigate', stay);
    web.on('will-frame-navigate', e => { if (!e.isMainFrame)
        e.preventDefault(); });
    web.on('will-redirect', e => e.preventDefault());
    web.on('will-attach-webview', e => e.preventDefault());
    web.setWindowOpenHandler(() => ({ action: 'deny' }));
    web.on('did-navigate', (_event, url) => { if (url !== address())
        lost('页面被换掉了'); });
    web.on('did-finish-load', () => mark('loaded'));
    web.on('dom-ready', () => web.insertCSS(`
    #top, #side, #boot { -webkit-app-region: drag } #top :is(button, a, input, [role]), #side > :not(.brand), #file, #task, #popups .pscrim > *, #popups .pback { -webkit-app-region: no-drag }`));
    const lost = (why) => {
        if (leaving)
            return;
        if (backend.gone)
            explain('后台进程没了', '没做完的事都停了，等着你确认的操作一律没有执行。', [['restart', '重新启动'], ['quit', '退出']]);
        else
            backend.tell({ gone: why, n: page });
    };
    web.on('render-process-gone', (_event, { reason, exitCode }) => lost(`${reason}，代码 ${exitCode}`));
    win.on('close', event => {
        if (over)
            return;
        event.preventDefault();
        if (leaving ? !out.tray : !out.open() || backend.gone)
            return wantOut();
        if (leaving || refused || !backend.up)
            return tuck();
        backend.tell({ closing: true });
        closing ??= setTimeout(() => { closing = null; tuck(); }, ANSWER_MS);
    });
    win.on('session-end', () => {
        leaving = true;
        keepPlace();
        site.keep();
        backend.tell({ quit: true });
        const nap = new Int32Array(new SharedArrayBuffer(4)), until = Date.now() + 4000;
        const alive = () => { try {
            return process.kill(backend.child.pid, 0);
        }
        catch {
            return false;
        } };
        while (alive() && Date.now() < until)
            Atomics.wait(nap, 0, 0, 40);
    });
}
electron_1.app.on('second-instance', () => {
    marks.again = (marks.again ?? 0) + 1;
    if (leaving && then === bye)
        restart();
    reveal();
});
electron_1.app.on('window-all-closed', () => electron_1.app.quit());
electron_1.app.whenReady().then(() => {
    mark('app');
    out = new outside_1.Outside({ icon: (0, node_path_1.join)(root, 'icon.ico'), quiet: !!opts.quiet, noTray: !!opts.noTray, answers: opts.answers ?? [] }, { click: () => reveal(), quit: () => wantOut(), ask: () => backend.tell({ ask_again: true }) });
    out.open();
    open();
    start();
    if (!opts.drive)
        return;
    const remote = require('./drive').drive({ win, site, marks, DO, picks, mark, out, leave, wantOut, shows, stand, opts, front: (on) => { pretend = on; stand(); }, backend: () => backend, page: () => page });
    HEARD.drive = async (words) => backend.tell({ driven: await remote(words) });
});
