"""把外壳（Electron）起起来：平时 `python main.py`，自动检查和假模型试用（scripts/run_shell.py）走同一条路。打好的包自己就是外壳，用不着这里。"""
import json
import os
import subprocess
import sys

from . import electron_app

ROOT = electron_app.ROOT


def launch(exe, data, logs, env=None, switches=(), **options) -> subprocess.Popen:
    """data：外壳自己的数据（登录、窗口位置）放哪；logs：后台没起来时去哪找日志；switches：给内核的命令行开关。options 见 electron/main.js 的 opts；
    drive=True 时标准输入输出归自动检查用。"""
    python = sys.executable                      # 用 pythonw 起的：后台要用有标准输入输出的那个，窗口由外壳藏着
    if os.path.basename(python).lower() == "pythonw.exe" and os.path.isfile(beside := os.path.join(os.path.dirname(python), "python.exe")):
        python = beside
    given = {"root": ROOT, "python": python, "userData": data, "logs": logs, **options}
    if options.get("quiet") and sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)          # 子进程跟着继承：崩了也别弹「应用程序错误」
    drive = options.get("drive")
    return subprocess.Popen([exe, *switches, os.path.join(ROOT, "electron")], cwd=ROOT, env={**os.environ, **(env or {}), "LX_SHELL": json.dumps(given)},
                            stdin=subprocess.PIPE if drive else subprocess.DEVNULL, stdout=subprocess.PIPE if drive else None)


def _say(text):
    """没有控制台（pythonw）时弹一个系统的框，不然点了图标什么都没发生。"""
    if sys.stderr is not None:
        print(text, file=sys.stderr)
    elif sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "灵犀Code", 0x30)


def main() -> int:
    from . import paths
    exe = electron_app.usable()
    if not exe:
        _say(f"没有找到界面要用的 Electron {electron_app.VERSION}。在项目目录里运行一次：\n\n    python scripts/get_electron.py\n\n"
             "它从 Electron 官方下载（约 140 MB），核对过校验值才解开，放在用户目录的 .lingxi 里，只要做一次。")
        return 1
    run = launch(exe, os.path.join(paths.MEMORY_DIR, "shell"), paths.LOG_DIR)
    if sys.stderr is None:                       # 双击图标起的：窗口归外壳，这边不用留着
        return 0
    try:
        return run.wait()
    except KeyboardInterrupt:
        return 130
