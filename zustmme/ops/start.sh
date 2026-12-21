#!/usr/bin/env bash
# Start or restore the two research services with their persisted admission policy.
set -euo pipefail
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
exec /usr/bin/python3 -B "$project/ops/control.py" --state-dir "${ZUSTMME_STATE_DIR:-$project/.state}" bootstrap
