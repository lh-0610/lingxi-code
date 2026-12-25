/** 设置窗口：左边分类，右边一页页表单和列表，底下取消 / 保存。写什么、有哪些项全由 Python 给（control/settings_form.py）。
    列表里的按钮（撤销、编辑、开关……）当场就做，表单里填的点了「保存」才交。 */
import { useLayoutEffect, useRef, useState } from 'react';
import { send } from '../shared/bridge';
import { Icon } from '../shared/ui';
import type { PopupView } from '../protocol.gen';
import { Block, useTables, type Act } from './Blocks';
import type { Note } from './Dialog';
import { Frame, useForm, useNews } from './Form';
import { counts } from './keyboard';

export function SettingsBox({ view: v, note }: { view: PopupView; note: Note }) {
  const { id } = v, pages = v.pages!;
  const [page, setPage] = useState(v.page ?? 0);
  const tables = useTables(id);
  const body = useRef<HTMLDivElement>(null);
  const form = useForm(id, pages.flatMap(p => p.blocks.flatMap(b => b.fields ?? [])));
  const [wrong, setWrong] = useState('');                 // 翻到填得不对的那一项
  useNews(id, news => {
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
        {p.blocks.map((b, k) => <Block key={k} b={b} tables={tables} form={form} id={id} act={act} shown={i === page} />)}
      </div>)}
    </div>
  </Frame>;
}
