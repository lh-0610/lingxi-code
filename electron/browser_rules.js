/** 网站不许做什么：都在主进程里拦，网站自己绕不过去。问不问用户、给模型怎么说，由后台定（src/browser/shell_engine.py）。 */

const { session } = require('electron');

const topOk = url => /^https?:\/\//i.test(url) || url === 'about:blank';
/** 子框架里网站自己放的 blob: / data: 内容（预览、编辑器沙箱）照常显示。 */
const frameOk = url => topOk(url) || /^(blob|data|about):/i.test(url);
const partOk = url => /^(https?|wss?|data|blob|about|filesystem):/i.test(url);

/** 每个标签都一样的几条：没有 Node、沙箱、隔离；弹框不走 Electron 自带的那个（会真弹一个系统框）；打开网页不抢键盘。
    nodeIntegrationInSubFrames 只是让 preload 也进子框架，沙箱开着，子框架里一样没有 Node。 */
const prefs = own => ({
  session: own, sandbox: true, contextIsolation: true, nodeIntegration: false, nodeIntegrationInSubFrames: true, webviewTag: false,
  disableDialogs: true, focusOnNavigation: false, navigateOnDragDrop: false, spellcheck: false, backgroundThrottling: true,
});

/** 整个会话的：权限一律不给，别的协议一律不放，下载先拦下。tabOf(webContents) 找是哪个标签的。 */
function guardSession(ses, { tabOf, download }) {
  ses.setUserAgent(ses.getUserAgent().replace(/ (Electron|lingxi-shell|灵犀)\/\S+/g, ''), 'zh-CN,zh');
  ses.setPermissionRequestHandler((_web, _what, answer) => answer(false));
  ses.setPermissionCheckHandler(() => false);
  ses.setDevicePermissionHandler(() => false);
  ses.webRequest.onBeforeRequest((d, answer) => {
    const ok = d.resourceType === 'mainFrame' ? topOk(d.url) || !tabOf(d.webContents) : d.resourceType === 'subFrame' ? frameOk(d.url) : partOk(d.url);
    answer({ cancel: !ok && !d.url.startsWith('devtools:') });
  });
  ses.on('will-download', (_event, item, web) => download(tabOf(web), item));
}

/** 一个标签的：跳到哪儿、证书、登录。tab 见 browser_tab.js。 */
function guardTab(tab) {
  const web = tab.web;
  const stop = (event, url, main) => {
    if (main ? topOk(url) : frameOk(url)) return;
    event.preventDefault();
    tab.note('warn', `已拦截非 http(s) 导航: ${url}`);
  };
  web.on('will-frame-navigate', e => stop(e, e.url, e.isMainFrame));
  web.on('will-redirect', e => stop(e, e.url, e.isMainFrame));
  web.on('will-attach-webview', e => e.preventDefault());
  web.on('certificate-error', (event, url, error, _cert, answer) => {
    event.preventDefault();
    const at = new URL(url), host = `${at.hostname.replace(/^\[|\]$/g, '')}:${at.port || 443}`;       // [::1] 去掉方括号，和后台说的一样
    if (tab.browser.trusted.has(host)) return answer(true);        // 用户点过「仍然访问」的本机地址，关浏览器就忘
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

/** 开发者工具自己的那一层：单独一个不落盘的会话，权限一律不给。 */
function toolPrefs() {
  const own = session.fromPartition('lx-tools');
  own.setPermissionRequestHandler((_web, _what, answer) => answer(false));
  own.setPermissionCheckHandler(() => false);
  own.setDevicePermissionHandler(() => false);
  return { session: own, sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false };
}

/** 不许它自己开新窗口、跳去别处。 */
function guardTools(web) {
  web.setWindowOpenHandler(() => ({ action: 'deny' }));
  web.on('will-navigate', e => { if (!e.url.startsWith('devtools:')) e.preventDefault(); });
}

module.exports = { topOk, frameOk, prefs, guardSession, guardTab, guardTools, toolPrefs };
