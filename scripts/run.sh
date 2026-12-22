#!/usr/bin/env bash
# 源码方式启动 PowerLens；额外参数原样透传，例如 ./scripts/run.sh --port 9000
set -euo pipefail
cd "$(dirname "$0")/.."

if ! python3 -c "import psutil" >/dev/null 2>&1; then
  echo "缺少依赖 psutil，正在安装…"
  python3 -m pip install --user psutil
fi

exec python3 -m powerlens "$@"
