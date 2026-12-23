/** 回复里的各种块。每块最外层都带 data-kind 和上方间距，左边线槽里的节点画在块自己身上。 */
import { memo, useContext, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react';
import { send } from '../shared/bridge';
import { since, useTicker } from '../shared/clock';
import { secs } from '../shared/format';
import { Html } from '../shared/html';
import { Button, Config, Icon, IconButton, useDisclosure } from '../shared/ui';
import { hold } from './scroll';
import type { Block, BlockOf } from './state';
import { failures, HookLine, ToolRow, useGroup } from './Tools';

interface Mark { cls: string; dy: number; text?: string }
export const Node = ({ cls, dy, text }: Mark) => <i className={`node n-${cls}`} style={{ '--dy': `${dy}px` } as CSSProperties}>{text}</i>;

interface FrameProps { b: Block; gap: number; mark?: Mark; cls?: string; data?: Record<string, string>; children: ReactNode; ref?: RefObject<HTMLDivElement | null> }
function Frame({ b, gap, mark, cls = '', data, children, ref }: FrameProps) {
  return (
    <div ref={ref} className={`blk ${b.folded ? 'folded ' : ''}${cls}`} data-kind={b.kind} style={{ '--gap': `${gap}px` } as CSSProperties} {...data}>
      {mark && <Node {...mark} />}
      {children}
    </div>
  );
}

function Body({ b, answer }: { b: BlockOf<'body'>; answer: boolean }) {
  return (
    <Frame b={b} gap={12} cls="md f" mark={answer ? { cls: 'answer', dy: 12 } : undefined} data={{ 'data-id': b.id }}>
      {b.fixed.map((html, i) => <Html key={i} html={html} />)}
      <Html html={b.tail} />
    </Frame>
  );
}

function Think({ b }: { b: BlockOf<'think'> }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useDisclosure(ref, () => setOpen(true));
  const label = !b.done ? '思考中…' : b.took !== null ? `思考了 ${secs(b.took)}` : `思考过程 ${b.size} 字`;
  return (
    <Frame b={b} ref={ref} gap={12} cls={`think ${open ? 'open' : ''}`} mark={{ cls: 'dot', dy: 13 }}>
      <Button cls="think-btn" onClick={() => { hold(); setOpen(!open); }}><span>{label}</span><Icon name="right" cls="chev" /></Button>
      <div className="think-text f">{b.parts}</div>
    </Frame>
  );
}

function Group({ b }: { b: BlockOf<'group'> }) {
  const ref = useRef<HTMLDivElement>(null);
  const { cls, content } = useGroup(b, ref);
  return <Frame b={b} ref={ref} gap={6} cls={cls} mark={{ cls: `tool ${failures(b) ? 't-bad' : ''}`, dy: 14 }}>{content}</Frame>;
}

function Recovery({ b }: { b: BlockOf<'recovery'> }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useDisclosure(ref, target => { if (target.closest('.rec-body')) setOpen(true); });
  const text = b.details.join('\n');
  return (
    <Frame b={b} ref={ref} gap={10} cls="f" mark={{ cls: 'dot t-muted3', dy: 9 }}>
      <div className="rec-head">
        <Icon name="refresh" />{b.title}
        {text.trim() && <Button cls="link" onClick={() => { hold(); setOpen(!open); }}>{open ? '收起' : '详情'}</Button>}
      </div>
      <div className="rec-body" hidden={!open}>{text}</div>
    </Frame>
  );
}

function Wait({ b }: { b: BlockOf<'wait'> }) {
  const { hint, hintAfter } = useContext(Config);
  useTicker(true);
  const s = Math.floor(since(b.t0));
  return (
    <Frame b={b} gap={14}>
      <div className="wait"><span className="spin" /><span>{b.label} {s} 秒</span></div>
      {b.queue && s >= hintAfter && <div className="wait-hint">{hint}</div>}
    </Frame>
  );
}

const NOTE: Record<string, string> = { in_progress: '进行中', done: '已完成' };

export const BlockView = memo(function BlockView({ b, answer, fold }: { b: Block; answer: boolean; fold?: { open: boolean; toggle: () => void } }) {
  switch (b.kind) {
    case 'body': return <Body b={b} answer={answer} />;
    case 'think': return <Think b={b} />;
    case 'group': return <Group b={b} />;
    case 'tool': return <Frame b={b} gap={6} mark={{ cls: 'tool', dy: 14 }}><ToolRow tool={b.tool} /></Frame>;
    case 'hook': return <Frame b={b} gap={8} mark={{ cls: `dot t-${b.view.failed ? 'bad' : 'muted2'}`, dy: 13 }}><HookLine view={b.view} /></Frame>;
    case 'notice': return <Frame b={b} gap={10} cls="f" mark={{ cls: `dot t-${b.tone}`, dy: 15 }}><div className="notice">{b.text}</div></Frame>;
    case 'recovery': return <Recovery b={b} />;
    case 'step':
      return (
        <Frame b={b} gap={14} cls="step" mark={{ cls: `step ${b.status}`, dy: 14, text: String(b.n) }} data={{ 'data-n': String(b.n), 'data-title': b.title }}>
          <b className="f">{b.title}</b><span>{NOTE[b.status] ?? ''}</span>
        </Frame>
      );
    case 'wait': return <Wait b={b} />;
    case 'retry':
      return (
        <Frame b={b} gap={12} cls="retry f" mark={{ cls: 'dot t-bad', dy: 20 }}>
          <p>{b.message}</p><Button cls="btn" onClick={() => send({ t: 'button', key: b.id, action: 'retry' })}>重试</Button>
        </Frame>
      );
    case 'actions':
      return (
        <Frame b={b} gap={6} cls={`actions ui ${b.pinned ? 'pinned' : ''}`}>
          <IconButton tip="复制" onClick={() => send({ t: 'button', key: b.id, action: 'copy' })}><Icon name="copy" /></IconButton>
          {b.regen && <IconButton tip="重新生成" onClick={() => send({ t: 'button', key: b.id, action: 'regen' })}><Icon name="refresh" /></IconButton>}
        </Frame>
      );
    case 'sum':
      return (
        <Frame b={b} gap={10} mark={{ cls: 'dot', dy: 12 }}>
          <Button cls={`sum ${fold?.open ? 'open' : ''}`} tip={fold?.open ? '收起过程' : '展开过程'} onClick={() => { hold(); fold?.toggle(); }}>
            {b.text}<Icon name="right" cls="chev" />
          </Button>
        </Frame>
      );
  }
});
