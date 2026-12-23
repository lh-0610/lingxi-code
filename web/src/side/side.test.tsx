import { act, fireEvent } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { KbCard, SessionGroup, SessionRow, SideEvent, SideList, SideOp } from '../protocol.gen';

const told: SideEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: SideEvent) => told.push(e) }));
let apply: (...batch: SideOp[]) => void;
const at = document.createElement('div');
const $ = <T extends Element = HTMLElement>(s: string) => at.querySelector<T & HTMLElement>(s)!;
const all = (s: string) => [...at.querySelectorAll<HTMLElement>(s)];
beforeAll(async () => {
  document.body.append(at);
  const app = await import('./app');
  act(() => app.mount(at));
  apply = (...batch) => act(() => app.apply(batch));
});
beforeEach(() => { told.length = 0; });
afterEach(() => vi.useRealTimers());

const row = (key: string, over: Partial<SessionRow> = {}): SessionRow => ({ key, title: key, current: false, mark: '', elapsed: 0, time: '昨天', tip: '', ...over });
const group = (key: string, rows: SessionRow[], over: Partial<SessionGroup> = {}): SessionGroup => ({
  key, name: key, tip: '', active: false, current: false, listed: false, section: false, collapsed: false, count: rows.length, rows, hidden: 0, ...over });
const show = (groups: SessionGroup[], over: Partial<SideList> = {}) => apply(['sessions', { groups, found: null, note: '', empty: '', ...over }]);
const rowOf = (title: string) => all('.srow').find(e => e.querySelector('.sopen')!.textContent === title)!;

it('点一行报它的编号，不拿走焦点', () => {
  show([group('g', [row('s1', { title: '甲' }), row('s2', { title: '乙' })])]);
  expect(fireEvent.mouseDown(rowOf('乙').querySelector('.sopen')!), '焦点留在输入框').toBe(false);
  fireEvent.click(rowOf('乙').querySelector('.sopen')!);
  expect(told).toEqual([{ t: 'openSession', key: 's2' }]);
});

it('「⋯」和右键报同一个菜单、带着这一行的右下角；弹着的时候这一行保持悬停的样子', () => {
  show([group('g', [row('s1'), row('s2')])]);
  rowOf('s1').getBoundingClientRect = () => ({ right: 240, bottom: 99.6 }) as DOMRect;
  fireEvent.click(rowOf('s1').querySelector('.smore')!);
  expect(told).toEqual([{ t: 'sessionMenu', key: 's1', x: 240, y: 100 }]);
  expect(all('.held').map(e => e.textContent)).toEqual([rowOf('s1').textContent]);
  show([group('g', [row('s2'), row('s1', { mark: 'pending' })])]);
  expect(rowOf('s1').className).toContain('held');
  apply(['sideMenuClosed']);
  expect(all('.held')).toEqual([]);
  expect(fireEvent.contextMenu(rowOf('s2')), '不弹浏览器自己的菜单').toBe(false);
  expect(told.at(-1)).toMatchObject({ t: 'sessionMenu', key: 's2' });
});

it('列表重排以后，同一个会话还是同一行：按下和松开之间换了位置也点不到别人', () => {
  show([group('g', [row('s1'), row('s2')])]);
  const was = rowOf('s1');
  show([group('g', [row('s2'), row('s1', { time: '刚刚' })])]);
  expect(rowOf('s1')).toBe(was);
  fireEvent.click(was.querySelector('.sopen')!);
  expect(told).toEqual([{ t: 'openSession', key: 's1' }]);
});

it('标题、项目名、摘要里的标签原样显示', () => {
  const bad = '<img src=x onerror=alert(1)><b>x</b>';
  show([group('g', [row('s1', { title: bad })], { name: bad })]);
  expect($('.sopen').textContent).toBe(bad);
  expect($('.sname').textContent).toBe(bad);
  apply(['sessions', { groups: [], note: '', empty: '', found: [{ key: 's1', title: bad, current: true, sub: bad, tip: bad }] }]);
  expect($('.ssub').textContent).toBe(bad);
  expect(all('.slist img, .slist b')).toEqual([]);
});

it('一行只有一个标记；有标记就不写时间', () => {
  show([group('g', [row('a', { mark: 'generating' }), row('b', { mark: 'pending' }), row('c', { mark: 'done' }), row('d')])]);
  expect(['a', 'b', 'c', 'd'].map(t => rowOf(t).children[1]!.className)).toEqual(['srun', 'spend', 'sdone', 'stime']);
  expect(all('.stime')).toHaveLength(1);
});

it('生成了多久接着 Python 说的往下走', () => {
  show([]);                             // 上一条留下的秒表先停掉
  vi.useFakeTimers({ toFake: ['performance', 'setInterval', 'clearInterval'] });
  show([group('g', [row('a', { mark: 'generating', elapsed: 58 })])]);
  expect($('.srun').title).toBe('生成中 00:58');
  act(() => { vi.advanceTimersByTime(3000); });
  expect($('.srun').title).toBe('生成中 01:01');
  show([group('g', [row('a')])]);
});

it('分组：收着的只写有几个，空的说一声，后面还有的能再要一截', () => {
  show([group('g1', [], { count: 7, collapsed: true, listed: true, current: true }), group('g2', []), group('g3', [row('s1')], { count: 9, hidden: 8 })]);
  expect($('.sfold small').textContent).toBe('7');
  expect($('.sfold em').textContent).toBe('当前');
  expect(all('.snote').map(e => e.textContent)).toEqual(['暂无对话']);
  expect(all('.sgroup .smore'), '只有登记过的项目有菜单').toHaveLength(1);
  fireEvent.click(all('.sfold')[1]!);
  fireEvent.click($('.sall'));
  fireEvent.click($('.sgroup .smore'));
  expect(told).toMatchObject([{ t: 'foldGroup', key: 'g2' }, { t: 'moreSessions', key: 'g3' }, { t: 'groupMenu', key: 'g1' }]);
});

it('几百行里只有变了的那一行重画', async () => {
  const rows = Array.from({ length: 400 }, (_, i) => row(`s${i}`));
  show([group('g', rows)]);
  const touched = new Set<Node>();
  const seen = new MutationObserver(ms => ms.forEach(m => touched.add((m.target as HTMLElement).closest?.('.srow') ?? m.target)));
  seen.observe($('.slist'), { subtree: true, childList: true, attributes: true, characterData: true });
  show([group('g', rows.map((r, i) => (i === 7 ? { ...r, current: true } : { ...r })))]);
  await Promise.resolve();
  seen.disconnect();
  expect([...touched]).toEqual([rowOf('s7')]);
});

it('开始搜索就从头看结果', () => {
  show([group('g', [row('s1')])]);
  $('.slist').scrollTop = 300;
  show([group('g', [row('s1'), row('s2')])]);
  expect($('.slist').scrollTop, '平常刷新不动它').toBe(300);
  apply(['sessions', { groups: [], note: '', empty: '', found: [{ key: 's1', title: 'x', current: false, sub: '', tip: '' }] }]);
  expect($('.slist').scrollTop).toBe(0);
});

const input = () => $<HTMLInputElement>('.ssearch input');
const type = (text: string, isComposing = false) => fireEvent(Object.assign(input(), { value: text }), new InputEvent('input', { bubbles: true, isComposing }));

it('搜索框：每次改动都报，选字期间不报，回车不等', () => {
  apply(['searchBox', 3, '']);
  type('登');
  expect(told).toEqual([{ t: 'searchSessions', n: 3, text: '登', now: false }]);
  type('登lu', true);
  fireEvent.keyDown(input(), { key: 'Enter' });
  expect(told, '选词的回车不是搜索').toHaveLength(1);
  Object.assign(input(), { value: '登录' });
  fireEvent.compositionEnd(input());
  fireEvent.keyDown(input(), { key: 'Enter' });
  expect(told.slice(1)).toEqual([{ t: 'searchSessions', n: 3, text: '登录', now: false }, { t: 'searchSessions', n: 3, text: '登录', now: true }]);
});

it('Python 清空搜索框：换一个版本号，之后报的都带着它', () => {
  type('旧词');
  apply(['searchBox', 4, '']);
  expect(input().value).toBe('');
  expect($('.sclear')).toBeNull();
  type('新');
  expect(told.at(-1)).toMatchObject({ n: 4, text: '新' });
  fireEvent.click($('.sclear'));
  expect(input().value).toBe('');
  expect(told.at(-1)).toEqual({ t: 'searchSessions', n: 4, text: '', now: true });
  expect(document.activeElement).toBe(input());
});

const kb = (over: Partial<KbCard>): KbCard => ({
  state: 'ok', name: '产品库', name_tip: '', icon: 'book.svg', word: '就绪', text: '3 块', tip: '', busy: false, reindex: '重建索引', reindex_main: false, pick_main: false, locked: false, ...over });

it('知识库卡片只在知识库工作区露出来；重建期间两个按钮都不能点', () => {
  apply(['kbCard', kb({ state: 'indexing', busy: true, locked: true })], ['workspace', false, '新对话']);
  expect($('.kb')).toBeNull();
  apply(['workspace', true, '新知识库对话']);
  expect(all('.kbbtns button').map(b => (b as HTMLButtonElement).disabled)).toEqual([true, true]);
  fireEvent.click(all('.kbbtns button')[1]!);
  expect(told).toEqual([]);
  expect($('.kbbusy')).not.toBeNull();
  apply(['kbCard', kb({ state: 'none', name: '还没选', icon: '', reindex: '', pick_main: true })]);
  expect(all('.kbbtns button').map(b => [b.textContent, b.className])).toEqual([['选择目录', 'main']]);
  expect($('.newchat').textContent).toContain('新知识库对话');
  apply(['workspace', false, '新对话']);
});

it('选中哪个工作区由 Python 说，点了不自己先变', () => {
  const pressed = () => all('.seg button').map(b => b.getAttribute('aria-pressed'));
  fireEvent.click(all('.seg button')[1]!);
  expect(told).toEqual([{ t: 'pickWorkspace', kb: true }]);
  expect(pressed()).toEqual(['true', 'false']);
});

it('后台任务的数字，0 不露', () => {
  apply(['running', 2, '两个']);
  expect($('.tasks em').textContent).toBe('2');
  apply(['running', 0, '']);
  expect($('.tasks em')).toBeNull();
});

it('一条坏了不连累后面的', () => {
  const quiet = vi.spyOn(console, 'error').mockImplementation(() => {});
  apply(['sessions', null as unknown as SideList], ['running', 5, '']);
  expect($('.tasks em').textContent, '列表画不出来，别的照样').toBe('5');
  show([group('g', [row('s1')])]);
  expect(rowOf('s1')).toBeTruthy();
  quiet.mockRestore();
});
