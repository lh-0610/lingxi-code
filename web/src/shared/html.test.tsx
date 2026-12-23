import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Html } from './html';

const show = (html: string) => render(<Html html={html} />).container;

describe('模型写的内容当不可信处理', () => {
  it.each([
    ['脚本', '<script>window.x=1</script>'],
    ['事件属性', '<p onclick="x()" onmouseover="x()">字</p>'],
    ['图片', '<img src="https://example.com/a.png" onerror="x()">'],
    ['内嵌页面', '<iframe src="https://example.com"></iframe>'],
    ['SVG', '<svg onload="x()"><a href="javascript:x()"><text>字</text></a></svg>'],
    ['样式', '<p style="position:fixed;inset:0">字</p><style>*{display:none}</style>'],
    ['表单', '<form action="https://example.com"><input name="a"><button>交</button></form>'],
  ])('%s 不会留下来', (_name, html) => {
    expect(show(html).querySelector('script,img,iframe,svg,style,form,input,[onclick],[onmouseover],[style]')).toBeNull();
  });
  it('链接只放行认识的协议', () => {
    const links = show('<a href="javascript:x()">a</a><a href=" JAVASCRIPT:x()">b</a><a href="data:text/html,x">c</a><a href="file:///c:/x">d</a>' +
      '<a href="https://a.com">e</a><a href="lingxi-file:src/a.py:3">f</a>').querySelectorAll('a');
    expect([...links].map(a => a.getAttribute('href'))).toEqual([null, null, null, null, 'https://a.com', 'lingxi-file:src/a.py:3']);
  });
  it('类名只放行自己用的，不能借页面里现成的样式', () =>
    expect(show('<span class="tok-keyword card main">x</span>').querySelector('span')!.className).toBe('tok-keyword'));
  it('不认识的标签去掉外壳，里面的字留着', () => expect(show('<marquee>重要<b>内容</b></marquee>').innerHTML).toBe('重要<b>内容</b>'));

  it('整个工程只有图标那一处直接塞 HTML', () => {
    const files = Object.entries(import.meta.glob<string>('../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true })).filter(([f]) => !f.includes('.test.'));
    expect(files.length).toBeGreaterThan(10);
    const uses = files.flatMap(([f, code]) => [...code.matchAll(/dangerouslySetInnerHTML=|\.innerHTML\s*=|insertAdjacentHTML|document\.write/g)].map(() => f));
    expect(uses).toEqual(['./ui.tsx']);
  });
});

describe('排版', () => {
  it('代码块带语言名和复制按钮，表格套一层能横向滚的壳', () => {
    const c = show('<pre data-lang="Python"><code><span class="tok-keyword">def</span> f(): ...\n</code></pre><table><thead><tr><th style="text-align: right;">列</th></tr></thead></table>');
    expect(c.querySelector('.code-head span')!.textContent).toBe('Python');
    expect(c.querySelector('.code-head button')!.getAttribute('aria-label')).toBe('复制代码');
    expect(c.querySelector('pre')!.textContent).toBe('def f(): ...\n');
    expect(c.querySelector<HTMLElement>('.tw th')!.style.textAlign).toBe('right');
  });
  it('有序列表从几开始要保留', () => expect(show('<ol start="3"><li>x</li></ol>').querySelector('ol')!.start).toBe(3));
});
