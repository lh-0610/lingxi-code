"""测试换一台机器、换一个终端也要能跑。本机上永远是过的两种写法，到了 CI（英文的 Windows，从 PowerShell 起）才挂，
而 CI 只手动触发、隔好些天才跑一次，每次都是攒了一堆才发现。这里把它们挪到本机每次全量都查。

**一、写中文没写编码。** 没写 encoding 的文本文件按系统自己的编码写：本机是中文系统，写得了；英文 Windows 是 cp1252，
一写中文就 UnicodeEncodeError（2026-12-25 三条、2026-12-29 又三条）。扫 scripts/ 和 src/ 里看得出来的那部分：

- `路径.write_text(带中文的字面量)`，没写 encoding；
- `open(路径, "w")` / `路径.open("w")`（文本、能写的模式）没写 encoding，随后写带中文的字面量
  —— `with … as f:` 块里的 `f.write(…)` / `f.writelines(…)` / `print(…, file=f)`，和 `open(…).write(…)`。

只认得出**字面量**：中文放在变量里再写的看不出来，那些还是得靠 CI。读的那一头（没写 encoding 去读 UTF-8 的中文）
也看不出来，同样归 CI。src/ 一起扫——产品代码这么写，在非中文系统上就是真的坏。

**二、测试建的文件夹，去掉管理员权限的命令进不去。** 带着管理员权限时新建的东西归「管理员组」，tmp_path 这类文件夹又只给
归谁的那个，灵犀去掉权限起的命令就进不去（2026-12-29 CI 上 607 条）。本机一直是过的，只因为从 Git Bash 起——它会把
「新文件归谁」改成用户本人。现在由 conftest 自己改（_new_files_are_mine），这里守着它真的起了作用。
"""
import ast
import os
import pathlib
import subprocess
import sys
import tempfile

import pytest

import conftest
from src import win_rights

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _has_non_ascii(node) -> bool:
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and not n.value.isascii() for n in ast.walk(node))


def _keyword(call, name):
    return next((k.value for k in call.keywords if k.arg == name), None)


def _name(call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _writes_in_system_encoding(call) -> bool:
    """这个 open 是不是「文本、能写、没写 encoding」。模式不是字面量的看不出来，不算。"""
    if _name(call) != "open" or _keyword(call, "encoding") is not None:
        return False
    at = 1 if isinstance(call.func, ast.Name) else 0        # 内置的 open(路径, 模式)；路径.open(模式)
    if len(call.args) > at + 2:                             # 编码按位置给了
        return False
    mode = _keyword(call, "mode") or (call.args[at] if len(call.args) > at else None)
    if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str) and mode.value):
        return False                                        # 没给模式就是只读
    return set(mode.value) <= set("rwaxt+") and bool(set(mode.value) & set("wax+"))


def _written(call, handle: str) -> bool:
    """这个调用是不是往 handle 这个名字里写了带中文的字面量。"""
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in ("write", "writelines") and getattr(func.value, "id", None) == handle:
        return any(_has_non_ascii(a) for a in call.args)
    if _name(call) == "print" and getattr(_keyword(call, "file"), "id", None) == handle:
        return any(_has_non_ascii(a) for a in call.args)
    return False


def unsafe_writes(source: str) -> list:
    """源码里「按系统自己的编码写中文字面量」的行号。"""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name, onto = node.func.attr, node.func.value
            if name == "write_text" and _keyword(node, "encoding") is None and len(node.args) == 1 and _has_non_ascii(node.args[0]):
                found.append(node.lineno)
            elif name in ("write", "writelines") and isinstance(onto, ast.Call) and _writes_in_system_encoding(onto) and any(_has_non_ascii(a) for a in node.args):
                found.append(node.lineno)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if isinstance(item.context_expr, ast.Call) and _writes_in_system_encoding(item.context_expr) and isinstance(item.optional_vars, ast.Name):
                    handle = item.optional_vars.id
                    found += [c.lineno for stmt in node.body for c in ast.walk(stmt) if isinstance(c, ast.Call) and _written(c, handle)]
    return sorted(set(found))


def test_nothing_writes_chinese_in_the_systems_own_encoding():
    bad = []
    for folder in ("scripts", "src"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            try:
                lines = unsafe_writes(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):       # 故意写坏的样例文件：跑不起来，也就写不了
                continue
            bad += [f"{path.relative_to(ROOT).as_posix()}:{line}" for line in lines]
    assert not bad, "这些地方没写 encoding 就往文件里写中文，英文系统上会 UnicodeEncodeError——加上 encoding=\"utf-8\"：\n" + "\n".join(bad)


@pytest.mark.parametrize("source, lines", [
    ('p.write_text("中文")', [1]),
    ('p.write_text("x")', []),                                              # 纯英文，哪种编码都写得了
    ('p.write_text("中文", encoding="utf-8")', []),
    ('p.write_text("中文", "utf-8")', []),                                  # 编码按位置给的
    ('p.write_text(f"{n} 个")', [1]),                                       # f 字符串里的中文
    ('p.write_text("\\n".join(["一", "二"]))', [1]),                        # 中文在里面一层
    ('p.write_bytes("中文".encode())', []),
    ('with open(p, "w") as f:\n    f.write("中文")', [2]),
    ('with open(p, "w") as f:\n    for n in range(3):\n        f.write("一行\\n" * 50)', [3]),   # 2026-12-29 扫出来的那种
    ('with open(p, "a") as f:\n    f.writelines(["一\\n"])', [2]),
    ('with open(p, "w") as f:\n    print("中文", file=f)', [2]),
    ('with open(p, mode="w") as f:\n    f.write("中文")', [2]),
    ('with open(p, "w", newline="\\n") as f:\n    f.write("中文")', [2]),
    ('with open(p, "w", encoding="utf-8") as f:\n    f.write("中文")', []),
    ('with open(p, "w", -1, "utf-8") as f:\n    f.write("中文")', []),      # 编码按位置给的
    ('with open(p, "w") as f:\n    f.write("x")', []),
    ('with open(p, "wb") as f:\n    f.write("中文".encode())', []),         # 字节，没有编码这回事
    ('with open(p) as f:\n    f.write("中文")', []),                        # 只读打开的
    ('with open(p, "r") as f:\n    f.write("中文")', []),
    ('with open(p, "w") as f:\n    other.write("中文")', []),               # 写的不是这个文件
    ('with p.open("w") as f:\n    f.write("中文")', [2]),
    ('with p.open("w", encoding="utf-8") as f:\n    f.write("中文")', []),
    ('with p.open() as f:\n    f.write("中文")', []),
    ('open(p, "w").write("中文")', [1]),
    ('open(p, "w").write("{")', []),
    ('open(p, "w", encoding="utf-8").write("中文")', []),
    ('os.open(p, "w").write("中文")', []),                                  # 不是打开文本文件的那个 open
])
def test_what_the_scan_takes_for_such_a_write(source, lines):
    assert unsafe_writes(source) == lines


# ── 二、测试建的文件夹归用户本人 ──

needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 有「归管理员组」这回事")


@needs_windows
def test_folders_made_here_belong_to_you_and_not_to_the_administrators(tmp_path):
    assert conftest.NEW_FILES_ARE_MINE, "没改成：带着管理员权限时，下面这些文件夹会归管理员组"
    made = tempfile.mkdtemp(prefix="lingxi_t_")
    try:
        owners = {what: win_rights._owner(str(path)) for what, path in (("tmp_path", tmp_path), ("mkdtemp", made), ("数据目录", os.environ["LINGXI_DATA_DIR"]))}
    finally:
        os.rmdir(made)
    assert all(owners.values()), owners
    assert win_rights.ADMINS not in owners.values(), f"归管理员组的，去掉管理员权限的命令进不去：{owners}"


@needs_windows
def test_a_command_without_admin_rights_gets_into_them(tmp_path):
    if not win_rights.dropping():
        pytest.skip("这台机器上灵犀没带管理员权限，命令和它是同一个身份")
    (tmp_path / "here.txt").write_text("x")
    done = win_rights.run("type here.txt & echo y> made.txt", shell=True, cwd=str(tmp_path), capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert (done.returncode, done.stdout.strip()) == (0, "x"), done
    assert (tmp_path / "made.txt").read_text().strip() == "y"
