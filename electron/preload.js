/** 界面页和主进程之间唯一的口子：一个发、一个收。跑在隔离的环境里，页面只摸得到下面露出来的两个函数。
    每条点击带着这一页的编号（主进程写在网址里），页面换过以后旧页面的迟到点击就对不上了。 */
const { contextBridge, ipcRenderer, webUtils } = require('electron');

const page = new URLSearchParams(location.search).get('n');

contextBridge.exposeInMainWorld('lxShell', {
  post: raw => ipcRenderer.send('lx', page, String(raw)),
  listen: on => ipcRenderer.on('ops', (_event, raw) => on(raw)),
});

// 拖文件进来：页面不知道路径，这里取了直接交给主进程
addEventListener('dragover', e => e.preventDefault());
addEventListener('drop', e => {
  e.preventDefault();
  const paths = [...e.dataTransfer.files].map(f => webUtils.getPathForFile(f)).filter(Boolean);
  if (paths.length) ipcRenderer.send('drop', page, paths);
});

// 底下弹一句话：Qt 版的提示是盖在窗口上的控件，这里看不见它，由外壳画
let said, fade;
ipcRenderer.on('toast', (_event, text, ms) => {
  said?.remove();
  clearTimeout(fade);
  said = Object.assign(document.createElement('div'), { textContent: text });
  said.style.cssText = 'position:fixed;left:50%;bottom:150px;transform:translateX(-50%);z-index:99;max-width:70vw;padding:8px 18px;'
    + 'border-radius:10px;font:12px var(--sans);color:#fff;background:rgba(30,32,40,.92);pointer-events:none';
  document.body.append(said);
  fade = setTimeout(() => said.remove(), ms);
});
