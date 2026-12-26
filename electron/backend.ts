/** 后台（Python）子进程：起、收、发、断。一行一条 JSON，走标准输入输出，不开端口。 */
import { spawn, type ChildProcessByStdio } from 'node:child_process';
import { closeSync, mkdirSync, openSync } from 'node:fs';
import { join } from 'node:path';
import type { Readable, Writable } from 'node:stream';

interface Launch { command: string[]; home: string; logs: string; env: NodeJS.ProcessEnv; args: string[] }
interface Heard { line: (line: Buffer) => void; gone: (why: string) => void }

export class Backend {
  on: Heard;
  gone: boolean;
  up: boolean;
  parts: Buffer[];
  child: ChildProcessByStdio<Writable, Readable, null>;
  exited?: boolean;
  leaving?: Promise<void>;

  /** on.line(一行 Buffer)、on.gone(为什么)：没了只叫一次，之后什么都不再传。 */
  constructor({ command: [exe, ...first], home, logs, env, args }: Launch, on: Heard) {
    this.on = on;
    this.gone = false;
    this.up = false;                    // 说过话了：之前它还在加载，手里没有任何任务
    this.parts = [];
    mkdirSync(logs, { recursive: true });
    const log = openSync(join(logs, 'shell-backend.log'), 'a');
    // detached：不进 Node 给子进程建的那个作业。进了的话外壳一被杀，系统马上把后台也杀掉，来不及收尾；不进，后台会读到
    // 管道断开，自己按没同意处理、存好会话、收掉子进程再退（src/shell_main.py）。它要是自己先没了，由 win_job 善后
    this.child = spawn(exe!, [...first, ...args], { cwd: home, env, detached: true, windowsHide: true, stdio: ['pipe', 'pipe', log] }) as ChildProcessByStdio<Writable, Readable, null>;
    closeSync(log);
    this.child.on('error', e => this.lost(`起不来：${e.message}`));
    this.child.on('exit', (code, signal) => { this.exited = true; this.lost(`退出了（${signal ?? code}）`); });
    this.child.stdout.on('data', (chunk: Buffer) => this.read(chunk));
    this.child.stdout.on('end', () => this.lost('不再说话了'));
    this.child.stdin.on('error', () => this.lost('收不到我们说的话了'));
  }

  read(chunk: Buffer) {
    let from = 0;
    for (let at: number; !this.gone && (at = chunk.indexOf(10, from)) >= 0; from = at + 1) {
      this.parts.push(chunk.subarray(from, at));
      const line = this.parts.length > 1 ? Buffer.concat(this.parts) : this.parts[0]!;
      this.parts = [];
      if (line.length) this.on.line(line);
    }
    if (from < chunk.length) this.parts.push(chunk.subarray(from));
  }

  tell(words: object) {
    if (!this.gone) this.child.stdin.write(`${JSON.stringify(words)}\n`);
  }

  lost(why: string) {
    if (this.gone) return;
    this.gone = true;
    this.on.gone(why);
    this.end();
  }

  /** 请它退：合上管道，它自己收拾；到时候还没退就直接结束（它起的东西由它自己的作业带走）。 */
  end(patience = 12000): Promise<void> {
    this.gone = true;
    this.child.stdin.destroy();
    if (this.exited || !this.child.pid) return Promise.resolve();
    this.leaving ??= new Promise(done => {
      const late = setTimeout(() => this.child.kill(), patience);
      this.child.once('exit', () => { clearTimeout(late); done(); });
    });
    return this.leaving;
  }
}
