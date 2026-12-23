/** 窗口的摆法：网页铺满整个窗口，各块在哪由 Qt 的布局算，这里只写成 CSS 变量（messages.css 的 #chat 用它摆）。 */
import type { Op } from '../shared/bridge';
import type { Edges, ShellOp } from '../protocol.gen';

export const isMine = (op: Op): op is ShellOp => op[0] === 'layout';

let chat: Edges | null = null;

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

function place() {
  if (!chat) return;
  const { width, height } = document.documentElement.getBoundingClientRect();
  const e = snapped(chat, [innerWidth, innerHeight], [width, height || innerHeight], devicePixelRatio || 1);
  for (const [side, px] of Object.entries(e)) document.documentElement.style.setProperty(`--chat-${side}`, `${px}px`);
}
addEventListener('resize', place);           // 窗口大小、屏幕缩放变了：重新取整（浏览器在画下一帧之前调它，不会错开）

export function apply(batch: ShellOp[]) {
  const last = batch.at(-1);
  if (last) { chat = last[1]; place(); }
}
