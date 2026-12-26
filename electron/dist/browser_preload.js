"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const electron_1 = require("electron");
const WORLD = 999;
const apart = process.argv.includes('--lx-apart');
let copying = 0;
const HOW = {
    lx: async ({ method, args }) => (window.__lx ? window.__lx[method](args) : { ok: false, error: '__lx 未注入' }),
    js: async ({ code }) => ({ ok: true, value: await electron_1.webFrame.executeJavaScriptInIsolatedWorld(WORLD, [{ code: code }]) }),
    size: async () => ({ ok: true, w: innerWidth, h: innerHeight }),
    drawn: () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done({ ok: true })))),
    forget: async () => { electron_1.webFrame.clearCache(); return { ok: true }; },
    copy: async () => { copying = performance.now(); return { ok: true }; },
};
electron_1.ipcRenderer.on('lx-ask', async (_event, id, how, what) => {
    let got;
    try {
        got = await HOW[how](what ?? {});
    }
    catch (e) {
        got = { ok: false, error: `页面脚本异常: ${e?.message ?? e}` };
    }
    let text;
    try {
        text = JSON.stringify(got ?? null);
    }
    catch {
        text = 'null';
    }
    electron_1.ipcRenderer.send('lx-answer', id, text ?? 'null');
});
if (apart)
    addEventListener('keydown', e => { if (e.isTrusted && ((e.ctrlKey && e.key.toLowerCase() === 'v') || (e.shiftKey && e.key === 'Insert')))
        e.preventDefault(); }, true);
else
    addEventListener('keydown', e => { if (e.isTrusted && (e.ctrlKey || e.shiftKey) && ['c', 'x', 'insert', 'delete'].includes(e.key.toLowerCase()))
        copying = e.timeStamp; }, true);
for (const kind of ['copy', 'cut']) {
    addEventListener(kind, e => { if (e.timeStamp - copying > 300 || !copying) {
        e.stopImmediatePropagation();
        e.preventDefault();
    } }, true);
}
electron_1.contextBridge.executeInMainWorld({
    func: (ask) => {
        const prompt = function prompt(message = '', value = '') { return ask(`${message}`, `${value}`); };
        Object.defineProperty(window, 'prompt', { value: prompt, writable: true, enumerable: true, configurable: true });
    },
    args: [(message, value) => electron_1.ipcRenderer.sendSync('lx-prompt', message, value)],
});
electron_1.ipcRenderer.send('lx-here');
