/** 排队面板：这个会话里等着发的消息。只画和报告点了什么，条目能做什么由 Python 给。 */
import { useEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react';
import type { QueueRow, QueueView } from '../protocol.gen';
import { focus, isComposing, rightClick, tell } from './editor';

const keepFocus = (e: MouseEvent) => e.preventDefault();

/** 就地改一条：Enter 保存，Shift+Enter 换行，Esc 取消。没保存之前这条不会被发出去。 */
function Edit({ text }: { text: string }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const el = ref.current!;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
    return focus;
  }, []);
  const save = () => tell({ t: 'queueSave', text: ref.current!.value });
  const key = (e: KeyboardEvent) => {
    if (isComposing(e.nativeEvent)) return;
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); save(); }
    else if (e.key === 'Escape') { e.preventDefault(); tell({ t: 'queueCancel' }); }
  };
  return (
    <div className="qedit">
      <textarea ref={ref} defaultValue={text} aria-label="编辑排队消息" spellCheck={false} onKeyDown={key} onContextMenu={rightClick} />
      <div className="qbtns">
        <span className="hintline">Enter 保存，Shift+Enter 换行，Esc 取消</span>
        <button type="button" className="qact" onClick={() => tell({ t: 'queueCancel' })}>取消</button>
        <button type="button" className="qact main" onClick={save}>保存</button>
      </div>
    </div>
  );
}

function Row({ row: r, n, busy }: { row: QueueRow; n: number; busy: boolean }) {
  if (r.editing) return <div className="qrow"><Edit text={r.text} /></div>;
  return (
    <div className="qrow" data-id={r.id}>
      <div className="qline">
        <span className="qnum">{n}</span>
        <span className="qwords" title={r.tip}>
          {r.quoteCount > 0 && <span className={`qquote ${r.body ? '' : 'alone'}`}>{r.quotes[0]}</span>}
          {r.quoteCount > 1 && <span className="qmore">等 {r.quoteCount} 段</span>}
          {r.body && <span className="qbody">{r.body}</span>}
        </span>
        {r.label && <span className="qlabel" style={{ color: `var(--${r.tone})` }}>{r.label}</span>}
        {r.buttons.map(b => (
          <button key={b.action} type="button" className={`qact ${b.primary ? 'main' : ''}`} title={b.tip} tabIndex={-1} disabled={busy && b.action === 'edit'}
            onMouseDown={keepFocus} onClick={() => tell({ t: 'queueAction', id: r.id, action: b.action })}>{b.text}</button>
        ))}
        {r.result && <span className="qresult">{r.result}</span>}
      </div>
      {r.note && <div className="qnote" title={r.note}>{r.note}</div>}
    </div>
  );
}

export function Queue({ view: v }: { view: QueueView }) {
  const [showDone, setShowDone] = useState(false);
  const rows = showDone ? [...v.rows, ...v.done] : v.rows;
  const busy = v.rows.some(r => r.editing);
  return (
    <div className={`queue ${v.paused ? 'paused' : ''}`}>
      <div className="qhead">
        <b>{v.title}</b><span>{v.state}</span>
        {v.paused && <button type="button" className="qresume" title="从暂停处继续，按顺序发送排队的内容" tabIndex={-1} onMouseDown={keepFocus} onClick={() => tell({ t: 'queueResume' })}>继续发送</button>}
      </div>
      <div className="qrows">{rows.map((r, i) => <Row key={r.id} row={r} n={i + 1} busy={busy} />)}</div>
      {v.done.length > 0 && <button type="button" className="qdone" tabIndex={-1} onMouseDown={keepFocus} onClick={() => setShowDone(!showDone)}>已发送 {v.done.length} 条　{showDone ? '收起' : '展开'}</button>}
    </div>
  );
}
