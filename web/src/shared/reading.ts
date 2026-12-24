/** 用户正在右边看文件或文档：最近一次点、滚轮都在那上面。这时来的确认卡不拿键盘——接下来按的回车、1 不是给它的（Cards.tsx）。 */
let reading = false;

const inBody = (e: Event) => { reading = !!(e.target as Element | null)?.closest?.('.fbody'); };
addEventListener('pointerdown', inBody, true);
addEventListener('wheel', inBody, { capture: true, passive: true });
// 又在别处打字了：不算在看
addEventListener('keydown', e => { if (!(e.target as Element | null)?.closest?.('.fbody')) reading = false; }, true);

export const isReading = () => reading && !!document.querySelector('#file:not([hidden]) .fbody:not([hidden])');
