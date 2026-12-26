/** 界面页：拼成一段 HTML，从自己的协议（lx://app/）给出去。**这个会话里别的请求一律不放**，页面不联网、不读文件。 */
import type { Session } from 'electron';
import { randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Look } from './place';

export const SCHEME = 'lx';

/** 照 page.html 拼：只认带一次性编号的那段脚本，不许任何网络请求。look：启动画面用什么颜色（web/src/shell/boot.css）。 */
export function pageHtml(root: string, look: Look) {
  const read = (name: string) => readFileSync(join(root, 'src', 'ui', 'web', name), 'utf8');
  const nonce = randomBytes(16).toString('base64url');
  const parts: Record<string, string> = {
    csp: `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; img-src data:`,
    css: `:root{--boot-back:${look.back};--boot-ink:${look.ink}}${read('messages.css')}`, nonce, script: read('messages.js').replaceAll('</script', '<\\/script'),
  };
  return read('page.html').trim().replace(/\{\{(\w+)\}\}/g, (_all, name: string) => parts[name]!);
}

/** 后台没了、页面反复崩的时候画的一页：一句话、几个按钮（按了走 lx://app/do/名字，主进程拦下来做，不真跳）。 */
export type Button = [name: string, label: string];
export function plainPage(title: string, text: string, buttons: Button[]) {
  const safe = (s: string) => s.replace(/[&<>"]/g, c => `&#${c.charCodeAt(0)};`);
  const links = buttons.map(([name, label]) => `<a href="${SCHEME}://app/do/${name}">${safe(label)}</a>`).join('');
  return `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<style>body{margin:0;height:100vh;display:grid;place-content:center;justify-items:center;gap:14px;font:14px "Segoe UI","Microsoft YaHei UI",sans-serif;color:#1f2330;background:#f7f8fb;-webkit-app-region:drag}
b{font-size:17px}p{margin:0;color:#5b6172;max-width:520px;text-align:center;line-height:1.7}a{-webkit-app-region:no-drag;margin:0 5px;padding:7px 18px;border-radius:8px;border:1px solid #d5d9e6;color:#3b43c4;text-decoration:none;background:#fff}</style>
<b>${safe(title)}</b><p>${safe(text)}</p><div>${links}</div>`;
}

/** 把 session 关成只有自己这一页。current() 给出此刻该给的 HTML。 */
export function closeOff(session: Session, current: () => string) {
  session.protocol.handle(SCHEME, request => {
    const url = new URL(request.url);
    if (request.method !== 'GET' || url.host !== 'app' || url.pathname !== '/') return new Response('', { status: 404 });
    return new Response(current(), { headers: { 'content-type': 'text/html; charset=utf-8', 'content-security-policy': "frame-ancestors 'none'", 'cache-control': 'no-store' } });
  });
  session.webRequest.onBeforeRequest((details, answer) => answer({ cancel: !/^(lx:\/\/app\/|data:|devtools:)/.test(details.url) }));
  session.setPermissionRequestHandler((_contents, _what, answer) => answer(false));
  session.setPermissionCheckHandler(() => false);
  session.setDevicePermissionHandler(() => false);
  session.on('will-download', event => event.preventDefault());
}
