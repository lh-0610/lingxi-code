/** 右侧面板：任务面板，文件面板的外壳（标签条、提示条、路径）和里面的文件差异、文档预览、「后台任务」页、「调试」。侧栏浏览器的
    网页由外壳画在留出来的那块上，工具条这些在 Site.tsx。
    只画、只报「点了哪个编号」；摆在哪、多宽由 shell/layout 按 Python 说的放。所有文字一律按纯文本画。 */
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import type { BgDetail, BgPage, DbgDetail, DbgPage, FileShell, PanelOp, Setup, SiteView, TaskEvidence, TaskFile, TaskView } from '../protocol.gen';
import { send, type Op } from '../shared/bridge';
import { createStore } from '../shared/store';
import { Config, Contain } from '../shared/ui';
import { Background, selectAll } from './Background';
import { Bodies, open, putTile, type Body } from './Bodies';
import { Debug } from './Debug';
import { rowAt } from './diff';
import { pickedText } from './held';
import { Edge } from './Edge';
import { output } from './output';
import { scrollBack } from './scrolled';
import { Shell } from './Shell';
import { address, Site, type Still } from './Site';
import { Task } from './Task';

type Args<K extends PanelOp[0]> = Extract<PanelOp, [op: K, ...unknown[]]> extends [op: K, ...infer A] ? A : never;

const store = createStore({
  config: { css: {}, icons: {}, hint: '', hintAfter: 0, clockAfter: 0 } as Setup, shell: null as FileShell | null,
  scene: 0, task: null as TaskView | null, evidence: { rows: [] as TaskEvidence[], more: '' }, files: { rows: [] as TaskFile[], total: 0, more: '' }, running: false,
  bg: null as BgPage | null, detail: null as BgDetail | null, dbg: null as DbgPage | null, call: null as DbgDetail | null, whole: { key: '', text: '' }, bodies: {} as Record<string, Body>,
  site: null as SiteView | null, still: { page: '', tools: '', width: 0 } as Still,
});

const body = (key: string, patch: Body) => { const { bodies } = store.get(); store.set({ bodies: { ...bodies, [key]: { ...bodies[key], ...patch } } }); };
const later: (() => void)[] = [];       // 要看着画面做的：这一批画完再做
const does: { [K in PanelOp[0]]: (...args: Args<K>) => void } = {
  fileShell: shell => store.set({ shell }),
  taskPanel: (scene, task) => store.set({ scene, task }),
  taskEvidence: (rows, more) => store.set({ evidence: { rows, more } }),
  taskFiles: (rows, total, more) => store.set({ files: { rows, total, more } }),
  taskRunning: running => store.set({ running }),
  bgPage: bg => store.set({ bg }),
  bgDetail: detail => store.set({ detail }),
  bgOutput: (cut, text) => { later.push(() => output.patch(cut, text)); },
  dbgPage: dbg => store.set({ dbg }),
  dbgDetail: call => store.set({ call }),
  dbgWhole: (key, text) => store.set({ whole: { key, text } }),
  textSelectAll: selectAll,
  panelScroll: (name, top) => { later.push(() => scrollBack(name, top)); },
  diff: (key, diff) => body(key, { diff }),
  bodyScroll: (key, top, left) => { later.push(() => open.diffs.get(key)?.(top, left)); },
  docBar: (key, bar) => body(key, { bar }),
  docSheets: (key, sheets) => body(key, { sheets }),
  docZoom: (key, zoom) => body(key, { zoom }),
  docGo: (key, page, place) => { later.push(() => open.pages.get(key)?.go(page, place)); },
  docTile: (...tile) => { later.push(() => putTile(...tile)); },
  dropBody: key => { const { [key]: _gone, ...bodies } = store.get().bodies; store.set({ bodies }); },
  site: site => store.set({ site }),
  siteAddress: key => { later.push(() => address.focus(key)); },
  siteStill: (page, tools, width) => store.set({ still: { page, tools, width } }),
};

export const isMine = (op: Op): op is PanelOp => op[0] in does;
export const configure = (config: Setup) => store.set({ config });

export function apply(batch: PanelOp[]) {
  if (!batch.length) return;
  const attempt = (name: string, run: () => void) => {
    try { run(); } catch (e) { console.error(`${name}: ${(e as Error).stack ?? e}`); }       // 一条坏了不连累后面的
  };
  flushSync(() => { for (const [name, ...args] of batch) attempt(name, () => (does[name] as (...a: unknown[]) => void)(...args)); });
  for (const run of later.splice(0)) attempt('画完以后', run);
}

function Files() {
  const { config, shell, bg, detail, dbg, call, whole, bodies, site, still } = store.use();
  return <Config value={config}>
    {shell && <Contain what="文件面板" watch={shell}><Shell view={shell} /></Contain>}
    {bg && detail && <Contain what="后台任务" watch={detail}><Background page={bg} detail={detail} shown={shell?.body === 'background'} /></Contain>}
    {dbg && <Contain what="调试" watch={call}><Debug page={dbg} detail={call} whole={whole} shown={shell?.body === 'debug'} /></Contain>}
    {site && shell?.body === 'site' && <Contain what="浏览器" watch={site}><Site view={site} still={still} /></Contain>}
    <Bodies bodies={bodies} at={shell?.at ?? ''} />
  </Config>;
}

function Tasks() {
  const s = store.use();
  return <Config value={s.config}><Edge panel="task" /><Contain what="任务面板" watch={s.task}><Task {...s} /></Contain></Config>;
}

export function mount(file: HTMLElement, task: HTMLElement) {
  const parts = [[file, '文件面板', <Files />], [task, '任务面板', <Tasks />]] as const;
  for (const [at, what, part] of parts) {
    const root = createRoot(at, { onUncaughtError: e => console.error(`${what}出错: ${(e as Error)?.stack ?? e}`) });
    flushSync(() => root.render(<Contain what={what} watch={0}>{part}</Contain>));
    at.addEventListener('contextmenu', e => {
      const pick = (e.target as Element).closest('[data-pick]');
      e.stopPropagation();
      e.preventDefault();
      if (pick) selectAll.last = pick, send({ t: 'textMenu', x: Math.round(e.clientX), y: Math.round(e.clientY), text: pickedText(), row: rowAt(pick, e.clientY) });
    });
  }
}
