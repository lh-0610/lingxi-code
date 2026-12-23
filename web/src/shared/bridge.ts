/** 和 Python 的通道（Qt 自带的 QWebChannel，不开本机端口）。qwebchannel.js 由 Python 拼在本脚本前面。 */
import type { ComposerEvent, ComposerOp, HostEvent, PageOp } from '../protocol.gen';

export type Op = PageOp | ComposerOp;

interface Channel {
  post(raw: string): void;
  ops: { connect(on: (raw: string) => void): void };
}
declare const qt: { webChannelTransport: unknown };
declare const QWebChannel: new (transport: unknown, ready: (ch: { objects: { lx: Channel } }) => void) => unknown;

let channel: Channel | null = null;

export function send(event: HostEvent | ComposerEvent) {
  channel?.post(JSON.stringify(event));
}

export function connect(onOps: (batch: Op[]) => void) {
  new QWebChannel(qt.webChannelTransport, ch => {
    channel = ch.objects.lx;
    channel.ops.connect(raw => onOps(JSON.parse(raw) as Op[]));
    send({ t: 'ready' });
  });
}
