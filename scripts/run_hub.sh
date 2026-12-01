#!/usr/bin/env bash
# Start the LAN Hub: browser on :8080, vehicle agents on UDP :8081.
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-${ROOT_DIR}/.venv/bin/python}"
HUB_WEB_HOST="${HUB_WEB_HOST:-0.0.0.0}"
HUB_WEB_PORT="${HUB_WEB_PORT:-8080}"
HUB_UDP_HOST="${HUB_UDP_HOST:-0.0.0.0}"
HUB_UDP_PORT="${HUB_UDP_PORT:-8081}"
export HUB_WEB_HOST HUB_WEB_PORT HUB_UDP_HOST HUB_UDP_PORT

# uvicorn>=0.35 and websockets>=15 require Python 3.9 or newer, so an
# environment built from an older `python3` (for example Ubuntu 20.04's 3.8)
# must fail with a clear message instead of a resolution error from pip.
_python_supported() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'
}

if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "Missing Hub environment: ${PYTHON_BIN}" >&2
  echo "The Hub needs Python 3.9 or newer. Create the environment with one of:" >&2
  for candidate in python3.13 python3.12 python3.11 python3.10 python3.9 python3; do
    command -v "${candidate}" >/dev/null 2>&1 || continue
    if _python_supported "${candidate}"; then
      echo "  ${candidate} -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
      break
    fi
  done
  exit 2
fi

if ! _python_supported "${PYTHON_BIN}"; then
  echo "The Hub environment uses $("${PYTHON_BIN}" -V 2>&1), but the dependencies need Python 3.9+." >&2
  echo "Recreate it, for example: python3.9 -m venv --clear .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 2
fi

cd "${ROOT_DIR}"
exec "${PYTHON_BIN}" -m uvicorn hub.web_main:app --host "${HUB_WEB_HOST}" --port "${HUB_WEB_PORT}"
