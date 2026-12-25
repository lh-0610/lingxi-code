"""把文件整个换成新内容（tools_edit._put_bytes）：写不成的时候，用户原来的文件必须还在。"""
import os
import sys

import pytest

import src.tools as tools
from src import tools_edit as E
from test_tools_fs import _no_real_models, bound, workspace  # noqa: F401


@pytest.mark.parametrize("before, after", [(b"abcdef", b"xy"), (b"ab", b"x" * 200_000), (b"", b"x"), (b"x", b"")], ids=["短了", "长了", "从空的", "到空的"])
def test_longer_shorter_and_empty(tmp_path, before, after):
    p = tmp_path / "a.bin"
    p.write_bytes(before)
    E._put_bytes(str(p), after, before)
    assert p.read_bytes() == after


def test_a_file_that_is_not_there_yet(tmp_path):
    E._put_bytes(str(tmp_path / "a"), b"1", None)
    assert (tmp_path / "a").read_bytes() == b"1"


def test_what_the_file_is_linked_to_stays(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"1")
    os.link(a, b)
    E._put_bytes(str(a), b"22", b"1")
    assert b.read_bytes() == b"22", "没有换成另一个文件"


@pytest.mark.skipif(sys.platform != "win32", reason="按字节锁是 Windows 的")
def test_a_locked_file_is_not_emptied(workspace):  # noqa: F811
    """同步盘、杀毒按字节锁着：以前先清空再写，写不成，原来的 PDF 变成 0 字节。"""
    import msvcrt
    p = workspace / "a.txt"
    p.write_bytes("原来的内容\n".encode() * 100)
    before = p.read_bytes()
    with open(p, "r+b") as held:
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, len(before) + 10)
        ok, said = E._locked_write("write_file", str(p), before, "新的", "写入")
        held.seek(0)
        msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, len(before) + 10)
    assert not ok and "写入失败" in said and p.read_bytes() == before
    assert tools.write_file.invoke({"path": "a.txt", "content": "新的"}).startswith(("已", "✅", "成功", "写入")) and p.read_text(encoding="utf-8") == "新的"


def test_running_out_of_room_half_way(workspace, monkeypatch):  # noqa: F811
    """磁盘写满：前半截已经盖上去了，把原来的放回去。"""
    import builtins
    p = workspace / "a.bin"
    p.write_bytes(b"old" * 10)
    real = builtins.open
    left = [4]

    class Full:
        def __init__(self, f):
            self.f = f

        def write(self, data):
            if len(data) == 60 or left[0] < 4:             # 新内容：写进去 4 个字节就满了
                if left[0] <= 0 and len(data) != 30:
                    raise OSError(28, "磁盘满了")
                if len(data) != 30:
                    n = self.f.write(bytes(data[:4]))
                    left[0] = 0
                    return n
            return self.f.write(data)

        def __getattr__(self, name):
            return getattr(self.f, name)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()
    monkeypatch.setattr(builtins, "open", lambda f, mode="r", *a, **k: Full(real(f, mode, *a, **k)) if mode == "r+b" and str(f) == str(p) else real(f, mode, *a, **k))
    ok, said = E._locked_write("write_file", str(p), b"old" * 10, "", "写入", new_bytes=b"n" * 60)
    assert not ok and "文件没有动" in said and "磁盘满了" in said and p.read_bytes() == b"old" * 10
