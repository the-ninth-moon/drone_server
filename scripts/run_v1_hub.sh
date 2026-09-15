#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-${ROOT_DIR}/.venv/bin/python}"
V1_WEB_HOST="${V1_WEB_HOST:-0.0.0.0}"
V1_WEB_PORT="${V1_WEB_PORT:-8080}"
V1_UDP_HOST="${V1_UDP_HOST:-0.0.0.0}"
V1_UDP_PORT="${V1_UDP_PORT:-8081}"
export V1_WEB_HOST V1_WEB_PORT V1_UDP_HOST V1_UDP_PORT

if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "Missing V1 Hub environment: ${PYTHON_BIN}" >&2
  echo "Create it with: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 2
fi

cd "${ROOT_DIR}"
exec "${PYTHON_BIN}" -m uvicorn hub_v1.web_main:app --host "${V1_WEB_HOST}" --port "${V1_WEB_PORT}"
