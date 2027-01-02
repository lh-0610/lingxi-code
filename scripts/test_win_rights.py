"""模型跑的命令不带管理员权限（src/win_rights.py）。真起进程，都是无害的命令；灵犀自己没带管理员权限时，要真去掉的那些跳过。"""
import csv
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from src import config, headless, permission_modes as pm, session, state, tools_exec, unattended, win_rights as wr
from src.control import card_view, cards
from test_tools_fs import workspace  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 有这回事")
real = pytest.mark.skipif(not wr.elevated(), reason="这次没带管理员权限，没什么可去的")
SYSTEM = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
WHO = [os.path.join(SYSTEM, "whoami.exe"), "/groups", "/fo", "csv", "/nh"]
QUIET = dict(capture_output=True, stdin=subprocess.DEVNULL)


def groups(raw):
    """编号 → 是什么份。"""
    return {row[2]: row[3] for row in csv.reader(raw.decode("gbk", "replace").splitlines())}


# ── 权限真的没了，别的都照旧 ──

@real
def test_the_administrator_part_is_gone():
    got = groups(wr.run(WHO, **QUIET).stdout)
    assert wr.USER_LEVEL in got and "S-1-16-12288" not in got and got[wr.ADMINS] != groups(subprocess.run(WHO, **QUIET).stdout)[wr.ADMINS]
    left = wr.run([os.path.join(SYSTEM, "whoami.exe"), "/priv", "/fo", "csv", "/nh"], **QUIET).stdout.decode("gbk", "replace")
    assert "SeChangeNotifyPrivilege" in left and not [p for p in ("SeDebugPrivilege", "SeTakeOwnershipPrivilege", "SeBackupPrivilege", "SeRestorePrivilege", "SeLoadDriverPrivilege", "SeImpersonatePrivilege") if p in left]


@real
def test_its_children_have_none_either(tmp_path):
    inner = f"import subprocess; print(subprocess.run({WHO!r}, capture_output=True, stdin=subprocess.DEVNULL).stdout.decode('gbk', 'replace'))"
    assert wr.USER_LEVEL in wr.run([sys.executable, "-c", inner], env={**os.environ, "PYTHONIOENCODING": "utf-8"}, text=True, encoding="utf-8", **QUIET).stdout


@real
def test_it_can_stop_what_it_started():
    """默认权限不改的话，新起的进程只给管理员：命令连自己起的子进程都结束不了（开发服务器、测试工具常这么干）。"""
    code = ("import os, subprocess, sys\np = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], stdin=subprocess.DEVNULL)\n"
            "os.kill(p.pid, 9)\nprint('停了', p.wait(10))")
    out = wr.run([sys.executable, "-c", code], env={**os.environ, "PYTHONUTF8": "1"}, text=True, encoding="utf-8", **QUIET)
    assert out.stdout.startswith("停了"), out.stderr
    # 上面那样在这台电脑上不改也行（原来的默认权限里就有用户自己）；「以管理员身份运行」的不是这样，所以直接看写进去的是谁
    import ctypes
    acl = ctypes.cast(wr._info(wr._token(), 6), ctypes.POINTER(ctypes.c_void_p))[0]
    who, at = [], acl + 8
    for _ in range(ctypes.c_uint16.from_address(acl + 4).value):
        text = ctypes.c_wchar_p()
        assert wr._a.ConvertSidToStringSidW(at + 8, ctypes.byref(text))
        who.append(text.value)
        at += ctypes.c_uint16.from_address(at + 2).value
    assert sorted(who)[0] == "S-1-5-18" and len(who) == 2 and sorted(who)[1].startswith("S-1-5-21-")


@real
def test_your_own_files_still_work(tmp_path):
    """灵犀（管理员）建的文件它改得了、删得了；它建的灵犀也动得了。"""
    for name in ("改.txt", "删.txt"):
        (tmp_path / name).write_text("原来的", encoding="utf-8")
    done = wr.run("echo new> 改.txt & del 删.txt & mkdir d & echo 1> d\\它建的.txt", shell=True, cwd=tmp_path, **QUIET)
    assert done.returncode == 0 and (tmp_path / "改.txt").read_text().strip() == "new" and not (tmp_path / "删.txt").exists()
    (tmp_path / "d" / "它建的.txt").write_text("2")
    (tmp_path / "d" / "它建的.txt").unlink()


def test_everything_else_is_like_subprocess(tmp_path):
    env = {**os.environ, "甲": "一 b", "PYTHONUTF8": "1"}
    code = "import os, sys; print(sys.argv[1:], os.environ['甲'], os.getcwd()); sys.stderr.write(sys.stdin.read()[::-1]); sys.exit(7)"
    for args, how in (([sys.executable, "-c", code, 'a "b"', "中 文", ""], {}), (subprocess.list2cmdline([sys.executable, "-c", code, "x"]) + " | findstr /v 没有", {"shell": True})):
        kw = dict(cwd=tmp_path, env=env, input="abc", capture_output=True, text=True, encoding="utf-8", **how)
        ours, theirs = wr.run(args, **kw), subprocess.run(args, **kw)
        assert (ours.returncode, ours.stdout, ours.stderr) == (theirs.returncode, theirs.stdout, theirs.stderr) and ours.stdout
    with pytest.raises(FileNotFoundError):
        wr.run(["没有这个程序.exe"], **QUIET)
    with pytest.raises(NotADirectoryError):
        wr.run(["cmd", "/c", "exit"], cwd=tmp_path / "没有", **QUIET)
    with pytest.raises(subprocess.TimeoutExpired):
        wr.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=.5, **QUIET)
    with pytest.raises(subprocess.CalledProcessError):
        wr.run(["cmd", "/c", "exit 3"], check=True, **QUIET)


@real
def test_pipes_do_not_leak_into_programs_started_at_the_same_time(tmp_path):
    """一个长跑的同时在起，另一个的输出管道要是漏给它，就等不到结尾。"""
    slow, got = [], []
    starter = threading.Thread(target=lambda: slow.extend(wr.popen([sys.executable, "-c", "import time; time.sleep(8)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL) for _ in range(6)))
    start = time.monotonic()
    workers = [threading.Thread(target=lambda i=i: got.append(wr.run([sys.executable, "-c", f"print({i})"], text=True, **QUIET).stdout.strip())) for i in range(12)]
    for t in (starter, *workers):
        t.start()
    for t in (starter, *workers):
        t.join(20)
    try:
        assert sorted(got, key=int) == [str(i) for i in range(12)] and time.monotonic() - start < 7
    finally:
        for p in slow:
            p.kill()
            p.wait()


@real
def test_what_subprocess_refuses_is_refused(tmp_path):
    """不拦空字符的话会从那里截断：跑的就不是确认卡上那条了。"""
    for bad in (dict(args="echo 1\0 && echo 2", shell=True), dict(args=["cmd", "/c", "exit"], cwd="a\0b"), dict(args="exit", shell=True, env={"A": "1\0B=2"}),
                dict(args="exit", shell=True, env={"A=B": "1"}), dict(args="exit", shell=True, env={"": "1"}), dict(args="exit", shell=True, env={"A": 1})):
        args = bad.pop("args")
        for how in (wr.run, subprocess.run):
            with pytest.raises((ValueError, TypeError, OSError)):
                how(args, **bad, **QUIET)
    env = {**os.environ, "Abc_X": "先", "ABC_x": "后", "SystemRoot": os.environ["SystemRoot"]}
    show = [sys.executable, "-c", "import os; print(os.environ['ABC_X'].encode())"]
    assert wr.run(show, env=env, **QUIET).stdout == subprocess.run(show, env=env, **QUIET).stdout


def test_no_window_flashes(monkeypatch):
    """窗口程序起控制台程序会闪黑框：win_subprocess 补的那一下对它也管用。"""
    from src import win_subprocess
    monkeypatch.setattr(win_subprocess, "_has_console", lambda: False)
    monkeypatch.setattr(wr, "dropping", lambda: True)
    seen = []
    monkeypatch.setattr(wr._Api, "CreateProcess", staticmethod(lambda *a: seen.append(a[5]) or (_ for _ in ()).throw(OSError("只看参数"))))
    win_subprocess.install()
    try:
        with pytest.raises(OSError, match="只看参数"):
            wr.popen("dir", shell=True)
    finally:
        win_subprocess.uninstall()
    assert seen[0] & subprocess.CREATE_NO_WINDOW


# ── 什么时候去 ──

def test_only_when_there_is_something_to_drop(monkeypatch):
    monkeypatch.setattr(wr, "_elevated", lambda: False)
    assert not wr.dropping() and type(p := wr.popen(["cmd", "/c", "exit"], **{k: subprocess.DEVNULL for k in ("stdin", "stdout")})) is subprocess.Popen and p.wait() == 0
    monkeypatch.setattr(wr, "_elevated", lambda: True)
    monkeypatch.setattr(config, "COMMANDS_DROP_ADMIN", False)
    assert not wr.dropping()


def test_commands_still_run_when_it_cannot_be_dropped(monkeypatch, caplog):
    monkeypatch.setattr(wr, "_elevated", lambda: True)
    monkeypatch.setattr(wr, "_made", None)
    monkeypatch.setattr(wr, "_make", lambda: (_ for _ in ()).throw(OSError("不行")))
    assert not wr.dropping() and wr.run(["cmd", "/c", "exit 5"], **QUIET).returncode == 5 and "没能去掉管理员权限" in caplog.text


# ── 归管理员组的仓库 ──

@pytest.fixture
def repo(tmp_path, monkeypatch):
    """当它归管理员组。真的改归属要管理员权限，这里只换「归谁」的答案。"""
    top = tmp_path / "仓库"
    (top / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "."], cwd=top, check=True, **QUIET)
    monkeypatch.setattr(wr, "dropping", lambda: True)
    monkeypatch.setattr(wr, "_owner", lambda path: wr.ADMINS if os.path.realpath(path) == os.path.realpath(top) else "S-1-5-21-1")
    return top


def test_only_this_repository_is_trusted(repo, tmp_path, monkeypatch):
    where = os.path.realpath(repo).replace("\\", "/")
    monkeypatch.setenv("LX_Test_Case", "x")
    whole = wr.git_env(None, repo)
    assert "GIT_CONFIG_VALUE_0" in whole and whole["PATH" if "PATH" in whole else "Path"] == os.environ["PATH"] and len(whole) >= len(os.environ), "要加的时候，原来那些一个不少"
    got = wr.git_env({"A": "1"}, repo / "src", repo, "", None)
    assert got == {"A": "1", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": where}
    more = wr.git_env({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "a.b"}, repo)
    assert (more["GIT_CONFIG_COUNT"], more["GIT_CONFIG_KEY_2"], more["GIT_CONFIG_KEY_0"]) == ("3", "safe.directory", "a.b"), "你自己设的接着算"
    assert wr.git_env({"GIT_CONFIG_COUNT": "乱写"}, repo) == {"GIT_CONFIG_COUNT": "乱写"} and wr.git_env({}, tmp_path) == {} and wr.git_env(None, tmp_path) is None
    out = subprocess.run(["git", "config", "--get-all", "safe.directory"], cwd=repo, env={**os.environ, **got}, text=True, encoding="utf-8", **QUIET).stdout
    assert out.splitlines()[-1] == where


def test_its_worktrees_and_submodules_too(repo, tmp_path, monkeypatch):
    go = lambda *a, at=repo: subprocess.run(["git", "-c", "protocol.file.allow=always", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=at, check=True, **QUIET)  # noqa: E731
    lib = tmp_path / "lib"
    lib.mkdir()
    go("init", "-q", ".", at=lib)
    go("commit", "-qm", "x", "--allow-empty", at=lib)
    go("submodule", "add", "-q", str(lib), "带的 库")
    go("commit", "-qm", "x")
    go("worktree", "add", "-q", str(tmp_path / "另一份"))
    monkeypatch.setattr(wr, "_owner", lambda path: wr.ADMINS)
    trusted = lambda at: {os.path.basename(v) for k, v in wr.git_env({}, at).items() if k.startswith("GIT_CONFIG_VALUE")}  # noqa: E731
    assert trusted(repo) == {"仓库", "另一份", "带的 库"} and {"仓库", "另一份"} <= trusted(tmp_path / "另一份") and trusted(repo / "带的 库") == {"带的 库"}


def test_broken_and_strange_repositories(repo, tmp_path, monkeypatch):
    """每条命令之前都要算一遍：坏文件不能让命令跑不了，别人写的路径不能去碰，也不能算半天。"""
    monkeypatch.setattr(wr, "_owner", lambda path: wr.ADMINS)
    touched, real = [], os.path.exists
    monkeypatch.setattr(wr.os.path, "exists", lambda p: touched.append(str(p)) or real(p))
    trusted = lambda at: {v for k, v in (wr.git_env({}, at) or {}).items() if k.startswith("GIT_CONFIG_VALUE")}  # noqa: E731
    top, other = os.path.realpath(repo).replace("\\", "/"), tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    drive = os.path.splitdrive(str(other))[0]
    (repo / ".gitmodules").write_text("\n".join(f"\tpath = {p}" for p in ("//some-host/share/x", r"\\some-host\share\y", "../other", str(other), f"{drive}/", ".", "", "..")), encoding="utf-8")
    (repo / ".git" / "worktrees" / "w").mkdir(parents=True)
    (repo / ".git" / "worktrees" / "w" / "gitdir").write_text("//some-host/share/w/.git\n")
    assert trusted(repo) == {top} and not [p for p in touched if "some-host" in p]
    (repo / ".gitmodules").write_text("\n" * 190_000, encoding="utf-8")
    start = time.monotonic()
    assert trusted(repo) == {top} and time.monotonic() - start < 1
    for junk in (b"\0" * 60, b"gitdir: //some-host/share/.git", b"gitdir: \0\0", b"gitdir: D:/no/such", b"\xff\xfe", b""):
        bad = tmp_path / "坏的"
        bad.mkdir(exist_ok=True)
        (bad / ".git").write_bytes(junk)
        assert trusted(bad) == {os.path.realpath(bad).replace("\\", "/")}, junk
    assert not [p for p in touched if "some-host" in p]
    monkeypatch.setattr(wr, "_repo", lambda f: (_ for _ in ()).throw(ValueError("embedded null character")))
    assert wr.git_env({"A": "1"}, repo) == {"A": "1"} and wr.git_env(None, repo) is None


# ── UAC 开着、「以管理员身份运行」的电脑：新建的东西默认归管理员组 ──

@pytest.fixture
def owned_by_administrators():
    """把这个进程「新建的东西默认归谁」换成管理员组，用完换回来。关了 UAC 的电脑上归用户自己，不这样试不出来。"""
    import ctypes
    from ctypes import wintypes
    token = wr._own_token()
    before = wr._info(token, 4)
    admins = wr._sid(wr.ADMINS)
    wr._ok(wr._a.SetTokenInformation(token, 4, ctypes.byref(ctypes.c_void_p(admins.value)), 8))
    try:
        yield
    finally:
        wr._ok(wr._a.SetTokenInformation(token, 4, before, 8))
        wr._k.LocalFree(admins)
        wr._k.CloseHandle(wintypes.HANDLE(token.value))


@real
def test_folders_made_for_others_can_be_entered(owned_by_administrators):
    import tempfile
    theirs = tempfile.mkdtemp(prefix="lingxi_t_")
    try:
        assert wr._owner(theirs) == wr.ADMINS
        if sys.version_info >= (3, 13):
            assert wr.run(f'echo 1> "{theirs}\\x"', shell=True, **QUIET).returncode, "这样建的进不去，才需要 workdir"
    finally:
        __import__("shutil").rmtree(theirs)
    with wr.workdir("lingxi_t_") as ours:
        assert wr._owner(ours) == wr.ADMINS and wr.run("echo 1> x", shell=True, cwd=ours, **QUIET).returncode == 0
    assert not os.path.exists(ours)


@real
def test_sub_agents_notebooks_and_tests_there(owned_by_administrators, tmp_path):
    from src import notebook_run, worktree as wt
    with wr.workdir("lingxi_t_") as top:
        go = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=top, check=True, **QUIET)  # noqa: E731
        go("init", "-q", ".")
        with open(os.path.join(top, "a.txt"), "w") as f:
            f.write("1\n")
        go("add", "-A")
        go("commit", "-qm", "x")
        path = os.path.join(top, "另一份")
        go("worktree", "add", "-q", path)
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=top, text=True, **QUIET).stdout.strip()
        with open(os.path.join(path, "新的.txt"), "w") as f:
            f.write("2\n")
        assert "新的.txt" in str(wt._worktree_changes(path, base))
        [cell], why = notebook_run._execute(sys.executable, [{"cell": 1, "source": "print(6 * 7)"}], top, 60)
        assert not why and "42" in json.dumps(cell)


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows")
def test_hooks_see_names_as_they_were_written(tmp_path):
    """git 的钩子是 sh 写的，分大小写：$http_proxy 变成 HTTP_PROXY 就空了。"""
    code = ("import os, sys; sys.path.insert(0, os.getcwd())\nfrom src import win_rights as w\nprint(sorted(k for k in w._as_it_is() if k.lower() == 'lx_mixed'), w._as_it_is()['Lx_Mixed'], len(w._as_it_is()) >= len(os.environ))\n"
            "assert w.git_env(None, os.getcwd()) is None or w.dropping()")
    env = {**os.environ, "Lx_Mixed": "一 =2", "LINGXI_DATA_DIR": str(tmp_path), "LINGXI_LOG_DIR": str(tmp_path), "LINGXI_CONFIG_PATH": str(tmp_path / "c.json"), "PYTHONUTF8": "1"}
    out = subprocess.run([sys.executable, "-c", code], env=env, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), text=True, encoding="utf-8", **QUIET)
    assert out.stdout.strip() == "['Lx_Mixed'] 一 =2 True", out.stderr


def test_old_pytest_folders_of_the_administrators(monkeypatch, tmp_path):
    """以前带着管理员权限跑测试留下的临时文件夹，去掉以后进不去：换一个。"""
    monkeypatch.setattr(wr.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(wr, "dropping", lambda: True)
    monkeypatch.setattr(wr, "_owner", lambda path: wr.ADMINS if "pytest-of-" in path else "")
    monkeypatch.delenv("PYTEST_DEBUG_TEMPROOT", raising=False)
    got = wr.env_for({"A": "1"})
    assert got["A"] == "1" and os.path.isdir(got["PYTEST_DEBUG_TEMPROOT"]) and wr.env_for(None)["PYTEST_DEBUG_TEMPROOT"] == got["PYTEST_DEBUG_TEMPROOT"]
    assert wr.env_for({"PYTEST_DEBUG_TEMPROOT": "你自己的"}) == {"PYTEST_DEBUG_TEMPROOT": "你自己的"}
    monkeypatch.setattr(wr, "_owner", lambda path: "S-1-5-21-1")
    assert wr.env_for({}) == {} and wr.env_for(None) is None


def test_your_own_repository_needs_nothing(repo, monkeypatch):
    monkeypatch.setattr(wr, "_owner", lambda path: "S-1-5-21-1-2-3-1001")
    assert wr.git_env({}, repo) == {}
    monkeypatch.setattr(wr, "_owner", lambda path: wr.ADMINS)
    monkeypatch.setattr(wr, "dropping", lambda: False)
    assert wr.git_env({}, repo) == {}


@real
def test_git_works_in_a_repository_of_the_administrators(tmp_path, tmp_path_factory):
    """真的改成归管理员组。"""
    subprocess.run("git init -q . && echo a> a.txt && git add -A && git -c user.name=t -c user.email=t@t commit -qm x", shell=True, cwd=tmp_path, check=True, **QUIET)
    # pytest 建的文件夹只给管理员和归谁的那个：换了归属，用户自己就进不去了，先把他加上
    for how in (["/grant", f"{os.environ['USERNAME']}:(OI)(CI)F"], ["/setowner", f"*{wr.ADMINS}"]):
        subprocess.run(["icacls", str(tmp_path), *how, "/T", "/Q"], check=True, **QUIET)
    # 不看这台机器自己的 git 设置：GitHub 的运行机给整台机器写了 safe.directory=*（什么仓库都信），
    # 带着它 git 本来就不拦，下面两句一句不成立、一句白过（2026-12-29、2027-01-02 两次 CI 都是 0 == 128）
    nothing = tmp_path_factory.mktemp("gitconfig") / "empty"
    nothing.write_text("", encoding="utf-8")
    plain = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(nothing)}
    bare = wr.run(["git", "status", "--short"], cwd=tmp_path, env=plain, **QUIET)
    assert bare.returncode == 128 and b"dubious ownership" in bare.stderr
    assert wr._owner(str(tmp_path)) == wr.ADMINS
    assert wr.run(["git", "status", "--short"], cwd=tmp_path, env=wr.git_env(plain, tmp_path), **QUIET).returncode == 0


# ── 模型用的那几个工具 ──

class Ui:
    def __init__(self, allow=True):
        self.allow, self.asked, self.shown = allow, [], []

    def confirm_command(self, command, kind=pm.KIND_COMMAND, **more):
        self.asked.append((command, kind))
        return self.allow, ""

    def show_message(self, *a, **k):
        self.shown.append(a)


@pytest.fixture
def ui(workspace, monkeypatch):  # noqa: F811
    made = Ui()
    monkeypatch.setattr(state, "ui_ref", made, raising=False)
    return made


def run(command, **more):
    return tools_exec.run_command.invoke({"command": command, **more})


LEVEL = subprocess.list2cmdline(WHO) + " | findstr S-1-16"


@real
def test_run_command_front_and_back(ui):
    assert wr.USER_LEVEL in run(LEVEL) and [k for _c, k in ui.asked] == [pm.KIND_COMMAND]
    bg = run(LEVEL, background=True).split("[", 1)[1].split("]", 1)[0]
    end = time.monotonic() + 15
    while time.monotonic() < end and wr.USER_LEVEL not in (out := tools_exec.read_background_output.invoke({"bg_id": bg})):
        time.sleep(.1)
    assert wr.USER_LEVEL in out


@real
def test_asking_for_administrator_rights(ui):
    out = run(LEVEL, admin=True)
    assert "S-1-16-12288" in out and "用管理员权限跑的" in out and ui.asked == [(LEVEL, pm.KIND_ADMIN)]
    ui.allow = False
    assert "已拒绝" in run(LEVEL, admin=True)


def test_nobody_to_ask_means_no(workspace, monkeypatch):  # noqa: F811
    """子 Agent、放开了确认的无界面运行：没有人当面点，就不给。"""
    monkeypatch.setattr(wr, "elevated", lambda: True)
    monkeypatch.setattr(state, "ui_ref", None, raising=False)
    monkeypatch.setattr(state, "headless_auto_approve", True, raising=False)
    assert "没有人能点" in run("echo 1> 跑了.txt", admin=True)
    monkeypatch.setattr(session.current_session(), "is_subagent", True)
    assert "主 Agent" in run("echo 1> 跑了.txt", admin=True)
    assert not os.path.exists(os.path.join(tools_exec._project_cwd(), "跑了.txt"))


def test_lingxi_has_none_to_give(ui, monkeypatch):
    monkeypatch.setattr(wr, "elevated", lambda: False)
    assert "给不了" in run("echo 1", admin=True) and ui.asked == []


def test_one_yes_is_for_one_run(ui, monkeypatch):
    """留在后台的还能接着往里打字，那就不是「只管这一次」了。"""
    monkeypatch.setattr(wr, "elevated", lambda: True)
    for more in ({}, {"interactive": True}):
        assert "只能在前台" in run("cmd", admin=True, background=True, **more)
    assert ui.asked == []


def test_it_asks_even_when_the_rights_could_not_be_dropped(ui, monkeypatch):
    monkeypatch.setattr(wr, "elevated", lambda: True)
    monkeypatch.setattr(wr, "_made", False)
    run("echo 1", admin=True)
    assert ui.asked == [("echo 1", pm.KIND_ADMIN)]


def test_switched_off_in_settings_it_is_an_ordinary_command(ui, monkeypatch):
    monkeypatch.setattr(wr, "elevated", lambda: True)
    monkeypatch.setattr(config, "COMMANDS_DROP_ADMIN", False)
    out = run("echo 1", admin=True)
    assert "用管理员权限跑的" not in out and ui.asked == [("echo 1", pm.KIND_COMMAND)]


@pytest.mark.parametrize("said, hint", [("拒绝访问。", True), ("请求的操作需要提升。", True), ("Error: EPERM: operation not permitted", True), ("PermissionError: [WinError 5]", True),
                                        ("对路径“C:\\x”的访问被拒绝。", True), ("Access to the path 'C:\\x' is denied.", True), ("你没有足够的权限执行此操作。", True), ("[WinError 1314] 客户端没有所需的特权", True),
                                        ("对路径“C:\\x”的访问被\r\n拒绝。", True), ("访问被拒\r\n  绝", True), ("Access to the path 'C:\\x' is\r\n denied.", True), ("Permission denied, please try again.", False),
                                        ("FSUTIL 实用程序要求你具有管理权限。", True), ("This must be run as administrator", True),
                                        ("bash: x: Permission denied", True), ("git@github.com: Permission denied (publickey).", False), ("remote: Permission to a/b.git denied to c.", False), ("ERROR: Permission denied to a/b", False),
                                        ("SyntaxError", False), ("WinError 50", False), ("", False)])
def test_the_hint_about_rights(monkeypatch, said, hint):
    monkeypatch.setattr(wr, "dropping", lambda: True)
    assert bool(wr.denied_note(said)) is hint
    start = time.monotonic()
    assert wr.denied_note("x" * 900_000 + "拒绝访问") and not wr.denied_note("Access to " * 90_000) and time.monotonic() - start < 3
    monkeypatch.setattr(wr, "dropping", lambda: False)
    assert wr.denied_note(said) == ""


@pytest.mark.parametrize("gap", [" ", "\t", " \t"])
def test_a_long_run_of_blanks_does_not_freeze_the_hint(monkeypatch, gap):
    """进度条、对齐用的一长串空格：把折开的行接起来那一步以前用 `[ \\t]*\\n` 这种开头没锚住的正则，没有换行的空白按长度的平方回溯——
    re 跑的时候整个程序都停着，停止也按不动。6 万个以前要半分钟：量得出来，又不至于把测试卡死。"""
    monkeypatch.setattr(wr, "dropping", lambda: True)
    blank = (gap * 60_000)[:60_000]
    start = time.monotonic()
    assert not wr.denied_note("x" + blank + "y")
    assert wr.denied_note("对路径的访问被" + blank + "\r\n" + blank + "拒绝。")
    assert time.monotonic() - start < 3


@real
def test_the_hint_only_comes_with_a_failure(ui):
    assert "admin=True" in run("echo 拒绝访问 & exit 1") and "admin=True" not in run("echo 拒绝访问 & exit 0")
    long = 'python -c "print(\'x\' * 80_000); print(\'拒绝访问\'); raise SystemExit(1)"'
    out = run(long)
    assert "已截断" in out and "admin=True" in out, "最后才说的，截断以后也认得出"


@real
def test_tests_checks_notebooks_and_git_hooks_too(ui, monkeypatch):
    """会跑项目里代码的几处：跑测试、检查命令、笔记本、提交时的钩子。"""
    from src import notebook_run, static_checks, tools_check, tools_git, tools_git_remote
    root = tools_exec._project_cwd()
    assert wr.USER_LEVEL in tools_check._run_test_process(WHO, cwd=root, env=dict(os.environ), timeout=30).stdout
    assert wr.USER_LEVEL in tools_check._run_check_subprocess(LEVEL + " & exit 1", root, True, "x")[0]
    checker = static_checks.Checker(name="x", argv=["cmd", "/c", LEVEL + " & exit 1"], cwd=root, **{f.name: True for f in __import__("dataclasses").fields(static_checks.Checker) if f.name == "per_file"})
    assert wr.USER_LEVEL in static_checks.run(checker, os.path.join(root, "a"), [], root).issues
    [cell], why = notebook_run._execute(sys.executable, [{"cell": 1, "source": f"import subprocess; print(subprocess.run({WHO!r}, capture_output=True).stdout.decode('gbk', 'replace'))"}], root, 60)
    assert not why and wr.USER_LEVEL in json.dumps(cell)
    assert wr.USER_LEVEL in tools_git_remote._run(WHO, root, 30)[1]
    assert wr.USER_LEVEL in wr.git(WHO, cwd=root, **QUIET).stdout.decode("gbk", "replace")
    from src import hooks
    assert wr.USER_LEVEL in hooks.run_hook(hooks.Hook("Stop", LEVEL), cwd=root).output
    subprocess.run("git init -q . && git config user.name t && git config user.email t@t && echo a> a.txt && git add -A", shell=True, cwd=root, check=True, **QUIET)
    with open(os.path.join(root, ".git", "hooks", "pre-commit"), "w", newline="\n") as f:
        f.write("#!/bin/sh\n" + " ".join(p.replace("\\", "/") if i == 0 else "/" + p if p.startswith("/") else p for i, p in enumerate(WHO)) + " > level.txt\n")
    tools_git.git_commit.invoke({"message": "test: 看钩子的权限"})
    with open(os.path.join(root, "level.txt"), "rb") as f:
        assert wr.USER_LEVEL in f.read().decode("gbk", "replace")


# ── 确认：什么模式都问，不能记住 ──

@pytest.mark.parametrize("mode", ["manual", "accept_edits", "auto", "bypass"])
def test_every_mode_asks(mode, monkeypatch):
    sess = session.Session()
    pm.apply(sess, mode)
    sess.command_prefix_allowlist = {"winget"}
    chk = pm.check_command(sess, "winget install x", kind=pm.KIND_ADMIN)
    assert not chk.allowed and chk.remember_key == ""
    assert pm.check_command(sess, "rmdir /s /q x", kind=pm.KIND_ADMIN).destructive


def test_the_card_says_so():
    card = type("C", (), {"args": ("winget install x",), "holder": {"kind": pm.KIND_ADMIN, "destructive": False, "remember_key": "", "cwd": "D:/x"}})
    drawn = card_view._command(card)
    assert "管理员" in drawn["title"] and drawn["badge"] == "管理员权限" and drawn["danger"] and drawn["shell"] and [b["key"] for b in drawn["buttons"]] == ["allow", "deny"]
    del card.holder["remember_key"]
    assert card_view.remember_target("command", card.args, card.holder) is None
    card.holder["destructive"] = True
    assert "管理员" in card_view._command(card)["title"] and card_view._command(card)["badge"] == "危险操作"


def test_where_nobody_watches_it_is_refused(monkeypatch):
    sess = session.Session()
    sess.unattended = {"access": "run", "denied": [], "wrote": set()}
    pm.apply(sess, "auto")
    allowed, said = unattended.command(sess, pm.check_command(sess, "net stop x", kind=pm.KIND_ADMIN), "net stop x", pm.KIND_ADMIN)
    monkeypatch.setattr(headless.CliUI, "emit", lambda self, event: None)
    page = headless.CliUI.__new__(headless.CliUI)
    page.denials = []
    assert "以管理员身份打开终端" in page._deny(headless.what_command("x", pm.KIND_ADMIN), "x", "bypass")[1] and "--mode" in page._deny("改文件", "x", "manual")[1]
    assert not allowed and "用管理员权限跑命令" in said and "用管理员权限跑命令" == headless.what_command("x", pm.KIND_ADMIN)
    assert cards._run_dir(pm.KIND_ADMIN) == cards._run_dir(pm.KIND_COMMAND)
