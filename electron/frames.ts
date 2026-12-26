/** 把一段视频按时间抽成一张拼图（src/video_frames.py）：每格一帧，左上角写着几分几秒。用浏览器自己的解码器，不用另装什么。
    页面是这里写死的一小段，视频是别人给的，当不可信的看：单独一个不落盘的会话，只许读本地文件，不许跳走，不出声，窗口从来不露出来。 */
import { BrowserWindow, session, type Session } from 'electron';
import { writeFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';
import type { FramesRequest } from './types';

interface Wanted { src: string; from: number; to: number; count: number; wide: number }
interface Drawn { error?: string; jpeg?: string; times?: number[]; duration?: number; width?: number; height?: number }
const jobs = new Map<number, { stop: (why: string) => void }>();          // 编号 → 在抽的那个
let room: Session | undefined;

function own() {
  if (room) return room;
  room = session.fromPartition('lx-frames');
  room.webRequest.onBeforeRequest(({ url }, answer) => answer({ cancel: !/^(file|data|blob):/i.test(url) }));
  room.setPermissionRequestHandler((_contents, _what, answer) => answer(false));
  room.setPermissionCheckHandler(() => false);
  room.setDevicePermissionHandler(() => false);
  room.on('will-download', event => event.preventDefault());
  return room;
}

/** 在页面里跑的。返回 { jpeg, times, duration, width, height } 或 { error }。 */
async function draw({ src, from, to, count, wide }: Wanted): Promise<Drawn> {
  const v = document.createElement('video');
  const heard = (name: string, ms: number) => new Promise<void>((ok, fail) => {
    const late = setTimeout(() => fail(new Error('等不到画面')), ms);
    v.addEventListener(name, () => { clearTimeout(late); ok(); }, { once: true });
    v.addEventListener('error', () => { clearTimeout(late); fail(new Error('编码')); }, { once: true });
  });
  v.muted = true;
  v.preload = 'auto';
  v.src = src;
  try {
    await heard('loadeddata', 20000);
    if (!Number.isFinite(v.duration)) {            // 浏览器录的 webm 不写总长：跳到最后，它就知道了
      const known = new Promise<void>(ok => v.addEventListener('durationchange', () => Number.isFinite(v.duration) && ok()));
      v.currentTime = 1e9;
      await Promise.race([known, new Promise(ok => setTimeout(ok, 5000))]);
    }
    const all = Number.isFinite(v.duration) ? v.duration : v.currentTime;
    if (!v.videoWidth || !all) return { error: '里面没有画面' };
    const start = Math.min(Math.max(from, 0), all), end = Math.min(to > 0 ? to : all, all);
    if (start >= end) return { error: `这段视频一共 ${all.toFixed(1)} 秒，没有要看的那一段` };
    const n = Math.max(1, Math.min(count, Math.ceil((end - start) * 10)));
    const across = Math.min(n, n <= 4 ? 2 : v.videoWidth >= v.videoHeight ? 3 : 4), w = Math.min(v.videoWidth, Math.floor(wide / across)), h = Math.round(w * v.videoHeight / v.videoWidth);
    if (w < 8 || h < 8) return { error: `画面是 ${v.videoWidth}×${v.videoHeight}，太小或者太扁，拼不成图` };
    const sheet = document.createElement('canvas');
    sheet.width = across * w;
    sheet.height = Math.ceil(n / across) * h;
    const pen = sheet.getContext('2d')!, times: number[] = [];
    pen.fillStyle = '#222';
    pen.fillRect(0, 0, sheet.width, sheet.height);
    for (let i = 0; i < n; i++) {
      const t = Math.min(start + (end - start) * (n === 1 ? 0.5 : i / (n - 1)), Math.max(all - 0.05, 0));
      // 第一格也跳一下；「跳到了」不等于「画出来了」：再等画面真换上，不然偶尔（约 1%）画的是空的或者上一格的
      const there = heard('seeked', 20000), shown = new Promise(ok => v.requestVideoFrameCallback(ok));
      v.currentTime = Math.abs(v.currentTime - t) > 0.0004 ? t : t + 0.0005;
      await there;
      await Promise.race([shown, new Promise(ok => setTimeout(ok, 300))]);          // 从跳到了才开始数
      const x = (i % across) * w, y = Math.floor(i / across) * h, tenth = Math.round(t * 10) / 10, said = `${Math.floor(tenth / 60)}:${(tenth % 60).toFixed(1).padStart(4, '0')}`;
      pen.drawImage(v, x, y, w, h);
      pen.font = `bold ${Math.max(12, Math.round(w / 24))}px sans-serif`;
      const box = pen.measureText(said).width + 12, tall = Math.max(18, Math.round(w / 17));
      pen.fillStyle = 'rgba(0,0,0,.72)';
      pen.fillRect(x, y, box, tall);
      pen.fillStyle = '#fff';
      pen.fillText(said, x + 6, y + tall * 0.74);
      times.push(Math.round(t * 10) / 10);
    }
    return { jpeg: sheet.toDataURL('image/jpeg', 0.86).split(',')[1]!, times, duration: all, width: v.videoWidth, height: v.videoHeight };
  } catch (e) {
    return { error: (e as Error).message === '编码' ? '这种编码放不出来（认 H.264 的 mp4 / mov、VP8 / VP9 / AV1 的 webm）' : (e as Error).message };
  }
}

/** video 是绝对路径。返回 { error } 或 { times, duration, width, height }，图写进 to。 */
export async function frames({ id, video, to, from, until, count, wide, ms }: FramesRequest) {
  const win = new BrowserWindow({
    show: false, skipTaskbar: true, focusable: false, width: 800, height: 600,
    // 画布要读得出本地视频的画面，所以关掉同源检查：这一页只有上面那段写死的脚本，请求只许本地文件
    webPreferences: { session: own(), sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: false, webviewTag: false, navigateOnDragDrop: false, spellcheck: false, devTools: false, backgroundThrottling: false },
  });
  const web = win.webContents;
  web.setAudioMuted(true);
  let timer: ReturnType<typeof setTimeout> | undefined;
  const broken = new Promise<never>((_ok, fail) => {
    jobs.set(id, { stop: why => fail(new Error(why)) });
    timer = setTimeout(() => fail(new Error('太久了，没抽完')), ms);
    web.on('render-process-gone', () => fail(new Error('解码的进程没了')));
  });
  broken.catch(() => {});
  web.setWindowOpenHandler(() => ({ action: 'deny' }));
  try {
    await Promise.race([broken, web.loadURL('data:text/html,<meta charset=utf-8>')]);
    for (const name of ['will-navigate', 'will-redirect', 'will-attach-webview'] as const) web.on(name as 'will-navigate', event => event.preventDefault());
    const got: Drawn = await Promise.race([broken, web.executeJavaScript(`(${draw})(${JSON.stringify({ src: pathToFileURL(video).href, from, to: until, count, wide })})`)]);
    if (got.error) return { error: got.error };
    if (jobs.has(id)) await writeFile(to, Buffer.from(got.jpeg!, 'base64'));
    return { times: got.times, duration: got.duration, width: got.width, height: got.height };
  } catch (e) {
    return { error: (e as Error).message || String(e) };
  } finally {
    clearTimeout(timer);
    jobs.delete(id);
    if (!win.isDestroyed()) win.destroy();
  }
}

export const stop = (id: number) => jobs.get(id)?.stop('不要了');
export const stopAll = () => { for (const job of jobs.values()) job.stop('后台没了'); };
