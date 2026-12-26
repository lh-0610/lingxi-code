"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.stopAll = exports.stop = void 0;
exports.frames = frames;
const electron_1 = require("electron");
const promises_1 = require("node:fs/promises");
const node_url_1 = require("node:url");
const jobs = new Map();
let room;
function own() {
    if (room)
        return room;
    room = electron_1.session.fromPartition('lx-frames');
    room.webRequest.onBeforeRequest(({ url }, answer) => answer({ cancel: !/^(file|data|blob):/i.test(url) }));
    room.setPermissionRequestHandler((_contents, _what, answer) => answer(false));
    room.setPermissionCheckHandler(() => false);
    room.setDevicePermissionHandler(() => false);
    room.on('will-download', event => event.preventDefault());
    return room;
}
async function draw({ src, from, to, count, wide }) {
    const v = document.createElement('video');
    const heard = (name, ms) => new Promise((ok, fail) => {
        const late = setTimeout(() => fail(new Error('等不到画面')), ms);
        v.addEventListener(name, () => { clearTimeout(late); ok(); }, { once: true });
        v.addEventListener('error', () => { clearTimeout(late); fail(new Error('编码')); }, { once: true });
    });
    v.muted = true;
    v.preload = 'auto';
    v.src = src;
    try {
        await heard('loadeddata', 20000);
        if (!Number.isFinite(v.duration)) {
            const known = new Promise(ok => v.addEventListener('durationchange', () => Number.isFinite(v.duration) && ok()));
            v.currentTime = 1e9;
            await Promise.race([known, new Promise(ok => setTimeout(ok, 5000))]);
        }
        const all = Number.isFinite(v.duration) ? v.duration : v.currentTime;
        if (!v.videoWidth || !all)
            return { error: '里面没有画面' };
        const start = Math.min(Math.max(from, 0), all), end = Math.min(to > 0 ? to : all, all);
        if (start >= end)
            return { error: `这段视频一共 ${all.toFixed(1)} 秒，没有要看的那一段` };
        const n = Math.max(1, Math.min(count, Math.ceil((end - start) * 10)));
        const across = Math.min(n, n <= 4 ? 2 : v.videoWidth >= v.videoHeight ? 3 : 4), w = Math.min(v.videoWidth, Math.floor(wide / across)), h = Math.round(w * v.videoHeight / v.videoWidth);
        if (w < 8 || h < 8)
            return { error: `画面是 ${v.videoWidth}×${v.videoHeight}，太小或者太扁，拼不成图` };
        const sheet = document.createElement('canvas');
        sheet.width = across * w;
        sheet.height = Math.ceil(n / across) * h;
        const pen = sheet.getContext('2d'), times = [];
        pen.fillStyle = '#222';
        pen.fillRect(0, 0, sheet.width, sheet.height);
        for (let i = 0; i < n; i++) {
            const t = Math.min(start + (end - start) * (n === 1 ? 0.5 : i / (n - 1)), Math.max(all - 0.05, 0));
            const there = heard('seeked', 20000), shown = new Promise(ok => v.requestVideoFrameCallback(ok));
            v.currentTime = Math.abs(v.currentTime - t) > 0.0004 ? t : t + 0.0005;
            await there;
            await Promise.race([shown, new Promise(ok => setTimeout(ok, 300))]);
            const x = (i % across) * w, y = Math.floor(i / across) * h, tenth = Math.round(t * 10) / 10, said = `${Math.floor(tenth / 60)}:${(tenth % 60).toFixed(1).padStart(4, '0')}`;
            pen.drawImage(v, x, y, w, h);
            pen.font = `bold ${Math.max(12, Math.round(w / 24))}px sans-serif`;
            const box = pen.measureText(said).width + 12, tall = Math.max(18, Math.round(w / 17));
            pen.fillStyle = 'rgba(0,0,0,.72)';
            pen.fillRect(x, y, box, tall);
            pen.fillStyle = '#fff';
            pen.fillText(said, x + 6, y + tall * 0.74);
            times.push(Math.round(t * 10) / 10);
        }
        return { jpeg: sheet.toDataURL('image/jpeg', 0.86).split(',')[1], times, duration: all, width: v.videoWidth, height: v.videoHeight };
    }
    catch (e) {
        return { error: e.message === '编码' ? '这种编码放不出来（认 H.264 的 mp4 / mov、VP8 / VP9 / AV1 的 webm）' : e.message };
    }
}
async function frames({ id, video, to, from, until, count, wide, ms }) {
    const win = new electron_1.BrowserWindow({
        show: false, skipTaskbar: true, focusable: false, width: 800, height: 600,
        webPreferences: { session: own(), sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: false, webviewTag: false, navigateOnDragDrop: false, spellcheck: false, devTools: false, backgroundThrottling: false },
    });
    const web = win.webContents;
    web.setAudioMuted(true);
    let timer;
    const broken = new Promise((_ok, fail) => {
        jobs.set(id, { stop: why => fail(new Error(why)) });
        timer = setTimeout(() => fail(new Error('太久了，没抽完')), ms);
        web.on('render-process-gone', () => fail(new Error('解码的进程没了')));
    });
    broken.catch(() => { });
    web.setWindowOpenHandler(() => ({ action: 'deny' }));
    try {
        await Promise.race([broken, web.loadURL('data:text/html,<meta charset=utf-8>')]);
        for (const name of ['will-navigate', 'will-redirect', 'will-attach-webview'])
            web.on(name, event => event.preventDefault());
        const got = await Promise.race([broken, web.executeJavaScript(`(${draw})(${JSON.stringify({ src: (0, node_url_1.pathToFileURL)(video).href, from, to: until, count, wide })})`)]);
        if (got.error)
            return { error: got.error };
        if (jobs.has(id))
            await (0, promises_1.writeFile)(to, Buffer.from(got.jpeg, 'base64'));
        return { times: got.times, duration: got.duration, width: got.width, height: got.height };
    }
    catch (e) {
        return { error: e.message || String(e) };
    }
    finally {
        clearTimeout(timer);
        jobs.delete(id);
        if (!win.isDestroyed())
            win.destroy();
    }
}
const stop = (id) => jobs.get(id)?.stop('不要了');
exports.stop = stop;
const stopAll = () => { for (const job of jobs.values())
    job.stop('后台没了'); };
exports.stopAll = stopAll;
