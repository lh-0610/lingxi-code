import { act } from '@testing-library/react';
import { beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { PageOp } from './types';

// jsdom 没有排版：滚动、尺寸监听、高亮给空壳，这里只看画出来的内容
let apply: (batch: PageOp[]) => void;
const col = document.createElement('main');
col.id = 'col';
beforeAll(async () => {
  document.body.append(col);
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} });
  vi.stubGlobal('scrollTo', () => {});
  vi.stubGlobal('CSS', { highlights: new Map(), escape: (s: string) => s });
  const app = await import('./app');
  act(() => app.mount(col));
  apply = batch => act(() => app.apply(batch));
});
beforeEach(() => apply([['clear']]));
const texts = (selector: string) => [...col.querySelectorAll(selector)].map(e => e.textContent);

it('一轮画不出来只坏那一轮，内容更新后再试', () => {
  const log = vi.spyOn(console, 'error').mockImplementation(() => {});
  const broken = { validations: [null] } as never;
  apply([['user'], ['userText', [], [[0, '第一句']]], ['user'], ['userText', [], [[0, '第二句']]], ['card', 'c', broken]]);
  expect(texts('.utext')).toEqual(['第一句']);
  expect(texts('.notice')).toEqual(['这一轮没能显示出来（内容还在，详情见日志）。']);
  expect(log.mock.calls.flat().join()).toContain('这一轮没画出来');
  log.mockRestore();
  apply([['user'], ['userText', [], [[0, '第三句']]]]);
  expect(texts('.utext')).toEqual(['第一句', '第三句']);
});

it('一条操作出错不连累同一批里后面的', () => {
  const log = vi.spyOn(console, 'error').mockImplementation(() => {});
  apply([['user'], ['toolOut', 'x', null as never], ['card', 'c', null as never], ['userText', [], [[0, '还在']]]] as PageOp[]);
  log.mockRestore();
  apply([['user'], ['userText', [], [[0, '后来']]]]);
  expect(texts('.utext')).toContain('后来');
});

it('没变的轮次不重画', () => {
  apply([['user'], ['userText', [], [[0, '旧的']]], ['turn', 'm', '', false], ['final', 'b1', '<p>答</p>'], ['user'], ['turn', 'm', '', true]]);
  const old = col.querySelector('.md p')!;
  const seen: MutationRecord[] = [];
  const watch = new MutationObserver(r => seen.push(...r));
  watch.observe(old.closest('.round')!, { subtree: true, childList: true, characterData: true, attributes: true });
  for (let i = 0; i < 5; i++) apply([['stream', 'b2', '', '写'.repeat(i + 1)]]);
  expect(watch.takeRecords()).toEqual([]);
  expect(col.querySelector('.md p')).toBe(old);
  watch.disconnect();
});
