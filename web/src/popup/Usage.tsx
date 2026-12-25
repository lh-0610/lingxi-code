/** 设置里的「用量」：几个总数、一天一根柱、按模型 / 项目 / 会话的表。数和字全由 Python 给（control/usage_view.py），翻到这一页才去要。 */
import { useEffect, useState } from 'react';
import { send } from '../shared/bridge';
import type { UsageBar, UsageTable, UsageView } from '../protocol.gen';
import { useNews } from './Form';

function Bars({ title, bars }: { title: string; bars: UsageBar[] }) {
  const [at, setAt] = useState(-1);                        // 指着、用方向键走到哪根；没有就说最高的那根
  const most = bars.findIndex(b => b.tall === 1), now = bars[at] ? at : most, b = bars[now];
  return <figure className="ufig">
    <figcaption>{title}<span role="status">{b && <>{at < 0 && '最多：'}{b.at} · {b.text}</>}</span></figcaption>
    <div className="ubars" onPointerLeave={() => setAt(-1)}>
      {/* 看不见的滑块：弹窗里的按键不往下传（keyboard.ts），方向键让浏览器自己管 */}
      <input type="range" min={0} max={bars.length - 1} value={now} aria-label={title} aria-valuetext={b && `${b.at} ${b.text}`} onChange={e => setAt(+e.currentTarget.value)} onBlur={() => setAt(-1)} />
      {bars.map((x, i) => <div key={i} className={i === at ? 'on' : ''} onPointerEnter={() => setAt(i)}><i style={{ height: `${x.tall * 100}%`, minHeight: x.tall ? 2 : 0 }} /></div>)}
    </div>
    <div className="uends"><span>{bars[0]?.at}</span>{bars.length > 1 && <span>{bars.at(-1)!.at}</span>}</div>
  </figure>;
}

const Table = ({ t }: { t: UsageTable }) => <section className="utable">
  <table>
    <thead><tr><th scope="col">{t.title}</th>{t.heads.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
    <tbody>{t.rows.map((r, i) => <tr key={i}><th scope="row" title={r.tip || r.name} data-pick>{r.name}</th>{r.cells.map((c, k) => <td key={k} data-pick>{c}</td>)}</tr>)}</tbody>
  </table>
  {t.more && <div className="snote">{t.more}</div>}
</section>;

export function Usage({ id, shown }: { id: string; shown: boolean }) {
  const [view, setView] = useState<UsageView | null>(null);
  const [asked, setAsked] = useState('30');
  const ask = (range: string) => { setAsked(range); send({ t: 'settingsDo', id, what: 'usage', key: range }); };
  useNews(id, news => { if (news[0] === 'settingsUsage') setView(news[2]); });
  useEffect(() => { if (shown && !view) ask(asked); }, [shown]);
  if (!view) return <div className="snote">正在统计…</div>;
  return <>
    <div className="sbar" role="group" aria-label="看哪一段时间">
      {view.ranges.map(r => <button key={r.key} type="button" className="sbtn" aria-pressed={r.key === asked} onClick={() => ask(r.key)}>{r.text}</button>)}
    </div>
    {view.empty ? <div className="snote">{view.empty}</div> : <>
      <div className="utiles">{view.tiles.map(t => <div key={t.name} title={t.tip || undefined}><span>{t.name}</span><b data-pick>{t.text}</b></div>)}</div>
      <Bars key={view.range} title={view.chart} bars={view.bars} />
      {view.tables.map(t => <Table key={t.title} t={t} />)}
    </>}
    {view.notes.map(n => <div key={n} className="snote" data-pick>{n}</div>)}
  </>;
}
