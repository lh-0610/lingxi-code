/** 右侧面板：文件面板的外壳（标签条、提示条、路径、左边缘的拖动条）。标签里的内容大多是 Qt 控件，浮在留出来的那块上。
    只画、只报「点了哪个编号」；摆在哪、多宽由 shell/layout 按 Python 说的放。标题、路径、网址一律按纯文本画。 */
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import type { FileShell, PanelOp, Setup } from '../protocol.gen';
import type { Op } from '../shared/bridge';
import { createStore } from '../shared/store';
import { Config, Contain } from '../shared/ui';
import { Shell } from './Shell';

type Args<K extends PanelOp[0]> = Extract<PanelOp, [op: K, ...unknown[]]> extends [op: K, ...infer A] ? A : never;

const store = createStore({ config: { css: {}, icons: {}, hint: '', hintAfter: 0, clockAfter: 0 } as Setup, shell: null as FileShell | null });

const does: { [K in PanelOp[0]]: (...args: Args<K>) => void } = {
  fileShell: shell => store.set({ shell }),
};

export const isMine = (op: Op): op is PanelOp => op[0] in does;
export const configure = (config: Setup) => store.set({ config });

export function apply(batch: PanelOp[]) {
  if (!batch.length) return;
  flushSync(() => {
    for (const [name, ...args] of batch) {
      try {
        (does[name] as (...a: unknown[]) => void)(...args);
      } catch (e) {
        console.error(`${name}: ${(e as Error).stack ?? e}`);        // 一条坏了不连累后面的
      }
    }
  });
}

function Files() {
  const { config, shell } = store.use();
  return <Config value={config}>{shell && <Contain what="文件面板" watch={shell}><Shell view={shell} /></Contain>}</Config>;
}

export function mount(file: HTMLElement) {
  const root = createRoot(file, { onUncaughtError: e => console.error(`文件面板出错: ${(e as Error)?.stack ?? e}`) });
  flushSync(() => root.render(<Contain what="文件面板" watch={0}><Files /></Contain>));
}
