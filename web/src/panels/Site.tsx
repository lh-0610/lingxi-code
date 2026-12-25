/** 侧栏浏览器的界面：工具条、空白页、打不开的页、网站弹的框、下载条、「灵犀正在操作」。

    网页本身由外壳画在 .shole 那一块的上面，这一页看不见它、也碰不到。各行多高和 ui/shell_site.py 开头那几个数一致，改一边两边都要改。
    网址、标题、文件名、框里写的都是网站给的，一律当纯文本。只报点了什么、填了什么，算不算数由 Python 定。 */
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react';
import type { PanelEvent, SiteAsk, SiteFail, SiteRow, SiteView } from '../protocol.gen';
import * as editor from '../composer/editor';
import { canGiveToSite } from '../popup/keyboard';
import { send } from '../shared/bridge';
import { Glyph, keepFocus, Tool } from './Shell';

const BACK = 'M10 3L5 8l5 5', FORWARD = 'M6 3l5 5-5 5', RELOAD = 'M13 8a5 5 0 1 1-1.5-3.5M13 3v3h-3', CROSS = 'M4 4l8 8M12 4l-8 8', TOOLS = 'M5.5 4.5L2 8l3.5 3.5M10.5 4.5L14 8l-3.5 3.5',
  PHONE = 'M5.2 1.8h5.6a1.2 1.2 0 0 1 1.2 1.2v10a1.2 1.2 0 0 1-1.2 1.2H5.2A1.2 1.2 0 0 1 4 13V3a1.2 1.2 0 0 1 1.2-1.2zM7.2 12h1.6', POP = 'M9 3h4v4M13 3L8 8M11 9.5V13H3V5h3.5', PLUG = 'M6 4.7L2.7 8 6 11.3M10 4.7L13.3 8 10 11.3M8.9 3.3l-1.8 9.4', SHIELD = 'M8 1.8 2.8 3.8v4c0 3.3 2.3 5.3 5.2 6 2.9-.7 5.2-2.7 5.2-6v-4zM8 5.8v2.8M8 10.8h.01',
  DONE = 'M13 4.5 6.5 11 3 7.5', WARN = 'M8 4v5M8 11.5h.01', FILE = 'M9.3 2H4a1.3 1.3 0 0 0-1.3 1.3v9.4A1.3 1.3 0 0 0 4 14h8a1.3 1.3 0 0 0 1.3-1.3V6zM9.3 2v4h4';
export const SETTLE_MS = 500;

type Do = Extract<PanelEvent, { t: 'siteDo' }>['what'];
type How = Extract<PanelEvent, { t: 'siteAnswer' }>['how'];
export interface Still { page: string; tools: string; width: number }

/** Python 说「光标放进地址栏」：开了一个空白标签。 */
export const address = { focus: (_key: string) => {} };

/** 地址栏。改到一半不被网页跳转冲掉；Esc 还原；回车交给 Python，它补协议、看能不能去。 */
function Address({ view: v }: { view: SiteView }) {
  const ref = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState<string | null>(null);          // null：没在改，跟着网页走
  useLayoutEffect(() => setDraft(null), [v.key]);
  useLayoutEffect(() => { if (document.activeElement !== ref.current) ref.current!.scrollLeft = 0; }, [v.url, draft]);      // 没在改的时候从头露起
  useLayoutEffect(() => { address.focus = key => { if (key === v.key) { ref.current!.focus(); ref.current!.select(); } }; }, [v.key]);
  const keys = (e: KeyboardEvent) => {
    if (editor.isComposing(e.nativeEvent)) return;
    if (e.key === 'Enter' && !e.repeat) {
      send({ t: 'siteGo', key: v.key, text: ref.current!.value });
      setDraft(null);
      ref.current!.blur();
    } else if (e.key === 'Escape') {             // 不往外传：窗口拿它停下灵犀这一轮
      setDraft(null);
      if (draft === null) ref.current!.blur();
      else requestAnimationFrame(() => ref.current?.select());
    } else return;
    e.preventDefault();
    e.stopPropagation();
  };
  return <input ref={ref} type="text" className="saddr" aria-label="网址" placeholder="输入网址，或从下面选一个本机服务" spellCheck={false} autoComplete="off" value={draft ?? v.url}
    onChange={e => setDraft(e.currentTarget.value)} onKeyDown={keys} onContextMenu={editor.rightClick}
    onFocus={e => { if (draft === null) e.currentTarget.select(); }} onBlur={e => { if (draft === '') setDraft(null); e.currentTarget.scrollLeft = 0; }} />;
}

function Bar({ view: v }: { view: SiteView }) {
  const act = (what: Do) => () => send({ t: 'siteDo', key: v.key, what });
  const more = useRef<HTMLSpanElement>(null);
  const open = () => { const r = more.current!.getBoundingClientRect(); send({ t: 'siteMore', key: v.key, x: Math.round(r.right), y: Math.round(r.bottom + 4) }); };
  return <div className="sbar">
    <Tool cls="stool" tip="后退" off={!v.back} run={act('back')}><Glyph d={BACK} width={1.7} /></Tool>
    <Tool cls="stool" tip="前进" off={!v.forward} run={act('forward')}><Glyph d={FORWARD} width={1.7} /></Tool>
    {v.loading ? <Tool cls="stool" tip="停止加载" run={act('stop')}><Glyph d={CROSS} width={1.7} /></Tool>
      : <Tool cls="stool" tip="刷新" off={!v.reload} run={act('reload')}><Glyph d={RELOAD} width={1.7} /></Tool>}
    <div className="spill">{v.chip && <span className={`schip ${v.chip.tone}`} title={v.chip.tip}>{v.chip.text}</span>}<Address view={v} /></div>
    <Tool cls="stool" tip={v.phone ? '换回电脑版（Ctrl+Shift+M）' : '手机版（Ctrl+Shift+M）'} off={!v.reload} on={v.phone} run={act('phone')}><Glyph d={PHONE} width={1.5} /></Tool>
    <Tool cls="stool" tip="开发者工具（F12）" on={v.tools} run={act('tools')}><Glyph d={TOOLS} width={1.7} /></Tool>
    <span ref={more}><Tool cls="stool" tip="更多" run={open}><svg viewBox="0 0 16 16" fill="currentColor"><circle cx="3.5" cy="8" r="1.4" /><circle cx="8" cy="8" r="1.4" /><circle cx="12.5" cy="8" r="1.4" /></svg></Tool></span>
  </div>;
}

const Go = ({ main, run, children }: { main?: boolean; run: () => void; children: ReactNode }) => (
  <button type="button" className={`sgo ${main ? 'main' : ''}`} onMouseDown={keepFocus} onClick={run}>{children}</button>);

function Empty({ view: v }: { view: SiteView }) {
  const open = (row: SiteRow) => () => send({ t: 'siteOpen', key: v.key, row: row.key });
  return <div className="sempty">
    <h4>本机正在运行的服务</h4>
    {v.services.map((s, i) => <div key={s.key} className="sservice" title={s.tip}><i /><span><code>{s.title}</code><small>{s.note}</small></span><Go main={!i} run={open(s)}>打开</Go></div>)}
    {!v.services.length && <p>还没有。让灵犀在后台起一个 dev server（比如 npm run dev），会出现在这里。</p>}
    {v.recents.length > 0 && <><h4>最近打开</h4>{v.recents.map(r => <button key={r.key} type="button" className="srecent" title={r.tip} onMouseDown={keepFocus} onClick={open(r)}><span>{r.title}</span><code>{r.note}</code></button>)}</>}
    <p className="slast">模型打开网页时，这里会自动切过来。</p>
  </div>;
}

function Fail({ at, fail: f }: { at: string; fail: SiteFail }) {
  return <div className="sfail" role="alert"><div>
    <span className={`stile ${f.cert ? 'warn' : ''}`}><Glyph d={f.cert ? SHIELD : PLUG} width={1.6} /></span>
    <b>{f.title}</b><p>{f.body}</p>
    <div className="sacts">{f.acts.map((a, i) => <Go key={a.what} main={!i && a.what !== 'leave'} run={() => send({ t: 'siteDo', key: at, what: a.what })}>{a.text}</Go>)}</div>
    <code data-pick>{f.code}</code>
  </div></div>;
}

/** 网站要用户答的。样子和灵犀自己的确认卡分得开：顶上写着是哪个网站说的，网站的话垫着灰底。
    刚露出来的半秒里不算；键盘本来就在网页那边才拿过来，用户在输入框里就不动。Esc 是不答应。 */
function Ask({ at, ask: a }: { at: string; ask: SiteAsk }) {
  const ref = useRef<HTMLFormElement>(null), born = useRef(performance.now()), early = useRef(false);
  const [mute, setMute] = useState(false), [ready, setReady] = useState(false);
  const field = (name: string) => ref.current!.querySelector<HTMLInputElement>(`[name="${name}"]`)?.value ?? '';
  const answer = (how: How) => send({ t: 'siteAnswer', key: at, id: a.id, how, text: field('text'), mute });
  const settling = () => performance.now() - born.current < SETTLE_MS;
  const yes = (how: How) => { if (a.kind === 'auth') send({ t: 'siteLogin', key: at, id: a.id, user: field('user'), password: field('password') }); else answer(how); };
  const press = (how: How) => () => { const ok = how === 'no' || !(early.current || settling()); early.current = false; if (ok) (how === 'no' ? answer : yes)(how); };
  const main: How = a.kind === 'download' ? 'save' : 'yes';
  useEffect(() => {
    let t = setTimeout(function look() {
      setReady(true);
      if (canGiveToSite()) ref.current!.querySelector<HTMLElement>('input:not([type=checkbox]), .main')!.focus({ preventScroll: true });
      else t = setTimeout(look, 200);
    }, SETTLE_MS);
    return () => clearTimeout(t);
  }, []);
  const submit = (e: FormEvent) => { e.preventDefault(); if (!settling()) yes(main); };
  const keys = (e: KeyboardEvent) => {
    if (e.key !== 'Escape' || editor.isComposing(e.nativeEvent)) return;
    e.preventDefault();
    e.stopPropagation();
    answer('no');
  };
  const button = (how: How, text: string) => <button key={how} type={how === main ? 'submit' : 'button'} className={`sgo ${how === main ? 'main' : ''}`}
    onPointerDown={() => { early.current = settling(); }} onClick={e => { e.preventDefault(); press(how)(); }}>{text}</button>;
  const input = (name: string, label: string, type = 'text') => <label className="sfield"><span>{label}</span>
    <input name={name} type={type} defaultValue={name === 'text' ? a.value : ''} autoComplete="off" spellCheck={false} aria-label={label || '回答'} onContextMenu={editor.rightClick} /></label>;
  const from = <div className="sfrom"><span className="schip plain">{a.local ? '本机' : '网站'}</span><code>{a.host}</code>{a.kind === 'download' || a.kind === 'auth' ? null : <span>上的网页说：</span>}</div>;
  return <div className="sask"><form ref={ref} role="dialog" aria-label={a.title} className={ready ? '' : 'settling'} onSubmit={submit} onKeyDown={keys}>
    <b>{a.title}</b>
    {from}
    {a.kind === 'download' ? <div className="sdown"><span className="stile"><Glyph d={FILE} width={1.4} /></span><span><code>{a.text}</code><small>{a.note}</small></span></div>
      : a.kind === 'auth' ? <><p>{a.note}</p>{input('user', '用户名')}{input('password', '密码', 'password')}</>
      : <><div className="ssaid" data-pick>{a.text}</div>{a.kind === 'prompt' && input('text', '')}
        <label className="smute"><input type="checkbox" checked={mute} onChange={e => setMute(e.currentTarget.checked)} />这个网页别再弹框了</label></>}
    <footer>{a.kind === 'alert' ? button('yes', '知道了') : <>{button('no', '取消')}{a.kind === 'download' && button('saveAs', '另存为…')}{button(main, { download: '保存到「下载」', auth: '登录', confirm: '确定', prompt: '确定' }[a.kind])}</>}</footer>
  </form></div>;
}

/** 开发者工具的标题栏，上边缘能拖。内容由外壳画在它下面。 */
function ToolsHead({ view: v }: { view: SiteView }) {
  const ref = useRef<HTMLDivElement>(null);
  const drag = (e: React.PointerEvent) => {
    if (!(e.target as Element).hasPointerCapture(e.pointerId)) return;
    send({ t: 'siteTools', key: v.key, height: Math.max(0, Math.round(ref.current!.parentElement!.getBoundingClientRect().bottom - e.clientY)) });
  };
  const act = (what: Do) => () => send({ t: 'siteDo', key: v.key, what });
  return <div ref={ref} className="sthead">
    <div className="sgrip" onPointerDown={e => { e.preventDefault(); e.currentTarget.setPointerCapture(e.pointerId); }} onPointerMove={drag} />
    <span>开发者工具</span>
    <Tool tip="弹出为单独窗口" run={act('popTools')}><Glyph d={POP} width={1.7} /></Tool><Tool tip="关闭开发者工具" run={act('tools')}><Glyph d={CROSS} width={1.7} /></Tool>
  </div>;
}

export function Site({ view: v, still }: { view: SiteView; still: Still }) {
  const keys = (e: KeyboardEvent) => {                 // 在这里按 F12 是开发者工具；别处是「调试」
    const what = e.key === 'F12' ? 'tools' : e.ctrlKey && e.shiftKey && e.key.toLowerCase() === 'm' && v.reload ? 'phone' : null;
    if (!what || e.repeat) return;
    e.preventDefault();
    e.stopPropagation();
    send({ t: 'siteDo', key: v.key, what });
  };
  const live = v.body === 'page' || v.body === 'ask';
  return <div className="site" onKeyDown={keys}>
    <Bar view={v} />
    <div className={`sload ${v.loading ? 'on' : ''}`} role={v.loading ? 'progressbar' : undefined} aria-label={v.loading ? '正在加载' : undefined} />
    {v.says && <div className="ssays" role="status" title={v.says}><span>{v.says}</span></div>}
    <div className="smain">
      {v.body === 'empty' && <Empty view={v} />}
      {v.body === 'fail' && v.fail && <Fail at={v.key} fail={v.fail} />}
      {live && <div className="shole">
        {v.frame && <div className="sphone" style={v.frame} />}
        {still.page && <img className="sstill" src={still.page} style={{ width: still.width, left: v.frame?.left, top: v.frame?.top }} alt="" />}
        {v.body === 'ask' && v.ask && <Ask key={v.ask.id} at={v.key} ask={v.ask} />}
        {v.status && <div className="sstatus"><div role="status"><i /><span><b>{v.status.title}</b><small>{v.status.sub}</small></span>
          <button type="button" title="停下模型这一轮（页面留着，你可以接手）" onMouseDown={keepFocus} onClick={() => send({ t: 'siteHalt', key: v.key })}>停止</button></div></div>}
      </div>}
      {live && v.tools && <div className="stools" style={v.toolsHeight ? { height: v.toolsHeight } : undefined}><ToolsHead view={v} /><div className="shole">{still.tools && <img className="sstill" src={still.tools} alt="" />}</div></div>}
    </div>
    {v.saved && <div className="ssaved" role="status"><Glyph d={v.saved.ok ? DONE : WARN} width={2} /><span className={v.saved.ok ? 'ok' : 'warn'}>{v.saved.text}</span>
      {v.saved.ok && <><button type="button" onMouseDown={keepFocus} onClick={() => send({ t: 'siteSaved', key: v.key, what: 'open' })}>打开</button>
        <button type="button" onMouseDown={keepFocus} onClick={() => send({ t: 'siteSaved', key: v.key, what: 'reveal' })}>在文件夹中显示</button></>}</div>}
  </div>;
}
