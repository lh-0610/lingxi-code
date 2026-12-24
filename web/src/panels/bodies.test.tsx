import { act, fireEvent } from '@testing-library/react';
import { beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { DocBar, FileShell, PanelEvent, PanelOp } from '../protocol.gen';

const told: PanelEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: PanelEvent) => told.push(e) }));
const at = document.createElement('section');
at.id = 'file';
let apply: (...batch: PanelOp[]) => void;
beforeAll(async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  Element.prototype.scrollIntoView = vi.fn();
  document.body.append(at);
  const app = await import('./app');
  act(() => app.mount(at, document.createElement('aside')));
  apply = (...batch) => act(() => app.apply(batch));
});
beforeEach(() => { told.length = 0; });

const $ = <T extends Element = HTMLElement>(s: string) => at.querySelector<T & HTMLElement>(s)!;
const all = (s: string) => [...at.querySelectorAll<HTMLElement>(s)];
const look = (body: FileShell['body'], key = '') => apply(['fileShell', { tabs: [], web: false, expanded: false, banner: '', said: '', path: '', hint: '', body, at: key }]);
const diff = (key: string, text: string): PanelOp => ['diff', key, { gutter: 0, row: -1, runs: [{ numbers: '\n', text: `${text}\n`, rows: 1, color: 'mv_text', ground: '', percent: 0, marks: [] }] }];
const bar = (key: string, over: Partial<DocBar> = {}): PanelOp => ['docBar', key, {
  changes: false, tools: true, page: '2 / 5 页', arrows: true, prev: true, next: true, percent: true, zoom: '适合宽度', note: '由 Word 排版', message: '', busy: false, can_open: false, ...over }];
const button = (tip: string) => all('.fbody:not([hidden]) button').find(b => (b.title || b.textContent!).startsWith(tip))! as HTMLButtonElement;
const doc = (key: string, over: Partial<DocBar> = {}) => { apply(diff(key, '改动'), ['docZoom', key, null], ['docSheets', key, { n: 3, sizes: [[595, 842]] }], bar(key, over)); look('doc', key); };

it('只露正看着的那份，别的藏着不卸载', () => {
  apply(diff('diff0', '甲'), diff('diff1', '乙'));
  look('diff', 'diff1');
  const was = all('.fbody')[0];
  expect(all('.fbody').map(e => e.hidden)).toEqual([true, false]);
  look('diff', 'diff0');
  expect(all('.fbody')[0]).toBe(was);
  look('');
  expect(all('.fbody').every(e => e.hidden), '看的是 Qt 控件：都藏着').toBe(true);
  apply(['dropBody', 'diff0'], ['dropBody', 'diff1']);
  expect(all('.fbody')).toEqual([]);
});

it('每个按钮报自己那份的编号和第几版', () => {
  doc('doc1');
  for (const tip of ['上一页', '下一页', '缩小', '放大', '点一下回到', '用默认', '在文件夹', '改动']) fireEvent.click(button(tip));
  expect(told).toEqual([
    { t: 'docStep', key: 'doc1', n: 3, by: -1 }, { t: 'docStep', key: 'doc1', n: 3, by: 1 },
    { t: 'docScale', key: 'doc1', n: 3, by: -1, scale: 1 }, { t: 'docScale', key: 'doc1', n: 3, by: 1, scale: 1 }, { t: 'docScale', key: 'doc1', n: 3, by: 0, scale: 1 },
    { t: 'docFile', key: 'doc1', what: 'open' }, { t: 'docFile', key: 'doc1', what: 'reveal' }, { t: 'docTab', key: 'doc1', changes: true }]);
  apply(['dropBody', 'doc1']);
});

it('到头了按钮是灰的；窄了先收起箭头，再收起比例', () => {
  doc('doc1', { prev: false, next: false });
  fireEvent.click(button('上一页'));
  fireEvent.click(button('下一页'));
  expect(told).toEqual([]);
  apply(bar('doc1', { arrows: false }));
  expect(button('下一页')).toBeUndefined();
  expect(button('点一下回到')).toBeDefined();
  apply(bar('doc1', { arrows: false, percent: false }));
  expect(button('点一下回到')).toBeUndefined();
  expect(button('放大')).toBeDefined();
  apply(['dropBody', 'doc1']);
});

it('没有页面时说一句话，按纯文本；转着的时候有圈，没有按钮', () => {
  doc('doc1', { tools: false, note: '', message: '没装 <b>Word</b>\n第二行', can_open: true });
  expect($('.dsay p').textContent).toBe('没装 <b>Word</b>\n第二行');
  expect($('.dsay b')).toBeNull();
  fireEvent.click(button('用默认程序打开'));
  expect(told).toEqual([{ t: 'docFile', key: 'doc1', what: 'open' }]);
  apply(bar('doc1', { tools: false, message: '正在转换…', busy: true }));
  expect($('.dspin')).not.toBeNull();
  expect(all('.dsay button')).toEqual([]);
  apply(['dropBody', 'doc1']);
});

it('看改动时页面藏着，说明和那句话也不出来', () => {
  doc('doc1', { changes: true, tools: false, note: '', message: '正在转换…', busy: true });
  expect(all('.dmain').map(e => e.hidden)).toEqual([true, false]);
  expect($('.dsay')).toBeNull();
  expect($('.diff').textContent).toContain('改动');
  apply(['dropBody', 'doc1']);
});

it('按住 Ctrl 滚：一格一档，触摸板的小步攒够了才算；不按 Ctrl 不管', () => {
  doc('doc1');
  const roll = (deltaY: number, ctrlKey = true) => { const e = new WheelEvent('wheel', { deltaY, ctrlKey, bubbles: true, cancelable: true }); $('.dsheets').dispatchEvent(e); };
  roll(-100, false);
  expect(told).toEqual([]);
  roll(-100);
  roll(100);
  expect(told.map(e => (e as { by: number }).by)).toEqual([1, -1]);
  told.length = 0;
  for (let i = 0; i < 9; i++) roll(-10);
  expect(told.length).toBe(1);
  apply(['dropBody', 'doc1']);
});

it('打字的键把键盘还给输入框；复制、方向键不还', async () => {
  const editor = await import('../composer/editor');
  const focus = vi.spyOn(editor, 'focus').mockImplementation(() => {});
  apply(diff('diff0', '甲'));
  look('diff', 'diff0');
  for (const e of [{ key: 'c', ctrlKey: true }, { key: 'ArrowDown' }, { key: ' ' }, { key: 'Enter' }]) fireEvent.keyDown($('.diff'), e);
  expect(focus).not.toHaveBeenCalled();
  fireEvent.keyDown($('.diff'), { key: 'x' });
  expect(focus).toHaveBeenCalledTimes(1);
  focus.mockRestore();
  apply(['dropBody', 'diff0']);
});

it('在看文件：最近一次点、滚都在正文上；在别处点了、打了字就不算', async () => {
  const { isReading } = await import('../shared/reading');
  apply(diff('diff0', '甲'));
  look('diff', 'diff0');
  const box = document.body.appendChild(document.createElement('textarea'));
  fireEvent.pointerDown($('.diff'));
  expect(isReading()).toBe(true);
  fireEvent.keyDown($('.diff'), { key: 'ArrowDown' });
  expect(isReading()).toBe(true);
  for (const e of [{ key: 'Control', ctrlKey: true }, { key: 'c', ctrlKey: true }]) fireEvent.keyDown(box, e);
  expect(isReading(), '键盘在输入框里，复制的是文件里的字').toBe(true);
  fireEvent.keyDown(box, { key: 'a' });
  expect(isReading()).toBe(false);
  fireEvent.wheel($('.dblock'));
  expect(isReading()).toBe(true);
  look('');
  expect(isReading(), '切到别的标签').toBe(false);
  look('diff', 'diff0');
  fireEvent.pointerDown(box);
  expect(isReading()).toBe(false);
  apply(['dropBody', 'diff0']);
});
