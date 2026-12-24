/** 表单：自定义模型、命令、钩子三个编辑框（form），设置窗口（Settings.tsx）里的每一项也是它画的。有哪些项、写什么字由 Python 给。

    填了什么只留在这里，点「保存」才一次交上去，只交动过的。已经存着的密钥不在页面上：只知道填没填过、末四位是什么，点了眼睛才要那一个，
    收起来就丢掉；没动过的不交，点「清空」（或者看着它删光）才算要清掉。对不对、存不存得成由 Python 说。 */
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { focus as idle, rightClick } from '../composer/editor';
import { send } from '../shared/bridge';
import { Icon } from '../shared/ui';
import type { FieldPatch, FormField, OuterOp, PopupView, SetButton } from '../protocol.gen';
import { pick, type Note } from './Dialog';
import { counts, opened, pointed } from './keyboard';

export type Values = Record<string, string | boolean>;
export type SetAction = SetButton['what'];
export type News = Extract<OuterOp, [op: 'formSecret' | 'formSet' | 'formBad' | 'settingsList', ...unknown[]]>;

/** Python 单独捎给哪张表单的。不放进共用的状态里：密钥跟着表单一起没。 */
const boxes = new Set<(news: News) => void>();
export const deliver = (news: News) => boxes.forEach(box => box(news));
export function useNews(id: string, on: (news: News) => void) {
  const latest = useRef(on);
  latest.current = on;
  useLayoutEffect(() => {
    const box = (news: News) => { if (news[1] === id) latest.current(news); };
    boxes.add(box);
    return () => { boxes.delete(box); };
  }, [id]);
}

export type FormState = ReturnType<typeof useForm>;

export function useForm(id: string, fields: FormField[], swaps: PopupView['swaps'] = {}) {
  const [draft, setDraft] = useState<Values>({});                       // 动过的
  const [seen, setSeen] = useState<Record<string, string>>({});         // 点了眼睛要来的密钥
  const [eyes, setEyes] = useState<Record<string, boolean>>({});
  const [bad, setBad] = useState<string[]>([]);
  const latest = useRef(draft);
  latest.current = draft;

  const was = (f: FormField) => (f.kind === 'bool' ? f.on ?? false : f.kind === 'secret' ? seen[f.key] ?? '' : f.value ?? '');
  const without = <T,>(all: Record<string, T>, key: string) => { const { [key]: _gone, ...rest } = all; return rest; };
  /** 改成 value；改回原样就不算动过。 */
  const put = (f: FormField, value: string | boolean) => {
    setBad(keys => keys.filter(k => k !== f.key));
    setDraft(d => (value === was(f) ? without(d, f.key) : { ...d, [f.key]: value }));
  };
  const patches: Record<string, FieldPatch> = {};
  for (const [key, byValue] of Object.entries(swaps)) {
    const f = fields.find(x => x.key === key);
    Object.assign(patches, f && byValue[String(draft[key] ?? was(f))]);
  }
  useNews(id, news => {
    if (news[0] === 'formSecret' && eyes[news[2]] && latest.current[news[2]] === undefined) setSeen(s => ({ ...s, [news[2]]: news[3] }));
    if (news[0] === 'formSet') { const f = fields.find(x => x.key === news[2]); if (f) put(f, news[3]); }
    if (news[0] === 'formBad') setBad(news[2]);
  });
  return {
    id, draft, latest, eyes, bad, put,
    now: (f: FormField) => draft[f.key] ?? was(f),
    drawn: (f: FormField): FormField => ({ ...f, ...patches[f.key] }),
    /** 存着的密钥：保存时清掉 / 又不动它了。 */
    wipe: (key: string) => { setSeen(s => without(s, key)); setDraft(d => ({ ...d, [key]: '' })); },
    keep: (key: string) => { setSeen(s => without(s, key)); setDraft(d => without(d, key)); },
    look(f: FormField) {
      const on = !eyes[f.key];
      setEyes(e => ({ ...e, [f.key]: on }));
      if (!on) setSeen(s => without(s, f.key));
      else if (f.filled && draft[f.key] === undefined) send({ t: 'formReveal', id, key: f.key });
    },
  };
}

function Secret({ f, form }: { f: FormField; form: FormState }) {
  const typed = form.draft[f.key], shown = !!form.eyes[f.key];
  const said = !f.filled ? f.hint : typed === '' ? '保存后清掉' : f.tail ? `已填，末四位 ${f.tail}；不改就留着` : '已填；不改就留着';
  return <div className="fline">
    <input {...same(f, form)} type={shown ? 'text' : 'password'} autoComplete="new-password" value={form.now(f) as string} placeholder={said}
      onChange={e => form.put(f, e.currentTarget.value)} />
    <button type="button" className="fside" aria-pressed={shown} title="显示 / 隐藏" onClick={() => form.look(f)}>{shown ? '隐藏' : '显示'}</button>
    {f.filled && (typed === undefined
      ? <button type="button" className="fside" title="把存着的清掉（点「保存」以后）" onClick={() => form.wipe(f.key)}>清空</button>
      : <button type="button" className="fside" title="不改了，留着原来的" onClick={() => form.keep(f.key)}>撤销</button>)}
  </div>;
}

const same = (f: FormField, form: FormState) => ({
  'data-field': f.key, className: `fbox ${f.mono ? 'mono' : ''}`, 'aria-label': f.label, 'aria-invalid': form.bad.includes(f.key) || undefined, disabled: f.off, spellCheck: false,
  onContextMenu: rightClick,
});

/** 并排几块选一块。用原生的单选框：方向键归浏览器管（keyboard.ts 在最前面截着，自己写的键盘处理收不到按键）。 */
function Parts({ f, form }: { f: FormField; form: FormState }) {
  const now = form.now(f);
  return <div className="fline"><div className="fparts" role="radiogroup" aria-label={f.label}>
    {f.options!.map(o => <label key={o.value}><input type="radio" value={o.value} name={`${form.id}-${f.key}`} data-field={o.value === now ? f.key : undefined} checked={o.value === now}
      disabled={f.off || !o.enabled} onChange={() => form.put(f, o.value)} />{o.text}</label>)}
  </div>{f.note && <span className="fnote">{f.note}</span>}</div>;
}

export function Field({ f: given, form, act }: { f: FormField; form: FormState; act?: (what: SetAction, key: string) => void }) {
  const f = form.drawn(given), now = form.now(f);
  if (f.kind === 'bool') {
    return <div className="field"><label className="ftick"><input type="checkbox" data-field={f.key} checked={now as boolean} disabled={f.off}
      onChange={e => form.put(f, e.currentTarget.checked)} />{f.label}</label>{f.note && <div className="fnote">{f.note}</div>}</div>;
  }
  const box: ReactNode = f.kind === 'secret' ? <Secret f={f} form={form} />
    : f.kind === 'parts' ? <Parts f={f} form={form} />
    : f.kind === 'lines' ? <textarea {...same(f, form)} style={{ height: f.height, minHeight: f.height }} value={now as string} placeholder={f.hint}
      onChange={e => form.put(f, e.currentTarget.value)} />
    : f.kind === 'pick' ? <select {...same(f, form)} onContextMenu={undefined} value={now as string} onChange={e => form.put(f, e.currentTarget.value)}>
      {f.options!.map(o => <option key={o.value} value={o.value} disabled={!o.enabled}>{o.text}</option>)}</select>
    : <input {...same(f, form)} type="text" autoComplete="off" value={now as string} placeholder={f.hint} onChange={e => form.put(f, e.currentTarget.value)} />;
  if (f.unit) return <div className="field fline"><span className="flabel">{f.label}</span>{box}<span className="flabel">{f.unit}</span></div>;
  return <div className="field">
    <span className="flabel">{f.label}</span>
    {f.kind === 'folder' ? <div className="fline">{box}<button type="button" className="fside" onClick={() => act?.('browse', f.key)}>浏览…</button></div> : box}
    {f.note && f.kind !== 'parts' && <div className="fnote">{f.note}</div>}
  </div>;
}

/** 外框：标题栏、中间、底栏的说明和按钮。回车算「保存」（焦点在「取消」上就是取消）。 */
export function Frame({ view: v, note, form, cls, first, children }: {
  view: PopupView; note: Note; form: FormState; cls: string; first: (el: HTMLElement) => HTMLElement | null; children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const { id } = v;
  const save = () => send({ t: 'formSave', id, values: form.latest.current });
  const no = (key: string) => send({ t: 'popupPress', id, key, text: '' });
  useLayoutEffect(() => {
    send({ t: 'popupDrawn', id });
    return opened({ id, el: ref.current!, menu: false, danger: false, text: () => '', first: () => first(ref.current!), enter: on => (on && on !== 'save' ? no(on) : save()) }, idle);
  }, []);
  return <div ref={ref} className={`psheet fsheet ${cls}`} role="dialog" aria-modal aria-labelledby={`t-${id}`} tabIndex={-1} onPointerDown={() => pointed(id)} onContextMenu={pick}>
    <header><b id={`t-${id}`}>{v.title}</b><button type="button" className="pclose" tabIndex={-1} aria-label="关闭" title="关闭（Esc）" onClick={() => send({ t: 'popupClose', id })}>
      <svg viewBox="0 0 16 16"><path d="M4 4l8 8M12 4l-8 8" /></svg></button></header>
    {v.banner && <div className="pbanner fbanner"><Icon name="dlg-info" /><span>{v.banner}</span></div>}
    {children}
    <footer>
      <span className={`ffoot ${note.note ? (note.bad ? 'bad' : 'tell') : ''}`} role="status">{note.note || v.foot}</span>
      {v.buttons!.map(b => <button key={b.key} type="button" data-key={b.key} className={`pbtn ${b.look}`}
        onClick={() => { if (counts(id)) (b.key === 'save' ? save() : no(b.key)); }}>{b.text}</button>)}
    </footer>
  </div>;
}

export function FormBox({ view: v, note }: { view: PopupView; note: Note }) {
  const form = useForm(v.id, v.fields!, v.swaps);
  return <Frame view={v} note={note} form={form} cls="small" first={el => el.querySelector<HTMLElement>(`[data-field="${v.focus}"]`)}>
    <div className="fbody">{v.fields!.map(f => <Field key={f.key} f={f} form={form} />)}</div>
  </Frame>;
}
