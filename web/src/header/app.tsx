/** 顶栏：侧栏开关在左，其余靠右。每个按钮什么样由 Python 算好（control/header_view.py），这里只画、只报点了哪个。
    最右边让出来给 Qt 的窗口按钮；空白处能拖窗口，见 shell/clickable.ts。 */
import { type MouseEvent } from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import type { HeaderButton, HeaderOp, Setup } from '../protocol.gen';
import { send, type Op } from '../shared/bridge';
import { createStore } from '../shared/store';
import { Config, Contain, Icon } from '../shared/ui';
import { measure } from '../shell/clickable';

const store = createStore({ config: { css: {}, icons: {}, hint: '', hintAfter: 0, clockAfter: 0 } as Setup, scene: 0, buttons: [] as HeaderButton[] });

export const isMine = (op: Op): op is HeaderOp => op[0] === 'header';
export const configure = (config: Setup) => store.set({ config });

export function apply(batch: HeaderOp[]) {
  const last = batch.at(-1);
  if (!last) return;
  const [, n, scene, buttons] = last;
  flushSync(() => store.set({ scene, buttons }));
  measure(n);
}

function Header() {
  const s = store.use();
  const click = (key: HeaderButton['key']) => (e: MouseEvent) => {
    const r = e.currentTarget.getBoundingClientRect();
    send({ t: 'headerClick', scene: s.scene, key, x: Math.round(r.left), y: Math.round(r.bottom) });
  };
  return (
    <Config value={s.config}><div className="bar">
      {s.buttons.map(b => (
        <button key={b.key} type="button" id={`h-${b.key}`} title={b.tip} aria-label={b.text || b.tip.split(/[：（\n]/)[0]} aria-pressed={b.on} disabled={!b.enabled}
          className={['undo', 'isolation', 'role'].includes(b.key) ? 'ghost' : ''} onMouseDown={e => e.preventDefault()} onClick={click(b.key)}>
          <Icon name={b.icon} />{b.text && <span>{b.text}</span>}
        </button>
      ))}
    </div></Config>
  );
}

export function mount(at: HTMLElement) {
  const root = createRoot(at, { onUncaughtError: e => console.error(`顶栏出错: ${(e as Error)?.stack ?? e}`) });
  flushSync(() => root.render(<Contain what="顶栏" watch={0}><Header /></Contain>));
}
