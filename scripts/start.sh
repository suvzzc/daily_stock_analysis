#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

usage() {
  cat <<'EOF'
Usage:
  ./scripts/start.sh [mode] [-- <extra args passed to python main.py>]

Modes:
  web        Start Web UI only (default)      -> python main.py --webui-only
  web+run    Start Web UI + run analysis      -> python main.py --webui
  run        Run analysis once (no web)       -> python main.py
  schedule   Run scheduled mode               -> python main.py --schedule
  market     Market review only               -> python main.py --market-review
  serve      API server only (no auto run)    -> python main.py --serve-only

Examples:
  ./scripts/start.sh
  ./scripts/start.sh web+run -- --stocks 600519,AAPL
  ./scripts/start.sh serve -- --host 127.0.0.1 --port 8000
  ./scripts/start.sh schedule

Notes:
  - This script uses a local virtualenv at ./.venv
  - The app loads environment variables from ./.env automatically.
EOF
}

MODE="${1:-web}"
shift || true

# Optional separator: everything after -- is passed to python unchanged.
EXTRA_ARGS=()
if [[ "${1:-}" == "--" ]]; then
  shift
  EXTRA_ARGS=("$@")
elif [[ "$#" -gt 0 ]]; then
  EXTRA_ARGS=("$@")
fi

case "$MODE" in
  -h|--help|help)
    usage
    exit 0
    ;;
esac

if [[ ! -f ".env" ]]; then
  echo "ERROR: .env not found."
  echo "Create it first:"
  echo "  cp .env.example .env"
  echo
  echo "Then edit .env and fill at least:"
  echo "  - STOCK_LIST"
  echo "  - one LLM key (e.g. GEMINI_API_KEY / AIHUBMIX_KEY / OPENAI_API_KEY / OLLAMA_API_BASE)"
  exit 1
fi

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "ERROR: python3 not found. Please install Python 3.10+."
  exit 1
fi

VENV_PY="./.venv/bin/python"

if [[ ! -x "$VENV_PY" ]]; then
  echo "ERROR: virtualenv not found at ./.venv"
  echo
  echo "Install it first (example using a faster mirror):"
  echo "  python3 -m venv .venv"
  echo "  ./.venv/bin/python -m pip install -U pip setuptools wheel \\"
  echo "    -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn"
  echo "  ./.venv/bin/pip install -r requirements.txt \\"
  echo "    -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn"
  exit 1
fi

CMD_ARGS=()
case "$MODE" in
  web)
    CMD_ARGS=(--webui-only)
    ;;
  web+run)
    CMD_ARGS=(--webui)
    ;;
  run)
    CMD_ARGS=()
    ;;
  schedule)
    CMD_ARGS=(--schedule)
    ;;
  market)
    CMD_ARGS=(--market-review)
    ;;
  serve)
    CMD_ARGS=(--serve-only)
    ;;
  *)
    echo "ERROR: unknown mode: $MODE"
    echo
    usage
    exit 2
    ;;
esac

if [[ "$MODE" == "web" || "$MODE" == "web+run" ]]; then
  if ! command -v npm >/dev/null 2>&1; then
    echo "ERROR: npm not found, but web mode requires Node.js/npm to build frontend."
    echo "Install Node.js (example on Ubuntu):"
    echo "  sudo apt-get update && sudo apt-get install -y nodejs npm"
    echo
    echo "Or disable auto build in .env and build manually later:"
    echo "  WEBUI_AUTO_BUILD=false"
    exit 1
  fi
fi

echo "==> Starting: $VENV_PY main.py ${CMD_ARGS[*]} ${EXTRA_ARGS[*]}"
exec "$VENV_PY" main.py "${CMD_ARGS[@]}" "${EXTRA_ARGS[@]}"

