/** 文件面板里归网页画的正文：文件差异、文档预览。每开一份各有各的，切走只是藏起来：滚到哪、选中的字都留着。

    **看文件不抢输入框的键盘**：点一下，键盘还回原来打字的地方；选了字才留在这儿（要按 Ctrl+C），再打字又回到输入框。 */
import { memo, useEffect, useLayoutEffect, useRef, type KeyboardEvent, type RefObject } from 'react';
import type { DiffView, DocBar, DocSheets, DocTile } from '../protocol.gen';
import * as editor from '../composer/editor';
import { send } from '../shared/bridge';
import { Contain } from '../shared/ui';
import { own } from './Background';
import { fill, topOf } from './diff';
import { Pages } from './pages';
import { Glyph, keepFocus, Tool } from './Shell';

export interface Body { diff?: DiffView; bar?: DocBar; sheets?: DocSheets | null; zoom?: number | null }
/** 正开着的那几份，要当场做的事（滚过去、放一块图）找它。 */
export const open = { diffs: new Map<string, (top: number, left: number) => void>(), pages: new Map<string, Pages>() };
export const putTile = (key: string, n: number, tile: DocTile, src: string) => open.pages.get(key)?.tile(n, tile, src);

let before: Element | null = null;      // 按下鼠标之前谁拿着键盘
function giveBack() {
  if (!getSelection()?.isCollapsed) return;
  if (before instanceof HTMLElement && before.isConnected && before.matches('input, textarea')) before.focus({ preventScroll: true });
  else editor.focus();
}
const keys = (e: KeyboardEvent) => {
  own(e);
  if (e.key.length === 1 && !e.ctrlKey && !e.altKey && !e.metaKey && e.key !== ' ') editor.focus();       // 在打字：这个字也落在输入框里
};
/** 拖着选字时鼠标滑到面板外面：别把对话里的字也选进来。 */
const picking = (on: boolean) => document.documentElement.classList.toggle('picking', on);
addEventListener('pointerup', () => picking(false), true);
addEventListener('pointercancel', () => picking(false), true);
addEventListener('blur', () => picking(false));

const Diff = memo(function Diff({ id, view, shown }: { id: string; view: DiffView; shown: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const due = useRef<[number, number] | null>(null);        // 藏着的时候滚不动：露出来再滚。第一个数是负的：摆到第几行
  const settle = () => {
    const box = ref.current!, to = due.current;
    if (!to || !box.clientHeight) return;
    due.current = null;
    box.scrollTop = to[0];
    box.scrollLeft = to[1];
  };
  useLayoutEffect(() => { fill(ref.current!, view); due.current = null; }, [view]);
  useLayoutEffect(() => {
    if (!shown || !ref.current!.clientHeight) return;
    if (fresh.current !== view) { fresh.current = view; due.current ??= [topOf(view.row, ref.current!.clientHeight), 0]; }
    settle();
  }, [view, shown]);
  const fresh = useRef<DiffView | null>(null);              // 哪一份已经摆到打开时该停的那一行了
  useScrolledBody(id, ref, shown);
  useEffect(() => {
    open.diffs.set(id, (top, left) => { due.current = [top, left]; fresh.current = view; settle(); });
    return () => { open.diffs.delete(id); };
  }, [id, view]);
  return <div ref={ref} className="diff" data-pick tabIndex={0} aria-label="文件内容" onKeyDown={keys}
    onPointerDownCapture={e => { before = document.activeElement; if (!e.button) picking(true); }} onClick={giveBack} />;
});

/** 停下来报给 Python，页面重新加载后它再说一遍。 */
function useScrolledBody(id: string, ref: RefObject<HTMLElement | null>, shown: boolean) {
  const on = useRef(shown);
  on.current = shown;
  useEffect(() => {
    const box = ref.current!;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const told = () => {
      clearTimeout(timer);
      timer = setTimeout(() => { if (on.current) send({ t: 'bodyScrolled', key: id, top: Math.round(box.scrollTop), left: Math.round(box.scrollLeft) }); }, 200);
    };
    box.addEventListener('scroll', told);
    return () => { clearTimeout(timer); box.removeEventListener('scroll', told); };
  }, [id]);
}

const Sheets = memo(function Sheets({ id, sheets, zoom, shown }: { id: string; sheets: DocSheets; zoom: number | null; shown: boolean }) {
  const ref = useRef<HTMLDivElement>(null), pages = useRef<Pages>(null!);
  useLayoutEffect(() => {
    const box = ref.current!, p = pages.current = new Pages(box, id, send);
    open.pages.set(id, p);
    let turned = 0;
    const wheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return;
      e.preventDefault();                                   // 不许连整个网页一起放大
      turned = Math.sign(turned) === Math.sign(e.deltaY) ? turned + e.deltaY : e.deltaY;
      if (Math.abs(turned) < 50) return;                    // 触摸板一下来几十个小的：攒够了才算一档
      p.holdAt(e.clientX, e.clientY);
      send({ t: 'docScale', key: id, n: at.current, by: turned > 0 ? -1 : 1, scale: p.scaleNow() });
      turned = 0;
    };
    box.addEventListener('wheel', wheel, { passive: false });
    return () => { open.pages.delete(id); p.close(); box.removeEventListener('wheel', wheel); };
  }, [id]);
  const at = useRef(sheets.n);
  at.current = sheets.n;
  useLayoutEffect(() => pages.current.use(sheets), [sheets]);
  useLayoutEffect(() => pages.current.scale(zoom), [zoom]);
  useLayoutEffect(() => pages.current.show(shown), [shown]);
  return <div ref={ref} className="dsheets" tabIndex={0} aria-label="页面" onMouseDown={keepFocus} />;
});

const PREV = 'M10 3.5L5.5 8l4.5 4.5', NEXT = 'M6 3.5L10.5 8 6 12.5', MINUS = 'M3.5 8h9', PLUS = 'M8 3.5v9M3.5 8h9',
  OPEN = 'M9.5 2.5h4v4M13.5 2.5L7.5 8.5M11.5 9.5v3a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h3',
  FOLDER = 'M2 4.5a1 1 0 0 1 1-1h3l1.5 1.5H13a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1z';

function Doc({ id, bar: b, sheets, zoom, diff, shown }: { id: string; bar: DocBar; sheets: DocSheets | null; zoom: number | null; diff: DiffView; shown: boolean }) {
  const n = sheets?.n ?? 0, pages = !b.changes && !b.message && !!sheets;
  const tab = (changes: boolean) => <button type="button" className="dseg" aria-pressed={b.changes === changes} onMouseDown={keepFocus}
    onClick={() => send({ t: 'docTab', key: id, changes })}>{changes ? '改动' : '页面'}</button>;
  const step = (by: number) => send({ t: 'docStep', key: id, n, by });
  const scale = (by: -1 | 0 | 1) => send({ t: 'docScale', key: id, n, by, scale: open.pages.get(id)?.scaleNow() ?? 1 });
  const file = (what: 'open' | 'reveal') => send({ t: 'docFile', key: id, what });
  return <>
    <div className="dbar">
      {tab(false)}{tab(true)}
      {b.tools && <>
        <span className="dgap" />
        {b.arrows && <Tool cls="dtool" tip="上一页" off={!b.prev} run={() => step(-1)}><Glyph d={PREV} width={1.5} /></Tool>}
        <span className="dcount">{b.page}</span>
        {b.arrows && <Tool cls="dtool" tip="下一页" off={!b.next} run={() => step(1)}><Glyph d={NEXT} width={1.5} /></Tool>}
        <span className="dgap" />
        <Tool cls="dtool" tip="缩小" run={() => scale(-1)}><Glyph d={MINUS} width={1.5} /></Tool>
        {b.percent && <button type="button" className="dzoom" title="点一下回到适合宽度（按住 Ctrl 滚动也能缩放）" onMouseDown={keepFocus} onClick={() => scale(0)}>{b.zoom}</button>}
        <Tool cls="dtool" tip="放大" run={() => scale(1)}><Glyph d={PLUS} width={1.5} /></Tool>
      </>}
      <span className="drest" />
      <Tool cls="dtool" tip="用默认程序打开" run={() => file('open')}><Glyph d={OPEN} width={1.5} /></Tool>
      <Tool cls="dtool" tip="在文件夹中显示" run={() => file('reveal')}><Glyph d={FOLDER} width={1.5} /></Tool>
    </div>
    {b.note && <div className="dnote" data-pick>{b.note}</div>}
    <div className="dmain" hidden={!pages}>{sheets && <Sheets id={id} sheets={sheets} zoom={zoom} shown={shown && pages} />}</div>
    <div className="dmain" hidden={!b.changes}><Diff id={id} view={diff} shown={shown && b.changes} /></div>
    {!b.changes && b.message && <div className="dsay">
      {b.busy && <i className="dspin" aria-label="正在转换" />}
      <p>{b.message}</p>
      {b.can_open && <button type="button" onMouseDown={keepFocus} onClick={() => file('open')}>用默认程序打开</button>}
    </div>}
  </>;
}

const EMPTY: DiffView = { runs: [], gutter: 0, row: -1 };
export function Bodies({ bodies, at }: { bodies: Record<string, Body>; at: string }) {
  return <>{Object.entries(bodies).map(([id, b]) => (
    <div key={id} className="fbody" hidden={id !== at}>
      <Contain what="文件内容" watch={b}>
        {b.bar ? <Doc id={id} bar={b.bar} sheets={b.sheets ?? null} zoom={b.zoom ?? null} diff={b.diff ?? EMPTY} shown={id === at} />
          : b.diff && <Diff id={id} view={b.diff} shown={id === at} />}
      </Contain>
    </div>))}</>;
}
