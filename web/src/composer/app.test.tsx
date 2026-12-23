import { act, fireEvent } from '@testing-library/react';
import { beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { ComposerEvent, ComposerOp, QueueRow } from '../protocol.gen';

const told: ComposerEvent[] = [];
vi.mock('../shared/bridge', () => ({ send: (e: ComposerEvent) => told.push(e) }));
let apply: (...batch: ComposerOp[]) => void;
const at = document.createElement('div');
const $ = <T extends Element = HTMLElement>(s: string) => at.querySelector<T & HTMLElement>(s)!;
const last = () => told.filter(e => e.t !== 'typing' && e.t !== 'composerHeight').at(-1);
beforeAll(async () => {
  document.body.append(at);
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  // jsdom 没有编辑命令：换成直接改字、再像浏览器那样发一次 input
  document.execCommand = (_name, _ui, text = '') => {
    const el = document.activeElement as HTMLTextAreaElement;
    el.setRangeText(text, el.selectionStart, el.selectionEnd, 'end');
    return el.dispatchEvent(new Event('input', { bubbles: true }));
  };
  const app = await import('./app');
  act(() => app.mount(at));
  apply = (...batch) => act(() => app.apply(batch));
  apply(['composer', '说点什么']);
});
let version = 0;
beforeEach(() => { apply(['draft', ++version, '', $<HTMLTextAreaElement>('#input').value], ['queue', null], ['quotes', []], ['images', []]); told.length = 0; });
const type = (text: string, isComposing = false) => fireEvent(Object.assign($<HTMLTextAreaElement>('#input'), { value: text }), new InputEvent('input', { bubbles: true, isComposing }));
const row = (id: string, over: Partial<QueueRow> = {}): QueueRow => ({
  id, quotes: [], quoteCount: 0, body: id, tip: id, label: '', tone: '', result: '', note: '', editing: false, text: '',
  buttons: [{ action: 'process_now', text: '立即发送', tip: '', primary: true }, { action: 'edit', text: '编辑', tip: '', primary: false }], ...over });

it('打的字报上去，Enter 报一声，Shift+Enter 不管', () => {
  type('你好');
  expect(last()).toEqual({ t: 'typed', n: version, text: '你好' });
  fireEvent.keyDown($('#input'), { key: 'Enter', shiftKey: true });
  expect(last()!.t).toBe('typed');
  fireEvent.keyDown($('#input'), { key: 'Enter' });
  expect(last()).toEqual({ t: 'enter' });
});

it('选字期间不报字、Enter 不算发送；选定了才报', () => {
  const box = $('#input');
  fireEvent.compositionStart(box);
  type('ni', true);
  fireEvent.keyDown(box, { key: 'Enter' });
  expect(last()).toBeUndefined();
  type('你', true);
  fireEvent.compositionEnd(box);
  expect(last()).toEqual({ t: 'typed', n: version, text: '你' });
});

it('选字中途点发送键：没选定的拼音不当正文报上去', () => {
  type('看');
  fireEvent.compositionStart($('#input'));
  type('看ni', true);
  apply(['sendButton', 'enabled', '发送']);
  told.length = 0;
  fireEvent.click($('#send'));
  expect(told.filter(e => e.t !== 'typing')).toEqual([{ t: 'sendClick' }]);
  fireEvent.compositionEnd($('#input'));
});

it('没等到「选字结束」也不会从此不报', () => {
  fireEvent.compositionStart($('#input'));
  type('a');
  expect(last()).toEqual({ t: 'typed', n: version, text: 'a' });
});

it('Python 换了草稿：回一个新版本号的 typed，没变也回', () => {
  apply(['draft', ++version, '建议的话', '']);
  expect(last()).toEqual({ t: 'typed', n: version, text: '建议的话' });
  apply(['draft', ++version, '建议的话', '建议的话']);
  expect(last()).toEqual({ t: 'typed', n: version, text: '建议的话' });
});

it('发送键按状态能不能点；按下它不拿走焦点', () => {
  apply(['sendButton', 'disabled', '发送']);
  expect($<HTMLButtonElement>('#send').disabled).toBe(true);
  apply(['sendButton', 'stop', '停止（Esc）']);
  expect($('#send').getAttribute('aria-label')).toBe('停止');
  for (const id of ['#send', '#plus', '#model']) {
    expect(fireEvent.mouseDown($(id)), id).toBe(false);
    expect($(id).tabIndex, id).toBe(-1);
  }
  fireEvent.click($('#send'));
  expect(last()).toEqual({ t: 'sendClick' });
});

it('菜单：数字键直接选，方向键加 Enter 选，Esc 收起；焦点还给输入框', () => {
  const item = (key: string, number: number) => ({ key, title: key, desc: '', icon: '', checked: false, number, more: false });
  const open = () => apply(['openMenu', 'model', '模型', '', [item('a', 1), item('b', 2), item('', 0), item('c', 0)]]);
  $('#input').focus();
  open();
  expect(document.activeElement).toBe($('.menu'));
  fireEvent.keyDown($('.menu'), { key: '2' });
  expect(last()).toEqual({ t: 'pickMenu', key: 'b' });
  expect($('.menu')).toBeNull();
  expect(document.activeElement).toBe($('#input'));
  open();
  fireEvent.keyDown($('.menu'), { key: 'ArrowUp' });
  fireEvent.keyDown($('.menu'), { key: 'Enter' });
  expect(last()).toEqual({ t: 'pickMenu', key: 'c' });
  open();
  told.length = 0;
  expect(fireEvent.keyDown($('.menu'), { key: 'Escape' }), 'Esc 不能再传出去停掉正在跑的').toBe(false);
  expect($('.menu')).toBeNull();
  expect(last()).toBeUndefined();
});

it('点别处、再点一次按钮都会收起菜单', () => {
  const open = () => apply(['openMenu', 'plus', '', '', [{ key: 'a', title: 'a', desc: '', icon: '', checked: false, number: 0, more: false }]]);
  open();
  fireEvent.mouseDown(document.body);
  expect($('.menu')).toBeNull();
  open();
  told.length = 0;
  fireEvent.mouseDown($('#plus'));
  fireEvent.click($('#plus'));
  expect($('.menu')).toBeNull();
  expect(last()).toBeUndefined();
});

it('排队面板：按钮报条目和动作，暂停时有继续发送，已发送的收着', () => {
  apply(['queue', { paused: true, title: '已暂停', state: '原因 <b>', rows: [row('q1')], done: [row('q2', { result: '已发送', buttons: [] })] }]);
  expect($('.qhead').textContent).toBe('已暂停原因 <b>继续发送');
  fireEvent.click($('.qact.main'));
  expect(last()).toEqual({ t: 'queueAction', id: 'q1', action: 'process_now' });
  fireEvent.click($('.qresume'));
  expect(last()).toEqual({ t: 'queueResume' });
  expect(at.querySelectorAll('.qrow')).toHaveLength(1);
  fireEvent.click($('.qdone'));
  expect(at.querySelectorAll('.qrow')).toHaveLength(2);
});

it('页内编辑：面板重画不冲掉正在改的字；Enter 保存，Esc 取消', () => {
  const show = (editing: boolean, title = '排队 2 条') =>
    apply(['queue', { paused: false, title, state: '', done: [], rows: [row('q1', { editing, text: editing ? '原文' : '' }), row('q2')] }]);
  show(true);
  const box = $<HTMLTextAreaElement>('.qedit textarea');
  expect(document.activeElement).toBe(box);
  expect($<HTMLButtonElement>('.qact:disabled').textContent, '一次只改一条').toBe('编辑');
  box.value = '改过';
  show(true, '排队 3 条');
  expect($<HTMLTextAreaElement>('.qedit textarea').value).toBe('改过');
  fireEvent.keyDown(box, { key: 'Enter', isComposing: true });
  expect(last()).toBeUndefined();
  fireEvent.keyDown(box, { key: 'Enter' });
  expect(last()).toEqual({ t: 'queueSave', text: '改过' });
  fireEvent.keyDown(box, { key: 'Escape' });
  expect(last()).toEqual({ t: 'queueCancel' });
  show(false);
  expect(document.activeElement).toBe($('#input'));
});

it('引用、图片名、排队内容都当文字显示', () => {
  const bad = '<img src=x onerror=alert(1)>';
  apply(['quotes', [{ key: 'q', text: bad }]], ['images', [{ key: 'p', name: bad, path: bad, src: '' }]],
    ['queue', { paused: false, title: bad, state: bad, done: [], rows: [row('q1', { body: bad, note: bad })] }]);
  expect($('.qtext').textContent).toBe(bad);
  expect(at.querySelectorAll('img, [onerror]')).toHaveLength(0);
  fireEvent.click($('.qcard .x'));
  expect(last()).toEqual({ t: 'removeQuote', key: 'q' });
  fireEvent.click($('.attach .x'));
  expect(last()).toEqual({ t: 'removeImage', key: 'p' });
});

it('选定的 @文件 垫底色，自己打的不垫', () => {
  type('看 @a');
  apply(['files', 'a', false, [{ name: 'a.py', folder: false, hits: [0] }], 0]);
  $('#input').focus();
  apply(['pickedFile', 'a.py']);
  expect($<HTMLTextAreaElement>('#input').value).toBe('看 @a.py ');
  type('看 @a.py 和 @b.py');
  expect([...at.querySelectorAll('.behind mark')].map(m => m.textContent)).toEqual(['@a.py']);
});
