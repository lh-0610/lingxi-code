/** 和 Python 的通道，不开本机端口：electron/preload.js 露出来的 lxShell。来回的消息见 protocol.gen.ts。 */
import type {
  CardEvent, CardOp, ComposerEvent, ComposerOp, HeaderEvent, HeaderOp, HostEvent, OuterEvent, OuterOp, PageOp, PanelEvent, PanelOp, ShellOp,
  SideEvent, SideOp,
} from '../protocol.gen';

export type Op = PageOp | ShellOp | SideOp | HeaderOp | PanelOp | ComposerOp | CardOp | OuterOp;

interface Wire {
  post(raw: string): void;
  listen(on: (raw: string) => void): void;
}
let wire: Wire | null = null;

export function send(event: HostEvent | SideEvent | HeaderEvent | PanelEvent | ComposerEvent | CardEvent | OuterEvent) {
  wire?.post(JSON.stringify(event));
}

export function connect(onOps: (batch: Op[]) => void) {
  wire = (window as unknown as { lxShell: Wire }).lxShell;
  wire.listen(raw => onOps(JSON.parse(raw) as Op[]));
  send({ t: 'ready' });
}
