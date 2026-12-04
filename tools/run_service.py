#!/usr/bin/env python3
"""把服务从「当前窗口 / 当前任务」里解绑，输出统一写进 data/service.log。

**为什么需要这个文件**：在终端窗口或某个后台任务里启动的进程，会随那个窗口
或任务结束而退出。表现是「早上起来手机打不开了，日志最后一行还停在昨晚」，
而且没有任何报错。要真正脱离，进程必须不挂在调用者的控制台上。

两种用法：

    python tools/run_service.py                  # 前台跑，输出同时进日志和屏幕
    python tools/run_service.py --detach         # 后台常驻，本命令立刻返回

`--detach` 先用 WMI 创建进程（父级变成 WmiPrvSE.exe，彻底脱离调用者的
进程树；WMI 失败才退回 DETACHED_PROCESS，但那种方式在本机实测会随
发起命令一起退出）。子进程没有控制台，输出靠进程内 dup2 落到
data/service.log —— 因为脱离后的进程拿不到 shell 的 `>>` 重定向。

停服务：`python tools/run_service.py --stop`，或直接按 PID 结束（日志末尾和
data/service.pid 都记了 PID）。
"""

from __future__ import annotations

import argparse
import os
import pathlib
import socket
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PID_FILE = DATA / "service.pid"
LOG_FILE = DATA / "service.log"


def _redirect(path: pathlib.Path):
    """把 fd 1/2 指向日志文件，返回保持打开的句柄（不能被 GC）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    try:
        os.dup2(fh.fileno(), 1)
        os.dup2(fh.fileno(), 2)
    except OSError:
        pass
    return fh


def _port_in_use(host: str, port: int) -> bool:
    """用普通 socket 探一次。

    不能靠「试着 bind 一下」判断：Windows 上 ThreadingHTTPServer 默认带
    SO_REUSEADDR，语义是「抢占」而不是「独占」，两个进程能同时绑同一个端口，
    结果静默双开、共用同一份 sqlite 与日志。
    """
    probe_host = "" if host in ("", "0.0.0.0") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            return sock.connect_ex((probe_host or "127.0.0.1", port)) == 0
        except OSError:
            return False


def _write_pid() -> None:
    try:
        PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        pass


def _read_pid() -> int:
    try:
        return int(PID_FILE.read_text(encoding="ascii").strip() or 0)
    except (OSError, ValueError):
        return 0


def _alive(pid: int) -> bool:
    """进程还在不在。

    **不能用 `os.kill(pid, 0)`**：Windows 上 0 是 CTRL_C_EVENT（给控制台进程组
    发 Ctrl+C），不是 POSIX 的「探活」。对一个没有控制台的常驻进程，它要么抛
    OSError 要么什么都没做，于是「明明活着却报没在运行」，--stop 形同虚设。
    Windows 走 OpenProcess + GetExitCodeProcess(STILL_ACTIVE=259)。
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, wintypes.DWORD(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _terminate(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        PROCESS_TERMINATE = 0x0001
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(
            PROCESS_TERMINATE, False, wintypes.DWORD(pid))
        if not handle:
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 1))
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 15)
    except OSError:
        return False
    return True


def _ps_quote(text: str) -> str:
    """给 PowerShell 单引号字符串转义。"""
    return "'" + text.replace("'", "''") + "'"


def _cmd_quote(part: str) -> str:
    """给 WMI Win32_Process.Create 的命令行参数加引号。"""
    part = str(part)
    if part and not any(ch in part for ch in ' \t"'):
        return part
    return '"' + part.replace('"', '\\"') + '"'


def _spawn_wmi(argv: list, script: str | None = None) -> int:
    """用 WMI 创建进程：父进程变成 WmiPrvSE.exe，彻底脱离调用者的进程树。

    为什么不能只靠 DETACHED_PROCESS：实测在这台机器上，Popen 拉起的子进程
    会在发起命令结束的那一刻被一起带走（2026-11-29 服务掉线、手机 502，
    根因就是它）。WMI 创建的进程没有这个问题——quick_tunnel / news-nokia
    均已验证。返回子 PID（0 = 创建失败）。

    script：要拉起的脚本，默认本文件。看门狗复用本函数时必须显式传入，
    否则会把 watchdog 的参数交给 run_service 解析，直接 argparse 退出。
    """
    if os.name != "nt":
        return 0
    cmd = [sys.executable, str(pathlib.Path(script or __file__).resolve())] + argv
    line = " ".join(_cmd_quote(part) for part in cmd)
    script = ("$p = ([wmiclass]'Win32_Process').Create(%s, %s); "
              "if ($p.ReturnValue -ne 0) { exit 1 }; "
              "Write-Output $p.ProcessId"
              % (_ps_quote(line), _ps_quote(str(ROOT))))
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=40, cwd=str(ROOT),
        )
        if done.returncode != 0:
            return 0
        return int(done.stdout.strip().splitlines()[-1] or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired, IndexError):
        return 0


def _spawn_popen(argv: list, script: str | None = None) -> int:
    """退路：DETACHED_PROCESS 直接拉起。在这台机器上可能随命令结束被带走。"""
    flags = 0
    if os.name == "nt":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        flags = 0x00000008 | 0x00000200
    try:
        proc = subprocess.Popen(
            [sys.executable, str(pathlib.Path(script or __file__).resolve())] + argv,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
        return proc.pid
    except OSError:
        return 0


def _spawn_detached(argv: list, script: str | None = None) -> int:
    pid = _spawn_wmi(argv, script)
    if pid:
        return pid
    child = _spawn_popen(argv, script)
    if child:
        print("      [提示] WMI 创建失败，退回 DETACHED_PROCESS"
              "（进程可能随本命令结束被带走）。")
    return child


def main() -> int:
    parser = argparse.ArgumentParser(description="chat-nokia 常驻运行入口")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument("--detach", action="store_true", help="后台常驻，本命令立刻返回")
    parser.add_argument("--stop", action="store_true", help="按 data/service.pid 停掉常驻进程")
    args = parser.parse_args()

    if args.stop:
        pid = _read_pid()
        if not _alive(pid):
            print("没有正在运行的常驻服务（PID 记录：%s）" % (pid or "无"))
            return 0
        try:
            ok = _terminate(pid)
        except OSError as exc:
            print("停止失败：%s" % exc)
            return 1
        if not ok:
            print("停止失败：无法结束 PID %d（权限不足？）" % pid)
            return 1
        for _ in range(20):                      # 最多等 2 秒确认真的退了
            if not _alive(pid):
                break
            time.sleep(0.1)
        if _alive(pid):
            print("已发出结束指令，但 PID %d 仍在运行" % pid)
            return 1
        try:
            PID_FILE.unlink()
        except OSError:
            pass
        print("已停止 PID %d" % pid)
        # 看门狗每 60 秒探活一次，连着两次不通就会把服务重新拉起来。
        # 不提示的话，使用者会以为「停了又自己活了」。
        wd = DATA / "watchdog.pid"
        if wd.exists():
            print("  提示：看门狗仍在运行，约 2 分钟后会重新拉起服务；"
                  "彻底停止请先 python tools/watchdog.py --stop")
        return 0

    if _port_in_use(args.host, args.port):
        print("[拒绝] %s:%d 已在监听，先停掉它再启动"
              "（同一端口双开会静默抢同一份数据）" % (args.host, args.port))
        return 3

    if args.detach:
        child = _spawn_detached(["--host", args.host, "--port", str(args.port)])
        print("已在后台启动，PID %d" % child)
        print("  日志： %s" % LOG_FILE)
        print("  停止： python tools/run_service.py --stop")
        return 0

    # ---- 常驻进程本体 ----
    log = _redirect(LOG_FILE)
    # dup2 只管 fd；print() 用的是 sys.stdout 对象，所以两个都要换。
    sys.stdout = log
    sys.stderr = log
    _write_pid()
    print("\n" + "=" * 56)
    print("  [service] %s 启动，PID %d" % (pathlib.Path(__file__).name, os.getpid()))
    print("=" * 56)

    sys.path.insert(0, str(ROOT / "src"))
    sys.argv = ["app.py", "--host", args.host, "--port", str(args.port)]
    try:
        import app
    except Exception as exc:                       # noqa: BLE001
        print("[致命] 导入失败：%s: %s" % (type(exc).__name__, exc))
        return 1
    try:
        return app.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    except Exception:                              # noqa: BLE001
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
