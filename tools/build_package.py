#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NokiaWeb 发布包构建工具（可复用）

把本仓库打成一个「换台机器就能跑」的发布目录，并压成 zip。

设计上刻意做了两件事：
  1. **绝不打包 data/**（里面有真实 API Key 与历史会话）；
  2. 构建完成后**反向扫描**整个产物，确认本机的 api_key / access_code 确实没混进去。
     这一条不是多余的——凭据泄露是这类打包脚本最容易犯且最难发现的错。

用法：
    python tools/build_package.py                 # 生成 dist/nokiaweb/ 与 zip
    python tools/build_package.py --no-zip        # 只要目录
    python tools/build_package.py --out D:/pkg    # 换个输出位置
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_NAME = "nokiaweb"

# 要拷进发布包的（源相对路径 → 包内相对路径）
COPY_ITEMS = [
    ("src/app.py", "src/app.py"),
    ("src/imgproc.py", "src/imgproc.py"),
    ("src/templates/auth.html", "src/templates/auth.html"),
    ("src/templates/chat.html", "src/templates/chat.html"),
    ("src/templates/key.html", "src/templates/key.html"),
    ("src/templates/sessions.html", "src/templates/sessions.html"),
    ("src/static/style.css", "src/static/style.css"),
    ("tools/selftest.py", "tools/selftest.py"),
    ("tools/operamini_probe.py", "tools/operamini_probe.py"),
    ("tools/quick_tunnel.py", "tools/quick_tunnel.py"),
    ("README.md", "README.md"),
    ("docs/需求与实现规范.md", "docs/需求与实现规范.md"),
    ("docs/公网接入指南.md", "docs/公网接入指南.md"),
]

# 发布包里必须为空 Key / 空口令的配置模板（与 src/app.py 的 DEFAULT_CONFIG 对齐）
CONFIG_EXAMPLE = {
    "api_key": "",
    "api_url": "https://api.deepseek.com/anthropic/v1/messages",
    "model": "deepseek-flash",
    "max_tokens": 600,
    "timeout": 25,
    "visible_messages": 6,
    "history_limit": 20,
    "web_search": True,
    "web_search_max_uses": 2,
    "image_result_max": 2,
    "image_thumb_px": 220,
    "image_fetch_timeout": 5,
    # 识图模型（GLM-4.6V-Flash）：发布包里必须是空 Key，首次部署手填
    "vision_api_url": "https://open.bigmodel.cn/api/paas/v4/chat/completions",
    "vision_model": "glm-4.6v-flash",
    "vision_api_key": "",
    "vision_timeout": 15,
    "vision_max_image_px": 448,
    "vision_bridge": False,
    "image_search": "official",
    "image_search_max": 2,
    "image_search_timeout": 6,
    "image_query_plan": True,
    "image_web_first": True,
    "image_search_budget": 10,
    "image_ddgs_backend": "bing",
    "image_ddgs_timeout": 4,
    "image_safebooru_timeout": 2.5,
    "image_blocked_hosts": [],
    # 可选 Parallel Images API：provider=parallel 且 api_key 非空才启用
    "image_search_api": {
        "provider": "off",
        "api_key": "",
        "mode": "fast",
        "timeout": 5,
        "max_results": 10,
    },
    "search_default": "deepseek",
    "search_providers": {
        "deepseek": {"type": "deepseek", "label": "官方"},
        "tavily": {
            "type": "tavily",
            "base_url": "https://api.tavily.com",
            "api_key": "",
            "model": "tavily",
            "timeout_s": 20,
            "max_results": 5,
            "search_depth": "basic",
        },
        "exa": {
            "type": "exa",
            "base_url": "https://api.exa.ai",
            "api_key": "",
            "model": "exa",
            "timeout_s": 20,
            "max_results": 5,
            "search_type": "auto",
            "max_characters": 1000,
        },
    },
    "access_code": "",
    "proxy": "",
}

START_BAT = r"""@echo off
rem ============================================================
rem  NokiaWeb 启动器
rem  作用：先杀掉占用端口的旧进程，再启动服务
rem  用法：双击运行；或  start.bat [端口] [监听地址]
rem  注意：本文件以 GBK(cp936) 编码保存，转成 UTF-8 会导致中文乱码
rem ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0.."

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"
set "HOST=%~2"
if "%HOST%"=="" set "HOST=127.0.0.1"

echo ============================================================
echo   NokiaWeb
echo   端口 %PORT%    监听 %HOST%
echo ============================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 在 PATH 里找不到 python。
    echo        请先安装 Python 3.10 或更高版本，或把 python.exe 所在目录加入 PATH。
    echo.
    pause
    exit /b 1
)

echo [1/3] 清理占用 %PORT% 端口的旧进程 ...
set "KILLED=0"
for /f "tokens=5" %%P in ('netstat -ano ^| findstr "LISTENING" ^| findstr ":%PORT% "') do (
    echo       发现进程 PID %%P，正在终止 ...
    taskkill /F /PID %%P >nul 2>&1
    set "KILLED=1"
)
if "!KILLED!"=="0" echo       端口空闲，无需清理。

echo.
echo [2/3] 等待端口释放 ...
set /a WAIT=0
:WAITLOOP
netstat -ano | findstr "LISTENING" | findstr ":%PORT% " >nul 2>&1
if errorlevel 1 goto PORTOK
set /a WAIT+=1
if !WAIT! GEQ 10 (
    echo       [警告] 等待 10 秒仍被占用，仍尝试启动。
    goto PORTOK
)
ping -n 2 127.0.0.1 >nul
goto WAITLOOP
:PORTOK
echo       端口已就绪。

echo.
echo [3/3] 启动服务 ...
echo.
echo       访问地址： http://%HOST%:%PORT%/
echo       首次使用请在浏览器里填入 DeepSeek API Key
echo       停止服务：在本窗口按 Ctrl+C
echo ============================================================
echo.

python src\app.py --host %HOST% --port %PORT%

echo.
echo ============================================================
echo   服务已退出。若上方有报错信息，请截图保留。
echo ============================================================
pause
"""

START_SH = """#!/bin/sh
# NokiaWeb 启动脚本（Linux）
# 用法：./deploy/start.sh [端口] [监听地址]
set -e
cd "$(dirname "$0")/.."

PORT="${1:-8000}"
HOST="${2:-127.0.0.1}"

if ! command -v python3 >/dev/null 2>&1; then
    echo "[错误] 找不到 python3，请先安装 Python 3.10 或更高版本。" >&2
    exit 1
fi

echo "NokiaWeb 启动中：http://${HOST}:${PORT}/"
exec python3 src/app.py --host "$HOST" --port "$PORT"
"""

SYSTEMD_UNIT = """[Unit]
Description=NokiaWeb - 极简 AI 对话页（Opera Mini 兼容）
Documentation=file:///opt/nokiaweb/README.md
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
# 建议换成专用的低权限账户，别用 root
User=nokiaweb
Group=nokiaweb
WorkingDirectory=/opt/nokiaweb
ExecStart=/usr/bin/python3 /opt/nokiaweb/src/app.py --host 127.0.0.1 --port 8000
Restart=always
RestartSec=3

# 只允许写 data/，其余目录只读
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/nokiaweb/data

StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
"""

FRPC_EXAMPLE = """# ============================================================
#  NokiaWeb 的 frp 客户端配置示例
#
#  拓扑：
#    功能机 Opera Mini → Opera 转码服务器(海外) → frps(你的公网服务器)
#                                                   ↓
#                                            frpc → 本机 127.0.0.1:8000
#
#  app.py 绑 127.0.0.1 就够了，不用绑 0.0.0.0：frpc 与本服务同机时
#  走回环网络转发，更安全。
#
#  frp 0.52 及以上用 TOML（本文件默认写法）；
#  0.51 及更早版本是 INI 格式，见文件末尾。
# ============================================================

serverAddr = "换成你的 frps 地址"
serverPort = 7000
auth.token = "换成你的 frp token"

# ---- 方案一：TCP 转发（最通用，frps 那边不用配域名）----------
# 启动后访问 http://你的frps地址:18000/
[[proxies]]
name = "nokiaweb"
type = "tcp"
localIP = "127.0.0.1"
localPort = 8000
remotePort = 18000

# ---- 方案二：HTTP 转发（需要域名 + frps 配 vhostHTTPPort）----
# 取消下面的注释即可启用；两种方案可以同时开。
#
# [[proxies]]
# name = "nokiaweb-http"
# type = "http"
# localIP = "127.0.0.1"
# localPort = 8000
# customDomains = ["ai.example.com"]


# ============================================================
#  附：frp 0.51 及更早版本的 INI 写法
# ============================================================
#
# [common]
# server_addr = 换成你的 frps 地址
# server_port = 7000
# token = 换成你的 frp token
#
# [nokiaweb]
# type = tcp
# local_ip = 127.0.0.1
# local_port = 8000
# remote_port = 18000
"""

def say(msg: str = "") -> None:
    print(msg, flush=True)


def _iter_secret_values(obj):
    """递归找出配置里所有 api_key / access_code（含 search_providers 下的）。"""
    if isinstance(obj, dict):
        for key, val in obj.items():
            if key in ("api_key", "access_code", "vision_api_key") and isinstance(val, str):
                yield val
            elif isinstance(val, (dict, list)):
                yield from _iter_secret_values(val)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_secret_values(item)


def collect_local_secrets() -> list[str]:
    """读出本机的真实凭据，用于构建后反向扫描。"""
    secrets: list[str] = []
    seen = set()
    cfg_path = ROOT / "data" / "config.json"
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            for val in _iter_secret_values(cfg):
                val = str(val or "").strip()
                if len(val) >= 4 and val not in seen:   # 太短的值容易误报，跳过
                    seen.add(val)
                    secrets.append(val)
        except (OSError, ValueError):
            pass
    return secrets


def build(out_dir: Path, make_zip: bool) -> int:
    pkg = out_dir / PKG_NAME
    # 刻意**不用** shutil.rmtree 先清空：删除是不可逆操作，而且会触发环境的批量删除确认。
    # 文件集合是确定的，直接就地覆盖即可；万一目录里有不属于本次构建的残留文件，
    # 构建结束后会列出来让使用者自己决定，而不是替他删掉。
    pkg.mkdir(parents=True, exist_ok=True)
    written: set[Path] = set()

    say("=" * 60)
    say(f"  构建发布包：{pkg}")
    say("=" * 60)
    say()

    # 1) 源码与文档
    missing = []
    for src_rel, dst_rel in COPY_ITEMS:
        src = ROOT / src_rel
        if not src.exists():
            missing.append(src_rel)
            continue
        dst = pkg / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        written.add(dst)
        say(f"  + {dst_rel}")
    if missing:
        say()
        say(f"[失败] 缺少源文件：{', '.join(missing)}")
        return 1

    # 2) 部署脚本
    say()
    deploy = pkg / "deploy"
    deploy.mkdir(exist_ok=True)

    # start.bat 必须 GBK + CRLF：本机 OEMCP=936，cmd.exe 按该代码页解析批处理，
    # 存成 UTF-8 会让所有中文提示变成乱码。
    bat = deploy / "start.bat"
    bat.write_bytes(START_BAT.replace("\n", "\r\n").encode("gbk"))
    written.add(bat)
    say("  + deploy/start.bat        (GBK + CRLF)")

    sh = deploy / "start.sh"
    sh.write_bytes(START_SH.replace("\n", "\n").encode("utf-8"))
    written.add(sh)
    say("  + deploy/start.sh")

    svc = deploy / "nokiaweb.service"
    svc.write_text(SYSTEMD_UNIT, encoding="utf-8")
    written.add(svc)
    say("  + deploy/nokiaweb.service")

    frpc = deploy / "frpc.toml.example"
    frpc.write_text(FRPC_EXAMPLE, encoding="utf-8")
    written.add(frpc)
    say("  + deploy/frpc.toml.example")

    # 3) 空凭据的配置模板
    example = pkg / "config.example.json"
    example.write_text(
        json.dumps(CONFIG_EXAMPLE, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    written.add(example)
    say("  + config.example.json     (api_key 与 access_code 均为空)")

    # 4) 反向扫描：本机凭据绝不能出现在产物里
    say()
    say("  检查凭据是否泄露 …")
    secrets = collect_local_secrets()
    if not secrets:
        say("    本机没有可检查的凭据（data/config.json 缺失或为空），跳过。")
    else:
        hits = []
        for path in pkg.rglob("*"):
            if not path.is_file():
                continue
            try:
                blob = path.read_bytes()
            except OSError:
                continue
            for secret in secrets:
                if secret.encode("utf-8") in blob:
                    hits.append(path.relative_to(pkg))
                    break
        if hits:
            say(f"    [失败] 以下文件里出现了本机凭据（已判定为构建失败）：")
            for p in hits:
                say(f"      {p}")
            say("    请先清理相应文件再重新构建。")
            return 1
        say(f"    通过 —— {len(secrets)} 项凭据均未出现在产物中。")

    # 5) 结构核对 + 残留检查
    say()
    say("  产物结构：")
    for path in sorted(written):
        say(f"    {str(path.relative_to(pkg)):<42} {path.stat().st_size:>7} 字节")

    leftovers = [
        p for p in pkg.rglob("*")
        if p.is_file() and p not in written and p.suffix != ".zip"
    ]
    if leftovers:
        say()
        say("  [注意] 目录里还有不属于本次构建的文件，**没有动它们**：")
        for p in leftovers:
            say(f"    {p.relative_to(pkg)}")
        say("    确认无用后请自行清理——构建脚本不做删除。")

    if make_zip:
        stamp = time.strftime("%Y%m%d")
        zip_path = out_dir / f"{PKG_NAME}-{stamp}.zip"
        # 只打包本次构建写出的文件，残留文件不会溜进 zip
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(written):
                zf.write(path, Path(PKG_NAME) / path.relative_to(pkg))
        say()
        say(f"  已打包：{zip_path}  ({zip_path.stat().st_size} 字节)")

    say()
    say("=" * 60)
    say("  构建完成")
    say("=" * 60)
    return 0


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="构建 NokiaWeb 发布包")
    parser.add_argument("--out", default="", help="输出目录（默认 项目根/dist）")
    parser.add_argument("--no-zip", action="store_true", help="只生成目录，不压 zip")
    args = parser.parse_args()

    out_dir = Path(args.out).resolve() if args.out else (ROOT / "dist")
    out_dir.mkdir(parents=True, exist_ok=True)
    return build(out_dir, not args.no_zip)


if __name__ == "__main__":
    sys.exit(main())
