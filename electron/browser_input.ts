/** 往网页发真的鼠标、键盘、滚轮（网页里 isTrusted 是真），坐标是页面的 CSS 像素。

    走调试协议，不用 sendInputEvent：跨站的子框架在另一个进程里，那条路送不进去。都不动系统鼠标，也不抢键盘——用户正在
    灵犀输入框里打字，字照样进输入框。 */
import type { Event } from 'electron';
import { wait, type Tab } from './browser_tab';
import type { Job } from './browser';

const HOLD_DELAY_MS = 500, HOLD_EVERY_MS = 50;       // 按住多久开始连发、隔多久一下（同常见键盘）
const STEP_MS = 16;
const MODS: Record<string, number> = { Alt: 1, Control: 2, Meta: 4, Shift: 8 };
const BUTTONS: Record<string, number> = { left: 1, right: 2, middle: 4 };

type Point = [number, number];
const bits = (names?: string[] | null) => (names ?? []).reduce((all, name) => all | (MODS[name] ?? 0), 0);
const mouse = (tab: Tab, type: string, x: number, y: number, more: object = {}) => tab.cdp('Input.dispatchMouseEvent', { type, x, y, button: 'none', ...more });

/** 落点在不在露出来的那块里。 */
async function inside(tab: Tab, x: number, y: number) {
  const { width, height } = tab.view.getBounds(), zoom = await tab.scale();
  return x >= 0 && y >= 0 && x * zoom < width && y * zoom < height;
}

export interface Click { x: number; y: number; button?: string; double?: boolean; modifiers?: string[] | null; move_only?: boolean }
export async function click(tab: Tab, { x, y, button = 'left', double, modifiers, move_only: only }: Click) {
  if (!await inside(tab, x, y)) return { ok: false, error: '点击点不在可见区域里' };
  await tab.painted();
  const modifiers_ = bits(modifiers), held = BUTTONS[button] ?? 1;
  await mouse(tab, 'mouseMoved', x, y, { modifiers: modifiers_ });
  if (only) return { ok: true };
  if (button === 'right') tab.modelMenuAt = Date.now();         // 网页的右键菜单照出；灵犀自己给用户的那个不弹
  if (tab.phone && held === 1 && !modifiers_) {
    await tab.byHand(async () => { for (const _ of double ? [1, 2] : [1]) await swipe(tab, [[x, y]]); });
    return { ok: true };
  }
  await tab.byHand(async () => {
    for (const clickCount of double ? [1, 2] : [1]) {
      await mouse(tab, 'mousePressed', x, y, { button, buttons: held, clickCount, modifiers: modifiers_ });
      await mouse(tab, 'mouseReleased', x, y, { button, clickCount, modifiers: modifiers_ });
    }
  });
  return { ok: true };
}

/** 手机版里用手指：按在第一点，一路移过去，抬起。只有一点就是点一下。叫停了也要抬起来。 */
async function swipe(tab: Tab, path: Point[], job?: Job) {
  const touch = (type: string, ...at: Point[]) => tab.cdp('Input.dispatchTouchEvent', { type, touchPoints: at.map(([x, y]) => ({ x, y })) });
  await touch('touchStart', path[0]!);
  try { for (const at of path.slice(1)) { await wait(STEP_MS); if (job?.over) break; await touch('touchMove', at); } } finally { await touch('touchEnd'); }
}

/** 复制、剪切、粘贴的按键。apart 时网页碰不到系统的剪贴板（browser_preload.ts 拦着），由这里替它做，存在自己那一份里。 */
function clip(name: string, mods: string[]) {
  const key = name.toLowerCase(), ctrl = mods.includes('Control'), shift = mods.includes('Shift');
  return ctrl && (key === 'c' || key === 'insert') ? 'copy' : (ctrl && key === 'x') || (shift && key === 'delete') ? 'cut' : (ctrl && key === 'v') || (shift && key === 'insert') ? 'paste' : null;
}
const inFocus = async (tab: Tab, code: string) => (await tab.ask(tab.web.focusedFrame ?? tab.frame(), 'js', { code }))?.value;
const picked = (tab: Tab) => inFocus(tab, `(a => a?.type === 'password' ? '' : a && typeof a.selectionStart === 'number' ? a.value.slice(a.selectionStart, a.selectionEnd) : String(getSelection()))(document.activeElement)`);

/** key 是后台拆好的：{ key, code, vk, text, mods }（src/browser/shell_keys.py）。 */
export interface Press { key: { key: string; code: string; vk: number; text: string; mods: string[] }; hold_ms?: number }
export async function press(tab: Tab, { key, hold_ms: hold = 0 }: Press, job: Job) {
  await tab.painted();
  const { key: name, code, vk, text, mods } = key, board = tab.browser.apart ? clip(name, mods) : null;
  if (board && board !== 'paste') tab.browser.board = await picked(tab) || tab.browser.board;
  const send = (type: string, more?: object) => tab.cdp('Input.dispatchKeyEvent', { type, key: name, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers: bits(mods), ...more });
  const down = (again: boolean) => send(text ? 'keyDown' : 'rawKeyDown', { ...(text ? { text } : {}), autoRepeat: again });
  await down(false);
  try {
    const until = Date.now() + hold, from = Date.now() + HOLD_DELAY_MS;
    while (!job.over && Date.now() < until) {
      await wait(Math.min(HOLD_EVERY_MS, until - Date.now()));
      if (!job.over && Date.now() >= from && Date.now() < until) await down(true);
    }
  } finally { await send('keyUp'); }             // 叫停了也要松开，不然网页以为一直按着
  if (board === 'paste' && tab.browser.board) await tab.web.insertText(tab.browser.board);
  else if (board === 'cut') await inFocus(tab, "document.execCommand('delete')");
  return { ok: true };
}

/** 拖：移到起点、按下、分几步移过去、抬起。网页自己的拖放（draggable）本来要交给系统，那是跟着用户真鼠标走的，
    所以拦下来，在网页里替它走完。 */
export interface Drag { x1: number; y1: number; x2: number; y2: number; steps?: number }
export async function drag(tab: Tab, { x1, y1, x2, y2, steps }: Drag, job: Job) {
  if (!await inside(tab, x1, y1) || !await inside(tab, x2, y2)) return { ok: false, error: '起点或终点不在可见区域里' };
  await tab.painted();
  const n = Math.max(2, Math.min(Number(steps) || 12, 60));
  if (tab.phone) {
    await tab.byHand(() => swipe(tab, Array.from({ length: n + 1 }, (_, i): Point => [x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n]), job));
    return { ok: true };
  }
  const held = { button: 'left', buttons: 1, clickCount: 1 };
  let data: object | null = null, entered = false;
  const caught = (_e: Event, name: string, params: { data: object }) => { if (name === 'Input.dragIntercepted') data = params.data; };
  const over = (type: string, x: number, y: number) => tab.cdp('Input.dispatchDragEvent', { type, x, y, data });
  tab.web.debugger.on('message', caught);
  await tab.cdp('Input.setInterceptDrags', { enabled: true });
  let x = x1, y = y1;
  try {
    await mouse(tab, 'mouseMoved', x1, y1);
    await mouse(tab, 'mousePressed', x1, y1, held);
    for (let i = 1; i <= n && !job.over; i += 1) {
      await wait(STEP_MS);
      [x, y] = [x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n];
      if (data) { if (!entered) await over('dragEnter', x, y); entered = true; await over('dragOver', x, y); } else await mouse(tab, 'mouseMoved', x, y, { button: 'left', buttons: 1 });
    }
    if (data && !job.over) { if (!entered) { await over('dragEnter', x, y); await over('dragOver', x, y); } await over('drop', x, y); } else if (data) await over('dragCancel', x, y);
  } finally {
    await mouse(tab, 'mouseReleased', x, y, { button: 'left', clickCount: 1 }).catch(() => {});
    tab.web.debugger.off('message', caught);
    await tab.cdp('Input.setInterceptDrags', { enabled: false }).catch(() => {});
  }
  return { ok: true };
}

/** 真滚轮：dx / dy 是想让内容滚多少像素（正 = 向右 / 向下）。 */
export interface Wheel { x: number; y: number; dx?: number; dy?: number }
export async function wheel(tab: Tab, { x, y, dx = 0, dy = 0 }: Wheel) {
  if (!await inside(tab, x, y)) return { ok: false, error: '滚动落点不在可见区域里' };
  await tab.painted();
  const shrunk = tab.lastScale! / tab.web.getZoomFactor();
  await mouse(tab, 'mouseWheel', x, y, { deltaX: (Number(dx) || 0) * shrunk, deltaY: (Number(dy) || 0) * shrunk });
  return { ok: true };
}
