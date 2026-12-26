"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.SCHEME = void 0;
exports.pageHtml = pageHtml;
exports.plainPage = plainPage;
exports.closeOff = closeOff;
const node_crypto_1 = require("node:crypto");
const node_fs_1 = require("node:fs");
const node_path_1 = require("node:path");
exports.SCHEME = 'lx';
function pageHtml(root, look) {
    const read = (name) => (0, node_fs_1.readFileSync)((0, node_path_1.join)(root, 'src', 'ui', 'web', name), 'utf8');
    const nonce = (0, node_crypto_1.randomBytes)(16).toString('base64url');
    const parts = {
        csp: `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; img-src data:`,
        css: `:root{--boot-back:${look.back};--boot-ink:${look.ink}}${read('messages.css')}`, nonce, script: read('messages.js').replaceAll('</script', '<\\/script'),
    };
    return read('page.html').trim().replace(/\{\{(\w+)\}\}/g, (_all, name) => parts[name]);
}
function plainPage(title, text, buttons) {
    const safe = (s) => s.replace(/[&<>"]/g, c => `&#${c.charCodeAt(0)};`);
    const links = buttons.map(([name, label]) => `<a href="${exports.SCHEME}://app/do/${name}">${safe(label)}</a>`).join('');
    return `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<style>body{margin:0;height:100vh;display:grid;place-content:center;justify-items:center;gap:14px;font:14px "Segoe UI","Microsoft YaHei UI",sans-serif;color:#1f2330;background:#f7f8fb;-webkit-app-region:drag}
b{font-size:17px}p{margin:0;color:#5b6172;max-width:520px;text-align:center;line-height:1.7}a{-webkit-app-region:no-drag;margin:0 5px;padding:7px 18px;border-radius:8px;border:1px solid #d5d9e6;color:#3b43c4;text-decoration:none;background:#fff}</style>
<b>${safe(title)}</b><p>${safe(text)}</p><div>${links}</div>`;
}
function closeOff(session, current) {
    session.protocol.handle(exports.SCHEME, request => {
        const url = new URL(request.url);
        if (request.method !== 'GET' || url.host !== 'app' || url.pathname !== '/')
            return new Response('', { status: 404 });
        return new Response(current(), { headers: { 'content-type': 'text/html; charset=utf-8', 'content-security-policy': "frame-ancestors 'none'", 'cache-control': 'no-store' } });
    });
    session.webRequest.onBeforeRequest((details, answer) => answer({ cancel: !/^(lx:\/\/app\/|data:|devtools:)/.test(details.url) }));
    session.setPermissionRequestHandler((_contents, _what, answer) => answer(false));
    session.setPermissionCheckHandler(() => false);
    session.setDevicePermissionHandler(() => false);
    session.on('will-download', event => event.preventDefault());
}
