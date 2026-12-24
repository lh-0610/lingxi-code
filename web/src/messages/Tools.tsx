/** 工具调用：一行一次，连着的收成一组；挂在行下面的钩子。成败由 Python 判好，这里只画。 */
import { memo, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type MouseEvent } from 'react';
import { send } from '../shared/bridge';
import { since, useTicker } from '../shared/clock';
import { jsonTokens, secs } from '../shared/format';
import { Html } from '../shared/html';
import { Button, Config, Icon, useDisclosure } from '../shared/ui';
import { hold } from './scroll';
import { lazy } from './search';
import type { BlockOf, Tool } from './state';
import type { HookView } from './types';

const DOC_LINKS = [['在右侧查看', 'view'], ['打开', 'open'], ['在文件夹中显示', 'reveal']] as const;
const MAX_FILE_LINKS = 6;

export const ToolRow = memo(function ToolRow({ tool: t, cls = '' }: { tool: Tool; cls?: string }) {
  const { clockAfter } = useContext(Config);
  const ref = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [built, setBuilt] = useState(false);
  useTicker(t.live);

  const canOpen = t.lines > 0 || t.args || !!t.script;
  const running = t.live && since(t.t0) >= clockAfter;
  const show = useCallback(() => { setBuilt(true); setOpen(true); }, []);
  useDisclosure(ref, () => { if (canOpen) show(); });
  useEffect(() => {
    if (built || !(t.args || t.script)) return;
    const item = {
      has: (needle: string) => (t.args && t.detail.toLowerCase().includes(needle)) || t.script.toLowerCase().includes(needle),
      build: () => setBuilt(true),
    };
    lazy.add(item);
    return () => { lazy.delete(item); };
  }, [built, t.args, t.detail, t.script]);

  const click = (e: MouseEvent) => {
    // 改文件那一行：点文件名看差异（只有一个路径时；「a → b」不是一个文件）
    if (t.kind === 'edit' && t.line && !t.line.includes('→') && (e.target as Element).classList.contains('target')) {
      send({ t: 'file', path: t.line });
    } else if (canOpen) {
      hold();
      if (open) setOpen(false); else show();
    }
  };
  const isOpen = open && canOpen;
  return (
    <div ref={ref} className={`tool ${t.kind === 'edit' ? 'edit ' : ''}${t.tone ? `t-${t.tone} ` : ''}${isOpen ? 'open' : ''} ${cls}`}>
      <div className={`th ${canOpen ? 'can' : ''}`} onClick={click}>
        {running ? <span className="spin" /> : <Icon name={t.icon} />}
        <span>{t.verb}</span>
        <span className="target" title={t.line}>{t.line}</span>
        {t.script && <span className="sinfo">脚本 {t.script.split('\n').length} 行</span>}
        <span className="fill" />
        {t.stats.length > 0 && (
          <span className="stats">{t.stats.map((s, i) => <span key={i} className={s[0] === '+' ? 'add' : s[0] === '−' ? 'del' : ''}>{s}</span>)}</span>
        )}
        {t.doc && DOC_LINKS.map(([text, action]) => (
          <Button key={action} cls="link" tip={t.doc} onClick={() => send({ t: 'doc', key: t.id, action })}>{text}</Button>
        ))}
        {t.tone && t.status && !running && <span className="status">{t.status}</span>}
        {running && <span className="clock">运行中 {secs(since(t.t0))}</span>}
        {canOpen && <Icon name="right" cls="chev" />}
        {t.thumbs.map(p => (
          <img key={p.key} className="thumb" src={p.src || undefined} title={p.tip} alt=""
               onClick={e => { e.stopPropagation(); send({ t: 'image', key: p.key }); }} />
        ))}
      </div>
      {built && <ToolBody tool={t} hidden={!isOpen} />}
      {running && !isOpen && t.lines > 0 && <div className="tail">{t.out.at(-1)!.split('\n').at(-1)!.trim()}</div>}
      {t.files.length > 0 && <ChangedFiles paths={t.files} />}
      {t.hooks.map((h, i) => <HookLine key={i} view={h} />)}
    </div>
  );
});

function ToolBody({ tool: t, hidden }: { tool: Tool; hidden: boolean }) {
  const box = useRef<HTMLPreElement>(null);
  const atEnd = useRef(true);
  useLayoutEffect(() => { const b = box.current; if (b && atEnd.current) b.scrollTop = b.scrollHeight; }, [t.out]);
  // 刚点开从头看；之后停在底部才跟着新输出走
  useLayoutEffect(() => { if (!hidden && box.current) box.current.scrollTop = 0; atEnd.current = false; }, [hidden]);
  return (
    <div className="tbody" hidden={hidden}>
      {t.args && <pre className="args f">{jsonTokens(t.detail).map((k, i) => (k.cls ? <span key={i} className={k.cls}>{k.text}</span> : k.text))}</pre>}
      {t.script && <>
        <div className="lab">{t.scriptLang ? `脚本 · ${t.scriptLang}` : '脚本'}</div>
        <pre className="box f"><Html html={t.scriptHtml} /></pre>
      </>}
      {t.lines > 0 && <>
        {t.script && <div className="lab">输出</div>}
        <pre className="box" ref={box}
             onScroll={e => { const b = e.currentTarget; atEnd.current = b.scrollTop >= b.scrollHeight - b.clientHeight - 20; }}>
          {t.out.map((s, i) => (i ? '\n' + s : s))}
        </pre>
      </>}
    </div>
  );
}

function ChangedFiles({ paths }: { paths: string[] }) {
  return (
    <div className="files">
      改动了 {paths.length} 个文件：
      {paths.slice(0, MAX_FILE_LINKS).map((p, i) => (
        <span key={p}>{i > 0 && '、'}<Button cls="" tip={p} onClick={() => send({ t: 'file', path: p })}>{p.split('/').at(-1)}</Button></span>
      ))}
      {paths.length > MAX_FILE_LINKS && ` 等 ${paths.length} 个`}
    </div>
  );
}

export function HookLine({ view: v }: { view: HookView }) {
  const [open, setOpen] = useState(v.failed);                 // 拦下 / 没通过的默认展开：原因要一眼看到
  const has = !!v.out.trim();
  return (
    <div className={`hook ${v.failed ? 'failed' : ''} ${open ? 'open' : ''}`}>
      <div className={`hook-h ui ${has ? 'can' : ''}`} onClick={has ? () => { hold(); setOpen(!open); } : undefined}>
        <Icon name="anchor" /><b>{v.head}</b>{v.name && <span>{v.name}</span>}
        <span className="target fill">{v.cmd}</span><span className={`status t-${v.tone}`}>{v.status}</span>
      </div>
      {has && <pre className="box">{v.out}</pre>}
    </div>
  );
}

const PHRASES: [Tool['kind'], (n: number) => string][] = [
  ['list', n => `列了 ${n} 个目录`], ['read', n => `读取了 ${n} 个文件`], ['search', n => `搜索了 ${n} 次`],
  ['cmd', n => `运行了 ${n} 条命令`], ['web', n => `查了 ${n} 次网页`], ['browser', n => `在浏览器里操作了 ${n} 次`],
];
export function groupSummary(rows: Pick<Tool, 'kind' | 'multi' | 'detail'>[]): string {
  const counts = new Map<string, number>();
  for (const r of rows) {
    const units = r.multi ? Math.max(1, r.detail.split('、').filter(Boolean).length) : 1;      // 一次读多个文件：按文件数算
    counts.set(r.kind, (counts.get(r.kind) ?? 0) + units);
  }
  const parts = PHRASES.filter(([k]) => counts.has(k)).map(([k, say]) => { const n = counts.get(k)!; counts.delete(k); return say(n); });
  const other = [...counts.values()].reduce((a, b) => a + b, 0);
  if (other) parts.push(`调用了 ${other} 次${parts.length ? '其他' : ''}工具`);
  return parts.join('，');
}

export const failures = (g: BlockOf<'group'>) => g.rows.filter(r => r.tone === 'bad').length;

/** 一两条直接平铺，第三条起出组头。跑着时开着，这一组结束就收起；有失败的不自动收，失败那行得看得到。 */
export function useGroup(g: BlockOf<'group'>, ref: React.RefObject<HTMLDivElement | null>) {
  const [user, setUser] = useState<boolean | null>(null);
  const fails = failures(g), framed = g.rows.length > 2, open = user ?? (!g.closed || fails > 0);
  useDisclosure(ref, () => setUser(true));
  const took = g.closed && g.t0 !== null ? (g.t1 - g.t0) / 1000 : 0;
  const content = <>
    {framed && (
      <Button cls="gh" onClick={() => { hold(); setUser(!open); }}>
        <Icon name="right" cls="chev" />{groupSummary(g.rows)}
        {fails > 0 && <span className="bad">· {fails} 条失败</span>}
        {took >= 1 && <span className="dur">· {secs(took)}</span>}
      </Button>
    )}
    <div className="rows">{g.rows.map(t => <ToolRow key={t.id} tool={t} />)}</div>
  </>;
  return { cls: `group ${framed ? 'framed' : ''} ${open ? 'open' : ''}`, content };
}
