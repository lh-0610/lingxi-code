"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.Outside = void 0;
const electron_1 = require("electron");
const TIP = '灵犀（点击打开窗口，右键 → 退出）', WAITS = '灵犀在等你确认（点击打开窗口）';
class Outside {
    constructor({ icon, quiet, noTray, answers }, { click, quit, ask }) {
        Object.assign(this, { icon, quiet, noTray, answers });
        this.click = click;
        this.items = { open: { label: '打开对话', click }, ask: { label: '点 × 时重新问我', click: ask }, line: { type: 'separator' }, quit: { label: '退出', click: quit } };
        this.closes('ask');
        this.did = [];
        this.tray = null;
        this.then = null;
        this.flashing = this.waiting = false;
    }
    open() {
        if (this.tray && this.there())
            return true;
        if (this.tray) {
            this.tray.destroy();
            this.tray = null;
        }
        try {
            if (this.noTray)
                throw new Error('检查用：当作挂不上');
            if (this.quiet) {
                this.did.push(['tray']);
                this.tray = {};
                return true;
            }
            const tray = new electron_1.Tray(this.icon);
            tray.setToolTip(TIP);
            tray.setContextMenu(electron_1.Menu.buildFromTemplate(this.menu));
            tray.on('click', this.click);
            tray.on('balloon-click', () => this.clicked());
            this.tray = tray;
            if (!this.there()) {
                tray.destroy();
                this.tray = null;
                throw new Error('Windows 没有收下这个图标');
            }
        }
        catch (e) {
            console.error('托盘挂不上：', e);
        }
        return !!this.tray;
    }
    there() { return this.quiet || this.tray.getBounds().width > 0; }
    close() {
        if (this.tray && !this.quiet)
            this.tray.destroy();
        this.tray = this.then = null;
    }
    tip(text = TIP) {
        if (this.quiet)
            this.did.push(['tip', text]);
        else
            this.tray?.setToolTip(text);
    }
    closes(how) {
        const { open, ask, line, quit } = this.items;
        this.menu = how === 'ask' ? [open, line, quit] : [open, ask, line, quit];
        if (this.tray && !this.quiet)
            this.tray.setContextMenu(electron_1.Menu.buildFromTemplate(this.menu));
    }
    waits(on) {
        if (on === this.waiting)
            return;
        this.waiting = on;
        this.tip(on ? WAITS : TIP);
    }
    balloon(title, content, then) {
        if (!this.tray)
            return;
        this.then = then;
        if (this.quiet)
            this.did.push(['balloon', title, content]);
        else
            this.tray.displayBalloon({ title: String(title), content: String(content), icon: this.icon });
    }
    clicked() {
        const then = this.then;
        this.then = null;
        then?.();
    }
    flash(win, on) {
        if (on === this.flashing)
            return;
        this.flashing = on;
        if (this.quiet)
            this.did.push(['flash', on]);
        else
            win.flashFrame(on);
    }
    async ask({ title, text, yes, signal }) {
        const box = { type: 'warning', title: '灵犀', message: title, detail: text, buttons: ['取消', yes], defaultId: 0, cancelId: 0, noLink: true };
        if (!this.quiet)
            return (await electron_1.dialog.showMessageBox({ ...box, signal })).response === 1;
        this.did.push(['box', box]);
        return this.answers.length ? this.answers.shift() : new Promise(done => { this.answer = done; signal.addEventListener('abort', () => done(false)); });
    }
}
exports.Outside = Outside;
