import { expect, it } from 'vitest';
import { asBlock, replaced } from './draft';

it.each([
  ['清空时接着打的字留着', ['hello yo', 8, '', 'hello'], { text: ' yo', caret: 3 }],
  ['光标在留下的字中间', ['hello yo', 7, '', 'hello'], { text: ' yo', caret: 2 }],
  ['没多打字就整个换掉，光标到最后', ['旧的', 1, '新的内容', '旧的'], { text: '新的内容', caret: 4 }],
  ['中间改过、对不上：按 Python 的来', ['heLLo', 5, '', 'hello'], { text: '', caret: 0 }],
] as const)('%s', (_name, args, want) => { expect(replaced(...(args as [string, number, string, string]))).toEqual(want); });

it('贴进来的一整块自己起一行', () => {
  expect(asBlock('', 'x')).toBe('x');
  expect(asBlock('前面\n', 'x')).toBe('x');
  expect(asBlock('前面', 'x')).toBe('\nx');
});
