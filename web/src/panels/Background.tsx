/** 「后台任务」页。**停的是画出来的那一条**：每个按钮带着自己那条命令的编号，换了一条整块重建，按下和松开之间换了人不算点。 */
import { memo, useEffect, useLayoutEffect, useRef, type KeyboardEvent, type MouseEvent, type PointerEvent, type ReactNode } from 'react';
import type { BgDetail, BgPage, BgRow } from '../protocol.gen';
import { send } from '../shared/bridge';
import { Icon } from '../shared/ui';
import { pickAll } from './held';
import { output } from './output';
import { settleScroll, useScrolled } from './scrolled';
import { color, Middle } from './Task';

const keepFocus = (e: MouseEvent) => e.preventDefault();

export function Btn({ cls = '', tip, icon, disabled, pressed, run, children }: {
  cls?: string; tip?: string; icon?: string; disabled?: boolean; pressed?: boolean; run: () => void; children: ReactNode;
}) {
  return <button type="button" className={`bbtn ${cls}`} title={tip} disabled={disabled} aria-pressed={pressed} onMouseDown={keepFocus} onClick={run}>
    {icon && <Icon name={icon} />}{children}</button>;
}

export const Tick = ({ on, set, children }: { on: boolean; set: (on: boolean) => void; children: string }) => (
  <button type="button" className="bfollow" role="checkbox" aria-checked={on} onMouseDown={keepFocus} onClick={() => set(!on)}>
    <i>{on && <svg viewBox="0 0 14 14"><path d="M3.5 7.3L6 9.8 10.5 4.5" /></svg>}</i>{children}</button>);

/** 点过列表以后方向键能上下选（同 Qt 版）。at：现在第几个；pick：选第几个。 */
export const walk = (at: number, count: number, pick: (i: number) => void) => (e: KeyboardEvent) => {
  const to = { ArrowUp: Math.max(at - 1, 0), ArrowDown: Math.min(at + 1, count - 1), Home: 0, End: count - 1 }[e.key];
  if (to === undefined || to < 0 || to >= count) return;
  e.preventDefault();
  if (to !== at) pick(to);
};

const Row = memo(function Row({ row: r, on }: { row: BgRow; on: boolean }) {
  return (
    <div className={`brow ${on ? 'on' : ''}`} role="option" aria-selected={on} onClick={() => send({ t: 'bgPick', key: r.key })}>
      <code title={r.tip}>{r.command}</code>
      <span className="bstate" title={r.status}><span style={{ ...color(r.color), background: `var(--${r.badge.replaceAll('_', '-')})` }}>{r.status}</span></span>
      <time>{r.elapsed}</time>
    </div>
  );
}, (a, b) => a.on === b.on && JSON.stringify(a.row) === JSON.stringify(b.row));

/** 能选、能右键复制的一框字。点进去以后 Ctrl+A 只选它自己。 */
export const selectAll = Object.assign(() => {
  const at = selectAll.last;
  if (at?.isConnected) at.matches('.diff') ? pickAll(at) : getSelection()?.selectAllChildren(at);
}, { last: null as Element | null });
export const own = (e: KeyboardEvent) => {
  if (e.key !== 'a' || !(e.ctrlKey || e.metaKey)) return;
  e.preventDefault();
  getSelection()?.selectAllChildren(e.currentTarget);
};
const Words = ({ cls, children }: { cls: string; children: string }) => <div className={cls} data-pick tabIndex={0} onKeyDown={own}>{children}</div>;

const Log = memo(function Log() {
  const ref = useRef<HTMLDivElement>(null);
  useScrolled('bgOutput', ref);
  useLayoutEffect(() => output.mount(ref.current!), []);
  return <div ref={ref} className="bout" data-pick tabIndex={0} aria-label="运行输出" onKeyDown={own} />;
});

const MIN_LIST = 120, MIN_DETAIL = 330;

/** 列表和详情之间那条缝能上下拖。 */
export function Split({ height, moved = height => send({ t: 'bgSplit', height }) }: { height: number; moved?: (height: number) => void }) {
  const from = useRef<[number, number] | null>(null);
  const move = (e: PointerEvent) => {
    if (!(e.buttons & 1)) from.current = null;          // 松手那一下没收到
    if (!from.current) return;
    const room = e.currentTarget.parentElement!.clientHeight - MIN_DETAIL;
    moved(Math.round(Math.max(MIN_LIST, Math.min(Math.max(room, MIN_LIST), from.current[1] + e.clientY - from.current[0]))));
  };
  return <div className="bsplit" onPointerDown={e => { if (e.button) return; e.preventDefault(); e.currentTarget.setPointerCapture(e.pointerId); from.current = [e.clientY, height]; }}
    onPointerMove={move} onLostPointerCapture={() => { from.current = null; }} />;
}

function Detail({ d }: { d: BgDetail }) {
  return <>
    <div className="bhead" key={d.key}>
      <b>{d.title}</b>
      <Btn disabled={!d.key} pressed={d.expanded} run={() => send({ t: 'bgInfo', on: !d.expanded })}>{d.expanded ? '收起信息' : '任务信息'}</Btn>
      <Btn cls="bstop" icon="square-stop.svg" disabled={!d.can_stop} run={() => send({ t: 'bgStop', key: d.key })}>{d.stop}</Btn>
      <Btn disabled={!d.can_open} tip={d.open_tip} run={() => send({ t: 'bgOpen', key: d.key })}>在浏览器里打开</Btn>
    </div>
    {d.command ? <Words cls="bcmd">{d.command}</Words> : <div className="bcmd btip">选中上方任务后，这里显示完整命令</div>}
    <div className="bcwd" title={d.cwd || undefined}><Middle text={d.cwd} /></div>
    {d.key && d.expanded && <Words cls="binfo">{d.info}</Words>}
    {d.feedback && <div className="bnote" title={d.receipt || undefined}>{d.feedback}</div>}
  </>;
}

export function Background({ page: p, detail: d, shown }: { page: BgPage; detail: BgDetail; shown: boolean }) {
  const list = useRef<HTMLDivElement>(null);
  useScrolled('bgList', list);
  useEffect(() => { output.onFollow = on => send({ t: 'bgFollow', on }); }, []);
  useLayoutEffect(() => { if (output.follow !== d.follow) output.setFollow(d.follow); }, [d.follow]);
  useLayoutEffect(() => { if (shown) settleScroll(); }, [shown]);
  const at = p.rows.findIndex(r => r.key === p.current);
  useLayoutEffect(() => { list.current!.querySelector('.on')?.scrollIntoView({ block: 'nearest' }); }, [p.current]);
  return (
    <div className="bg" hidden={!shown}>
      <div className="btools">
        <span className="bscope" role="group" aria-label="看哪些会话的">
          {[false, true].map(mine => <button key={String(mine)} type="button" aria-pressed={p.mine === mine} onMouseDown={keepFocus} onClick={() => send({ t: 'bgScope', mine })}
            title={mine ? undefined : '全部会话允许你手动管理本次启动中的所有后台命令'}>{mine ? '当前会话' : '全部会话'}</button>)}
        </span>
        <Btn icon="refresh_cw_lucide.svg" run={() => send({ t: 'bgRefresh' })}>刷新</Btn>
      </div>
      <div className="bsum"><span>{p.counts}</span><span className="blive">{p.stale ? '暂未取得最新状态' : '● 每 0.5 秒刷新'}</span></div>
      {p.note && <div className="bempty" title={p.tip || undefined}>{p.note}</div>}
      <div ref={list} className="blist" role="listbox" aria-label="后台命令" tabIndex={0} onKeyDown={walk(at, p.rows.length, i => send({ t: 'bgPick', key: p.rows[i]!.key }))} style={{ height: p.split }}>{p.rows.map(r => <Row key={r.key} row={r} on={r.key === p.current} />)}</div>
      <Split height={p.split} />
      <div className="bdetail">
        <Detail d={d} />
        <div className="blog">
          <div className="blogtop"><b>运行输出</b>
            <Tick on={d.follow} set={on => send({ t: 'bgFollow', on })}>跟随输出</Tick></div>
          {d.note && <div className={`bwarn ${d.warn ? 'on' : ''}`} data-pick>{d.note}</div>}
          <Log />
        </div>
      </div>
      <div className="bfoot" title={'仅显示本次应用启动的记录，重启后不恢复进程控制。\n主进程退出不证明所有子进程已退出，也不代表任务已验证。'}>收起面板不会停止命令。退出状态仅代表主进程，任务验证请查看结果卡。</div>
    </div>
  );
}
