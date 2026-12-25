/** 表单里不是一栏栏框的那些：说明、列表（每行带按钮）、一排按钮。设置窗口和「附加目录」用。写什么、有哪些行全由 Python 给，按钮当场就做。 */
import { useState } from 'react';
import { send } from '../shared/bridge';
import type { SetBlock, SetButton, SetList, SetRow } from '../protocol.gen';
import { Field, useNews, type FormState, type SetAction } from './Form';
import { counts } from './keyboard';
import { Usage } from './Usage';

export type Act = (what: SetAction, key: string) => void;

const Keys = ({ buttons, act, row = '' }: { buttons: SetButton[]; act: Act; row?: string }) => <>{buttons.map(b => (
  <button key={b.what} type="button" className="sbtn" title={b.tip || undefined} disabled={!b.enabled} onClick={() => act(b.what, row)}>{b.text}</button>))}</>;

function Row({ r, id, act }: { r: SetRow; id: string; act: Act }) {
  return <div className="srow">
    {r.on !== null && <input type="checkbox" title="开着才会跑" aria-label={`运行「${r.name}」`} defaultChecked={r.on} onChange={e => {
      const box = e.currentTarget;
      if (counts(id)) send({ t: 'settingsDo', id, what: box.checked ? 'rowOn' : 'rowOff', key: r.key });
      else box.checked = !box.checked;                      // 刚露出来的半秒里不算：别画得像是改了
    }} />}
    {r.badge && <span className="sdim">{r.badge}</span>}
    <b data-pick>{r.name}</b>
    {r.text && <span className="stext" title={r.tip || undefined} data-pick>{r.text}</span>}
    {r.where && <span className="sdim" title={r.whereTip || undefined}>{r.where}</span>}
    {r.state && <span className={`sdim sstate ${r.bad ? 'bad' : ''}`} title={r.state} data-pick>{r.state}</span>}
    <Keys buttons={r.buttons} act={act} row={r.key} />
  </div>;
}

const Table = ({ t, id, act }: { t: SetList; id: string; act: Act }) => <div className={`stable ${t.name}`}>
  {t.errors.map((e, i) => <div key={i} className="snote bad" data-pick>⚠ {e}</div>)}
  {t.empty && <div className="snote">{t.empty}</div>}
  {t.groups.map(g => <div key={g.title} className="sgroup">
    {g.title && <div className="snote">{g.title}</div>}
    {g.rows.map(r => <Row key={r.key} r={r} id={id} act={act} />)}
  </div>)}
</div>;

export function Block({ b, tables, form, id, act, shown = true }: { b: SetBlock; tables: Record<string, SetList>; form: FormState; id: string; act: Act; shown?: boolean }) {
  const fields = b.fields?.map(f => <Field key={f.key} f={f} form={form} act={act} />);
  if (b.kind === 'title') return <h3>{b.text}</h3>;
  if (b.kind === 'note') return <div className="snote" data-pick>{b.text}</div>;
  if (b.kind === 'buttons') return <div className="sbar"><Keys buttons={b.buttons!} act={act} /></div>;
  if (b.kind === 'list') return <Table t={tables[b.table!.name] ?? b.table!} id={id} act={act} />;
  if (b.kind === 'usage') return <Usage id={id} shown={shown} />;
  if (b.kind === 'field') return <>{fields}</>;
  return <section className="scard"><b>{b.text}</b>{b.hint && <div className="snote">{b.hint}</div>}{fields}{b.note && <div className="snote">{b.note}</div>}</section>;
}

/** Python 整份换过的列表。 */
export function useTables(id: string) {
  const [tables, setTables] = useState<Record<string, SetList>>({});
  useNews(id, news => { if (news[0] === 'settingsList') setTables(all => ({ ...all, [news[2].name]: news[2] })); });
  return tables;
}
