/* browser_page_ok.py 起的：不露面地打开一页，收控制台的报错，读列表和计数，写成一行 JSON。
   用法：electron browser_page_ok.js <放临时数据的文件夹> <结果写到哪个文件> <网址>（网址只能放最后：后面再有参数 Electron 不启动） */
const { app, BrowserWindow } = require('electron');
const { writeFileSync } = require('fs');
const [home, out, url] = process.argv.slice(-3);
const LOAD_MS = 15000;
const SETTLE_MS = 1500;                          // 给脚本跑完、异步报错冒出来留时间
const wait = ms => new Promise(done => setTimeout(done, ms));

process.on('uncaughtException', e => { console.error(e); app.exit(3); });      // 默认是弹一个框
app.setPath('userData', home);                   // 不碰用户的数据
app.disableHardwareAcceleration();
app.whenReady().then(async () => {
  const win = new BrowserWindow({ show: false, width: 1000, height: 700, webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false } });
  const web = win.webContents, errors = [];
  web.setAudioMuted(true);
  web.setWindowOpenHandler(() => ({ action: 'deny' }));
  web.on('console-message', e => { if (e.level === 'error') errors.push(`${e.message}（${e.sourceId.split('/').pop()}:${e.lineNumber}）`); });
  const loaded = await Promise.race([win.loadURL(url).then(() => true, () => false), wait(LOAD_MS).then(() => false)]);
  let state = {};
  if (loaded) {
    await wait(SETTLE_MS);
    state = await web.executeJavaScript(`({ items: [...document.querySelectorAll('#list li')].map(li => li.textContent.trim()),
      count: (document.getElementById('count') || {}).textContent || '' })`);
  }
  writeFileSync(out, JSON.stringify({ loaded, errors, ...state }));
  app.exit(0);
}).catch(e => { console.error(e); app.exit(3); });
