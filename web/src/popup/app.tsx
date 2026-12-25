/** 弹窗和菜单（盖在整页上面、可以叠），对话区底下那一行。*/
import { createRoot } from 'react-dom/client';
import { flushSync } from 'react-dom';
import { again, letGo } from '../composer/Cards';
import * as editor from '../composer/editor';
import { close as closeList } from '../composer/lists';
import { closeMenu } from '../composer/Menu';
import { toggleSearch } from '../messages/SearchBar';
import { release } from '../panels/held';
import { send, type Op } from '../shared/bridge';
import { createStore } from '../shared/store';
import { Config, Contain } from '../shared/ui';
import type { OuterOp, PopupView, Setup } from '../protocol.gen';
import { Dialog, type Note } from './Dialog';
import { deliver } from './Form';
import { FormBox } from './FormBox';
import { settled } from './keyboard';
import { MenuBox } from './Menu';
import { Picture, type Pic } from './Picture';
import { SettingsBox } from './Settings';

type Args<K extends OuterOp[0]> = Extract<OuterOp, [op: K, ...unknown[]]> extends [op: K, ...infer A] ? A : never;
interface Shown { view: PopupView; note: Note; pic?: Pic }

const store = createStore({ open: [] as Shown[], config: { css: {}, icons: {}, hint: '', hintAfter: 0, clockAfter: 0 } as Setup });
const foot = createStore({ project: '', tip: '', usage: '', usageTip: '' });

const does: { [K in OuterOp[0]]: (...args: Args<K>) => void } = {
  popup(view) {
    if (view.kind !== 'menu') { closeMenu(); closeList(); release(); }
    letGo();                            // 确认卡不再接快捷键
    store.set({ open: [...store.get().open, { view, note: { note: view.note ?? '', bad: false, ok: true } }] });
  },
  popupGone(id) {
    const left = store.get().open.filter(o => o.view.id !== id);
    if (left.length === store.get().open.length) return;
    store.set({ open: left });
    if (!left.length) again();          // 底下的确认卡又露出来：重新等半秒
  },
  popupNote: (id, note, bad, ok) => store.set({ open: store.get().open.map(o => (o.view.id === id ? { ...o, note: { note, bad, ok } } : o)) }),
  popupPicture: (id, src, width, height) => store.set({ open: store.get().open.map(o => (o.view.id === id ? { ...o, pic: { src, width, height } } : o)) }),
  fieldDo: editor.fieldDo,
  searchBar: toggleSearch,
  footer: (project, tip, usage, usageTip) => foot.set({ project, tip, usage, usageTip }),
  formSecret: (...news) => deliver(['formSecret', ...news]),
  formSet: (...news) => deliver(['formSet', ...news]),
  formBad: (...news) => deliver(['formBad', ...news]),
  settingsList: (...news) => deliver(['settingsList', ...news]),
  settingsUsage: (...news) => deliver(['settingsUsage', ...news]),
};

const BOXES = { dialog: Dialog, sheet: Dialog, settings: SettingsBox, form: FormBox };

export const isMine = (op: Op): op is OuterOp => op[0] in does;
export const configure = (config: Setup) => store.set({ config });

export function apply(batch: OuterOp[]) {
  for (const [name, ...args] of batch) {
    try {
      flushSync(() => (does[name] as (...a: unknown[]) => void)(...args));
    } catch (e) {
      console.error(`${name}: ${(e as Error).stack ?? e}`);
    }
  }
}

function Popups() {
  const { open, config } = store.use();
  const { settling } = settled.use();
  // 画不出来的当场算取消，不能让 Python 一直等、整页点不了
  return <Config value={config}>{open.map(({ view, note, pic }, i) => {
    if (view.kind === 'picture') return <Contain key={view.id} what="大图" watch={0} failed={() => send({ t: 'popupClose', id: view.id })}><Picture view={view} pic={pic} /></Contain>;
    const Box = BOXES[view.kind === 'menu' ? 'dialog' : view.kind];
    return <Contain key={view.id} what="这个弹窗" watch={0} failed={() => send({ t: 'popupClose', id: view.id })}>
      {view.kind === 'menu' ? <MenuBox view={view} />
        : <div className={`pscrim ${settling && i === open.length - 1 ? 'settling' : ''}`} onMouseDown={e => { if (e.target === e.currentTarget) e.preventDefault(); }}>
          <Box view={view} note={note} /></div>}
    </Contain>;
  })}</Config>;
}

function Foot() {
  const f = foot.use();
  if (!f.project) return null;
  return <div className="footline">
    <button type="button" title={f.tip} tabIndex={-1} aria-haspopup="menu" onMouseDown={e => e.preventDefault()} onClick={() => send({ t: 'projectMenu' })}>{f.project}</button>
    <span title={f.usageTip}>{f.usage}</span>
  </div>;
}

export function mount(popups: HTMLElement, footer: HTMLElement) {
  for (const [at, what, part] of [[popups, '弹窗', <Popups />], [footer, '底下那行', <Foot />]] as const) {
    const root = createRoot(at, { onUncaughtError: e => console.error(`${what}出错: ${(e as Error)?.stack ?? e}`) });
    flushSync(() => root.render(<Contain what={what} watch={0}>{part}</Contain>));
  }
}
