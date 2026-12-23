/** 侧栏：品牌、编码 / 知识库、知识库卡片、新对话、搜索、会话列表、底栏。
    只画、只报「点了哪个编号」：列什么、点了算不算数都由 Python 定。标题、项目名、摘要一律按纯文本画。 */
import { type MouseEvent, type ReactNode } from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import type { KbCard, Setup, SideList, SideOp } from '../protocol.gen';
import { send, type Op } from '../shared/bridge';
import { createStore } from '../shared/store';
import { Config, Contain, Icon } from '../shared/ui';
import { List, letGo } from './List';
import { SearchBox, setSearch } from './SearchBox';

type Args<K extends SideOp[0]> = Extract<SideOp, [op: K, ...unknown[]]> extends [op: K, ...infer A] ? A : never;

const store = createStore({
  config: { css: {}, icons: {}, hint: '', hintAfter: 0, clockAfter: 0 } as Setup,
  brand: '', kb: false, newChat: '新对话', card: null as KbCard | null, running: { n: 0, tip: '' },
  list: { groups: [], found: null, note: '', empty: '' } as SideList,
});

const does: { [K in SideOp[0]]: (...args: Args<K>) => void } = {
  brand: brand => store.set({ brand }),
  workspace: (kb, newChat) => store.set({ kb, newChat }),
  kbCard: card => store.set({ card }),
  sessions: list => store.set({ list }),
  searchBox: setSearch,
  running: (n, tip) => store.set({ running: { n, tip } }),
  sideMenuClosed: letGo,
};

export const isMine = (op: Op): op is SideOp => op[0] in does;
export const configure = (config: Setup) => store.set({ config });

export function apply(batch: SideOp[]) {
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

/** 点按钮不拿走输入框的焦点：点完会话接着就能打字，之后按空格也不会再点它一次。 */
export const keepFocus = (e: MouseEvent) => e.preventDefault();

function Btn({ cls, tip, label, pressed, disabled, run, children }: {
  cls: string; tip?: string; label?: string; pressed?: boolean; disabled?: boolean; run: () => void; children: ReactNode;
}) {
  return <button type="button" className={cls} title={tip || undefined} aria-label={label} aria-pressed={pressed} disabled={disabled}
    onMouseDown={keepFocus} onClick={run}>{children}</button>;
}

function Knowledge({ card: c }: { card: KbCard }) {
  return (
    <div className={`kb ${c.state}`}>
      <div className="kbhead">
        {c.icon && <Icon name={c.icon} />}
        <b title={c.name_tip || undefined}>{c.name}</b>
        <span>{c.word}</span>
      </div>
      <div className="kbtext" title={c.tip || undefined}>{c.text}</div>
      {c.busy && <div className="kbbusy" role="progressbar" aria-label="正在重建索引"><i /></div>}
      <div className="kbbtns">
        <Btn cls={c.pick_main ? 'main' : ''} tip="选择知识库目录（放 .md / .pdf 的文件夹）" disabled={c.locked} run={() => send({ t: 'kbPick' })}>选择目录</Btn>
        {c.reindex && <Btn cls={c.reindex_main ? 'main' : ''} disabled={c.locked} run={() => send({ t: 'kbReindex' })}
          tip={'扫描目录下所有 .md / .pdf，切块 + embedding 建索引\n顶层子目录名即分域，检索时各域按配额取名额，互不挤占'}>{c.reindex}</Btn>}
      </div>
    </div>
  );
}

function Side() {
  const s = store.use();
  return (
    <Config value={s.config}>
      <div className="brand">{s.brand ? <img src={s.brand} alt="" /> : <span className="nologo" />}<b>灵犀</b></div>
      <div className="seg" role="group" aria-label="工作区">
        <Btn cls="" pressed={!s.kb} tip="编码模式：正常的 AI 编码助手" run={() => send({ t: 'pickWorkspace', kb: false })}><Icon name="code_lucide.svg" />编码</Btn>
        <Btn cls="" pressed={s.kb} tip="知识库模式：对本地资料库做 RAG 检索问答" run={() => send({ t: 'pickWorkspace', kb: true })}><Icon name="book-open.svg" />知识库</Btn>
      </div>
      {s.kb && s.card && <Contain what="知识库卡片" watch={s.card}><Knowledge card={s.card} /></Contain>}
      <Btn cls="newchat" run={() => send({ t: 'newChat' })}><Icon name="square-pen.svg" />{s.newChat}</Btn>
      <SearchBox />
      <div className="slist"><Contain what="会话列表" watch={s.list}><List list={s.list} /></Contain></div>
      <div className="sfoot">
        <Btn cls="gear" tip="设置" label="设置" run={() => send({ t: 'openSettings' })}><Icon name="settings_lucide.svg" /></Btn>
        <Btn cls="tasks" tip={s.running.tip} run={() => send({ t: 'openBackground' })}><Icon name="terminal.svg" />后台任务{s.running.n > 0 && <em>{s.running.n}</em>}</Btn>
      </div>
    </Config>
  );
}

export function mount(at: HTMLElement) {
  const root = createRoot(at, { onUncaughtError: e => console.error(`侧栏出错: ${(e as Error)?.stack ?? e}`) });
  flushSync(() => root.render(<Contain what="侧栏" watch={0}><Side /></Contain>));
}
