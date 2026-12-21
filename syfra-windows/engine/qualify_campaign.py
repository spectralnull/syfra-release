"""Offline native acceptance of the Factory process pool and a Paper Monitor on one synthetic listing."""
from datetime import datetime, timezone
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from windows_locks import install
install()

VERSION = "0.0.223"
# Observed by compiling the common default preset with the official 0.0.223 Linux wheel.
EXPECTED = {
    "engine": VERSION,
    "ruleHash": "8d974828ba96a0fb444ca18b23e4bc1c9ae9121ad92ab43ec9cffd1644f7d771",
    "modelsHash": "8ad81492acae8d1be5ade9ff6e954684923526daf1d7e2a6d7abf0c5494ef846",
    "factory": "completed", "processed": 1, "unavailable": 1, "monitor": "same_campaign",
    "wallet": "qualification", "cashUsdt": "804.25",
}


def offline(event, _args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise PermissionError("A prova de campanha trabalha exclusivamente com dados locais.")


def worker(role, runtime, state):
    from monitor_control import load_runtime
    load_runtime(runtime)
    sys.path.insert(0, str(runtime / "zustmme" / role))
    if role == "factory":
        multiprocessing.set_start_method("spawn")
        from campaign import start_campaign
        start_campaign(state, 1)
    elif role == "monitor":
        from paper import main
        sys.argv[1:] = ["--state-dir", str(state), "--once"]
        main()
    else:
        raise ValueError("Worker de prova inválido.")


def qualify(runtime, tmp):
    from paper_campaign import begin, load_runtime, paper_root
    load_runtime(runtime)
    sys.path.insert(0, str(runtime / "zustmme/factory"))
    from monitor.wallets import wallet_data, db_path
    from prepare_research import prepare
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from research_profile import DEFAULT_PROFILE
    from sweep_bracket import EXIT_MODE
    model = prepare(DEFAULT_PROFILE)["model"]
    if model["version"] != VERSION:
        raise ValueError("A prova da campanha precisa carregar a versão do motor selecionada.")
    root = paper_root(tmp / "state", initialize=True)
    profile = dict(DEFAULT_PROFILE, factoryCpuCores=1, exitMode=EXIT_MODE, riskRewardMultiple=6,
                   paperExecution={"entryMode":"market", "exitMode":"market"})
    wallet = EXPECTED["wallet"]
    policy = begin(root, profile, EXPECTED["cashUsdt"], wallet)
    day = int(datetime.fromisoformat(policy["periodEnd"]).replace(tzinfo=timezone.utc).timestamp() * 1000)
    now = day + 3600000
    # The synthetic listing is younger than the OOS period. The actual Factory must
    # persist its ineligibility before attempting a market fetch or publishing a strategy.
    contract = dict(symbol="DEMOUSDT", baseCoin="DEMO", quoteCoin="USDT", settleCoin="USDT", symbolType="",
                    contractType="LinearPerpetual", status="Trading", launchTime=str(day-60000), deliveryTime="0",
                    isPreListing=False, priceFilter={"tickSize":"0.1"},
                    lotSizeFilter={"qtyStep":"1","minOrderQty":"1","minNotionalValue":"5"})
    page = dict(request_cursor="", received_at_ms=now, response=dict(retCode=0, time=now,
                result=dict(category="linear", nextPageCursor="", list=[contract])))
    snapshot = BybitUniverseSnapshot(now, now, 100, (json.dumps(page),))
    catalog = root / "catalogs" / (policy["periodEnd"]+".json.gz")
    catalog.parent.mkdir()
    catalog.write_bytes(gzip.compress(json.dumps(snapshot.to_dict()).encode()))
    for role in ("factory", "monitor"):
        args = [sys.executable, *(["-I"] if os.name == "nt" or sys.flags.isolated else []), "-B", "-X", "utf8",
                str(Path(__file__).resolve()), "_worker", role, str(runtime), str(root)]
        result = subprocess.run(args, cwd=tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=75)
        if result.returncode:
            raise RuntimeError(f"A prova local do {role} falhou com código {result.returncode}.")
    report = json.loads((root / "factory.json").read_bytes())
    status = json.loads((root / "monitor/status.json").read_bytes())
    public, _ = wallet_data(db_path(root / "monitor", wallet), wallet)
    if (status.get("errors") or not status.get("campaign_id") or report["campaign_id"] != status["campaign_id"]
            or report["approved_count"] != 0 or public["positions"] or public["pendingEntries"]):
        raise ValueError("Estado final da prova de campanha inconsistente.")
    evidence = dict(engine=model["version"], ruleHash=model["ruleHash"], modelsHash=model["modelsHash"],
                    factory=report["status"], processed=report["completed"], unavailable=report["unavailable"],
                    monitor="same_campaign", wallet=status["wallet_id"], cashUsdt=public["cashUsdt"])
    if evidence != EXPECTED:
        raise ValueError("O modelo nativo, o estado do Factory ou a carteira divergem da referência Linux.")
    return evidence


if __name__ in ("__main__", "__mp_main__"):
    sys.addaudithook(offline)

if __name__ == "__main__":
    if sys.argv[1:2] == ["_worker"]:
        worker(sys.argv[2],Path(sys.argv[3]),Path(sys.argv[4]))
    else:
        with TemporaryDirectory(prefix="syfra-paper-proof-") as temp:
            print(json.dumps(qualify(Path(sys.argv[1]).resolve(), Path(temp).resolve()), allow_nan=False))
