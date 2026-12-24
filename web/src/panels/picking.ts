/** 在正文里拖着选字，自己接管：鼠标滑到外面（往左滑进对话那边很常见）时选到离它最近的那个字，上下左右出去就跟着滚，和 Qt 版一样。
    浏览器自己的做法是一出正文就选到文件末尾，或者把对话里的字也选进来（实测）。双击拖着一个词一个词地选还归浏览器。 */
const FAST = 40;                        // 一帧最多滚多少

let box: HTMLElement | null = null;
let x = 0, y = 0, frame = 0;
let end: { offsetNode: Node; offset: number } | null = null;      // 选到了哪个字

const beyond = (v: number, low: number, high: number) => (v < low ? v - low : v > high ? v - high : 0);
const within = (v: number, low: number, high: number) => Math.max(low, Math.min(v, Math.max(low, high)));

function extend(roll = true): boolean {
  const all = box!.getBoundingClientRect(), left = all.left + box!.clientLeft, top = all.top + box!.clientTop;
  const right = left + box!.clientWidth, bottom = top + box!.clientHeight, rows = box!.firstElementChild!.getBoundingClientRect();
  const dx = beyond(x, left, right), dy = beyond(y, top, bottom);
  if (roll && (dx || dy)) box!.scrollBy(within(dx / 4, -FAST, FAST), within(dy / 4, -FAST, FAST));
  const at = document.caretPositionFromPoint(within(x, left + 1, right - 2), within(y, Math.max(top, rows.top) + 1, Math.min(bottom, rows.bottom) - 2));
  if (at && box!.contains(at.offsetNode)) { end = at; getSelection()!.extend(at.offsetNode, at.offset); }
  return !!(dx || dy);
}

function follow() {                     // 停在外面不动也接着滚
  frame = box && extend() ? requestAnimationFrame(follow) : 0;
}

const move = (e: MouseEvent) => {
  if (!box) return;
  if (!(e.buttons & 1)) { stop(); return; }       // 松手那一下没收到（切去了别的窗口）
  e.preventDefault();                   // 浏览器自己那套不许动
  [x, y] = [e.clientX, e.clientY];
  if (!frame) follow();
};

function stop(e?: Event) {
  if (box && end && e instanceof MouseEvent) {          // 拖过才算：只点了一下的不管
    [x, y] = [e.clientX, e.clientY];
    extend(false);
  }
  const last = box && end;
  // 松手时浏览器还要按鼠标底下的东西再改一次选区（实测会跑到对话里去）：等它改完，定回原来那个字
  if (last) setTimeout(() => { if (last.offsetNode.isConnected) getSelection()!.extend(last.offsetNode, last.offset); });
  box = end = null;
  cancelAnimationFrame(frame);
  frame = 0;
}
addEventListener('mousemove', move, true);
addEventListener('mouseup', stop, true);
addEventListener('blur', stop);

/** 在 at 里按下了鼠标。双击、按着 Shift 点归浏览器；滚动条上不算。 */
export function startPicking(at: HTMLElement, e: MouseEvent) {
  const r = at.getBoundingClientRect();
  if (e.button === 0 && e.detail === 1 && !e.shiftKey && e.clientX < r.left + at.clientLeft + at.clientWidth && e.clientY < r.top + at.clientTop + at.clientHeight) box = at;
}
