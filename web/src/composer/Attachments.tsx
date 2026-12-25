/** 输入框上面的引用卡和待发送的图片。 */
import type { MouseEvent } from 'react';
import type { Attachment, QuoteItem } from '../protocol.gen';
import { tell } from './editor';

const CROSS = <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"><path d="M4 4l8 8M12 4l-8 8" /></svg>;
const keepFocus = (e: MouseEvent) => e.preventDefault();

function Remove({ tip, onClick }: { tip: string; onClick: () => void }) {
  return <button type="button" className="x" title={tip} aria-label={tip} tabIndex={-1} onMouseDown={keepFocus} onClick={onClick}>{CROSS}</button>;
}

export function Quotes({ items }: { items: QuoteItem[] }) {
  return items.map(q => (
    <div key={q.key} className="qcard">
      <div className="qtext" title={(q.reply ? `${q.text}\n\n回复：${q.reply}` : q.text).slice(0, 2000)}>{q.text}</div>
      {q.reply && <span className="qreply">附带回复</span>}
      <Remove tip="去掉这段引用" onClick={() => tell({ t: 'removeQuote', key: q.key })} />
    </div>
  ));
}

/** 一排小条，悬停看大图。 */
export function Images({ items }: { items: Attachment[] }) {
  if (!items.length) return null;
  return (
    <div className="images">
      {items.map(x => (
        <div key={x.key} className="attach">
          <span className="mini" style={{ backgroundImage: x.src && `url("${x.src}")` }} />
          <span className="name">{x.name}</span>
          <Remove tip="移除这张图片" onClick={() => tell({ t: 'removeImage', key: x.key })} />
          <div className="peek">{x.src && <img src={x.src} width={240} alt="" />}<div>{x.path}</div></div>
        </div>
      ))}
    </div>
  );
}
