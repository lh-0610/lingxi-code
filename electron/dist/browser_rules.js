"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.prefs = exports.frameOk = exports.topOk = void 0;
exports.guardSession = guardSession;
exports.guardTab = guardTab;
exports.toolPrefs = toolPrefs;
exports.guardTools = guardTools;
const electron_1 = require("electron");
const topOk = (url) => /^https?:\/\//i.test(url) || url === 'about:blank';
exports.topOk = topOk;
const frameOk = (url) => (0, exports.topOk)(url) || /^(blob|data|about):/i.test(url);
exports.frameOk = frameOk;
const partOk = (url) => /^(https?|wss?|data|blob|about|filesystem):/i.test(url);
const prefs = (own) => ({
    session: own, sandbox: true, contextIsolation: true, nodeIntegration: false, nodeIntegrationInSubFrames: true, webviewTag: false,
    disableDialogs: true, focusOnNavigation: false, navigateOnDragDrop: false, spellcheck: false, backgroundThrottling: true,
});
exports.prefs = prefs;
function guardSession(ses, { tabOf, download }) {
    ses.setUserAgent(ses.getUserAgent().replace(/ (Electron|lingxi-shell|灵犀)\/\S+/g, ''), 'zh-CN,zh');
    ses.setPermissionRequestHandler((_web, _what, answer) => answer(false));
    ses.setPermissionCheckHandler(() => false);
    ses.setDevicePermissionHandler(() => false);
    ses.webRequest.onBeforeRequest((d, answer) => {
        const ok = d.resourceType === 'mainFrame' ? (0, exports.topOk)(d.url) || !tabOf(d.webContents) : d.resourceType === 'subFrame' ? (0, exports.frameOk)(d.url) : partOk(d.url);
        answer({ cancel: !ok && !d.url.startsWith('devtools:') });
    });
    ses.on('will-download', (_event, item, web) => download(tabOf(web), item));
}
function guardTab(tab) {
    const web = tab.web;
    const stop = (event, url, main) => {
        if (main ? (0, exports.topOk)(url) : (0, exports.frameOk)(url))
            return;
        event.preventDefault();
        tab.note('warn', `已拦截非 http(s) 导航: ${url}`);
    };
    web.on('will-frame-navigate', e => stop(e, e.url, e.isMainFrame));
    web.on('will-redirect', e => stop(e, e.url, e.isMainFrame));
    web.on('will-attach-webview', e => e.preventDefault());
    web.on('certificate-error', (event, url, error, _cert, answer) => {
        event.preventDefault();
        const at = new URL(url), host = `${at.hostname.replace(/^\[|\]$/g, '')}:${at.port || 443}`;
        if (tab.browser.trusted.has(host))
            return answer(true);
        answer(false);
        tab.cert = { url, desc: error };
        tab.browser.tell({ event: ['cert', url, error] });
        tab.note('warn', `证书不受信任，没有打开: ${url}（${error}）`);
    });
    web.on('login', (event, details, info, answer) => {
        event.preventDefault();
        tab.browser.ask({ kind: 'auth', url: details.url, text: info.realm ?? '' }, tab).then(got => (got ? answer(got[0], got[1]) : answer()));
    });
}
function toolPrefs() {
    const own = electron_1.session.fromPartition('lx-tools');
    own.setPermissionRequestHandler((_web, _what, answer) => answer(false));
    own.setPermissionCheckHandler(() => false);
    own.setDevicePermissionHandler(() => false);
    return { session: own, sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false };
}
function guardTools(web) {
    web.setWindowOpenHandler(() => ({ action: 'deny' }));
    web.on('will-navigate', e => { if (!e.url.startsWith('devtools:'))
        e.preventDefault(); });
}
