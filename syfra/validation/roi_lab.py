"""Explicit, offline V6-A acceptance on frozen public data and prior detector receipts."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

from research.alg_runtime import link


def evaluate(folder, limit=None):
    link()
    from market import load, DAY, STEP
    from factory.campaign import table
    from factory.v6_report import metrics
    from research.sweep_factory import directions
    from factory.paper_replay import simulate_paper
    from factory.roi_replay import bars, replay
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from research.tests.test_roi_policy import fixture
    from research_profile import normalize_profile
    from prepare_research import prepare
    import exit_policy
    start = perf_counter()
    p = normalize_profile(fixture())
    candidate = prepare(p)
    wire = load(folder/"catalog.json.gz")
    catalog = BybitUniverseSnapshot.from_dict(wire)
    end = catalog.available_at_ms // DAY*DAY
    beginning = end - p["oosDays"]*DAY
    intervals = {r["symbol"]:int(r["fundingInterval"])*60_000 for page in wire["pages"]
                 for r in page["response"]["result"]["list"] if r.get("fundingInterval")}
    rows = []
    for symbol in sorted(m.symbol for m in catalog.members)[:limit]:
        if not symbol.isalnum():
            continue
        path = folder/"public_data"/(symbol+".json.gz")
        evidence = folder/"evidence"/(symbol+".json.gz")
        row = dict(symbol=symbol)
        rows.append(row)
        if not (path.is_file() and evidence.is_file()):
            row["status"] = "missing_input"
            continue
        saved, raw = load(evidence), load(path)
        row.update(market=sha256(path.read_bytes()).hexdigest(), evidence=sha256(evidence.read_bytes()).hexdigest())
        if (saved["raw_sha256"] != row["market"] or raw["symbol"] != symbol or saved["rule_version"] != p["preset"]
                or end != saved["end_exclusive_ms"] or saved["oos_first_bar_ms"] < beginning):
            raise ValueError("Incompatible public capture")
        spec = catalog.contract_at(symbol,decision_at_ms=catalog.available_at_ms,max_age_ms=DAY)
        first = saved["oos_first_bar_ms"]
        prices = table(raw["last"])
        markets = prices, table(raw["mark"]), table(raw["funding"], funding=True), intervals[symbol]
        tape = bars(raw["last"],symbol,first,end,STEP)
        extrema = {t:b[1:3] for t,b in tape.items()}
        signals = directions(symbol, list(range(first,end,STEP)), prices, saved["decisions"],
                             saved["unavailable"], None, 8)
        row.update(status="replayed", signals=len(signals), completeWindow=first==beginning)
        for hold in (8,16):
            terms = exit_policy.select(p["exitPolicy"],hold)
            def temporal():
                return simulate_paper(markets,extrema,signals,spec,first,end,profile=p,hold=hold)
            result = (replay(markets,signals,spec,symbol,terms,({"last":tape},STEP,{}),first,end,p)
                      if terms else temporal())
            metrics(result,p,first,end)
            row[str(hold)] = dict(trades=result["trades"],status=result["outcome"],proofs=result.get("whatIf"),
                                  reasons=result["reasons"],stats=result.get("roi_statistics"))
            if terms:
                reference = temporal()
                if not result["roi_statistics"]["takeProfits"] and not any(
                    r["exit_reason"] != "time" for r in result["trade_ledger"]):
                    def projection(book):
                        return [(t["entry_ms"],t["exit_ms"],t["net_usdt"]) for t in book["trade_ledger"]]
                    row["timerParity"] = projection(reference)==projection(result)
    return dict(scope="offline_reconciled_signals_15m_no_depth",authorization="none",start=beginning,end=end,
                catalog=catalog.snapshot_id, model=candidate["model"], exitSource=exit_policy.SOURCE,
                profile=p, coverage=dict(Counter(r["status"] for r in rows)),
                elapsed=round(perf_counter()-start,3),rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("capture", type=Path)
    parser.add_argument("--limit",type=int)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.capture,args.limit), default=str,allow_nan=False))
