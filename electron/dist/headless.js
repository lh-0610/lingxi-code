"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const electron_1 = require("electron");
const node_child_process_1 = require("node:child_process");
const node_fs_1 = require("node:fs");
const node_path_1 = require("node:path");
const opts = JSON.parse(process.env.LX_HEADLESS);
delete process.env.LX_HEADLESS;
for (const out of [process.stdout, process.stderr])
    out.on('error', () => { });
process.on('uncaughtException', e => { console.error(e); sweep(); electron_1.app.exit(70); });
electron_1.app.setPath('userData', opts.data);
electron_1.app.setPath('temp', opts.data);
electron_1.app.enableSandbox();
electron_1.app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');
electron_1.app.commandLine.appendSwitch('mute-audio');
electron_1.app.on('window-all-closed', () => { });
const { Browser } = require('./browser');
const paper = require('./print');
const film = require('./frames');
const SIZE = { width: 1280, height: 800 };
const say = (words) => process.stdout.write(`${JSON.stringify(words)}\n`);
let site, left = false, bye = false, swept = false;
const HELPER = `const [dir] = process.argv.slice(-1), { rmSync } = require('fs'); let n = 0;
const go = () => { try { rmSync(dir, { recursive: true, force: true }); } catch { if (++n < 60) setTimeout(go, 200); } }; setTimeout(go, 300);`;
function sweep() {
    if (bye || swept)
        return;
    swept = true;
    (0, node_child_process_1.spawn)(process.execPath, ['-e', HELPER, opts.data], { env: { ...process.env, ELECTRON_RUN_AS_NODE: '1' }, cwd: (0, node_path_1.dirname)(process.execPath), detached: true, stdio: 'ignore', windowsHide: true }).unref();
}
async function leave() {
    if (left)
        return;
    left = true;
    setTimeout(() => electron_1.app.exit(0), 3000);
    sweep();
    paper.stopAll();
    film.stopAll();
    await site?.shut().catch(() => { });
    electron_1.app.exit(0);
}
electron_1.app.whenReady().then(() => {
    const x = Math.min(...electron_1.screen.getAllDisplays().map(d => d.bounds.x)) - 20000;
    const win = new electron_1.BaseWindow({ x, y: 0, ...SIZE, show: false, frame: false, skipTaskbar: true, focusable: false, type: 'toolbar', title: '灵犀 -p' });
    win.showInactive();
    const place = () => {
        const id = site.current;
        if (id !== null && site.place?.tab !== id) {
            const box = [0, 0, SIZE.width, SIZE.height];
            site.put({ tab: id, box, page: box });
        }
    };
    site = new Browser({ win, muted: true, quiet: true, apart: true, partition: 'browse', tell: words => { if (words.now)
            setImmediate(place); say({ site: words }); } });
    const hear = (words) => {
        if (words.site)
            site.hear(words.site);
        else if (words.print)
            paper.print(words.print).then(got => say({ printed: words.print.id, ...got }));
        else if (words.frames)
            film.frames(words.frames).then(got => say({ printed: words.frames.id, ...got }));
        else if (words.unprint) {
            paper.stop(words.unprint);
            film.stop(words.unprint);
        }
        else if (words.bye)
            bye = true;
    };
    const chunk = Buffer.alloc(1 << 16);
    let rest = Buffer.alloc(0);
    const listen = () => (0, node_fs_1.read)(0, chunk, 0, chunk.length, null, (error, n) => {
        if (error || !n)
            return void leave();
        rest = Buffer.concat([rest, chunk.subarray(0, n)]);
        for (let at; (at = rest.indexOf(10)) >= 0; rest = rest.subarray(at + 1))
            if (at)
                hear(JSON.parse(rest.toString('utf8', 0, at)));
        listen();
    });
    listen();
    say({ up: true });
});
