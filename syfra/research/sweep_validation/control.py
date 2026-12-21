"""Retrospective conditional randomization. No admission or wallet code consumes its output."""

import argparse
import os
import random
import resource
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal as D
from hashlib import sha256
from itertools import chain

import numpy as np
from bracket_ledger import simulate_bracket
from ledger import FEE, fill, simulate
from sweep_bracket import exit_touch, levels

from research.sweep_validation.common import (
    EXITS,
    HERE,
    OUT,
    RESULTS,
    PROFILE,
    ROUNDS,
    STEP,
    archived,
    digest,
    fingerprint,
    identity,
    instruments,
    load,
    market,
    regression,
    save,
    signs,
    table,
    window,
)

BASESEED = 20261213
DEST = RESULTS / "control"
BARCOUNT = 30 * 96
CAPITAL = D(str(PROFILE["initialCapitalUsdt"]))



def draw(events, n, symbol, seed):
    discarded = set()
    for side in ("long", "short"):
        group = [e for e in events if e["side"] == side and e["valid"]]
        k = sum(not e["a"] for e in group)
        stream = f"{BASESEED}|{n}|{symbol}|{side}|{seed}"
        rng = random.Random(int.from_bytes(sha256(stream.encode()).digest(), "big"))
        discarded.update(rng.sample([e["t"] for e in group], k))
    return {t: v for t, v in signs(events, "eligible").items() if t not in discarded}


def native(data, hold, start, end, signals):
    if hold:
        return simulate(None, data.markets, signals, data.spec, hold, start, end, profile=PROFILE)
    return simulate_bracket(data.markets, data.extrema, signals, data.spec, start, end, profile=PROFILE)


def isolated(data, t, direction, hold, end):
    # Restrict only the flat tail. A single-entry call to the original ledger
    # supplies the quantity, fees, funding, rounding, intrabar order and every mark.
    at = t + STEP
    if at >= end or (hold and at + hold * STEP >= end):
        return None
    if hold:
        finish = at + (hold + 1) * STEP
    else:
        side = "long" if direction == 1 else "short"
        tick = data.spec.tick_size
        entry = fill(data.last[at][0], direction, tick)
        wick = data.extrema[t][1 if direction == 1 else 0]
        finish = end
        try:
            stop, target = levels(side, entry, wick, tick)
            for x in range(at, end, STEP):
                if exit_touch(side, *data.last[x][:3], stop, target):
                    finish = x + STEP
                    break
        except ValueError:
            finish = at + STEP
    v = native(data, hold, t, finish, {t: direction})
    if not v["ledger_complete"]:
        return {"issues": v["data_issues"]}
    position = v.get("position_at_last_mark")
    if not v["trade_ledger"] and not position:
        return None
    tr = position or v["trade_ledger"][0]
    q = abs(D(tr["signed_quantity"]))
    notional = q * D(tr["entry"])
    marks = [D(x) - CAPITAL for x in v["equity"][2:]]
    if not marks or (position and finish != end):
        raise ValueError("invalid path")
    cost = notional + (D(tr["exit"]) * q if not position else 0)
    funding = D(v["net_funding_usdt"])
    return dict(
        t=t,
        entry=at,
        last=finish - STEP,
        volume=cost,
        notional=notional,
        funding=funding,
        fees=cost * FEE,
        closed=int(not position),
        pnl=marks[-1],
        marks=marks,
        trade=tr,
        exposure=max(1, len(marks) - int(bool(hold))),
    )


def replay(paths, mask):
    # Timer and bracket ledgers disallow a second admission on the exit bar.
    blocked = -1
    cash = CAPITAL
    chosen = []
    for t, p in paths.items():
        if not p or t not in mask or t + STEP <= blocked:
            continue
        if cash < p["notional"] * (1 + FEE):
            continue
        chosen.append(t)
        blocked = p["last"]
        cash += p["pnl"]
    return tuple(chosen)


def check(paths, chosen, ref, lo):
    actual = [paths[t]["trade"] for t in chosen]
    expected = list(ref["trade_ledger"])
    if ref.get("position_at_last_mark"):
        expected.append(ref["position_at_last_mark"])
    if not ref["ledger_complete"] or actual != expected:
        raise ValueError("control path differs from original trade ledger")
    cash = CAPITAL
    i = 0
    curve = ref["equity"]
    for t in chosen:
        p = paths[t]
        begin = (p["entry"] - lo) // STEP + 1
        if any(D(x) != cash for x in curve[i:begin]):
            raise ValueError("non-flat gap")
        for j, m in enumerate(p["marks"]):
            if D(curve[begin + j]) != cash + m:
                raise ValueError("mark mismatch")
        i = begin + len(p["marks"])
        cash += p["pnl"]
    if any(D(x) != cash for x in curve[i:]):
        raise ValueError("final mark mismatch")
    if sum((paths[t]["funding"] for t in chosen), D(0)) != D(ref["net_funding_usdt"]):
        raise ValueError("funding mismatch")


def build(data, n, events, lo, end, seed_count, cache, signature):
    eligible = signs(events, "eligible")
    masks = [signs(events, "v6a")] + [draw(events, n, data.sym, i) for i in range(seed_count)]
    groups = []
    for side in ("long", "short"):
        group = [e for e in events if e["side"] == side and e["valid"]]
        k = sum(not e["a"] for e in group)
        if group:
            groups.append(
                dict(symbol=data.sym, side=side, size=len(group), removed=k, fixed=k in (0, len(group)))
            )
    exits = {}
    for label, hold in EXITS.items():
        paths = {t: isolated(data, t, direction, hold, end) for t, direction in eligible.items()}
        issues = sorted(set(chain.from_iterable(p.get("issues", []) for p in paths.values() if p)))
        if issues:
            exits[label] = dict(issues=issues)
            continue
        selected = [replay(paths, m) for m in masks]
        tests = 0
        # Validate the observed strategy and the first random draw against the native book.
        for i in range(2):
            ref = native(data, hold, lo, end, masks[i])
            check(paths, selected[i], ref, lo)
            if n == 3 and i == 0:
                past = load(archived() / "evidence" / (data.sym + ".json.gz"))["accounting"][
                    identity(data.sym, "v6a", label)
                ]
                if ref["equity"] != past["equity"] or ref["funding_ledger"] != past["funding_ledger"]:
                    raise ValueError(data.sym + " diverged from regression")
            tests += 1
        for p in paths.values():
            if p:
                p.pop("trade")
        exits[label] = dict(paths={t: p for t, p in paths.items() if p}, chosen=selected, checks=tests)
    save(
        cache,
        dict(
            symbol=data.sym, signature=signature, events=events, groups=groups, exits=exits, seeds=seed_count
        ),
    )


def process(task):
    sym, n, count, signature = task
    cache = DEST / f"r{n}" / "cache" / (sym + ".json.gz")
    if cache.exists():
        saved = load(cache)
        if saved["signature"] == signature:
            old = saved["seeds"]
            if old >= count:
                return "cached"
            if "events" in saved:
                masks = [draw(saved["events"], n, sym, i) for i in range(old, count)]
                for value in saved["exits"].values():
                    if "paths" in value:
                        paths = {
                            int(t): dict(p, notional=D(p["notional"]), pnl=D(p["pnl"]))
                            for t, p in value["paths"].items()
                        }
                        value["chosen"].extend(replay(paths, m) for m in masks)
                saved["seeds"] = count
                save(cache, saved)
                return "extended"
    data = regression(sym) if n == 3 else market(sym)
    _, start, end = window(n)
    events, coverage = data.slice(start, end)
    if coverage["status"] != "ok":
        save(cache, dict(signature=signature, symbol=sym, seeds=count, issues=coverage["status"]))
        return "missing"
    build(data, n, events, coverage["first_ms"], end, count, cache, signature)
    return "verified"


def summarize(n, count):
    base = DEST / f"r{n}"
    size = count + 1
    _, start, end = window(n)
    cases = ["v6a", *range(count)]
    missing, groups, summary, all_rows = [], [], [], []
    loaded = [load(base / "cache" / (s + ".json.gz")) for s in instruments()]
    for row in loaded:
        groups.extend(row.get("groups", []))
    table(base / "groups.csv", groups)
    for label in EXITS:
        changes = np.zeros((size, BARCOUNT))
        stats = np.zeros((size, 8))
        samples = checks = 0
        for r in loaded:
            cache = r.get("exits", {}).get(label, {})
            if "paths" not in cache:
                missing.append(
                    dict(symbol=r["symbol"], exit=label, issues=r.get("issues", cache.get("issues")))
                )
                continue
            samples += 1
            checks += cache["checks"]
            selected = defaultdict(list)
            for idx, chosen in enumerate(cache["chosen"][:size]):
                for t in chosen:
                    selected[t].append(idx)
            for t, idx in selected.items():
                p = cache["paths"][str(t)]
                offset = (p["entry"] - start) // STEP
                marks = np.array(p["marks"], dtype=float)
                changes[idx, offset : offset + len(marks)] += np.diff(marks, prepend=0.0)
                stats[idx] += np.array(
                    [
                        p["closed"],
                        p["exposure"],
                        p["volume"],
                        p["fees"],
                        p["funding"],
                        float(p["pnl"]) * p["closed"],
                        1 - p["closed"],
                        float(p["notional"]) * p["exposure"],
                    ],
                    float,
                )
        if not samples:
            raise ValueError("no usable contracts")
        curves = np.cumsum(changes, axis=1)
        peaks = np.maximum(0, np.maximum.accumulate(curves, axis=1))
        dd = np.max(peaks - curves, axis=1)
        pct = np.max((peaks - curves) / (peaks + float(CAPITAL) * samples), axis=1) * 100
        days = changes.reshape(size, 30, 96).sum(axis=2)
        rows = []
        for i, case in enumerate(cases):
            trades, bars, vol, fees, funding, closed, opened, notional = stats[i]
            rows.append(
                dict(
                    exit=label,
                    case=case,
                    contracts=samples,
                    trades=int(trades),
                    open=int(opened),
                    net=curves[i, -1],
                    closed=closed,
                    expectation=closed / trades if trades else None,
                    daily=curves[i, -1] / 30,
                    exposure_pct=100 * bars / (BARCOUNT * samples),
                    average_notional=notional / BARCOUNT,
                    drawdown=dd[i],
                    drawdown_pct=pct[i],
                    volume=vol,
                    fees=fees,
                    funding=funding,
                )
            )
        all_rows.extend(rows)
        for key in rows[0]:
            if key in ("exit", "case", "contracts"):
                continue
            values = np.array([r[key] for r in rows[1:]], float)
            result = rows[0][key]
            tie = np.isclose(values, result, rtol=0, atol=1e-9)
            pct_rank = 100 * ((values < result - 1e-9).sum() + 0.5 * tie.sum()) / count
            summary.append(
                dict(
                    exit=label,
                    metric=key,
                    contracts=samples,
                    checks=checks,
                    seeds=count,
                    v6a=result,
                    q05=np.quantile(values, 0.05),
                    median=np.median(values),
                    q95=np.quantile(values, 0.95),
                    mean=values.mean(),
                    percentile=pct_rank,
                )
            )
        np.save(base / (label + "-daily.npy"), days, allow_pickle=False)
    table(base / "simulations.csv", all_rows)
    table(base / "quantiles.csv", summary)
    table(base / "exclusions.csv", missing)
    return dict(
        round=n,
        groups=len(groups),
        fixed=sum(g["fixed"] for g in groups),
        seeds=count,
        net=[r for r in summary if r["metric"] == "net"],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seeds", type=int, default=100)
    p.add_argument("--rounds", nargs="+", type=int, choices=ROUNDS, default=ROUNDS)
    p.add_argument("--workers", type=int, choices=range(1, 13), default=3)
    args = p.parse_args()
    if not 1 <= args.seeds <= 1000:
        p.error("use 1..1000")
    os.nice(7)
    for n in args.rounds:
        started = time.monotonic()
        tag = fingerprint() + digest(HERE / "control.py")

        def task(s):
            key = tag
            if n != 3:
                key += digest(OUT / "signals" / (s + ".json.gz"))
            return s, n, args.seeds, key

        with ProcessPoolExecutor(args.workers) as pool:
            for i, status in enumerate(pool.map(process, map(task, instruments())), 1):
                if i % 25 == 0:
                    print("r", n, i, status, round(time.monotonic() - started, 2), flush=True)
        result = summarize(n, args.seeds)
        result.update(
            seconds=time.monotonic() - started,
            workers=args.workers,
            root_seed=BASESEED,
            max_worker_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        )
        save(DEST / f"r{n}" / "run.json", result)
        print(result, flush=True)


if __name__ == "__main__":
    main()
