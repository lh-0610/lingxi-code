/** 弹窗：确认、提示、报错、填字、多选一（dialog），和带标题栏、底栏的大框（sheet：看全文、编辑固定限制）。样子照 ui/dialogs.py。

    只画、只报按了哪个按钮的编号和框里的字；代表什么、回车算哪个由 Python 定。字全是纯文本。 */
import { useLayoutEffect, useRef, useState, type FormEvent, type MouseEvent } from 'react';
import { focus as idle, rightClick } from '../composer/editor';
import { selectAll } from '../panels/Background';
import { send } from '../shared/bridge';
import { Icon } from '../shared/ui';
import type { PopupField, PopupView } from '../protocol.gen';
import { counts, opened, pointed } from './keyboard';

export interface Note { note: string; bad: boolean; ok: boolean }

const COPIED_MS = 1500;

function Copy({ id, label }: { id: string; label: string }) {
  const [done, setDone] = useState(false);
  useLayoutEffect(() => {
    if (!done) return;
    const t = setTimeout(() => setDone(false), COPIED_MS);
    return () => clearTimeout(t);
  }, [done]);
  return <button type="button" className="pcopy" onClick={() => { send({ t: 'popupCopy', id }); setDone(true); }}>{done ? '已复制' : label}</button>;
}

/** 要填的框。选字期间不报，选定了才报。 */
function Field({ id, field: f }: { id: string; field: PopupField }) {
  const say = (e: FormEvent<HTMLInputElement | HTMLTextAreaElement>) => send({ t: 'popupText', id, text: e.currentTarget.value });
  const same = {
    className: 'pinput', defaultValue: f.text, placeholder: f.placeholder, 'aria-label': f.label || undefined, spellCheck: false, onContextMenu: rightClick,
    onInput: (e: FormEvent<HTMLInputElement | HTMLTextAreaElement>) => { if (!(e.nativeEvent as InputEvent).isComposing) say(e); }, onCompositionEnd: say,
  };
  return <label className="pfield">
    {f.label && <span className="pcap">{f.label}</span>}
    {f.multiline ? <textarea {...same} style={{ height: f.rows * 22 + 22 }} /> : <input type="text" autoComplete="off" {...same} />}
  </label>;
}

/** 能选、能右键复制的一段字。 */
export const pick = (e: MouseEvent) => {
  const at = (e.target as Element).closest('[data-pick]');
  e.preventDefault();
  e.stopPropagation();
  if (!at) return;
  selectAll.last = at;
  send({ t: 'textMenu', x: Math.round(e.clientX), y: Math.round(e.clientY), text: getSelection()?.toString() ?? '' });
};

export function Dialog({ view: v, note }: { view: PopupView; note: Note }) {
  const ref = useRef<HTMLDivElement>(null);
  const { id, danger = false, buttons = [], glyph = '', tone = 'info' } = v;
  const field = () => ref.current!.querySelector<HTMLInputElement | HTMLTextAreaElement>('.pinput');
  const text = () => field()?.value ?? '';
  useLayoutEffect(() => {
    send({ t: 'popupDrawn', id });
    return opened({ id, el: ref.current!, menu: false, danger, text, first: () => field() ?? ref.current!.querySelector<HTMLElement>(`[data-key="${v.focus}"]`) }, idle);
  }, []);
  const close = <button type="button" className="pclose" tabIndex={-1} aria-label="关闭" title="关闭（Esc）" onClick={() => send({ t: 'popupClose', id })}>
    <svg viewBox="0 0 16 16"><path d="M4 4l8 8M12 4l-8 8" /></svg></button>;
  const keys = buttons.map(b => (
    <button key={b.key} type="button" data-key={b.key} className={`pbtn ${b.look}`} disabled={b.look === 'primary' && !note.ok}
      onClick={() => { if (counts(id)) send({ t: 'popupPress', id, key: b.key, text: text() }); }}>{b.text}</button>));
  const rows = v.stacked ? <div className="pstack">{keys}</div> : keys;
  const box = v.field && <><Field id={id} field={v.field} />{note.note && <div className={`pnote ${note.bad ? 'bad' : ''}`} role="status">{note.note}</div>}</>;
  const frame = { ref, role: danger ? 'alertdialog' : 'dialog', 'aria-modal': true, 'aria-labelledby': `t-${id}`, tabIndex: -1, onPointerDown: () => pointed(id), onContextMenu: pick } as const;

  if (v.kind === 'sheet') {
    return <div {...frame} className={`psheet ${v.field ? 'edit' : ''}`}>
      <header><b id={`t-${id}`}>{v.title}</b>{close}</header>
      <div className="psbody">
        {v.info && <div className="pinfo" title={v.infoTip}>{v.info}</div>}
        {v.text !== undefined && <pre className="plong" data-pick tabIndex={0}>{v.text}</pre>}
        {box}
      </div>
      <footer>{v.copyable && <Copy id={id} label="复制全部" />}{keys}</footer>
    </div>;
  }
  return <div {...frame} className={`pcard ${tone} ${glyph ? 'lead' : ''}`}>
    {close}
    <div className="pmid">
      <div className="phead">
        {glyph && <span className="ptile"><Icon name={`dlg-${glyph}`} /></span>}
        <div className="pwords">
          <b id={`t-${id}`} data-pick>{v.title}</b>
          {v.text && <div className="ptext" data-pick>{v.text}</div>}
          {v.info && <div className="pinfo" data-pick>{v.info}</div>}
          {!!v.bullets?.length && <ul data-pick>{v.bullets.map(([head, path], i) => <li key={i}>{head}{path && <code>{path}</code>}</li>)}</ul>}
        </div>
      </div>
      {v.banner && <div className="pbanner"><Icon name="dlg-info" /><span>{v.banner}</span></div>}
      {v.detail && <div className="pdetail">
        <div className="pcaprow"><span className="pcap">{v.detailLabel}</span>{v.copyable && <Copy id={id} label="复制" />}</div>
        <pre data-pick>{v.detail}</pre>
      </div>}
      {v.footnote && <div className="pinfo pfoot">{v.footnote}</div>}
      {box}
      {v.check && <label className="ptick"><input type="checkbox" onChange={e => send({ t: 'popupCheck', id, on: e.currentTarget.checked })} />{v.check}</label>}
    </div>
    <footer>{rows}</footer>
  </div>;
}
