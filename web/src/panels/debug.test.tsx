import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { DbgDetail, DbgPage } from '../protocol.gen';

const told: { t: string }[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: { t: string }) => told.push(e) }));
Element.prototype.scrollIntoView = () => {};
const { Debug } = await import('./Debug');

const nasty = '<img src=x onerror=alert(1)>';
const page = (over: Partial<DbgPage> = {}): DbgPage => ({
  rows: [{ key: 'b', text: '10:02 甲', bad: false }, { key: 'a', text: '10:01 甲 失败', bad: true }], current: 'b', follow: true, split: 240, ...over });
const detail = (over: Partial<DbgDetail> = {}): DbgDetail => ({
  key: 'b', bad: false, error: '', facts: [['模型', '甲 (openai)']], asked: '请求（1 条 messages · 0 个工具）', system_note: 'system prompt', system: '你是助手',
  messages: [{ head: '[0] user', color: 'mv_indigo', text: '问', calls: '' }], tools_note: 'tools enabled (0)', tools: '', text_note: 'text（1 字）', text: '答',
  thinking_note: '', thinking: '', calls: [], ...over });

let drawn: ReturnType<typeof render>;
const show = (p = page(), d: DbgDetail | null = detail(), whole = { key: '', text: '' }, shown = true) => act(() => drawn.rerender(<Debug page={p} detail={d} whole={whole} shown={shown} />));
const $ = <T extends Element = HTMLElement>(s: string) => drawn.container.querySelector<T & HTMLElement>(s)!;
const $$ = (s: string) => [...drawn.container.querySelectorAll<HTMLElement>(s)];
const button = (text: string) => $$('button').find(b => b.textContent!.includes(text)) as HTMLButtonElement;

beforeEach(() => { drawn = render(<Debug page={page()} detail={detail()} whole={{ key: '', text: '' }} shown />); told.length = 0; });
afterEach(() => drawn.unmount());

it('字全是纯文本，一个标签也建不出来', () => {
  const all = detail({
    key: 'x', bad: true, error: nasty, facts: [[nasty, nasty]], asked: nasty, system_note: nasty, system: nasty, tools_note: nasty, tools: nasty, text_note: nasty, text: nasty,
    thinking_note: nasty, thinking: nasty, calls: [nasty], messages: [{ head: nasty, color: 'mv_text', text: nasty, calls: nasty }] });
  show(page({ rows: [{ key: 'x', text: nasty, bad: false }], current: 'x' }), all, { key: 'x', text: nasty });
  expect($$('img')).toHaveLength(0);
  expect([$('.gerr').textContent, $('.gwhole').textContent, $('.brow').textContent, $('.gmsg b').textContent]).toEqual([nasty, nasty, nasty, nasty]);
});

it('选哪次、上下键、清空、复制、跟随', () => {
  fireEvent.click($$('.brow')[1]!);
  fireEvent.keyDown($('.blist'), { key: 'ArrowDown' });
  fireEvent.keyDown($('.blist'), { key: 'ArrowUp' });
  fireEvent.click(button('复制这次调用'));
  fireEvent.click(button('跟随最新'));
  fireEvent.click(button('清空'));
  expect(told).toEqual([{ t: 'dbgPick', key: 'a' }, { t: 'dbgPick', key: 'a' }, { t: 'dbgCopy', key: 'b' }, { t: 'dbgFollow', on: false }, { t: 'dbgClear' }]);
});

it('一条都没有：不能清、不能复制，方向键不报', () => {
  show(page({ rows: [], current: '' }), null);
  expect([button('清空').disabled, button('复制这次调用').disabled, $('.gdetail').textContent]).toEqual([true, true, '还没有调用过模型。']);
  for (const key of ['ArrowDown', 'ArrowUp', 'Home', 'End']) fireEvent.keyDown($('.blist'), { key });
  expect(told).toEqual([]);
});

it('完整记录点开才要；别的那次的不画；长的分段，拼起来一个字不差', () => {
  fireEvent.click(button('完整记录'));
  expect(told).toEqual([{ t: 'dbgWhole', key: 'b', on: true }]);
  show(page(), detail(), { key: 'a', text: '别的' });
  expect($('.gwhole')).toBeNull();
  const text = Array.from({ length: 1001 }, (_, i) => `第 ${i} 行`).join('\n');
  show(page(), detail(), { key: 'b', text });
  expect([$('.gwhole').textContent, $$('.gwhole span').length]).toEqual([text, 6]);
  told.length = 0;
  fireEvent.click(button('完整记录'));
  expect(told).toEqual([{ t: 'dbgWhole', key: 'b', on: false }]);
});

it('换了一次从头看；思考、错误没有就不占地方', () => {
  $('.gdetail').scrollTop = 50;
  show(page({ current: 'a' }), detail({ key: 'a', text: '别的答案' }));
  expect([$('.gdetail').scrollTop, $$('.gerr, .gthink').length, $('.gdetail').textContent!.includes('别的答案')]).toEqual([0, 0, true]);
});
