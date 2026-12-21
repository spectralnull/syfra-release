"""Native AlgoMaker technical entries intersected with directional QuantInsight sweeps."""
from decimal import Decimal


from research_profile import native_risk as sweep_risk


def sweep_strategy(symbol, hold, fixed_quote, risk_multiple=3, *, sweep_minutes=15):
    from mm_engine.strategy.ast import StrategyDef, SeriesNode, cmp_gt, const
    from strategy_rules import bind_entries

    positive = cmp_gt(SeriesNode(field="close"), const(0))
    multiple = format(Decimal(str(risk_multiple)).normalize(), "f").replace(".", "p")
    name = f"{symbol}:wick_sweep_{multiple}r" if hold is None else f"{symbol}:wick_sweep_t{hold}"
    return bind_entries(StrategyDef(name=name, long_only=False, entry_long=positive, entry_short=positive,
                                    risk=sweep_risk(fixed_quote, hold)), sweep_minutes)


def technical_strategy(symbol, hold, nominal, indicator, period):
    from mm_engine.strategy.ast import IndicatorDecl, RiskConfig, SeriesNode, StrategyDef, cmp_gt, const, ref
    from strategy_rules import bind_entries

    key = f"{indicator.lower()}{period}"
    signal = ref(key)
    if indicator == "EMA":
        left, right = SeriesNode(field="close"), signal
    elif indicator == "RSI":
        left, right = signal, const(50)
    else:
        raise ValueError(f"Unsupported native confirmation: {indicator}")
    return bind_entries(StrategyDef(
        name=f"{symbol}:wick_sweep_{key}_t{hold}", long_only=False,
        indicators=[IndicatorDecl(id=key, code=indicator, params={"period": period})],
        entry_long=cmp_gt(left, right), entry_short=cmp_gt(right, left),
        risk=sweep_risk(nominal, hold),
    ))


def technical_rules(plan):
    return ([dict(indicator=indicator, period=period)
             for indicator, field in (("EMA", "emaPeriods"), ("RSI", "rsiPeriods"))
             for period in plan[field]]
            + [{"nativeEntry": spec["label"]} for spec in plan.get("nativeEntries", [])])


def build_candidate(symbol, hold, nominal, rule, plan):
    if hold is None and rule is None and plan is None:
        return sweep_strategy(symbol, hold, nominal)
    if rule not in technical_rules(plan):
        raise ValueError("Native rule is outside the selected search.")
    if "nativeEntry" in rule:
        from native_entries import build_native_entry
        label = rule["nativeEntry"]
        spec = next(entry for entry in plan["nativeEntries"] if entry["label"] == label)
        name = f"{symbol}:wick_sweep_native_{label}_t{hold}"
        risk = sweep_risk(nominal, hold)
        return build_native_entry(spec, name, risk)
    return technical_strategy(symbol, hold, nominal, **rule)


def native_directions(strategy, frame, beginning, end):
    """Evaluate the same trailing OHLCV slice as the Monitor only where a sweep passed."""
    from strategy_rules import NATIVE_HISTORY_BARS, NativeHistoryUnavailable, column, native_confirmation

    stamps = frame["timestamp"]
    sweep = frame[column("long")].eq(1) | frame[column("short")].eq(1)
    offsets = (sweep & stamps.ge(beginning) & stamps.lt(end)).to_numpy().nonzero()[0]
    directions, unavailable = {}, []
    for pos in offsets:
        stamp = int(stamps.iloc[pos])
        window = frame.iloc[max(0, pos + 1 - NATIVE_HISTORY_BARS):pos + 1]
        try:
            long, short = native_confirmation(strategy, window)
        except NativeHistoryUnavailable:
            unavailable.append(stamp)
            continue
        directions[stamp] = int(long) - int(short)
    return directions, unavailable


def summary(verdict):
    fields = ("outcome", "reasons", "profit_factor", "max_drawdown_pct", "trades", "final_equity",
              "net_funding_usdt", "ledger_complete", "data_issues")
    return {field: verdict[field] for field in fields}


def mine(symbol, frame, beginning, end, holds, nominal, plan, simulate_period):
    """Freeze the best training parameter per family and exit before evaluating held-out data."""
    from market import DAY
    from strategy_rules import column

    training_start = beginning - plan["trainingDays"] * DAY
    train = frame.loc[frame["timestamp"] < beginning]
    rules = technical_rules(plan)
    scores, winners = {}, {}
    for rule in rules:
        for hold in holds:
            strategy = build_candidate(symbol, hold, nominal, rule, plan)
            # A timed exit changes accounting only. Reuse identical input signals for all exit variants.
            if hold == holds[0]:
                directions, unavailable = native_directions(strategy, train, training_start, beginning)
            verdict = simulate_period(directions, hold, training_start, beginning,
                                      input_issues=["native_confirmation_unavailable"] if unavailable else [])
            scores[strategy.name] = {**summary(verdict), "native_unavailable_bars": len(unavailable)}
            if not verdict["ledger_complete"] or not verdict["trades"]:
                continue
            # The starting capital is identical. Rank by net final equity, then prefer the lower period.
            rank = (Decimal(verdict["final_equity"]), -rule.get("period", 0))
            family = ("native", rule["nativeEntry"]) if "nativeEntry" in rule else ("indicator", rule["indicator"])
            group = (family, hold)
            if group not in winners or rank > winners[group][0]:
                winners[group] = rank, strategy, rule

    references, reference_ledgers = {}, {}
    if plan["compareSweep"]:
        signs = {int(stamp): int(long == 1) - int(short == 1) for stamp, long, short in zip(
            frame["timestamp"], frame[column("long")], frame[column("short")]
        ) if beginning <= stamp < end}
        for hold in holds:
            verdict = simulate_period(signs, hold, beginning, end)
            references[hold] = summary(verdict)
            reference_ledgers[hold] = {k: verdict[k] for k in ("trade_ledger", "funding_ledger", "equity")}

    selected = []
    signal_cache = {}
    for (_, hold), (_, strategy, rule) in winners.items():
        key = tuple(sorted(rule.items()))
        if key not in signal_cache:
            signal_cache[key] = native_directions(strategy, frame, beginning, end)
        directions, unavailable = signal_cache[key]
        verdict = simulate_period(directions, hold, beginning, end,
                                  input_issues=["native_confirmation_unavailable"] if unavailable else [])
        meta = {"technical_rule": rule, "training_metrics": scores[strategy.name],
                "native_unavailable_bars": len(unavailable)}
        if plan["compareSweep"]:
            meta["sweep_baseline"] = references[hold]
        selected.append((strategy, hold, verdict, meta))

    audit = {"training_start_ms": training_start, "training_end_exclusive_ms": beginning,
             "training_results": scores, "selected": [s.name for s, _, _, _ in selected],
             "selection": "highest complete training final equity with a closed trade per family and exit; ties use shorter period",
             "sweep_baseline": references}
    return selected, audit, reference_ledgers
