import { act, fireEvent } from '@testing-library/react';
import { beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { HeaderButton, HeaderEvent, HeaderOp, ShellOp } from '../protocol.gen';

const told: (HeaderEvent)[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: HeaderEvent) => told.push(e) }));
let apply: (...batch: HeaderOp[]) => Promise<void>;
let layout: (...batch: ShellOp[]) => Promise<void>;
const page = document.createElement('div');
const $ = (id: string) => document.getElementById(id) as HTMLButtonElement;
const button = (key: HeaderButton['key'], over: Partial<HeaderButton> = {}): HeaderButton => ({ key, icon: '', text: '', tip: key, on: false, enabled: true, ...over });
const edges = { left: 260, top: 56, right: 0, bottom: 0 };

beforeAll(async () => {
  page.innerHTML = '<nav id="side"><div class="brand"></div><button id="low"></button><div class="slist"><button id="listed"></button></div></nav><header id="top"></header><div id="chat"><button id="inchat"></button></div>';
  document.body.append(page);
  const at = (left: number, top: number, right: number, bottom: number) => () => ({ left, top, right, bottom, width: right - left, height: bottom - top }) as DOMRect;
  $('low').getBoundingClientRect = at(12, 58, 248, 94);
  $('listed').getBoundingClientRect = at(12, 10, 248, 40);
  $('inchat').getBoundingClientRect = at(300, 10, 340, 40);
  const app = await import('./app');
  const shell = await import('../shell/layout');
  act(() => app.mount($('top')));
  apply = async (...batch) => { act(() => app.apply(batch)); await Promise.resolve(); };
  layout = async (...batch) => { act(() => shell.apply(batch)); await Promise.resolve(); };
});
beforeEach(() => { told.length = 0; });

it('点按钮报是哪个、第几次换会话、菜单弹在哪；灰的点不动', async () => {
  await apply(['header', 7, [button('undo', { enabled: false }), button('role', { text: '默认助手' })]]);
  told.length = 0;
  $('h-role').getBoundingClientRect = () => ({ left: 100.4, bottom: 43 }) as DOMRect;
  expect(fireEvent.mouseDown($('h-role'))).toBe(false);
  fireEvent.click($('h-role'));
  fireEvent.click($('h-undo'));
  expect(told).toEqual([{ t: 'headerClick', scene: 7, key: 'role', x: 100, y: 43 }]);
});

it('按下的样子和读屏的名字', async () => {
  await apply(['header', 7, [button('theme', { tip: '切到深色' }), button('task_panel', { on: true, tip: '收起任务面板：要求、计划' }), button('undo', { text: '撤销', tip: '长长的说明' })]]);
  expect(['theme', 'task_panel', 'undo'].map(k => $(`h-${k}`).getAttribute('aria-label'))).toEqual(['切到深色', '收起任务面板', '撤销']);
  expect($('h-task_panel').getAttribute('aria-pressed')).toBe('true');
});

it('对话区盖在底下时里面的东西不收键盘', async () => {
  await layout(['layout', edges, false, 0, 138, 1, null, null]);
  expect($('chat').hasAttribute('inert')).toBe(true);
  expect(document.documentElement.classList.contains('noside')).toBe(true);
  await layout(['layout', edges, true, 260, 138, 1, null, null]);
  expect($('chat').hasAttribute('inert')).toBe(false);
  expect(document.documentElement.classList.contains('noside')).toBe(false);
});
