"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.stopAll = exports.stop = void 0;
exports.print = print;
const electron_1 = require("electron");
const promises_1 = require("node:fs/promises");
const node_url_1 = require("node:url");
const jobs = new Map();
let room;
function own() {
    if (room)
        return room;
    room = electron_1.session.fromPartition('lx-print');
    room.webRequest.onBeforeRequest(({ url, webContentsId }, answer) => {
        const fine = /^(file|data):/i.test(url);
        if (!fine)
            for (const job of jobs.values())
                if (job.web === webContentsId)
                    job.blocked.push(url.slice(0, 120));
        answer({ cancel: !fine });
    });
    room.setPermissionRequestHandler((_contents, _what, answer) => answer(false));
    room.setPermissionCheckHandler(() => false);
    room.setDevicePermissionHandler(() => false);
    room.on('will-download', event => event.preventDefault());
    return room;
}
async function print({ id, html, to, paper, landscape, margins, ms }) {
    const win = new electron_1.BrowserWindow({
        show: false, skipTaskbar: true, focusable: false, width: 900, height: 1200,
        webPreferences: { session: own(), sandbox: true, contextIsolation: true, nodeIntegration: false, javascript: false, webviewTag: false, navigateOnDragDrop: false, spellcheck: false, devTools: false },
    });
    const web = win.webContents, job = { web: web.id, blocked: [] };
    jobs.set(id, job);
    let timer;
    const broken = new Promise((_ok, fail) => {
        job.stop = why => fail(new Error(why));
        timer = setTimeout(() => fail(new Error('排版超时')), ms);
        web.on('render-process-gone', () => fail(new Error('排版的进程没了')));
    });
    broken.catch(() => { });
    web.setWindowOpenHandler(() => ({ action: 'deny' }));
    for (const name of ['will-navigate', 'will-redirect', 'will-attach-webview'])
        web.on(name, event => event.preventDefault());
    web.on('will-frame-navigate', event => { event.preventDefault(); if (!event.isMainFrame)
        job.blocked.push(event.url.slice(0, 120)); });
    let error = '';
    try {
        await Promise.race([broken, web.loadURL((0, node_url_1.pathToFileURL)(html).href)]);
        const [top, right, bottom, left] = margins;
        const pdf = await Promise.race([broken, web.printToPDF({
                landscape, printBackground: true, pageSize: { width: paper[0], height: paper[1] }, margins: { top, right, bottom, left }, preferCSSPageSize: false,
            })]);
        if (jobs.has(id))
            await (0, promises_1.writeFile)(to, pdf);
    }
    catch (e) {
        error = e.message || String(e);
    }
    finally {
        clearTimeout(timer);
        jobs.delete(id);
        if (!win.isDestroyed())
            win.destroy();
    }
    return { error, blocked: job.blocked };
}
const stop = (id) => jobs.get(id)?.stop('不要了');
exports.stop = stop;
const stopAll = () => { for (const job of jobs.values())
    job.stop('后台没了'); };
exports.stopAll = stopAll;
