import { expect, it } from 'vitest';
import { groupSummary } from '../messages/Tools';
import { jsonTokens, secs } from './format';

it('用时的写法和 Qt 版一样', () => expect([0.4, 59.9, 61, 3725].map(secs)).toEqual(['0 秒', '59 秒', '1 分 01 秒', '1 小时 02 分']));
it('参数着色分得出键、字符串、数字，拼回去和原文一样', () => {
  const text = '{\n  "path": "a\\"b.py",\n  "line": -12.5\n}';
  const tokens = jsonTokens(text);
  expect(tokens.map(t => t.text).join('')).toBe(text);
  expect(tokens.filter(t => t.cls).map(t => [t.cls, t.text])).toEqual([['j-key', '"path"'], ['j-str', '"a\\"b.py"'], ['j-key', '"line"'], ['j-num', '-12.5']]);
});
it('组头按种类说，一次读多个文件按文件数算', () => {
  const row = (kind: 'read' | 'cmd' | 'other', multi = false, detail = '') => ({ kind, multi, detail });
  expect(groupSummary([row('cmd'), row('read', true, 'a、b、c'), row('read')])).toBe('读取了 4 个文件，运行了 1 条命令');
  expect(groupSummary([row('other'), row('other')])).toBe('调用了 2 次工具');
  expect(groupSummary([row('read'), row('other')])).toBe('读取了 1 个文件，调用了 1 次其他工具');
});
