"""Registered long-only SMA campaign on Bybit 2h LAST candles."""
import hashlib
import inspect
from importlib.metadata import version

from mm_engine.strategy.ast import StrategyDef
from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
from quantinsight.structure_flow.bybit_history import recorded_bybit_klines
from quantinsight.structure_flow.common import canonical_hash

import sma_crossover as sma
from factory.sma_replay import simulate
from market import DAY, capture, capture_sweep_candles, load, save
from research_profile import SMA_PRESET, campaign_id, available_equity, sizing_evidence

SOURCE = "quantinsight.registry/" + SMA_PRESET


def prepare_model(profile, *, compatible=None):
    native = sma.native_strategy("TEMPLATE", profile.get("fixedQuoteUsdt"))
    ast = StrategyDef.model_validate(native.model_dump(mode="json"))
    if (ast.entry_long is None or ast.entry_short is not None or not ast.long_only or
            ast.risk.exit_after_bars is not None or profile["strategyParameters"] != sma.parameters()):
        raise ValueError("The compiled strategy differs from the registered long-only SMA policy.")
    # Capture the executable bracket, risk, evaluator and replay in the receipt.
    from quantinsight.strategies.sma_crossover import adapter, engine
    from quantinsight.backtest import ohlc_bracket
    sources = (engine, adapter, ohlc_bracket, sma, simulate)
    kernel = hashlib.sha256("\n".join(inspect.getsource(s) for s in sources).encode()).hexdigest()
    identity = {"ast": ast.model_dump(mode="json"), "kernel": kernel, "exitPolicy": sma.EXIT_POLICY,
                "feeBps": profile["feeBps"], "slippageBps": profile["slippageBps"]}
    model = {"engine": "AlgoMaker", "version": version("mm-engine"), "signals": "QuantInsight",
            "ruleHash": sma.rule_hash(), "modelsHash": canonical_hash(identity)}
    # QI added MarketEntrySetup to next-open execution. SMA still sends BracketSetup
    # exclusively. The fixed-quote fixture has identical trades and metrics at both costs.
    before_occ = "082ee63df70d8649b573c5d2295770e3262e5849059d747d4666941a7c2c27b2"
    with_occ = "49215f34e7721c08a4963acf9d3a347ce74ab49f7e701100eeed4faa8bf58344"
    if compatible is not None and not available_equity(profile) and kernel in (before_occ, with_occ):
        if kernel == with_occ:
            compatible.append(dict(model, modelsHash=canonical_hash(dict(identity, kernel=before_occ))))
        previous = dict(identity, kernel="8164e6a76480339e15c0046bf43458ad4645cee94cbefbc96ff3ce5096c831fe")
        compatible.append(dict(model, modelsHash=canonical_hash(previous)))
    return model


def describe(snapshot, research):
    from campaign import when
    end = snapshot.available_at_ms // DAY * DAY
    start = end - research["oosDays"] * DAY
    warmup = sma.warmup_bars()
    return dict(campaign_id=campaign_id(snapshot.snapshot_id, research), research_profile=research,
                catalog_id=snapshot.snapshot_id, catalog_at=when(snapshot.available_at_ms),
                venue="Bybit Linear", quote="USDT", timeframe="2h", sweep_minutes=120, source=SOURCE,
                rule_version=SMA_PRESET, strategy_parameters=sma.parameters(), exit_mode=sma.EXIT_POLICY,
                entry_rule_parameters=dict(short_side="disabled", timeframe="2h", parameters=sma.parameters()),
                entry_rule_description="Closed 2h SMA50 crosses above SMA100 with RSI14 above its 200-bar SMA.",
                paper_only=True, entry_window_seconds=research["entryWindowSeconds"],
                initial_equity=research["initialCapitalUsdt"], **sizing_evidence(research),
                fee_bps=research["feeBps"], slippage_bps=research["slippageBps"],
                equity_basis="2h LAST close, after fees and settled Bybit funding",
                funding_basis="contract settlement rates and mark at settlement",
                oos_days=research["oosDays"], oos_start=when(start), oos_end_exclusive=when(end),
                warmup_bars=warmup, history_start_ms=start-warmup*sma.STEP_MS, symbols=research.get("symbols"),
                drawdown_comparison=research.get("drawdownComparison","lte"),
                profit_factor_strictly_above=research["minProfitFactorExclusive"],
                max_drawdown_pct=research["maxDrawdownPctInclusive"], holdings_bars=[],
                cohort="snapshot_cohort", perspective="reconciled", variants_predeclared=True)


def contract_result(row):
    result = {k: row[k] for k in ("symbol","status","reason","history_coverage") if k in row}
    if row.get("strategies"):
        candidate, = row["strategies"]
        result.update({k: candidate[k] for k in ("outcome","profit_factor","max_drawdown_pct","trades","funding_coverage","data_issues")})
        result["reasons"] = [*candidate["reasons"], *candidate["data_issues"]]
    return result


def evaluate_symbol(state, symbol, profile, data_root):
    from campaign import table
    folder = state / "campaigns" / profile["campaign_id"]
    wire = load(folder / "catalog.json.gz")
    snapshot = BybitUniverseSnapshot.from_dict(wire)
    end = snapshot.available_at_ms // DAY * DAY
    beginning = end - profile["oos_days"] * DAY
    anchor = profile["history_start_ms"]
    coverage = dict(warmup_bars=0, required_warmup_bars=sma.warmup_bars(), evaluated_bars=0,
                    expected_bars=(end-beginning)//sma.STEP_MS)
    def unavailable(reason):
        return dict(symbol=symbol, status="unavailable", reason=reason, history_coverage=coverage, strategies=[])
    if symbol not in {m.symbol for m in snapshot.members}:
        return unavailable("contract_missing_in_pinned_catalog")
    spec = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
    if spec.launch_time_ms > anchor:
        return unavailable("insufficient_listing_history_for_sma_warmup")
    path, pages = capture_sweep_candles(data_root, symbol, anchor, end, 120)
    rows = []
    for page in pages:
        if page["response"]["result"]["symbol"] != symbol:
            return unavailable("recorded_contract_mismatch")
        try:
            observed = recorded_bybit_klines(page, sweep_minutes=120)
        except (TypeError, IndexError, KeyError, ArithmeticError, ValueError):
            return unavailable("invalid_native_2h_last_data")
        if any(not r.closed for r in observed):
            return unavailable("candle_still_open")
        rows.extend(row.raw_payload for row in observed)
    rows.sort(key=lambda row: int(row[0]))
    coverage["warmup_bars"] = len({int(r[0]) for r in rows if anchor <= int(r[0]) < beginning})
    if coverage["warmup_bars"] < coverage["required_warmup_bars"]:
        return unavailable("insufficient_sma_warmup")
    try:
        frame = sma.candle_frame(rows, expected_start_ms=anchor, expected_end_ms=end,
                                 now_ms=max(p["received_at_ms"] for p in pages))
    except sma.CandleError as e:
        return unavailable(e.reason)
    research = profile["research_profile"]
    receipts = sma.evaluate(symbol, frame, beginning, nominal=research.get("fixedQuoteUsdt"))
    coverage["evaluated_bars"] = sum(r["outcome"] != "UNAVAILABLE" for r in receipts.values())
    # BACKTEST is an independent oracle for identical inputs/fees, starting flat at OOS.
    # Its quantity uses a fraction of equity; the Paper ledger enforces contract lots.
    execution = dict(initial_cash=research["initialCapitalUsdt"], fee_rate=research["feeBps"]/10000,
                     slippage_bps=research["slippageBps"], force_close_last=False,
                     allocation_fraction=1 if available_equity(research) else min(1, research["fixedQuoteUsdt"]*(1+research["feeBps"]/10000)/research["initialCapitalUsdt"]))
    reference = sma.backtest(symbol, frame, beginning, execution)
    data = capture(data_root, symbol, beginning, end)
    try:
        marks, rates = table(data["mark"]), table(data["funding"], funding=True)
    except (TypeError, IndexError, KeyError, ArithmeticError, ValueError):
        return unavailable("invalid_funding_or_settlement_mark")
    metadata = next(row for p in wire["pages"] for row in p["response"]["result"]["list"]
                    if row["symbol"] == symbol)
    try:
        interval = int(metadata["fundingInterval"]) * 60_000
    except (KeyError, TypeError, ValueError):
        return unavailable("unknown_funding_interval")
    if interval <= 0:
        return unavailable("unknown_funding_interval")
    verdict, ledger = simulate(frame, receipts, spec, beginning, end, research, marks, rates, interval)
    model = sma.native_strategy(symbol, research.get("fixedQuoteUsdt"))
    candidate = dict(id=model.name, strategy_id=model.name, campaign_id=profile["campaign_id"], symbol=symbol,
                     preset=SMA_PRESET, rule_version=SMA_PRESET, source=SOURCE, timeframe="2h", hold_bars=None,
                     exit_mode=sma.EXIT_POLICY, strategy_parameters=sma.parameters(),
                     warmup_bars=sma.warmup_bars(), history_start_ms=anchor, sweep_minutes=120,
                     rule_hash=sma.rule_hash(), **sizing_evidence(research),
                     fee_bps=research["feeBps"], slippage_bps=research["slippageBps"],
                     tick_size=str(spec.tick_size), quantity_step=str(spec.quantity_step),
                     minimum_quantity=str(spec.minimum_quantity), minimum_notional_usdt=str(spec.minimum_notional),
                     **verdict)
    if verdict["outcome"] == "PASS":
        candidate["strategy_def"] = model.model_dump(mode="json")
    reference_fills = [{"kind": s.kind.value, "time": s.time.isoformat(), "price": str(s.price),
                        **s.metadata} for s in reference.signals if s.kind.value in ("entry_fill","exit_fill")]
    with path.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    candidate.update(signal_klines_sha256=digest, history_end_ms=end)
    with (data_root / "public_data" / (symbol + ".json.gz")).open("rb") as file:
        costs_digest = hashlib.file_digest(file, "sha256").hexdigest()
    save(folder / "evidence" / (symbol + ".json.gz"),
         {"campaign_id": profile["campaign_id"], "rule_version": SMA_PRESET, "exit_policy": sma.EXIT_POLICY,
          "history_coverage": coverage, "signal_klines_sha256": digest, "mark_and_funding_sha256": costs_digest,
          "funding_coverage": verdict["funding_coverage"], "history_start_ms": anchor,
          "oos_first_bar_ms": beginning, "decisions": [dict(bar_open=k, long=v, short={"outcome":"DISABLED"})
                                                      for k,v in receipts.items()],
          "accounting": {model.name: ledger}, "reference": {"execution": execution, "fills": reference_fills,
                                                            "metrics": reference.metrics}})
    return dict(symbol=symbol, status="evaluated", bars=len(rows), history_coverage=coverage, strategies=[candidate])
