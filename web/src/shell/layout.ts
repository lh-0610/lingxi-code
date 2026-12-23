/** 窗口的摆法：网页铺满整个窗口，各块在哪由 Qt 的布局算，这里只写成 CSS 变量（#chat、#side、#top 用它摆）。 */
import { again } from '../composer/Cards';
import { send, type Op } from '../shared/bridge';
import type { Edges, ShellOp } from '../protocol.gen';
import { measure } from './clickable';

export const isMine = (op: Op): op is ShellOp => op[0] === 'layout';

let chat: Edges | null = null;
let shown = true;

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
  const e = snapped(chat, [innerWidth, innerHeight], [width, height || innerHeight], devicePixelRatio || 1);
  for (const [side, px] of Object.entries(e)) css(`--chat-${side}`, px);
}
let telling = 0;
addEventListener('resize', () => {
  place();                              // 窗口大小、屏幕缩放变了：重新取整（浏览器在画下一帧之前调它，不会错开）
  measure();
  // 画出来了告诉 Python 一声：它在新露出来的边上盖着底色等着（web_message_view._FreshEdge）
  cancelAnimationFrame(telling);
  telling = requestAnimationFrame(() => { telling = requestAnimationFrame(() => send({ t: 'painted', width: innerWidth, height: innerHeight })); });
});

export function apply(batch: ShellOp[]) {
  const last = batch.at(-1);
  if (!last) return;
  const [, n, edges, show, side, buttons] = last;
  chat = edges;
  place();
  css('--side-width', side);
  css('--window-buttons', buttons);
  document.documentElement.classList.toggle('noside', !side);
  // 放大浏览器时对话区整块盖在 Qt 面板底下：里面的东西不许拿着键盘，不然打的字、按的 1 都落到看不见的地方
  document.getElementById('chat')?.toggleAttribute('inert', !show);
  if (show && !shown) again();
  shown = show;
  measure(n);
}
