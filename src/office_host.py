"""本机 Office 的后台实例：新开一个看不见的 Word / Excel / PowerPoint 干活，用完收掉。

doc_convert 用它把文档转成 PDF、核对表格。这里只管「进程」这一层：怎么起、怎么认、怎么停、异常退出后怎么收尾。

**只结束灵犀自己启动的那个进程**。认法是两道都对上：
- 进程号 + 创建时间：Excel 用程序对象的窗口句柄查，Word 的程序对象没有句柄、用文档窗口的，
  PowerPoint 两样都没有，靠启动前后的进程表对比；
- 命令行以 `/automation -Embedding` 结尾：程序启动的 Office 才有，用户手动打开的没有。
对不上就不杀，只放弃这次转换。

**用户可能用上我们的实例**（2026-12-16 实测）：看不见的 Word / PowerPoint 开着时，用户双击一份文档，
会直接在我们那个进程里打开（Excel 会另起一个进程）。所以退出、结束、下次启动收尾之前都先看它有没有
露出主窗口、有没有开着别的文档；有就让给用户：松手、不退出、不结束。干完活立刻把「不弹提示」改回默认，
不然用户在那个窗口里关掉没保存的文档，Word 不会问他存不存。

**不等打印机**（2026-12-17 实测）：Office 导出 PDF 前要先连默认打印机。默认的是网络打印机时，每个新开的
Word 第一次导出要等 15–100 秒，Excel 每次都在用户屏幕上弹「正在等待打印机连接...」。所以实例一起来就改用本机的
「Microsoft Print to PDF」，版面实测没有差别，Windows 的默认打印机不动。换回原来那台同样要等（打印机通着也要
7 秒），所以平时不换，只在让给用户时换回——不然用户在那个窗口里点打印，会变成存 PDF。

线程：每种程序一个线程，COM 用多线程套间（没有隐藏窗口，不用泵消息）。直接用 IDispatch，不经 win32com：
不受 gen_py 缓存影响，对象没有循环引用，用完马上释放（PowerPoint 只要还有人攥着引用就不退出）。
调用方在自己的线程里等，按停止标志和时限结束进程，卡住的调用会立刻报错返回。
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import sys
import threading
import time

from .paths import logger

# 实例空闲这么久就退出。留着省掉每次约 2.5 秒的启动，代价是空占 280–370 MB 内存（用户 2026-12-16 定的）。
# PowerPoint 是单实例，用户再开 PPT 一定会接到它上面，所以不留，转完就退
IDLE_EXIT_S = 60
# 叫它退出之后这么久还在，就按进程号结束（实测正常 3–9 秒，见过拖一分钟的）
QUIT_GRACE_S = 90

PROGRAMS = {
    "Word": {"progid": "Word.Application", "image": "WINWORD.EXE", "docs": "Documents",
             "window": "OpusApp", "quiet": 0, "alerts": -1},
    "Excel": {"progid": "Excel.Application", "image": "EXCEL.EXE", "docs": "Workbooks",
              "window": "XLMAIN", "quiet": False, "alerts": True},
    "PowerPoint": {"progid": "PowerPoint.Application", "image": "POWERPNT.EXE", "docs": "Presentations",
                   "window": "PPTFrameClass", "quiet": 1, "alerts": 2},
}
VIRTUAL_PRINTER = "Microsoft Print to PDF"      # Windows 自带，不联网
_AUTOMATION_TAIL = "/automation -embedding"
_MACROS_OFF = 3                 # msoAutomationSecurityForceDisable


class OfficeError(Exception):
    """转换没做成；文字直接给模型 / 用户看。"""


class Stopped(OfficeError):
    """用户停止了。"""


class TimedOut(OfficeError):
    """超过时限，放弃了。"""


# ══════════════════════════════════════
# 进程
# ══════════════════════════════════════

_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY = 0x1000         # PROCESS_QUERY_LIMITED_INFORMATION
_STILL_ACTIVE = 259


def _api():
    """用到的 Win32 函数（第一次用时绑定好参数类型）。"""
    global _api_cache
    if _api_cache is None:
        from ctypes import wintypes as wt
        k32, u32 = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32")
        nt = ctypes.WinDLL("ntdll")
        k32.OpenProcess.restype = wt.HANDLE
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
        k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        k32.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
        k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
        nt.NtQueryInformationProcess.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.ULONG,
                                                 ctypes.POINTER(wt.ULONG)]
        u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u32.IsWindowVisible.argtypes = [wt.HWND]
        u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        _api_cache = (k32, u32, nt, wt)
    return _api_cache


_api_cache = None


def process_info(pid):
    """还活着的进程 → (创建时间, 命令行)；不在了或看不了返回 None。"""
    if not pid or sys.platform != "win32":
        return None
    k32, _u32, nt, wt = _api()
    handle = k32.OpenProcess(_PROCESS_QUERY, False, int(pid))
    if not handle:
        return None
    try:
        code = wt.DWORD()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
            return None
        times = [wt.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        created = times[0].dwHighDateTime << 32 | times[0].dwLowDateTime
        buf, used = ctypes.create_string_buffer(65536), wt.ULONG()
        # 60 = ProcessCommandLineInformation：开头是 UNICODE_STRING（长度、容量、指针），指向同一块缓冲里的文字
        if nt.NtQueryInformationProcess(handle, 60, buf, len(buf), ctypes.byref(used)) != 0:
            return created, ""
        length = int.from_bytes(buf.raw[0:2], "little")
        start = int.from_bytes(buf.raw[8:8 + ctypes.sizeof(ctypes.c_void_p)], "little")
        return created, ctypes.wstring_at(start, length // 2) if start and length else ""
    finally:
        k32.CloseHandle(handle)


def pids_of(image: str) -> set:
    """正在跑的某个程序的进程号。"""
    k32, _u32, _nt, wt = _api()

    class Entry(ctypes.Structure):
        _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD), ("heap", ctypes.c_void_p),
                    ("module", wt.DWORD), ("threads", wt.DWORD), ("parent", wt.DWORD), ("priority", wt.LONG),
                    ("flags", wt.DWORD), ("exe", wt.WCHAR * 260)]

    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    entry, out = Entry(), set()
    entry.size = ctypes.sizeof(entry)
    try:
        more = k32.Process32FirstW(wt.HANDLE(snap), ctypes.byref(entry))
        while more:
            if entry.exe.upper() == image.upper():
                out.add(entry.pid)
            more = k32.Process32NextW(wt.HANDLE(snap), ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def _pid_of_window(hwnd):
    _k32, u32, _nt, wt = _api()
    pid = wt.DWORD()
    u32.GetWindowThreadProcessId(wt.HWND(int(hwnd)), ctypes.byref(pid))
    return pid.value


def has_visible_window(pid, window_class: str) -> bool:
    """这个进程有没有露出来的主窗口（最小化的也算）。只认主窗口的类名：卡住时弹的提示框不算用户在用。"""
    _k32, u32, _nt, wt = _api()
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def check(hwnd, _):
        if u32.IsWindowVisible(hwnd) and _pid_of_window(hwnd) == pid:
            name = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(hwnd, name, 64)
            if name.value == window_class:
                found.append(hwnd)
                return False
        return True

    u32.EnumWindows(check, 0)
    return bool(found)


def is_our_process(pid, created) -> bool:
    """进程还在、创建时间没变（不是进程号被别人复用）、命令行是程序启动的那种：三样都对上才算自己的。"""
    info = process_info(pid)
    return bool(info and created and info[0] == created
                and info[1].strip().lower().endswith(_AUTOMATION_TAIL))


def end_process(app_name: str, pid, created) -> bool:
    """按进程号结束自己启动的实例。核对不上、或者用户正在用它的窗口，就不动，返回 False。"""
    if not is_our_process(pid, created) or has_visible_window(pid, PROGRAMS[app_name]["window"]):
        return False
    k32, *_ = _api()
    handle = k32.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
    if not handle:
        return False
    try:
        return bool(k32.TerminateProcess(handle, 1))
    finally:
        k32.CloseHandle(handle)


# ══════════════════════════════════════
# 记录：灵犀异常退出后，下次启动据此收尾
# ══════════════════════════════════════

def _record_path(pid) -> str:
    from .paths import office_instances_dir
    return os.path.join(office_instances_dir(), f"{pid}.json")


def _write_record(app_name, pid, created):
    """一个实例一个文件：窗口和命令行可能同时在跑，各写各的，不用抢同一个文件。"""
    me = process_info(os.getpid())
    data = {"app": app_name, "pid": pid, "created": created,
            "owner_pid": os.getpid(), "owner_created": me[0] if me else 0}
    try:
        path = _record_path(pid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(path + ".tmp", path)
    except OSError as e:
        logger.warning(f"记录 {app_name} 实例失败（灵犀异常退出的话要手动结束进程 {pid}）: {e}")


def _drop_record(pid):
    try:
        os.remove(_record_path(pid))
    except OSError:
        pass


def cleanup_leftovers() -> list:
    """结束上一次灵犀异常退出时留下的 Office 实例，返回结束了的进程号。

    起它的那个灵犀还活着就不动（窗口版和命令行版可以同时在跑）。"""
    from .paths import office_instances_dir
    ended = []
    if sys.platform != "win32":
        return ended
    try:
        names = [n for n in os.listdir(office_instances_dir()) if n.endswith(".json")]
    except OSError:
        return ended
    for name in names:
        path = os.path.join(office_instances_dir(), name)
        try:
            with open(path, encoding="utf-8") as f:
                rec = json.load(f)
            owner = process_info(rec["owner_pid"])
            if owner and owner[0] == rec["owner_created"]:
                continue
            if rec["app"] in PROGRAMS and end_process(rec["app"], rec["pid"], rec["created"]):
                ended.append(rec["pid"])
                logger.info(f"结束了上次留下的 {rec['app']} 实例（进程 {rec['pid']}）")
        except Exception as e:
            logger.debug(f"Office 实例记录 {name} 读不了，丢掉: {e}")
        try:
            os.remove(path)
        except OSError:
            pass
    return ended


# ══════════════════════════════════════
# COM
# ══════════════════════════════════════

# Office 正忙 / 正在处理别的事，过一会儿再来；0x800AC472 是 Excel 自己的「现在不行」
_BUSY = {-2147418111, -2147417846, -2146777998}
_BUSY_RETRY_S = 20


class Com:
    """一个 Office 对象。get 取属性（可带参数）、call 调方法、put 设属性；参数按位置给，不给的用 Com.SKIP。"""
    __slots__ = ("_d",)
    SKIP = object()

    def __init__(self, dispatch):
        self._d = dispatch

    def _invoke(self, name, flags, want, args):
        import pythoncom
        args = [a._d if isinstance(a, Com) else pythoncom.ArgNotFound if a is Com.SKIP else a for a in args]
        deadline = time.monotonic() + _BUSY_RETRY_S
        while True:
            try:
                out = self._d.Invoke(self._d.GetIDsOfNames(0, name), 0, flags, want, *args)
                return Com(out) if isinstance(out, pythoncom.TypeIIDs[pythoncom.IID_IDispatch]) else out
            except pythoncom.com_error as e:
                if e.hresult not in _BUSY or time.monotonic() > deadline:
                    raise
            time.sleep(0.2)

    def get(self, name, *args):
        import pythoncom
        return self._invoke(name, pythoncom.DISPATCH_PROPERTYGET | pythoncom.DISPATCH_METHOD, True, args)

    def call(self, name, *args):
        import pythoncom
        return self._invoke(name, pythoncom.DISPATCH_METHOD, True, args)

    def put(self, name, value):
        import pythoncom
        self._invoke(name, pythoncom.DISPATCH_PROPERTYPUT, False, (value,))


def com_message(e) -> str:
    """Office 报的错 → 一句话：优先用它自己的说明。"""
    info = getattr(e, "excepinfo", None)
    text = (info[2] if info and len(info) > 2 else "") or getattr(e, "strerror", "") or str(e)
    code = (info[5] if info and len(info) > 5 else 0) or getattr(e, "hresult", 0) or 0
    return f"{str(text).strip()}（0x{code & 0xFFFFFFFF:08X}）"


def installed(app_name: str) -> bool:
    """这台电脑装没装这个 Office 程序。"""
    return bool(program_path(app_name))


def program_path(app_name: str) -> str:
    """这个 Office 程序的程序文件；没装返回空串。看注册的程序文件：有的 WPS 会把 Word.Application 指到自己身上，
    那个不算。"""
    if sys.platform != "win32":
        return ""
    try:
        import pythoncom  # noqa: F401  没装 pywin32 就用不了
        import winreg
    except ImportError:
        return ""
    spec = PROGRAMS[app_name]
    try:
        clsid = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, spec["progid"] + r"\CLSID")
    except OSError:
        return ""
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32", 0,
                                winreg.KEY_READ | view) as key:
                command = str(winreg.QueryValue(key, None))
        except OSError:
            continue
        at = command.upper().find(spec["image"])
        path = command[:at + len(spec["image"])].strip().strip('"') if at >= 0 else ""
        if path and os.path.isfile(path):
            return path
    return ""


# ══════════════════════════════════════
# 打印机
# ══════════════════════════════════════

def default_printer() -> str:
    """Windows 的默认打印机；没有返回空串。"""
    if sys.platform != "win32":
        return ""
    size = ctypes.c_ulong(512)
    name = ctypes.create_unicode_buffer(size.value)
    return name.value if ctypes.WinDLL("winspool.drv").GetDefaultPrinterW(name, ctypes.byref(size)) else ""


def _printer_ports() -> dict:
    """这个用户能用的打印机 → 端口（Ne00: 这种，每台电脑不一样）。"""
    import winreg
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows NT\CurrentVersion\Devices") as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, value, _ = winreg.EnumValue(key, i)
                out[name] = str(value).rsplit(",", 1)[-1]
    except OSError:
        pass
    return out


def _printer_in(text: str, ports: dict) -> str:
    """ActivePrinter 里写的是哪台打印机：Word 只给名字，Excel 给「名字 在 Ne00:」（中间那个词各语言不同）。"""
    return max((n for n in ports if n in text), key=len, default=text)


def active_printer(app) -> str:
    """这个实例现在用的打印机的名字。"""
    return _printer_in(str(app.get("ActivePrinter") or ""), _printer_ports())


# ══════════════════════════════════════
# 实例
# ══════════════════════════════════════

class _Instance:
    """一个正在用的 Office 程序。owned=False 的（接上的是用户开着的 PowerPoint、或者核对不上）绝不退出它。"""

    own_printer = ""            # 换掉之前用的打印机；空 = 没换过

    def __init__(self, app_name):
        import pythoncom
        import pywintypes
        self.name, self.spec = app_name, PROGRAMS[app_name]
        self.pid = self.created = None
        self.owned = False
        before = pids_of(self.spec["image"])
        self.app = Com(pythoncom.CoCreateInstance(pywintypes.IID(self.spec["progid"]), None,
                                                  pythoncom.CLSCTX_LOCAL_SERVER, pythoncom.IID_IDispatch))
        pid = self._find_pid(before)
        info = process_info(pid)
        if info and pid not in before and is_our_process(pid, info[0]):
            self.pid, self.created, self.owned = pid, info[0], True
            _write_record(app_name, pid, info[0])
        else:
            logger.info(f"{app_name}：接上的不是自己启动的实例（进程 {pid}），用完不退出它")

    def _find_pid(self, before):
        if self.name == "Excel":
            return _pid_of_window(self.app.get("Hwnd"))
        if self.name == "Word":
            doc = self.app.get("Documents").call("Add")
            try:
                return _pid_of_window(doc.get("ActiveWindow").get("Hwnd"))
            finally:
                doc.call("Close", 0)
        new = pids_of(self.spec["image"]) - before
        return new.pop() if len(new) == 1 else None

    def alive(self) -> bool:
        return not self.owned or is_our_process(self.pid, self.created)

    def taken_by_user(self) -> bool:
        """没在干活时露出了主窗口：用户双击的文档落进了这个实例。PowerPoint 是单实例，别的程序也会接上来、
        不露窗口地开着文档，所以还要看它手里有没有演示文稿。"""
        if not self.owned or has_visible_window(self.pid, self.spec["window"]) or self.app.get("Visible"):
            return True
        return self.name == "PowerPoint" and bool(self.app.get("Presentations").get("Count"))

    def avoid_waiting_for_printer(self):
        """改用本机的虚拟打印机。没有它、或者没换成，就照旧（导出时可能要等打印机），只记日志。"""
        if not self.owned or self.name == "PowerPoint" or VIRTUAL_PRINTER not in _printer_ports():
            return
        book = None
        try:
            if self.name == "Excel":
                book = self.app.get("Workbooks").call("Add")        # 一个工作簿都没开时换不了
            before = active_printer(self.app)
            if before == VIRTUAL_PRINTER:
                return
            if self.set_printer(VIRTUAL_PRINTER):
                self.own_printer = before
            else:
                logger.warning(f"{self.name} 没换成 {VIRTUAL_PRINTER}，导出时可能要等 {before}")
        except Exception as e:
            logger.warning(f"{self.name} 换打印机失败，导出时可能要等打印机: "
                           f"{com_message(e) if hasattr(e, 'hresult') else e}")
        finally:
            if book is not None:
                book.call("Close", False)

    def set_printer(self, name) -> bool:
        """这个实例改用哪台打印机，读回来核对。"""
        if self.name == "Word":
            # 直接设 ActivePrinter 会连 Windows 的默认打印机一起改掉，要用这个老接口，最后的 1 = 不设为系统默认
            system = default_printer()
            self.app.get("WordBasic").call("FilePrintSetup", name, Com.SKIP, Com.SKIP, 1)
            if system and default_printer() != system:
                ctypes.WinDLL("winspool.drv").SetDefaultPrinterW(ctypes.c_wchar_p(system))
                logger.error(f"Word 换打印机时动了 Windows 的默认打印机，已改回 {system}")
        else:
            ports, text = _printer_ports(), str(self.app.get("ActivePrinter"))
            now = _printer_in(text, ports)
            if now not in ports or name not in ports:
                return False            # 认不出写法里哪段是名字、哪段是端口，别瞎拼
            self.app.put("ActivePrinter", text.replace(ports[now], ports[name]).replace(now, name))
        return active_printer(self.app) == name

    def hand_back(self):
        """让给用户：换回原来的打印机再松手。网络打印机不通时这一步会等很久，所以单独一个线程做。"""
        import pythoncom
        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        try:
            for _ in range(5):
                if not is_our_process(self.pid, self.created):
                    return
                try:
                    if self.set_printer(self.own_printer):
                        break
                except Exception as e:          # 用户正开着某个对话框之类，过一会儿再来
                    logger.debug(f"{self.name} 换回 {self.own_printer} 时: {com_message(e) if hasattr(e, 'hresult') else e}")
                time.sleep(3)
            else:
                logger.warning(f"让给用户的 {self.name} 没换回 {self.own_printer}，那个窗口里打印会存成 PDF")
            if not has_visible_window(self.pid, self.spec["window"]) and not self.app.get(self.spec["docs"]).get("Count"):
                self.app.call("Quit")           # 我们还攥着引用时用户把窗口关了：没人会让它退
        except Exception as e:
            logger.debug(f"把 {self.name} 让给用户时: {com_message(e) if hasattr(e, 'hresult') else e}")
        finally:
            self.app = None
            _drop_record(self.pid)
            pythoncom.CoUninitialize()

    def settings(self, quiet: bool):
        """干活时不弹提示、关宏；干完改回默认——用户可能接着用这个窗口。"""
        if quiet:
            self._before = (self.app.get("AutomationSecurity"), self.app.get("DisplayAlerts"))
            self.app.put("AutomationSecurity", _MACROS_OFF)
            self.app.put("DisplayAlerts", self.spec["quiet"])
        else:
            security, alerts = self._before
            self.app.put("AutomationSecurity", security)
            # 自己启动的改回程序默认值；接上的是用户的就还原成原来那个值
            self.app.put("DisplayAlerts", self.spec["alerts"] if self.owned else alerts)


class _Job:
    def __init__(self, work, timeout):
        self.work, self.timeout = work, timeout
        self.done = threading.Event()
        self.started = None
        self.cancelled = False
        self.result = None
        self.error = ""


class _Host(threading.Thread):
    """一种 Office 程序的线程：排队干活，空闲到点就让实例退出。"""

    def __init__(self, app_name):
        super().__init__(name=f"office-{app_name}", daemon=True)
        self.app_name = app_name
        self.jobs = queue.Queue()
        self.inst = None
        self.current = None             # 正在干的活：卡过了头时，排在后面的也能把它结束掉
        self._leaving = []              # 叫它退了、还没走的：[(pid, created, 什么时候叫的)]

    # ── 线程里 ──
    def run(self):
        import pythoncom
        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        try:
            idle_since = time.monotonic()
            while True:
                try:
                    job = self.jobs.get(timeout=1.0 if self.inst or self._leaving else None)
                except queue.Empty:
                    self._watch_leaving()
                    # 用户的文档落进来了就马上让，别等空闲到点：打印机要换回去
                    if self.inst and (time.monotonic() - idle_since >= IDLE_EXIT_S
                                      or has_visible_window(self.inst.pid, self.inst.spec["window"])):
                        self._let_go()
                    continue
                if job is None:
                    self._let_go()
                    return
                if not job.cancelled:
                    self._do(job)
                idle_since = time.monotonic()
        except Exception as e:
            logger.error(f"{self.app_name} 线程出错退出: {e}", exc_info=True)
        finally:
            self.inst = None
            pythoncom.CoUninitialize()

    def _do(self, job):
        job.started = time.monotonic()
        self.current = job
        try:
            self._ensure_instance()
            self.inst.settings(quiet=True)
            try:
                job.result = job.work(self.inst.app)
            finally:
                try:
                    if self.inst.alive():       # 已经被结束掉的就别再去碰它
                        self.inst.settings(quiet=False)
                except Exception as e:
                    logger.debug(f"{self.app_name} 的提示设置没改回去（实例已经没了？）: {e}")
        except OfficeError as e:
            job.error = str(e)
        except Exception as e:
            # 只留文字：异常对象带着调用栈，会把 Office 对象一直攥着
            job.error = com_message(e) if hasattr(e, "hresult") else f"{type(e).__name__}: {e}"
        finally:
            if self.inst is not None and not self.inst.alive():
                _drop_record(self.inst.pid)     # 进程已经没了：超时结束的、自己崩的、用户关掉的
                self.inst = None
            self.current = None
            job.done.set()
            if self.inst is not None and (self.app_name == "PowerPoint" or not self.inst.owned):
                self._let_go()

    def _ensure_instance(self):
        if self.inst is not None:
            try:
                if self.inst.alive() and not self.inst.taken_by_user():
                    return
            except Exception:
                logger.debug(f"{self.app_name} 实例没有回应，换一个新的")
            self._let_go()
        self.inst = _Instance(self.app_name)
        self.inst.avoid_waiting_for_printer()

    def _let_go(self):
        """让实例退出；用户在用的就只松手。"""
        inst, self.inst = self.inst, None
        if inst is None:
            return
        try:
            if inst.taken_by_user():
                if inst.owned:
                    logger.info(f"{self.app_name} 实例里开着用户的文档，让给用户，不退出")
                    if inst.own_printer:
                        giving = threading.Thread(target=inst.hand_back, name=f"office-giving-{self.app_name}", daemon=True)
                        _giving[:] = [t for t in _giving if t.is_alive()] + [giving]
                        giving.start()
                    else:
                        _drop_record(inst.pid)
                return
            if self.app_name != "PowerPoint":
                inst.app.put("DisplayAlerts", inst.spec["quiet"])   # 手里只剩自己的临时副本，别问存不存
                inst.app.call("Quit")
            # PowerPoint 不叫它退：没人攥着引用、又没有窗口时它自己会退（实测 3 秒）。这样就算用户恰好
            # 在这一刻打开了一份，也不会被关掉；叫它退的话，放引用时还会在崩溃日志里留一段假的「致命异常」
        except Exception as e:
            logger.debug(f"让 {self.app_name} 退出时: {com_message(e) if hasattr(e, 'hresult') else e}")
        pid, created = inst.pid, inst.created
        inst.app = None                 # 还攥着引用的话它不会退
        self._leaving.append((pid, created, time.monotonic()))
        if self.app_name == "PowerPoint":
            # 单实例：没退干净就再起，会接到这个正在退出的上面
            deadline = time.monotonic() + 10
            while self._leaving and time.monotonic() < deadline:
                time.sleep(0.2)
                self._watch_leaving()

    def _watch_leaving(self, grace=None):
        grace = QUIT_GRACE_S if grace is None else grace
        for item in list(self._leaving):
            pid, created, since = item
            if is_our_process(pid, created):
                if time.monotonic() - since < grace:
                    continue
                if not end_process(self.app_name, pid, created):
                    self._leaving.remove(item)      # 用户又用上了它，或者结束不了：记录留给下次启动再核对
                    continue
            _drop_record(pid)
            self._leaving.remove(item)

    # ── 别的线程里 ──
    def interrupt(self) -> bool:
        """结束卡住的实例（调用方等不下去了）。结束不了返回 False。"""
        inst = self.inst
        return bool(inst and inst.owned and end_process(self.app_name, inst.pid, inst.created))


_hosts = {}
_abandoned = []                         # 卡住又结束不了的线程：退出时再试一次
_giving = []                            # 正在把实例让给用户（换回打印机）的线程
_hosts_lock = threading.Lock()
_exit_hooked = False


def _host(app_name) -> _Host:
    global _exit_hooked
    with _hosts_lock:
        host = _hosts.get(app_name)
        if host is None or not host.is_alive():
            if not _exit_hooked:
                import atexit
                atexit.register(shutdown)
                _exit_hooked = True
                cleanup_leftovers()     # 命令行运行没有单独的启动收尾，第一次用之前补一次
            host = _hosts[app_name] = _Host(app_name)
            host.start()
        return host


def run(app_name: str, work, timeout: float, should_stop=None):
    """在这个 Office 程序里干一件活：work(app) 在它的线程里跑，返回 work 的结果。

    超过 timeout 秒（从真正开始算，排队不算）或者 should_stop() 为真，就结束那个实例、放弃这次。"""
    host = _host(app_name)
    job = _Job(work, timeout)
    host.jobs.put(job)
    while not job.done.wait(0.2):
        stopped = bool(should_stop and should_stop())
        late = job.started is not None and time.monotonic() - job.started > timeout
        ahead = host.current            # 前面那件活的调用方可能已经走了，没人管它超没超时
        if ahead is not None and ahead is not job and time.monotonic() - ahead.started > ahead.timeout:
            host.interrupt()
        if not stopped and not late:
            continue
        job.cancelled = True
        why = "已停止" if stopped else f"{app_name} 超过 {timeout:.0f} 秒没转完，放弃了"
        if job.started is not None and not job.done.is_set():
            if host.interrupt():
                job.done.wait(5)
            if not job.done.is_set():
                # 结束不了（核对不上是不是自己的，或用户正在用它）：丢下这个线程，下次另起
                with _hosts_lock:
                    if _hosts.get(app_name) is host:
                        del _hosts[app_name]
                        _abandoned.append(host)
                why += f"；没有结束那个 {app_name}（确认不了是灵犀自己开的，或者里面开着你的文档）"
        raise (Stopped if stopped else TimedOut)(why)
    if job.error:
        raise OfficeError(job.error)
    return job.result


def shutdown(wait_s: float = 6.0):
    """灵犀要退出了：让所有实例退出，等一会儿，还在的按进程号结束。"""
    with _hosts_lock:
        hosts = [h for h in [*_hosts.values(), *_abandoned] if h.is_alive()]
        _hosts.clear()
        _abandoned.clear()
    for host in hosts:
        host.jobs.put(None)
    deadline = time.monotonic() + wait_s
    for host in hosts:
        host.join(max(0.0, deadline - time.monotonic()))
        if host.is_alive():
            host.interrupt()
            host.join(2)
    for host in hosts:
        while host._leaving and time.monotonic() < deadline:
            host._watch_leaving()
            time.sleep(0.2)
        host._watch_leaving(grace=0)
    for giving in _giving:
        giving.join(10)                 # 换回打印机要几秒；换不完的话，用户那个窗口里打印会存成 PDF
    _giving.clear()
