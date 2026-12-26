/** 命令列表和 @ 文件列表的样子。贴着输入框上沿往上弹；@ 列表的左边跟着 @ 走。 */
import { useLayoutEffect, useRef, type MouseEvent, type ReactNode } from 'react';
import { Icon } from '../shared/ui';
import type { CommandRow, FileRow } from '../protocol.gen';
import { choose, lists, type List } from './lists';

const TAG = { builtin: '内置', project: '本项目', mine: '我的', plugin: '插件' };
const GROUP = { builtin: '内置', project: '本项目（.lingxi/commands）', mine: '我的命令', plugin: '插件带的' };
const keepFocus = (e: MouseEvent) => e.preventDefault();

function Row({ on, i, children }: { on: boolean; i: number; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { if (on) ref.current?.scrollIntoView?.({ block: 'nearest' }); }, [on]);
  return <div ref={ref} role="option" aria-selected={on} className={`row ${on ? 'on' : ''}`} onClick={() => choose(i)}>{children}</div>;
}

function Command({ row, prefix }: { row: CommandRow; prefix: string }) {
  const at = row.name.toLowerCase().startsWith(prefix.toLowerCase()) ? 0 : row.name.indexOf(':') + 1;      // 插件的命令从后半截打也行
  return <>
    <span className="cname">/{row.name.slice(0, at)}<b>{row.name.slice(at, at + prefix.length)}</b>{row.name.slice(at + prefix.length)}</span>
    <span className="cdesc" title={row.desc}>{row.desc}</span>
    <span className={`ctag ${row.source}`}>{TAG[row.source]}</span>
  </>;
}

function File({ row }: { row: FileRow }) {
  const hits = new Set(row.hits);
  return <>
    <Icon name={row.folder ? 'folder_lucide.svg' : 'file_text_lucide.svg'} />
    <span className="fname">{hits.size ? [...row.name].map((c, i) => (hits.has(i) ? <b key={i}>{c}</b> : c)) : row.name}</span>
  </>;
}

function Commands({ list: l }: { list: Extract<List, { kind: 'commands' }> }) {
  return <>
    {l.rows.map((row, i) => (
      <div key={row.name}>
        {row.source !== l.rows[i - 1]?.source && <div className="cgroup">{GROUP[row.source]}</div>}
        <Row on={i === l.at} i={i}><Command row={row} prefix={l.prefix} /></Row>
      </div>
    ))}
    {l.more > 0 && <div className="cgroup">还有 {l.more} 个，接着打字筛</div>}
    {!l.rows.length && <div className="cnone">没有叫 /{l.prefix} 的命令，Enter 照原样发出去</div>}
    <Row on={l.at === l.rows.length} i={l.rows.length}><span className="cnew">＋ 新建命令…</span></Row>
  </>;
}

function Files({ list: l }: { list: Extract<List, { kind: 'files' }> }) {
  const first = l.up ? 1 : 0;
  return <>
    {l.up && <Row on={l.at === 0} i={0}><File row={{ name: '..', folder: true, hits: [] }} /></Row>}
    {l.rows.map((row, i) => <Row key={row.name} on={l.at === i + first} i={i + first}><File row={row} /></Row>)}
    {l.more > 0 && <div className="cgroup">还有 {l.more} 个，接着打字筛</div>}
  </>;
}

/** left：@ 的横向位置（相对输入框外框）。 */
export function Lists({ left }: { left: number }) {
  const { list } = lists.use();
  if (!list) return null;
  const files = list.kind === 'files';
  return (
    <div className={`pop list ${list.kind}`} role="listbox" onMouseDown={keepFocus}
      style={files ? { left: `clamp(0px, ${left - 12}px, calc(100% - min(320px, 100%)))` } : undefined}>
      <div className="rows-box">{files ? <Files list={list} /> : <Commands list={list} />}</div>
      <div className="hint">{files ? '上下键选择，Enter 插入，Esc 关闭' : '↑ ↓ 选择　Enter 执行　Tab 补全名字　Esc 关闭'}</div>
    </div>
  );
}
