/** 输入区。只画、只报告「用户做了什么」：能不能发、要不要排队、列表里有什么，都由 Python 定。 */
import { useLayoutEffect, useRef, type MouseEvent, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { flushSync } from 'react-dom';
import { send, type Op } from '../shared/bridge';
import { createStore } from '../shared/store';
import { Config, Contain, Icon } from '../shared/ui';
import type { Attachment, CardOp, ComposerOp, MenuItem, QueueView, QuoteItem, Setup } from '../protocol.gen';
import { Images, Quotes } from './Attachments';
import { Cards, letGo, waitCards } from './Cards';
import * as editor from './editor';
import { InputBox } from './InputBox';
import { close, gotCommands, gotFiles, pickedFile } from './lists';
import { closeMenu, menus, MenuView } from './Menu';
import { Queue } from './Queue';

type SendState = Extract<ComposerOp, [op: 'sendButton', ...unknown[]]>[1];
type MenuName = Extract<ComposerOp, [op: 'openMenu', ...unknown[]]>[1];
type Mine = ComposerOp | CardOp;
type Args<K extends Mine[0]> = Extract<Mine, [op: K, ...unknown[]]> extends [op: K, ...infer A] ? A : never;

const store = createStore({
  on: false, placeholder: '',
  config: { css: {}, icons: {}, hint: '', hintAfter: 0, clockAfter: 0 } as Setup,
  quotes: [] as QuoteItem[], full: false, images: [] as Attachment[], queue: null as QueueView | null,
  send: { state: 'disabled' as SendState, tip: '发送' },
  plus: { enabled: true, tip: '' }, model: { text: '', tip: '' }, mode: { text: '', tip: '', warn: false },
});

const does: { [K in Mine[0]]: (...args: Args<K>) => void } = {
  composer: placeholder => store.set({ on: true, placeholder }),
  draft: (n, text, was) => { if (text) letGo(); editor.setDraft(n, text, was); },
  insert: editor.insert,
  focusInput: () => { letGo(); editor.focus(); },            // 窗口把键盘交给输入框：之后的键是给它的，不是给卡的
  quotes: (quotes, full) => store.set({ quotes, full }),
  images: images => store.set({ images }),
  sendButton: (state, tip) => store.set({ send: { state, tip } }),
  plusButton: (enabled, tip) => store.set({ plus: { enabled, tip } }),
  modelButton: (text, tip) => store.set({ model: { text, tip } }),
  modeButton: (text, tip, warn) => store.set({ mode: { text, tip, warn } }),
  openMenu: (name: MenuName, title: string, note: string, items: MenuItem[]) => { close(); menus.set({ menu: { name, title, note, items } }); },
  commands: gotCommands,
  files: gotFiles,
  pickedFile: path => { editor.picked(path); pickedFile(path); },
  queue: queue => store.set({ queue }),
  waitCards,
};

/** 引用卡满了，这一段又不在里面：加不进去。 */
export const quotesFull = (text: string) => store.get().full && !store.get().quotes.some(q => q.text === text);

export const isMine = (op: Op): op is Mine => op[0] in does;
/** 图标和消息区同一份（setup 带来的）。 */
export const configure = (config: Setup) => store.set({ config });

export function apply(batch: Mine[]) {
  for (const [name, ...args] of batch) {
    try {
      flushSync(() => (does[name] as (...a: unknown[]) => void)(...args));
    } catch (e) {
      console.error(`${name}: ${(e as Error).stack ?? e}`);        // 一条坏了不连累后面的
    }
  }
}

/** 点按钮不拿走输入框的焦点：焦点留在按钮上的话，之后按空格会再点它一次（运行中就是误停）。 */
const keepFocus = (e: MouseEvent) => e.preventDefault();

const ARROW = <svg viewBox="0 0 30 30" fill="currentColor"><path d="M15 4 6 15h6v11h6V15h6z" /></svg>;
const STOP = <svg viewBox="0 0 30 30" fill="currentColor"><rect x="8" y="8" width="14" height="14" rx="3" /></svg>;

function SendButton({ state, tip }: { state: SendState; tip: string }) {
  return (
    <button type="button" id="send" className={state} title={tip} aria-label={state === 'stop' ? '停止' : '发送'}
      disabled={state === 'disabled'} tabIndex={-1} onMouseDown={keepFocus} onClick={() => editor.tell({ t: 'sendClick' })}>
      {state === 'stop' ? STOP : ARROW}
    </button>
  );
}

/** 点了弹菜单的按钮；菜单贴着它往上弹，再点一次收起。owns：这几种菜单都算它的。 */
function MenuButton({ id, owns, tip, disabled, side, children }: { id: string; owns: MenuName[]; tip: string; disabled?: boolean; side: string; children: ReactNode }) {
  const { menu } = menus.use();
  const mine = menu && owns.includes(menu.name as MenuName) ? menu : null;
  return (
    <span className={`anchor ${side}`}>
      {mine && <MenuView key={mine.name} menu={mine} />}
      <button type="button" id={id} title={tip} aria-label={tip} disabled={disabled} tabIndex={-1} aria-haspopup="menu" aria-expanded={!!mine}
        onMouseDown={keepFocus} onClick={() => (mine ? closeMenu() : editor.tell({ t: 'askMenu', name: owns[0]! }))}>{children}</button>
    </span>
  );
}

function Composer() {
  const s = store.use();
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!ref.current) return;
    let told = -1;
    const sizes = new ResizeObserver(([e]) => {
      const h = Math.round(e!.target.getBoundingClientRect().height);
      if (h === told) return;
      told = h;
      document.documentElement.style.setProperty('--composer-height', `${h}px`);
      send({ t: 'composerHeight', h });
    });
    sizes.observe(ref.current);
    return () => sizes.disconnect();
  }, [s.on]);
  useLayoutEffect(() => {
    const outside = (e: Event) => { if (!(e.target as Element).closest?.('.frame')) close(); };
    addEventListener('mousedown', outside);
    return () => removeEventListener('mousedown', outside);
  }, []);
  if (!s.on) return null;
  return (
    <Config value={s.config}>
      <div ref={ref} className="composer">
        {s.queue && <Contain what="排队面板" watch={s.queue}><Queue view={s.queue} /></Contain>}
        <Cards />
        <div className="frame">
          <Quotes items={s.quotes} />
          <Images items={s.images} />
          <InputBox placeholder={s.placeholder} />
          <div className="tools">
            <MenuButton id="plus" owns={['plus']} tip={s.plus.tip} disabled={!s.plus.enabled} side="left"><Icon name="plus_lucide.svg" /></MenuButton>
            <span className="gap" />
            <MenuButton id="model" owns={['model', 'effort', 'more']} tip={s.model.tip} side="right"><span>{s.model.text}</span></MenuButton>
            {s.mode.text && <MenuButton id="mode" owns={['mode']} tip={s.mode.tip} side="right"><span className={s.mode.warn ? 'warn' : ''}>{s.mode.text}</span></MenuButton>}
            <SendButton {...s.send} />
          </div>
        </div>
      </div>
    </Config>
  );
}

export function mount(at: HTMLElement) {
  const root = createRoot(at, { onUncaughtError: e => console.error(`输入区出错: ${(e as Error)?.stack ?? e}`) });
  // 当场画好再返回：不然第一批操作到的时候输入框还没有，页面崩了重来时草稿就填不回去
  flushSync(() => root.render(<Contain what="输入区" watch={0}><Composer /></Contain>));
}
