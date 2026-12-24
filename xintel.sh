#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="${ROOT}${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUTF8=1

if [[ -x "${ROOT}/.venv/bin/python" ]]; then
  exec "${ROOT}/.venv/bin/python" -m x_intel "$@"
elif command -v python3 >/dev/null 2>&1; then
  exec python3 -m x_intel "$@"
else
  exec python -m x_intel "$@"
fi
