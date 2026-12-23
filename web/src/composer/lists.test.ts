import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ComposerEvent } from '../protocol.gen';

const told: ComposerEvent[] = [];
const replaced: unknown[][] = [];
vi.mock('./editor', () => ({ tell: (e: ComposerEvent) => told.push(e), replace: (...a: unknown[]) => replaced.push(a) }));
const { choose, close, gotCommands, gotFiles, isOpen, lists, look, mentionAt, pickedFile, press, slashPrefix, takes } = await import('./lists');

const cmd = (name: string) => ({ name, desc: '', source: 'builtin' as const });
const file = (name: string, folder = false) => ({ name, folder, hits: [] });
const at = () => lists.get().list?.at;
const type = (text: string) => look(text, text.length);
beforeEach(() => { vi.useFakeTimers(); close(); told.length = replaced.length = 0; });

describe('什么时候弹', () => {
  it.each([['/', 1, ''], ['/co', 3, 'co'], ['/压缩', 3, '压缩'], ['/co mpact', 3, 'co']])('命令：%s 光标在 %i', (text, caret, want) => {
    expect(slashPrefix(text, caret)).toBe(want);
  });
  it.each([['', 0], ['/co', 0], ['/co x', 5], ['/usr/bin', 8], ['看 /co', 5], [' /co', 4], ['/co\n', 4]])('不是命令：%s 光标在 %i', (text, caret) => {
    expect(slashPrefix(text, caret)).toBeNull();
  });
  it.each([['@', 1, 0], ['@src', 4, 0], ['看看 @a.py', 8, 3], ['(@a', 3, 1], ['a @b @c', 7, 5]])('文件：%s', (text, caret, want) => {
    expect(mentionAt(text, caret)).toBe(want);
  });
  it.each([['me@qq.com', 9], ['看@a', 3], ['@a b', 4], ['没有', 2], ['@', 0]])('不是文件：%s', (text, caret) => {
    expect(mentionAt(text, caret)).toBeNull();
  });
});

describe('命令列表', () => {
  it('每打一个字都重新问，先到的旧回答不算', () => {
    type('/'); type('/p');
    expect(told).toEqual([{ t: 'askCommands', prefix: '' }, { t: 'askCommands', prefix: 'p' }]);
    gotCommands('', [cmd('compact'), cmd('plan')], 0);
    expect(lists.get().list).toBeNull();
    gotCommands('p', [cmd('plan')], 0);
    expect(at()).toBe(0);
  });
  it('列表还没到就按了 Enter：等到了再执行，不把「/pl」当消息发出去', () => {
    type('/pl');
    press('Enter');
    expect(told).toEqual([{ t: 'askCommands', prefix: 'pl' }]);
    gotCommands('pl', [cmd('plan')], 0);
    expect(told.at(-1)).toEqual({ t: 'runCommand', name: 'plan' });
    expect(isOpen()).toBe(false);
  });
  it('一直没有回答也不能把 Enter 扣着', () => {
    type('/x');
    press('Enter');
    vi.advanceTimersByTime(3000);
    expect(told.at(-1)).toEqual({ t: 'enter' });
  });
  it('上下循环，最后一行是新建命令', () => {
    type('/'); gotCommands('', [cmd('a'), cmd('b')], 0);
    press('ArrowUp');
    expect(at()).toBe(2);
    press('Enter');
    expect(told.at(-1)).toEqual({ t: 'newCommand', prefix: '' });
  });
  it('一个都没匹配上时谁都不选，Enter 照原样发', () => {
    type('/zzz'); gotCommands('zzz', [], 0);
    expect(at()).toBe(-1);
    press('Tab');
    expect(replaced).toEqual([]);
    press('Enter');
    expect(told.at(-1)).toEqual({ t: 'enter' });
  });
  it('Tab 补全名字，换掉开头那一截', () => {
    type('/pl'); gotCommands('pl', [cmd('plan')], 0);
    press('Tab');
    expect(replaced[0]!.slice(0, 2)).toEqual([0, '/plan ']);
    expect('/pl rest'.replace(replaced[0]![2] as RegExp, '/plan ')).toBe('/plan rest');
  });
  it('Shift+Enter 照样是换行，Esc 收起', () => {
    type('/'); gotCommands('', [cmd('a')], 0);
    expect(takes('Enter', true)).toBe(false);
    expect(takes('Enter', false)).toBe(true);
    expect(takes('x', false)).toBe(false);
    press('Escape');
    expect(isOpen()).toBe(false);
    expect(takes('Enter', false)).toBe(false);
  });
});

describe('@ 文件列表', () => {
  it('打 @ 从项目根开始，接着打字是筛选', () => {
    type('看 @'); gotFiles('', false, [file('src', true)], 0); type('看 @s');
    expect(told).toEqual([{ t: 'askFiles', query: '', fresh: true }, { t: 'askFiles', query: 's', fresh: false }]);
  });
  it('进了文件夹以后，前面打的不再算筛选词；退到这一层前面又重新算', () => {
    document.body.innerHTML = '<textarea id="input"></textarea>';
    const box = document.querySelector('textarea')!;
    box.value = '@s';
    type('@s'); gotFiles('s', false, [file('src', true)], 0);
    press('Enter');
    expect(told.at(-1)).toEqual({ t: 'pickFile', name: 'src' });
    gotFiles('', true, [file('app.py'), file('utils.py')], 0);
    expect(at()).toBe(0);
    type('@sut');
    expect(told.at(-1)).toEqual({ t: 'askFiles', query: 'ut', fresh: false });
    gotFiles('ut', true, [file('utils.py')], 0);
    expect(at()).toBe(1);                                        // 不停在「..」上
    press('Enter');
    expect(told.at(-1)).toEqual({ t: 'pickFile', name: 'utils.py' });
    pickedFile('src/utils.py');
    expect(replaced).toEqual([[0, '@src/utils.py ']]);
    expect(isOpen()).toBe(false);
  });
  it('「..」是返回上一级；上下到头就停', () => {
    type('@'); gotFiles('', true, [file('a')], 0);
    press('ArrowUp');
    expect(at()).toBe(0);
    press('ArrowDown'); press('ArrowDown');
    expect(at()).toBe(1);
    choose(0);
    expect(told.at(-1)).toEqual({ t: 'pickFile', name: '..' });
  });
  it('一个都没有就不弹，这时按的 Enter 是发送', () => {
    type('@zz');
    press('Enter');
    gotFiles('zz', false, [], 0);
    expect(isOpen()).toBe(false);
    expect(told.at(-1)).toEqual({ t: 'enter' });
  });
  it('打了空格就收起', () => {
    type('@a'); gotFiles('a', false, [file('a')], 0);
    type('@a ');
    expect(isOpen()).toBe(false);
  });
});
