/** 「调试」标签（F12）：上面一行一次模型调用，下面是选中那次发了什么、回了什么。全是模型、工具、网页来的字，一律按纯文本画。 */
import { memo, useLayoutEffect, useMemo, useRef } from 'react';
import type { DbgDetail, DbgPage } from '../protocol.gen';
import { send } from '../shared/bridge';
import { Btn, own, Split, Tick, walk } from './Background';
import { settleScroll, useScrolled } from './scrolled';
import { color } from './Task';

/** 完整记录有几万行：一段段分开，看不见的不排版。 */
const LINES = 200;
const Whole = memo(function Whole({ text }: { text: string }) {
  const parts = useMemo(() => {
    const lines = text.split('\n'), out: string[] = [];
    for (let i = 0; i < lines.length; i += LINES) out.push(lines.slice(i, i + LINES).join('\n') + (i + LINES < lines.length ? '\n' : ''));
    return out;
  }, [text]);
  return <pre className="gwhole" data-pick tabIndex={0} onKeyDown={own}>{parts.map((p, i) => <span key={i} style={{ containIntrinsicSize: `auto ${LINES * 18}px` }}>{p}</span>)}</pre>;
});

const Code = ({ cls = '', children }: { cls?: string; children: string }) => <pre className={`gcode ${cls}`} data-pick>{children || '（空）'}</pre>;

const Detail = memo(function Detail({ d, whole }: { d: DbgDetail; whole: string }) {
  return <>
    <div className="gsum" data-pick>
      <div><b>状态</b>：<span className={d.bad ? 'bad' : 'ok'}>{d.bad ? '✗ 失败' : '✓ 成功'}</span></div>
      {d.facts.map(([name, value]) => <div key={name}><b>{name}</b>：{value}</div>)}
    </div>
    {d.error && <pre className="gerr" data-pick>{d.error}</pre>}
    <h4>{d.asked}</h4>
    <p>{d.system_note}：</p><Code>{d.system}</Code>
    <p>messages：</p>
    {d.messages.map((m, i) => <div key={i} className="gmsg" style={color(m.color)} data-pick><b>{m.head}</b>
      <div>{m.text}{m.calls && `${m.text && '\n'}工具调用：${m.calls}`}</div></div>)}
    <p data-pick>{d.tools_note}：{d.tools}</p>
    <h4>响应</h4>
    <p>{d.text_note}：</p><Code>{d.text}</Code>
    {d.thinking_note && <><p>{d.thinking_note}：</p><Code cls="gthink">{d.thinking}</Code></>}
    <p>tool calls ({d.calls.length})：{d.calls.length === 0 && '（无）'}</p>
    {d.calls.map((c, i) => <div key={i} className="gmsg" style={color('mv_ok')} data-pick><div>{c}</div></div>)}
    <button type="button" className="gmore" aria-expanded={!!whole} onMouseDown={e => e.preventDefault()} onClick={() => send({ t: 'dbgWhole', key: d.key, on: !whole })}>
      {whole ? '▾' : '▸'} 完整记录（JSON）</button>
    {whole && <Whole text={whole} />}
  </>;
}, (a, b) => a.whole === b.whole && a.d.key === b.d.key);         // 一次调用记下来就不再变

export function Debug({ page: p, detail: d, whole, shown }: { page: DbgPage; detail: DbgDetail | null; whole: { key: string; text: string }; shown: boolean }) {
  const list = useRef<HTMLDivElement>(null), body = useRef<HTMLDivElement>(null);
  useScrolled('dbgList', list);
  useScrolled('dbgDetail', body);
  const at = p.rows.findIndex(r => r.key === p.current);
  useLayoutEffect(() => { list.current!.querySelector('.on')?.scrollIntoView({ block: 'nearest' }); body.current!.scrollTop = 0; }, [p.current]);
  useLayoutEffect(() => { if (shown) settleScroll(); }, [shown]);
  const pick = (key: string) => send({ t: 'dbgPick', key });
  return (
    <div className="bg dbg" hidden={!shown}>
      <div className="btools gtools"><span>最近 50 次模型调用 · 关闭程序后清空</span>
        <Tick on={p.follow} set={on => send({ t: 'dbgFollow', on })}>跟随最新</Tick>
        <Btn disabled={!p.rows.length} run={() => send({ t: 'dbgClear' })}>清空</Btn>
        <Btn disabled={!d} run={() => { if (d) send({ t: 'dbgCopy', key: d.key }); }}>复制这次调用</Btn></div>
      <div ref={list} className="blist" role="listbox" aria-label="模型调用" tabIndex={0} onKeyDown={walk(at, p.rows.length, i => pick(p.rows[i]!.key))} style={{ height: p.split }}>
        {p.rows.map(r => <div key={r.key} className={`brow ${r.key === p.current ? 'on' : ''} ${r.bad ? 'bad' : ''}`} role="option" aria-selected={r.key === p.current}
          onClick={() => pick(r.key)}><span>{r.text}</span></div>)}</div>
      <Split height={p.split} moved={height => send({ t: 'dbgSplit', height })} />
      <div ref={body} className="gdetail" tabIndex={0}>{d ? <Detail d={d} whole={whole.key === d.key ? whole.text : ''} /> : <p>还没有调用过模型。</p>}</div>
    </div>
  );
}
