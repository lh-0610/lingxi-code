"""顶替外壳要起的后台（scripts/live_page.py 用）：把外壳说的话原样转给测试进程，测试进程说的原样转回来。真正的窗口在测试进程里。"""
import os
import socket
import sys
import threading

s = socket.create_connection(("127.0.0.1", int(os.environ["LX_RELAY"])))
s.sendall((" ".join(sys.argv[1:]) + "\n").encode())


def back():
    while data := s.recv(1 << 16):
        while data:
            data = data[os.write(1, data):]
    os._exit(0)


threading.Thread(target=back, daemon=True).start()
while chunk := os.read(0, 1 << 16):
    s.sendall(chunk)
