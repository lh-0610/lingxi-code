"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.click = click;
exports.press = press;
exports.drag = drag;
exports.wheel = wheel;
const browser_tab_1 = require("./browser_tab");
const HOLD_DELAY_MS = 500, HOLD_EVERY_MS = 50;
const STEP_MS = 16;
const MODS = { Alt: 1, Control: 2, Meta: 4, Shift: 8 };
const BUTTONS = { left: 1, right: 2, middle: 4 };
const bits = (names) => (names ?? []).reduce((all, name) => all | (MODS[name] ?? 0), 0);
const mouse = (tab, type, x, y, more = {}) => tab.cdp('Input.dispatchMouseEvent', { type, x, y, button: 'none', ...more });
async function inside(tab, x, y) {
    const { width, height } = tab.view.getBounds(), zoom = await tab.scale();
    return x >= 0 && y >= 0 && x * zoom < width && y * zoom < height;
}
async function click(tab, { x, y, button = 'left', double, modifiers, move_only: only }) {
    if (!await inside(tab, x, y))
        return { ok: false, error: '点击点不在可见区域里' };
    await tab.painted();
    const modifiers_ = bits(modifiers), held = BUTTONS[button] ?? 1;
    await mouse(tab, 'mouseMoved', x, y, { modifiers: modifiers_ });
    if (only)
        return { ok: true };
    if (button === 'right')
        tab.modelMenuAt = Date.now();
    if (tab.phone && held === 1 && !modifiers_) {
        await tab.byHand(async () => { for (const _ of double ? [1, 2] : [1])
            await swipe(tab, [[x, y]]); });
        return { ok: true };
    }
    await tab.byHand(async () => {
        for (const clickCount of double ? [1, 2] : [1]) {
            await mouse(tab, 'mousePressed', x, y, { button, buttons: held, clickCount, modifiers: modifiers_ });
            await mouse(tab, 'mouseReleased', x, y, { button, clickCount, modifiers: modifiers_ });
        }
    });
    return { ok: true };
}
async function swipe(tab, path, job) {
    const touch = (type, ...at) => tab.cdp('Input.dispatchTouchEvent', { type, touchPoints: at.map(([x, y]) => ({ x, y })) });
    await touch('touchStart', path[0]);
    try {
        for (const at of path.slice(1)) {
            await (0, browser_tab_1.wait)(STEP_MS);
            if (job?.over)
                break;
            await touch('touchMove', at);
        }
    }
    finally {
        await touch('touchEnd');
    }
}
function clip(name, mods) {
    const key = name.toLowerCase(), ctrl = mods.includes('Control'), shift = mods.includes('Shift');
    return ctrl && (key === 'c' || key === 'insert') ? 'copy' : (ctrl && key === 'x') || (shift && key === 'delete') ? 'cut' : (ctrl && key === 'v') || (shift && key === 'insert') ? 'paste' : null;
}
const inFocus = async (tab, code) => (await tab.ask(tab.web.focusedFrame ?? tab.frame(), 'js', { code }))?.value;
const picked = (tab) => inFocus(tab, `(a => a?.type === 'password' ? '' : a && typeof a.selectionStart === 'number' ? a.value.slice(a.selectionStart, a.selectionEnd) : String(getSelection()))(document.activeElement)`);
async function press(tab, { key, hold_ms: hold = 0 }, job) {
    await tab.painted();
    const { key: name, code, vk, text, mods } = key, board = tab.browser.apart ? clip(name, mods) : null;
    if (board && board !== 'paste')
        tab.browser.board = await picked(tab) || tab.browser.board;
    const send = (type, more) => tab.cdp('Input.dispatchKeyEvent', { type, key: name, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers: bits(mods), ...more });
    const down = (again) => send(text ? 'keyDown' : 'rawKeyDown', { ...(text ? { text } : {}), autoRepeat: again });
    await down(false);
    try {
        const until = Date.now() + hold, from = Date.now() + HOLD_DELAY_MS;
        while (!job.over && Date.now() < until) {
            await (0, browser_tab_1.wait)(Math.min(HOLD_EVERY_MS, until - Date.now()));
            if (!job.over && Date.now() >= from && Date.now() < until)
                await down(true);
        }
    }
    finally {
        await send('keyUp');
    }
    if (board === 'paste' && tab.browser.board)
        await tab.web.insertText(tab.browser.board);
    else if (board === 'cut')
        await inFocus(tab, "document.execCommand('delete')");
    return { ok: true };
}
async function drag(tab, { x1, y1, x2, y2, steps }, job) {
    if (!await inside(tab, x1, y1) || !await inside(tab, x2, y2))
        return { ok: false, error: '起点或终点不在可见区域里' };
    await tab.painted();
    const n = Math.max(2, Math.min(Number(steps) || 12, 60));
    if (tab.phone) {
        await tab.byHand(() => swipe(tab, Array.from({ length: n + 1 }, (_, i) => [x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n]), job));
        return { ok: true };
    }
    const held = { button: 'left', buttons: 1, clickCount: 1 };
    let data = null, entered = false;
    const caught = (_e, name, params) => { if (name === 'Input.dragIntercepted')
        data = params.data; };
    const over = (type, x, y) => tab.cdp('Input.dispatchDragEvent', { type, x, y, data });
    tab.web.debugger.on('message', caught);
    await tab.cdp('Input.setInterceptDrags', { enabled: true });
    let x = x1, y = y1;
    try {
        await mouse(tab, 'mouseMoved', x1, y1);
        await mouse(tab, 'mousePressed', x1, y1, held);
        for (let i = 1; i <= n && !job.over; i += 1) {
            await (0, browser_tab_1.wait)(STEP_MS);
            [x, y] = [x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n];
            if (data) {
                if (!entered)
                    await over('dragEnter', x, y);
                entered = true;
                await over('dragOver', x, y);
            }
            else
                await mouse(tab, 'mouseMoved', x, y, { button: 'left', buttons: 1 });
        }
        if (data && !job.over) {
            if (!entered) {
                await over('dragEnter', x, y);
                await over('dragOver', x, y);
            }
            await over('drop', x, y);
        }
        else if (data)
            await over('dragCancel', x, y);
    }
    finally {
        await mouse(tab, 'mouseReleased', x, y, { button: 'left', clickCount: 1 }).catch(() => { });
        tab.web.debugger.off('message', caught);
        await tab.cdp('Input.setInterceptDrags', { enabled: false }).catch(() => { });
    }
    return { ok: true };
}
async function wheel(tab, { x, y, dx = 0, dy = 0 }) {
    if (!await inside(tab, x, y))
        return { ok: false, error: '滚动落点不在可见区域里' };
    await tab.painted();
    const shrunk = tab.lastScale / tab.web.getZoomFactor();
    await mouse(tab, 'mouseWheel', x, y, { deltaX: (Number(dx) || 0) * shrunk, deltaY: (Number(dy) || 0) * shrunk });
    return { ok: true };
}
