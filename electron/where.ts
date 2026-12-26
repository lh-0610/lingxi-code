/** 从哪里跑、东西都在哪。从源码跑时由 src/open_shell.py 用环境变量 LX_SHELL 给；**打好的包不听它**——不然谁都能用环境变量让它换后台、
    打开自动检查的遥控。包里位置都是固定的（installer/build_shell.py 拼的），只有数据放哪照旧认 LINGXI_DATA_DIR / LINGXI_LOG_DIR
    （src/paths.py，后台也认，两边得一致）。 */
import { app } from 'electron';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import type { Options } from './types';

export function where(): Options {
  const given = process.env.LX_SHELL || '{}';
  delete process.env.LX_SHELL;
  if (!app.isPackaged) {
    const opts = JSON.parse(given), root = opts.root ?? join(__dirname, '..', '..');
    return { ...opts, root, backend: opts.backend ?? [opts.python ?? 'python', '-m', 'src.shell_main'], home: root };
  }
  const root = app.getAppPath(), home = dirname(process.execPath);
  const data = process.env.LINGXI_DATA_DIR || join(app.getPath('appData'), '灵犀');
  const check = join(root, 'check.json');                // 只有自动检查用的那种包里才有
  return {
    ...(existsSync(check) ? JSON.parse(readFileSync(check, 'utf8')) : {}),
    root, home, backend: [join(home, 'backend', '灵犀后台.exe')], userData: join(data, 'shell'), logs: process.env.LINGXI_LOG_DIR || join(data, 'logs'),
  };
}
