/** 自动检查用的遥控：标准输入一行一条 {id, do, ...}，标准输出回 {id, got}；后台说的 { drive } 走同一套（scripts/live_page.py）。平时不加载。 */
import { app, session, type BrowserWindow, type Event, type KeyboardInputEvent, type MouseInputEvent, type MouseWheelInputEvent, type WebContents } from 'electron';
import { read, writeFileSync } from 'node:fs';
import type { Backend } from './backend';
import type { Browser } from './browser';
import type { Outside } from './outside';
import type { Options } from './types';

type Input = MouseInputEvent | MouseWheelInputEvent | KeyboardInputEvent;
/** 遥控说的一句：do 是做什么，别的是它要的几样。 */
export interface Order { id: number; do: string; [more: string]: any }
interface Frame { name: string; ph: string; ts: number; args: { frame_reporter?: { state: string; frame_sequence: number } } }
export interface Hands {
  win: BrowserWindow; site: Browser; marks: object; DO: Record<string, () => void>; picks: string[][]; mark: (name: string) => void; out: Outside; leave: () => void;
  wantOut: (how?: string) => void; shows: () => boolean; stand: () => void; opts: Options; front: (on: boolean) => void; backend: () => Backend; page: () => string;
}

/** 真上了屏的帧：一边用真滚轮事件滚，一边录内核自己的帧记录，数「画出来了」的。 */
async function presented(web: WebContents, { secs }: { secs: number }) {
  const [x, y]: [number, number] = await web.executeJavaScript("(r => [r.left + r.width / 2, r.top + r.height / 2].map(Math.round))(document.querySelector('#scroll').getBoundingClientRect())");
  const events: Frame[] = [], bug = web.debugger;
  bug.attach();
  const over = new Promise<void>(done => bug.on('message', (_e: Event, method: string, params: { value: Frame[] }) => { if (method === 'Tracing.dataCollected') events.push(...params.value); if (method === 'Tracing.tracingComplete') done(); }));
  await bug.sendCommand('Tracing.start', { transferMode: 'ReportEvents', categories: 'cc,benchmark,viz,disabled-by-default-devtools.timeline.frame' });
  const until = Date.now() + secs * 1000;
  for (let n = 0; Date.now() < until; n++) {
    web.sendInputEvent({ type: 'mouseWheel', x, y, deltaX: 0, deltaY: n % 200 < 100 ? 120 : -120, canScroll: true });
    await new Promise(r => setTimeout(r, 16));
  }
  await bug.sendCommand('Tracing.end');
  await over;
  bug.detach();
  // 一帧一条记录，开头写着这一帧最后怎样了
  const all = events.filter(e => e.name === 'PipelineReporter' && e.ph === 'b'), count: Record<string, number> = {};
  for (const e of all) { const how = e.args.frame_reporter?.state ?? '?'; count[how] = (count[how] ?? 0) + 1; }
  const shown = new Set(all.filter(e => /PRESENTED/.test(e.args.frame_reporter?.state as string)).map(e => e.args.frame_reporter!.frame_sequence));
  const ts = all.map(e => e.ts).sort((a, b) => a - b), span = (ts.at(-1)! - ts[0]!) / 1e6;
  return { span: +span.toFixed(2), count, shown: shown.size, perSec: +(shown.size / span).toFixed(1) };
}

export const drive = ({ win, site, marks, DO, picks, out, leave, wantOut, shows, front, opts, backend, page }: Hands) => {
  const web = win.webContents;
  const key = (code: string, extra: object = {}) => { for (const type of ['keyDown', 'char', 'keyUp'] as const) if (type !== 'char' || code.length === 1) web.sendInputEvent({ type, keyCode: code, ...extra }); };
  const acts: Record<string, (what: any) => unknown> = {
    js: ({ code }) => web.executeJavaScript(code, true),
    key: ({ code, mods }) => key(code, { modifiers: mods ?? [] }),
    mouse: ({ events }) => { for (const e of events as Input[]) web.sendInputEvent(e); },
    state: () => ({
      marks, page: page(), url: web.getURL(), pid: backend().child.pid, alive: !backend().exited, title: web.getTitle(),
      renderer: web.getOSProcessId(), bounds: win.getBounds(), content: win.getContentBounds(), visible: win.isVisible(), shows: shows(),
      did: out.did, tray: !!out.tray, handle: win.getNativeWindowHandle().readUInt32LE(),
      metrics: app.getAppMetrics().map(m => ({ pid: m.pid, type: m.type, name: m.name, mb: Math.round(m.memory.privateBytes! / 1024) })),
    }),
    // 像输入法那样：picking 是正选着的拼音，word 是选定的字。窗口没有焦点也当有（不去抢用户的）
    ime: async ({ picking, word }) => {
      const bug = web.debugger;
      if (!bug.isAttached()) { bug.attach(); await bug.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true }); }
      if (picking !== undefined) await bug.sendCommand('Input.imeSetComposition', { text: picking, selectionStart: picking.length, selectionEnd: picking.length });
      if (word !== undefined) await bug.sendCommand('Input.insertText', { text: word });
    },
    size: ({ width, height }) => win.setContentSize(width, height),
    kill: ({ what }) => { if (what === 'renderer') web.forcefullyCrashRenderer(); else backend().child.kill(); },
    cut: ({ what }) => (what === 'in' ? backend().child.stdin : backend().child.stdout).destroy(),
    focus: () => web.focus(),
    trace: args => presented(web, args),
    press: ({ name }) => DO[name]!(),
    picks: ({ next }) => { picks.push(...next); },
    close: () => leave(),                   // 真的退（已经问过了、或者不用问）
    x: () => win.close(),                   // 点 ×、Alt+F4
    tray: ({ pick }) => ((pick ? out.menu.find(item => item.label === pick) : out) as { click: () => void }).click(),
    balloon: () => out.clicked(),           // 点了刚弹的那条
    answer: ({ yes }) => out.answer!(yes),   // 系统的确认框
    out: ({ how }) => wantOut(how),
    front: ({ on }) => front(on),           // 当窗口在最前（自动检查时它拿不到焦点）
    stay: ({ on }) => { opts.stay = on; },  // 后台要露出窗口时别露：好试一直藏着会怎样
    shot: async ({ path }) => { writeFileSync(path, (await web.capturePage()).toPNG()); },
    // 侧栏浏览器：在主进程里跑一段，要 return 才有结果
    site: ({ code }) => new Function('site', 'win', `return (async () => { ${code} })()`)(site, win),
    module: ({ path, args }) => require(path)({ win, app, session, args: args ?? {} }),
  };
  const run = async ({ id, do: name, ...rest }: Order) => {
    try { return { id, got: await acts[name]!(rest) ?? null }; } catch (e) { return { id, error: String((e as Error)?.stack ?? e) }; }
  };
  const obey = async (line: string) => { process.stdout.write(`${JSON.stringify(await run(JSON.parse(line)))}\n`); };
  // Windows 上 Electron 的 process.stdin 读不出东西（实测），直接读 0 号
  const chunk = Buffer.alloc(1 << 16);
  let text = '';
  const listen = () => read(0, chunk, 0, chunk.length, null, (error, n) => {
    if (error || !n) return;
    const lines = (text + chunk.toString('utf8', 0, n)).split('\n');
    text = lines.pop()!;
    lines.filter(Boolean).forEach(obey);
    listen();
  });
  listen();
  return run;
};
