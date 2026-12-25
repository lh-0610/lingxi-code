/** 测试里的鼠标、键盘、输入法（scripts/live_page.py 用）：经调试协议发给页面，页面当自己有焦点——不去抢用户正用着的那个窗口的。 */
const type = { down: 'mousePressed', up: 'mouseReleased', move: 'mouseMoved' };

/** 一批做完才轮到下一批：不等结果的那种（typing(wait=False)）后面紧跟着按键时，不排队的话会插到字中间去。 */
let last = Promise.resolve();
module.exports = given => {
  const mine = last.then(() => act(given));
  last = mine.catch(() => {});
  return mine;
};

async function act({ win, args }) {
  const web = win.webContents, bug = web.debugger, say = (what, how) => bug.sendCommand(`Input.${what}`, how);
  if (!bug.isAttached()) bug.attach();
  if (web.lxFocused !== web.getOSProcessId()) {               // 换过渲染进程要重新说
    await bug.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true });
    web.lxFocused = web.getOSProcessId();
  }
  for (const { key, mouse, wheel, picking, word, drop } of args) {
    if (key) {
      const { key: name, code, vk, text, mods } = key;
      const how = { key: name, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers: mods, ...(key.commands ? { commands: key.commands } : {}) };
      await say('dispatchKeyEvent', { type: text ? 'keyDown' : 'rawKeyDown', ...(text ? { text } : {}), ...how });
      await say('dispatchKeyEvent', { type: 'keyUp', ...how });
    }
    if (mouse) await say('dispatchMouseEvent', { type: type[mouse.do], x: mouse.x, y: mouse.y, button: mouse.button, buttons: mouse.buttons, clickCount: mouse.count ?? 0, modifiers: mouse.mods ?? 0 });
    if (wheel) await say('dispatchMouseEvent', { type: 'mouseWheel', x: wheel.x, y: wheel.y, deltaX: wheel.dx ?? 0, deltaY: wheel.dy, modifiers: wheel.mods ?? 0 });
    if (picking !== undefined) await say('imeSetComposition', { text: picking, selectionStart: picking.length, selectionEnd: picking.length });
    if (word !== undefined) await say('insertText', { text: word });
    if (drop) for (const what of ['dragEnter', 'dragOver', 'drop']) await say('dispatchDragEvent', { type: what, x: drop.x, y: drop.y, data: { items: [], files: drop.files, dragOperationsMask: 1 } });
  }
  return 1;
}
