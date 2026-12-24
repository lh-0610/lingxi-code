/** 窗口上次摆在哪、多大、是不是最大化：存在外壳自己的数据目录里，下次照样开。 */
const { readFileSync, writeFileSync } = require('node:fs');

const GRIP = { width: 120, height: 24 };        // 顶上那一条至少露出这么多，才拖得动

/** 上次的位置放到现在的屏幕上（areas：每块屏幕能用的那块）：顶上那条还看得见就照旧，屏幕拔了、看不见了就只留大小、居中开。
    比屏幕还大的缩到屏幕那么大。看不懂的返回 null，用默认的。 */
function fit(saved, areas, min) {
  const { x, y, width, height } = saved ?? {};
  if (![x, y, width, height].every(Number.isFinite) || !areas.length) return null;
  const seen = a => ({
    a, wide: Math.min(x + width, a.x + a.width) - Math.max(x, a.x), high: Math.min(y + GRIP.height, a.y + a.height) - Math.max(y, a.y),
  });
  const best = areas.map(seen).filter(s => s.wide >= Math.min(GRIP.width, width) && s.high >= GRIP.height).sort((p, q) => q.wide - p.wide)[0];
  const room = best?.a ?? areas[0];
  const size = { width: Math.round(Math.max(min.width, Math.min(width, room.width))), height: Math.round(Math.max(min.height, Math.min(height, room.height))) };
  return best ? { x: Math.round(x), y: Math.round(y), ...size } : size;
}

const same = (a, b) => !!b && ['x', 'y', 'width', 'height'].every(k => a[k] === b[k]);

function load(file) {
  try { return JSON.parse(readFileSync(file, 'utf8')); } catch { return null; }
}

function save(file, place) {
  try { writeFileSync(file, JSON.stringify(place)); } catch (e) { console.error('窗口位置没存下：', e); }
}

module.exports = { fit, same, load, save };
