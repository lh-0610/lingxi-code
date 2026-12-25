import { beforeEach, expect, it } from 'vitest';
import type { DiffRun, DiffView } from '../protocol.gen';
import { BLOCK, blocks, fill, LINE, rowAt, topOf, widest } from './diff';
import { pickedText } from './held';

const run = (text: string, over: Partial<DiffRun> = {}): DiffRun => {
  const rows = text.split('\n').length - 1;
  return { text, numbers: Array.from({ length: rows }, (_, i) => `${i + 1} │ \n`).join(''), rows, color: 'mv_text', ground: '', percent: 0, marks: [], ...over };
};
const view = (runs: DiffRun[], over: Partial<DiffView> = {}): DiffView => ({ runs, gutter: 6, row: -1, ...over });
const box = document.createElement('div');
box.className = 'diff';
beforeEach(() => { document.body.replaceChildren(box); box.replaceChildren(); getSelection()?.removeAllRanges(); });
const marked = (at: Element) => [...at.querySelectorAll('span')].map(e => [e.className, e.textContent]);

it('每块不超过 BLOCK 行，拼起来就是原文，行号跟着走', () => {
  const long = Array.from({ length: BLOCK * 2 + 7 }, (_, i) => `第 ${i} 行\n`).join('');
  const cut = blocks([run('头\n'), run(long), run('尾\n')]);
  expect(cut.map(b => b.reduce((n, p) => n + p.rows, 0))).toEqual([BLOCK, BLOCK, 9]);
  expect(cut.flat().map(p => p.text).join('')).toBe(`头\n${long}尾\n`);
  expect(cut.flat().every(p => p.numbers.split('\n').length - 1 === p.rows && p.text.split('\n').length - 1 === p.rows)).toBe(true);
  expect(cut[1]![0]!.numbers.startsWith(`${BLOCK} │ `)).toBe(true);
});

it('标色的字切块以后还是那几个字', () => {
  const line = 'ab 😀cd ef\n', marks: DiffRun['marks'] = [], rows = BLOCK * 3;
  for (let i = 0; i < rows; i++) marks.push([i ? 1 : 0, 2, 'keyword'], [1, 2, 'string'], [3, 2, 'number']);      // 换行也算一个字
  const text = line.repeat(rows);
  let at = 0;
  const want = marks.map(([skip, size, kind]) => { at += skip; const s = text.slice(at, at + size); at += size; return [`tok-${kind}`, s]; });
  fill(box, view([run(text, { marks })]));
  expect(marked(box)).toEqual(want);
  expect([...box.querySelectorAll('.dblock > div:not(.dno)')].map(e => e.textContent).join('')).toBe(text);
});

it('原样纯文本：标签、脚本都是字', () => {
  const bad = '<img src=x onerror=alert(1)><script>1</script>\n';
  fill(box, view([run(bad, { marks: [[0, 10, 'string']] })]));
  expect(box.querySelectorAll('img, script').length).toBe(0);
  expect(box.querySelector('.dblock > div:not(.dno)')!.textContent).toBe(bad);
});

it('颜色、底色用 Python 给的键；没有行号就没有那一栏', () => {
  fill(box, view([run('x\n', { color: 'mv_ok', ground: 'mv_ok', percent: 14 }), run('y\n', { color: 'mv_text_sec' })], { gutter: 0 }));
  const [a, b] = [...box.querySelectorAll<HTMLElement>('.dblock > div:not(.dno)')];
  expect(a!.style.color).toBe('var(--mv-ok)');
  expect(a!.getAttribute('style')).toContain('14%');
  expect(b!.style.color).toBe('var(--mv-text-sec)');
  expect(box.querySelector('.dno')!.textContent).toBe('');
  expect(box.querySelector<HTMLElement>('.dblock')!.style.height).toBe(`${LINE * 2}px`);
});

it('最宽的一行：中文算两格，制表符按八格对齐；行再多也挑得出来', () => {
  expect(widest([run('abcdefgh\n中文中文中\nx\n')], 1)).toEqual(['中文中文中']);
  expect(widest([run('abcdefghij\n\t\tx\n')], 1)).toEqual(['\t\tx']);
  expect(widest([run('短\n'), run('a\n'.repeat(500)), run('最后这行才是最长的\n')], 1)).toEqual(['最后这行才是最长的']);
  expect(widest([])).toEqual([]);
});

it('那一行摆在正中间，不会滚到负的', () => {
  expect(topOf(-1, 400)).toBe(0);
  expect(topOf(2, 400)).toBe(0);
  expect(topOf(100, 400)).toBe(100 * LINE - (400 - LINE) / 2);
});

it('选中的字不带行号；别处选的照浏览器的', () => {
  const text = 'a\n'.repeat(BLOCK + 3);
  fill(box, view([run(text)]));
  getSelection()!.selectAllChildren(box);
  expect(pickedText()).toBe(text);
  const other = document.body.appendChild(document.createElement('p'));
  other.textContent = '别处的字';
  getSelection()!.selectAllChildren(other);
  expect(pickedText()).toBe('别处的字');
  getSelection()!.removeAllRanges();
  expect(pickedText()).toBe('');
});

it('鼠标在第几行：滚过以后也对；不是差异正文是 -1', () => {
  fill(box, view([run('一\n二\n三\n')]));
  box.querySelector('.drows')!.getBoundingClientRect = () => ({ top: 100 - LINE * 10 }) as DOMRect;
  expect([rowAt(box, 100), rowAt(box, 100 + LINE - 1), rowAt(box, 100 + LINE)]).toEqual([10, 10, 11]);
  expect(rowAt(box, -9999), '不会是负的').toBe(0);
  expect(rowAt(document.createElement('pre'), 5)).toBe(-1);
});
