"""下载界面要用的 Electron：python scripts/get_electron.py

从源码跑灵犀要它（打好的安装版自己带着，不用管）。只要做一次，放在用户目录的 .lingxi/electron/<版本>/。
从 Electron 在 GitHub 的发布页下载官方压缩包，**校验值对不上就不解开**。已经有了就什么都不做。

  --zip 文件    已经下好了的压缩包，不联网（一样核对）
"""
import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))

from src.electron_app import VERSION, usable  # noqa: E402

NAME = f"electron-v{VERSION}-win32-x64.zip"
URL = f"https://github.com/electron/electron/releases/download/v{VERSION}/{NAME}"
SHA256 = "5fb3a836730c6252f53240e0ba40d0d4bfad652760e8c2975331f4d3329aa025"       # 换版本时和 VERSION 一起改：发布页的 SHASUMS256.txt


def fetch(to):
    with urllib.request.urlopen(URL, timeout=60) as r, open(to, "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            print(f"\r下载 {done >> 20} MB" + (f" / {total >> 20} MB" if total else ""), end="", flush=True)
    print()


def install(archive, home):
    """核对、解开、放好。先解到旁边再改名：半路断了不会留下一份不全的。"""
    with open(archive, "rb") as f:
        got = hashlib.file_digest(f, "sha256").hexdigest()
    if got != SHA256:
        raise ValueError(f"校验值对不上，没有解开。应该是 {SHA256}，拿到的是 {got}")
    os.makedirs(home, exist_ok=True)
    half = tempfile.mkdtemp(prefix=".half-", dir=home)
    try:
        with zipfile.ZipFile(archive) as z:
            z.extractall(half)
        os.rename(half, os.path.join(home, VERSION))
    except BaseException:
        shutil.rmtree(half, ignore_errors=True)
        raise


def main(argv=None) -> int:
    for out in (sys.stdout, sys.stderr):         # 英文系统的控制台编不出中文：不改的话下到一半因为打印进度退出
        out.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--zip", default="")
    a = p.parse_args(argv)
    if exe := usable():
        print(f"已经有了：{exe}")
        return 0
    if sys.platform != "win32":
        sys.exit("灵犀的界面现在只支持 Windows")
    home = os.path.join(os.path.expanduser("~"), ".lingxi", "electron")
    if os.path.exists(os.path.join(home, VERSION)):
        sys.exit(f"{os.path.join(home, VERSION)} 里的东西不全，先把它挪走再来")
    with tempfile.TemporaryDirectory(prefix="lingxi-electron-") as d:
        archive = a.zip or os.path.join(d, NAME)
        try:
            if not a.zip:
                print(URL)
                fetch(archive)
            install(archive, home)
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            sys.exit(f"没装成：{e}")
    print(f"好了：{os.path.join(home, VERSION)}。现在可以 python main.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
