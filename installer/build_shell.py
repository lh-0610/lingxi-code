"""把 Electron 外壳打成一个文件夹：dist/灵犀Code-外壳/，双击里面的 灵犀Code.exe 就能用，不用装 Python 和 Node。

在项目根目录运行：python installer/build_shell.py
    --out 目录        放到别处（Electron 在项目文件夹里挂不上托盘图标，要试托盘就放到外面）
    --keep-backend    后台没改过时不重新打，用上次的（PyInstaller 一跑好几分钟）
    --check           自动检查用的包：窗口在屏幕外、听遥控（scripts/test_shell_package.py）。**不能给人用**

**还只是试用**：和现在的安装程序（build.py、lingxi.iss）不相干，不改默认打包的东西。数据和安装版是同一份（%APPDATA%\\灵犀），
两个不会同时用它（src/single_instance.py）。

要先装好 pyinstaller；Electron 用 scripts/run_shell.py 找得到的那份，只认核对过的版本。不下载任何东西。
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts"), os.path.join(ROOT, "installer")]

import build  # noqa: E402
import run_shell  # noqa: E402

NAME = "灵犀Code"
BACKEND = "灵犀后台"
ELECTRON = "45.8.0"
ELECTRON_SHA256 = "89157408c8918e4fcc7377747d164d3ab9701a6367a95d2e196e24decfdfd801"      # electron.exe，来自核对过校验值的官方压缩包

# exe 里的开关（fuses）：哨兵后面是版本 1、几个开关、一个开关一个字符。顺序见 Electron 文档「Fuses」
SENTINEL = b"dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX"
FUSES = ("RunAsNode", "EnableCookieEncryption", "EnableNodeOptionsEnvironmentVariable", "EnableNodeCliInspectArguments",
         "EnableEmbeddedAsarIntegrityValidation", "OnlyLoadAppFromAsar", "LoadBrowserProcessSpecificV8Snapshot", "GrantFileProtocolExtraPrivileges",
         "WasmTrapHandlers")
# 关掉的都是「不改文件就能让它跑别的代码」的口子；登录数据加密存盘打开
WANT = {"RunAsNode": False, "EnableNodeOptionsEnvironmentVariable": False, "EnableNodeCliInspectArguments": False, "EnableCookieEncryption": True}

LOCALES = ("zh-CN.pak", "en-US.pak")
SKIP = {"electron.exe", "locales", "resources", "version"}
PAGE = ("messages.css", "messages.js", "page.html")


def fuses(data) -> dict:
    """{名字: 开没开}。认不出就停下：别打出一个以为关了、其实没关的。"""
    at = data.find(SENTINEL)
    if at < 0 or data.find(SENTINEL, at + 1) >= 0:
        sys.exit("exe 里找不到开关的位置，Electron 换版本了？")
    version, count = data[at + 32], data[at + 33]
    wire = data[at + 34:at + 34 + count]
    if version != 1 or count != len(FUSES) or any(b not in b"01" for b in wire):
        sys.exit(f"exe 里的开关和这里写的对不上（版本 {version}，{count} 个），要重新核对 FUSES")
    return {name: b == ord("1") for name, b in zip(FUSES, wire)}


def set_fuses(path):
    with open(path, "r+b") as f:
        data = f.read()
        fuses(data)
        at = data.find(SENTINEL) + 34
        for name, on in WANT.items():
            f.seek(at + FUSES.index(name))
            f.write(b"1" if on else b"0")
    with open(path, "rb") as f:
        now = fuses(f.read())
    assert all(now[name] is on for name, on in WANT.items()), now


def dress(path, version):
    """图标、名字、版本信息：任务管理器、系统通知里看到的是灵犀，不是 Electron。"""
    from PyInstaller import config
    from PyInstaller.utils.win32 import icon, versioninfo as v
    config.CONF.setdefault("workpath", os.path.dirname(path))         # 平时由打包流程设，单独用要自己给
    icon.CopyIcons(path, os.path.join(ROOT, "icon.ico"))
    numbers = tuple([int(n) for n in version.split(".")] + [0] * 4)[:4]
    words = {"CompanyName": NAME, "FileDescription": NAME, "FileVersion": version, "InternalName": NAME, "OriginalFilename": f"{NAME}.exe",
             "ProductName": NAME, "ProductVersion": version}
    v.write_version_info_to_executable(path, v.VSVersionInfo(
        ffi=v.FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[v.StringFileInfo([v.StringTable("080404B0", [v.StringStruct(k, w) for k, w in words.items()])]), v.VarFileInfo([v.VarStruct("Translation", [0x0804, 1200])])]))


def build_backend(work) -> str:
    """PyInstaller 打后台，返回打好的文件夹。"""
    dist = os.path.join(work, "dist")
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", dist, "--workpath", os.path.join(work, "work"), "lingxi.spec"],
                   cwd=ROOT, check=True, env={**os.environ, "LINGXI_PACK": "shell"}, stdin=subprocess.DEVNULL)
    return os.path.join(dist, NAME)


def app_files(check) -> list:
    """外壳自己的文件：(来处, 放在包里哪)。遥控（drive.js）只进检查用的包。"""
    scripts = sorted(n for n in os.listdir(os.path.join(ROOT, "electron")) if n.endswith(".js") and (check or n != "drive.js"))
    return [(("electron", n),) * 2 for n in scripts] + [(("src", "ui", "web", n),) * 2 for n in PAGE] + [
        (("src", "browser", "tree.js"),) * 2, (("icon.ico",),) * 2]


def clear(out):
    """只清自己拼出来的那种文件夹。"""
    if not os.path.exists(out):
        return
    if os.listdir(out) and not os.path.isfile(os.path.join(out, "resources", "app", "lingxi-shell")):
        sys.exit(f"{out} 里不是上次打的包，没有动它。换个地方，或者自己挪开。")
    shutil.rmtree(out)


def assemble(out, electron, backend, version, check):
    clear(out)
    os.makedirs(out)
    at = os.path.dirname(electron)
    for name in os.listdir(at):
        if name not in SKIP:
            (shutil.copytree if os.path.isdir(os.path.join(at, name)) else shutil.copy2)(os.path.join(at, name), os.path.join(out, name))
    os.makedirs(os.path.join(out, "locales"))
    for name in LOCALES:
        shutil.copy2(os.path.join(at, "locales", name), os.path.join(out, "locales", name))
    app = os.path.join(out, "resources", "app")
    os.makedirs(app)
    open(os.path.join(app, "lingxi-shell"), "w").close()          # 记号：这是打出来的，下次可以清掉
    for source, target in app_files(check):
        os.makedirs(os.path.dirname(os.path.join(app, *target)), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, *source), os.path.join(app, *target))
    with open(os.path.join(app, "package.json"), "w", encoding="utf-8") as f:
        json.dump({"name": "lingxi-shell", "productName": NAME, "version": version, "private": True, "main": "electron/main.js"}, f, ensure_ascii=False, indent=2)
    if check:
        with open(os.path.join(app, "check.json"), "w", encoding="utf-8") as f:
            json.dump({"quiet": True, "drive": True, "window": {"width": 1200, "height": 800}}, f)
    shutil.copytree(backend, os.path.join(out, "backend"))
    os.rename(os.path.join(out, "backend", f"{NAME}.exe"), os.path.join(out, "backend", f"{BACKEND}.exe"))
    exe = os.path.join(out, f"{NAME}.exe")
    shutil.copy2(electron, exe)
    dress(exe, version)
    set_fuses(exe)                        # 放在改图标后面：那一步会重写 exe


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default=os.path.join(ROOT, "dist", f"{NAME}-外壳"))
    p.add_argument("--keep-backend", action="store_true")
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    electron = run_shell.electron()
    if not electron:
        sys.exit("没找到 Electron，见 scripts/run_shell.py")
    with open(electron, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != ELECTRON_SHA256:
            sys.exit(f"{electron} 不是核对过的 {ELECTRON}，不拿它打包")
    version = build.app_version()
    build.check_web()
    work = os.path.join(ROOT, "build", "shell")
    backend = os.path.join(work, "dist", NAME)
    if not (a.keep_backend and os.path.isfile(os.path.join(backend, f"{NAME}.exe"))):
        backend = build_backend(work)
    assemble(os.path.abspath(a.out), electron, backend, version, a.check)
    size = sum(os.path.getsize(os.path.join(d, n)) for d, _dirs, names in os.walk(a.out) for n in names)
    print(f"打好了：{os.path.abspath(a.out)}  {size / 1024 / 1024:.0f} MB" + ("（检查用的，别给人用）" if a.check else ""))


if __name__ == "__main__":
    main()
