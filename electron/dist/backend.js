"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.Backend = void 0;
const node_child_process_1 = require("node:child_process");
const node_fs_1 = require("node:fs");
const node_path_1 = require("node:path");
class Backend {
    constructor({ command: [exe, ...first], home, logs, env, args }, on) {
        this.on = on;
        this.gone = false;
        this.up = false;
        this.parts = [];
        (0, node_fs_1.mkdirSync)(logs, { recursive: true });
        const log = (0, node_fs_1.openSync)((0, node_path_1.join)(logs, 'shell-backend.log'), 'a');
        this.child = (0, node_child_process_1.spawn)(exe, [...first, ...args], { cwd: home, env, detached: true, windowsHide: true, stdio: ['pipe', 'pipe', log] });
        (0, node_fs_1.closeSync)(log);
        this.child.on('error', e => this.lost(`起不来：${e.message}`));
        this.child.on('exit', (code, signal) => { this.exited = true; this.lost(`退出了（${signal ?? code}）`); });
        this.child.stdout.on('data', (chunk) => this.read(chunk));
        this.child.stdout.on('end', () => this.lost('不再说话了'));
        this.child.stdin.on('error', () => this.lost('收不到我们说的话了'));
    }
    read(chunk) {
        let from = 0;
        for (let at; !this.gone && (at = chunk.indexOf(10, from)) >= 0; from = at + 1) {
            this.parts.push(chunk.subarray(from, at));
            const line = this.parts.length > 1 ? Buffer.concat(this.parts) : this.parts[0];
            this.parts = [];
            if (line.length)
                this.on.line(line);
        }
        if (from < chunk.length)
            this.parts.push(chunk.subarray(from));
    }
    tell(words) {
        if (!this.gone)
            this.child.stdin.write(`${JSON.stringify(words)}\n`);
    }
    lost(why) {
        if (this.gone)
            return;
        this.gone = true;
        this.on.gone(why);
        this.end();
    }
    end(patience = 12000) {
        this.gone = true;
        this.child.stdin.destroy();
        if (this.exited || !this.child.pid)
            return Promise.resolve();
        this.leaving ??= new Promise(done => {
            const late = setTimeout(() => this.child.kill(), patience);
            this.child.once('exit', () => { clearTimeout(late); done(); });
        });
        return this.leaving;
    }
}
exports.Backend = Backend;
