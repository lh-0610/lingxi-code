import { fireEvent, render } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { HookView } from '../protocol.gen';
import { HookLine } from './Tools';

const line = (more: Partial<HookView> = {}): HookView =>
  ({ head: '改完文件后', name: '格式化', cmd: 'ruff format a.py', status: '✓ 0.3s', failed: false, out: '1 file reformatted', tone: 'ok', ...more });
const row = (view: HookView) => render(<HookLine view={view} />).container.querySelector('.hook')!;

it('没出事的收着，点一下看输出；拦下、没通过的默认展开：原因要一眼看到', () => {
  const quiet = row(line());
  expect(quiet.className).not.toContain('open');
  fireEvent.click(quiet.querySelector('.hook-h')!);
  expect(quiet.className).toContain('open');
  const stopped = row(line({ head: '钩子拦下', failed: true, tone: 'bad', out: '请在 .venv 里装' }));
  expect(stopped.className).toContain('open');
  expect(stopped.querySelector('.box')!.textContent).toBe('请在 .venv 里装');
});

it('钩子写的字原样显示；没有输出的点了也不展开', () => {
  const odd = row(line({ name: '<b>x</b>', cmd: '<img src=x>', out: '' }));
  expect(odd.textContent).toContain('<b>x</b>');
  expect(odd.querySelectorAll('img, .hook-h b')).toHaveLength(1);
  fireEvent.click(odd.querySelector('.hook-h')!);
  expect(odd.className).not.toContain('open');
});
