#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  echo "[PHAETHON] 未检测到 .venv 虚拟环境，请先运行 ./scripts/install_macos_app.sh 或创建 Python 3.11 venv。"
  read -r -p "按回车键退出..."
  exit 1
fi

exec "$ROOT/.venv/bin/python" "$ROOT/main.py" "$@"
