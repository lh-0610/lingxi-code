"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.drive = void 0;
const electron_1 = require("electron");
const node_fs_1 = require("node:fs");
async function presented(web, { secs }) {
    const [x, y] = await web.executeJavaScript("(r => [r.left + r.width / 2, r.top + r.height / 2].map(Math.round))(document.querySelector('#scroll').getBoundingClientRect())");
    const events = [], bug = web.debugger;
    bug.attach();
    const over = new Promise(done => bug.on('message', (_e, method, params) => { if (method === 'Tracing.dataCollected')
        events.push(...params.value); if (method === 'Tracing.tracingComplete')
        done(); }));
    await bug.sendCommand('Tracing.start', { transferMode: 'ReportEvents', categories: 'cc,benchmark,viz,disabled-by-default-devtools.timeline.frame' });
    const until = Date.now() + secs * 1000;
    for (let n = 0; Date.now() < until; n++) {
        web.sendInputEvent({ type: 'mouseWheel', x, y, deltaX: 0, deltaY: n % 200 < 100 ? 120 : -120, canScroll: true });
        await new Promise(r => setTimeout(r, 16));
    }
    await bug.sendCommand('Tracing.end');
    await over;
    bug.detach();
    const all = events.filter(e => e.name === 'PipelineReporter' && e.ph === 'b'), count = {};
    for (const e of all) {
        const how = e.args.frame_reporter?.state ?? '?';
        count[how] = (count[how] ?? 0) + 1;
    }
    const shown = new Set(all.filter(e => /PRESENTED/.test(e.args.frame_reporter?.state)).map(e => e.args.frame_reporter.frame_sequence));
    const ts = all.map(e => e.ts).sort((a, b) => a - b), span = (ts.at(-1) - ts[0]) / 1e6;
    return { span: +span.toFixed(2), count, shown: shown.size, perSec: +(shown.size / span).toFixed(1) };
}
const drive = ({ win, site, marks, DO, picks, out, leave, wantOut, shows, front, opts, backend, page }) => {
    const web = win.webContents;
    const key = (code, extra = {}) => { for (const type of ['keyDown', 'char', 'keyUp'])
        if (type !== 'char' || code.length === 1)
            web.sendInputEvent({ type, keyCode: code, ...extra }); };
    const acts = {
        js: ({ code }) => web.executeJavaScript(code, true),
        key: ({ code, mods }) => key(code, { modifiers: mods ?? [] }),
        mouse: ({ events }) => { for (const e of events)
            web.sendInputEvent(e); },
        state: () => ({
            marks, page: page(), url: web.getURL(), pid: backend().child.pid, alive: !backend().exited, title: web.getTitle(),
            renderer: web.getOSProcessId(), bounds: win.getBounds(), content: win.getContentBounds(), visible: win.isVisible(), shows: shows(),
            did: out.did, tray: !!out.tray, handle: win.getNativeWindowHandle().readUInt32LE(),
            metrics: electron_1.app.getAppMetrics().map(m => ({ pid: m.pid, type: m.type, name: m.name, mb: Math.round(m.memory.privateBytes / 1024) })),
        }),
        ime: async ({ picking, word }) => {
            const bug = web.debugger;
            if (!bug.isAttached()) {
                bug.attach();
                await bug.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true });
            }
            if (picking !== undefined)
                await bug.sendCommand('Input.imeSetComposition', { text: picking, selectionStart: picking.length, selectionEnd: picking.length });
            if (word !== undefined)
                await bug.sendCommand('Input.insertText', { text: word });
        },
        size: ({ width, height }) => win.setContentSize(width, height),
        kill: ({ what }) => { if (what === 'renderer')
            web.forcefullyCrashRenderer();
        else
            backend().child.kill(); },
        cut: ({ what }) => (what === 'in' ? backend().child.stdin : backend().child.stdout).destroy(),
        focus: () => web.focus(),
        trace: args => presented(web, args),
        press: ({ name }) => DO[name](),
        picks: ({ next }) => { picks.push(...next); },
        close: () => leave(),
        x: () => win.close(),
        tray: ({ pick }) => (pick ? out.menu.find(item => item.label === pick) : out).click(),
        balloon: () => out.clicked(),
        answer: ({ yes }) => out.answer(yes),
        out: ({ how }) => wantOut(how),
        front: ({ on }) => front(on),
        stay: ({ on }) => { opts.stay = on; },
        shot: async ({ path }) => { (0, node_fs_1.writeFileSync)(path, (await web.capturePage()).toPNG()); },
        site: ({ code }) => new Function('site', 'win', `return (async () => { ${code} })()`)(site, win),
        module: ({ path, args }) => require(path)({ win, app: electron_1.app, session: electron_1.session, args: args ?? {} }),
    };
    const run = async ({ id, do: name, ...rest }) => {
        try {
            return { id, got: await acts[name](rest) ?? null };
        }
        catch (e) {
            return { id, error: String(e?.stack ?? e) };
        }
    };
    const obey = async (line) => { process.stdout.write(`${JSON.stringify(await run(JSON.parse(line)))}\n`); };
    const chunk = Buffer.alloc(1 << 16);
    let text = '';
    const listen = () => (0, node_fs_1.read)(0, chunk, 0, chunk.length, null, (error, n) => {
        if (error || !n)
            return;
        const lines = (text + chunk.toString('utf8', 0, n)).split('\n');
        text = lines.pop();
        lines.filter(Boolean).forEach(obey);
        listen();
    });
    listen();
    return run;
};
exports.drive = drive;
