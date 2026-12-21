"""Signal counts are independent of exits and independent portfolio paths."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal as D

from market import DAY, STEP
from research_profile import V6_EXITS
from sweep_v6 import SIDES


def counts(buckets):
    kept, removed, missing = (sum(x[key] for x in buckets) for key in ("preserved", "vetoed", "unavailable"))
    n = kept + removed
    return dict(
        preserved=kept,
        vetoed=removed,
        unavailable=missing,
        comparable=n,
        base=n + missing,
        srr=kept / n if n else None,
        coverage=n / (n + missing) if n + missing else None,
    )


def retention(events):
    groups = defaultdict(Counter)
    seen = {}
    for e in events:
        if e["v6a"] and not e["v5"]:
            raise ValueError("V6-A generated a new signal")
        if not e["v5"]:
            continue
        key = e["event_id"]
        if key in seen:
            if seen[key] != e["classification"]:
                raise ValueError("conflicting duplicate event")
            continue
        seen[key] = e["classification"]
        if (e["classification"] == "preserved") != e["v6a"]:
            raise ValueError("V6-A classification does not reconcile")
        month = datetime.fromtimestamp(e["open_ms"] / 1000, timezone.utc).strftime("%Y-%m")
        for axis in ("total", e["side"], month, month + "/" + e["side"]):
            groups[axis][e["classification"]] += 1
    result = {key: counts([groups[key]]) for key in ("total", *SIDES, *sorted(set(groups) - {"total", *SIDES}))}
    if result["total"]["base"] != len(seen):
        raise ValueError("unreconciled V6-A events")
    return result


def memory_bands(events):
    counts = Counter()
    for event in events:
        if event["v6a"]:
            memory = event.get("memory") or {}
            band = memory.get("reason") or ("below_075" if memory.get("below_075") else "at_least_075")
            counts[band] += 1
    return counts


def metrics(verdict, profile, start, end):
    trades = verdict["trade_ledger"]
    n = len(trades)
    complete = verdict["ledger_complete"]
    original = verdict["outcome"]
    if n != verdict["trades"]:
        raise ValueError("logical trade count mismatch")
    if complete and n < profile.get("minClosedTrades", 0):
        verdict["outcome"] = "INSUFFICIENT_SAMPLE"
        verdict["reasons"] = ["INSUFFICIENT_SAMPLE", *verdict["reasons"]]
    net = sum((D(t["net_usdt"]) for t in trades), D(0))
    risks = [
        D(t["net_usdt"]) / risk
        for t in trades
        if t.get("stop") and (risk := abs(D(t["signed_quantity"]) * (D(t["entry"]) - D(t["stop"])))) > 0
    ]
    halves = [[], []]
    for t in trades:
        closed = t.get("exit_ms", t.get("exit_bar_open_ms"))
        halves[int(2 * closed >= start + end)].append(D(t["net_usdt"]))
    return dict(
        trades=n,
        ledger_complete=complete,
        outcome=verdict["outcome"],
        financial=original,
        **({"whatIf": verdict["whatIf"]} if "whatIf" in verdict else {}),
        reasons=verdict["reasons"],
        data_issues=verdict["data_issues"],
        profit_factor=verdict["profit_factor"],
        max_drawdown_pct=verdict["max_drawdown_pct"],
        expectation_usdt=str(net / n) if complete and n else None,
        expectation_r=str(sum(risks) / n) if complete and n and len(risks) == n else None,
        net_usdt=str(D(verdict["final_equity"]) - D(str(profile["initialCapitalUsdt"]))) if complete else None,
        funding_usdt=verdict["net_funding_usdt"],
        trades_per_day=n * DAY / (end - start) if complete else None,
        coverage=(end - start) / (profile["oosDays"] * DAY) if complete else 0,
        closed_halves=[dict(trades=len(part), net_usdt=str(sum(part, D(0)))) for part in halves],
    )


def compare(events, verdicts, profile, start, end, label):
    by_time = {e["open_ms"]: e for e in events if e["v5"]}
    executed, result = {}, {}
    for version, verdict in verdicts.items():
        seen = executed[version] = set()
        for trade in [*verdict["trade_ledger"], verdict.get("position_at_last_mark")]:
            if not trade:
                continue
            stamp = trade.get("signal_bar_open_ms", trade["entry_ms"] - STEP)
            event = by_time[stamp]
            if not event[version] or stamp in seen or trade["entry_ms"] < stamp + STEP:
                raise ValueError("invalid trade chronology or duplicate execution")
            seen.add(stamp)
            trade.update(event_id=event["event_id"], classification=event["classification"])
        result[version] = metrics(verdict, profile, start, end)
        result[version]["without_entry"] = sum(e[version] for e in by_time.values()) - len(seen)
    for stamp, event in by_time.items():
        event.setdefault("executions", {})[label] = {v: stamp in actual for v, actual in executed.items()}
    result["v5_entries"] = Counter(by_time[t]["classification"] for t in executed["v5"])
    result["new_entries"] = len(executed["v6a"] - executed["v5"])
    return result


def report(rows, research):
    from factory.v6_research import exit_name

    contracts, missing = {}, {}
    bands = Counter()
    paired = defaultdict(list)
    samples, screens = defaultdict(list), []
    stages = ("coverage", "technical", "training", "sample", "financial")
    reasons = Counter()
    groups = defaultdict(list)
    for row in rows:
        sym = row["symbol"]
        if row["status"] == "evaluated":
            contracts[sym] = {k: row[k] for k in ("retention", "pairs", "oos_first_bar_ms", "bars", "coverage")}
            if "memory_bands" in row:
                bands.update(row["memory_bands"])
                contracts[sym]["memory_bands"] = row["memory_bands"]
            for axis, stats in row["retention"].items():
                groups[axis].append(stats)
        else:
            missing[sym] = row.get("reason", row["status"])
        for hold in V6_EXITS[research["sweepExits"]]:
            label = exit_name(hold)
            pair = row.get("pairs", {}).get(label)
            if pair is None:
                reason = "technical" if row["status"] == "error" else "coverage"
            else:
                if all(pair[key]["ledger_complete"] for key in ("v5", "v6a")):
                    paired[label].append(pair)
                for version in ("v5", "v6a"):
                    if pair[version]["ledger_complete"]:
                        samples[label + "/" + version].append(pair[version])
                v = pair["v6a"]
                if not v["ledger_complete"]:
                    reason = "coverage" if any("missing" in r for r in v["data_issues"]) else "technical"
                elif v["outcome"] == "INSUFFICIENT_SAMPLE":
                    reason = "sample"
                elif v["outcome"] != "PASS":
                    reason = "financial"
                else:
                    reason = None
                pair["first_elimination"] = reason
            screens.append((sym, reason))
            reasons[reason] += 1
    funnel = []
    for stage in stages:
        before = len(screens)
        symbols = len({s for s, _ in screens})
        screens = [(s, r) for s, r in screens if r != stage]
        funnel.append(
            dict(
                stage=stage,
                received=before,
                eliminated=reasons[stage],
                remaining=len(screens),
                contracts=symbols,
                remaining_contracts=len({s for s, _ in screens}),
            )
        )
    distribution = {}
    for hold in V6_EXITS[research["sweepExits"]]:
        label = exit_name(hold)
        for version in ("v5", "v6a"):
            samples.setdefault(label + "/" + version, [])
    for key, group in samples.items():
        distribution[key] = dict(
            histogram=Counter(str(v["trades"]) for v in group),
            unavailable=len(rows) - len(group),
            floors={
                str(f): dict(
                    below=sum(v["trades"] < f for v in group),
                    lost_passes=sum(v["financial"] == "PASS" and v["trades"] < f for v in group),
                )
                for f in (5, 10, 20)
            },
        )
    totals = {}
    for label, group in paired.items():
        totals[label] = dict(contracts=len(group), new_entries=sum(p["new_entries"] for p in group))
        for version in ("v5", "v6a"):
            values = [p[version] for p in group]
            totals[label][version] = dict(
                trades=sum(v["trades"] for v in values),
                net_usdt=str(sum(D(v["net_usdt"]) for v in values)),
                approved=sum(v["outcome"] == "PASS" for v in values),
                without_entry=sum(v["without_entry"] for v in values),
            )
    return dict(
        floor=research.get("minClosedTrades"),
        contracts=contracts,
        unavailable=missing,
        paired=totals,
        **({"memory_bands": bands} if research.get("observeV6B") else {}),
        retention={k: counts(groups[k]) for k in sorted(set(groups) | {"total", *SIDES})},
        distribution=distribution,
        funnel=funnel,
        availability="simulated_close_reconciled",
        training="none",
    )
