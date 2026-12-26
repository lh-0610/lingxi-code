"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.where = where;
const electron_1 = require("electron");
const node_fs_1 = require("node:fs");
const node_path_1 = require("node:path");
function where() {
    const given = process.env.LX_SHELL || '{}';
    delete process.env.LX_SHELL;
    if (!electron_1.app.isPackaged) {
        const opts = JSON.parse(given), root = opts.root ?? (0, node_path_1.join)(__dirname, '..', '..');
        return { ...opts, root, backend: opts.backend ?? [opts.python ?? 'python', '-m', 'src.shell_main'], home: root };
    }
    const root = electron_1.app.getAppPath(), home = (0, node_path_1.dirname)(process.execPath);
    const data = process.env.LINGXI_DATA_DIR || (0, node_path_1.join)(electron_1.app.getPath('appData'), '灵犀');
    const check = (0, node_path_1.join)(root, 'check.json');
    return {
        ...((0, node_fs_1.existsSync)(check) ? JSON.parse((0, node_fs_1.readFileSync)(check, 'utf8')) : {}),
        root, home, backend: [(0, node_path_1.join)(home, 'backend', '灵犀后台.exe')], userData: (0, node_path_1.join)(data, 'shell'), logs: process.env.LINGXI_LOG_DIR || (0, node_path_1.join)(data, 'logs'),
    };
}
