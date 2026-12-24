/** 设置窗口：左边分类，右边一页页表单和列表，底下取消 / 保存。写什么、有哪些项全由 Python 给（control/settings_form.py）。
    列表里的按钮（撤销、编辑、开关……）当场就做，表单里填的点了「保存」才交。 */
import { useLayoutEffect, useRef, useState } from 'react';
import { send } from '../shared/bridge';
import { Icon } from '../shared/ui';
import type { PopupView, SetBlock, SetButton, SetList, SetRow } from '../protocol.gen';
import type { Note } from './Dialog';
import { Field, Frame, useForm, useNews, type FormState, type SetAction } from './Form';
import { counts } from './keyboard';

type Act = (what: SetAction, key: string) => void;

const Keys = ({ buttons, act, row = '' }: { buttons: SetButton[]; act: Act; row?: string }) => <>{buttons.map(b => (
  <button key={b.what} type="button" className="sbtn" title={b.tip || undefined} disabled={!b.enabled} onClick={() => act(b.what, row)}>{b.text}</button>))}</>;

function Row({ r, id, act }: { r: SetRow; id: string; act: Act }) {
  return <div className="srow">
    {r.on !== null && <input type="checkbox" title="开着才会运行" aria-label={`运行「${r.name}」`} defaultChecked={r.on} onChange={e => {
      const box = e.currentTarget;
      if (counts(id)) send({ t: 'settingsDo', id, what: box.checked ? 'hookOn' : 'hookOff', key: r.key });
      else box.checked = !box.checked;                      // 刚露出来的半秒里不算：别画得像是改了
    }} />}
    {r.badge && <span className="sdim">{r.badge}</span>}
    <b data-pick>{r.name}</b>
    {r.text && <span className="stext" title={r.tip || undefined} data-pick>{r.text}</span>}
    {r.where && <span className="sdim" title={r.whereTip || undefined}>{r.where}</span>}
    {r.state && <span className={`sdim ${r.bad ? 'bad' : ''}`}>{r.state}</span>}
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

function Block({ b, tables, form, id, act }: { b: SetBlock; tables: Record<string, SetList>; form: FormState; id: string; act: Act }) {
  const fields = b.fields?.map(f => <Field key={f.key} f={f} form={form} act={act} />);
  if (b.kind === 'title') return <h3>{b.text}</h3>;
  if (b.kind === 'note') return <div className="snote" data-pick>{b.text}</div>;
  if (b.kind === 'buttons') return <div className="sbar"><Keys buttons={b.buttons!} act={act} /></div>;
  if (b.kind === 'list') return <Table t={tables[b.table!.name] ?? b.table!} id={id} act={act} />;
  if (b.kind === 'field') return <>{fields}</>;
  return <section className="scard"><b>{b.text}</b>{b.hint && <div className="snote">{b.hint}</div>}{fields}{b.note && <div className="snote">{b.note}</div>}</section>;
}

export function SettingsBox({ view: v, note }: { view: PopupView; note: Note }) {
  const { id } = v, pages = v.pages!;
  const [page, setPage] = useState(v.page ?? 0);
  const [tables, setTables] = useState<Record<string, SetList>>({});
  const body = useRef<HTMLDivElement>(null);
  const form = useForm(id, pages.flatMap(p => p.blocks.flatMap(b => b.fields ?? [])));
  const [wrong, setWrong] = useState('');                 // 翻到填得不对的那一项
  useNews(id, news => {
    if (news[0] === 'settingsList') setTables(all => ({ ...all, [news[2].name]: news[2] }));
    if (news[0] !== 'formBad') return;
    const at = pages.findIndex(p => p.blocks.some(b => b.fields?.some(f => f.key === news[2][0])));
    if (at >= 0) { setPage(at); setWrong(news[2][0]!); }
  });
  useLayoutEffect(() => {
    if (!wrong) return;
    body.current!.querySelector<HTMLElement>(`[data-field="${wrong}"]`)?.focus();
    setWrong('');
  }, [wrong]);
  const act: Act = (what, key) => { if (counts(id)) send({ t: 'settingsDo', id, what, key }); };
  return <Frame view={v} note={note} form={form} cls="settings" first={el => el.querySelector<HTMLElement>('[role=tab][aria-selected=true]')}>
    <div className="sbody" ref={body}>
      <nav role="tablist" aria-label="设置分类" aria-orientation="vertical">
        {pages.map((p, i) => <button key={p.title} type="button" role="tab" aria-selected={i === page} onClick={() => setPage(i)}><Icon name={p.icon} />{p.title}</button>)}
        <span className="sgap" />
        {v.links!.map(l => <button key={l.what} type="button" className="slink" title={l.tip || undefined} onClick={() => act(l.what, '')}><Icon name={l.icon} />{l.text}</button>)}
      </nav>
      {pages.map((p, i) => <div key={p.title} className="spage" role="tabpanel" aria-label={p.title} hidden={i !== page}>
        {p.blocks.map((b, k) => <Block key={k} b={b} tables={tables} form={form} id={id} act={act} />)}
      </div>)}
    </div>
  </Frame>;
}
