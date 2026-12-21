"""Explicit contract/period enumeration. Only the first requested period may go to Paper."""
import sys
import tomllib
from importlib.metadata import version
from pathlib import Path

from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
from quantinsight.structure_flow.bybit_history import recorded_bybit_klines
from quantinsight.structure_flow.common import canonical_hash

import occ_signal as occ
from position_policy import VERSION as POLICY
from factory import stop_and_reverse as sar
from market import DAY, capture, load, save
from research_profile import OCC_PRESET, REVERSAL, campaign_id, ema_periods


def prepare_model(research, compatible=None):
    import ledger
    import mm_engine
    import numpy
    import pandas
    import plotly
    import quantinsight
    from mm_engine.strategy import evaluator
    from quantinsight.structure_flow import bybit_factory

    periods = ema_periods(research["strategyParameters"])
    models = [occ.native_strategy("TEMPLATE", n).model_dump(mode="json") for n in periods]
    if version("mm-engine") != "0.0.219":
        raise ValueError("Unverified AlgoMaker version for QI_OCC_EMA")
    modules = [mm_engine, evaluator, numpy, pandas, plotly, quantinsight, bybit_factory, ledger, sar]
    paths = {m.__name__: str(Path(m.__file__).resolve()) for m in modules}
    paths["factory.occ_research"] = str(Path(__file__).resolve())
    root = Path(__file__).resolve().parents[1]
    for item in ("position_policy.py", "position_producers.py", "position_size.py", "ops/control.py",
                 "research_profile.py", "factory/campaign.py", "factory/market.py", "factory/prepare_research.py",
                 "ops/control_state.py", "monitor/market.py", "monitor/sma_market.py", "monitor/mss_market.py",
                 "monitor/occ_market.py", "monitor/stop_and_reverse.py", "monitor/paper.py", "monitor/paper_orders.py"):
        paths[item] = str(root / item)
    project = Path(quantinsight.__file__).resolve().parents[2] / "pyproject.toml"
    qi_version = getattr(quantinsight, "__version__", "source")
    if project.is_file():
        paths["quantinsight.project"] = str(project)
        qi_version = tomllib.loads(project.read_text())["project"]["version"]
    sources = {**occ.signal_sources(), **{name: occ.digest(path) for name, path in paths.items()}}
    dependencies = {name: version(name) for name in ("mm-engine", "plotly", "numpy", "pandas", "pydantic")}
    dependencies.update(python=sys.version.split()[0], quantinsight=qi_version)
    proof = dict(signalEngine="AlgoMaker.compute_indicators", indicator="QI_OCC_EMA",
                 grid="worker.explicit_periods", periods=periods, selection="first_requested_period_only",
                 simulator="Factory", accounting=sar.VERSION, positionPolicy=POLICY, backtestLeverage=1, metrics="Factory.ledger.campaign_screen",
                 warmupBars=occ.warmup(max(periods)), dependencies=dependencies, sources=sources, paths=paths)
    if "mining" in research:
        import parametric
        # The additive diagnostic is optional. The independent compound test remains mandatory.
        from mm_engine.strategy.evaluator import compute_indicators
        if not callable(compute_indicators):
            raise ValueError("Missing signal evaluator")
        for item in ("parametric.py", "factory/mining.py", "factory/occ_mining.py"):
            paths[item] = str(root/item)
            sources[item] = occ.digest(root/item)
        plan = parametric.protocol(research, parametric.CONTRACTS[research["preset"]])
        if plan["stages"]["dailyDiagnostic"]:
            try:
                from mm_engine.montecarlo import api as mc
                if not callable(getattr(mc, "mc_from_daily_blocks", None)):
                    raise ImportError
                paths["native_mc"] = str(Path(mc.__file__).resolve())
                sources["native_mc"] = occ.digest(mc.__file__)
            except ImportError:
                plan["stages"]["dailyDiagnostic"] = None
                plan["diagnosticUnavailable"] = "native_daily_blocks_missing"
                plan["budget"]["diagnosticSimulations"] = 0
        proof.update(grid="Factory.canonical_grid", selection="frozen_per_contract" if plan["paper"] else "diagnostic_only",
                     mining=plan)
    if "exitPolicy" in research:
        import exit_policy
        proof["exitPolicy"] = dict(source=exit_policy.SOURCE, terms=research["exitPolicy"])
    if "whatIf" in research:
        import whatif
        paths["whatif.py"] = str(Path(whatif.__file__).resolve())
        sources["whatif.py"] = whatif.SOURCE
        if "mining" in proof:
            proof["mining"]["whatIf"] = research["whatIf"]
    elif compatible is not None:
        from composition_compat import compatible_sources
        for previous in compatible_sources(sources,"mining" in research):
            legacy = dict(proof,sources=previous)
            compatible.append(dict(engine="AlgoMaker", version=dependencies["mm-engine"], signals="QuantInsight",
                ruleHash=occ.rule_hash(), modelsHash=canonical_hash([models,legacy,{k:v for k,v in research.items() if k!="runId"}]),
                provenance=legacy))
    if compatible is not None:
        from roi_compat import before_destination
        previous = before_destination(sources)
        if previous:
            old = dict(proof, sources=previous)
            compatible.append(dict(engine="AlgoMaker",version=version("mm-engine"),signals="QuantInsight",
                ruleHash=occ.rule_hash(),modelsHash=canonical_hash([models, old, {k:v for k,v in research.items() if k != "runId"}]),provenance=old))
    if compatible is not None and "exitPolicy" not in research:
        from roi_compat import previous_sources
        prior_roi = previous_sources(sources)
        if prior_roi:
            old = dict(proof,sources=prior_roi)
            compatible.append(dict(engine="AlgoMaker",version=version("mm-engine"),signals="QuantInsight",
                ruleHash=occ.rule_hash(),modelsHash=canonical_hash([models, old, {k:v for k,v in research.items() if k != "runId"}]),provenance=old))
    return dict(engine="AlgoMaker", version=dependencies["mm-engine"], signals="QuantInsight",
                ruleHash=occ.rule_hash(), modelsHash=canonical_hash([models, proof, {k:v for k,v in research.items() if k != "runId"}]), provenance=proof)


def describe(snapshot, research):
    from campaign import when
    end = snapshot.available_at_ms // DAY * DAY
    start = end - research["oosDays"] * DAY
    model = prepare_model(research)
    warm = model["provenance"]["warmupBars"]
    return dict(campaign_id=campaign_id(snapshot.snapshot_id, research), research_profile=research, model=model,
                paper_only=True, catalog_id=snapshot.snapshot_id, catalog_at=when(snapshot.available_at_ms), venue="Bybit Linear",
                quote="USDT", timeframe="15m", sweep_minutes=15, source=occ.SOURCE, rule_version=OCC_PRESET,
                strategy_parameters=research["strategyParameters"], exit_mode=REVERSAL, position_policy=POLICY,
                entry_rule_description="QI_OCC_EMA · LAST · BOTH · Stop and Reverse",
                entry_window_seconds=research["entryWindowSeconds"], initial_equity=research["initialCapitalUsdt"],
                backtest_sizing=research["backtestSizing"], fee_bps=research["feeBps"], slippage_bps=research["slippageBps"],
                profit_factor_strictly_above=research["minProfitFactorExclusive"],
                max_drawdown_pct=research["maxDrawdownPctInclusive"], drawdown_comparison=research["drawdownComparison"],
                warmup_bars=warm, history_start_ms=start - warm * occ.STEP_MS - DAY*model["provenance"].get("mining",{}).get("trainingDays",0), history_end_ms=end,
                oos_days=research["oosDays"], oos_start=when(start), oos_end_exclusive=when(end),
                symbols=research.get("symbols"), cohort="snapshot_cohort", perspective="reconciled",
                variants_predeclared=True, selection=model["provenance"]["selection"])


def evaluate_signal(symbol, point, frame, start, profile):
    return occ.evaluate(symbol,point["ema_period"],frame,start)


def evaluate_symbol(state, symbol, profile, data_root):
    if "mining" in profile["research_profile"]:
        from factory.occ_mining import evaluate_symbol as mine
        return mine(state, symbol, profile, data_root)
    from campaign import table
    folder = state / "campaigns" / profile["campaign_id"]
    research = profile["research_profile"]
    periods = ema_periods(research["strategyParameters"])
    anchor, end = profile["history_start_ms"], profile["history_end_ms"]
    start = end - profile["oos_days"] * DAY
    try:
        compatible = []
        if prepare_model(research, compatible) != profile["model"] and profile["model"] not in compatible:
            raise ValueError("OCC model or dependencies changed")
        wire = load(folder / "catalog.json.gz")
        snapshot = BybitUniverseSnapshot.from_dict(wire)
        if snapshot.snapshot_id != profile["catalog_id"] or symbol not in {m.symbol for m in snapshot.members}:
            raise ValueError("contract_missing_in_pinned_catalog")
        contract = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
        if contract.launch_time_ms > anchor:
            raise ValueError("insufficient_occ_listing_history")
        raw = capture(data_root, symbol, anchor, end)
        if raw["symbol"] != symbol:
            raise ValueError("wrong_history_contract")
        for key in ("last", "mark"):
            for page in raw[key]:
                result = page["response"]["result"]
                if result["symbol"] != symbol or result["category"] != "linear":
                    raise ValueError(f"{key}_contract_mismatch")
        pages = raw["last"]
        bars = [bar for page in pages for bar in recorded_bybit_klines(page, sweep_minutes=15)]
        if any(not bar.closed for bar in bars):
            raise ValueError("open_last_candle")
        rows = sorted((bar.raw_payload for bar in bars), key=lambda row: int(row[0]))
        frame = occ.candle_frame(rows, anchor, end, max(p["received_at_ms"] for p in pages))
        prices, marks, rates = table(pages), table(raw["mark"]), table(raw["funding"], funding=True)
        if any(page["received_at_ms"] < end for page in raw["mark"] + raw["funding"]):
            raise ValueError("incomplete_accounting_capture")
        if set(marks) != set(prices) or any(r["symbol"] != symbol for p in raw["funding"]
                                             for r in p["response"]["result"]["list"]):
            raise ValueError("incomplete_mark_or_wrong_funding_contract")
        interval = next(int(row["fundingInterval"]) * 60_000 for page in wire["pages"]
                        for row in page["response"]["result"]["list"] if row["symbol"] == symbol)
        if interval <= 0 or any(t % occ.STEP_MS for t in rates):
            raise ValueError("invalid_funding_clock")
        series = {name: canonical_hash(raw[name]) for name in ("last", "mark", "funding")}
        history = occ.digest(data_root / "public_data" / (symbol + ".json.gz"))
    except (ImportError, ArithmeticError, KeyError, IndexError, StopIteration, TypeError, ValueError) as exc:
        return dict(symbol=symbol, status="unavailable", reason=str(exc), strategies=[], attempted_periods=periods)
    if research.get("exitPolicy"):
        from roi_replay import inputs
        research = dict(research, _exit_tape=inputs(data_root, symbol, start, end, raw, research))
    candidates, ledgers = [], {}
    for n in periods:
        row = dict(campaign_id=profile["campaign_id"], symbol=symbol, preset=OCC_PRESET, rule_version=OCC_PRESET,
                   source=occ.SOURCE, zone_source=None, strategy_parameters={"ema_period": n}, rule_hash=occ.rule_hash(),
                   hold_bars=None, timeframe="15m", sweep_minutes=15, exit_mode=REVERSAL, position_policy=POLICY, paper_eligible=n == periods[0],
                   backtest_sizing=research["backtestSizing"], fee_bps=research["feeBps"], slippage_bps=research["slippageBps"],
                   tick_size=str(contract.tick_size), quantity_step=str(contract.quantity_step),
                   minimum_quantity=str(contract.minimum_quantity), minimum_notional_usdt=str(contract.minimum_notional),
                   listing_version=[contract.symbol_id, contract.launch_time_ms], history_start_ms=anchor,
                   history_end_ms=end, history_sha256=history, series_sha256=series, warmup_bars=profile["warmup_bars"])
        try:
            strategy, pulses = occ.evaluate(symbol, n, frame, start)
            verdict = sar.simulate((prices, marks, rates, interval), pulses, contract, start, end, occ.STEP_MS, research,
                                   scope=[profile["campaign_id"], strategy.name, symbol])
            ledgers[strategy.name] = {k: verdict.pop(k) for k in ("equity","trade_ledger","funding_ledger","fills","decisions")}
            row.update(id=strategy.name, strategy_id=strategy.name, strategy_def=strategy.model_dump(mode="json"),
                       pulse_count=len(pulses), **verdict)
        except (ImportError, ArithmeticError, KeyError, TypeError, ValueError) as exc:
            row.update(outcome="UNAVAILABLE", reasons=[str(exc)], ledger_complete=False)
        candidates.append(row)
    coverage = dict(warmup_bars=profile["warmup_bars"], oos_bars=(end-start)//occ.STEP_MS)
    save(folder / "evidence" / (symbol + ".json.gz"),
         dict(campaign_id=profile["campaign_id"], model=profile["model"], history_sha256=history,
              series_sha256=series, history_coverage=coverage, accounting=ledgers))
    status = "unavailable" if all(c["outcome"] == "UNAVAILABLE" for c in candidates) else "evaluated"
    return dict(symbol=symbol, status=status, bars=len(rows), coverage=coverage, strategies=candidates)
