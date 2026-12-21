"""Replay reconciled public archives. Never start services or invoke the market transport."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def replay(archive, symbols, composition=None, reference_model=None):
    from factory import occ_research
    from factory.occ_mining import funding_clock
    from campaign import table
    from market import save, load
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from research_profile import DEFAULT_PROFILE,OCC_DEFAULTS,SELECTED_UNIVERSE,normalize_profile
    from parametric import plan_for,digest

    raw = load(archive/"catalog.json.gz")
    snapshot = BybitUniverseSnapshot.from_dict(raw)
    profile = {**DEFAULT_PROFILE,**OCC_DEFAULTS}
    profile.pop("fixedQuoteUsdt")
    profile.update(strategyParameters={"ema_period":[100,300,726]},factoryCpuCores=1,
                   symbolUniverse=SELECTED_UNIVERSE,symbols=sorted(symbols),oosDays=30,
                   mining=dict(mode="full_mining", trainDays=30,validationDays=10,folds=3,seed=127))
    if composition is not None:
        import native_contract
        from factory import native_research as adapter
        if composition.get("preset")!=native_contract.PRESET or reference_model:
            raise ValueError("Expected a native composition without a legacy reference.")
        profile = {**DEFAULT_PROFILE,**composition}
        profile.pop("fixedQuoteUsdt",None)
        profile.update(factoryCpuCores=1,symbolUniverse=SELECTED_UNIVERSE,symbols=sorted(symbols))
    else:
        adapter = occ_research
    p = adapter.describe(snapshot, normalize_profile(profile))
    if reference_model:
        compatible = []
        current = adapter.prepare_model(p["research_profile"],compatible)
        matches = [m for m in [current,*compatible] if m["modelsHash"]==reference_model]
        if not matches:
            raise ValueError("Incompatible reference model.")
        p["model"] = matches[0]
    plan = plan_for(p)
    contracts = []
    receipt = dict(kind="exploratory_reconciled", controller="offline replay", mcp="not_used", authorization="none",
                   campaignId=plan["campaign"], model=p["model"]["modelsHash"],
                   dependencies=p["model"]["provenance"]["dependencies"])
    with TemporaryDirectory() as tmp, patch("market.page",side_effect=AssertionError("offline")):
        state = Path(tmp)
        folder = state/"campaigns"/p["campaign_id"]
        save(folder/"catalog.json.gz", raw)
        for symbol in symbols:
            data = load(archive/"public_data"/(symbol+".json.gz"))
            if not data["from_ms"] <= plan["anchor"] < plan["final"][1] == data["to_ms"]:
                raise ValueError("insufficient_archive_coverage")
            # Preserve complete original pages. market_view masks rows outside the requested slice.
            data["from_ms"] = plan["anchor"]
            save(folder/"public_data"/(symbol+".json.gz"),data)
            result = adapter.evaluate_symbol(state,symbol,p,folder)
            details = load(folder/"mining"/(symbol+".json.gz"))
            # Post-selection audit. Includes the withheld interval even for abstentions, never its P&L.
            start = plan["windows"][0][0] if plan["windows"] else plan["final"][0]
            regimes = funding_clock(table(data["funding"], funding=True),start,plan["final"][1])
            contracts.append(dict(**result["mining"], fundingAudit=regimes, detail=details))
    totals = {k:sum(r[k] for r in contracts) for k in
              ("executed","unavailable","eligible","stresses","simulations","nativeSimulations","rejected")}
    totals.update(planned=plan["budget"]["candidates"], selected=sum(r["selected"] is not None for r in contracts),
                  calls={k:sum(r["calls"][k] for r in contracts) for k in plan["stages"]})
    receipt["results"] = dict(mining=dict(plan=plan, planHash=digest(plan), totals=totals, contracts=contracts))
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    parser.add_argument("--reference-model")
    parser.add_argument("--composition",type=Path)
    args = parser.parse_args()
    cfg = json.loads(args.composition.read_bytes()) if args.composition else None
    symbols = cfg["symbols"] if cfg is not None else ["BTCUSDT","BARDUSDT","BTWUSDT"]
    print(json.dumps(replay(args.archive,symbols,cfg,args.reference_model), indent=2,ensure_ascii=False))
