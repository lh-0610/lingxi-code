"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.grab = grab;
exports.grabFull = grabFull;
const browser_tab_1 = require("./browser_tab");
const SURFACE = 16000;
const SPREAD = 6;
function blank(image) {
    const { width, height } = image.getSize();
    if (width < 2 || height < 2)
        return true;
    const all = image.toBitmap(), lo = [255, 255, 255], hi = [0, 0, 0];
    for (let i = 0; i < all.length; i += 4) {
        for (let k = 0; k < 3; k += 1) {
            const v = all[i + k];
            if (v < lo[k])
                lo[k] = v;
            if (v > hi[k])
                hi[k] = v;
            if (hi[k] - lo[k] > SPREAD)
                return false;
        }
    }
    return true;
}
const png = (image) => image.toPNG().toString('base64');
async function grab(tab, { max_width: most = 1280, crop }) {
    await tab.painted();
    let image = await tab.web.capturePage();
    if (image.isEmpty())
        return { ok: false, error: '截图失败（拿到空图）' };
    const { width } = image.getSize(), view = tab.view.getBounds(), zoom = await tab.scale(), scale = zoom * width / view.width;
    let x = 0, y = 0, wide = view.width / zoom;
    if (crop) {
        const at = { x: Math.max(0, Math.trunc(crop.x * scale)), y: Math.max(0, Math.trunc(crop.y * scale)) }, size = image.getSize();
        const rect = { ...at, width: Math.min(size.width, Math.trunc(crop.x * scale) + Math.trunc(crop.w * scale)) - at.x, height: Math.min(size.height, Math.trunc(crop.y * scale) + Math.trunc(crop.h * scale)) - at.y };
        if (rect.width < 8 || rect.height < 8)
            return { ok: false, error: '要截的那块不在可见区域里' };
        [x, y, wide] = [rect.x / scale, rect.y / scale, rect.width / scale];
        image = image.crop(rect);
        if (rect.width < 640)
            image = image.resize({ width: Math.min(rect.width * 3, 960), quality: 'best' });
    }
    if (blank(image)) {
        return { ok: false, error: '截到的是一张几乎纯色的空白图，没交给识别模型（页面这块可能还没画出来）。等一下再截，或改用 browser_read_text / browser_snapshot 看内容' };
    }
    if (image.getSize().width > most)
        image = image.resize({ width: most, quality: 'best' });
    const size = image.getSize();
    return { ok: true, png: png(image), ...size, cssX: x, cssY: y, cssPerPx: wide / size.width, url: tab.url() };
}
async function grabFull(tab, { js, max: FULL, piece: PIECE, settle: SETTLE_MS }, job) {
    await tab.painted();
    const run = async (code) => (await tab.ask(tab.frame(), 'js', { code })).value;
    const view = tab.view.getBounds(), zoom = await tab.scale(), dpr = await run('devicePixelRatio') / tab.web.getZoomFactor();
    let shot, info;
    try {
        const [boxes, wide, , left, top, inner] = JSON.parse(await run(js.unfold));
        info = { unfolded: boxes, fullWidth: Math.trunc(wide), cappedWidth: wide > FULL.width, left, top };
        const width = wide > inner + 1 && !tab.phone ? Math.round(view.width + (Math.min(wide, FULL.width) - inner) * zoom) : view.width;
        const size = async (high) => {
            const height = Math.max(view.height, Math.round(Math.min(high, FULL.height) * zoom));
            await tab.screen({ width, height, deviceScaleFactor: Math.min(dpr, SURFACE / height) });
            return height;
        };
        let height = await size(Number(await run(js.height)));
        await (0, browser_tab_1.wait)(SETTLE_MS);
        info.fullHeight = Number(await run(js.height));
        if (Math.abs(Math.max(view.height, Math.min(info.fullHeight, FULL.height) * zoom) - height) > 2) {
            height = await size(info.fullHeight);
            await (0, browser_tab_1.wait)(SETTLE_MS);
        }
        if (job.over)
            return null;
        shot = await tab.web.capturePage();
        const css = Math.round(width / zoom);
        if (shot.getSize().width > css)
            shot = shot.resize({ width: css, quality: 'best' });
    }
    finally {
        await tab.screen().catch(() => { });
        await run(js.refold).catch(() => { });
        for (let n = 0; info && n < 20; n += 1) {
            const [x, y] = JSON.parse(await run(`scrollTo(${info.left}, ${info.top}); JSON.stringify([scrollX, scrollY])`).catch(() => null) ?? '[0,0]');
            if (Math.abs(x - info.left) <= 1 && Math.abs(y - info.top) <= 1)
                break;
            await (0, browser_tab_1.wait)(50);
        }
    }
    if (shot.isEmpty())
        return { ok: false, error: '截图失败（拿到空图）' };
    if (blank(shot))
        return { ok: false, error: '截到的是一张几乎纯色的空白图（页面可能还没画出来），等一下再截，或改用 browser_read_text / browser_snapshot' };
    const { width, height } = shot.getSize(), segments = [];
    for (let y = 0; y < height; y += PIECE.height) {
        for (let x = 0; x < width; x += PIECE.width) {
            const rect = { x, y, width: Math.min(PIECE.width, width - x), height: Math.min(PIECE.height, height - y) };
            segments.push({ png: png(shot.crop(rect)), ...rect });
        }
    }
    return {
        ok: true, segments, width, height, columns: Math.ceil(width / PIECE.width), capped: info.fullHeight > FULL.height, url: tab.url(),
        unfolded: info.unfolded, fullWidth: info.fullWidth, cappedWidth: info.cappedWidth, fullHeight: info.fullHeight,
    };
}
