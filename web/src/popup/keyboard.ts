/** 弹窗和菜单开着时键盘归谁。最上面那个说了算，底下的（输入框、确认卡、侧栏……）一个键也收不到。

    - **不抢正在打的字**：弹窗来的时候用户正在打字、正在选字，键盘先留在原来的框里，字照样打得进去，中文选字不被打断；
      回车不算（发不出去，也按不到弹窗的按钮）。停手两秒以后才把键盘拿过来，而且不停在哪个按钮上：回车、空格这时都
      不算，要点一下弹窗、或者按 Tab 走过去才算。用户自己点出来的（之后没再打过字）马上就拿。
    - **刚露出来的半秒里，点击、回车、空格都不算**，还在按就重新等。Esc 和 × 只会取消，随时都算。
    - 收起以后焦点回到原来的地方。
    - 窗口收在托盘里、最小化过又露出来：重新等半秒，而且像打字时来的那样，不停在哪个按钮上。 */
import { send } from '../shared/bridge';
import { createStore } from '../shared/store';

export const SETTLE_MS = 500;
const RECENT_MS = 2000;
const LOOK_MS = 200;

/** 开着的一个。waiting：还没拿键盘；soft：打字时来的，拿了键盘、没停在按钮上。 */
interface Open {
  id: string;
  el: HTMLElement;
  menu: boolean;
  danger: boolean;
  first: () => HTMLElement | null;      // 一拿到键盘，焦点放哪
  text: () => string;                   // 框里现在的字
  enter?: (on: string) => void;         // 按了回车由它自己来（表单），on 是焦点所在的按钮
  state: 'waiting' | 'soft' | 'on';
  came: Element | null;                 // 之前焦点在哪
}

const stack: Open[] = [];
export const settled = createStore({ settling: false });
let settledAt = 0;
let early = false;                      // 按下鼠标时还没到时候：松开时到了也不算
let timer: ReturnType<typeof setTimeout> | undefined;

const top = () => stack.at(-1);
export const isOpen = () => stack.length > 0;
const settling = () => performance.now() < settledAt;
function settle() {
  settledAt = performance.now() + SETTLE_MS;
  clearTimeout(timer);
  timer = setTimeout(() => settled.set({ settling: false }), SETTLE_MS);
  if (!settled.get().settling) settled.set({ settling: true });
}

type Field = HTMLInputElement | HTMLTextAreaElement;
const isField = (e: EventTarget | null): e is Field => e instanceof HTMLInputElement || e instanceof HTMLTextAreaElement;
const isPick = (e: EventTarget | null) => e instanceof HTMLSelectElement;

// ── 用户是不是正在打字 ──
let keyAt = -Infinity;
let choosing = false;                   // 正在选字
const typing = () => choosing || performance.now() - keyAt < RECENT_MS;
/** 在弹窗里按过了（回车、Esc、点了按钮）：打字打完了，紧接着来的弹窗可以马上拿键盘。 */
const rest = () => { keyAt = -Infinity; };
addEventListener('pointerdown', rest, true);
addEventListener('compositionstart', () => { choosing = true; }, true);
addEventListener('compositionend', () => { choosing = false; }, true);
/** 外壳里：键盘在侧栏浏览器的网页里，那边的按键这一页看不见，由外壳说。 */
let away = false;                       // 键盘还在那边：这一页没再按过、点过
addEventListener('lx-elsewhere', () => { keyAt = performance.now(); away = true; });
for (const kind of ['pointerdown', 'keydown']) addEventListener(kind, () => { away = false; }, true);
/** 侧栏浏览器的网页弹了框，键盘能不能给它：本来就在那边（或者哪儿都不在）、又停手了才给；用户在输入框里就不动。 */
export function canGiveToSite(): boolean {
  const at = document.activeElement;
  return !typing() && !isOpen() && (away || !at || at === document.body || !!at.closest('#file'));
}

// ── 开、收 ──

let look: ReturnType<typeof setTimeout> | undefined;
/** 等用户停手。 */
function wait(p: Open) {
  clearTimeout(look);
  look = setTimeout(() => {
    if (top() !== p || p.state !== 'waiting') return;
    if (typing()) wait(p);
    else take(p, true);
  }, LOOK_MS);
}

function take(p: Open, soft: boolean) {
  if (p.state === 'waiting') p.came = document.activeElement;
  p.state = soft ? 'soft' : 'on';
  const at = soft ? p.el : p.first() ?? p.el;
  at.focus({ preventScroll: true });
  if (at instanceof HTMLInputElement) at.select();
  else if (at instanceof HTMLTextAreaElement) at.setSelectionRange(at.value.length, at.value.length);
}

/** 画出来了。返回收起时要叫的。idle：键盘没处可还时给谁。 */
export function opened(given: Omit<Open, 'state' | 'came'>, idle: () => void): () => void {
  const p: Open = { ...given, state: 'waiting', came: document.activeElement };
  stack.push(p);
  settle();
  if (!p.menu && typing()) wait(p);
  else take(p, document.hidden);
  return () => {
    const mine = top() === p;
    stack.splice(stack.indexOf(p), 1);
    const next = top();
    // 不在最上面的先没了：上面那个收起时，焦点该回到它原来要回的地方
    if (!mine) { for (const q of stack) if (q.came && p.el.contains(q.came)) q.came = p.came; return; }
    if (next) settle();                 // 底下那个又露出来，按钮刚出现在鼠标底下
    if (next?.state === 'waiting') wait(next);
    if (p.state === 'waiting') return;  // 键盘一直没拿过
    if (p.came instanceof HTMLElement && p.came !== document.body && p.came.isConnected) p.came.focus({ preventScroll: true });
    else if (next) next.el.focus({ preventScroll: true });
    else idle();
  };
}

// ── 鼠标 ──

/** 在弹窗上按下了鼠标：键盘归它。 */
export function pointed(id: string) {
  const p = top();
  if (p?.id !== id) return;
  early = settling();
  if (p.state !== 'on') take(p, false);
}

/** 按钮上真点了一下，算不算数。 */
export function counts(id: string): boolean {
  const ok = top()?.id === id && !early && !settling();
  early = false;
  if (ok) rest();
  return ok;
}

// ── 键盘 ──

const stops = (el: HTMLElement) => [...el.querySelectorAll<HTMLElement>('button, input, select, textarea, [tabindex="0"]')]
  .filter(x => x.tabIndex >= 0 && !(x as HTMLButtonElement).disabled && !x.closest('[hidden]') && !(x instanceof HTMLInputElement && x.type === 'radio' && !x.checked));

function step(p: Open, by: number) {
  const all = stops(p.el), at = all.indexOf(document.activeElement as HTMLElement);
  p.state = 'on';
  all[at < 0 ? (by > 0 ? 0 : all.length - 1) : (at + by + all.length) % all.length]?.focus();
}

function walk(p: Open, key: string) {
  const all = [...p.el.querySelectorAll<HTMLElement>('[role^=menuitem]:not([aria-disabled=true])')], at = all.indexOf(document.activeElement as HTMLElement);
  const to = key === 'Home' ? 0 : key === 'End' ? all.length - 1 : key === 'ArrowDown' ? (at + 1) % all.length : (at <= 0 ? all.length : at) - 1;
  all[to]?.focus();
}

/** 归弹窗管、不往下走的键：返回 true。 */
function takes(p: Open, e: globalThis.KeyboardEvent): boolean {
  const { key, target } = e, combo = e.ctrlKey || e.altKey || e.metaKey;
  if (e.isComposing || e.keyCode === 229) return p.state !== 'waiting' && !p.el.contains(target as Node);
  if (key === 'Escape') {
    if (e.repeat || (settling() && p.state !== 'on')) return true;       // 打着字时来的：刚好按到的 Esc 不是冲着它的
    if (p.state !== 'waiting') rest();
    send({ t: 'popupClose', id: p.id });
    return true;
  }
  if (p.state === 'waiting') {
    if (key === 'Tab') { take(p, true); step(p, 1); }
    return key === 'Enter' || key === 'Tab';
  }
  if (!p.el.contains(target as Node)) { p.el.focus({ preventScroll: true }); return true; }
  if (p.menu) {
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key)) walk(p, key);
    else if ((key === 'Enter' || key === ' ') && !e.repeat) (document.activeElement as HTMLElement).click();
    else if (key === 'Tab') send({ t: 'popupClose', id: p.id });
    return true;
  }
  if (key === 'Tab') { step(p, e.shiftKey ? -1 : 1); return true; }
  const button = target instanceof HTMLButtonElement ? target : null;
  if (key === 'Enter') {
    if (target instanceof HTMLTextAreaElement && !(e.ctrlKey || e.metaKey)) return false;            // 多行：回车换行
    if (button && !button.dataset.key && !p.danger) { early = false; return e.repeat; }              // 「复制」「编辑」：就是按它
    if (e.repeat) return true;
    if (settling()) settle();
    else if (p.state === 'on') {
      const on = button?.dataset.key ?? '';
      rest();
      if (p.enter) p.enter(on); else send({ t: 'popupEnter', id: p.id, on, text: p.text() });
    }
    return true;
  }
  if (combo || isField(target) || isPick(target) || key.length !== 1) return false;
  if (key !== ' ') settle();                                    // 在打字、没看见弹窗：接着等，后面跟着的空格、回车不算
  else if (settling()) settle();
  else { early = false; return !button || e.repeat; }           // 空格按焦点所在的按钮，浏览器自己会点它
  return true;
}

addEventListener('keydown', e => {
  if (isField(e.target)) keyAt = performance.now();
  if (e.keyCode !== 229) choosing = e.isComposing;              // 哪次没等到「选字结束」也不会一直算在选
  const p = top();
  if (!p) return;
  if (takes(p, e)) e.preventDefault();
  else if (p.state === 'waiting') return;                       // 接着打字：该怎样还怎样
  e.stopImmediatePropagation();
}, true);

document.addEventListener('visibilitychange', () => {
  const p = top();
  if (!p) return;
  if (!document.hidden) settle();
  else if (p.state === 'on' && !isField(document.activeElement)) take(p, true);
});

/** 别处的程序把焦点拿走了（确认卡收起、窗口说「键盘给输入框」）：拿回来。 */
addEventListener('focusin', e => {
  const p = top();
  if (p && p.state !== 'waiting' && !p.el.contains(e.target as Node)) p.el.focus({ preventScroll: true });
}, true);
