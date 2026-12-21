"""Bybit USDT research factory. No account, orders, keys or private endpoints."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
from decimal import Decimal
import fcntl
import hashlib
import os
from pathlib import Path
import sys

from market import DAY, capture, load, save

# Also support direct calls to factory/campaign.py from the supplied launcher.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from factory.candidates import sweep_risk, sweep_strategy
from sweep_bracket import EXIT_MODE
from ops.control_state import ControlGate, atomic_json
import position_producers as producers
from research_profile import sizing_evidence, available_equity, DEFAULT_MAX_LEVERAGE, DEFAULT_PROFILE, FEE_BPS, MSS_PRESET, OCC_PRESET, PRESET, V6_PRESET, SMA_PRESET, SLIPPAGE_BPS, campaign_id, normalize_profile, same_profile, sweep_minutes


def utc():
    return datetime.now(timezone.utc).isoformat()


def when(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def table(pages, *, funding=False):
    result = {}
    for p in pages:
        for row in p["response"]["result"]["list"]:
            ts, value = ((int(row["fundingRateTimestamp"]), Decimal(row["fundingRate"])) if funding
                         else (int(row[0]), (Decimal(row[1]), Decimal(row[4]))))
            if ts in result or not all(v.is_finite() for v in ((value,) if funding else value)):
                raise ValueError("duplicate or invalid public market observation")
            if not funding and min(value) <= 0:
                raise ValueError("nonpositive market price")
            result[ts] = value
    return result


def execution_policy(ident, fixed_quote, *, exact_leverage=False, max_positions=1, exit_mode=None):
    # fixed_quote bounds the campaign total and each order. At live authorization
    # Syfra caps this total by available balance and divides it equally among slots.
    risk = sweep_risk(fixed_quote)
    amount = format(Decimal(str(risk.fixed_quote)).normalize(), "f") if fixed_quote is not None else None
    return {
        "version": 1, "source": "algomaker", "campaignId": ident, "preset": PRESET, "sizing": risk.sizing if amount is not None else "margin_per_slot",
        "universe": "bybit_linear_usdt_perpetuals", "balanceCap": "availableAtAuthorization",
        "limits": {
            **({"budgetUsdt": amount, "orderCapUsdt": amount} if amount is not None else {}),
            "maxPositions": max_positions, "maxLeverage": str(DEFAULT_MAX_LEVERAGE),
            **({"exitMode": exit_mode} if exit_mode is not None else {}),
            **({"requireLeverage10x": True} if exact_leverage else {}),
            "maxSlippageBps": str(SLIPPAGE_BPS), "maxSpreadBps": str(SLIPPAGE_BPS * 2),
            "maxBasisBps": str(SLIPPAGE_BPS), "maxQuoteAgeMs": 1000,
        },
    }


def published_execution_policy(proposed, report):
    """Recover the terms published for this exact campaign, including the historical 1x preset."""
    if report["campaign_id"] != proposed["campaignId"]:
        raise ValueError("The report belongs to another campaign.")
    recorded = report["profile"].get("execution_policy")
    if recorded == proposed:
        return proposed
    if proposed.get("preset") in (MSS_PRESET, V6_PRESET):
        raise ValueError("The published execution policy changed for this preset.")
    legacy = {**proposed, "limits": {**proposed["limits"], "maxLeverage": "1"}}
    if "livePolicyVersion" not in (report["profile"].get("research_profile") or {}) and (recorded is None or recorded == legacy):
        return legacy
    raise ValueError("Published AlgoMaker policy has changed; refusing to replace it.")


def campaign_profile(snapshot, requested=None):
    from strategy_rules import RULE_ID, RULE_DESCRIPTION, rule_config

    end = snapshot.available_at_ms // DAY * DAY
    effective = normalize_profile(DEFAULT_PROFILE if requested is None else requested)
    if effective["preset"] == V6_PRESET:
        from factory.v6_research import describe
        from research_profile import v6_bingx
        # Keep the comparator and its compiled model hash identical in Paper.
        profile = describe(snapshot, effective)
        if v6_bingx(effective):
            mode = effective.get("exitMode")
            policy = execution_policy(profile["campaign_id"], effective.get("fixedQuoteUsdt"),
                                      exact_leverage=effective.get("requireLeverage10x", False),
                                      max_positions=effective.get("maxPositions", 1), exit_mode=mode)
            profile["execution_policy"] = dict(policy, preset=V6_PRESET)
            if mode:
                profile["exit_mode"] = mode
        return profile
    if producers.selected(effective):
        return producers.factory(effective["preset"]).describe(snapshot, effective)
    if effective["preset"] == MSS_PRESET:
        from factory.mss_research import describe
        return describe(snapshot, effective)
    from research_profile import SMA_PRESET
    if effective["preset"] == SMA_PRESET:
        from factory.sma_research import describe
        return describe(snapshot, effective)
    minutes = sweep_minutes(effective)
    config = rule_config(minutes)
    days, window = effective["oosDays"], effective["entryWindowSeconds"]
    ident = campaign_id(snapshot.snapshot_id, effective)
    exit_mode = effective.get("exitMode")
    return dict(campaign_id=ident, execution_policy=execution_policy(ident, effective.get("fixedQuoteUsdt"),
                exact_leverage=effective.get("requireLeverage10x", False), max_positions=effective.get("maxPositions", 1),
                exit_mode=exit_mode),
                **({"research_profile": effective} if requested is not None else {}),
                venue="Bybit Linear", quote="USDT", source="QuantInsight / AlgoMaker 0.0.219",
                initial_equity=effective["initialCapitalUsdt"], **sizing_evidence(effective),
                fee_bps=FEE_BPS, slippage_bps=SLIPPAGE_BPS,
                **({"exit_mode": exit_mode} if exit_mode else {}),
                **({"paper_execution":effective["paperExecution"],
                    "paper_replay_model":"bybit_last_bid_minus_tick_ask_plus_tick_v1",
                    **({"risk_multiple":effective.get("riskRewardMultiple", 3)} if exit_mode else {})}
                   if "paperExecution" in effective else {}),
                holdings_bars=[] if exit_mode else [8,16], sweep_minutes=minutes, zone_sources=config["zone_sources"],
                rule_version=RULE_ID, entry_rule_parameters={**config, "decision_delay_ms":window * 1000,
                                                          "entry_window_seconds":window},
                entry_rule_description=RULE_DESCRIPTION.replace("15m", effective.get("timeframe", "15m")), entry_window_seconds=window,
                cohort="snapshot_cohort", perspective="reconciled", catalog_id=snapshot.snapshot_id,
                catalog_at=when(snapshot.available_at_ms), warmup_days=4 * minutes // 15, oos_days=days,
                oos_start=when(end - days*DAY), oos_end_exclusive=when(end),
                **({"training_days": effective["technicalSearch"]["trainingDays"],
                    "training_start": when(end - (days + effective["technicalSearch"]["trainingDays"])*DAY),
                    "training_end_exclusive": when(end - days*DAY)} if "technicalSearch" in effective else {}),
                **({"drawdown_comparison": effective["drawdownComparison"]} if "drawdownComparison" in effective else {}),
                profit_factor_strictly_above=effective["minProfitFactorExclusive"],
                max_drawdown_pct=effective["maxDrawdownPctInclusive"],
                source_of_zones="QuantInsight confirmed price pivots on native Bybit LAST for all contracts.", variants_predeclared=True)


def directional_frame(tape, bars, rows, start_ms, entry_window_seconds=None):
    """Project exactly the journal vintage available at each decision's simulated close."""
    from quantinsight.structure_flow.bybit_factory_prices import validate_price_bars
    from strategy_rules import column, evaluate_pair

    minutes = tape.sweep_minutes
    validate_price_bars(bars, bars_book=tape.book.book, perspective="reconciled", sweep_minutes=minutes)
    records, evidence = [], []
    stats = {side: {"pass": 0, "eligible": 0, "source_bars": Counter(), "reasons": Counter()} for side in ("long", "short")}
    for bar_open, price in zip(bars.timestamp.tolist(), rows):
        end_ms = bar_open + minutes * 60_000
        pair = evaluate_pair(tape, end_ms=end_ms, decision_ms=end_ms, close=price.close, perspective="reconciled",
                             entry_window_seconds=entry_window_seconds)
        record, audit = {}, {"bar_open":bar_open}
        for side, decision in pair.items():
            valid = decision.outcome != "UNAVAILABLE"
            passed = decision.outcome == "PASS"
            record[column(side, minutes)] = float(passed) if valid else float("nan")
            record[column(side, minutes) + "_valid"] = valid
            audit[side] = {"id":decision.decision_id, "outcome":decision.outcome,
                           "reasons":decision.reasons, "evidence_ids":decision.evidence_ids, "features":decision.features}
            if bar_open >= start_ms:
                stats[side]["source_bars"][decision.features["zone_source"]] += 1
                stats[side]["eligible"] += int(valid)
                stats[side]["pass"] += int(passed)
                stats[side]["reasons"].update(decision.reasons)
        records.append(record)
        evidence.append(audit)
    import pandas as pd
    return bars.join(pd.DataFrame(records, index=bars.index)), evidence, stats


def run_symbol(state, symbol, profile, data_root):
    if profile.get("rule_version") == V6_PRESET:
        from factory.v6_research import evaluate_symbol
        return evaluate_symbol(state, symbol, profile, data_root)
    if producers.selected(profile.get("research_profile")):
        producer = producers.factory(profile["rule_version"])
        return producer.evaluate_symbol(state, symbol, profile, data_root)
    if profile.get("rule_version") == MSS_PRESET:
        from factory.mss_research import evaluate_symbol
        return evaluate_symbol(state, symbol, profile, data_root)
    from research_profile import SMA_PRESET
    if profile.get("rule_version") == SMA_PRESET:
        from factory.sma_research import evaluate_symbol
        return evaluate_symbol(state, symbol, profile, data_root)
    import pandas as pd
    from mm_engine.strategy.evaluator import evaluate_strategy
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from quantinsight.structure_flow.bybit_history import build_bybit_structure_history, recorded_bybit_klines
    from ledger import simulate
    from strategy_rules import required_source, RULE_ID, SOURCE
    source = required_source(symbol)
    wire = load(state / "campaigns" / profile["campaign_id"] / "catalog.json.gz")
    snapshot = BybitUniverseSnapshot.from_dict(wire)
    spec = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
    end = snapshot.available_at_ms // DAY * DAY
    beginning = end - profile["oos_days"] * DAY
    research = profile.get("research_profile", DEFAULT_PROFILE)
    plan = research.get("technicalSearch")
    training_days = plan["trainingDays"] if plan else 0
    minutes = sweep_minutes(research)
    signal_step = minutes * 60_000
    capture_start = beginning - (profile["warmup_days"] + training_days) * DAY
    bracket = research.get("exitMode") == EXIT_MODE
    paper = research.get("paperExecution")
    if bracket and spec.launch_time_ms > beginning:
        return dict(symbol=symbol, zone_source=source, status="unavailable",
                    reason="insufficient_listing_history_for_full_oos", strategies=[])
    if plan and spec.launch_time_ms > capture_start:
        return dict(symbol=symbol, zone_source=source, status="unavailable",
                    reason="insufficient_listing_history_for_warmup_training_and_oos", strategies=[])
    # Signal tape and accounting run on independent clocks. Keep the 15m mark/last
    # series for sub-2h exits and hourly funding; use the native 2h LAST for signals.
    data = capture(data_root, symbol, capture_start if minutes == 15 else beginning, end)
    signal_pages = data["last"]
    execution_evidence = {}
    if minutes != 15:
        from market import capture_sweep_candles
        signal_path, signal_pages = capture_sweep_candles(data_root, symbol, capture_start, end, minutes)
        with signal_path.open("rb") as stream:
            execution_evidence["signal_klines_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    cut = max(snapshot.available_at_ms, *(p["received_at_ms"] for p in signal_pages),
              *(p["received_at_ms"] for k in ("last", "mark", "funding") for p in data[k]))
    rows = sorted((r for p in signal_pages for r in recorded_bybit_klines(p, sweep_minutes=minutes)
                   if r.closed and int(r.raw_payload[0]) >= spec.launch_time_ms), key=lambda r:r.open_time)
    raw_start = max(capture_start, ((spec.launch_time_ms + signal_step - 1) // signal_step) * signal_step)
    times = [int(r.raw_payload[0]) for r in rows]
    if times != list(range(raw_start, end, signal_step)) or not rows:
        return dict(symbol=symbol, zone_source=source, status="unavailable", reason="incomplete_contiguous_last_history", strategies=[])
    prices = table(data["last"])
    signal_extrema = {ts: (Decimal(r.raw_payload[2]), Decimal(r.raw_payload[3]))
                      for ts, r in zip(times, rows)} if bracket or paper else {}
    extrema = signal_extrema
    if minutes != 15 and (bracket or paper):
        extrema = {int(row[0]): (Decimal(row[2]), Decimal(row[3])) for page in data["last"]
                   for row in page["response"]["result"]["list"]}
    execution_minutes = None
    if paper and (any(paper[key] != "market" for key in ("entryMode", "exitMode"))
                  or (bracket and paper.get("stopMode", "market") != "market")):
        from market import capture_execution_minutes, execution_minute_file
        start = max(raw_start, beginning - training_days * DAY)
        execution_minutes = capture_execution_minutes(data_root, symbol, start, end)
        with execution_minute_file(data_root, symbol, start, end).open("rb") as stream:
            execution_evidence["execution_1m_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    marks = table(data["mark"])
    rates = table(data["funding"], funding=True)
    interval = next(int(row["fundingInterval"]) * 60_000 for p in wire["pages"]
                    for row in p["response"]["result"]["list"] if row["symbol"] == symbol)
    if not interval:
        raise ValueError("funding interval unavailable")
    bars = pd.DataFrame([{**{f: float(getattr(r, f)) for f in ("open","high","low","close","volume")},
                          "timestamp": int(r.raw_payload[0])} for r in rows])
    with snapshot.activate(snapshot.available_at_ms, max_age_ms=DAY):
        # An empty SQLite filename creates an automatically removed temporary disk-backed database.
        # One LAST and pivot input per bar plus aggregated 2h/4h observations.
        # Keep the historical default for short periods and cover the full requested train + OOS.
        with build_bybit_structure_history("", symbol, rows, analysis_at_ms=cut,
                                           sweep_minutes=minutes, max_inputs=max(32_768, 3 * len(rows))) as tape:
            if tape.bybit_listing_identity != (spec.launch_time_ms, spec.symbol_id):
                raise ValueError("research tape differs from captured Bybit listing")
            frame, evidence, coverage = directional_frame(tape, bars, rows, beginning, profile.get("entry_window_seconds"))
    import exit_policy
    import roi_replay
    roi_source = None
    def simulate_period(directions, hold, start, finish, *, input_issues=()):
        nonlocal roi_source
        # Training must see the original ledger only.
        selected_profile = research if start >= beginning else {k:v for k,v in research.items() if k != "whatIf"}
        if "exitPolicy" in selected_profile:
            key = sweep_strategy(symbol, hold, profile.get("fixed_quote_usdt"), sweep_minutes=minutes).name
            terms = exit_policy.select(selected_profile["exitPolicy"], hold, key)
            if terms:
                if roi_source is None:
                    roi_source = roi_replay.inputs(data_root, symbol, max(raw_start, beginning-training_days*DAY),
                                                   end, data, selected_profile)
                return roi_replay.replay((prices, marks, rates, interval), directions, spec, symbol, terms,
                                         roi_source, start, finish, selected_profile, issues=input_issues)
        if paper:
            from paper_replay import simulate_paper
            return simulate_paper((prices, marks, rates, interval), extrema, directions, spec, start, finish,
                                  profile=selected_profile, hold=hold, minutes=execution_minutes, signal_extrema=signal_extrema, input_issues=input_issues)
        if bracket:
            from bracket_ledger import simulate_bracket
            return simulate_bracket((prices, marks, rates, interval), extrema, directions, spec, start, finish,
                                    profile=selected_profile, signal_extrema=signal_extrema, input_issues=input_issues)
        return simulate(data, (prices, marks, rates, interval), directions, spec, hold, start, finish,
                        profile=selected_profile, input_issues=input_issues, use_available_equity=available_equity(research))

    search_details, baseline_ledgers = {}, {}
    if plan:
        from candidates import mine
        trials, search_details, baseline_ledgers = mine(
            symbol, frame, beginning, end, profile["holdings_bars"], profile.get("fixed_quote_usdt"), plan, simulate_period
        )
    else:
        trials = []
        for hold in ([None] if bracket else profile["holdings_bars"]):
            strategy = sweep_strategy(symbol, hold, profile.get("fixed_quote_usdt"), research.get("riskRewardMultiple", 3), sweep_minutes=minutes)
            signals = evaluate_strategy(strategy, frame)
            directions = {stamp: int(bool(long)) - int(bool(short)) for stamp, long, short in
                          zip(times, signals["entry_long"], signals["entry_short"])}
            metadata = ({"exit_mode": "sweep_wick_rr", "risk_multiple": research.get("riskRewardMultiple", 3)}
                        if bracket and paper else {"exit_mode": EXIT_MODE} if bracket else {})
            trials.append((strategy, hold, simulate_period(directions, hold, max(beginning, raw_start), end), metadata))
    result, ledger = [], {}
    for strategy, hold, verdict, metadata in trials:
        key = strategy.name
        ledger[key] = {f: verdict.pop(f) for f in ("equity","trade_ledger","funding_ledger")}
        if paper:
            metadata["paper_execution"] = paper
        if bracket or paper or verdict.get("roi_exit"):
            ledger[key]["position_at_last_mark"] = verdict.pop("position_at_last_mark")
            ledger[key]["equity_through_ms"] = verdict["equity_through_ms"]
        row = dict(id=key, strategy_id=key, campaign_id=profile["campaign_id"], symbol=symbol,
                   hold_bars=hold, **sizing_evidence(research), fee_bps=FEE_BPS, slippage_bps=SLIPPAGE_BPS,
                   tick_size=str(spec.tick_size), quantity_step=str(spec.quantity_step),
                   minimum_quantity=str(spec.minimum_quantity), minimum_notional_usdt=str(spec.minimum_notional),
                   source=SOURCE, zone_source=source, rule_version=RULE_ID,
                   **({"sweep_minutes": minutes} if minutes != 15 else {}), **metadata, **verdict)
        if row["outcome"] == "PASS":
            row["strategy_def"] = strategy.model_dump(mode="json")
        result.append(row)
    save(state / "campaigns" / profile["campaign_id"] / "evidence" / f"{symbol}.json.gz",
         dict(campaign_id=profile["campaign_id"], rule_version=RULE_ID, analysis_at_ms=cut,
         raw_sha256=hashlib.sha256((data_root / "public_data" / f"{symbol}.json.gz").read_bytes()).hexdigest(),
         first_bar_ms=times[0], oos_first_bar_ms=max(beginning,raw_start), bars=len(times), **execution_evidence,
         decisions=evidence, accounting=ledger, **({"technical_search": search_details,
             "sweep_baseline_accounting": baseline_ledgers} if plan else {})))
    return dict(symbol=symbol, zone_source=source, status="evaluated", strategies=result, bars=len(rows), coverage=coverage,
                **({"technical_search": search_details} if plan else {}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path(os.getenv("ZUSTMME_STATE_DIR", ".state")))
    parser.add_argument("--workers", type=int, default=3, choices=range(1,9))
    parser.add_argument("--publish-execution-policy", action="store_true",
                        help="Verify and publish the policy for the existing completed campaign without running research.")
    args = parser.parse_args()
    if args.publish_execution_policy:
        print(publish_completed_policy(args.state_dir.resolve()))
    else:
        start_campaign(args.state_dir.resolve(), args.workers)


def publish_completed_policy(state):
    """Backfill only a proven, completed instance of the same research preset."""
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from strategy_rules import RULE_ID, SOURCE, required_source

    gate = ControlGate(state)
    with gate.lock(exclusive=True), (state / "factory.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = load(state / "factory.json")
        profile = report["profile"]
        selected = profile.get("research_profile")
        research = normalize_profile(DEFAULT_PROFILE if selected is None else selected)
        if research["preset"] in (MSS_PRESET, V6_PRESET) or available_equity(research):
            raise ValueError("This preset publishes its own policy at campaign creation only.")
        if research["preset"] != PRESET:
            raise ValueError("This campaign is Paper only and has no live execution policy.")
        ident = campaign_id(profile["catalog_id"], research)
        if report["status"] not in ("completed", "completed_with_errors") or report["campaign_id"] != ident:
            raise ValueError("The observed Factory must have finished this identified campaign.")
        current = gate.policy()
        if (not same_profile(research, current.get("researchProfile")) or
                current.get("periodEnd") not in (None, profile["oos_end_exclusive"][:10])):
            raise ValueError("The controller selected another research profile or period.")
        folder = state / "campaigns" / ident
        # Earlier releases stored the pinned catalog at the state root.
        catalog = folder / "catalog.json.gz"
        if not catalog.exists():
            catalog = state / "catalog.json.gz"
        snapshot = BybitUniverseSnapshot.from_dict(load(catalog))
        expected = campaign_profile(snapshot, research if selected is not None else None)
        policy = published_execution_policy(expected.pop("execution_policy"), report)
        comparable = dict(profile)
        previous = comparable.pop("execution_policy", None)
        # v5 originally recorded the 30s deadline only in its rule parameters.
        comparable.setdefault("entry_window_seconds", 30)
        params = dict(comparable["entry_rule_parameters"])
        params.setdefault("entry_window_seconds", 30)
        comparable["entry_rule_parameters"] = params
        if selected is not None:
            comparable["research_profile"] = research
        for data in (expected, comparable):
            data.pop("entry_rule_description", None)
        if comparable != expected:
            raise ValueError("The captured catalog, research assumptions or rule differ from this preset.")
        symbols = {m.symbol for m in snapshot.members}
        approved = report["approved"]
        if (not isinstance(approved, list) or report["approved_count"] != len(approved) or
                report["universe_total"] != len(symbols) or report["completed"] != len(symbols)):
            raise ValueError("Incomplete Factory results.")
        seen = set()
        for row in approved:
            symbol, hold = row["symbol"], row["hold_bars"]
            paper = research.get("paperExecution")
            expected_mode = "sweep_wick_rr" if paper else EXIT_MODE
            correct_exit = (hold is None and row.get("exit_mode") == expected_mode
                            and (not paper or row.get("risk_multiple") == research.get("riskRewardMultiple", 3))
                            if research.get("exitMode") == EXIT_MODE
                            else hold in profile["holdings_bars"] and row.get("exit_mode") is None)
            if (symbol not in symbols or not correct_exit or row.get("paper_execution") != paper or
                    row["campaign_id"] != ident or row["rule_version"] != RULE_ID or row["source"] != SOURCE or
                    row["zone_source"] != required_source(symbol) or row["outcome"] != "PASS" or
                    row["ledger_complete"] is not True or row["fixed_quote_usdt"] != research["fixedQuoteUsdt"] or
                    row["fee_bps"] != FEE_BPS or row["slippage_bps"] != SLIPPAGE_BPS):
                raise ValueError("An approved strategy differs from the recorded AlgoMaker preset.")
            if "technicalSearch" in research:
                from candidates import build_candidate
                rule = row.get("technical_rule")
                native = build_candidate(symbol, hold, research["fixedQuoteUsdt"], rule, research["technicalSearch"])
            else:
                native = sweep_strategy(symbol, hold, research["fixedQuoteUsdt"], research.get("riskRewardMultiple", 3),
                                        sweep_minutes=sweep_minutes(research))
            if (row.get("sweep_minutes", 15) != sweep_minutes(research) or native.name != row["strategy_id"] or native.name in seen or
                    native.model_dump(mode="json") != row["strategy_def"]):
                raise ValueError("The recorded native strategy and risk model could not be reproduced.")
            seen.add(native.name)
        archive = folder / "factory.json"
        if archive.exists():
            saved = load(archive)
            saved_policy = saved["profile"].pop("execution_policy", None)
            original = {**report, "profile": {k: v for k, v in profile.items() if k != "execution_policy"}}
            if saved != original or (saved_policy is not None and saved_policy != policy):
                raise ValueError("The archived report differs from the observed Factory report.")
        else:
            saved_policy = None
        profile["execution_policy"] = policy
        if saved_policy is None:
            save(archive, report)
        if previous is None:
            save(state / "factory.json", report)
        return ident


def start_campaign(state, workers):
    state.mkdir(parents=True, exist_ok=True)
    gate = ControlGate(state)
    with (state / "factory.lock").open("a") as lock:
        # The selector holds this same policy lock while checking the worker lock
        # and committing its chosen period. A launching process must observe one side of that commit.
        with gate.lock():
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            policy = gate.policy()
        requested = policy.get("researchProfile")
        if policy["intent"] == "pause" or (requested and workers != requested["factoryCpuCores"]):
            # A stale service launch yields its lock to the supervisor with the new CPU affinity.
            return
        error_file = state / "control-factory-error.json"
        try:
            research(state, workers, gate, policy["periodEnd"], error_file)
        except Exception as error:
            # Start/pause can advance the revision during catalog I/O. The worker lock
            # still pins the selected period, so publish the failure to the current operator.
            with gate.lock():
                current = gate.policy()
                atomic_json(error_file, {"revision": current["revision"], "reason": str(error)[:300], "at": utc()})
            raise


def capture_catalog(state, period_end, fetch):
    # A new UTC interval gets its own immutable catalog. Legacy starts always use the pinned root catalog.
    path = state / "catalogs" / (period_end + ".json.gz") if period_end else state / "catalog.json.gz"
    if not path.exists():
        legacy = state / "catalog.json.gz"
        if period_end and legacy.is_file():
            wire = load(legacy)
            if when(wire["available_at_ms"])[:10] == period_end:
                # The original worker used a single pinned catalog. Resume its checkpoints on this date.
                from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
                BybitUniverseSnapshot.from_dict(wire)
                save(path, wire)
                return wire
        if period_end and period_end != datetime.now(timezone.utc).date().isoformat():
            raise ValueError("No recorded catalog for the selected UTC interval.")
        wire = fetch().to_dict()
        if period_end:
            from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
            snap = BybitUniverseSnapshot.from_dict(wire)
            if when(snap.available_at_ms)[:10] != period_end:
                raise ValueError("The catalog date differs from the selected UTC interval.")
        save(path, wire)
    return load(path)


def research(state, workers, gate, period_end, error_file):
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot, capture_bybit_universe

    wire = capture_catalog(state, period_end, capture_bybit_universe)
    snapshot = BybitUniverseSnapshot.from_dict(wire)
    policy = gate.policy()
    profile = campaign_profile(snapshot, policy.get("researchProfile"))
    if "whatIf" in profile.get("research_profile", {}):
        import whatif
        if policy.get("whatIfSource") != whatif.SOURCE:
            raise ValueError("WhatIf differs from the confirmed model.")
    if producers.selected(profile.get("research_profile")) and gate.policy().get("modelHash") != profile["model"]["modelsHash"]:
        compatible = []
        producers.factory(profile["rule_version"]).prepare_model(profile["research_profile"], compatible=compatible)
        match = next((m for m in compatible if m["modelsHash"]==gate.policy().get("modelHash")),None)
        if not match:
            raise ValueError("Position policy sources, engine or profile differ from the confirmed model.")
        profile["model"] = match
    if period_end and period_end != profile["oos_end_exclusive"][:10]:
        raise ValueError("Pinned catalog differs from the selected UTC interval.")
    symbols = sorted((m.symbol for m in snapshot.members), key=lambda s:(s not in ("BTCUSDT","ETHUSDT"),s))
    if profile.get("symbols"):
        symbols = profile["symbols"]
    import destination_replay
    destination = destination_replay.frozen(state, profile.get("research_profile"), period_end)
    if destination:
        destination_replay.check_universe(destination, symbols)
        destination_replay.check_market(state, destination)
    campaign_dir = state / "campaigns" / profile["campaign_id"]
    mining_plan = None
    if "mining" in (profile.get("research_profile") or {}):
        from parametric import plan_for, digest, pin
        mining_plan = plan_for(profile)
        if len(symbols)>mining_plan["budget"]["contracts"]:
            raise ValueError("Universe exceeds confirmed maxContracts. Review the mining budget.")
        pin(campaign_dir/"mining-plan.json", mining_plan)
    if not (campaign_dir / "catalog.json.gz").exists():
        save(campaign_dir / "catalog.json.gz", wire)
    data_root = (state if not mining_plan and profile.get("rule_version") not in (MSS_PRESET, V6_PRESET, OCC_PRESET) and profile.get("sweep_minutes") == 15 and not period_end and "training_days" not in profile and profile["oos_days"] == 30 and (state / "public_data").is_dir()
                 else campaign_dir)
    if producers.selected(profile.get("research_profile")):
        pinned = campaign_dir / ("occ-model.json" if profile["rule_version"] == OCC_PRESET else "position-model.json")
        if pinned.exists() and load(pinned) != profile["model"]:
            raise ValueError("Position policy model changed. Start a new campaign.")
        save(pinned, profile["model"])
    cache = campaign_dir / "results"
    cache.mkdir(parents=True, exist_ok=True)
    rows = []
    for symbol in symbols:
        path = cache / (symbol + ".json")
        if path.exists():
            row = load(path)
            if row["campaign_id"] != profile["campaign_id"]:
                raise ValueError("state directory belongs to a different research campaign")
            if row["status"] != "error":
                rows.append(row)
    config = profile.get("research_profile", {}).get("whatIf")
    if config:
        import whatif
        for cached in rows:
            whatif.verify_row(cached, profile["research_profile"])
    status_file = state / "factory.json"
    previous = load(status_file) if status_file.exists() else {}
    archive = campaign_dir / "factory.json"
    if previous.get("campaign_id") == profile["campaign_id"]:
        if "execution_policy" in profile:
            profile["execution_policy"] = published_execution_policy(profile["execution_policy"], previous)
        started = previous["started_at"]
    else:
        if archive.exists() and "execution_policy" in profile:
            profile["execution_policy"] = published_execution_policy(profile["execution_policy"], load(archive))
        started = utc()
    if previous and previous.get("campaign_id") != profile["campaign_id"]:
        old_id = previous["campaign_id"]
        if Path(old_id).name != old_id or old_id in (".", ".."):
            raise ValueError("Invalid previous campaign identifier.")
        save(state / "campaigns" / old_id / "factory.json", previous)
    def publish(active, status, revision):
        evaluated = [s for r in rows for s in r["strategies"]]
        approved = [s for s in evaluated if s["outcome"] == "PASS" and s.get("paper_eligible", True)]
        message = dict(status=status, campaign_id=profile["campaign_id"], started_at=started, updated_at=utc(), workers=workers, applied_revision=revision,
                       universe_total=len(symbols), completed=len(rows), failed=sum(r["status"] == "error" for r in rows),
                       unavailable=sum(r["status"] == "unavailable" for r in rows), candidates_tested=len(evaluated),
                       approved_count=len(approved), current_symbol=", ".join(active), active_symbols=list(active),
                       profile=profile, recent=rows[-16:][::-1], approved=approved)
        if profile.get("rule_version") == V6_PRESET:
            from factory.v6_report import report
            message["sweep_comparison"] = report(rows, profile["research_profile"])
        if profile.get("rule_version") == SMA_PRESET:
            from factory.sma_research import contract_result
            message["contract_results"] = [contract_result(row) for row in rows]
        if mining_plan:
            summary = [r.get("mining",dict(symbol=r["symbol"],status=r["status"],reason=r.get("reason")))
                       for r in sorted(rows,key=lambda item:item["symbol"])]
            current = {}
            for symbol in active:
                path = campaign_dir/"progress"/(symbol+".json")
                if path.is_file():
                    current[symbol] = load(path)["executed"]
            totals = {k:sum(r.get(k,0) for r in summary)
                      for k in ("executed","stresses","simulations","nativeSimulations","rejected","eligible","unavailable")}
            totals["calls"] = {k:sum(r.get("calls",{}).get(k,0) for r in summary)
                               for k in mining_plan["stages"]}
            if config:
                totals["calls"]["whatIf"] = sum(r.get("calls",{}).get("whatIf",0) for r in summary)
            totals.update(planned=len(symbols)*len(mining_plan["grid"]),selected=sum(r.get("selected") is not None for r in summary))
            message.update(candidates_tested=totals["executed"]+sum(current.values()),
                           mining=dict(plan=mining_plan, planHash=digest(mining_plan),contracts=summary,current=current,totals=totals))
        if config:
            message["whatIf"] = whatif.summary(rows, config, profile["campaign_id"])
        if destination:
            from factory.execution_replay import publish as publish_replay
            publish_replay(state, campaign_dir, message, destination)
        save(status_file, message)
        if status in ("paused", "completed", "completed_with_errors"):
            save(campaign_dir / "factory.json", message)
    atomic_json(error_file, {"revision": gate.policy()["revision"], "reason": None, "at": utc()})
    schedule(state, workers, gate, profile, data_root, cache, symbols, rows, publish)


def schedule(state, workers, gate, profile, data_root, cache, symbols, rows, publish,
             pool_type=ProcessPoolExecutor, evaluate=run_symbol):
    """Admit under the same lock as control. A pause drains every already-submitted future."""
    done = {r["symbol"] for r in rows}
    remaining = iter(s for s in symbols if s not in done)
    active = {}
    with pool_type(max_workers=workers) as pool:
        while True:
            while len(active) < workers:
                with gate.lock():
                    policy = gate.policy()
                    if policy["intent"] == "pause":
                        break
                    symbol = next(remaining, None)
                    if symbol is None:
                        break
                    active[pool.submit(evaluate, state, symbol, profile, data_root)] = symbol
            policy = gate.policy()
            if not active:
                if len(rows) < len(symbols):
                    publish([], "paused", policy["revision"])
                else:
                    errors = any(r["status"] == "error" for r in rows)
                    publish([], "completed_with_errors" if errors else "completed", policy["revision"])
                return
            publish(active.values(), "pausing" if policy["intent"] == "pause" else "running", policy["revision"])
            finished, _ = wait(active, timeout=10, return_when=FIRST_COMPLETED)
            for future in finished:
                symbol = active.pop(future)
                try:
                    row = future.result()
                except Exception as exc:
                    from strategy_rules import required_source
                    row = dict(symbol=symbol, zone_source=required_source(symbol) if profile.get("rule_version", PRESET) == PRESET else None, status="error", reason=f"{type(exc).__name__}: {exc}", strategies=[])
                if row["status"] == "paused":
                    # A concurrent Resume must not lose an interrupted symbol.
                    from itertools import chain
                    remaining = chain([symbol], remaining)
                    continue
                if profile.get("research_profile", {}).get("whatIf"):
                    import whatif
                    whatif.verify_row(row, profile["research_profile"])
                row.update(campaign_id=profile["campaign_id"], processed_at=utc())
                save(cache / (symbol + ".json"), row)
                rows.append(row)
                print(symbol, row["status"], row.get("reason", ""), flush=True)


if __name__ == "__main__":
    main()
