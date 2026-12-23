import { act, fireEvent } from '@testing-library/react';
import { beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { PanelEvent, PanelOp, TaskStep, TaskView } from '../protocol.gen';

const told: PanelEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: PanelEvent) => told.push(e) }));
let apply: (...batch: PanelOp[]) => void;
const at = document.createElement('aside');
const $ = <T extends Element = HTMLElement>(s: string) => at.querySelector<T & HTMLElement>(s)!;
const all = (s: string) => [...at.querySelectorAll<HTMLElement>(s)];
beforeAll(async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  document.body.append(at);
  const app = await import('./app');
  act(() => app.mount(document.createElement('section'), at));
  apply = (...batch) => act(() => app.apply(batch));
});
beforeEach(() => { told.length = 0; });

const step = (key: string, over: Partial<TaskStep> = {}): TaskStep => ({ key, text: key, status: 'pending', ...over });
const view = (over: Partial<TaskView> = {}): TaskView => ({
  progress: '0/1 完成', percent: 0, switched: '', undo: '', requests: [], limits: [], steps: [], change: { summary: '', reason: '' },
  status: { text: '尚未执行检查，没有验证证据', color: 'mv_muted', bold: false, rest: '', items: [], more: '' }, ...over });
const show = (over: Partial<TaskView> = {}, scene = 1) => apply(['taskPanel', scene, view(over)]);
const button = (text: string) => all('button').find(b => b.textContent === text)!;
const heads = () => all('h3').map(e => e.textContent);

it('没有任务：说明这里会出现什么，固定限制可以先加；改动的文件照样列', () => {
  apply(['taskPanel', 3, null]);
  expect($('.tempty b').textContent).toBe('还没有任务');
  expect(heads()).toEqual([]);
  fireEvent.click(button('添加固定限制'));
  expect(told).toEqual([{ t: 'taskLimits', scene: 3 }]);
  apply(['taskFiles', [{ key: 'f1', path: 'a.py', added: 1, removed: 0, fresh: false }], 1, '']);
  expect(heads()).toEqual(['改动的文件']);
  apply(['taskFiles', [], 0, '']);
});

it('点步骤、文件、撤销，报的都是自己的编号，不拿走焦点', () => {
  show({ steps: [step('s1', { status: 'done' }), step('s2', { status: 'in_progress' })], switched: '已开始新任务', undo: 'u1' });
  apply(['taskFiles', [{ key: 'f1', path: 'src/a.py', added: 3, removed: 1, fresh: false }], 1, '']);
  expect(fireEvent.mouseDown(all('.tstep')[1]!)).toBe(false);
  fireEvent.click(all('.tstep')[1]!);
  fireEvent.click($('.tfile'));
  fireEvent.click(button('撤销任务切换'));
  fireEvent.click(button('编辑限制'));
  expect(told).toEqual([{ t: 'taskStep', key: 's2' }, { t: 'taskFile', key: 'f1' }, { t: 'taskUndo', key: 'u1' }, { t: 'taskLimits', scene: 1 }]);
});

it('按下以后计划换了，松开的不会算到新计划的步骤上', () => {
  show({ steps: [step('s1'), step('s2')] });
  const was = all('.tstep')[1]!;
  show({ steps: [step('s7'), step('s8')] });
  fireEvent.click(was);
  expect(told).toEqual([]);
});

it('进行中的圆环只在这一轮跑着时转', () => {
  show({ steps: [step('s1', { status: 'done' }), step('s2', { status: 'in_progress' }), step('s3')] });
  apply(['taskRunning', false]);
  expect(all('.run')).toEqual([]);
  apply(['taskRunning', true]);
  expect(all('.run').map(e => e.closest('.tstep')!.textContent)).toEqual(['s2']);
  expect(all('.tstep i').map(e => e.getAttribute('aria-label'))).toEqual(['完成', '进行中', '待办']);
});

it('要求、限制、步骤、原因、命令里的标签原样显示', () => {
  const bad = '<img src=x onerror=alert(1)><b>x</b>';
  show({ requests: [{ label: '原始要求', id: 'msg-1', note: '；来源未确认', text: bad, full: '全文' }], limits: [bad], steps: [step('s1', { text: bad })],
    change: { summary: bad, reason: bad }, switched: bad, status: { text: bad, color: 'mv_bad', bold: true, rest: bad, items: [bad], more: '' } });
  apply(['taskEvidence', [{ name: bad, label: bad, color: 'mv_ok' }], ''], ['taskFiles', [{ key: 'f1', path: bad, added: null, removed: null, fresh: false }], 1, '']);
  expect(all('img')).toEqual([]);
  expect($('.tstep span').textContent).toBe(bad);
  expect($('.tproof code').textContent).toBe(bad);
  expect(all('.ttext')[0]!.textContent).toBe(`原始要求（msg-1；来源未确认）：${bad}`);
  expect((all('.ttext')[0]!.firstChild as HTMLElement).title).toBe('全文');
  expect($('.tproof span').style.color).toBe('var(--mv-ok)');
});

it('没有步骤就没有进度条和计划那一段；行数说不出就不写', () => {
  show({ percent: null, progress: '准备中' });
  expect([$('.tbar'), $('.ttop span').textContent]).toEqual([null, '准备中']);
  expect(heads()).not.toContain('执行计划步骤');
  apply(['taskFiles', [{ key: 'f1', path: 'a.bin', added: null, removed: null, fresh: false }, { key: 'f2', path: 'n.py', added: 9, removed: 0, fresh: true }], 2, '展开全部（还有 3 个）']);
  expect(all('.tstat').map(e => e.textContent)).toEqual(['', '新文件+9']);
  fireEvent.click(button('展开全部（还有 3 个）'));
  apply(['taskEvidence', [], '收起']);
  fireEvent.click(button('收起'));
  expect(told).toEqual([{ t: 'taskMore', what: 'files' }, { t: 'taskMore', what: 'evidence' }]);
});

it('滚到哪了停下来报一次，页面重来时滚回去', () => {
  vi.useFakeTimers();
  const box = $('.tscroll');
  for (const top of [10, 40, 90]) { box.scrollTop = top; fireEvent.scroll(box); }
  vi.advanceTimersByTime(300);
  expect(told).toEqual([{ t: 'panelScrolled', name: 'task', top: 90 }]);
  vi.useRealTimers();
  apply(['panelScroll', 'task', 33]);
  expect(box.scrollTop).toBe(33);
});

it('画不出来只坏这一块，下一份来了照样画', () => {
  const quiet = vi.spyOn(console, 'error').mockImplementation(() => {});
  show({ steps: null as unknown as TaskStep[] });
  expect(at.textContent).toContain('任务面板没能显示出来');
  expect($('.edge'), '还能拖').not.toBeNull();
  show({ steps: [step('s1')] });
  expect(all('.tstep').length).toBe(1);
  quiet.mockRestore();
});
