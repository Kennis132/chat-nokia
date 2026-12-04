#!/usr/bin/env python3
"""服务看门狗：定时探活，连续失败就自动拉起。

**为什么需要**：2026-12-04 服务两次「静默消失」——日志里最后一条还是正常
的 200 响应，没有 traceback、没有 SystemExit，进程就那么没了。WMI 常驻只能
保证「不随发起命令被带走」，挡不住进程被系统或安全软件回收。

用法：

    python tools/watchdog.py                # 前台跑，每 60 秒探活一次
    python tools/watchdog.py --detach       # 常驻（WMI，父级 WmiPrvSE.exe）
    python tools/watchdog.py --once         # 只检查一次，不通就重启，然后退出
    python tools/watchdog.py --stop         # 停掉常驻看门狗

判据是 **HTTP 探活**，不是进程是否存在：进程活着但端口不响应（死锁、
线程池耗尽）同样算故障，这正是「手机一直加载」的形态。
"""

from __future__ import annotations

import argparse
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PID_FILE = DATA / "watchdog.pid"
LOG_FILE = DATA / "watchdog.log"

sys.path.insert(0, str(ROOT / "tools"))
import run_service as svc                      # noqa: E402 复用常驻/探活工具


def _redirect(path: pathlib.Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    try:
        os.dup2(fh.fileno(), 1)
        os.dup2(fh.fileno(), 2)
    except OSError:
        pass
    return fh


def probe(host: str, port: int, timeout: float = 6.0) -> bool:
    """HTTP 探活：能拿到 2xx/3xx 就算活（未登录会 302 到口令页）。"""
    probe_host = "127.0.0.1" if host in ("", "0.0.0.0") else host
    url = "http://%s:%d/" % (probe_host, port)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= int(resp.status) < 400
    except (urllib.error.URLError, OSError, ValueError):
        return False


def restart(host: str, port: int) -> int:
    # script 必须显式传本文件：svc._spawn_detached 默认拉起 run_service.py，
    # 把 watchdog 的 --interval 交给它解析会直接 argparse 退出。
    pid = svc._spawn_detached(["--host", host, "--port", str(port)],
                              script=__file__)
    _log("已拉起服务，PID %d" % pid)
    return pid


def _log(msg: str) -> None:
    print("[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="chat-nokia 服务看门狗")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--interval", type=float, default=60.0,
                        help="探活间隔秒数（默认 60）")
    parser.add_argument("--detach", action="store_true", help="常驻运行")
    parser.add_argument("--once", action="store_true", help="只检查一次")
    parser.add_argument("--stop", action="store_true", help="停掉常驻看门狗")
    args = parser.parse_args()

    if args.stop:
        try:
            pid = int(PID_FILE.read_text(encoding="ascii").strip() or 0)
        except (OSError, ValueError):
            pid = 0
        if not svc._alive(pid):
            print("看门狗未在运行（PID 记录：%s）" % (pid or "无"))
            return 0
        svc._terminate(pid)
        try:
            PID_FILE.unlink()
        except OSError:
            pass
        print("已停止看门狗 PID %d" % pid)
        return 0

    if args.detach:
        child = svc._spawn_detached(["--host", args.host, "--port", str(args.port),
                                     "--interval", str(args.interval)],
                                    script=__file__)
        print("看门狗已常驻，PID %d" % child)
        print("  日志： %s" % LOG_FILE)
        print("  停止： python tools/watchdog.py --stop")
        return 0

    log = _redirect(LOG_FILE)
    sys.stdout = log
    sys.stderr = log
    PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    _log("看门狗启动，PID %d，目标 %s:%d，间隔 %.0fs"
         % (os.getpid(), args.host, args.port, args.interval))

    if args.once:
        ok = probe(args.host, args.port)
        _log("单次探活：%s" % ("正常" if ok else "失败"))
        if not ok:
            restart(args.host, args.port)
            time.sleep(2)
            _log("重启后探活：%s" % ("正常" if probe(args.host, args.port) else "仍失败"))
        return 0

    fails = 0
    while True:
        if probe(args.host, args.port):
            if fails:
                _log("服务已恢复")
            fails = 0
        else:
            fails += 1
            _log("第 %d 次探活失败" % fails)
            if fails >= 2:
                # 连失两次后再确认一次：避免瞬时抖动导致双开。
                if not probe(args.host, args.port, timeout=4.0):
                    if svc._port_in_use(args.host, args.port):
                        _log("端口仍在监听但 HTTP 不响应，跳过重启（避免双开）")
                    else:
                        restart(args.host, args.port)
                fails = 0
        time.sleep(max(5.0, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
