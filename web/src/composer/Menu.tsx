/** 底栏按钮的菜单：+、模型（和它的下一层）、模式。里面有什么由 Python 给，点了哪一项报回去。

    开着的时候键盘归它：数字键直接选，↑ ↓ 移动，Enter 选，Esc 收起；收起后焦点回到原来的地方。 */
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { createStore } from '../shared/store';
import { Icon } from '../shared/ui';
import type { MenuItem } from '../protocol.gen';
import { tell } from './editor';

export interface Menu { name: string; title: string; note: string; items: MenuItem[] }
export const menus = createStore<{ menu: Menu | null }>({ menu: null });
export const closeMenu = () => { if (menus.get().menu) menus.set({ menu: null }); };

let came: Element | null = null;        // 打开菜单前焦点在哪：换到下一层菜单时不重新记

export function MenuView({ menu }: { menu: Menu }) {
  const ref = useRef<HTMLDivElement>(null);
  const [at, setAt] = useState(-1);
  const rows = menu.items.filter(x => x.key);

  useLayoutEffect(() => {
    const el = ref.current!;
    if (!el.contains(document.activeElement)) came = document.activeElement;
    el.focus({ preventScroll: true });
    const left = el.getBoundingClientRect().left - (el.closest('#chat')?.getBoundingClientRect().left ?? 0);
    if (left < 8) el.style.transform = `translateX(${8 - left}px)`;        // 窄窗口里别顶出左边
    return () => { if (!menus.get().menu && came instanceof HTMLElement) came.focus({ preventScroll: true }); };
  }, []);
  useEffect(() => {
    const outside = (e: Event) => { if (!(e.target as Element).closest?.('.anchor')) closeMenu(); };
    addEventListener('mousedown', outside);
    addEventListener('blur', closeMenu);          // 点到网页外面去了
    return () => { removeEventListener('mousedown', outside); removeEventListener('blur', closeMenu); };
  }, []);

  const pick = (x: MenuItem | undefined) => {
    if (!x) return;
    closeMenu();
    tell({ t: 'pickMenu', key: x.key });
  };
  const key = (e: KeyboardEvent) => {
    if (e.ctrlKey || e.altKey || e.metaKey || /^F\d+$/.test(e.key)) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.key === 'Escape') closeMenu();
    else if (e.key === 'ArrowDown') setAt((at + 1) % rows.length);
    else if (e.key === 'ArrowUp') setAt((at <= 0 ? rows.length : at) - 1);
    else if (e.key === 'Enter' || e.key === ' ') pick(rows[at]);
    else if (/^[1-9]$/.test(e.key)) pick(rows.find(x => x.number === Number(e.key)));
  };
  return (
    <div ref={ref} className="pop menu" role="menu" tabIndex={-1} onKeyDown={key}>
      {menu.title && <div className="mtitle">{menu.title}</div>}
      {menu.note && <div className="mtitle note">{menu.note}</div>}
      {menu.items.map((x, i) => (x.key
        ? <div key={x.key} role="menuitem" className={`mrow ${rows[at] === x ? 'on' : ''}`} onMouseMove={() => setAt(rows.indexOf(x))} onClick={() => pick(x)}>
          {x.icon && <Icon name={x.icon} />}
          <span className="mtext"><span>{x.title}</span><small>{x.desc}</small></span>
          {x.checked && <span className="mcheck">✓</span>}
          {(x.number > 0 || x.more) && <span className="mnum">{x.more ? '›' : x.number}</span>}
        </div>
        : <hr key={`-${i}`} />))}
    </div>
  );
}
