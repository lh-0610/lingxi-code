import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const asked: [string, boolean][] = [];
let hits: [number, number] | null = [1, 3];
vi.mock('./search', () => ({ search: (text: string, back: boolean) => { asked.push([text, back]); return text ? hits : null; } }));
const { SearchBar, closeSearch, nextHit, stale, toggleSearch } = await import('./SearchBar');

const chat = Object.assign(document.body.appendChild(document.createElement('div')), { id: 'chat' });
const typing = chat.appendChild(document.createElement('textarea'));
const elsewhere = document.body.appendChild(document.createElement('input'));
const bar = () => document.querySelector<HTMLElement>('#finder');
const field = () => bar()!.querySelector('input')!;
const said = () => bar()!.querySelector('span')!.textContent;
const write = (text: string) => fireEvent.input(field(), { target: { value: text } });
const enter = (more = {}) => fireEvent.keyDown(field(), { key: 'Enter', ...more });

let drawn: ReturnType<typeof render>;
beforeEach(() => { hits = [1, 3]; drawn = render(<SearchBar />); typing.focus(); act(toggleSearch); asked.length = 0; });
afterEach(() => { act(() => { closeSearch(); }); chat.removeAttribute('inert'); drawn.unmount(); });

describe('对话内搜索那一条', () => {
  it('打开就能打字；回车下一处，Shift+回车上一处，数出来写在旁边；前后空格不算', () => {
    expect(document.activeElement).toBe(field());
    write('  甲 ');
    enter();
    expect(asked.at(-1)).toEqual(['甲', false]);
    expect(said()).toBe('1 / 3');
    hits = [3, 3];
    enter({ shiftKey: true });
    expect([asked.at(-1), said()]).toEqual([['甲', true], '3 / 3']);
    hits = [0, 0];
    enter();
    expect(said()).toBe('没有');
  });

  it('改了字、换了对话：数的不作数了，画的高亮也清掉', () => {
    write('甲');
    enter();
    write('甲乙');
    expect([asked.at(-1), said()]).toEqual([['', false], '']);
    enter();
    act(stale);
    expect(said()).toBe('');
  });

  it('正在选字时的回车是选字的，不是搜索', () => {
    write('jia');
    asked.length = 0;
    enter({ isComposing: true });
    enter({ keyCode: 229 });
    expect(asked).toEqual([]);
  });

  it('F3 只在开着时跳', () => {
    write('甲');
    let took = false;
    act(() => { took = nextHit(true); });
    expect([took, asked.at(-1), said()]).toEqual([true, ['甲', true], '1 / 3']);
    act(() => { closeSearch(); });
    asked.length = 0;
    expect([nextHit(false), asked]).toEqual([false, []]);
  });

  it('收起：高亮清掉，键盘还给原来的地方；键盘已经在别处的不动它', () => {
    write('甲');
    enter();
    act(() => { expect(closeSearch()).toBe(true); });
    expect([bar(), asked.at(-1), document.activeElement]).toEqual([null, ['', false], typing]);
    expect(closeSearch(), '没开着：Esc 该归别的').toBe(false);
    act(toggleSearch);
    elsewhere.focus();
    act(toggleSearch);
    expect(document.activeElement).toBe(elsewhere);
  });

  it('对话区被整块盖住时不开', () => {
    act(() => { closeSearch(); });
    chat.setAttribute('inert', '');
    act(toggleSearch);
    expect(bar()).toBeNull();
  });

  it('三个按钮', () => {
    write('甲');
    const [up, down, shut] = bar()!.querySelectorAll('button');
    fireEvent.click(up!);
    fireEvent.click(down!);
    expect(asked.slice(-2)).toEqual([['甲', true], ['甲', false]]);
    fireEvent.click(shut!);
    expect(bar()).toBeNull();
  });
});
