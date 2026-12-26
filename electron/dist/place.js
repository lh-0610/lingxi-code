"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.same = void 0;
exports.fit = fit;
exports.load = load;
exports.save = save;
exports.loadLook = loadLook;
exports.saveLook = saveLook;
const node_fs_1 = require("node:fs");
const GRIP = { width: 120, height: 24 };
function fit(saved, areas, min) {
    const { x, y, width, height } = (saved ?? {});
    if (![x, y, width, height].every(Number.isFinite) || !areas.length)
        return null;
    const seen = (a) => ({
        a, wide: Math.min(x + width, a.x + a.width) - Math.max(x, a.x), high: Math.min(y + GRIP.height, a.y + a.height) - Math.max(y, a.y),
    });
    const best = areas.map(seen).filter(s => s.wide >= Math.min(GRIP.width, width) && s.high >= GRIP.height).sort((p, q) => q.wide - p.wide)[0];
    const room = best?.a ?? areas[0];
    const size = { width: Math.round(Math.max(min.width, Math.min(width, room.width))), height: Math.round(Math.max(min.height, Math.min(height, room.height))) };
    return best ? { x: Math.round(x), y: Math.round(y), ...size } : size;
}
const same = (a, b) => !!b && ['x', 'y', 'width', 'height'].every(k => a[k] === b[k]);
exports.same = same;
function load(file) {
    try {
        return JSON.parse((0, node_fs_1.readFileSync)(file, 'utf8'));
    }
    catch {
        return null;
    }
}
function save(file, place) {
    try {
        (0, node_fs_1.writeFileSync)(file, JSON.stringify(place));
    }
    catch (e) {
        console.error('窗口位置没存下：', e);
    }
}
function loadLook(file) {
    try {
        const { back, ink } = JSON.parse((0, node_fs_1.readFileSync)(file, 'utf8'));
        if ([back, ink].every(c => typeof c === 'string' && /^#[0-9a-f]{6}$/i.test(c)))
            return { back, ink };
    }
    catch { }
    return { back: '#ffffff', ink: '#222838' };
}
function saveLook(file, look) {
    try {
        (0, node_fs_1.writeFileSync)(file, JSON.stringify(look));
    }
    catch (e) {
        console.error('颜色没存下：', e);
    }
}
