"""One AlgoMaker adapter for the entire indicator catalog and composable entry/exit grammar."""
from importlib.metadata import version
from pathlib import Path

import native_signal as signals
from native_entries import catalog
from parametric import contract_for, digest, grid, protocol
from position_policy import VERSION as POLICY, ACCOUNTING
from research_profile import campaign_id
from factory.occ_mining import evaluate_symbol
from native_signal import evaluate_signal
from occ_signal import digest as source_hash

DAY = 86400000
ROOT = Path(__file__).resolve().parents[1]


def prepare_model(research, compatible=None):
    from mm_engine.indicators import registry, builtin, extra
    from mm_engine.strategy import evaluator, ast
    try:
        from mm_engine.montecarlo import api as montecarlo
    except ImportError:
        montecarlo = None
    spec, mode = research["nativeStrategy"],research["exitMode"]
    contract = contract_for(research)
    plan = protocol(research,contract)
    points = grid(contract,research["strategyParameters"])
    plan["signalDecisionsPerContract"] = 96*(len(points)*plan["trainingDays"] +
        (len(points) if plan["mode"]=="backtest" else int(bool(plan["stages"]["final"])))*plan["finalDays"])
    definitions = []
    for point in points:
        model = signals.strategy("TEMPLATE",spec,mode,point)
        definitions.append(digest(model.model_dump(mode="json")))
        # Probe opposite corners. Every combination is independently compiled and type checked.
        if len(definitions)==1 or point == points[-1]:
            signals.probe(model,spec,mode)
    codes = sorted({i["code"] for i in spec["indicators"]})
    descriptions = {k:catalog()[k] for k in codes}
    warm = spec.get("warmupBars",384)
    plan.update(indicators=codes, warmup=warm, exitMode=mode, engineRequest="AlgoMaker+Factory",
                fallbackReason="native_signals_with_shared_position_ledger",
                decisionWindowBars=warm+1)
    plan["stages"]["indicator"] = ", ".join(codes) or "OHLCV"
    if plan["stages"]["dailyDiagnostic"] and not callable(getattr(montecarlo,"mc_from_daily_blocks",None)):
        plan["stages"]["dailyDiagnostic"] = None
        plan["budget"]["diagnosticSimulations"] = 0
        plan["diagnosticUnavailable"] = "native_daily_blocks_missing"
    paths = {name:str(ROOT/name) for name in (
        "native_contract.py","native_signal.py","native_entries.py","parametric.py","position_policy.py",
        "position_producers.py","position_size.py","research_profile.py","strategy_rules.py","occ_signal.py",
        "factory/native_research.py","factory/occ_mining.py","factory/mining.py","factory/stop_and_reverse.py",
        "factory/ledger.py","factory/market.py","factory/campaign.py","factory/prepare_research.py",
        "ops/control.py","ops/control_state.py","monitor/market.py","monitor/native_market.py",
        "monitor/mss_market.py","monitor/sma_market.py","monitor/stop_and_reverse.py","monitor/paper.py",
        "monitor/paper_orders.py")}
    paths.update({m.__name__:str(Path(m.__file__).resolve()) for m in (registry,builtin,extra,ast,evaluator,montecarlo) if m is not None})
    sources = {name:source_hash(path) for name,path in paths.items()}
    deps = {k:version(k) for k in ("mm-engine","numpy","pandas","pydantic")}
    proof = dict(signalEngine=contract["signal"],catalog=descriptions,definitionsHash=digest(definitions),
                 exitMode=mode, warmupBars=warm, dependencies=deps, positionPolicy=POLICY,
                 simulator="Factory",accounting=ACCOUNTING,backtestLeverage=1,paths=paths,sources=sources,
                 mining=plan, selection="frozen_per_contract" if plan["paper"] else "diagnostic_only")
    if "exitPolicy" in research:
        import exit_policy
        proof["exitPolicy"] = dict(source=exit_policy.SOURCE, terms=research["exitPolicy"])
    if "whatIf" in research:
        import whatif
        paths["whatif.py"] = str(Path(whatif.__file__).resolve())
        sources["whatif.py"] = whatif.SOURCE
        plan["whatIf"] = research["whatIf"]
    elif compatible is not None:
        from whatif_compat import prior
        previous = prior(sources)
        if previous:
            old = dict(proof,sources=previous)
            compatible.append(dict(engine="AlgoMaker",version=deps["mm-engine"],signals="AlgoMaker",
                ruleHash=digest([spec,mode]),modelsHash=digest([old,{k:v for k,v in research.items() if k!="runId"}]),provenance=old))
    if compatible is not None:
        from roi_compat import before_destination
        previous = before_destination(sources)
        if previous:
            old = dict(proof, sources=previous)
            compatible.append(dict(engine="AlgoMaker",version=version("mm-engine"),signals="AlgoMaker",
                ruleHash=digest([spec,mode]),modelsHash=digest([old,{k:v for k,v in research.items() if k!="runId"}]),provenance=old))
    if compatible is not None and "exitPolicy" not in research:
        from roi_compat import previous_sources
        prior_roi = previous_sources(sources)
        if prior_roi:
            old = dict(proof,sources=prior_roi)
            compatible.append(dict(engine="AlgoMaker",version=version("mm-engine"),signals="AlgoMaker",
                ruleHash=digest([spec,mode]),modelsHash=digest([old, {k:v for k,v in research.items() if k != "runId"}]),provenance=old))
    return dict(engine="AlgoMaker",version=deps["mm-engine"],signals="AlgoMaker",ruleHash=digest([spec,mode]),
                modelsHash=digest([proof,{k:v for k,v in research.items() if k!="runId"}]),provenance=proof)


def signal_evidence(profile):
    return dict(native_strategy=profile["research_profile"]["nativeStrategy"],
                signal_sources=profile["model"]["provenance"]["sources"])


def describe(snapshot, research):
    from campaign import when
    model = prepare_model(research)
    plan = model["provenance"]["mining"]
    end = snapshot.available_at_ms//DAY*DAY
    cut = end-plan["finalDays"]*DAY
    start = cut-plan["trainingDays"]*DAY-plan["warmup"]*signals.STEP
    return dict(campaign_id=campaign_id(snapshot.snapshot_id,research), research_profile=research,model=model,
                paper_only=True,catalog_id=snapshot.snapshot_id,catalog_at=when(snapshot.available_at_ms),
                venue="Bybit Linear",quote="USDT",timeframe=research["timeframe"],sweep_minutes=15,
                source=signals.SOURCE,rule_version=research["preset"],strategy_parameters=research["strategyParameters"],
                exit_mode=research["exitMode"],position_policy=POLICY,entry_rule_description=plan["stages"]["indicator"],
                entry_window_seconds=research["entryWindowSeconds"],initial_equity=plan["initial"],
                backtest_sizing=plan["sizing"],fee_bps=plan["feeBps"],slippage_bps=plan["slippageBps"],
                profit_factor_strictly_above=research["minProfitFactorExclusive"],max_drawdown_pct=research["maxDrawdownPctInclusive"],
                drawdown_comparison=research.get("drawdownComparison","lte"),
                warmup_bars=plan["warmup"],history_start_ms=start,history_end_ms=end,oos_days=plan["finalDays"],
                oos_start=when(cut),oos_end_exclusive=when(end),symbols=research.get("symbols"),cohort="snapshot_cohort",
                perspective="reconciled",variants_predeclared=True,selection=model["provenance"]["selection"])
