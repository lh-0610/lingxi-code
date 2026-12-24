/** 右键菜单、「⋯」菜单、角色和项目菜单。里面有什么由 Python 给，点了哪一项报编号。鼠标停在哪项、方向键走到哪项，焦点就在哪项。 */
import { useEffect, useLayoutEffect, useRef, type MouseEvent } from 'react';
import { focus as idle } from '../composer/editor';
import { send } from '../shared/bridge';
import { Icon } from '../shared/ui';
import type { PopupView } from '../protocol.gen';
import { opened } from './keyboard';

const EDGE = 8;

/** 摆在哪：往右下弹，放不下就翻到左边、上边；还放不下就贴着窗口边，里面滚。right：右上角对着 (x, y)。 */
export function place(x: number, y: number, right: boolean, w: number, h: number, width: number, height: number): [number, number] {
  const left = right ? x - w : x + w + EDGE > width ? x - w : x;
  const up = y + h + EDGE > height ? y - h : y;
  return [Math.max(EDGE, Math.min(left, width - w - EDGE)), Math.max(EDGE, Math.min(up < EDGE ? height - h - EDGE : up, height - h - EDGE))];
}

export function MenuBox({ view: v }: { view: PopupView }) {
  const ref = useRef<HTMLDivElement>(null);
  const { id, items = [], x = 0, y = 0, right = false } = v;
  const close = () => send({ t: 'popupClose', id });
  useLayoutEffect(() => {
    const el = ref.current!, r = el.getBoundingClientRect();
    const [left, top] = place(x, y, right, r.width, r.height, innerWidth, innerHeight);
    el.style.left = `${left}px`;
    el.style.top = `${top}px`;
    send({ t: 'popupDrawn', id });
    return opened({ id, el, menu: true, danger: false, text: () => '', first: () => el }, idle);
  }, []);
  useEffect(() => {
    for (const kind of ['blur', 'resize']) addEventListener(kind, close);          // 点到窗口外面去了、窗口变了大小
    return () => { for (const kind of ['blur', 'resize']) removeEventListener(kind, close); };
  }, []);
  /** 在菜单外面点右键：收起这个，在那儿再弹一个。 */
  const again = (e: MouseEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    if (ref.current!.contains(e.target as Node)) return;
    const { clientX, clientY, currentTarget: back } = e;
    back.style.pointerEvents = 'none';
    document.elementFromPoint(clientX, clientY)?.dispatchEvent(new globalThis.MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX, clientY, button: 2 }));
  };
  const outside = (e: MouseEvent) => {
    e.preventDefault();
    if (!ref.current!.contains(e.target as Node)) close();
  };
  return <div className="pback" onMouseDown={outside} onContextMenu={again}>
    <div ref={ref} className="pmenu" role="menu" tabIndex={-1}>
      {items.map((m, i) => (m.key
        ? <div key={m.key} role={m.checked ? 'menuitemcheckbox' : 'menuitem'} aria-checked={m.checked || undefined} aria-disabled={!m.enabled || undefined} tabIndex={-1}
          title={m.tip || undefined} className={m.danger ? 'danger' : ''} onMouseMove={e => { if (m.enabled) e.currentTarget.focus({ preventScroll: true }); }}
          onClick={() => { if (m.enabled) send({ t: 'popupPress', id, key: m.key, text: '' }); }}>
          {m.icon ? <Icon name={m.icon} /> : items.some(o => o.icon) && <span className="ic" />}
          <span className="pitem">{m.text}</span>{m.checked && <span className="pcheck">✓</span>}{m.shortcut && <kbd>{m.shortcut}</kbd>}
        </div>
        : <hr key={`-${i}`} />))}
    </div>
  </div>;
}
