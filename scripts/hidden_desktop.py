"""在用户看不见的地方跑一段检查（要 pywin32）：python scripts/hidden_desktop.py [--clipboard] 脚本.py 参数…

- 默认开一个隐藏桌面：那里的窗口能真拿到焦点，不影响用户的键盘鼠标。收不到真键盘（系统只把键盘给正露着的桌面）。
- `--clipboard`：另开一个窗口站，那里有**自己的剪贴板**，怎么写都碰不到用户的。

输出照样打在这边；到 SECONDS 秒还没完就收掉，连它起的一起。
"""
import msvcrt
import os
import subprocess
import sys

SECONDS = 85


def main(args) -> int:
    import win32con
    import win32event
    import win32file
    import win32job
    import win32process
    import win32security
    import win32service
    name, own = f"lingxi_check_{os.getpid()}", args[0] == "--clipboard"
    where, station = name, None
    if own:
        mine = win32service.GetProcessWindowStation()
        station = win32service.CreateWindowStation(name, 0, win32con.GENERIC_ALL | 0x37F, None)
        station.SetProcessWindowStation()
        where = f"{name}\\{name}"
    try:
        desk = win32service.CreateDesktop(name, 0, win32con.GENERIC_ALL, None)
    finally:
        if own:
            mine.SetProcessWindowStation()
    inherit = win32security.SECURITY_ATTRIBUTES()
    inherit.bInheritHandle = True
    out = msvcrt.get_osfhandle(sys.stdout.fileno())
    os.set_handle_inheritable(out, True)
    start = win32process.STARTUPINFO()
    start.lpDesktop = where
    start.dwFlags |= win32con.STARTF_USESTDHANDLES
    start.hStdOutput = start.hStdError = out
    start.hStdInput = win32file.CreateFile("NUL", win32con.GENERIC_READ, 3, inherit, win32con.OPEN_EXISTING, 0, None)
    job = win32job.CreateJobObject(None, "")
    limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
    process, thread, *_ = win32process.CreateProcess(None, subprocess.list2cmdline([sys.executable, *args[own:]]), None, None, True,
                                                     win32con.CREATE_NO_WINDOW | win32con.CREATE_SUSPENDED, None, None, start)
    win32job.AssignProcessToJobObject(job, process)
    win32process.ResumeThread(thread)
    done = win32event.WaitForSingleObject(process, SECONDS * 1000) == win32event.WAIT_OBJECT_0
    code = win32process.GetExitCodeProcess(process) if done else 124
    win32job.TerminateJobObject(job, 1)
    desk.CloseDesktop()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
