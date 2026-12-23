import { useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import type { FileShell, PanelTab } from '../protocol.gen';
import { send } from '../shared/bridge';
import { Edge } from './Edge';

const keepFocus = (e: MouseEvent) => e.preventDefault();
const Glyph = ({ d, width = 1.8 }: { d: string; width?: number }) => (
  <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={width} strokeLinecap="round" strokeLinejoin="round"><path d={d} /></svg>
);
const CROSS = 'M4 4l8 8M12 4l-8 8', PLUS = 'M8 3v10M3 8h10', EXPAND = 'M9.5 2.5h4v4M13.5 2.5L9 7M6.5 13.5h-4v-4M2.5 13.5L7 9',
  RESTORE = 'M13.5 6.5h-4v-4M9.5 6.5L14 2M2.5 9.5h4v4M6.5 9.5L2 14', WARN = 'M8 2a6 6 0 1 0 0 12 6 6 0 1 0 0-12M8 5v3.5M8 11v.2', DONE = 'M3.5 8.5l3 3 6-7',
  LEFT = 'M10 4L6 8l4 4', RIGHT = 'M6 4l4 4-4 4';

function Tool({ cls = 'ftool', tip, on, run, children }: { cls?: string; tip: string; on?: boolean; run: () => void; children: ReactNode }) {
  return <button type="button" className={cls} title={tip} aria-label={tip} aria-pressed={on} onMouseDown={keepFocus} onClick={e => { e.stopPropagation(); run(); }}>{children}</button>;
}

function Tab({ tab: t }: { tab: PanelTab }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { if (t.current) ref.current!.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }, [t.current, t.text]);
  return (
    <div ref={ref} className={`ftab ${t.current ? 'cur' : ''}`} title={t.tip || undefined} onMouseDown={keepFocus} onClick={() => send({ t: 'pickTab', key: t.key })}>
      <button type="button" role="tab" aria-selected={t.current}>
        {t.icon && <img src={t.icon} alt="" />}<span>{t.text}</span>{t.busy && <i aria-label="灵犀正在操作" />}
      </button>
      <Tool cls="fclose" tip={t.close} run={() => send({ t: 'closeTab', key: t.key })}><Glyph d={CROSS} /></Tool>
    </div>
  );
}

/** 标签条放不下时两头出箭头，滚轮也能翻。 */
function Tabs({ tabs }: { tabs: PanelTab[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const [room, setRoom] = useState([false, false]);
  const look = () => {
    const el = ref.current!, now = [el.scrollLeft > 1, el.scrollLeft < el.scrollWidth - el.clientWidth - 1];
    setRoom(was => (was[0] === now[0] && was[1] === now[1] ? was : now));
  };
  useLayoutEffect(look);
  useLayoutEffect(() => {
    const seen = new ResizeObserver(look);
    seen.observe(ref.current!);
    return () => seen.disconnect();
  }, []);
  const go = (by: number) => { ref.current!.scrollLeft += by; };
  return <>
    {room[0] && <Tool cls="fmore" tip="左边还有标签" run={() => go(-120)}><Glyph d={LEFT} /></Tool>}
    <div ref={ref} className="ftabs" role="tablist" onScroll={look} onWheel={e => go(e.deltaX || e.deltaY)}>{tabs.map(t => <Tab key={t.key} tab={t} />)}</div>
    {room[1] && <Tool cls="fmore" tip="右边还有标签" run={() => go(120)}><Glyph d={RIGHT} /></Tool>}
  </>;
}

export function Shell({ view: v }: { view: FileShell }) {
  const expand = (on: boolean) => send({ t: 'expandBrowser', on });
  return <>
    {!v.expanded && <Edge grab={x => send({ t: 'grabEdge', x })} drag={x => send({ t: 'dragEdge', x })} drop={() => send({ t: 'dropEdge' })} />}
    <div className="frow">
      <Tabs tabs={v.tabs} />
      {v.web && <Tool cls="fnew" tip="新建网页标签" run={() => send({ t: 'newWebTab' })}><Glyph d={PLUS} /></Tool>}
      <span className="fgap" />
      {v.web && <Tool tip={v.expanded ? '还原（对话区回来）' : '放大浏览器（对话区让出来）'} on={v.expanded} run={() => expand(!v.expanded)}><Glyph d={v.expanded ? RESTORE : EXPAND} /></Tool>}
      <Tool tip="收起面板（标签和网页都保留；后台命令不会停）" run={() => send({ t: 'collapsePanel' })}><Glyph d={CROSS} /></Tool>
    </div>
    {v.banner && (
      <div className={`fbanner ${v.banner}`} role="status"><Glyph d={v.banner === 'confirm' ? WARN : DONE} width={1.7} /><span>{v.said}</span>
        <button type="button" onMouseDown={keepFocus} onClick={() => expand(false)}>回到对话</button></div>)}
    {v.path && <div className="fhead"><div className="fpath" title={v.path}><Path text={v.path} /></div>{v.hint && <div className="fhint">{v.hint}</div>}</div>}
  </>;
}

/** 太长从中间省略：文件名留全，省前面的目录。 */
export function Path({ text }: { text: string }) {
  const at = text.lastIndexOf('/') + 1;
  return <>{at > 0 && <span className="fdir">{text.slice(0, at)}</span>}<span className="fname">{text.slice(at)}</span></>;
}
