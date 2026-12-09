#!/usr/bin/env bash
# Samsung Galaxy A24 (Termux + tmux) icin ustel geri cekilmeli (backoff) surec gozetmeni
# Kullanim:
#   tmux new -s bot "bash scripts/run_bot_supervised.sh"
#   (opsiyonel test ortami: ENV_FILE=.env.dev bash scripts/run_bot_supervised.sh)

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_DIR}" || exit 1

ENV_FILE="${ENV_FILE:-.env}"
PYTHON_BIN="${PYTHON_BIN:-${PROJECT_DIR}/venv/bin/python}"
if [ ! -x "${PYTHON_BIN}" ]; then
    PYTHON_BIN="$(command -v python3 || command -v python)"
fi

MIN_BACKOFF=15
MAX_BACKOFF=300
HEALTHY_RESET_SEC=600
BACKOFF="${MIN_BACKOFF}"
STOP_REQUESTED=0

# Termux uyanik kilidi varsa aktif et
if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock || true
fi

# .env icinden opsiyonel HEALTHCHECKS_PING_URL oku
HC_URL="${HEALTHCHECKS_PING_URL:-}"
if [ -z "${HC_URL}" ] && [ -f "${ENV_FILE}" ]; then
    HC_URL="$(grep -E '^HEALTHCHECKS_PING_URL=' "${ENV_FILE}" | tail -n 1 | cut -d'=' -f2- | tr -d '"''' ')"
fi

ping_hc_fail() {
    local msg="$1"
    if [ -n "${HC_URL}" ] && command -v curl >/dev/null 2>&1; then
        curl -fsS -m 5 --retry 2 -X POST --data-raw "${msg}" "${HC_URL%/}/fail" >/dev/null 2>&1 || true
    fi
}

cleanup() {
    STOP_REQUESTED=1
    echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] Durdurma sinyali alindi, gozetmen kapatiliyor..."
    if [ -n "${BOT_PID:-}" ] && kill -0 "${BOT_PID}" 2>/dev/null; then
        kill -INT "${BOT_PID}" 2>/dev/null || true
        wait "${BOT_PID}" 2>/dev/null || true
    fi
    exit 0
}
trap cleanup INT TERM

echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] Supervisor basladi | ENV=${ENV_FILE} | PY=${PYTHON_BIN}"

while [ "${STOP_REQUESTED}" -eq 0 ]; do
    START_TS="$(date +%s)"
    echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] QuantSignalBot baslatiliyor..."

    PYTHONPATH="${PROJECT_DIR}" "${PYTHON_BIN}" -m scripts.run_paper_bot --env-file "${ENV_FILE}" --loop &
    BOT_PID=$!
    wait "${BOT_PID}"
    EXIT_CODE=$?
    BOT_PID=""

    if [ "${STOP_REQUESTED}" -eq 1 ] || [ "${EXIT_CODE}" -eq 0 ] || [ "${EXIT_CODE}" -eq 130 ]; then
        echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] Temiz cikis (kod=${EXIT_CODE}). Gozetmen sonlandi."
        break
    fi

    END_TS="$(date +%s)"
    UPTIME=$((END_TS - START_TS))
    if [ "${UPTIME}" -ge "${HEALTHY_RESET_SEC}" ]; then
        BACKOFF="${MIN_BACKOFF}"
    fi

    MSG="QuantSignalBot coktu (kod=${EXIT_CODE}, uptime=${UPTIME}s). ${BACKOFF}s sonra yeniden baslatilacak."
    echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] UYARI: ${MSG}"
    ping_hc_fail "${MSG}"

    sleep "${BACKOFF}"
    NEXT_BACKOFF=$((BACKOFF * 2))
    if [ "${NEXT_BACKOFF}" -gt "${MAX_BACKOFF}" ]; then
        BACKOFF="${MAX_BACKOFF}"
    else
        BACKOFF="${NEXT_BACKOFF}"
    fi
done
