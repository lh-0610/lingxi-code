/** 灵犀正在操作网页时浮在上面的：四周一圈柔光、「灵犀的鼠标」。

    单独一个透明的小窗口，跟着灵犀的窗口走，**鼠标一律穿过去**：用户照常点网页，也不动系统的鼠标。不能画在网页里（网站会看见、截图会带上），
    也不能叠一层 WebContentsView：那一层会把鼠标全接走（实测，普通的图层要么被网页盖住、要么也接鼠标）。
    里面只有我们自己写的这一页，网站的字一个也不进来。 */
import { BrowserWindow, session, type BaseWindow } from 'electron';
import type { Box } from './types';

const IDLE_MS = 1500, FADE_MS = 300;            // 停手这么久以后淡出

const PAGE = `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<style>
html, body { margin: 0; height: 100%; overflow: hidden; background: transparent; }
body { opacity: 0; transition: opacity ${FADE_MS}ms; } body.on { opacity: 1; transition: none; }
#glow { position: absolute; inset: 0; border-radius: 10px; animation: breathe 1s steps(8) infinite alternate;
  box-shadow: inset 0 0 0 3px var(--accent), inset 0 0 34px 2px color-mix(in srgb, var(--accent) 55%, transparent), inset 0 0 110px color-mix(in srgb, var(--accent) 24%, transparent); }
@keyframes breathe { from { opacity: .72 } to { opacity: 1 } }
#at { position: absolute; left: 0; top: 0; visibility: hidden; transition: transform .25s cubic-bezier(.2, .8, .3, 1); } #at.on { visibility: visible; }
#at svg { position: absolute; left: -2px; top: -2px; overflow: visible; }
#at path { fill: var(--hue); stroke: var(--bg); stroke-width: 1.8; stroke-linejoin: round; }
#at span { position: absolute; left: 16px; top: 16px; padding: 0 8px; border-radius: 10px; font: 11px/20px "Segoe UI", "Microsoft YaHei UI", sans-serif; white-space: nowrap; color: var(--bg); background: var(--hue); }
#at.flip span { left: auto; right: 4px; }
#ring { position: absolute; width: 44px; height: 44px; margin: -22px; border: 2px solid var(--accent); border-radius: 50%; box-sizing: border-box; opacity: 0; }
#ring.go { animation: spread .42s .25s ease-out both; } @keyframes spread { from { transform: scale(.27); opacity: .55 } to { transform: none; opacity: 0 } }
</style><div id="glow"></div><div id="ring"></div><div id="at"><svg width="20" height="26"><path d="M2 2V21L7 16.5 10.5 24 14 22.5 10.5 15H17.5Z"/></svg><span></span></div>
<script>
const at = document.getElementById('at'), ring = document.getElementById('ring'), root = document.documentElement.style;
let been = false;
function on(css) { for (const [name, value] of Object.entries(css)) root.setProperty('--' + name, value); document.body.className = 'on'; }
function off() { document.body.className = ''; been = false; at.className = ''; }
function go(x, y, kind, label) {
  if (!been) { at.style.transition = 'none'; at.style.transform = 'translate(' + innerWidth / 2 + 'px,' + innerHeight / 2 + 'px)'; at.offsetWidth; at.style.transition = ''; }        // 第一次从中间滑过去，看得见它从哪来
  been = true;
  at.lastChild.textContent = label;
  at.style.setProperty('--hue', kind === 'blocked' ? 'var(--bad)' : 'var(--accent)');
  at.className = 'on' + (x + 16 + at.lastChild.offsetWidth > innerWidth - 4 ? ' flip' : '');
  at.style.transform = 'translate(' + x + 'px,' + y + 'px)';
  if (kind === 'click' || kind === 'submit') { ring.style.left = x + 'px'; ring.style.top = y + 'px'; ring.className = ''; ring.offsetWidth; ring.className = 'go'; }
}
</script>`;

export interface Beam { on: boolean; css?: Record<string, string>; cursor?: { x: number; y: number; kind: string; label: string } | null }

export class Halo {
  win: BaseWindow;
  on: boolean;
  rect: Box | null;
  over?: boolean;
  idle?: ReturnType<typeof setTimeout>;
  own?: BrowserWindow;
  drawn?: Promise<void>;

  constructor(win: BaseWindow) {
    this.win = win;
    this.on = false;
    this.rect = null;
    for (const name of ['move', 'resize'] as const) win.on(name as 'move', () => this.lay());
    win.on('closed', () => { this.over = true; });
  }

  /** 后台说的：on 正在操作；css 颜色；cursor：{ x, y, kind, label }，相对网页左上角的窗口像素。 */
  set({ on, css, cursor }: Beam) {
    if (on) {
      clearTimeout(this.idle);
      this.on = true;
      this.run('on', css);
      this.lay();
      if (cursor) this.run('go', cursor.x, cursor.y, cursor.kind, cursor.label);
    } else if (this.on) {
      clearTimeout(this.idle);
      this.idle = setTimeout(() => {
        this.run('off');
        this.idle = setTimeout(() => { this.on = false; this.lay(); }, FADE_MS + 50);
      }, IDLE_MS);
    }
  }

  /** 网页露在哪一圈里；null 是没露着、被盖着：柔光跟着收。 */
  follow(rect: Box | null) {
    if (JSON.stringify(rect) === JSON.stringify(this.rect)) return;
    this.rect = rect;
    this.lay();
  }

  lay() {
    if (this.over || this.win.isDestroyed()) return;
    if (!this.on || !this.rect || !this.win.isVisible() || this.win.isMinimized()) { this.own?.hide(); return; }
    const own = this.open(), { x, y } = this.win.getContentBounds(), [left, top, width, height] = this.rect;
    if (width < 1 || height < 1) return own.hide();
    own.setBounds({ x: x + left, y: y + top, width, height });
    if (!own.isVisible()) own.showInactive();
  }

  open() {
    if (this.own && !this.own.isDestroyed()) return this.own;
    const own = this.own = new BrowserWindow({
      parent: this.win, show: false, frame: false, transparent: true, hasShadow: false, resizable: false, focusable: false, skipTaskbar: true, type: 'toolbar',
      webPreferences: { session: session.fromPartition('lx-halo'), sandbox: true, contextIsolation: true, nodeIntegration: false, spellcheck: false, devTools: false },
    });
    own.setIgnoreMouseEvents(true);
    own.webContents.on('will-navigate', e => e.preventDefault());
    own.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    this.drawn = own.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(PAGE)}`);
    return own;
  }

  run(name: string, ...args: unknown[]) {
    if (this.over) return;
    this.open();
    this.drawn!.then(() => this.own!.webContents.executeJavaScript(`${name}(${args.map(a => JSON.stringify(a)).join(',')})`)).catch(() => {});
  }
}
