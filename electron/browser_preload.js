/** 网站页面里、隔离的那一层：把主进程的问话转给 tree.js（window.__lx），网站的脚本看不见。每个框架各有一份。 */
const { ipcRenderer } = require('electron');

ipcRenderer.on('lx-call', async (_event, id, method, args) => {
  let got;
  try { got = await window.__lx[method](args); } catch (e) { got = { error: String(e) }; }
  ipcRenderer.send('lx-answer', id, JSON.parse(JSON.stringify(got ?? null)));
});
