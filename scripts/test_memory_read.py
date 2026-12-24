"""会话文件按字节读（memory.read_session_file）：快，读出来的和原来一字不差，坏文件照旧报错。"""
import json

import pytest

from src import memory


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_it_reads_the_same_thing(tmp_path, newline):
    data = {"messages": [{"type": "human", "content": "第一行\r\n第二行\n😀\u2028\t"}], "progress": {"n": 1.5, "x": None}}
    path = tmp_path / "s.json"
    with open(path, "w", encoding="utf-8", newline=newline) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    with open(path, encoding="utf-8") as f:
        assert memory.read_session_file(path) == json.load(f) == data


@pytest.mark.parametrize("raw", [b"", b"{", "\u4f60".encode("gbk"), b'{"a": "\xff"}'])
def test_a_broken_file_is_still_an_error(tmp_path, raw):
    """读不懂就得报错：当成空的放过去，下一次保存会把原来的内容盖掉。"""
    path = tmp_path / "s.json"
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        memory.read_session_file(path)
    with pytest.raises(memory.SessionUnreadableError):
        memory._read_existing_session(str(path))
