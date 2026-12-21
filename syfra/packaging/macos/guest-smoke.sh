#!/usr/bin/env bash
# Fixture determinística; a campanha, carteira e ledger deste ensaio usam um diretório temporário.
set -Eeuo pipefail
kit=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
env_file="$HOME/.config/syfra-mac/runtime.env"
[[ -f $env_file ]] || { echo 'Instale o kit dentro da VM antes do teste.' >&2; exit 1; }
# runtime.env é escrito pelo instalador, sem credenciais e sem valores fornecidos pelo agente.
set -a
# shellcheck disable=SC1090
source "$env_file"
set +a
cd "$kit/payload/syfra"
export PYTHONPATH="$SYFRA_STRATEGY_RUNTIME_DIR:$QUANTINSIGHT_ROOT/src:$QI_EXTRA_PACKAGES"
"$ALGOMAKER_PYTHON" -B - <<'PY'
import sys
import unittest
from contextlib import closing
from research.official_motor import OfficialMotor
from research.tests.test_sma_pipeline import SmaPipeline
from research.tests.test_occ_pipeline import OccPipeline
from test_strategy_rules import TestPolicy

with closing(OfficialMotor()) as motor:
    init = motor.invoke({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "syfra-smoke", "version": "1"},
    }})
    if "serverInfo" not in init.get("result", {}):
        sys.exit("O MCP nativo do AlgoMaker não completou a inicialização.")
    motor.invoke({"jsonrpc": "2.0", "method": "notifications/initialized"})
    tools = motor.invoke({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    if not any(t.get("name") == "capacidades" for t in tools.get("result", {}).get("tools", [])):
        sys.exit("O MCP não publicou a ferramenta capacidades exigida pelo /pesquisa.")
    print("MCP do AlgoMaker inicializado; ferramenta capacidades publicada.")

suite = unittest.defaultTestLoader.loadTestsFromTestCase(SmaPipeline)
suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(OccPipeline))
suite.addTest(TestPolicy("test_two_hour_closed_wicks_give_directional_receipts_and_honor_close_deadline"))
result = unittest.TextTestRunner(verbosity=2).run(suite)
if result.testsRun < 3 or result.skipped:
    sys.exit("O ensaio nativo de Factory e Monitor Paper não foi executado integralmente.")
sys.exit(0 if result.wasSuccessful() else 1)
PY
