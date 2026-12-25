/** 一轮对话：用户的一句话，加上这一轮里的回复、图片和结果卡，左边一条线串起来。 */
import { Fragment, memo, useCallback, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { send } from '../shared/bridge';
import { since, useTicker } from '../shared/clock';
import { secs } from '../shared/format';
import { Button, Icon, IconButton, useDisclosure } from '../shared/ui';
import { BlockView, Node } from './blocks';
import { ResultCard } from './ResultCard';
import { hold } from './scroll';
import type { Round, Turn, User } from './state';
import { markRound, watchRound } from './timeline';

function Quote({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useDisclosure(ref, () => setOpen(true));
  return <div ref={ref} className={`quote ${open ? 'open' : ''}`} onClick={() => { if (getSelection()?.isCollapsed) setOpen(!open); }}>{text}</div>;
}

const Said = ({ cls, parts }: { cls: string; parts: User['parts'] }) => <div className={cls}>{parts.map(([at, text], i) => (at ? <b key={i}>{text}</b> : text))}</div>;

function Command({ name, args, full }: NonNullable<User['command']>) {
  const [open, setOpen] = useState(false);
  return <>
    <div className="cmd"><b>{name}</b>{args && <> <span>{args}</span></>}</div>
    <Button cls="link flush" onClick={() => { hold(); setOpen(!open); }}>{open ? '▾ 收起发出去的全文' : '▸ 展开看发出去的全文'}</Button>
    {open && <div className="cmd-full">{full}</div>}
  </>;
}

const USER_ACTIONS = [
  ['pen', '编辑并重发', 'edit'], ['undo', '回退到这里（丢弃这一轮及之后）', 'rewind'],
  ['fork', '从这里分叉新对话', 'fork'], ['bookmark', '存成命令（以后打 / 就能再发）', 'save'],
] as const;

const UserMessage = memo(function UserMessage({ user: u }: { user: User }) {
  return (
    <div className="user blk" style={{ '--gap': '0px' } as CSSProperties}>
      <Node cls="user" dy={19} />
      <div className="bubble f">
        {u.command ? <Command {...u.command} /> : <>
          {u.quotes.map((q, i) => <Fragment key={i}><Quote text={q.text} />{q.reply.length > 0 && <Said cls="utext ureply" parts={q.reply} />}</Fragment>)}
          {(u.parts.length > 0 || !u.quotes.length) && <Said cls="utext" parts={u.parts} />}
        </>}
      </div>
      {u.index !== null && (
        <div className="uact">
          {USER_ACTIONS.map(([icon, tip, action]) => (
            <IconButton key={action} tip={tip} onClick={() => send({ t: 'user', action, index: u.index! })}><Icon name={icon} /></IconButton>
          ))}
        </div>
      )}
    </div>
  );
});

function Meta({ t }: { t: Turn }) {
  const running = t.live && t.took === null;
  useTicker(running);
  if (!t.model && !t.mode && !t.live) return null;
  return (
    <div className="meta">
      {t.model && <span>{t.model}</span>}
      {t.mode && <span>{t.mode}</span>}
      {t.live && <span>{running ? `进行中 ${secs(since(t.t0))}` : `用时 ${secs(t.took!)}`}</span>}
    </div>
  );
}

const TurnView = memo(function TurnView({ turn: t, last }: { turn: Turn; last: boolean }) {
  const [open, setOpen] = useState(false);                    // 收起的过程点开了没有
  const ref = useRef<HTMLDivElement>(null);
  useDisclosure(ref, target => { if (target.closest('.folded')) setOpen(true); });
  const toggle = useCallback(() => setOpen(o => !o), []);
  const fold = useMemo(() => ({ open, toggle }), [open, toggle]);
  // 这一轮的最终回答：最后一段回复里、最后看得见的一块是正文。停在工具上、报了错的不算
  const end = last ? t.blocks.findLast(b => b.kind !== 'actions' && (open || !b.folded)) : undefined;
  return (
    <div ref={ref} className={`turn ${open ? 'unfolded' : ''}`}>
      <Meta t={t} />
      {t.blocks.map(b => <BlockView key={b.id} b={b} answer={b === end && b.kind === 'body'} fold={b.kind === 'sum' ? fold : undefined} />)}
    </div>
  );
});

export const RoundView = memo(function RoundView({ round: r }: { round: Round }) {
  const ref = useRef<HTMLElement>(null);
  useLayoutEffect(() => watchRound(ref.current!), []);
  useLayoutEffect(() => markRound(ref.current!));
  const lastTurn = r.items.findLast(x => x.kind === 'turn');
  return (
    <section ref={ref} className="round">
      {r.user && <UserMessage user={r.user} />}
      {r.items.map(x => {
        if (x.kind === 'turn') return <TurnView key={x.id} turn={x} last={x === lastTurn} />;
        if (x.kind === 'card') return <ResultCard key={x.id} card={x} />;
        return <img key={x.id} className="img" src={x.src} width={x.width} title="点击放大" alt="" onClick={() => send({ t: 'image', key: x.id })} />;
      })}
    </section>
  );
});
