#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NokiaWeb Quick Tunnel 启动器（cloudflared 免账号模式）

把本机服务临时暴露到公网 HTTPS，供 Nokia 220 4G 上的 Opera Mini 访问。
不需要 Cloudflare 账号，不需要自有域名，不需要域名 NS 指向 Cloudflare。

做四件事：
  1. 清掉上次遗留的 quick tunnel 进程
     —— 只认两种来源：本脚本写的 pidfile、本项目固定 metrics 端口上的监听者；
        因此绝不会误伤 Windows 服务方式运行的 token 隧道，也不会碰到别的项目
  2. 启动 cloudflared quick tunnel
  3. 从输出里抓出 https://xxx.trycloudflare.com 域名，
     写入 data/tunnel_url.txt、复制到剪贴板
  4. 验一次公网可达性，确认链路真的通了

用法：
    python tools/quick_tunnel.py                  # 默认 http://127.0.0.1:8000
    python tools/quick_tunnel.py --port 8080
    python tools/quick_tunnel.py --url http://127.0.0.1:9000
    python tools/quick_tunnel.py --no-verify      # 跳过公网可达性验证
    python tools/quick_tunnel.py --detach         # 脱离当前会话常驻，拿完域名就返回
    python tools/quick_tunnel.py --stop           # 停掉常驻的隧道

停止：前台按 Ctrl+C；常驻用 --stop

注意：quick tunnel 的域名每次启动都会变化，这是 Cloudflare 免费模式的固有限制。
     免费隧道也没有在线时长保证（实测约 22 分钟会静默失联），断了就是断了，只能重开。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
URL_FILE = DATA_DIR / "tunnel_url.txt"
LOG_FILE = DATA_DIR / "tunnel.log"
PID_FILE = DATA_DIR / "tunnel.pid"

# quick tunnel 的域名形如 https://three-words-here.trycloudflare.com
TUNNEL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")

CF_CANDIDATES = (
    r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
    r"C:\Program Files\cloudflared\cloudflared.exe",
)

# 本项目专属 metrics 端口，用来精确识别"我们自己启动的"隧道进程。
# 不固定的话 cloudflared 会在 20241-20245 里动态挑一个，而 20241 已被
# Windows 服务方式运行的 token 隧道占用，容易混淆，也无法按端口认人。
# 历史上用过 20299，与 news-nokia 撞车（两个项目会互相把对方的隧道杀掉），
# 现在固定 20301，且可用 --metrics-port 覆盖。
METRICS_PORT = 20301
LEGACY_METRICS_PORTS = (20299,)

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


def log(msg: str = "") -> None:
    """同时输出到控制台和 data/tunnel.log（日志便于事后排错）。

    控制台这一半必须包住：脱离会话后（WMI 创建的子进程）根本没有 stdout，
    裸 print 会抛异常把整个常驻进程打死，表现成「隧道开了几分钟就没了」。
    """
    try:
        print(msg, flush=True)
    except Exception:                       # noqa: BLE001 没有控制台是正常情况
        pass
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(msg + "\n")
    except OSError:
        pass


def find_cloudflared() -> str | None:
    for cand in CF_CANDIDATES:
        if Path(cand).is_file():
            return cand
    return shutil.which("cloudflared")


def _is_cloudflared_pid(pid: int) -> bool:
    """确认该 PID 确实是 cloudflared，避免误杀被复用的 PID。"""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="gbk", errors="replace", timeout=10,
        ).stdout or ""
        return "cloudflared" in out.lower()
    except Exception:
        return False


def _terminate(pid: int) -> str:
    """终止进程，返回实际生效的方式名；全部失败返回空串。

    优先 taskkill（规范路径）。某些受限环境会拒绝访问，此时退回
    Windows API 强杀——这条路在实测的受限环境里是有效的。
    """
    try:
        r = subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, timeout=15)
        if r.returncode == 0:
            return "taskkill"
    except Exception:
        pass
    try:
        import ctypes
        PROCESS_TERMINATE = 0x0001
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if handle:
            ok = k32.TerminateProcess(handle, 1)
            k32.CloseHandle(handle)
            if ok:
                return "TerminateProcess"
    except Exception:
        pass
    return ""


def _pids_listening_on(port: int) -> list[int]:
    """从 netstat 里找出正在监听指定端口的 PID。"""
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             encoding="gbk", errors="replace", timeout=20).stdout or ""
    except Exception:
        return []
    pattern = re.compile(rf"[:\]]{port}\s+\S+\s+LISTENING\s+(\d+)", re.IGNORECASE)
    pids: list[int] = []
    for line in out.splitlines():
        m = pattern.search(line)
        if m:
            pid = int(m.group(1))
            if pid not in pids:
                pids.append(pid)
    return pids


def cleanup_old_tunnels(metrics_port: int = METRICS_PORT,
                        reap_legacy: bool = False) -> int:
    """清掉遗留的 quick tunnel 进程，返回清掉的数量。

    只认两种来源，因此绝不会误伤 Windows 服务方式运行的 token 隧道
    （它用的是默认 metrics 端口 20241，且不由本脚本启动），
    也不会误伤别的项目（各自固定各自的 metrics 端口）。

    历史端口 20299 现在归 news-nokia 用，**默认只提示不杀**：
    杀了等于替隔壁项目关隧道，正是这次要修的毛病。
    """
    targets: list[tuple[int, str]] = []

    # 来源一：上次运行留下的 pidfile（由本脚本自己写，记录的是 cloudflared 的 PID）
    if PID_FILE.exists():
        try:
            targets.append((int(PID_FILE.read_text(encoding="utf-8").strip()), "pidfile"))
        except (ValueError, OSError):
            pass
        try:
            PID_FILE.unlink()
        except OSError:
            pass

    # 来源二：本项目 metrics 端口上的监听者
    for pid in _pids_listening_on(metrics_port):
        if all(pid != p for p, _ in targets):
            targets.append((pid, f"metrics 端口 {metrics_port}"))

    # 历史端口：可能是本项目的老孤儿，也可能是隔壁项目的隧道，先认人再说
    for legacy in LEGACY_METRICS_PORTS:
        if legacy == metrics_port:
            continue
        for pid in _pids_listening_on(legacy):
            if all(pid != p for p, _ in targets):
                if reap_legacy:
                    targets.append((pid, f"历史 metrics 端口 {legacy}"))
                else:
                    log(f"      [提示] 端口 {legacy} 上有 cloudflared（PID {pid}）。"
                        f"该端口已让给别的项目，本次不动它。")

    killed = 0
    for pid, src in targets:
        if not _is_cloudflared_pid(pid):
            if src == "pidfile":
                log(f"      pidfile 记录的 PID {pid} 已不存在或不是 cloudflared，忽略。")
            continue
        how = _terminate(pid)
        if how:
            log(f"      已终止遗留隧道 PID {pid}（来源：{src}，方式：{how}）。")
        else:
            log(f"      [警告] 无法终止 PID {pid}，请手动结束该 cloudflared 进程。")
        killed += 1

    return killed


def check_local(port: int) -> tuple[bool, str]:
    """确认本地服务是否在跑。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/",
                                     headers={"User-Agent": "NokiaWeb-Tunnel/1.0"})
        with opener.open(req, timeout=5) as r:
            return True, f"HTTP {r.status}，页面 {len(r.read())} 字节"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}"


def resolve_edge_ip(host: str, tries: int = 6, gap: int = 4) -> str | None:
    """解析 trycloudflare 域名到边缘 IP。

    为什么要费这个劲：域名是刚创建的，Windows DNS 客户端会缓存负结果，
    socket.getaddrinfo 往往要过一会儿才通；而 Cloudflare 自己的 NS 其实已经生效了。
    所以先试系统解析，失败就退回 nslookup 直接问 DNS 服务器。
    """
    for i in range(tries):
        try:
            return socket.getaddrinfo(host, 443, socket.AF_INET)[0][4][0]
        except Exception:
            pass
        try:
            r = subprocess.run(["nslookup", host], capture_output=True, text=True,
                               encoding="gbk", errors="replace", timeout=15)
            ips = re.findall(r"(?:\d{1,3}\.){3}\d{1,3}", r.stdout or "")
            if ips:
                return ips[-1]
        except Exception:
            pass
        if i < tries - 1:
            log(f"      …等待 DNS 生效（{i + 1}/{tries}）")
            time.sleep(gap)
    return None


def verify_public(url: str) -> tuple[bool | None, str]:
    """从本机验一次公网链路，返回 (是否成功, 描述)。None 表示本机解析受限、无法判定。

    有意直连边缘 IP 并自带 Host 头与 SNI，绕开本机 DNS 缓存问题。
    """
    host = url.split("//", 1)[1].rstrip("/")
    ip = resolve_edge_ip(host)
    if not ip:
        return None, "本机 DNS 暂时解析不出该域名"
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((ip, 443), timeout=20) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                req = (
                    f"GET / HTTP/1.1\r\nHost: {host}\r\n"
                    "User-Agent: NokiaWeb-Tunnel/1.0\r\nConnection: close\r\n\r\n"
                )
                tls.sendall(req.encode())
                buf = []
                while True:
                    chunk = tls.recv(8192)
                    if not chunk:
                        break
                    buf.append(chunk)
        raw = b"".join(buf).decode("utf-8", "replace")
        head, _, body = raw.partition("\r\n\r\n")
        status = head.splitlines()[0] if head else "无响应"
        return True, f"{status}（边缘 IP {ip}，正文 {len(body.encode())} 字节）"
    except Exception as exc:
        return False, f"直连 {ip} 失败：{type(exc).__name__}: {getattr(exc, 'reason', exc)}"


def copy_to_clipboard(text: str) -> bool:
    try:
        subprocess.run("clip", input=text, text=True, shell=True,
                       capture_output=True, timeout=10, check=False)
        return True
    except Exception:
        return False


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def stop_tunnel(metrics_port: int = METRICS_PORT) -> int:
    """停掉常驻的隧道（pidfile + 本项目 metrics 端口上的 cloudflared）。"""
    pids: list[int] = []
    if PID_FILE.exists():
        try:
            pids.append(int(PID_FILE.read_text(encoding="utf-8").strip()))
        except (ValueError, OSError):
            pass
    for pid in _pids_listening_on(metrics_port):
        if pid not in pids:
            pids.append(pid)
    stopped = 0
    for pid in pids:
        if not _is_cloudflared_pid(pid):
            continue
        how = _terminate(pid)
        if how:
            log(f"已停止隧道 PID {pid}（{how}）。")
            stopped += 1
        else:
            log(f"[警告] 无法停止 PID {pid}，请手动结束该 cloudflared 进程。")
    try:
        PID_FILE.unlink()
    except OSError:
        pass
    if not stopped:
        log("没有正在运行的隧道。")
    return 0


def _quote(arg: str) -> str:
    return '"%s"' % arg if (" " in arg or "\t" in arg) else arg


def _ps_quote(text: str) -> str:
    """PowerShell 单引号字符串。"""
    return "'" + text.replace("'", "''") + "'"


def _spawn_wmi(cmd: list[str]) -> bool:
    """用 WMI 创建进程：父进程变成 WmiPrvSE.exe，彻底脱离调用者的进程树。

    为什么不能只靠 DETACHED_PROCESS：实测在这台机器上，`--detach` 拉起的子进程
    会在发起命令结束的那一刻被一起带走（隧道开了几十秒就没了），
    而 WMI 创建出来的进程没有这个问题（news-nokia 早就是这么做的）。
    """
    if os.name != "nt":
        return False
    line = " ".join(_quote(part) for part in cmd)
    script = ("$r = ([wmiclass]'Win32_Process').Create(%s, %s); "
              "if ($r.ReturnValue -ne 0) { exit 1 }"
              % (_ps_quote(line), _ps_quote(str(ROOT_DIR))))
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=40,
        )
        return done.returncode == 0
    except Exception:                       # noqa: BLE001 没 powershell 就退回 Popen
        return False


def _spawn_popen(cmd: list[str]) -> bool:
    try:
        subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True, cwd=str(ROOT_DIR),
            creationflags=(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                           | CREATE_NO_WINDOW),
        )
        return True
    except OSError:
        return False


def _spawn_detached(cmd: list[str]) -> bool:
    if _spawn_wmi(cmd):
        return True
    log("      [提示] WMI 创建失败，退回 DETACHED_PROCESS（可能随命令结束而退出）。")
    return _spawn_popen(cmd)


def _wait_new_url(before: float, timeout: float) -> str:
    """等子进程写出一份新的 tunnel_url.txt。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _mtime(URL_FILE) != before:
            url = URL_FILE.read_text(encoding="utf-8").strip()
            if url:
                return url
        time.sleep(1)
    return ""


def _wait_tunnel_ready(url: str, metrics_port: int, timeout: float):
    """确认隧道真的连上了边缘。返回 True / None（本机判不了）/ False（确实没通）。

    为什么必须验：实测过一次「域名已分配，但 1 秒后 cloudflared 因 DNS
    SRV 解析失败退出」，此时地址是死的，直接报成功等于骗人。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pids_listening_on(metrics_port):
            return False                    # metrics 没了 = cloudflared 已退出
        ok, detail = verify_public(url)
        if ok is True:
            log(f"      公网已通：{detail}")
            return True
        if ok is None:
            # 本机 DNS 负缓存，历史上很常见；没法判定就当能用，交给真机
            log(f"      本机无法判定：{detail}")
            return None
        log(f"      还没通（{detail[:60]}），等 3 秒再看…")
        time.sleep(3)
    return False


def detach_run(args) -> int:
    """脱离当前会话重新拉起自己，**确认公网真的通了**才返回（常驻模式）。

    为什么需要它：前台跑就等于绑在终端上，终端一关隧道就没了，
    表现为「隧道莫名掉线」。DETACHED_PROCESS 拉起的子进程没有控制台，
    父进程退出、shell 被杀都影响不到它。

    为什么带重试：免费 quick tunnel 起不来多半是 DNS SRV 解析抖一下，
    重开一次就好（实测第一次死、第二次 3 秒就通）。不重试就只能靠人守着。
    """
    for attempt in range(1, 4):
        if attempt > 1:
            log(f"      第 {attempt}/3 次重试…")
            time.sleep(2)
        before = _mtime(URL_FILE)
        cmd = [sys.executable, str(Path(__file__).resolve()),
               "--port", str(args.port), "--metrics-port", str(args.metrics_port),
               "--no-verify", "--_child"]
        if args.url:
            cmd += ["--url", args.url]
        if not _spawn_detached(cmd):
            log("[错误] 无法创建后台进程。")
            return 1

        url = _wait_new_url(before, 60)
        if not url:
            log("[警告] 60 秒内没拿到域名。")
            continue
        log(f"      已分配域名：{url}")
        state = _wait_tunnel_ready(url, args.metrics_port, 25)
        if state is False:
            log("[警告] 域名已分配但公网不通，cloudflared 多半已退出，换一个重来。")
            continue

        log()
        log("=" * 60)
        log("  隧道已在后台常驻（本窗口可以关掉）")
        log(f"    {url}")
        log("  停止：python tools/quick_tunnel.py --stop")
        log(f"  日志：{LOG_FILE.relative_to(ROOT_DIR)}")
        log("=" * 60)
        return 0

    log("[错误] 三次都没起来，请看 data/tunnel.log。")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="NokiaWeb Quick Tunnel 启动器")
    parser.add_argument("--port", type=int, default=8000, help="本地服务端口（默认 8000）")
    parser.add_argument("--url", default="", help="直接指定本地源地址，覆盖 --port")
    parser.add_argument("--no-verify", action="store_true", help="跳过公网可达性验证")
    parser.add_argument("--metrics-port", type=int, default=METRICS_PORT,
                        help=f"cloudflared 的 metrics 端口（默认 {METRICS_PORT}，"
                             "按端口认人，改了才认得出孤儿）")
    parser.add_argument("--detach", action="store_true",
                        help="脱离当前会话常驻（拿到域名即返回）")
    parser.add_argument("--stop", action="store_true", help="停掉常驻的隧道")
    parser.add_argument("--reap-legacy", action="store_true",
                        help="连带清理历史 metrics 端口上的 cloudflared（可能属于别的项目）")
    parser.add_argument("--_child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    try:                                       # Windows 控制台中文输出
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if args.stop:
        return stop_tunnel(args.metrics_port)
    if args.detach:
        return detach_run(args)

    origin = args.url or f"http://127.0.0.1:{args.port}"

    log("=" * 60)
    log("  NokiaWeb Quick Tunnel")
    log(f"  本地源： {origin}")
    log("=" * 60)
    log()

    cf = find_cloudflared()
    if not cf:
        log("[错误] 找不到 cloudflared.exe。")
        log("       已查找：C:\\Program Files (x86)\\cloudflared\\cloudflared.exe")
        log("                C:\\Program Files\\cloudflared\\cloudflared.exe")
        log("                以及 PATH 中的 cloudflared")
        log()
        return 1

    log(f"[1/4] 清理遗留的隧道进程…")
    n = cleanup_old_tunnels(args.metrics_port, args.reap_legacy)
    log(f"      清理完成（终止 {n} 个）。")
    log()

    log(f"[2/4] 检查本地服务是否在跑…")
    ok, detail = check_local(args.port)
    if ok:
        log(f"      本地服务正常：{detail}")
    else:
        log(f"      [警告] 本地 {origin} 不可达：{detail}")
        log("             隧道仍会启动，但访问时会报 502。")
        log("             请先运行 start.bat 把服务起起来。")
    log()

    log("[3/4] 启动隧道，等待分配域名…")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    args_cf = [cf, "tunnel", "--url", origin, "--no-autoupdate",
               "--metrics", f"127.0.0.1:{args.metrics_port}"]

    proc = subprocess.Popen(
        args_cf, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    # 自己写 pidfile：cloudflared 的 --pidfile 实测写出的 PID 与真实进程不符，
    # 而 Popen 给的 PID 是确定的，下次启动才能准确清掉。
    try:
        PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    except OSError:
        pass

    url = None
    deadline = time.time() + 60
    try:
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            log("      | " + line.rstrip())
            if url is None:
                m = TUNNEL_RE.search(line)
                if m:
                    url = m.group(0)
                    break
    except KeyboardInterrupt:
        log("\n已被用户中断。")
        _shutdown(proc)
        return 130

    if not url:
        log()
        log("[错误] 60 秒内没拿到域名，隧道启动失败。")
        _shutdown(proc)
        return 1

    # 落盘 + 剪贴板
    try:
        URL_FILE.write_text(url + "\n", encoding="utf-8")
    except OSError:
        pass
    in_clip = copy_to_clipboard(url)

    log()
    log("=" * 60)
    log("  公网地址（有效期 = 本窗口存活期间）")
    log()
    log(f"    {url}")
    log()
    log(f"  已写入：{URL_FILE.relative_to(ROOT_DIR)}")
    if in_clip:
        log("  已复制到剪贴板，可直接粘贴。")
    log("=" * 60)

    if not args.no_verify:
        log()
        log("[4/4] 验证公网可达性…")
        vok, vdetail = verify_public(url)
        if vok is True:
            log(f"      公网已通：{vdetail}")
            log("      在电脑浏览器打开该地址，应该看到「访问口令」页。")
        elif vok is None:
            log(f"      无法从本机判定：{vdetail}")
            log("      这是本机 DNS 缓存导致的，不影响 Opera Mini（它从海外解析）。")
            log("      直接让 Nokia 真机试即可，或在电脑浏览器里手动打开确认。")
        else:
            log(f"      [警告] 验证失败：{vdetail}")
            log("      tunnel 已建立但本机连不上边缘，常见原因是本机代理/防火墙。")
            log("      请先用电脑浏览器试一次；若也打不开再考虑排查网络。")
    else:
        log()
        log("[4/4] 已跳过公网验证。")

    log()
    log("-" * 60)
    log("  Nokia 220 4G 上的操作顺序：")
    log(f"    1. Opera Mini 打开  {url}")
    log("    2. 输入访问口令，回车")
    log("    3. 之后靠书签进入，不用再输域名")
    log()
    log("  提醒：建议先在电脑浏览器打开一次确认是「访问口令」页；")
    log("        Opera Mini 上不要输入任何 API Key。")
    log("-" * 60)
    log()
    log("隧道运行中… 按 Ctrl+C 停止。")
    log()

    # 持续转发日志，直到退出
    try:
        while True:
            line = proc.stdout.readline()
            if not line:
                break
            log("      | " + line.rstrip())
    except KeyboardInterrupt:
        log("\n正在停止隧道…")
    finally:
        _shutdown(proc)

    log("隧道已停止。")
    return 0


def _shutdown(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    for f in (PID_FILE,):
        try:
            f.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
