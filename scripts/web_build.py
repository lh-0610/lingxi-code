"""构建网页界面：python scripts/web_build.py（要装 Node；首次会按 web/package-lock.json 装依赖）。

web/src 是 TypeScript 源码，构建成 src/ui/web/ 下的一个脚本和一个样式，**产物一起提交**——跑灵犀、跑
Python 测试、打安装包的人不用装 Node。web/build.json 记着源码和产物的指纹：改了源码没重新构建、
或者手改了产物，`--check`（测试、installer/build.py 都会查）就会报出来。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
WEB = os.path.join(ROOT, "web")
OUT = os.path.join(ROOT, "src", "ui", "web")
STAMP = os.path.join(WEB, "build.json")
OUTPUTS = ("messages.js", "messages.css")
_CONFIG = ("package.json", "package-lock.json", "vite.config.ts", "tsconfig.json")


def _read(path):
    with open(path, "rb") as f:
        return f.read().replace(b"\r\n", b"\n")      # 换行按仓库里的算：检出时可能被改成 CRLF


def sources() -> list[str]:
    """参与构建的文件（相对 web/，用 / 分隔）；测试不算。"""
    found = list(_CONFIG)
    for folder, _dirs, names in os.walk(os.path.join(WEB, "src")):
        for name in names:
            if ".test." not in name:
                found.append(os.path.relpath(os.path.join(folder, name), WEB).replace("\\", "/"))
    return sorted(found)


def fingerprint() -> str:
    h = hashlib.sha256()
    for name in sources():
        h.update(name.encode() + b"\0" + _read(os.path.join(WEB, name)) + b"\0")
    return h.hexdigest()


def outputs_hash() -> str:
    h = hashlib.sha256()
    for name in OUTPUTS:
        h.update(_read(os.path.join(OUT, name)) + b"\0")
    return h.hexdigest()


def problem() -> str:
    """产物和源码对不上时说清楚哪儿不对；没问题返回空串。"""
    try:
        with open(STAMP, encoding="utf-8") as f:
            stamp = json.load(f)
        if stamp.get("sources") != fingerprint():
            return "web/ 的源码改过，但没有重新构建"
        if stamp.get("outputs") != outputs_hash():
            return "src/ui/web/ 里的产物被改过，不是构建出来的那份"
    except (OSError, ValueError) as e:
        return f"网页界面的构建产物不完整：{e}"
    return ""


def build():
    npm = shutil.which("npm")
    if not npm:
        sys.exit("没找到 npm：构建网页界面要先装 Node.js（只有改了 web/ 才需要）")
    if not os.path.isdir(os.path.join(WEB, "node_modules")):
        subprocess.run([npm, "ci"], cwd=WEB, check=True, stdin=subprocess.DEVNULL)
    subprocess.run([npm, "run", "build"], cwd=WEB, check=True, stdin=subprocess.DEVNULL)
    for name in OUTPUTS:                              # 统一成 LF，Windows 上构建和 CI 上构建的字节一样
        data = _read(os.path.join(OUT, name))
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(data)
    with open(STAMP, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"sources": fingerprint(), "outputs": outputs_hash()}, f, indent=1)
        f.write("\n")


if __name__ == "__main__":
    for out in (sys.stdout, sys.stderr):         # 英文系统的控制台编不出中文
        out.reconfigure(encoding="utf-8", errors="replace")
    if "--check" in sys.argv[1:]:
        wrong = problem()
        if wrong:
            sys.exit(f"{wrong}。跑一遍：python scripts/web_build.py")
        print("网页界面的产物是最新的")
    else:
        build()
