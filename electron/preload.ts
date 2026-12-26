/** 界面页和主进程之间唯一的口子：一个发、一个收。跑在隔离的环境里，页面只摸得到下面露出来的两个函数。
    每条点击带着这一页的编号（主进程写在网址里），页面换过以后旧页面的迟到点击就对不上了。 */
import { contextBridge, ipcRenderer, webUtils } from 'electron';

const page = new URLSearchParams(location.search).get('n');

contextBridge.exposeInMainWorld('lxShell', {
  post: (raw: unknown) => ipcRenderer.send('lx', page, String(raw)),
  listen: (on: (raw: string) => void) => ipcRenderer.on('ops', (_event, raw: string) => on(raw)),
});

// 拖文件进来：页面不知道路径，这里取了直接交给主进程
addEventListener('dragover', e => e.preventDefault());
addEventListener('drop', e => {
  e.preventDefault();
  const paths = [...e.dataTransfer!.files].map(f => webUtils.getPathForFile(f)).filter(Boolean);
  if (paths.length) ipcRenderer.send('drop', page, paths);
});

// 键盘在侧栏浏览器的网页里（点进去了、在里面打字）：界面自己看不见，说一声（popup/keyboard.ts、composer/Cards.tsx）
ipcRenderer.on('elsewhere', () => dispatchEvent(new Event('lx-elsewhere')));

// 底下弹一句话：由外壳画
interface Spot { left?: number; bottom?: number; width?: number; top?: number }
let said: HTMLElement | undefined, fade: ReturnType<typeof setTimeout> | undefined;
ipcRenderer.on('toast', (_event, text: string, ms: number, { left, bottom, width, top }: Spot) => {
  said?.remove();
  clearTimeout(fade);
  said = Object.assign(document.createElement('div'), { textContent: text });
  const spot = top === undefined ? `left:${left}px;bottom:${bottom}px;max-width:min(70vw,${width}px)` : `left:50%;top:${top}px;max-width:70vw`;
  said.style.cssText = `position:fixed;${spot};transform:translateX(-50%);z-index:99;padding:8px 18px;`
    + 'border-radius:10px;font:12px var(--sans);color:#fff;background:rgba(30,32,40,.92);pointer-events:none';
  document.body.append(said);
  fade = setTimeout(() => said!.remove(), ms);
});
