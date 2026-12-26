"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const electron_1 = require("electron");
const page = new URLSearchParams(location.search).get('n');
electron_1.contextBridge.exposeInMainWorld('lxShell', {
    post: (raw) => electron_1.ipcRenderer.send('lx', page, String(raw)),
    listen: (on) => electron_1.ipcRenderer.on('ops', (_event, raw) => on(raw)),
});
addEventListener('dragover', e => e.preventDefault());
addEventListener('drop', e => {
    e.preventDefault();
    const paths = [...e.dataTransfer.files].map(f => electron_1.webUtils.getPathForFile(f)).filter(Boolean);
    if (paths.length)
        electron_1.ipcRenderer.send('drop', page, paths);
});
electron_1.ipcRenderer.on('elsewhere', () => dispatchEvent(new Event('lx-elsewhere')));
let said, fade;
electron_1.ipcRenderer.on('toast', (_event, text, ms, { left, bottom, width, top }) => {
    said?.remove();
    clearTimeout(fade);
    said = Object.assign(document.createElement('div'), { textContent: text });
    const spot = top === undefined ? `left:${left}px;bottom:${bottom}px;max-width:min(70vw,${width}px)` : `left:50%;top:${top}px;max-width:70vw`;
    said.style.cssText = `position:fixed;${spot};transform:translateX(-50%);z-index:99;padding:8px 18px;`
        + 'border-radius:10px;font:12px var(--sans);color:#fff;background:rgba(30,32,40,.92);pointer-events:none';
    document.body.append(said);
    fade = setTimeout(() => said.remove(), ms);
});
