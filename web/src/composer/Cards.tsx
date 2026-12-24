/** 等用户点的卡：确认命令 / 改文件、提问、方案、钩子信任。写文件、跑命令之前的最后一道闸。

    只画、只报「哪张卡上点了哪一项」；给不给记住、算不算数由 Python 定。这里管的是别误点：
    - 用户正在打字就不抢键盘（busy），点一下卡才接快捷键；
    - 卡刚出来的半秒里，点击和按键都不算（settling），Esc 除外：正打着的 1、双击「允许」的第二下，都落不到它上面；
    - 按住不放的重复按键不算。

    新来的卡要键盘时，**焦点其实一直留在输入框里**，由输入框代它接快捷键（keyForCard）。焦点真挪到卡上的话，那里不是打字的
    地方，内核告诉系统「不要输入法」：接着打中文，第一个字母直接成了英文，这时才把焦点还回去已经晚了（实测，Qt 和 Electron 都是）。 */
import { useLayoutEffect, useRef, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react';
import { send } from '../shared/bridge';
import { Html } from '../shared/html';
import { isOpen } from '../popup/keyboard';
import { isReading } from '../shared/reading';
import { createStore } from '../shared/store';
import { Contain, Icon } from '../shared/ui';
import type { AskView, CardButton, CardEvent, WaitCard } from '../protocol.gen';
import * as editor from './editor';
import { menus } from './Menu';

type Press = Extract<CardEvent, { t: 'cardPress' }>['action'];

export const SETTLE_MS = 500;
const store = createStore({ cards: [] as WaitCard[], settling: false, keys: '' });       // keys：输入框正代哪张卡接快捷键
let settledAt = 0;                      // 在这之前的点击和按键都不算
let timer: ReturnType<typeof setTimeout> | undefined;
let early = false;                      // 按下鼠标时还没到时候：松开时到了也不算
let claim = '';                         // 这张新来的卡一画出来就把键盘给它

const settling = () => performance.now() < settledAt;
function settle() {
  settledAt = performance.now() + SETTLE_MS;
  clearTimeout(timer);
  timer = setTimeout(() => store.set({ settling: false }), SETTLE_MS);
  if (!store.get().settling) store.set({ settling: true });
}

/** 外壳的窗口收在托盘里、最小化了，没人看得见。画在 Qt 窗口里时照旧由 Qt 那边管。 */
const tucked = () => document.hidden && 'lxShell' in window;

/** 用户正忙着打字或挑菜单：键盘不能给刚弹出来的卡。只有闲着的空输入框才让。 */
function busy(): boolean {
  const at = document.activeElement;
  if (menus.get().menu || isOpen() || isReading()) return true;    // 弹窗盖着它；正在右边看文件：回车、1 不是给卡的
  if (at?.closest('#side, #top, #file, #task')) return true;        // 正用键盘在侧栏、顶栏、右侧面板里走：接下来的回车是给那儿的
  if (!(at instanceof HTMLInputElement || at instanceof HTMLTextAreaElement)) return false;
  return at.id !== 'input' || at.value !== '' || editor.typedRecently();
}

export function waitCards(cards: WaitCard[], keyboard: boolean) {
  const was = store.get().cards.map(c => c.id);
  const fresh = cards.filter(c => !was.includes(c.id));
  if (fresh.length || cards.length !== was.length) settle();       // 多了、少了，别的卡的按钮也会挪地方
  claim = keyboard && fresh.length && !covered && !tucked() && !busy() ? fresh.at(-1)!.id : '';
  store.set({ cards });
}

/** 焦点放回输入框，由它代这张卡接快捷键。 */
function lend(id: string) {
  editor.focus();
  store.set({ keys: id });
}

/** 不再代接：之后要点一下卡，快捷键才管用。 */
export function letGo() { if (store.get().keys) store.set({ keys: '' }); }

// 用户转去做别的了：在卡以外的地方按了鼠标、焦点去了别处、在输入框里选字或者进了字、翻起右边的文件来
addEventListener('pointerdown', e => { if (!(e.target as Element).closest?.(`.gate[data-id="${store.get().keys}"]`)) letGo(); }, true);
addEventListener('focusin', e => { if ((e.target as Element).id !== 'input') letGo(); }, true);
for (const kind of ['compositionstart', 'input', 'lx-elsewhere']) addEventListener(kind, letGo, true);        // 最后一个：键盘去了侧栏浏览器的网页里（外壳说的）
addEventListener('wheel', e => { if ((e.target as Element).closest?.('.fbody')) letGo(); }, { capture: true, passive: true });

/** 输入框里按了一个键，它正代哪张卡接着的话就归那张卡：返回 true，字不进输入框。
    给不给和卡刚来时同一套条件（busy），每按一个键重新看；不是这张卡的键，放它进输入框，从此不再代接。 */
export function keyForCard(e: globalThis.KeyboardEvent): boolean {
  const { cards, keys } = store.get();
  const c = cards.find(x => x.id === keys), el = c && document.querySelector<HTMLElement>(`.gate[data-id="${keys}"]`);
  if (!c || !el || e.ctrlKey || e.altKey || e.metaKey) return false;
  const run = editor.isComposing(e) || covered || busy() ? undefined : meaning(c, el, e.key, false);
  if (run === undefined) { letGo(); return false; }
  act(e, run);
  return true;
}

/** 任务面板的浮层压着对话区：卡可能整张看不见，键盘一律不给它（看得见的那截照样能点）。Esc 往外传，窗口拿它收起浮层。
    浮层收起后重新等半秒。 */
let covered = false;
export function cover(on: boolean) {
  if (on === covered) return;
  covered = on;
  const at = document.activeElement;
  if (on) letGo();
  if (on && at instanceof HTMLElement && at.closest('.gate')) at.blur();
  if (!on) again();
}

/** 对话区藏过（放大浏览器）又露出来，或者窗口收起过：回来那一刻也重新等半秒，按钮刚出现在鼠标底下。
    外壳的窗口收着、最小化的时候谁也不代接：回来以后要点一下卡，快捷键才归它。 */
export const again = () => { if (store.get().cards.length) settle(); };
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) again();
  else if (tucked()) {
    letGo();
    if (document.activeElement?.matches('.gate')) (document.activeElement as HTMLElement).blur();
  }
});

/** 一行字：意见、「其他」。选字期间不报，选定了才报；动作和字走同一条通道，先报的先到。 */
function Field({ cls, text, tip, say }: { cls: string; text: string; tip: string; say: (text: string) => void }) {
  return <input type="text" className={cls} defaultValue={text} placeholder={tip} aria-label={tip} spellCheck={false} autoComplete="off"
    onInput={e => { if (!(e.nativeEvent as InputEvent).isComposing) say(e.currentTarget.value); }}
    onCompositionEnd={e => say(e.currentTarget.value)} onContextMenu={editor.rightClick} />;
}

const Segments = ({ parts }: { parts: [string, string][] }) => <>{parts.map(([style, text], i) => (style ? <span key={i} className={`s-${style}`}>{text}</span> : text))}</>;

function Details({ card: c }: { card: WaitCard }) {
  const [head, ...rest] = (c.rewrite ?? '').split('\n');
  return (
    <div className={`cbody ${c.kind === 'edit' ? 'diff' : ''}`}>
      {c.rewrite && <><div className="crewrite">{head}</div><pre className="cwas">{rest.join('\n')}</pre></>}
      <pre className="ctext">{c.alert && <Icon name="triangle-alert.svg" cls="calert" />}<Segments parts={c.body ?? []} /></pre>
      {c.stdin && <><div className="cdim">交给它的输入：</div><pre className="cstdin">{c.stdin}</pre></>}
    </div>
  );
}

function Ask({ id, view: v }: { id: string; view: AskView }) {
  const mark = (n: number, on: boolean) => (v.multi ? <span className={`ck ${on ? 'on' : ''}`}>{on && <Icon name="check.svg" />}</span> : <span className={`num ${on ? 'on' : ''}`}>{n}</span>);
  return <>
    {v.tabs.length > 0 && <div className="atabs">{v.tabs.map((t, i) => (
      <Clickable key={i} cls={`atab ${t.state}`} run={() => send({ t: 'askGo', id, q: v.idx, to: i })}>{t.state === 'done' && <Icon name="check.svg" />}{t.text}</Clickable>))}</div>}
    <div className="aq">{v.question}{v.multi && <small>（可多选）</small>}</div>
    <div className="aopts">
      {v.options.map((o, k) => (
        <Clickable key={`${v.idx}.${k}`} cls={`aopt ${o.on ? 'on' : ''}`} pressed={o.on} run={() => send({ t: 'askPick', id, q: v.idx, k })}>
          {mark(k + 1, o.on)}
          <span className="alabel"><span>{o.label}{o.recommended && <em>推荐</em>}</span>{o.desc && <small>{o.desc}</small>}</span>
          {o.on && !v.multi && <Icon name="check.svg" cls="atick" />}
        </Clickable>
      ))}
      <div className={`aother ${v.other.trim() ? 'on' : ''}`}>
        {mark(v.options.length + 1, false)}
        <Field key={`${v.idx}.${v.rev}`} cls="cother" text={v.other} tip="其他：自己写" say={text => send({ t: 'askOther', id, rev: v.rev, text })} />
      </div>
    </div>
  </>;
}

/** 卡上能点的都走这里：不留焦点，还没到时候的不算。 */
function Clickable({ cls, tip, disabled, pressed, run, children }: { cls: string; tip?: string; disabled?: boolean; pressed?: boolean; run: () => void; children: ReactNode }) {
  const click = () => {
    const ok = !early && !settling();
    early = false;
    if (ok) run();
  };
  return <button type="button" className={cls} title={tip || undefined} disabled={disabled} aria-pressed={pressed} tabIndex={-1} onMouseDown={() => { early = settling(); }} onClick={click}>{children}</button>;
}

/** 这个键在这张卡（画在 el）上是什么；null：归这张卡管，但什么都不做；undefined：不归它管。 */
function meaning(c: WaitCard, el: HTMLElement, k: string, inField: boolean): (() => void) | null | undefined {
  const { id, ask } = c;
  const press = (action: Press) => () => send({ t: 'cardPress', id, action });
  const confirm = c.kind === 'command' || c.kind === 'edit';
  if (k === 'Escape') {
    if (inField && !confirm) return () => el.focus({ preventScroll: true });      // 回到卡上，写的字留着
    return press(confirm ? 'deny' : c.kind === 'plan' ? 'cancel' : 'skip');
  }
  if (k === 'Enter') {
    if (ask) return () => send({ t: 'askNext', id, q: ask.idx });
    if (c.kind === 'plan') return press('enter');
    return inField ? press('deny') : null;                 // 信任、允许都要按明确的键：Enter 不算
  }
  if (inField) return undefined;
  if (/^[1-9]$/.test(k)) {
    const n = Number(k);
    if (!ask) {
      const b = c.buttons.find(x => x.number === n && x.enabled);
      return b ? press(b.key as Press) : null;             // 这张卡没给的选项：按了不算数
    }
    if (n <= ask.options.length) return () => send({ t: 'askPick', id, q: ask.idx, k: n - 1 });
    return n === ask.options.length + 1 ? () => el.querySelector<HTMLInputElement>('.cother')?.focus() : null;
  }
  if (ask && (k === 'ArrowLeft' || k === 'ArrowRight')) return () => send({ t: 'askGo', id, q: ask.idx, to: ask.idx + (k === 'ArrowLeft' ? -1 : 1) });
  return k === ' ' ? null : undefined;
}

/** 归卡的键：按住不放的不算；刚出来那半秒里还在按就接着等，停手半秒以后才算。Esc 是拒绝，随时都算。 */
function act(e: { key: string; repeat: boolean; preventDefault(): void }, run: (() => void) | null) {
  e.preventDefault();
  if (e.repeat) return;
  if (settling() && e.key !== 'Escape') settle();
  else run?.();
}

function Card({ card: c, keys }: { card: WaitCard; keys: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const { id, ask } = c;
  useLayoutEffect(() => {
    const el = ref.current!;
    if (claim === id) lend(id);
    send({ t: 'cardDrawn', id });
    return () => { if (el.contains(document.activeElement)) editor.focus(); };
  }, []);

  const click = (b: CardButton) => {
    if (ask && b.key === 'next') send({ t: 'askNext', id, q: ask.idx });
    else if (ask && b.key === 'prev') send({ t: 'askGo', id, q: ask.idx, to: ask.idx - 1 });
    else send({ t: 'cardPress', id, action: b.key as Press });
  };
  const key = (e: KeyboardEvent) => {
    const inField = e.target instanceof HTMLInputElement;
    if (covered) {
      if (e.key === 'Enter') e.preventDefault();
      return;
    }
    if (editor.isComposing(e.nativeEvent) || e.ctrlKey || e.altKey || e.metaKey || !(inField || e.target === e.currentTarget)) return;
    const run = meaning(c, e.currentTarget as HTMLElement, e.key, inField);
    if (run === undefined) {
      if (!inField && e.key.length === 1) editor.focus();    // 在打字：键盘还给输入框，这个字也落在那里
      return;
    }
    act(e, run);
  };
  /** 点了卡：快捷键归它。输入框空着就还由输入框代接，接着打中文才不漏字；写着草稿、在卡上选了字的，焦点就留在卡上。 */
  const clicked = (e: MouseEvent) => {
    if ((e.target as Element).closest('button, input, a') || covered || !getSelection()?.isCollapsed || !editor.rest()) return;
    lend(id);
  };
  const noFocusOnButtons = (e: MouseEvent) => { if ((e.target as Element).closest('button')) e.preventDefault(); };
  return (
    <div ref={ref} className={`gate ${c.kind} ${c.danger ? 'risky' : ''} ${keys ? 'keys' : ''}`} data-id={id} role="group" aria-label={c.title} tabIndex={0} onKeyDown={key} onMouseDown={noFocusOnButtons} onClick={clicked}>
      <div className="chead"><Icon name={c.icon} /><b>{c.title}</b><span className="cbadge">{c.badge}</span></div>
      {c.path !== undefined && <div className="cpath">{c.path}</div>}
      {c.desc && <div className="cdesc-long">{c.desc}</div>}
      {c.body && <Details card={c} />}
      {c.cwd && <div className="cpath">{c.cwd}</div>}
      {c.rows && <div className="crows">{c.rows.map((r, i) => <div key={i} className="crow"><span className="cevent">{r.label}</span><span>{r.name}</span><code>{r.run}</code></div>)}{c.more && <div className="cdim">{c.more}</div>}</div>}
      {ask && <Ask id={id} view={ask} />}
      {c.plan !== undefined && <div className="cplan md"><Html html={c.plan} /></div>}
      {c.modes && (
        <div className="cmodes"><span className="cdim">执行时</span>
          {c.modes.map(m => <Clickable key={m.key} cls={`cmode ${m.on ? 'on' : ''}`} tip={m.tip} pressed={m.on} run={() => send({ t: 'planMode', id, mode: m.key })}>{m.text}</Clickable>)}
          <span className="cdim">{c.modeDesc}</span></div>)}
      {c.placeholder && <Field cls="cfield" text={c.text} tip={c.placeholder} say={text => send({ t: 'cardText', id, text })} />}
      <div className="cfoot">
        <span className={`chint ${c.warn ? 'warn' : ''}`}>{c.hint}<span className="nokeys">{c.hint && '　'}先点一下这张卡，快捷键才管用</span></span>
        {c.buttons.map(b => <Clickable key={b.key} cls={`cbtn ${b.look}`} tip={b.tip} disabled={!b.enabled} run={() => click(b)}>{b.number > 0 && <kbd>{b.number}</kbd>}{b.text}</Clickable>)}
      </div>
    </div>
  );
}

export function Cards() {
  const s = store.use();
  if (!s.cards.length) return null;
  return <div className={`gates ${s.settling ? 'settling' : ''}`}>{s.cards.map(c => <Contain key={c.id} what="这张确认卡" watch={c}><Card card={c} keys={s.keys === c.id} /></Contain>)}</div>;
}
