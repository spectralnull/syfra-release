#!/usr/bin/env bash
set -euo pipefail
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
role=${1:?}
state=${2:-}
if [[ "$role" != prepare-research && "$role" != occ-example && -z "$state" ]]; then exit 2; fi
projects=${ZUSTMME_PROJECTS_DIR:-"$HOME/Projects"}
engine=${ALGOMAKER_PYTHON:-"$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python"}
qi=${QUANTINSIGHT_ROOT:-"$projects/quantum/quantinsight"}
deps=${QI_EXTRA_PACKAGES:-"$projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"}
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$project:$qi/src:$deps" OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
"$engine" -B -c '
from importlib.metadata import version
try:
    import plotly
except ImportError:
    raise SystemExit("Install ops/requirements-occ.txt in the worker environment or set QI_EXTRA_PACKAGES.")
import quantinsight.structure_flow.bybit_factory
if version("mm-engine") != "0.0.219":
    raise SystemExit("Expected mm-engine 0.0.219")
'
case "$role" in
    occ-example) exec "$engine" -B "$qi/scripts/occ_ema_example.py" --algomaker ;;
    replay-v6) shift; exec "$engine" -B "$project/factory/replay_v6.py" "$@" ;;
    availability-v6) shift; exec "$engine" -B "$project/factory/v6_availability.py" "$@" ;;
    research-grammar) exec "$engine" -B "$project/native_entries.py" ;;
    prepare-research) exec "$engine" -B "$project/factory/prepare_research.py" ;;
    publish-policy) exec "$engine" -B "$project/factory/campaign.py" --state-dir "$state" --publish-execution-policy ;;
    factory) exec "$engine" -B "$project/factory/campaign.py" --state-dir "$state" --workers "${3:-3}" ;;
    monitor) exec "$engine" -B "$project/monitor/paper.py" --state-dir "$state" ;;
    *) exit 2 ;;
esac
