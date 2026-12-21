"""One Bybit snapshot and signal stream, independent ledgers per rule and exit."""

from decimal import Decimal
from hashlib import sha256

from market import DAY, STEP, capture, load, save
from research_profile import V6_PRESET, V6_EXITS, PRESET, sizing_evidence, available_equity, campaign_id, FEE_BPS, SLIPPAGE_BPS
from strategy_rules import SOURCE, required_source
import sweep_v6 as v6


def describe(snapshot, research):
    from factory.campaign import campaign_profile
    from research_profile import DEFAULT_PROFILE
    from strategy_rules import rule_config

    # Preserve the existing v5 warm-up, source, OOS boundary, fees and sizing.
    base = {k: research[k] for k in DEFAULT_PROFILE if k in research}
    if available_equity(research):
        base["backtestSizing"] = research["backtestSizing"]
    base["preset"] = PRESET
    if "drawdownComparison" in research:
        base["drawdownComparison"] = research["drawdownComparison"]
    profile = campaign_profile(snapshot, base)
    profile.pop("execution_policy")  # This comparison never authorizes a live account.
    holds = V6_EXITS[research["sweepExits"]]
    profile.update(
        campaign_id=campaign_id(snapshot.snapshot_id, research),
        research_profile=research,
        rule_version=V6_PRESET,
        rule_hash=v6.rule_hash(),
        base_rule=PRESET,
        holdings_bars=[h for h in holds if h],
        exits=[exit_name(h) for h in holds],
        tick_change_source=v6.TICK_SOURCE,
        availability="simulated_close_reconciled",
        entry_rule_parameters={**profile["entry_rule_parameters"], **v6.CONFIG, "base_parameters": rule_config(15)},
        entry_rule_description="Sweep V6-A · LAST 15m · veto por corpo e metade da amplitude em ticks.",
    )
    if "paperExecution" in research:
        profile.update(
            paper_execution=research["paperExecution"],
            paper_replay_model="bybit_last_bid_minus_tick_ask_plus_tick_v1",
        )
    return profile


def exit_name(hold):
    return f"T{hold}" if hold else "sweep_wick_3r"


def directions(symbol, times, prices, events, unavailable, nominal, hold):
    import pandas as pd
    from mm_engine.strategy.evaluator import evaluate_strategy
    from factory.candidates import sweep_strategy
    from strategy_rules import column

    selected = {(e["open_ms"], e["side"]): e for e in events if e["v5"]}
    if len(selected) != sum(e["v5"] for e in events) or any(e["v6a"] and not e["v5"] for e in events):
        raise ValueError("inconsistent v5 event identity")
    cols = dict(timestamp=times, close=[float(prices[t][1]) for t in times])
    invalid = {(t, s) for t, s, *_ in unavailable}
    invalid_base = {(t, s) for t, s, _, status, _ in unavailable if status == "UNAVAILABLE"}
    for key, name, excluded in [("v5", column, invalid_base), ("v6a", v6.column, invalid)]:
        for s in v6.SIDES:
            cols[name(s)] = [float(selected.get((t, s), {}).get(key, False)) for t in times]
            cols[name(s) + "_valid"] = [(t, s) not in excluded for t in times]
    frame = pd.DataFrame(cols)
    outputs = {}
    for version, model in (
        ("v5", sweep_strategy(symbol, hold, nominal)),
        ("v6a", v6.strategy(symbol, hold, nominal)),
    ):
        flags = evaluate_strategy(model, frame)
        signs = {
            t: int(bool(a)) - int(bool(b))
            for t, a, b in zip(times, flags["entry_long"], flags["entry_short"])
            if a or b
        }
        expected = {t: 1 if side == "long" else -1 for (t, side), e in selected.items() if e[version]}
        if signs != expected:
            raise ValueError(f"{version} AlgoMaker projection mismatch")
        outputs[version] = signs
    return outputs


def evaluate_symbol(state, symbol, profile, data_root):
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from quantinsight.structure_flow.bybit_history import recorded_bybit_klines
    from factory.campaign import table
    from factory.candidates import sweep_strategy
    from factory.v6_signals import signals
    from factory.v6_report import compare, retention, memory_bands
    from ledger import simulate
    from bracket_ledger import simulate_bracket
    from paper_replay import simulate_paper

    folder = state / "campaigns" / profile["campaign_id"]
    wire = load(folder / "catalog.json.gz")
    snapshot = BybitUniverseSnapshot.from_dict(wire)
    research = profile["research_profile"]
    if profile["campaign_id"] != campaign_id(snapshot.snapshot_id, research):
        raise ValueError("wrong pinned catalogue or V6 profile")
    spec = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
    end = snapshot.available_at_ms // DAY * DAY
    beginning = end - profile["oos_days"] * DAY
    first = beginning - profile["warmup_days"] * DAY
    raw_start = max(first, ((spec.launch_time_ms + STEP - 1) // STEP) * STEP)
    start = max(beginning, raw_start)
    data = capture(data_root, symbol, first, end)
    rows = sorted(
        (
            r
            for p in data["last"]
            for r in recorded_bybit_klines(p)
            if r.closed and int(r.raw_payload[0]) >= spec.launch_time_ms
        ),
        key=lambda r: r.open_time,
    )
    times = [int(r.raw_payload[0]) for r in rows]
    if (
        not rows
        or times != list(range(raw_start, end, STEP))
        or (spec.delivery_time_ms is not None and end > spec.delivery_time_ms)
    ):
        return dict(symbol=symbol, status="unavailable", reason="incomplete_contiguous_last_history", strategies=[])
    cut = max(
        snapshot.available_at_ms, *(p["received_at_ms"] for k in ("last", "mark", "funding") for p in data[k])
    )
    prices = table(data["last"])
    interval = next(
        int(row["fundingInterval"]) * 60_000
        for p in wire["pages"]
        for row in p["response"]["result"]["list"]
        if row["symbol"] == symbol
    )
    if interval <= 0:
        raise ValueError("funding interval unavailable")
    markets = prices, table(data["mark"]), table(data["funding"], funding=True), interval
    extrema = {t: (Decimal(r.raw_payload[2]), Decimal(r.raw_payload[3])) for t, r in zip(times, rows)}
    holds = V6_EXITS[research["sweepExits"]]
    paper = research.get("paperExecution")
    minutes, extra = None, {}
    if paper and (
        any(paper[k] != "market" for k in ("entryMode", "exitMode"))
        or (None in holds and paper.get("stopMode", "market") != "market")
    ):
        from market import capture_execution_minutes, execution_minute_file

        minutes = capture_execution_minutes(data_root, symbol, start, end)
        extra["execution_1m_sha256"] = sha256(
            execution_minute_file(data_root, symbol, start, end).read_bytes()
        ).hexdigest()
    with snapshot.activate(snapshot.available_at_ms, max_age_ms=DAY):
        signal_data = signals(
            symbol, rows, spec.tick_size, start, cut, research["entryWindowSeconds"], observe=research["observeV6B"]
        )
    events = signal_data["events"]
    nominal = research.get("fixedQuoteUsdt")
    signs = directions(
        symbol, [t for t in times if t >= start], prices, events, signal_data["unavailable"], nominal, holds[0]
    )

    import exit_policy
    import roi_replay
    roi_source = None

    def replay(native, hold):
        nonlocal roi_source
        terms = exit_policy.select(research.get("exitPolicy"), hold, v6.strategy(symbol, hold, nominal).name)
        if terms:
            if roi_source is None:
                roi_source = roi_replay.inputs(data_root, symbol, start, end, data, research)
            return roi_replay.replay(markets, native, spec, symbol, terms, roi_source, start, end, research)
        if paper:
            return simulate_paper(
                markets, extrema, native, spec, start, end, profile=research, hold=hold, minutes=minutes
            )
        if hold is None:
            return simulate_bracket(markets, extrema, native, spec, start, end, profile=research)
        return simulate(data, markets, native, spec, hold, start, end, profile=research,
                        use_available_equity=available_equity(research))

    strategies, ledgers, pairs = [], {}, {}
    for hold in holds:
        model = v6.strategy(symbol, hold, nominal)
        verdicts = {version: replay(native, hold) for version, native in signs.items()}
        label = exit_name(hold)
        pairs[label] = compare(events, verdicts, research, start, end, label)
        for version, result in verdicts.items():
            key = (model if version == "v6a" else sweep_strategy(symbol, hold, nominal)).name
            ledgers[key] = {
                k: result.pop(k)
                for k in ("trade_ledger", "equity", "funding_ledger", "position_at_last_mark")
                if k in result
            }
        verdict = verdicts["v6a"]
        row = dict(
            id=model.name,
            strategy_id=model.name,
            campaign_id=profile["campaign_id"],
            symbol=symbol,
            hold_bars=hold,
            **sizing_evidence(research),
            fee_bps=FEE_BPS,
            slippage_bps=SLIPPAGE_BPS,
            tick_size=str(spec.tick_size),
            quantity_step=str(spec.quantity_step),
            minimum_quantity=str(spec.minimum_quantity),
            minimum_notional_usdt=str(spec.minimum_notional),
            source=SOURCE,
            zone_source=required_source(symbol),
            rule_version=V6_PRESET,
            preset=V6_PRESET,
            observe_v6b=research["observeV6B"],
            rule_hash=profile["rule_hash"],
            **verdict,
        )
        if paper:
            row["paper_execution"] = paper
        if hold is None:
            row.update(exit_mode="sweep_wick_rr" if paper else label, risk_multiple=3)
        if row["outcome"] == "PASS":
            row["strategy_def"] = model.model_dump(mode="json")
        strategies.append(row)
    provenance = dict(
        first_bar_ms=raw_start,
        oos_first_bar_ms=start,
        end_exclusive_ms=end,
        analysis_at_ms=cut,
        catalog_at_ms=snapshot.available_at_ms,
        bars=len(rows),
        source="Bybit REST LAST + MARK + funding",
        availability=profile["availability"],
        raw_sha256=sha256((data_root / "public_data" / f"{symbol}.json.gz").read_bytes()).hexdigest(),
        **extra,
    )
    save(
        folder / "evidence" / f"{symbol}.json.gz",
        dict(
            campaign_id=profile["campaign_id"],
            rule_version=V6_PRESET,
            **provenance,
            decisions=events,
            unavailable=signal_data["unavailable"],
            accounting=ledgers,
            pairs=pairs,
        ),
    )
    return dict(
        symbol=symbol,
        status="evaluated",
        strategies=strategies,
        zone_source=required_source(symbol),
        coverage=signal_data["coverage"],
        retention=retention(events),
        pairs=pairs,
        **({"memory_bands": memory_bands(events)} if research["observeV6B"] else {}),
        **provenance,
    )
