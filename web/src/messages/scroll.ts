/** 贴底跟随：停在底部就跟着内容往下，往上翻了就不动。
    滚的是消息外面那个盒子（#scroll），不是整页：输入区在它下面，不跟着滚，也不占滚动条。 */

export let box: HTMLElement;
let follow = true;
let lastTop = 0;
let away = false;                       // 离底部有一段了：露出「回到底部」
let ours = NaN;                          // 程序自己刚滚到的地方：贴底跟着内容走，不是用户在滚
let gliding = false;                    // 正滑去某处：路上在底部不算用户回到了底部
const awayWatchers = new Set<() => void>();
export const awayFromEnd = () => away;
export const watchAway = (f: () => void) => { awayWatchers.add(f); return () => { awayWatchers.delete(f); }; };

const maxTop = () => Math.max(0, box.scrollHeight - box.clientHeight);
export function toEnd() { follow = true; gliding = false; const was = box.scrollTop; box.scrollTop = maxTop(); lastTop = box.scrollTop; if (lastTop !== was) ours = lastTop; }
/** 用户点了展开 / 收起，或者要定位到某处：停在原处，别被拽到底部。 */
export function hold() { follow = false; }
/** 滑到某处。停在底部时上面刚展开一截，浏览器会先把位置挪到新的底部：那一下当成「回到底部」的话，马上又被拽回去，等于没跳。 */
export function glide(top: number) { hold(); gliding = true; box.scrollTo({ top, behavior: 'smooth' }); }
export function settle() {
  // 滚动事件要等下一帧才到，新内容可能先到：用户刚往上滚的那一下还没人看过。不先看一眼，这里就把他拽回底部了，
  // 那一下还会被当成程序自己滚的（ours），选字的小框也不收。判断和滚动事件里的一样：离底部 40 以内的还算跟着
  if (follow && box.scrollTop < lastTop - 1 && box.scrollTop < maxTop() - 40) follow = false;
  if (follow) toEnd();
  if (away !== box.scrollTop < maxTop() - 30) { away = !away; awayWatchers.forEach(f => f()); }
}

/** onScroll：用户自己滚了。 */
export function watchScroll(content: HTMLElement, onScroll: () => void) {
  box = content.parentElement!;
  box.addEventListener('scroll', () => {
    if (gliding) follow = false;
    else if (box.scrollTop >= maxTop() - 40) follow = true;
    else if (box.scrollTop < lastTop - 1) follow = false;
    lastTop = box.scrollTop;
    if (!(Math.abs(box.scrollTop - ours) <= 1)) onScroll();
    ours = NaN;
    settleReport();
  }, { passive: true });
  box.addEventListener('scrollend', () => { if (gliding) { gliding = false; follow = box.scrollTop >= maxTop() - 40; } });
  const sizes = new ResizeObserver(settle);
  sizes.observe(content);
  sizes.observe(box);                   // 输入区长高、确认卡出来：盒子矮了，也要接着贴底
}
function settleReport() {
  const was = follow;
  follow = false;                       // 正在滚：只报位置，不拽
  settle();
  follow = was;
}
