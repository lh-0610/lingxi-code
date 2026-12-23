/** 会话列表：分组视图，或者搜索结果。几百行也不能卡：每一行只有自己的内容变了才重画（memo），行都是固定高。 */
import { memo, useLayoutEffect, useRef, useState, type MouseEvent } from 'react';
import { send } from '../shared/bridge';
import { since, useTicker } from '../shared/clock';
import { createStore } from '../shared/store';
import { Icon } from '../shared/ui';
import type { FoundRow, SessionGroup, SessionRow, SideList } from '../protocol.gen';

const keepFocus = (e: MouseEvent) => e.preventDefault();

/** 正弹着菜单的那一行：菜单是 Qt 的、鼠标在它上面，这一行要一直保持悬停的样子，「⋯」不消失。 */
const held = createStore({ key: '' });
export const letGo = () => held.set({ key: '' });

/** 菜单的右上角贴着这一行的右下角（同 Qt 版）。 */
function openMenu(e: MouseEvent, t: 'sessionMenu' | 'groupMenu', key: string) {
  e.preventDefault();
  e.stopPropagation();
  const r = e.currentTarget.closest('.srow, .sgroup')!.getBoundingClientRect();
  held.set({ key });
  send({ t, key, x: Math.round(r.right), y: Math.round(r.bottom) });
}

const More = ({ tip, open }: { tip: string; open: (e: MouseEvent) => void }) => (
  <button type="button" className="smore" title={tip} aria-label={tip} onMouseDown={keepFocus} onClick={open}><Icon name="ellipsis.svg" /></button>
);

/** 生成中：转圈，用时在悬停提示里。elapsed 是 Python 说这话时已经过了多久，之后自己走。 */
function Running({ elapsed }: { elapsed: number }) {
  const [t0, begin] = useState(() => performance.now() - elapsed * 1000);
  useLayoutEffect(() => begin(performance.now() - elapsed * 1000), [elapsed]);
  useTicker(true);
  const s = Math.max(0, Math.floor(since(t0))), two = (n: number) => String(n).padStart(2, '0');
  return <span className="srun" title={`生成中 ${two(Math.floor(s / 60))}:${two(s % 60)}`} role="img" aria-label="生成中"><i /></span>;
}

const Row = memo(function Row({ key_: key, title, current, mark, elapsed, time, tip }: Omit<SessionRow, 'key'> & { key_: string }) {
  const menu = held.use().key === key, open = (e: MouseEvent) => openMenu(e, 'sessionMenu', key);
  return (
    <div className={`srow ${current ? 'cur' : ''} ${menu ? 'held' : ''} ${mark ? '' : 'timed'}`} onContextMenu={open}>
      <button type="button" className="sopen" title={title} aria-current={current || undefined} onMouseDown={keepFocus}
        onClick={() => send({ t: 'openSession', key })}>{title}</button>
      {mark === 'generating' && <Running elapsed={elapsed} />}
      {mark === 'pending' && <span className="spend" title="有待确认的命令/编辑，切到该会话处理">待确认</span>}
      {mark === 'done' && <i className="sdone" title="后台已跑完，切过去查看" role="img" aria-label="后台已完成" />}
      {!mark && <span className="stime" title={tip || undefined}>{time}</span>}
      <More tip="更多操作" open={open} />
    </div>
  );
});

const Found = memo(function Found({ key_: key, title, current, sub, tip }: Omit<FoundRow, 'key'> & { key_: string }) {
  return (
    <div className={`srow found ${current ? 'cur' : ''}`}>
      <button type="button" className="sopen" title={title} aria-current={current || undefined} onMouseDown={keepFocus} onClick={() => send({ t: 'openSession', key })}>{title}</button>
      <span className="ssub" title={tip || undefined}>{sub}</span>
    </div>
  );
});

function Group({ group: g, empty }: { group: SessionGroup; empty: string }) {
  const menu = held.use().key === g.key, open = (e: MouseEvent) => openMenu(e, 'groupMenu', g.key);
  return <>
    {g.section ? <div className="sgroup section" title={g.tip}>{g.name}</div> : (
      <div className={`sgroup ${g.active ? 'active' : ''} ${menu ? 'held' : ''}`} onContextMenu={g.listed ? open : undefined}>
        <button type="button" className="sfold" title={g.tip} aria-expanded={!g.collapsed} onMouseDown={keepFocus} onClick={() => send({ t: 'foldGroup', key: g.key })}>
          <Icon name={g.collapsed ? 'chevron-right-sm.svg' : 'chevron-down-sm.svg'} /><span className="sname">{g.name}</span>
          {g.current && <em title="当前项目">当前</em>}
          {g.collapsed && g.count > 0 && <small title={`${g.count} 个会话`}>{g.count}</small>}
        </button>
        {g.listed && <More tip="项目操作" open={open} />}
      </div>
    )}
    {g.rows.map(({ key, ...r }) => <Row key={key} key_={key} {...r} />)}
    {!g.collapsed && !g.count && (g.section
      ? <div className="sempty"><b>还没有知识库对话</b><p>{empty}</p></div>
      : <div className="snote">暂无对话</div>)}
    {g.hidden > 0 && <button type="button" className="sall" title="显示更早的会话（不会影响历史保留）" onMouseDown={keepFocus}
      onClick={() => send({ t: 'moreSessions', key: g.key })}>显示更早的 {g.hidden} 条</button>}
  </>;
}

export function List({ list }: { list: SideList }) {
  const top = useRef<HTMLSpanElement>(null), searching = !!list.found;
  // 开始搜索时从头看结果，别停在分组列表刚才翻到的地方
  useLayoutEffect(() => { if (searching) top.current!.parentElement!.scrollTop = 0; }, [searching]);
  return <><span ref={top} hidden /><Rows list={list} /></>;
}

function Rows({ list }: { list: SideList }) {
  if (list.found) return <>{list.note && <div className="snote">{list.note}</div>}{list.found.map(({ key, ...r }) => <Found key={key} key_={key} {...r} />)}</>;
  return <>{list.groups.map(g => <section key={g.key} className={g.section ? 'flat' : ''}><Group group={g} empty={list.empty} /></section>)}</>;
}
