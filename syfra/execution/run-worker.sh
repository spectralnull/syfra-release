#!/usr/bin/env bash
set -euo pipefail
umask 077
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$project"
root=${SYFRA_STRATEGY_STATE_DIR:-${ZUSTMME_STATE_DIR:-../zustmme/.state}}
if [[ ${1:-} == bybit ]]; then
  exec "${SYFRA_EXECUTION_PYTHON:-python3}" -B -m execution.venue_worker \
    --state-dir "${SYFRA_EXECUTION_DIR:-$root/live}" \
    --signals-db "$root/monitor/signals.sqlite3" --factory "$root/factory.json" --venue bybit
fi
exec "${SYFRA_EXECUTION_PYTHON:-python3}" -B -m execution.worker \
  --state-dir "${SYFRA_EXECUTION_DIR:-$root/live}" \
  --signals-db "$root/monitor/signals.sqlite3" --factory "$root/factory.json" run
