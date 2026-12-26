/** 网站页面里、隔离的那一层：把主进程的问话转给 tree.ts（window.__lx）。每个框架各有一份，网站的脚本看不见这里的任何东西。

    露给网站的只有一样：prompt()。Electron 不带它，网站一叫就报错，这里补上——问主进程要答案，和网站自己弹的框走同一条路。 */
import { contextBridge, ipcRenderer, webFrame } from 'electron';

const WORLD = 999;                      // Electron 给 preload 的那个隔离环境

const apart = process.argv.includes('--lx-apart');       // 命令行 -p：和用户的剪贴板隔开，主进程自己记着（browser_input.ts）
let copying = 0;                        // 什么时候真按过复制、剪切

type Asked = { method?: string; args?: object; code?: string };
const HOW: Record<string, (what: Asked) => Promise<unknown>> = {
  lx: async ({ method, args }) => (window.__lx ? window.__lx[method!]!(args) : { ok: false, error: '__lx 未注入' }),
  // 不用 eval：网站的 CSP 管得到隔离环境里的 eval
  js: async ({ code }) => ({ ok: true, value: await webFrame.executeJavaScriptInIsolatedWorld(WORLD, [{ code: code! }]) }),
  size: async () => ({ ok: true, w: innerWidth, h: innerHeight }),
  // 画出来了没有：第一帧画出来之前的点击，内核直接丢掉
  drawn: () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done({ ok: true })))),
  // 丢掉内存里留着的旧脚本、旧图片：不清的话改过的代码重开还跑旧的
  forget: async () => { webFrame.clearCache(); return { ok: true }; },
  // 右键菜单里的「复制」没有按键：先说一声，下面才放行
  copy: async () => { copying = performance.now(); return { ok: true }; },
};

ipcRenderer.on('lx-ask', async (_event, id: string, how: string, what?: Asked) => {
  let got: unknown;
  try { got = await HOW[how]!(what ?? {}); } catch (e) { got = { ok: false, error: `页面脚本异常: ${(e as Error)?.message ?? e}` }; }
  let text: string | undefined;
  try { text = JSON.stringify(got ?? null); } catch { text = 'null'; }
  ipcRenderer.send('lx-answer', id, text ?? 'null');
});

// 网站的脚本自己往剪贴板写（点了什么就把用户剪贴板里的换掉）：不给。用户自己按 Ctrl+C 照常。
if (apart) addEventListener('keydown', e => { if (e.isTrusted && ((e.ctrlKey && e.key.toLowerCase() === 'v') || (e.shiftKey && e.key === 'Insert'))) e.preventDefault(); }, true);
else addEventListener('keydown', e => { if (e.isTrusted && (e.ctrlKey || e.shiftKey) && ['c', 'x', 'insert', 'delete'].includes(e.key.toLowerCase())) copying = e.timeStamp; }, true);
for (const kind of ['copy', 'cut'] as const) {
  addEventListener(kind, e => { if (e.timeStamp - copying > 300 || !copying) { e.stopImmediatePropagation(); e.preventDefault(); } }, true);
}

contextBridge.executeInMainWorld({
  func: (ask: (message: string, value: string) => string | null) => {
    const prompt = function prompt(message = '', value = '') { return ask(`${message}`, `${value}`); };
    Object.defineProperty(window, 'prompt', { value: prompt, writable: true, enumerable: true, configurable: true });
  },
  args: [(message: string, value: string) => ipcRenderer.sendSync('lx-prompt', message, value)],
});

ipcRenderer.send('lx-here');             // 报个到：没报到的框架（空的、被拦下的）里没有这一层，问了也没人答
