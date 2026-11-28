#!/bin/sh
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
