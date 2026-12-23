/** 窗口最上面那一条里哪些地方能点，量好报给 Python：其余的地方按住能拖着窗口走、双击最大化、右键出系统菜单。
    按钮挪了地方、窗口变宽、侧栏收展都要重新量；没量好之前 Python 一律当能点。 */
import { send } from '../shared/bridge';

export const STRIP = 56;                // 同 titlebar.CAPTION_HEIGHT
const SPARE = 2;                        // 每边多算一点：贴着按钮边按下去是想点它
// 只在顶栏和侧栏固定的那几块里找：会话列表、消息里的按钮上千个，又都在这一条下面
const CLICKABLE = ['#top', '#side > :not(.slist)'].map(at => `${at} :is(button, a, input, textarea, select, [tabindex], [role])`).join(', ');

let n = 0;                              // Python 第几次动这一条
let told = '';
let waiting = false;

export function rects(): [number, number, number, number][] {
  const out: [number, number, number, number][] = [];
  for (const el of document.querySelectorAll(CLICKABLE)) {
    const r = el.getBoundingClientRect();
    if (r.top < STRIP && r.bottom > 0 && r.width && r.height) {
      out.push([Math.floor(r.left - SPARE), Math.floor(r.top - SPARE), Math.ceil(r.right + SPARE), Math.ceil(r.bottom + SPARE)]);
    }
  }
  return out;
}

/** 等这一批都画完再量一次。seen：刚按第几次的样子画的。 */
export function measure(seen = n) {
  n = Math.max(n, seen);
  if (waiting) return;
  waiting = true;
  queueMicrotask(() => {
    waiting = false;
    const event = { t: 'clickable' as const, n, width: innerWidth, rects: rects() };
    const now = JSON.stringify(event);
    if (now !== told) { told = now; send(event); }
  });
}
