/** 截图：看得见的那块、元素附近一块、整页。交出去的都是页面像素（CSS 像素）大小。 */
import type { NativeImage } from 'electron';
import { wait, type Tab } from './browser_tab';
import type { Job } from './browser';
import type { Size } from './types';

const SURFACE = 16000;                               // 显卡一张画布最多这么长（物理像素）
const SPREAD = 6;                                    // 每种颜色最大最小差不到这么多，算一片空白

/** 几乎一个颜色：页面还没画出来。拿去问模型只会照着空白编。一行小字也算有内容，所以逐个像素看。 */
function blank(image: NativeImage) {
  const { width, height } = image.getSize();
  if (width < 2 || height < 2) return true;
  const all = image.toBitmap(), lo = [255, 255, 255] as number[], hi = [0, 0, 0] as number[];
  for (let i = 0; i < all.length; i += 4) {
    for (let k = 0; k < 3; k += 1) {
      const v = all[i + k]!;
      if (v < lo[k]!) lo[k] = v;
      if (v > hi[k]!) hi[k] = v;
      if (hi[k]! - lo[k]! > SPREAD) return false;
    }
  }
  return true;
}

const png = (image: NativeImage) => image.toPNG().toString('base64');

/** crop：只要这一块（页面像素），小块放大一些，小字才看得清。回的 cssX / cssY / cssPerPx 是图上像素换回页面坐标用的。 */
export interface Grab { max_width?: number; crop?: { x: number; y: number; w: number; h: number } | null }
export async function grab(tab: Tab, { max_width: most = 1280, crop }: Grab) {
  await tab.painted();
  let image = await tab.web.capturePage();
  if (image.isEmpty()) return { ok: false, error: '截图失败（拿到空图）' };
  const { width } = image.getSize(), view = tab.view.getBounds(), zoom = await tab.scale(), scale = zoom * width / view.width;
  let x = 0, y = 0, wide = view.width / zoom;
  if (crop) {
    const at = { x: Math.max(0, Math.trunc(crop.x * scale)), y: Math.max(0, Math.trunc(crop.y * scale)) }, size = image.getSize();
    const rect = { ...at, width: Math.min(size.width, Math.trunc(crop.x * scale) + Math.trunc(crop.w * scale)) - at.x, height: Math.min(size.height, Math.trunc(crop.y * scale) + Math.trunc(crop.h * scale)) - at.y };
    if (rect.width < 8 || rect.height < 8) return { ok: false, error: '要截的那块不在可见区域里' };
    [x, y, wide] = [rect.x / scale, rect.y / scale, rect.width / scale];
    image = image.crop(rect);
    if (rect.width < 640) image = image.resize({ width: Math.min(rect.width * 3, 960), quality: 'best' });
  }
  if (blank(image)) {
    return { ok: false, error: '截到的是一张几乎纯色的空白图，没交给识别模型（页面这块可能还没画出来）。等一下再截，或改用 browser_read_text / browser_snapshot 看内容' };
  }
  if (image.getSize().width > most) image = image.resize({ width: most, quality: 'best' });
  const size = image.getSize();
  return { ok: true, png: png(image), ...size, cssX: x, cssY: y, cssPerPx: wide / size.width, url: tab.url() };
}

/** 整页：先把横着滚的框展开，视口临时拉到整页那么大，截完原样收回。露着的时候画面会闪一下，不到一秒。
    js 是展开、收回、量高度那几段脚本；max 整页最多截多大，piece 切成的每段多大，settle 视口拉大以后等页面排好、懒加载的图片到。
    都由后台给。 */
export interface GrabFull { js: { unfold: string; height: string; refold: string }; max: Size; piece: Size; settle: number }
interface Found { unfolded: number; fullWidth: number; cappedWidth: boolean; left: number; top: number; fullHeight?: number }
export async function grabFull(tab: Tab, { js, max: FULL, piece: PIECE, settle: SETTLE_MS }: GrabFull, job: Job) {
  await tab.painted();
  const run = async (code: string) => (await tab.ask(tab.frame(), 'js', { code })).value;
  const view = tab.view.getBounds(), zoom = await tab.scale(), dpr = await run('devicePixelRatio') / tab.web.getZoomFactor();
  let shot: NativeImage, info: Found | undefined;
  try {
    const [boxes, wide, , left, top, inner] = JSON.parse(await run(js.unfold));
    info = { unfolded: boxes, fullWidth: Math.trunc(wide), cappedWidth: wide > FULL.width, left, top };
    // 宽度只往大里拉；拉宽以后会变高变矮，按新宽度再量一次
    // 手机版不拉宽：没为手机写的网页本来就整页缩在一屏宽里，视口一变宽它又不缩了
    const width = wide > inner + 1 && !tab.phone ? Math.round(view.width + (Math.min(wide, FULL.width) - inner) * zoom) : view.width;
    const size = async (high: number) => {
      const height = Math.max(view.height, Math.round(Math.min(high, FULL.height) * zoom));
      await tab.screen({ width, height, deviceScaleFactor: Math.min(dpr, SURFACE / height) });
      return height;
    };
    let height = await size(Number(await run(js.height)));
    await wait(SETTLE_MS);
    info.fullHeight = Number(await run(js.height));
    if (Math.abs(Math.max(view.height, Math.min(info.fullHeight, FULL.height) * zoom) - height) > 2) { height = await size(info.fullHeight); await wait(SETTLE_MS); }
    if (job.over) return null;
    shot = await tab.web.capturePage();         // 视口有多大就截多大。调试协议的截图藏着的时候会一直等不到
    const css = Math.round(width / zoom);
    if (shot.getSize().width > css) shot = shot.resize({ width: css, quality: 'best' });
  } finally {
    await tab.screen().catch(() => {});
    await run(js.refold).catch(() => {});
    // 视口拉到整页高的时候滚动位置被压成 0：滚回原来那一屏才算完，下一个动作看到的要是它
    for (let n = 0; info && n < 20; n += 1) {
      const [x, y] = JSON.parse(await run(`scrollTo(${info.left}, ${info.top}); JSON.stringify([scrollX, scrollY])`).catch(() => null) ?? '[0,0]');
      if (Math.abs(x - info.left) <= 1 && Math.abs(y - info.top) <= 1) break;
      await wait(50);
    }
  }
  if (shot.isEmpty()) return { ok: false, error: '截图失败（拿到空图）' };
  if (blank(shot)) return { ok: false, error: '截到的是一张几乎纯色的空白图（页面可能还没画出来），等一下再截，或改用 browser_read_text / browser_snapshot' };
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
