import { memo, useRef, type MouseEvent, type ReactNode } from 'react';
import type { TaskEvidence, TaskFile, TaskRequest, TaskStatus, TaskStep, TaskView } from '../protocol.gen';
import { send } from '../shared/bridge';
import { useScrolled } from './scrolled';

const keepFocus = (e: MouseEvent) => e.preventDefault();
export const color = (key: string) => ({ color: `var(--${key.replaceAll('_', '-')})` });

const Btn = ({ cls = 'pbtn', tip, run, children }: { cls?: string; tip?: string; run: () => void; children: ReactNode }) =>
  <button type="button" className={cls} title={tip} onMouseDown={keepFocus} onClick={run}>{children}</button>;

const Section = ({ title, side, children }: { title: string; side?: ReactNode; children: ReactNode }) =>
  <section><header><h3>{title}</h3>{side}</header>{children}</section>;

const Request = ({ r }: { r: TaskRequest }) => (
  <div title={r.full || undefined}><b>{r.label}</b>（<span className="tmuted">{r.id}</span>{r.note && <span className="twarn">{r.note}</span>}）：{r.text}</div>
);

const MARKS = { done: '完成', in_progress: '进行中', pending: '待办' };
const Step = memo(function Step({ step: s, running }: { step: TaskStep; running: boolean }) {
  return (
    <button type="button" className={`tstep ${s.status}`} title={s.status === 'pending' ? '这一步还没开始' : '在对话里找到这一步'}
      onMouseDown={keepFocus} onClick={() => send({ t: 'taskStep', key: s.key })}>
      <i className={running ? 'run' : ''} role="img" aria-label={MARKS[s.status]}>{s.status === 'done' && <svg viewBox="0 0 14 14"><path d="M4.4 7.3L6.2 9 9.6 5" /></svg>}</i>
      <span>{s.text}</span>
    </button>
  );
});

const File = memo(function File({ file: f }: { file: TaskFile }) {
  return (
    <button type="button" className="tfile" title={`${f.path}\n点开看此刻相对上次提交的差异`} onMouseDown={keepFocus} onClick={() => send({ t: 'taskFile', key: f.key })}>
      <span className="tpath"><Middle text={f.path} /></span>
      <span className="tstat">{f.fresh && <span className="tmuted">新文件</span>}{f.added !== null && <span className="tok">+{f.added}</span>}{f.removed !== null && !f.fresh && <span className="tbad">−{f.removed}</span>}</span>
    </button>
  );
});

/** 太长从中间省略：后一截（文件名）留全，省前面的。 */
export function Middle({ text }: { text: string }) {
  const at = Math.max(text.lastIndexOf('/'), text.lastIndexOf('\\')) + 1;
  return <>{at > 0 && <span className="mhead">{text.slice(0, at)}</span>}<span className="mtail">{text.slice(at)}</span></>;
}

const Status = ({ s }: { s: TaskStatus }) => <div className="tstatus">
  <div><span className={s.bold ? 'tstrong' : ''} style={color(s.color)}>{s.text}</span>{s.rest && <span className="tmuted">{s.rest}</span>}</div>
  {s.items.map((it, i) => <div key={i}>• <span style={color(s.color)}>{it}</span></div>)}
  {s.more && <div>{s.more}</div>}
</div>;

interface Props {
  scene: number; task: TaskView | null; running: boolean;
  evidence: { rows: TaskEvidence[]; more: string }; files: { rows: TaskFile[]; total: number; more: string };
}

export function Task({ scene, task: t, running, evidence, files }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  useScrolled('task', ref);
  const limits = () => send({ t: 'taskLimits', scene });
  return <>
    <div className="ttop"><h2>任务目标与计划</h2>{t && <span>{t.progress}</span>}</div>
    {t?.percent != null && <div className="tbar" role="progressbar" aria-label="计划进度" aria-valuenow={t.percent}><i style={{ width: `${t.percent}%` }} /></div>}
    <div ref={ref} className="tscroll">
      {!t && <div className="tempty"><b>还没有任务</b>
        <p>开始一件需要几步才能做完的事，这里会列出你的要求、执行计划、验证状态和证据。普通问答不会出现在这里。</p>
        <Btn tip="先写下必须遵守的限制（如必须兼容 Windows），之后的任务都会照着做" run={limits}>添加固定限制</Btn></div>}
      {t?.switched && <div className="tswitch"><span>{t.switched}</span><Btn run={() => send({ t: 'taskUndo', key: t.undo })}>撤销任务切换</Btn></div>}
      {t && <Section title="要求与固定限制" side={<Btn run={limits}>编辑限制</Btn>}>
        <div className="ttext">{t.requests.length ? t.requests.map((r, i) => <Request key={i} r={r} />) : <div className="tmuted">暂无关联的用户需求来源</div>}</div>
        <div className="ttext">{t.limits.length ? <><div><b>固定限制</b>（严格遵守）：</div>{t.limits.map((c, i) => <div key={i}>• {c}</div>)}</> : <div className="tmuted">暂无固定限制（点击上方编辑添加）</div>}</div>
      </Section>}
      {t && t.steps.length > 0 && <Section title="执行计划步骤">
        <div className="tsteps">{t.steps.map(s => <Step key={s.key} step={s} running={running && s.status === 'in_progress'} />)}</div>
        {(t.change.summary || t.change.reason) && <div className="tchange">{t.change.summary && <><b>变化</b>：{t.change.summary}</>}{t.change.summary && t.change.reason && '；'}{t.change.reason && <><b>原因</b>：{t.change.reason}</>}</div>}
      </Section>}
      {files.total > 0 && <Section title="改动的文件" side={<span title="这一轮写过的文件；上一轮还没验证完的也会带过来。行数是此刻相对上次提交的差异">{files.total} 个</span>}>
        <div className="tfiles">{files.rows.map(f => <File key={f.key} file={f} />)}</div>
        {files.more && <Btn cls="tmore" run={() => send({ t: 'taskMore', what: 'files' })}>{files.more}</Btn>}
      </Section>}
      {t && <Section title="执行与验证状态"><Status s={t.status} /></Section>}
      {t && <Section title="验证证据">
        {evidence.rows.length ? evidence.rows.map((r, i) => <div key={i} className="tproof"><code>{r.name}</code><span style={color(r.color)}>{r.label}</span></div>) : <div className="ttext tmuted">还没有检查记录</div>}
        {evidence.more && <Btn cls="tmore" run={() => send({ t: 'taskMore', what: 'evidence' })}>{evidence.more}</Btn>}
      </Section>}
    </div>
  </>;
}
