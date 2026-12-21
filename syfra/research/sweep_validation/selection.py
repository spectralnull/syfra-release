"""Separate training, immutable ranking manifests and forward evaluation on Paper terms."""

import argparse
import json
import os
import resource
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from decimal import Decimal as D
from fractions import Fraction

from ledger import FEE
from paper_replay import simulate_paper

from research.sweep_validation.common import (
    DAY,
    EXITS,
    FLOORS,
    HERE,
    OUT,
    RESULTS,
    PAPER,
    ROUNDS,
    STEP,
    VERSIONS,
    digest,
    fingerprint,
    identity,
    instruments,
    load,
    market,
    save,
    signs,
    table,
    utc,
    window,
)

ROOT = RESULTS / "selection"


def screen(r, floor=0):
    if not r["complete"]:
        return "unavailable"
    if r["trades"] < floor:
        return "insufficient_sample"
    if r["pass_factory"]:
        return "pass"
    if not r["trades"]:
        return "no_trades"
    if D(r["closed"]) <= 0:
        return "nonpositive_expectation"
    return "financial"


def rank(row):
    return (-Fraction(row["gains"]) / Fraction(row["losses"]), row["id"])


def result(data, events, coverage, version, label, end, full=False):
    basic = dict(id=identity(data.sym, version, label), symbol=data.sym, version=version, exit=label)
    if coverage["status"] != "ok":
        return dict(**basic, complete=False, issues=coverage["status"], pass_factory=False)
    lo = coverage["first_ms"]
    v = simulate_paper(
        data.markets,
        data.extrema,
        signs(events, version),
        data.spec,
        lo,
        end,
        profile=PAPER,
        hold=EXITS[label],
    )
    trades = v["trade_ledger"]
    pnl = sum((D(t["net_usdt"]) for t in trades), D(0))
    opened = v["position_at_last_mark"]
    amounts = trades + ([opened] if opened else [])
    volume = sum(
        (abs(D(t["signed_quantity"])) * (D(t["entry"]) + D(t.get("exit", 0))) for t in amounts), D(0)
    )
    bars = sum(
        (t.get("exit_bar_open_ms", end) - t["entry_ms"]) // STEP + int(t.get("exit_ms", end) % STEP > 0)
        for t in amounts
    )
    if any(t["entry_ms"] >= end or t.get("exit_ms", 0) >= end for t in amounts):
        raise ValueError("late trade")
    complete = v["ledger_complete"]
    net = D(v["final_equity"]) - D(PAPER["initialCapitalUsdt"]) if complete else None
    mark = D(v["open_net_marked_usdt"]) if complete else None
    if complete and pnl + mark != net:
        raise ValueError("unbalanced Paper result")
    row = dict(
        **basic,
        complete=complete,
        issues="|".join(v["data_issues"]),
        pass_factory=v["outcome"] == "PASS",
        reasons="|".join(v["reasons"]),
        trades=len(trades),
        closed=str(pnl),
        open=int(bool(opened)),
        mark=mark,
        net=net,
        expectation=str(pnl / len(trades)) if trades and complete else None,
        profit_factor=v["profit_factor"],
        gains=v.get("net_gains_usdt"),
        losses=v.get("net_losses_usdt"),
        dd_pct=v["max_drawdown_pct"],
        fees=volume * FEE,
        funding=v["net_funding_usdt"],
        volume=volume,
        bars=bars,
    )
    if row["pass_factory"] and not (
        complete
        and D(row["losses"]) > 0
        and D(row["gains"]) > D("1.2") * D(row["losses"])
        and Fraction(*v["max_drawdown_fraction"]) < Fraction(5, 100)
    ):
        raise ValueError("inconsistent acceptance")
    if full and complete:
        equity = v["equity"]
        boundaries = [D(equity[max(0, (end - (30 - i) * DAY - lo) // STEP)]) for i in range(31)]
        row["daily"] = [b - a for a, b in zip(boundaries, boundaries[1:])]
        if sum(row["daily"]) != net:
            raise ValueError("daily ledger mismatch")
        row["executions"] = [
            dict(t=t["signal_bar_open_ms"], open="exit" not in t, pnl=t.get("net_usdt")) for t in amounts
        ]
    return row


def run(task):
    sym, phase, signature, rankings = task
    target = ROOT / phase / (sym + ".json.gz")
    signal = OUT / "signals" / target.name
    input_key = signature + digest(signal)
    if target.exists() and load(target).get("input") == input_key:
        return "cached"
    data = market(sym)
    results = {}
    for n in ROUNDS:
        train, cut, end = window(n)
        start, end = (train, cut) if phase == "train" else (cut, end)
        events, cover = data.slice(start, end)
        reasons = Counter(e["reason"] for e in events)
        cover.update(
            candidates=len(events),
            v6a=reasons["preserved"],
            veto=reasons["vetoed"],
            missing_tick=reasons["tick_unavailable"],
            off_grid=reasons["off_tick_grid"],
        )
        rows = []
        for version in VERSIONS:
            for label in EXITS:
                if phase == "forward" and identity(sym, version, label) not in rankings[n]:
                    continue
                row = result(data, events, cover, version, label, end, phase == "forward")
                if phase == "train":
                    row.update({f"floor_{f}": screen(row, f) for f in FLOORS})
                rows.append(row)
        results[n] = dict(coverage=cover, rows=rows)
        if phase == "forward":
            results[n]["events"] = events
    save(target, dict(symbol=sym, input=input_key, rounds=results))
    return "done"


def freeze():
    from prepare_research import prepare

    model = prepare(PAPER)["model"]
    source = [load(ROOT / "train" / (s + ".json.gz")) for s in instruments()]
    for n in ROUNDS:
        training, cut, end = window(n)
        rows = [row for item in source for row in item["rounds"][str(n)]["rows"]]
        coverage = [item["rounds"][str(n)]["coverage"] for item in source]
        if any(r["end_ms"] != cut for r in coverage):
            raise ValueError("wrong cut")
        dest = ROOT / f"r{n}"
        table(dest / "train.csv", rows)
        table(dest / "training_coverage.csv", coverage)
        rankings = {}
        for v in VERSIONS:
            approved = sorted([r for r in rows if r["version"] == v and r["pass_factory"]], key=rank)
            rankings[v] = [
                {k: r[k] for k in ("id", "symbol", "exit", "trades", "gains", "losses")} for r in approved
            ]
        manifest = dict(
            round=n,
            start=utc(training),
            cut=utc(cut),
            end_exclusive=utc(end),
            terms=PAPER,
            compiled=model,
            interval="[start,end)",
            floor=None,
            sensitivity=FLOORS[1:],
            training_sha256=digest(dest / "train.csv"),
            coverage_sha256=digest(dest / "training_coverage.csv"),
            order="PF descending as exact fraction, then strategy id",
            alternative="3R first within same eligible symbol at the same instant",
            positions="mark at cutoff and start each test flat",
            rankings=rankings,
        )
        path = dest / "frozen.json"
        if path.exists() and load(path) != json.loads(json.dumps(manifest)):
            raise ValueError("frozen ranking changed, use an independent output directory")
        if not path.exists():
            save(path, manifest)
        print(n, {v: len(a) for v, a in rankings.items()}, digest(path), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("train", "forward"))
    parser.add_argument("--workers", type=int, default=3, choices=range(1, 13))
    parser.add_argument("--follow", action="store_true")
    args = parser.parse_args()
    os.nice(10)
    began = time.monotonic()
    signature = fingerprint() + digest(HERE / "selection.py")
    rankings = {}
    if args.phase == "forward":
        for n in ROUNDS:
            path = ROOT / f"r{n}" / "frozen.json"
            signature += digest(path)
            rankings[n] = {row["id"] for rows in load(path)["rankings"].values() for row in rows}
    pending = set(instruments())
    active = set()
    counter = Counter()
    with ProcessPoolExecutor(args.workers) as pool:
        while pending or active:
            for s in sorted(pending):
                if len(active) >= args.workers * 2:
                    break
                if not (OUT / "signals" / (s + ".json.gz")).exists():
                    continue
                active.add(pool.submit(run, (s, args.phase, signature, rankings)))
                pending.remove(s)
            if not active:
                if not args.follow or (OUT / "signals-ended").exists():
                    raise ValueError(f"Missing data {pending}")
                time.sleep(3)
                continue
            done, active = wait(active, timeout=4, return_when=FIRST_COMPLETED)
            for job in done:
                counter[job.result()] += 1
                if sum(counter.values()) % 25 == 0:
                    print(counter, round(time.monotonic() - began, 2), flush=True)
    if args.phase == "train":
        freeze()
    save(
        ROOT / (args.phase + ".json"),
        dict(
            count=counter,
            workers=args.workers,
            seconds=time.monotonic() - began,
            max_worker_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        ),
    )


if __name__ == "__main__":
    main()
