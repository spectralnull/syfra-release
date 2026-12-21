#!/usr/bin/env bash
# Research only. No policy commands, services, orders, or communications with accounts.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
worker="${SYFRA_STRATEGY_RUNTIME_DIR:-$PWD/../zustmme}"
projects="${ZUSTMME_PROJECTS_DIR:-$HOME/Projects}"
engine="${ALGOMAKER_PYTHON:-$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python}"
export QUANTINSIGHT_ROOT="${QUANTINSIGHT_ROOT:-$(realpath ../quantinsight-lite)}"
deps="${QI_EXTRA_PACKAGES:-$projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages}"
out="$PWD/.state/validacao-v6"
paths="$PWD:$worker/factory:$worker:$deps"
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$QUANTINSIGHT_ROOT/src:$paths"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
mkdir -p "$out"
mode=${1:-help}
if [[ $# -gt 0 ]]; then shift; fi
run_validation_module() {
  local module=$1
  shift
  "$engine" -m "research.sweep_validation.$module" "$@"
}
run_validation_monitor() {
  PYTHONPATH="$QUANTINSIGHT_ROOT/src:$worker/monitor:$paths" run_validation_module "$@"
}
case "$mode" in
  audit|inventory|signals|selection|control|analysis|integrity|prepare_controls|publish)
    run_validation_module "$mode" "$@" ;;
  public)
    run_validation_module collect --public "$@"
    run_validation_module receipts --public ;;
  wallet) run_validation_monitor portfolio ;;
  test)
    run_validation_module test_factory
    run_validation_monitor test_monitor ;;
  offline)
    run_validation_module audit
    run_validation_module inventory
    run_validation_module receipts
    run_validation_module signals --workers "${WORKERS:-8}"
    run_validation_module selection train --workers "${WORKERS:-4}"
    run_validation_module selection forward --workers "${WORKERS:-4}"
    run_validation_module control --workers "${WORKERS:-4}" --seeds "${SEEDS:-1000}"
    run_validation_monitor portfolio
    run_validation_module analysis
    run_validation_module integrity
    run_validation_module publish ;;
  *)
    echo 'bash research/sweep_validation/run.sh {audit|public|offline|signals|inventory|selection|control|wallet|analysis|test|integrity|publish}'
    ;;
esac
