"""Independent 15m Bybit LAST MSS Factory with the predeclared timer variants."""
import hashlib
import inspect
from importlib.metadata import version

from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
from quantinsight.structure_flow.bybit_history import recorded_bybit_klines
from quantinsight.structure_flow.common import canonical_hash

import mss_signal as mss
from ledger import simulate
from market import DAY, capture, load, save
from research_profile import FEE_BPS, MSS_PARAMETERS, MSS_PRESET, SLIPPAGE_BPS, campaign_id


def prepare_model(research):
    models = [mss.native_strategy("TEMPLATE", hold).model_dump(mode="json") for hold in mss.HOLDS]
    kernel = hashlib.sha256(inspect.getsource(simulate).encode()).hexdigest()
    identity = dict(models=models, kernel=kernel, sizing=research["backtestSizing"], feeBps=FEE_BPS,
                    slippageBps=SLIPPAGE_BPS)
    return {"engine": "AlgoMaker", "version": version("mm-engine"), "signals": "QuantInsight",
            "ruleHash": mss.rule_hash(), "modelsHash": canonical_hash(identity)}


def describe(snapshot, research):
    from campaign import when

    end = snapshot.available_at_ms // DAY * DAY
    start = end - research["oosDays"] * DAY
    ident = campaign_id(snapshot.snapshot_id, research)
    execution = {"version": 1, "source": "algomaker", "campaignId": ident, "preset": MSS_PRESET,
                 "sizing": "margin_per_slot", "universe": "bybit_linear_usdt_perpetuals",
                 "balanceCap": "availableAtAuthorization",
                 "limits": {"maxPositions": research["maxPositions"], "maxSlippageBps": str(SLIPPAGE_BPS),
                            "maxSpreadBps": "15", "maxBasisBps": str(SLIPPAGE_BPS), "maxQuoteAgeMs": 1000}}
    return dict(campaign_id=ident, execution_policy=execution, research_profile=research,
                catalog_id=snapshot.snapshot_id, catalog_at=when(snapshot.available_at_ms), venue="Bybit Linear",
                quote="USDT", timeframe="15m", sweep_minutes=15, source=mss.SOURCE, rule_version=MSS_PRESET,
                strategy_parameters=dict(MSS_PARAMETERS), entry_rule_parameters=dict(MSS_PARAMETERS),
                entry_rule_description="Closed, valid 15m QI_MSS reversal pulses in both directions.",
                entry_window_seconds=research["entryWindowSeconds"], initial_equity=research["initialCapitalUsdt"],
                backtest_sizing=research["backtestSizing"], fee_bps=FEE_BPS, slippage_bps=SLIPPAGE_BPS,
                profit_factor_strictly_above=research["minProfitFactorExclusive"],
                max_drawdown_pct=research["maxDrawdownPctInclusive"],
                drawdown_comparison=research.get("drawdownComparison", "lte"),
                warmup_bars=mss.WARMUP_BARS, history_start_ms=start - mss.WARMUP_BARS * mss.STEP_MS, history_end_ms=end,
                oos_days=research["oosDays"], oos_start=when(start), oos_end_exclusive=when(end),
                holdings_bars=list(mss.HOLDS), symbols=research.get("symbols"), cohort="snapshot_cohort",
                perspective="reconciled", variants_predeclared=True)


def evaluate_symbol(state, symbol, profile, data_root):
    from campaign import table

    folder = state / "campaigns" / profile["campaign_id"]
    wire = load(folder / "catalog.json.gz")
    snapshot = BybitUniverseSnapshot.from_dict(wire)
    end = snapshot.available_at_ms // DAY * DAY
    start = end - profile["oos_days"] * DAY
    anchor = profile["history_start_ms"]
    if symbol not in {member.symbol for member in snapshot.members}:
        return dict(symbol=symbol, status="unavailable", reason="contract_missing_in_pinned_catalog", strategies=[])
    contract = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
    if contract.launch_time_ms > anchor:
        return dict(symbol=symbol, status="unavailable", reason="insufficient_mss_listing_history", strategies=[])
    raw = capture(data_root, symbol, anchor, end)
    try:
        pages = raw["last"]
        if any(page["response"]["result"]["symbol"] != symbol for page in pages):
            raise ValueError("mss_last_contract_mismatch")
        bars = [bar for page in pages for bar in recorded_bybit_klines(page, sweep_minutes=15)]
        if any(not bar.closed for bar in bars):
            raise ValueError("mss_candle_still_open")
        rows = sorted((bar.raw_payload for bar in bars), key=lambda row: int(row[0]))
        frame = mss.candle_frame(rows, anchor, end, max(page["received_at_ms"] for page in pages))
        prices, marks, rates = table(pages), table(raw["mark"]), table(raw["funding"], funding=True)
        interval = next(int(row["fundingInterval"]) * 60_000 for page in wire["pages"]
                        for row in page["response"]["result"]["list"] if row["symbol"] == symbol)
        if interval <= 0:
            raise ValueError("mss_funding_interval_unavailable")
    except (ArithmeticError, KeyError, IndexError, StopIteration, TypeError, ValueError) as error:
        return dict(symbol=symbol, status="unavailable", reason=str(error), strategies=[])

    research = profile["research_profile"]
    strategies = [mss.native_strategy(symbol, hold) for hold in mss.HOLDS]
    values = mss.evaluate(strategies[0], frame)
    directions = {int(stamp): int(direction) for stamp, direction in zip(frame["timestamp"], values["direction"])
                  if stamp >= start and direction}
    with (data_root / "public_data" / (symbol + ".json.gz")).open("rb") as stream:
        history_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    coverage = {"warmup_bars": (start - anchor) // mss.STEP_MS, "oos_bars": (end - start) // mss.STEP_MS,
                "valid_oos_bars": int((frame["timestamp"].ge(start) & values["valid"].eq(1)).sum()),
                "bullish_mss": sum(direction == 1 for direction in directions.values()),
                "bearish_mss": sum(direction == -1 for direction in directions.values())}
    candidates, ledgers = [], {}
    rule_hash = mss.rule_hash()
    import exit_policy
    import roi_replay
    roi_source = None
    for strategy, hold in zip(strategies, mss.HOLDS):
        terms = exit_policy.select(research.get("exitPolicy"), hold, strategy.name)
        if terms:
            if roi_source is None:
                roi_source = roi_replay.inputs(data_root, symbol, start, end, raw, research)
            verdict = roi_replay.replay((prices, marks, rates, interval), directions, contract, symbol, terms,
                                        roi_source, start, end, research)
        else:
            verdict = simulate(raw, (prices, marks, rates, interval), directions, contract, hold, start, end,
                           profile=research, use_available_equity=True)
        ledgers[strategy.name] = {key: verdict.pop(key) for key in ("equity", "trade_ledger", "funding_ledger")}
        row = dict(id=strategy.name, strategy_id=strategy.name, campaign_id=profile["campaign_id"], symbol=symbol,
                   hold_bars=hold, timeframe="15m", sweep_minutes=15, preset=MSS_PRESET, rule_version=MSS_PRESET,
                   source=mss.SOURCE, zone_source=None, strategy_parameters=dict(MSS_PARAMETERS), rule_hash=rule_hash,
                   backtest_sizing=research["backtestSizing"], fee_bps=FEE_BPS, slippage_bps=SLIPPAGE_BPS,
                   tick_size=str(contract.tick_size), quantity_step=str(contract.quantity_step),
                   minimum_quantity=str(contract.minimum_quantity), minimum_notional_usdt=str(contract.minimum_notional),
                   listing_version=[contract.symbol_id, contract.launch_time_ms], history_start_ms=anchor,
                   history_end_ms=end, history_sha256=history_hash, **verdict)
        if verdict["outcome"] == "PASS":
            row["strategy_def"] = strategy.model_dump(mode="json")
        candidates.append(row)
    save(folder / "evidence" / (symbol + ".json.gz"),
         dict(campaign_id=profile["campaign_id"], rule_version=MSS_PRESET, history_sha256=history_hash,
              history_coverage=coverage, decisions=sorted(directions.items()), accounting=ledgers))
    return dict(symbol=symbol, status="evaluated", bars=len(rows), coverage=coverage, strategies=candidates)
