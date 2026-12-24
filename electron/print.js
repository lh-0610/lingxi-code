/** 把后台写好的一份 HTML 排成 PDF（src/pdf_web.py）。内容是模型写的，当不可信的看：不跑脚本，除了本地文件和 data: 什么都不加载，
    不许跳走。单独一个不落盘的会话，和界面、侧栏浏览器都不通。窗口从来不露出来。 */
const { BrowserWindow, session } = require('electron');
const { writeFile } = require('node:fs/promises');
const { pathToFileURL } = require('node:url');

const jobs = new Map();                 // 编号 → { win, blocked, stop }
let room;

function own() {
  if (room) return room;
  room = session.fromPartition('lx-print');
  room.webRequest.onBeforeRequest(({ url, webContentsId }, answer) => {
    const fine = /^(file|data):/i.test(url);
    if (!fine) for (const job of jobs.values()) if (job.web === webContentsId) job.blocked.push(url.slice(0, 120));
    answer({ cancel: !fine });
  });
  room.setPermissionRequestHandler((_contents, _what, answer) => answer(false));
  room.setPermissionCheckHandler(() => false);
  room.setDevicePermissionHandler(() => false);
  room.on('will-download', event => event.preventDefault());
  return room;
}

/** paper：[宽, 高]，margins：[上, 右, 下, 左]，都是英寸。返回 { error, blocked }，error 空着就是写进 to 了。 */
async function print({ id, html, to, paper, landscape, margins, ms }) {
  const win = new BrowserWindow({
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
  broken.catch(() => {});
  web.setWindowOpenHandler(() => ({ action: 'deny' }));
  for (const name of ['will-navigate', 'will-redirect', 'will-attach-webview']) web.on(name, event => event.preventDefault());
  web.on('will-frame-navigate', event => { event.preventDefault(); if (!event.isMainFrame) job.blocked.push(event.url.slice(0, 120)); });      // 嵌在里面的网页一律不加载
  let error = '';
  try {
    await Promise.race([broken, web.loadURL(pathToFileURL(html).href)]);
    const [top, right, bottom, left] = margins;
    const pdf = await Promise.race([broken, web.printToPDF({
      landscape, printBackground: true, pageSize: { width: paper[0], height: paper[1] }, margins: { top, right, bottom, left }, preferCSSPageSize: false,
    })]);
    if (jobs.has(id)) await writeFile(to, pdf);
  } catch (e) {
    error = e.message || String(e);
  } finally {
    clearTimeout(timer);
    jobs.delete(id);
    if (!win.isDestroyed()) win.destroy();
  }
  return { error, blocked: job.blocked };
}

const stop = id => jobs.get(id)?.stop('不要了');
const stopAll = () => { for (const job of jobs.values()) job.stop('后台没了'); };

module.exports = { print, stop, stopAll };
