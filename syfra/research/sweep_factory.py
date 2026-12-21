"""Single-stream Sweep integration for the installed AlgoMaker Factory.

The detector's directional checks are part of the signal. Only its final
decisions are projected into AlgoMaker and replayed for each requested exit.
"""
from hashlib import sha256
from pathlib import Path

SOURCE = sha256(Path(__file__).read_bytes()).hexdigest()


def directions(symbol, times, prices, events, unavailable, nominal, hold):
    import pandas as pd
    from mm_engine.strategy.evaluator import evaluate_strategy
    import sweep_v6 as sweep

    expected = {}
    for event in events:
        if not event["v6a"]:
            continue
        stamp = event["open_ms"]
        if (stamp in expected or event["side"] not in sweep.SIDES
                or event["classification"] != "preserved" or not event.get("valid", True)):
            raise ValueError("Conflicting Sweep V6-A event")
        expected[stamp] = 1 if event["side"] == "long" else -1

    invalid = {(stamp, side) for stamp, side, *_ in unavailable}
    columns = dict(timestamp=times, close=[float(prices[t][1]) for t in times])
    for side in sweep.SIDES:
        name = sweep.column(side)
        direction = 1 if side == "long" else -1
        columns[name] = [float(expected.get(t) == direction) for t in times]
        columns[name + "_valid"] = [(t, side) not in invalid for t in times]
    flags = evaluate_strategy(sweep.strategy(symbol, hold, nominal), pd.DataFrame(columns))
    signs = {t: int(bool(a)) - int(bool(b))
             for t, a, b in zip(times, flags["entry_long"], flags["entry_short"], strict=True) if a or b}
    if signs != expected:
        raise ValueError("Sweep V6-A AlgoMaker projection mismatch")
    return signs


def record_fills(events, verdicts, profile, start, end, label):
    """Preserve execution provenance, the sample floor and the native WhatIf verdict."""
    from factory.v6_report import metrics
    from market import STEP

    if verdicts.keys() != {"v6a"}:
        raise ValueError("Unexpected Sweep ledger")
    verdict = verdicts["v6a"]
    eligible = {e["open_ms"]: e for e in events if e["v6a"]}
    seen = set()
    for trade in [*verdict["trade_ledger"], verdict.get("position_at_last_mark")]:
        if not trade:
            continue
        stamp = trade.get("signal_bar_open_ms", trade["entry_ms"] - STEP)
        event = eligible.get(stamp)
        if not event or stamp in seen or trade["entry_ms"] < stamp + STEP:
            raise ValueError("Invalid Sweep fill chronology or duplicate execution")
        seen.add(stamp)
        trade.update(event_id=event["event_id"], classification=event["classification"])
    for stamp, event in eligible.items():
        event.setdefault("executions", {})[label] = {"v6a": stamp in seen}
    metrics(verdict, profile, start, end)


def single_result(row):
    # A resumed campaign may have completed symbols in the previous format.
    return {k: v for k, v in row.items() if k not in ("pairs", "retention")}


def install(campaign):
    """Adapt the worker callbacks in this Factory process only, before the pool forks."""
    from factory import v6_report, v6_research

    if getattr(campaign, "syfra_sweep_source", None) == SOURCE:
        return
    evaluate = v6_research.evaluate_symbol
    save_evidence, save_status = v6_research.save, campaign.save

    def project(*args):
        return {"v6a": directions(*args)}

    def evaluate_symbol(*args):
        return single_result(evaluate(*args))

    def evidence(path, data):
        return save_evidence(path, dict(single_result(data), sweep_factory_source=SOURCE))

    def save(path, data):
        if path.name == "factory.json" and data.get("sweep_comparison", False) is None:
            data = dict(data, recent=[single_result(row) for row in data["recent"]], sweep_factory_source=SOURCE)
            del data["sweep_comparison"]
        return save_status(path, data)

    # The installed worker unconditionally invokes these hooks. Omit the
    # secondary model before simulation and skip both levels of aggregation.
    v6_research.directions = project
    v6_research.evaluate_symbol = evaluate_symbol
    v6_research.save = evidence
    v6_report.compare = record_fills
    v6_report.retention = lambda events: None
    v6_report.report = lambda rows, profile: None
    campaign.save = save
    campaign.syfra_sweep_source = SOURCE
