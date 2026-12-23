/** 每一轮左边那条竖线：从第一个节点画到这一轮内容的底。位置要量真实排版，写进 CSS 变量，线由 CSS 画。

    一批里先全部量完再写，免得来回强制排版。轮次高度变了（展开、换行、图片加载）由 ResizeObserver 补画。 */
const dirty = new Set<Element>();
const observer = new ResizeObserver(entries => { entries.forEach(e => dirty.add(e.target)); paintLines(); });

export function watchRound(el: Element) {
  observer.observe(el);
  return () => { observer.unobserve(el); dirty.delete(el); };
}
export const markRound = (el: Element) => { dirty.add(el); };

const visible = (e: Element) => (e as HTMLElement).offsetParent !== null;

export function paintLines() {
  const jobs = [...dirty].filter(r => r.isConnected).map(r => {
    const marks = [...r.querySelectorAll('.node')].filter(visible);
    let end = r.lastElementChild;
    if (end?.classList.contains('turn')) {
      end = [...end.children].filter(b => b instanceof HTMLElement && b.dataset.kind && b.dataset.kind !== 'actions' && visible(b)).at(-1) ?? end;
    }
    if (!end || end.classList.contains('user') || !marks.length) return { r, line: false, cap: false, top: 0, bottom: 0 };
    const box = r.getBoundingClientRect(), bottom = end.getBoundingClientRect().bottom - 4;
    const mid = (n: Element) => { const b = n.getBoundingClientRect(); return b.top + b.height / 2; };
    return { r, line: true, cap: bottom - mid(marks.at(-1)!) >= 24, top: mid(marks[0]!) - box.top, bottom: box.bottom - bottom };
  });
  dirty.clear();
  for (const j of jobs) {
    j.r.classList.toggle('line', j.line);
    j.r.classList.toggle('cap', j.cap);
    (j.r as HTMLElement).style.setProperty('--top', `${j.top}px`);
    (j.r as HTMLElement).style.setProperty('--bottom', `${j.bottom}px`);
  }
}
