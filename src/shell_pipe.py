"""和外壳（electron/main.js）说话的管道：标准输入收、标准输出发，一行一条 JSON。不开本机端口，别的程序连不上。

- **占下来自己用**：`take_stdio` 把两头挪到新的句柄上（子进程继承不到），原来的位置换成空设备和标准错误。之后不管谁 print、
  哪个子进程往标准输出写，都混不进来；子进程也读不走外壳发来的话。
- **断了只说一次**（`on_lost`）：读到头、写不进去都算。最后没有换行的半行不要：宁可少听一句，不能把半句当成一次点击。
- 发由单独的线程写：外壳卡住、管道满了，界面线程也不跟着停。

不碰 Qt。回调在读的那个线程里叫，谁要回界面线程谁自己转。
"""
import os
import queue
import sys
import threading


def take_stdio() -> tuple[int, int]:
    """占下标准输入输出，返回 (收, 发) 两个文件描述符。要在任何人打印之前叫。"""
    sys.stdout.flush()
    pair = os.dup(0), os.dup(1)
    for fd in pair:
        os.set_inheritable(fd, False)        # Windows 上复制标准流得到的默认能继承：后台命令拿着它，外壳就等不到「断开」
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(2, 1)
    os.close(null)
    if sys.platform == "win32":
        import ctypes
        import msvcrt
        k = ctypes.windll.kernel32
        k.SetStdHandle.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        for std, fd in ((-10, 0), (-11, 1)):      # subprocess 起子进程时问的是系统记着的这两个
            k.SetStdHandle(std & 0xFFFFFFFF, msvcrt.get_osfhandle(fd))
            msvcrt.setmode(pair[-10 - std], os.O_BINARY)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    return pair


class Pipe:
    """fds：(收, 发)。start 之后，收到一行叫 on_line(那一行，不带换行)，断了叫一次 on_lost(为什么)。"""

    CHUNK = 1 << 16

    def __init__(self, fds, on_line, on_lost):
        self._in, self._out = fds
        self._on_line, self._on_lost = on_line, on_lost
        self._outbox = queue.SimpleQueue()
        self._lock = threading.Lock()
        self.lost = False

    def start(self):
        for run in (self._read, self._write):
            threading.Thread(target=run, name=f"shell-pipe{run.__name__}", daemon=True).start()

    def send(self, line: str):
        """line 是一条 JSON，里面不能有换行（json.dumps 出来的没有）。"""
        if not self.lost:
            self._outbox.put(line)

    def _gone(self, why):
        with self._lock:
            if self.lost:
                return
            self.lost = True
        self._outbox.put(None)
        self._on_lost(why)

    def _read(self):
        # 直接 os.read：带缓冲的文件对象在解释器收尾时还被这个线程锁着，会报致命错误
        got = []
        try:
            while data := os.read(self._in, self.CHUNK):
                *done, rest = data.split(b"\n")
                for part in done:
                    line, got = b"".join([*got, part]), []
                    if line.strip():
                        self._on_line(line.decode("utf-8", "replace"))
                if rest:
                    got.append(rest)
        except OSError:
            pass
        self._gone("外壳那头断开了")

    def _write(self):
        while (line := self._outbox.get()) is not None:
            data = memoryview(line.encode("utf-8", "replace") + b"\n")
            try:
                while data:
                    data = data[os.write(self._out, data[:self.CHUNK]):]
            except OSError:
                self._gone("发不过去了")
                return
