/** 几个到处要用的小件：图标、按钮、展开收起。 */
import { Component, createContext, useContext, useLayoutEffect, type MouseEvent, type ReactNode, type RefObject } from 'react';
import type { Setup } from '../protocol.gen';

export const Config = createContext<Setup>({ css: {}, icons: {}, hint: '', hintAfter: 30, clockAfter: 2 });

export function Icon({ name, cls = '' }: { name: string; cls?: string }) {
  const { icons } = useContext(Config);
  // 唯一一处直接塞 HTML 的地方：图标是 Python 那边写死的 SVG 常量，不含模型或用户的内容
  return <span className={`ic ${cls}`} dangerouslySetInnerHTML={{ __html: icons[name] ?? '' }} />;
}

interface ButtonProps { cls: string; tip?: string; disabled?: boolean; onClick: () => void; children?: ReactNode }

export function Button({ cls, tip, disabled, onClick, children }: ButtonProps) {
  const click = (e: MouseEvent) => { e.stopPropagation(); onClick(); };       // 按钮常在可点的行里：别顺带展开那一行
  return <button type="button" className={cls} title={tip} aria-label={tip} disabled={disabled} onClick={click}>{children}</button>;
}

export function IconButton(p: Omit<ButtonProps, 'cls'>) {
  return <Button cls="ib" {...p} />;
}

/** 里面画不出来就换成一句话，不连累外面：React 里一处抛错、没人接，整页都会被清空。
    watch 变了（内容更新了）就再试一次。failed：没画出来时另外要做的。 */
export class Contain extends Component<{ what: string; watch: unknown; failed?: () => void; children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  override componentDidCatch(e: Error) { console.error(`${this.props.what}没画出来: ${e.stack ?? e}`); this.props.failed?.(); }
  override componentDidUpdate(prev: { watch: unknown }) {
    if (this.state.failed && prev.watch !== this.props.watch) this.setState({ failed: false });
  }
  override render() {
    return this.state.failed ? <div className="notice">{this.props.what}没能显示出来（内容还在，详情见日志）。</div> : this.props.children;
  }
}

/** 收着的地方登记一下「怎么打开」：搜索命中在里面时，从命中处往外一层层打开（search.reveal）。 */
export const disclosures = new WeakMap<Element, (target: Element) => void>();

export function useDisclosure(ref: RefObject<Element | null>, open: (target: Element) => void) {
  useLayoutEffect(() => { if (ref.current) disclosures.set(ref.current, open); });
}
