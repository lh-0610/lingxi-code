import { act, fireEvent } from '@testing-library/react';
import { afterAll, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { ComposerOp, HostEvent, PageOp } from '../protocol.gen';

const told: HostEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: HostEvent) => told.push(e) }));
const add = (tag: string, id: string, to: Element = document.body) => to.appendChild(Object.assign(document.createElement(tag), { id }));
const chat = add('div', 'chat'), scroll = add('div', 'scroll', chat), col = add('main', 'col', scroll), foot = add('footer', 'composer', chat);
let page: typeof import('./app'), composer: typeof import('../composer/app');
const apply = (...batch: PageOp[]) => act(() => page.apply(batch));
const cards = (...batch: ComposerOp[]) => act(() => composer.apply(batch));
const $ = <T extends Element = HTMLElement>(s: string) => document.querySelector<T & HTMLElement>(s);
const box = () => $<HTMLInputElement>('#bar input')!;
const button = (text: string) => [...document.querySelectorAll<HTMLElement>('#bar button')].find(b => b.textContent === text)!;
const quoted = () => told.filter(e => e.t === 'quote');
const marks = new Map<string, unknown>();

/** 选中第 n 段回复，松开鼠标。 */
function pick(n: number) {
  const p = document.querySelectorAll('.md p')[n]!;
  fireEvent.mouseDown(p, { button: 0 });
  getSelection()!.selectAllChildren(p);
  fireEvent.mouseUp(p, { button: 0 });
  act(() => { vi.advanceTimersByTime(1); });
}
const type = (value: string) => fireEvent.input(box(), { target: { value } });
const enter = (more = {}) => fireEvent.keyDown(box(), { key: 'Enter', ...more });

beforeAll(async () => {
  vi.useFakeTimers();
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal('CSS', { highlights: marks, escape: (s: string) => s });
  vi.stubGlobal('Highlight', class { constructor(public range: Range) {} });
  page = await import('./app');
  composer = await import('../composer/app');
  act(() => { page.mount(col); composer.mount(foot); });
  cards(['composer', '说点什么']);
});
afterAll(() => { vi.useRealTimers(); });
beforeEach(() => {
  apply(['clear'], ['user'], ['turn', 'm', '', false], ['final', 'b1', '<p>第一段</p><p>第二段</p>']);
  cards(['quotes', [], false]);
  getSelection()!.removeAllRanges();
  act(() => { vi.advanceTimersByTime(500); });
  told.length = 0;
});

it('选中就出来，键盘已经在小框里，选中的样子还留着', () => {
  pick(0);
  expect([$('#bar .btext')!.textContent, document.activeElement === box(), marks.has('quoted')]).toEqual(['第一段', true, true]);
  type('改成 1');
  enter();
  expect(quoted()).toEqual([{ t: 'quote', text: '第一段', reply: '改成 1' }]);
  expect([$('#bar'), marks.has('quoted'), getSelection()!.isCollapsed]).toEqual([null, false, true]);
  pick(1);
  expect(box().value, '下一段是空的').toBe('');
  fireEvent.click(button('加入'));
  expect(quoted()[1], '不写就是纯引用').toEqual({ t: 'quote', text: '第二段', reply: '' });
});

it('选字的回车不算，按住不放只算一次', () => {
  pick(0);
  enter({ isComposing: true });
  enter({ keyCode: 229 });
  enter({ repeat: true });
  expect([quoted(), !!$('#bar')]).toEqual([[], true]);
});

it('没写字：点别处、滚动、Esc 都收；Esc 不往外传', () => {
  const out = vi.fn();
  addEventListener('keydown', out);
  for (const go of [() => fireEvent.mouseDown(document.body), () => fireEvent.scroll(scroll), () => fireEvent.keyDown(box(), { key: 'Escape' })]) {
    pick(0);
    expect($('#bar')).not.toBeNull();
    go();
    expect([$('#bar'), marks.has('quoted')]).toEqual([null, false]);
  }
  expect(out).not.toHaveBeenCalled();
  fireEvent.keyDown(document.body, { key: 'Escape' });
  expect(out, '没有小框时 Esc 是别人的').toHaveBeenCalledTimes(1);
  removeEventListener('keydown', out);
});

it('写了字：滚动、点别处、又选了别的都还在，整个对话重画一遍（换主题）也在；只有 Esc 收', () => {
  pick(0);
  type('写到一半');
  fireEvent.scroll(scroll);
  fireEvent.mouseDown(document.body);
  pick(1);
  expect([$('#bar .btext')!.textContent, box().value]).toEqual(['第一段', '写到一半']);
  fireEvent.keyDown(document.body, { key: 'Escape' });
  expect($('#bar')).toBeNull();
  pick(0);
  type('写到一半');
  apply(['clear'], ['user'], ['turn', 'm', '', false], ['final', 'b1', '<p>第一段</p>']);
  expect(box().value).toBe('写到一半');
  enter();
  expect(quoted()).toEqual([{ t: 'quote', text: '第一段', reply: '写到一半' }]);
});

it('跟着输出自己往下滚的不算用户滚：小框留着；用户滚了才收，键盘还给输入框', () => {
  pick(0);
  let height = 900;
  Object.defineProperty(scroll, 'scrollHeight', { get: () => height, configurable: true });
  Object.defineProperty(scroll, 'clientHeight', { value: 100, configurable: true });
  apply(['toEnd']);
  fireEvent.scroll(scroll);
  height = 1200;
  apply(['stream', 'b9', '', '又来一段'], ['toEnd']);
  fireEvent.scroll(scroll);
  expect(document.activeElement).toBe(box());
  scroll.scrollTop = 300;
  fireEvent.scroll(scroll);
  expect([$('#bar'), document.activeElement?.id]).toEqual([null, 'input']);
  delete (scroll as unknown as Record<string, unknown>).scrollHeight;
  delete (scroll as unknown as Record<string, unknown>).clientHeight;
});

it('往上滚了、滚动事件还没到，新内容先到：不拽回底部，那一下照样算用户滚的', () => {
  pick(0);
  let height = 900;
  Object.defineProperty(scroll, 'scrollHeight', { get: () => height, configurable: true });
  Object.defineProperty(scroll, 'clientHeight', { value: 100, configurable: true });
  apply(['toEnd']);
  fireEvent.scroll(scroll);
  expect(scroll.scrollTop, '停在底部，跟着').toBe(800);
  scroll.scrollTop = 780;                                    // 离底部 40 以内：还算跟着
  apply(['selectBody', '没有这一段']);
  expect(scroll.scrollTop).toBe(800);
  fireEvent.scroll(scroll);
  expect($('#bar'), '程序自己滚回去的，小框留着').not.toBeNull();
  scroll.scrollTop = 600;                                    // 用户往上滚了 200，滚动事件要下一帧才到
  apply(['selectBody', '没有这一段']);                        // 这之前先来了一条
  expect(scroll.scrollTop, '没被拽回底部').toBe(600);
  fireEvent.scroll(scroll);
  expect([$('#bar'), document.activeElement?.id]).toEqual([null, 'input']);
  height = 1200;
  apply(['stream', 'b9', '', '又来一段']);
  expect(scroll.scrollTop, '往上翻了就不跟').toBe(600);
  delete (scroll as unknown as Record<string, unknown>).scrollHeight;
  delete (scroll as unknown as Record<string, unknown>).clientHeight;
});

it('小框里点右键是文字框的菜单；在菜单上松手，小框不会又冒出来', () => {
  pick(0);
  fireEvent.mouseDown(box(), { button: 2 });
  fireEvent.contextMenu(box());
  expect([told.at(-1)!.t, !!$('#bar')]).toEqual(['inputMenu', true]);
  fireEvent.keyDown(box(), { key: 'Escape' });
  getSelection()!.selectAllChildren(document.querySelector('.md p')!);
  const menu = add('div', 'popups');
  fireEvent.mouseDown(menu, { button: 0 });
  fireEvent.mouseUp(menu, { button: 0 });
  act(() => { vi.advanceTimersByTime(5); });
  expect($('#bar')).toBeNull();
  menu.remove();
});

it('满了：写的字留着；已经引过的那段还能补', () => {
  cards(['quotes', [{ key: 'q', text: '第二段', reply: '' }], true]);
  pick(0);
  type('写好了');
  enter();
  expect([quoted().length, box().value]).toEqual([1, '写好了']);
  fireEvent.keyDown(box(), { key: 'Escape' });
  pick(1);
  type('补一句');
  enter();
  expect($('#bar')).toBeNull();
});

it('复制：按钮、Ctrl+C 都是选中的那段；在小框里选了字就复制小框里的', () => {
  pick(0);
  const got: string[] = [];
  const copy = () => { const e = Object.assign(new Event('copy', { bubbles: true, cancelable: true }), { clipboardData: { setData: (_t: string, s: string) => got.push(s) } }); fireEvent(box(), e); return e.defaultPrevented; };
  expect([copy(), got]).toEqual([true, ['第一段']]);
  type('改成 1');
  box().setSelectionRange(0, 2);
  expect(copy()).toBe(false);
  fireEvent.click(button('复制'));
  expect(told).toEqual([{ t: 'copy', text: '第一段' }]);
  expect($('#bar')).toBeNull();
});

it('在选中的字上点右键：菜单还认得选中的是什么', () => {
  pick(0);
  getSelection()!.removeAllRanges();                       // 键盘进了小框，浏览器自己的选中就没了
  const p = document.querySelector('.md p')!;
  fireEvent.mouseDown(p, { button: 2 });
  fireEvent.contextMenu(p);
  expect(told.at(-1)).toMatchObject({ t: 'menu', text: '第一段' });
  expect($('#bar')).toBeNull();
});

it('输入框上面每段一条，写过回复的有标记；气泡里回复跟在自己那段下面', () => {
  cards(['quotes', [{ key: 'a', text: '甲', reply: '<b>改</b>' }, { key: 'b', text: '乙', reply: '' }], false]);
  expect([...document.querySelectorAll('.qcard')].map(e => e.textContent)).toEqual(['甲附带回复', '乙']);
  expect($('.qtext')!.title).toBe('甲\n\n回复：<b>改</b>');
  apply(['user'], ['userText', [{ text: '甲', reply: [[0, '照 '], [1, '@a.py']] }, { text: '乙', reply: [] }], [[0, '完']]]);
  const bubble = [...document.querySelectorAll('.bubble')].at(-1)!;
  expect([...bubble.children].map(e => [e.className.trim(), e.textContent])).toEqual([['quote', '甲'], ['utext ureply', '照 @a.py'], ['quote', '乙'], ['utext', '完']]);
  expect(bubble.querySelector('b')!.textContent).toBe('@a.py');
});
