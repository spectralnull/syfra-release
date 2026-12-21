#!/usr/bin/env bash
# Use the installed motor while loading Syfra's adapters before the native workers.
set -euo pipefail
runtime=${1:?}
shift
syfra=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
projects=${ZUSTMME_PROJECTS_DIR:-"$HOME/Projects"}
engine=${ALGOMAKER_PYTHON:-"$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python"}
qi=${QUANTINSIGHT_ROOT:-"$syfra/../quantinsight-lite"}
deps=${QI_EXTRA_PACKAGES:-"$projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"}
module=factory
if [[ "$1" == monitor ]]; then module=monitor; fi
export QUANTINSIGHT_ROOT="$qi" SYFRA_STRATEGY_RUNTIME_DIR="$runtime"
export PYTHONPATH="$qi/src:$runtime/$module:$runtime:$syfra:$deps"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
exec "$engine" -B -m research.worker "$@"
