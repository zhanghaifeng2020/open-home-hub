#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-5180}"
VENV_DIR="$ROOT_DIR/.venv"

echo "=========================================="
echo "  全屋智能中控 · Open Home Hub 一键启动"
echo "=========================================="

# 1. Find Python 3.10+
PY_BIN=""
for candidate in python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PY_BIN="$(command -v "$candidate")"
    break
  fi
done
if [ -z "$PY_BIN" ]; then
  echo "❌ 未找到 Python 3，请先安装 Python 3.10+ (https://www.python.org/downloads/)"
  exit 1
fi
echo "✅ 使用 Python: $PY_BIN"

# 2. Create virtualenv & install dependencies
if [ ! -d "$VENV_DIR" ]; then
  echo "📦 正在创建独立运行环境 (.venv)..."
  "$PY_BIN" -m venv "$VENV_DIR"
fi
echo "📦 正在检查并安装依赖..."
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet -r "$ROOT_DIR/requirements.txt"

# 3. Open setup page automatically once port is ready
URL="http://127.0.0.1:${PORT}/"
(
  for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
      if command -v open >/dev/null 2>&1; then
        open "$URL"
      elif command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$URL"
      fi
      break
    fi
    sleep 0.5
  done
) &

echo "🚀 正在启动全屋智能中控: $URL"
echo "   首次启动会自动打开配置向导，逐项输入地址与密码、测试通过即可使用。"
cd "$ROOT_DIR/app"
exec "$VENV_DIR/bin/python" -m uvicorn server:app --host 0.0.0.0 --port "$PORT"
