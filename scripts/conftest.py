"""共用 fixtures，供 scripts/ 下各测试脚本使用。

使用方法：在测试脚本里加
    from conftest import project_dir, isolated_memory, ...
或直接 pytest scripts/test_xxx.py（pytest 会自动发现同目录 conftest）

**隔离是默认的，不靠每个用例自觉**：本文件在任何 src 模块被导入之前，用三个环境变量把
可写数据整体搬到临时目录——`LINGXI_DATA_DIR`（整个数据根，chat_memory 下的会话/索引/主题/
权限规则/RAG 索引/长期记忆全在内）、`LINGXI_LOG_DIR`（日志）、`LINGXI_CONFIG_PATH`（配置）。
src/paths.py 导入时读它们算出 APP_DIR / MEMORY_DIR / LOG_DIR / CONFIG_PATH，之后所有模块
拿到的就都是临时路径，漏开 isolated_memory 的用例也写不到用户真实数据。
防回归断言见 scripts/test_test_isolation.py。

isolated_memory 仍然有用：它在默认隔离之上再按用例换一层数据根（paths.set_data_dir），
适合需要"两个互不干扰的数据目录"或要断言具体落盘位置的用例。
"""
import importlib.abc
import os
import sys
import tempfile

import pytest

# 用例里有真杀进程的：崩了别在用户屏幕上弹「应用程序错误」，起的子进程也跟着继承
if sys.platform == "win32":
    import ctypes
    ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)


def _new_files_are_mine() -> bool:
    """这个进程往后新建的文件归用户本人，不归「管理员组」。改成了、或者本来就不用改，返回 True。

    带着管理员权限时（关了 UAC 的电脑、CI 的运行机），Windows 把新建的东西记在管理员组名下。tmp_path、tempfile.mkdtemp 建的
    文件夹又只给「归谁的那个」和管理员（Python 3.13 起 0o700 在 Windows 上算数），灵犀去掉管理员权限起的命令就进不去：
    真跑命令、跑 git、跑钩子的用例全报「当前目录无效」「Permission denied」。2026-12-29 CI 上 607 条就是这么挂的，
    本机从 PowerShell 跑也一样。以前在本机一直是过的，只因为是从 Git Bash 起的——它的运行库会把「新文件归谁」改成用户本人，
    起出来的 python 跟着继承。这里自己改，不靠从哪个终端起；必须在下面建临时文件夹之前。

    真用户的项目文件夹是平常建的（权限从上一层继承，用户本人进得去），所以这是测试自己的环境问题。产品自己建了交给命令用的
    临时文件夹另有办法（win_rights.workdir），那条路由 test_win_rights 把文件夹改到管理员组名下来测。
    """
    if sys.platform != "win32":
        return True
    from ctypes import wintypes as w
    k, a = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    k.GetCurrentProcess.restype = w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    a.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    a.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    a.SetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    token, size = w.HANDLE(), w.DWORD()
    if not a.OpenProcessToken(k.GetCurrentProcess(), 0x0008 | 0x0080, ctypes.byref(token)):       # 看、改默认值
        return False
    try:
        a.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))                               # TokenUser
        user = ctypes.create_string_buffer(size.value)
        if not a.GetTokenInformation(token, 1, user, size, ctypes.byref(size)):
            return False
        me = ctypes.c_void_p(ctypes.cast(user, ctypes.POINTER(ctypes.c_void_p))[0])
        return bool(a.SetTokenInformation(token, 4, ctypes.byref(me), ctypes.sizeof(me)))          # TokenOwner
    finally:
        k.CloseHandle(token)


NEW_FILES_ARE_MINE = _new_files_are_mine()


class _NoQt(importlib.abc.MetaPathFinder):
    """界面 2026-12-25 起不再有 Qt。开发机上多半还装着 PySide6：谁又用上了当场报错，不等到别人的机器上才发现。"""

    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in ("PySide6", "shiboken6"):
            raise ImportError(f"灵犀里不再有 Qt（{name}）")


sys.meta_path.insert(0, _NoQt())

# ── 测试隔离：必须在任何 src 模块被导入之前做（pytest 先加载本文件，再收集测试模块）──
# 1. 整个应用数据根搬进临时目录：src/paths.py 一导入就按 APP_DIR 拼死 MEMORY_DIR / MCP_DIR，
#    各模块再从里面取 chat_memory 下的文件。不拦的话，没用 isolated_memory 的用例直接写用户
#    真实数据——实测每跑一遍全量，test_file_panel 切主题就把用户的 theme_config.json 翻转一次，
#    test_rag_sidebar 刷新状态行就打开真实的 rag_index/chroma。
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="lingxi-test-data-")
os.environ["LINGXI_DATA_DIR"] = _TEST_DATA_DIR
os.makedirs(os.path.join(_TEST_DATA_DIR, "chat_memory"), exist_ok=True)

# 2. 日志写进临时目录：src/paths.py 一导入就把日志接到程序目录下的 logs/当天.log（还会清理
#    30 天前的旧日志），不拦的话每跑一遍测试，用户真实的日志里就混进一大串测试记录。
_TEST_LOG_DIR = tempfile.mkdtemp(prefix="lingxi-test-logs-")
os.environ["LINGXI_LOG_DIR"] = _TEST_LOG_DIR

# 3. 不读开发者本地 config.json：src/config.py 一导入就读 config.json 算出全部常量，测试
#    拿到的就是个人配置。直接读真实配置会让**测试结果随个人配置而变**——实测有人把 responses_models
#    留空，scripts/test_responses_model.py 就挂 6 个。指到一个不存在的临时路径后，config.py
#    的每个 _config.get(...) 都走代码里的默认值；需要特定配置的测试自己 monkeypatch 常量
#    （或像 test_settings_nested 那样把 CONFIG_PATH patch 到自己的临时文件）。
#    注意：不创建这个文件，paths.py 也只在未显式指定 LINGXI_CONFIG_PATH 时才从
#    config.example.json 复制（否则默认值会被示例配置顶掉）。
_TEST_CONFIG_DIR = tempfile.mkdtemp(prefix="lingxi-test-cfg-")
os.environ["LINGXI_CONFIG_PATH"] = os.path.join(_TEST_CONFIG_DIR, "config.json")

# 确保能 import src
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# 4. 不启动用户配置的 MCP 服务：src/agent.py 一导入就开后台线程，按真实 config.json 用 npx
#    把它们拉起来；各测试自己的 monkeypatch 晚于这个线程，两边抢先后。线程里是运行时才取
#    mcp_client.init_mcp，所以在这里先换掉就一定拿到空的。
import src.mcp_client as _mcp_client  # noqa: E402

# 原函数留一份：要测它的用例自己换掉读配置和起线程那两步再调
_mcp_client.real_init_mcp = _mcp_client.init_mcp
_mcp_client.init_mcp = lambda: []

# 用户机器上真的编辑器不许被测试找到、打开；要测的用例自己拿 real_find
import src.external_editor as _external_editor  # noqa: E402

_external_editor.real_find = _external_editor.find
_external_editor.find = lambda: None

# 也不许起用户机器上真的 Claude Code：MODEL_LIST 第一项就是它，忘了选模型的用例会一路跑到 `claude -p`
# （2026-12-26 查出来已经起过 6 次，好在都没登录上）。要测那条路的用例自己换 claude_code.subprocess.Popen。
# 同一天又漏了一回：起法换成 win_rights.popen，绕过了这里。所以哪条起法都拦，claude_code 用的那份再转到用例换得到的地方
import src.claude_code as _claude_code  # noqa: E402
import src.win_rights as _win_rights  # noqa: E402


def _is_claude(cmd) -> bool:
    first = cmd.split() if isinstance(cmd, str) else [str(c) for c in cmd]
    return bool(first) and os.path.basename(first[0].strip('"')).lower().split(".")[0] == "claude"


def _guarded(start):
    def go(cmd, *a, **k):
        if _is_claude(cmd):
            raise FileNotFoundError(f"测试里不起真的 Claude Code：{cmd[:1]}")
        return start(cmd, *a, **k)
    return go


_win_rights.popen, _win_rights.run = _guarded(_win_rights.popen), _guarded(_win_rights.run)


class _NoClaude:
    def __getattr__(self, name):
        import subprocess
        return getattr(subprocess, name)

    @staticmethod
    def Popen(cmd, *a, **k):
        import subprocess
        return _guarded(subprocess.Popen)(cmd, *a, **k)            # 用例换上的假 claude


class _ClaudeRights:
    def __getattr__(self, name):
        return getattr(_win_rights, name)

    @staticmethod
    def popen(cmd, *a, **k):
        return _claude_code.subprocess.Popen(cmd, *a, **k)


_claude_code.subprocess, _claude_code.win_rights = _NoClaude(), _ClaudeRights()

# 5. 测试大多不挂界面（state.ui_ref = None）。正常程序没有界面时一律拒绝改文件 / 跑命令
#    （fail-closed），测试是明确的无界面环境、自己在临时目录里，显式打开放行。
#    要测"没界面就拒绝"的用例自己 monkeypatch 回 False。
import src.state as _state  # noqa: E402

_state.headless_auto_approve = True


# 6. 不为了算公式启动真的 Excel / LibreOffice：写表格的工具会在弹确认卡之前先算公式，测试里一律当作两个都没装。
#    要测真算的用例自己换回 sheet_values.real_compute。
import src.sheet_values as _sheet_values  # noqa: E402

_sheet_values.real_compute = _sheet_values._compute
_sheet_values._compute = lambda data, formulas, dynamic, should_stop: ("", {}, {})


def pytest_unconfigure(config):
    """跑完关掉日志文件再删临时目录（Windows 上开着的文件删不掉）。"""
    import logging
    import shutil
    logging.shutdown()
    shutil.rmtree(_TEST_LOG_DIR, ignore_errors=True)
    shutil.rmtree(_TEST_CONFIG_DIR, ignore_errors=True)
    shutil.rmtree(_TEST_DATA_DIR, ignore_errors=True)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown():
    """每条用例（连同它的 fixture）收尾之后，把界面线程上挂着的零秒回调放完，不留给下一条。"""
    result = yield
    from src.loop import loop
    loop.spin_once()
    return result


@pytest.fixture(autouse=True)
def _fresh_active_session():
    """每个测试前给一个干净的 active session。

    会话级化后 active 是进程级单例，会话级字段（project/model_index/agent_mode/白名单等）
    会跨测试残留——比如上个测试设了 active.project，下个直接 monkeypatch state.current_project
    的测试就读不到（current_project() 优先会话级、非 _UNSET 不回退全局）。每测试 fresh active
    让这些字段回默认（project=_UNSET → 回退全局），测试间互不干扰。

    还要清线程绑定：bind_thread 是线程级的，pytest 全程同一主线程——若某测试（如直接调
    subagent.spawn，它会把调用线程绑到父会话）跑完没解绑，后续测试 current_session() 会串到
    残留会话。每测试前后 unbind 一次，保证 current_session() 干净回退 active。
    """
    from src import session as _session
    from src import state as _state
    from src import paths as _paths
    # 中和全局 current_project：import src.agent 时会 state.current_project = projects.get_current()
    # 把【开发者 app 里当前打开的项目】恢复进来（如手动切到别的项目测试）。不清的话，不自己设
    # current_project 的测试（如 test_related_files 依赖项目根=本仓库）会被串到那个项目而失败。
    _state.current_project = None
    # 清掉上个测试可能残留的"按用户数据根"线程本地上下文（多用户重构引入；线程本地跨测试不自动清）。
    _paths.set_data_dir(None)
    _session.unbind_thread()
    _session.set_active(_session.Session())
    # 浏览器的「哪个会话占着哪个标签」也是进程级的：浏览器跨测试共用，上个测试的会话还占着
    # 1 号标签的话，这个测试的新会话就动不了它（那是对的行为，但不是这个测试要测的）
    import sys
    tb = sys.modules.get("src.tools_browser")
    if tb is not None:
        tb._session_tabs.clear()
    yield
    _session.unbind_thread()
    _paths.set_data_dir(None)


@pytest.fixture(autouse=True)
def _restore_config_after_hot_reload():
    """测试里触发了设置热更新（设置对话框 _save、config.reload）的话，跑完把配置还原。

    热更新就地改的是 config 模块的常量和 models.MODEL_LIST，不还原的话下一个测试拿到的是
    上一个测试保存的配置（有没有模型、有没有 key 都跟着变）。没触发热更新的测试什么都不做。"""
    import src.config as _cfg
    before = {k: v for k, v in vars(_cfg).items() if k.isupper() or k == "_config"}
    yield
    if vars(_cfg).get("_config") is before["_config"]:
        return
    for k in [k for k in vars(_cfg) if k.isupper() and k not in before]:
        delattr(_cfg, k)
    for k, v in before.items():
        setattr(_cfg, k, v)
    from src import models, secret_mask
    models.refresh_model_list()
    secret_mask.refresh(_cfg._config)


@pytest.fixture(autouse=True)
def _isolated_permission_rules(tmp_path, monkeypatch):
    """持久化权限规则指到临时文件。

    不隔离的话：① 测试结果随开发者真实攒下的授权而变（他信任过 git，测试里"应该问"的用例
    就直接放行了）；② 测试里点"记住"会把规则写进真实数据，之后真人用灵犀时莫名其妙不问。
    """
    import src.paths as _paths
    monkeypatch.setattr(_paths, "permission_rules_file",
                        lambda: str(tmp_path / "permission_rules.json"))


@pytest.fixture(autouse=True)
def _no_agents_from_before():
    """派出去过的子 Agent 是进程级的记录：留到后面，「后台」那一页就多出几行。"""
    agents = sys.modules.get("src.agent_watch")
    if agents is not None:
        agents._all.clear()


@pytest.fixture()
def project_dir(tmp_path):
    """创建临时项目目录，并注入 state.current_project / state.ui_ref。

    用法：def test_xxx(project_dir): ...
    测试结束后自动恢复原 state。
    """
    from src import state
    from src import session as _session

    proj = tmp_path / "myproject"
    proj.mkdir()
    old_project = state.current_project
    old_ui = state.ui_ref
    state.current_project = str(proj)
    state.ui_ref = None  # 无 UI，写文件自动放行
    # _project_cwd 现在优先用【当前会话】锚定的 project（会话级），所以也把当前会话的
    # project 设成这个临时项目，否则会沿用上一个测试残留的 active.project。
    _sess = _session.get_active()
    old_sess_proj = _sess.project
    _sess.project = str(proj)

    yield proj

    state.current_project = old_project
    state.ui_ref = old_ui
    _sess.project = old_sess_proj


@pytest.fixture()
def isolated_memory(tmp_path):
    """把数据根重定向到 tmp_path，不污染真实数据。

    多用户重构后,路径走 paths.set_data_dir(<根>) 的线程本地上下文,
    chat_memory / index / projects / long_term_memory / role_config 全部跟着落到
    tmp_path/chat_memory 下——一处设置,无需再逐模块 patch 常量。

    用法：def test_xxx(isolated_memory): ...
    """
    import src.paths as _paths
    _paths.set_data_dir(str(tmp_path))
    mem_dir = tmp_path / "chat_memory"
    mem_dir.mkdir(exist_ok=True)
    yield mem_dir
    _paths.set_data_dir(None)


@pytest.fixture()
def sample_py_file(project_dir):
    """在 project_dir 下创建一个示例 Python 文件，返回 Path。"""
    content = (
        "import os\n"
        "import sys\n"
        "\n"
        "def hello():\n"
        '    print("hello world")\n'
        "\n"
        "def add(a, b):\n"
        "    return a + b\n"
        "\n"
        "class Greeter:\n"
        "    def greet(self, name):\n"
        '        return f"Hello, {name}!"\n'
    )
    fpath = project_dir / "sample.py"
    fpath.write_text(content, encoding="utf-8")
    return fpath


@pytest.fixture()
def clean_state():
    """临时重置全局 state，测试结束后恢复。"""
    from src import state

    old = {
        "current_model_index": state.current_model_index,
        "reasoning_enabled": state.reasoning_enabled,
        "current_session_id": state.current_session_id,
        "current_session_title": state.current_session_title,
        "agent_mode": state.agent_mode,
        "chat_history": state.chat_history[:],
        "session_token_usage": dict(state.session_token_usage),
    }

    state.current_session_id = None
    state.current_session_title = None
    state.chat_history = []
    state.session_token_usage = {"input": 0, "output": 0, "total": 0}
    state.agent_mode = "act"

    yield state

    for k, v in old.items():
        setattr(state, k, v)
