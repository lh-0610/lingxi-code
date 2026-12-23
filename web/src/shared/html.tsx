/** 不可信 HTML（模型写的回复，Python 转成的）→ React 元素。

    先解析成惰性文档（不加载图片、不跑脚本），再按标签 / 属性白名单一个个重建。整个工程里不许用
    dangerouslySetInnerHTML 显示模型或工具的内容，唯一的例外是 ui.tsx 的 Icon（程序自带的 SVG 常量），
    html.test.tsx 守着。 */
import { createElement, memo, useMemo, type ReactNode } from 'react';
import { send } from './bridge';
import { Icon, IconButton } from './ui';

const TAGS = new Set(('P BR STRONG B EM I DEL S U CODE PRE SPAN DIV A UL OL LI TABLE THEAD TBODY TR TH TD ' +
  'BLOCKQUOTE H1 H2 H3 H4 H5 H6 HR SUP SUB KBD SMALL').split(' '));
const DROP = new Set(['SCRIPT', 'STYLE', 'TEMPLATE', 'IFRAME', 'OBJECT', 'SVG', 'MATH', 'TITLE']);
const TABLE_PARTS = new Set(['TABLE', 'THEAD', 'TBODY', 'TR']);     // 里面的空白文字是排版缩进，不画
const CLASS = /^(tok-[a-z]+|web|local|file)$/;
const HREF = /^(https?:|mailto:|lingxi-file:)/i;

function props(n: HTMLElement): Record<string, unknown> {
  const p: Record<string, unknown> = {};
  const cls = [...n.classList].filter(c => CLASS.test(c)).join(' ');
  if (cls) p.className = cls;
  if (n.tagName === 'A') {
    const href = n.getAttribute('href') ?? '';
    if (HREF.test(href)) p.href = href;
    if (n.title) p.title = n.title;
  } else if (n.tagName === 'OL' && /^\d+$/.test(n.getAttribute('start') ?? '')) {
    p.start = Number(n.getAttribute('start'));
  } else if (/^T[HD]$/.test(n.tagName) && /^(left|right|center)$/.test(n.style.textAlign)) {
    p.style = { textAlign: n.style.textAlign };
  }
  return p;
}

function build(parent: Node, out: ReactNode[] = [], prefix = ''): ReactNode[] {
  parent.childNodes.forEach((n, i) => {
    const key = prefix + i;
    if (n.nodeType === Node.TEXT_NODE) {
      const text = (n as Text).data;
      if (!TABLE_PARTS.has((parent as Element).tagName) || text.trim()) out.push(text);
      return;
    }
    if (!(n instanceof HTMLElement)) return;               // 注释、SVG、MathML
    if (DROP.has(n.tagName)) return;
    if (!TAGS.has(n.tagName)) { build(n, out, key + '.'); return; }      // 不认识的标签：去掉外壳，留里面的
    const kids = build(n);
    if (n.tagName === 'PRE') {
      out.push(<CodeBlock key={key} lang={n.dataset.lang ?? ''} code={(n.textContent ?? '').replace(/\n$/, '')}>{kids}</CodeBlock>);
    } else if (n.tagName === 'TABLE') {
      out.push(<div key={key} className="tw">{createElement('table', null, ...kids)}</div>);
    } else {
      out.push(createElement(n.tagName.toLowerCase(), { key, ...props(n) }, ...kids));
    }
  });
  return out;
}

export function toReact(html: string): ReactNode[] {
  return html ? build(new DOMParser().parseFromString(html, 'text/html').body) : [];
}

function CodeBlock({ lang, code, children }: { lang: string; code: string; children: ReactNode }) {
  return (
    <div className="code">
      <div className="code-head">
        <span>{lang}</span>
        <IconButton tip="复制代码" onClick={() => send({ t: 'copy', text: code, what: '代码' })}><Icon name="copy" /></IconButton>
      </div>
      <pre>{children}</pre>
    </div>
  );
}

export const Html = memo(function Html({ html }: { html: string }) {
  return <>{useMemo(() => toReact(html), [html])}</>;
});
