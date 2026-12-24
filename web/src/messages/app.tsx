/** 把一批批操作变成画面。改内容的操作攒着一起画；滚动、搜索、定位这类要看着画面做的，先把前面的画出来再做。 */
import { Fragment, useSyncExternalStore } from 'react';
import { createRoot } from 'react-dom/client';
import { flushSync } from 'react-dom';
import { configure, isMine as isComposers } from '../composer/app';
import { configure as configureHeader, isMine as isHeaders } from '../header/app';
import { isMine as isShells } from '../shell/layout';
import { configure as configurePanels, isMine as isPanels } from '../panels/app';
import { configure as configurePopups, isMine as isOuters } from '../popup/app';
import { configure as configureSide, isMine as isSides } from '../side/app';
import { send, type Op } from '../shared/bridge';
import { Config, Contain } from '../shared/ui';
import { RoundView } from './Round';
import { settle, toEnd, watchScroll } from './scroll';
import { ToBottom } from './ToBottom';
import { Welcome } from './Welcome';
import { forget, search, toStep } from './search';
import { SearchBar, stale } from './SearchBar';
import { hideBar, picked, SelectionBar } from './SelectionBar';
import { EMPTY, reduce, type State } from './state';
import { paintLines } from './timeline';
import type { PageOp, Setup } from './types';

interface Store { content: State; config: Setup }
let store: Store = { content: EMPTY, config: { css: {}, icons: {}, hint: '', hintAfter: 30, clockAfter: 2 } };
const listeners = new Set<() => void>();
const subscribe = (f: () => void) => { listeners.add(f); return () => { listeners.delete(f); }; };

function commit(next: Store) {
  if (next !== store) {
    store = next;
    flushSync(() => listeners.forEach(f => f()));
  }
  paintLines();
}

function App() {
  const { content, config } = useSyncExternalStore(subscribe, () => store);
  return (
    <Config value={config}>
      {content.welcome && !content.rounds.length && <Welcome view={content.welcome} />}
      {content.rounds.map((r, i) => <Fragment key={r.id}>{i > 0 && <div className="sep" />}<Contain what="这一轮" watch={r}><RoundView round={r} /></Contain></Fragment>)}
    </Config>
  );
}

export const isMine = (op: Op): op is PageOp => !isComposers(op) && !isShells(op) && !isSides(op) && !isHeaders(op) && !isPanels(op) && !isOuters(op);

export function apply(batch: PageOp[]) {
  let next = store;
  const draw = () => { commit(next); next = store; };
  for (const op of batch) {
    try {
      switch (op[0]) {
        case 'setup':
          for (const [k, v] of Object.entries(op[1].css)) document.documentElement.style.setProperty(`--${k}`, v);
          next = { ...next, config: op[1] };
          configure(op[1]);
          configureSide(op[1]);
          configureHeader(op[1]);
          configurePanels(op[1]);
          configurePopups(op[1]);
          break;
        case 'toEnd': draw(); toEnd(); break;
        case 'toStep': draw(); toStep(op[1], op[2]); break;
        case 'find': {
          draw();
          const got = search(op[1], op[2]);
          if (got) send({ t: 'find', n: got[0], total: got[1] });
          break;
        }
        case 'selectBody': {
          draw();
          const body = document.querySelector(`#col [data-id="${CSS.escape(op[1])}"]`);
          if (body) getSelection()?.selectAllChildren(body);
          break;
        }
        default:
          if (op[0] === 'clear') { forget(); stale(); hideBar(); toEnd(); }
          next = { ...next, content: reduce(next.content, op, performance.now()) };
      }
    } catch (e) {
      console.error(`${op[0]}: ${(e as Error).stack ?? e}`);        // 一条坏了不连累后面的
    }
  }
  draw();
  settle();
}

export function mount(col: HTMLElement) {
  createRoot(col, { onUncaughtError: e => console.error(`画面出错: ${(e as Error)?.stack ?? e}`) }).render(<App />);
  const overlay = (col.closest('#chat') ?? document.body).appendChild(document.createElement('div'));
  createRoot(overlay).render(<><SearchBar /><SelectionBar /><ToBottom /></>);
  watchScroll(col, hideBar);

  addEventListener('click', e => {
    const a = (e.target as Element).closest?.('a[href]');
    if (!a) return;
    e.preventDefault();
    if (getSelection()?.isCollapsed) send({ t: 'link', href: a.getAttribute('href')! });
  });
  addEventListener('auxclick', e => { if ((e.target as Element).closest?.('a[href]')) e.preventDefault(); });
  addEventListener('dragstart', e => e.preventDefault());
  addEventListener('contextmenu', e => {
    e.preventDefault();
    if (!(e.target as Element).closest?.('#chat')) return;       // 侧栏和顶栏上的右键它们自己管，空白处什么都没有
    hideBar();
    const at = e.target as Element, a = at.closest?.('a[href]'), body = at.closest?.<HTMLElement>('.md');
    send({ t: 'menu', x: e.clientX, y: e.clientY, text: picked(), href: a?.getAttribute('href') ?? '', label: a?.textContent ?? '', body: body?.dataset.id ?? '' });
  });
}
