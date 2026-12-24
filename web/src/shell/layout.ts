/** 窗口的摆法：网页铺满整个窗口，各块在哪由 Qt 的布局算，这里只写成 CSS 变量（#chat、#side、#top 用它摆）。 */
import { again, cover, letGo } from '../composer/Cards';
import { send, type Op } from '../shared/bridge';
import type { Edges, FilePlace, ShellOp, TaskPlace } from '../protocol.gen';
import { measure } from './clickable';

export const isMine = (op: Op): op is ShellOp => op[0] === 'layout';

let chat: Edges | null = null;
let file: FilePlace | null = null;
let task: TaskPlace | null = null;
let side = 0;
let shown = true;
let seq = 0;                            // 第几次说的摆法

/** 边对齐到屏幕上的整个像素，取整和 Qt 摆控件时一样（左上角四舍五入，大小往上取）。缩放 150% 时边距常常落在
    半个像素上，不对齐的话里面的字和线整体偏一个像素、发虚，或者和 Qt 的面板之间露一条缝。
    size 是窗口多大（Qt 的整数像素），real 是网页实际多大（不是整数）。 */
export function snapped(e: Edges, size: [number, number], real: [number, number], ratio: number): Edges {
  const end = (from: number, to: number) => Math.round(from * ratio) + Math.ceil((to - from) * ratio - 1e-6);
  return {
    left: Math.round(e.left * ratio) / ratio, top: Math.round(e.top * ratio) / ratio,
    right: real[0] - end(e.left, size[0] - e.right) / ratio, bottom: real[1] - end(e.top, size[1] - e.bottom) / ratio,
  };
}

const css = (name: string, px: number) => document.documentElement.style.setProperty(name, `${px}px`);

function place() {
  if (!chat) return;
  const { width, height } = document.documentElement.getBoundingClientRect();
  const snap = (e: Edges) => snapped(e, [innerWidth, innerHeight], [width, height || innerHeight], devicePixelRatio || 1);
  for (const [edge, px] of Object.entries(snap(chat))) css(`--chat-${edge}`, px);
  if (file) {
    const e = snap({ left: file.width ? innerWidth - file.right - file.width : side, top: chat.top, right: file.right, bottom: 0 });
    css('--file-left', e.left);
    css('--file-right', e.right);
  }
  if (task) css('--task-left', snap({ left: innerWidth - task.width, top: chat.top, right: 0, bottom: 0 }).left);
  const over = task?.over ? Math.max(0, task.width - chat.right) : 0;
  css('--chat-cover', over);            // 任务面板的浮层盖住对话区右边多宽：搜索那一条让到它左边
  cover(over > 0);
}

/** 画出来了告诉 Python 一声：它在新露出来的边上盖着底色等着（_FreshEdge），浮在面板上的 Qt 内容也等着挪（web_panels）。
    每一帧报一次，不能只报最后一次：一直拖着就一直没有「最后」。 */
let telling = false;
function tellPainted() {
  if (telling) return;
  telling = true;
  requestAnimationFrame(() => {
    telling = false;
    const event = { t: 'painted' as const, seq, width: innerWidth, height: innerHeight };
    requestAnimationFrame(() => send(event));
  });
}
addEventListener('resize', () => {
  place();                              // 窗口大小、屏幕缩放变了：重新取整（浏览器在画下一帧之前调它，不会错开）
  measure();
  tellPainted();
});

export function apply(batch: ShellOp[]) {
  const last = batch.at(-1);
  if (!last) return;
  const [, n, edges, show, sideWidth, buttons, said, filePlace, taskPlace] = last;
  [chat, side, seq, file, task] = [edges, sideWidth, said, filePlace, taskPlace];
  place();
  const panels = [document.getElementById('file'), document.getElementById('task')];
  if (panels[0]) panels[0].hidden = !file;
  if (panels[1]) { panels[1].hidden = !task; panels[1].classList.toggle('over', !!task?.over); }
  css('--side-width', side);
  css('--window-buttons', buttons);
  document.documentElement.classList.toggle('noside', !side);
  // 放大浏览器时对话区整块盖在 Qt 面板底下：里面的东西不许拿着键盘，不然打的字、按的 1 都落到看不见的地方
  document.getElementById('chat')?.toggleAttribute('inert', !show);
  if (!show) letGo();
  if (show && !shown) again();
  shown = show;
  measure(n);
  tellPainted();
}
