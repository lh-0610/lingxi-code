/** 对话内搜索那一条，浮在对话区右上角（外壳用；画在 Qt 窗口里时是 ui/search_overlay.py）。字、数、跳转都在网页里，Python 只说开和收。 */
import { flushSync } from 'react-dom';
import { focus as toInput, isComposing } from '../composer/editor';
import { createStore } from '../shared/store';
import { search } from './search';

const bar = createStore({ open: false, said: '' });
let came: Element | null = null;                        // 打开前键盘在哪，收起时还回去
let field: HTMLInputElement | null = null;

const say = (said: string) => { if (bar.get().said !== said) bar.set({ said }); };
/** 换了对话、改了要找的字：数的不作数了。 */
export const stale = () => say('');

export function closeSearch(): boolean {
  if (!bar.get().open) return false;
  const mine = !!field && document.activeElement?.closest('#finder') !== null;
  search('', false);
  flushSync(() => bar.set({ open: false, said: '' }));
  if (mine) {
    if (came instanceof HTMLElement && came !== document.body && came.isConnected) came.focus({ preventScroll: true });
    else toInput();
  }
  return true;
}

export function toggleSearch() {
  if (closeSearch() || document.getElementById('chat')?.hasAttribute('inert')) return;      // 对话区整块被盖住了：搜了也看不见
  came = document.activeElement;
  flushSync(() => bar.set({ open: true }));
  field?.focus({ preventScroll: true });
}

function go(back: boolean) {
  const got = search(field?.value.trim() ?? '', back);
  say(!got ? '' : got[1] ? `${got[0]} / ${got[1]}` : '没有');
}

/** F3、Shift+F3：开着时在哪儿按都跳。 */
export function nextHit(back: boolean): boolean {
  if (!bar.get().open) return false;
  go(back);
  return true;
}

const KEYS = [['上一个（Shift+Enter）', 'M4 10l4-4 4 4', () => go(true)], ['下一个（Enter）', 'M4 6l4 4 4-4', () => go(false)],
  ['关闭搜索（Esc）', 'M4 4l8 8M12 4l-8 8', closeSearch]] as const;

export function SearchBar() {
  const { open, said } = bar.use();
  if (!open) return null;
  return <div id="finder" role="search">
    <input ref={e => { field = e; }} type="text" placeholder="在对话中搜索" aria-label="在对话中搜索" autoComplete="off" spellCheck={false}
      onInput={() => { search('', false); stale(); }}
      onKeyDown={e => {
        if (e.key !== 'Enter' || isComposing(e.nativeEvent)) return;
        e.preventDefault();
        go(e.shiftKey);
      }} />
    <span role="status">{said}</span>
    {KEYS.map(([tip, path, act]) => (
      <button key={tip} type="button" title={tip} aria-label={tip.split('（')[0]} onMouseDown={e => e.preventDefault()} onClick={() => { act(); }}>
        <svg viewBox="0 0 16 16"><path d={path} /></svg></button>))}
  </div>;
}
