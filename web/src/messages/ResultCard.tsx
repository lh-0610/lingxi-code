/** 运行结果卡：结论由 result_view.describe() 算好，这里只画。收着是一行，点开是详情。 */
import { memo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { send } from '../shared/bridge';
import { Button, Icon } from '../shared/ui';
import { hold } from './scroll';
import type { Card } from './state';
import type { CheckRow } from './types';

const MARK: Record<string, string> = { ok: '✓', running: '✓', bad: '✕' };
const NODE_TONE: Record<string, string> = { ok: 'indigo', running: 'indigo', bad: 'bad', warn: 'orange', interrupted: 'orange' };
const STATUS: Record<string, string> = { passed: 'ok', failed: 'bad', error: 'bad', timeout: 'orange' };
const STALE = '标为已过期的检查在其之后又有文件改动，结论不再代表当前代码。';
const FOLD_FILES = 6;

function Check({ row: r }: { row: CheckRow }) {
  const note = [r.detail, r.summary?.split('\n')[0]].filter(Boolean).join(' · ');
  return (
    <div className={`chk t-${r.stale || r.superseded ? 'muted' : STATUS[r.status] ?? 'muted'}`}>
      <i /><span>{r.checker}{r.path && ` · ${r.path}`}</span>
      <em>{r.label}{r.stale ? '（已过期）' : r.superseded ? '（已被复查取代）' : ''}</em>
      {note && <small>{note}</small>}
    </div>
  );
}

export const ResultCard = memo(function ResultCard({ card }: { card: Card }) {
  const v = card.view, tone = v.tone || 'muted';
  const [open, setOpen] = useState(v.default_open !== false);
  const [allFiles, setAllFiles] = useState(!v.files_folded);
  const [oldChecks, setOldChecks] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const act = (action: 'diff' | 'output' | 'continue') => () => send({ t: 'card', key: card.id, action });

  const files = v.files ?? [], shown = allFiles ? files : files.slice(0, FOLD_FILES);
  const checks = v.primary_rows ?? v.validations ?? [], folded = v.primary_rows ? v.folded_rows ?? [] : [];
  const buttons: ReactNode = (v.resumable || v.can_view_diff || v.can_view_output) && (
    <div className="btns">
      {v.resumable && <Button cls="btn main" disabled={!card.go.enabled} onClick={act('continue')}>{card.go.text}</Button>}
      {v.can_view_diff && <Button cls="btn" onClick={act('diff')}>查看改动</Button>}
      {v.can_view_output && <Button cls="btn" onClick={act('output')}>查看验证输出</Button>}
    </div>
  );
  return (
    <div ref={ref} className={`card blk ${tone} ${open ? 'open' : ''}`} style={{ '--gap': '14px' } as CSSProperties}>
      <i className={`node n-result t-${NODE_TONE[tone] ?? 'muted3'}`} style={{ '--dy': '20px' } as CSSProperties}>{MARK[tone] ?? '!'}</i>
      <div className="card-h ui" onClick={() => { hold(); setOpen(!open); }}>
        <i className="mark">{MARK[tone] ?? '!'}</i>
        <b title={v.title}>{v.short_title || v.title}</b>
        <span className="m">{v.meta?.length ? `· ${v.meta.join(' · ')}` : ''}</span>
        {v.display_source === 'restored' && <span className="tag" title="上次运行的结果">上次</span>}
        {v.can_view_diff && <Button cls="link" onClick={act('diff')}>查看改动</Button>}
        <Icon name="right" cls="chev" />
      </div>
      <div className="card-b">
        {v.reason && <div>{v.reason}</div>}
        {/* 没做完的卡：先说停在哪、给「继续任务」，长长的清单放后面 */}
        {v.resumable && <>{v.resume_lines?.map((t, i) => <div key={i}>{t}</div>)}{buttons}</>}
        {files.length > 0 && <>
          <div className="cap">{v.files_caption}</div>
          <div className="flist">
            {shown.map(p => <Button key={p} cls="" tip="在右侧看这个文件的改动" onClick={() => send({ t: 'card', key: card.id, action: 'file', path: p })}>{p}</Button>)}
            {shown.length < files.length && <Button cls="soft" onClick={() => setAllFiles(true)}>展开全部（另有 {files.length - shown.length} 个）</Button>}
          </div>
        </>}
        {checks.length > 0 && <>
          <div className="cap">实际执行的检查</div>
          {checks.map((r, i) => <Check key={i} row={r} />)}
          {checks.some(r => r.stale) && <div className="orange">{STALE}</div>}
          {folded.length > 0 && <>
            <Button cls="soft start" onClick={() => setOldChecks(!oldChecks)}>{oldChecks ? '⌄' : '›'} {v.folded_note || `还有 ${folded.length} 条更早的检查记录`}</Button>
            {oldChecks && <div>{folded.map((r, i) => <Check key={i} row={r} />)}</div>}
          </>}
        </>}
        {v.has_pending && <><div className="orange">待验证</div><div>{v.pending_reason || '存在尚未验证的改动'}</div></>}
        {v.usage_lines?.map((t, i) => <div key={i} className="soft">{t}</div>)}
        {v.save_note && <div className="red">{v.save_note}</div>}
        {!v.resumable && buttons}
      </div>
    </div>
  );
});
