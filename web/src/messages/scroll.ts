/** 贴底跟随：停在底部就跟着内容往下，往上翻了就不动。滚动位置报给 Python（它据此露出「回到底部」）。 */
import { send } from '../shared/bridge';

const root = document.documentElement;
let follow = true;
let lastTop = 0;
let told = '';

const maxTop = () => Math.max(0, root.scrollHeight - innerHeight);
export function toEnd() { follow = true; scrollTo({ top: maxTop(), behavior: 'instant' }); }
/** 用户点了展开 / 收起，或者要定位到某处：停在原处，别被拽到底部。 */
export function hold() { follow = false; }
export function settle() {
  if (follow) toEnd();
  const now = `${Math.round(scrollY)}/${maxTop()}`;
  if (now !== told) { told = now; send({ t: 'scroll', v: Math.round(scrollY), max: maxTop() }); }
}

export function watchScroll(content: Element, onScroll: () => void) {
  addEventListener('scroll', () => {
    if (scrollY >= maxTop() - 40) follow = true;
    else if (scrollY < lastTop - 1) follow = false;
    lastTop = scrollY;
    onScroll();
    settleReport();
  }, { passive: true });
  new ResizeObserver(settle).observe(content);
  addEventListener('resize', settle);
}
function settleReport() {
  const was = follow;
  follow = false;                       // 正在滚：只报位置，不拽
  settle();
  follow = was;
}
