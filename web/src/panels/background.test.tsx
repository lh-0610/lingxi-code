import { act, fireEvent } from '@testing-library/react';
import { beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { BgDetail, BgPage, BgRow, FileShell, PanelEvent, PanelOp } from '../protocol.gen';

const told: PanelEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: PanelEvent) => told.push(e) }));
let apply: (...batch: PanelOp[]) => void;
const at = document.createElement('section');
const $ = <T extends Element = HTMLElement>(s: string) => at.querySelector<T & HTMLElement>(s)!;
const all = (s: string) => [...at.querySelectorAll<HTMLElement>(s)];
beforeAll(async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  Element.prototype.scrollIntoView = vi.fn();
  document.body.append(at);
  const app = await import('./app');
  act(() => app.mount(at, document.createElement('aside')));
  apply = (...batch) => act(() => app.apply(batch));
  shell(true);
});
beforeEach(() => { told.length = 0; });

const shell = (background: boolean) => apply(['fileShell', { tabs: [], web: false, expanded: false, banner: '', said: '', path: '', hint: '', body: background ? 'background' : '', at: '' } satisfies FileShell]);
const row = (key: string, over: Partial<BgRow> = {}): BgRow => ({ key, command: key, status: '运行中', color: 'badge_run_text', badge: 'think_on_bg', elapsed: '1 s', tip: '', ...over });
const page = (rows: BgRow[], over: Partial<BgPage> = {}): PanelOp => ['bgPage', { mine: false, counts: '', stale: false, note: '', tip: '', rows, current: '', split: 220, ...over }];
const detail = (key: string, over: Partial<BgDetail> = {}): PanelOp => ['bgDetail', {
  key, title: '运行中', command: `cmd ${key}`, cwd: '工作目录：C:/p/x', info: 'i', expanded: false, feedback: '', receipt: '', stop: '停止此任务', can_stop: !!key, can_open: false, open_tip: '没有',
  note: '', warn: false, follow: true, ...over }];
const stop = () => $<HTMLButtonElement>('.bstop');

it('停的是画出来的那一条', () => {
  apply(page([row('bg0'), row('bg1')], { current: 'bg0' }), detail('bg0'));
  fireEvent.click(stop());
  expect(told).toEqual([{ t: 'bgStop', key: 'bg0' }]);
});

it('按下和松开之间换成了另一条：按钮已经是另一个，不算点它', () => {
  apply(detail('bg0'));
  const was = stop();
  apply(detail('bg1'));
  expect(stop()).not.toBe(was);
  fireEvent.click(was);
  expect(told).toEqual([]);
});

it('没选、停着、已经退出：按钮是灰的，点了不报', () => {
  for (const [key, over] of [['', {}], ['bg0', { can_stop: false, stop: '停止中…' }]] as const) {
    apply(detail(key, over));
    expect(stop().disabled).toBe(true);
    fireEvent.click(stop());
  }
  expect(told).toEqual([]);
});

it('选一条报它的编号；列表重排以后同一条还是同一行', () => {
  apply(page([row('bg1'), row('bg0')]));
  const was = all('.brow')[0]!;
  apply(page([row('bg2'), row('bg1', { elapsed: '2 s' }), row('bg0')], { current: 'bg1' }));
  expect(all('.brow')[1]).toBe(was);
  expect(all('.on.brow').length).toBe(1);
  fireEvent.click(was);
  expect(told).toEqual([{ t: 'bgPick', key: 'bg1' }]);
});

it('命令、目录、信息、回执、提醒里的标签原样显示', () => {
  const bad = '<img src=x onerror=alert(1)><b>x</b>';
  apply(page([row('bg0', { command: bad, status: bad, tip: bad })], { note: bad, counts: bad }), detail('bg0', { title: bad, command: bad, cwd: bad, info: bad, expanded: true, feedback: bad, note: bad, warn: true }));
  expect(all('img, .brow b, .bcmd b')).toEqual([]);
  expect([$('.brow code').textContent, $('.bcmd').textContent, $('.binfo').textContent, $('.bnote').textContent, $('.bwarn').textContent]).toEqual([bad, bad, bad, bad, bad]);
});

it('没变的行不重画', async () => {
  const rows = Array.from({ length: 12 }, (_, i) => row(`bg${i}`));
  apply(page(rows));
  const touched = new Set<Node>();
  const seen = new MutationObserver(ms => ms.forEach(m => touched.add((m.target.parentElement ?? (m.target as HTMLElement)).closest('.brow')!)));
  seen.observe($('.blist'), { subtree: true, childList: true, attributes: true, characterData: true });
  apply(page(rows.map((r, i) => (i === 3 ? { ...r, elapsed: '9 s' } : { ...r }))));
  await Promise.resolve();
  seen.disconnect();
  expect([...touched]).toEqual([all('.brow')[3]]);
});

it('换看别的标签只是藏起来：输出和它都还在', () => {
  apply(page([row('bg0')]), detail('bg0'), ['bgOutput', -1, 'hello\n'], ['bgOutput', 0, 'world\n']);
  expect($('.bout').textContent).toBe('hello\nworld\n');
  const was = $('.bout');
  shell(false);
  expect($('.bg').hidden).toBe(true);
  shell(true);
  expect([$('.bg').hidden, $('.bout') === was, was.textContent]).toEqual([false, true, 'hello\nworld\n']);
});

it('列表上方向键上下选，到头就不动', () => {
  const rows = [row('bg2'), row('bg1'), row('bg0')];
  const key = (k: string) => fireEvent.keyDown($('.blist'), { key: k });
  apply(page(rows, { current: 'bg1' }));
  key('ArrowDown'); key('ArrowUp'); key('End'); key('Home');
  apply(page(rows, { current: 'bg0' }));
  expect(key('ArrowDown'), '到头了：也不让页面跟着滚').toBe(false);
  expect(key('Enter'), '别的键不管').toBe(true);
  expect(told.map(e => 'key' in e && e.key)).toEqual(['bg0', 'bg2', 'bg0', 'bg2']);
  told.length = 0;
  apply(page([], { current: '' }));
  key('ArrowDown');
  expect(told).toEqual([]);
});

it('藏着的时候说要滚回哪，露出来才滚', () => {
  apply(page([row('bg0')]), detail('bg0'));
  shell(false);
  $('.bout').scrollTop = 0;
  apply(['panelScroll', 'bgOutput', 77]);
  expect($('.bout').scrollTop).toBe(0);
  shell(true);
  expect($('.bout').scrollTop).toBe(77);
});

it('几个开关报的是要变成哪样', () => {
  apply(page([]), detail('bg0', { can_open: true }));
  fireEvent.click(all('.bscope button')[1]!);
  fireEvent.click(all('.bbtn').find(b => b.textContent === '刷新')!);
  fireEvent.click(all('.bbtn').find(b => b.textContent === '任务信息')!);
  fireEvent.click(all('.bbtn').find(b => b.textContent === '在浏览器里打开')!);
  fireEvent.click($('.bfollow'));
  expect(told).toEqual([{ t: 'bgScope', mine: true }, { t: 'bgRefresh' }, { t: 'bgInfo', on: true }, { t: 'bgOpen', key: 'bg0' }, { t: 'bgFollow', on: false }]);
});

it('Ctrl+A 只选点着的那一框；右键报选中的字', () => {
  apply(detail('bg0', { command: 'npm run dev' }));
  fireEvent.keyDown($('.bcmd'), { key: 'a', ctrlKey: true });
  expect(getSelection()!.toString()).toBe('npm run dev');
  expect(fireEvent.contextMenu($('.bcmd')), '不弹浏览器自己的菜单').toBe(false);
  expect(told).toMatchObject([{ t: 'textMenu', text: 'npm run dev' }]);
  told.length = 0;
  fireEvent.contextMenu($('.btools'));
  expect(told, '不能选字的地方没有菜单').toEqual([]);
  getSelection()!.removeAllRanges();
  apply(['textSelectAll']);
  expect(getSelection()!.toString()).toBe('npm run dev');
});

it('两截之间那条缝能拖，两边都留得下', () => {
  apply(page([], { split: 220 }));
  Object.defineProperty($('.bg'), 'clientHeight', { value: 800, configurable: true });
  const captured = new Set<number>();
  Object.assign(Element.prototype, { setPointerCapture: (id: number) => captured.add(id) });
  const go = (type: string, y: number, buttons = 1) => fireEvent($('.bsplit'), new MouseEvent(type, { bubbles: true, cancelable: true, clientY: y, buttons }));
  go('pointermove', 500);
  expect(told).toEqual([]);
  go('pointerdown', 300);
  go('pointermove', 350);
  go('pointermove', 0);
  go('pointermove', 5000);
  go('pointermove', 400, 0);
  go('pointermove', 410);
  expect(told).toEqual([270, 120, 470].map(height => ({ t: 'bgSplit', height })));
});
