import { useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import type { FileShell, PanelTab } from '../protocol.gen';
import { send } from '../shared/bridge';
import { Edge } from './Edge';
import { Middle } from './Task';

export const keepFocus = (e: MouseEvent) => e.preventDefault();
/** 网页标签没有网站图标时画的：地球，打不开是警示。 */
const MARKS: Record<string, string> = { web: 'M8 2a6 6 0 1 0 0 12 6 6 0 1 0 0-12M2 8h12M8 2a9.3 9.3 0 0 1 0 12M8 2a9.3 9.3 0 0 0 0 12', err: 'M8 2a6 6 0 1 0 0 12 6 6 0 1 0 0-12M8 5v3.6M8 11h.01' };
export const Glyph = ({ d, width = 1.8, cls }: { d: string; width?: number; cls?: string }) => (
  <svg className={cls} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={width} strokeLinecap="round" strokeLinejoin="round"><path d={d} /></svg>
);
const CROSS = 'M4 4l8 8M12 4l-8 8', PLUS = 'M8 3v10M3 8h10', EXPAND = 'M9.5 2.5h4v4M13.5 2.5L9 7M6.5 13.5h-4v-4M2.5 13.5L7 9',
  RESTORE = 'M13.5 6.5h-4v-4M9.5 6.5L14 2M2.5 9.5h4v4M6.5 9.5L2 14', WARN = 'M8 2a6 6 0 1 0 0 12 6 6 0 1 0 0-12M8 5v3.5M8 11v.2', DONE = 'M3.5 8.5l3 3 6-7',
  LEFT = 'M10 4L6 8l4 4', RIGHT = 'M6 4l4 4-4 4';

export function Tool({ cls = 'ftool', tip, on, off, run, children }: { cls?: string; tip: string; on?: boolean; off?: boolean; run: () => void; children: ReactNode }) {
  return <button type="button" className={cls} title={tip} aria-label={tip} aria-pressed={on} disabled={off} onMouseDown={keepFocus} onClick={e => { e.stopPropagation(); run(); }}>{children}</button>;
}

function Tab({ tab: t }: { tab: PanelTab }) {
  return (
    <div className={`ftab ${t.current ? 'cur' : ''}`} title={t.tip || undefined} onMouseDown={keepFocus} onClick={() => send({ t: 'pickTab', key: t.key })}>
      <button type="button" role="tab" aria-selected={t.current}>
        {t.icon in MARKS ? <Glyph d={MARKS[t.icon]!} cls={t.icon} width={1.5} /> : t.icon && <img src={t.icon} alt="" />}<span>{t.text}</span>{t.wants ? <em aria-label="这个网页在等你回答">!</em> : t.busy && <i aria-label="灵犀正在操作" />}
      </button>
      <Tool cls="fclose" tip={t.close} run={() => send({ t: 'closeTab', key: t.key })}><Glyph d={CROSS} /></Tool>
    </div>
  );
}

/** 标签条放不下时两头出箭头，滚轮也能翻。正看着的那个总是露着：换了标签、面板变窄、箭头出来占了地方都重新对一次。 */
function Tabs({ tabs }: { tabs: PanelTab[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const [room, setRoom] = useState([false, false]);
  const look = () => {
    const el = ref.current!, now = [el.scrollLeft > 1, el.scrollLeft < el.scrollWidth - el.clientWidth - 1];
    setRoom(was => (was[0] === now[0] && was[1] === now[1] ? was : now));
  };
  const reveal = () => { ref.current!.querySelector('.cur')?.scrollIntoView({ block: 'nearest', inline: 'nearest' }); look(); };
  const current = tabs.find(t => t.current);
  useLayoutEffect(look);
  useLayoutEffect(reveal, [current?.key, current?.text, ...room]);      // 箭头一出来就占了地方：当场重新对，不等下一帧的 ResizeObserver
  useLayoutEffect(() => {
    const seen = new ResizeObserver(reveal);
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
    {!v.expanded && <Edge panel="file" />}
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
    {v.path && <div className="fhead"><div className="fpath" title={v.path} data-pick><Middle text={v.path} /></div>{v.hint && <div className="fhint">{v.hint}</div>}</div>}
  </>;
}
