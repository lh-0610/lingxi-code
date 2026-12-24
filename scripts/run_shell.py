"""把 Electron 外壳原型跑起来：python scripts/run_shell.py

默认用假模型（不联网、不花钱），对话和设置放在仓库里的 .shell-data/，项目是 .shell-data/work，不碰平时的数据。

  --config 路径    用这份 config.json（真模型）。每次启动抄一份到 .shell-data/ 里用，在设置里点保存改的是抄来的那份，原来的不动
  --project 目录   灵犀在哪个目录里干活
  --data 目录      换个地方放对话和设置
  --web / --qt     不开外壳，用同一份数据开现在的网页版 / Qt 版，好放在一起比

Electron 先找用户目录的 .lingxi/electron/<版本>/，再找仓库上层的 .claude/tools/electron/<版本>/，别处的用环境变量 LINGXI_ELECTRON 指。
放在仓库里的那份在有的机器上挂不上托盘图标（见 web-ui.md「外壳」），要试托盘就放用户目录。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))


def electron() -> str:
    """electron.exe 在哪；没有返回空串。"""
    given = os.environ.get("LINGXI_ELECTRON")
    if given:
        return given if os.path.isfile(given) else ""
    def inside(tools):
        for version in sorted(os.listdir(tools), reverse=True) if os.path.isdir(tools) else ():
            exe = os.path.join(tools, version, "electron.exe")
            if os.path.isfile(exe):
                return exe
        return ""
    if home := inside(os.path.join(os.path.expanduser("~"), ".lingxi", "electron")):
        return home
    at = ROOT
    while True:
        if exe := inside(os.path.join(at, ".claude", "tools", "electron")):
            return exe
        if os.path.dirname(at) == at:
            return ""
        at = os.path.dirname(at)


def prepare(data, config="", project="") -> dict:
    """备好数据目录，返回要加的环境变量。没给 config 就开一个假模型；给了就抄一份，试用时在设置里改什么都碰不到原来那份。"""
    memory = os.path.join(data, "chat_memory")
    os.makedirs(memory, exist_ok=True)
    if not project:
        project = os.path.join(data, "work")
        os.makedirs(project, exist_ok=True)
    project = os.path.normpath(os.path.abspath(project)).replace("\\", "/")
    with open(os.path.join(memory, "projects.json"), "w", encoding="utf-8") as f:
        json.dump({"current": project, "projects": [{"name": os.path.basename(project), "path": project}]}, f, ensure_ascii=False)
    mine = os.path.join(data, "config.json")
    if not config:
        import shell_fake_model
        with open(mine, "w", encoding="utf-8") as f:
            json.dump(shell_fake_model.config(shell_fake_model.serve()), f, ensure_ascii=False)
    elif os.path.abspath(config) != os.path.abspath(mine):
        shutil.copyfile(config, mine)
    return {"LINGXI_DATA_DIR": data, "LINGXI_LOG_DIR": os.path.join(data, "logs"), "LINGXI_CONFIG_PATH": os.path.abspath(mine)}


def launch(exe, data, env, **options) -> subprocess.Popen:
    """起外壳。options 见 electron/main.js 的 opts；drive=True 时标准输入输出归自动检查用。"""
    given = {"root": ROOT, "python": sys.executable, "userData": os.path.join(data, "shell"), "logs": os.path.join(data, "logs"), **options}
    if options.get("quiet") and sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)          # 子进程跟着继承：崩了也别弹「应用程序错误」
    drive = options.get("drive")
    return subprocess.Popen([exe, os.path.join(ROOT, "electron")], cwd=ROOT, env={**os.environ, **env, "LX_SHELL": json.dumps(given)},
                            stdin=subprocess.PIPE if drive else subprocess.DEVNULL, stdout=subprocess.PIPE if drive else None)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="")
    p.add_argument("--project", default="")
    p.add_argument("--data", default=os.path.join(ROOT, ".shell-data"))
    p.add_argument("--web", action="store_true")
    p.add_argument("--qt", action="store_true")
    a = p.parse_args()
    if a.config and not os.path.isfile(a.config):
        sys.exit(f"没有这份配置：{a.config}")
    data = os.path.abspath(a.data)
    env = prepare(data, a.config, a.project)
    if a.web or a.qt:
        run = subprocess.Popen([sys.executable, os.path.join(ROOT, "main.py"), *(["--web-chat"] if a.web else [])], cwd=ROOT, env={**os.environ, **env},
                               stdin=subprocess.DEVNULL)
    else:
        exe = electron()
        if not exe:
            sys.exit("没找到 electron.exe：放到仓库的 .claude/tools/electron/<版本>/ 里，或者用 LINGXI_ELECTRON 指出来")
        run = launch(exe, data, env)
    print(f"数据在 {data}；关掉窗口只是收进托盘，右键托盘图标 → 退出才结束。", flush=True)
    sys.exit(run.wait())


if __name__ == "__main__":
    main()
