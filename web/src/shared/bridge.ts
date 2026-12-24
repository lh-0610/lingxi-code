/** 和 Python 的通道，不开本机端口。界面画在 Qt 窗口里时是 Qt 自带的 QWebChannel（qwebchannel.js 由 Python 拼在本脚本前面），
    画在外壳里时是 electron/preload.js 露出来的 lxShell。只有「怎么连」不一样，来回的消息是同一份（protocol.gen.ts）。 */
import type {
  CardEvent, CardOp, ComposerEvent, ComposerOp, HeaderEvent, HeaderOp, HostEvent, OuterEvent, OuterOp, PageOp, PanelEvent, PanelOp, ShellEvent, ShellOp,
  SideEvent, SideOp,
} from '../protocol.gen';

export type Op = PageOp | ShellOp | SideOp | HeaderOp | PanelOp | ComposerOp | CardOp | OuterOp;

interface Wire {
  post(raw: string): void;
  listen(on: (raw: string) => void): void;
}
interface Channel {
  post(raw: string): void;
  ops: { connect(on: (raw: string) => void): void };
}
declare const qt: { webChannelTransport: unknown };
declare const QWebChannel: new (transport: unknown, ready: (ch: { objects: { lx: Channel } }) => void) => unknown;

let wire: Wire | null = null;
/** 画在外壳里，不是 Qt 窗口里。 */
export const inShell = 'lxShell' in window;

function open(then: (wire: Wire) => void) {
  const shell = (window as { lxShell?: Wire }).lxShell;
  if (shell) then(shell);
  else new QWebChannel(qt.webChannelTransport, ({ objects: { lx } }) => then({ post: raw => lx.post(raw), listen: on => lx.ops.connect(on) }));
}

export function send(event: HostEvent | ShellEvent | SideEvent | HeaderEvent | PanelEvent | ComposerEvent | CardEvent | OuterEvent) {
  wire?.post(JSON.stringify(event));
}

export function connect(onOps: (batch: Op[]) => void) {
  open(opened => {
    wire = opened;
    wire.listen(raw => onOps(JSON.parse(raw) as Op[]));
    send({ t: 'ready' });
  });
}
