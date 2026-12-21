"""Offline verification of a pinned v5 campaign. Never call a market endpoint."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
import json
from hashlib import sha256
from pathlib import Path
import resource
import time

from market import load, save
from sweep_v6 import PRESET, SIDES, event_key, keep, ticks, event_tick


def original(path):
    symbol = path.name.split(".")[0]
    root = path.parents[1]
    data = root / "public_data" / path.name
    item = load(path)
    if item["rule_version"] != PRESET or sha256(data.read_bytes()).hexdigest() != item["raw_sha256"]:
        raise ValueError(f"{symbol}: incompatible source or checksum")
    tick = load(root / "results" / (symbol + ".json"))["strategies"][0]["tick_size"]
    rows = {int(r[0]): r[1:5] for p in load(data)["last"] for r in p["response"]["result"]["list"]}
    signals, mismatches, unavailable = {}, [], []
    for row in item["decisions"]:
        stamp = row["bar_open"]
        if stamp < item["oos_first_bar_ms"]:
            continue
        for side in SIDES:
            if row[side]["outcome"] != "PASS":
                continue
            key = event_key(symbol, stamp, side)
            prices = rows[stamp]
            try:
                grid = ticks(prices, event_tick(symbol, stamp, tick))
            except ValueError as exc:
                signals[key] = str(exc)
                unavailable.append(
                    dict(
                        key=key,
                        prices=prices,
                        tick=str(event_tick(symbol, stamp, tick)),
                        stage="grid",
                        reason=str(exc),
                        decimal_only=keep(side, tuple(map(Decimal, prices))),
                    )
                )
                continue
            decision = keep(side, grid)
            o, h, l, c = map(Decimal, prices)
            oracle = (c >= o or c >= (h + l) / 2) if side == "long" else (c <= o or c <= (h + l) / 2)
            floats = keep(side, tuple(map(float, prices)))
            if oracle != decision or floats != decision:
                mismatches.append(
                    dict(
                        key=key,
                        prices=prices,
                        tick=str(event_tick(symbol, stamp, tick)),
                        ticks=grid,
                        decimal=oracle,
                        integer=decision,
                        binary64=floats,
                        stage="directional_veto",
                    )
                )
            if key in signals:
                raise ValueError(f"duplicate {key}")
            signals[key] = decision
    return dict(
        symbol=symbol,
        first=item["oos_first_bar_ms"],
        bars=item["bars"],
        signals=signals,
        mismatches=mismatches,
        unavailable=unavailable,
        peakKiB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )


def recompute(task):
    from campaign import run_symbol
    from unittest.mock import patch
    from sweep_v6 import V6_PRESET

    root, output, profile, symbol, expected, saved = task
    directory = output / "campaigns" / profile["campaign_id"]
    target = directory / "results" / (symbol + ".json")
    if saved:
        row = load(target)
        if row["campaign_id"] != profile["campaign_id"] or row["symbol"] != symbol:
            raise ValueError("cached campaign mismatch")
    else:
        with patch("market.page", side_effect=RuntimeError("offline replay has no market access")):
            row = run_symbol(output, symbol, profile, root)
    row["campaign_id"] = profile["campaign_id"]
    diffs = []
    if row["status"] != load(root / "results" / (symbol + ".json"))["status"]:
        diffs.append(dict(key=symbol, stage="status"))
    if row["status"] == "evaluated":
        evidence = load(directory / "evidence" / (symbol + ".json.gz"))
        if (
            evidence["raw_sha256"]
            != sha256((root / "public_data" / (symbol + ".json.gz")).read_bytes()).hexdigest()
        ):
            raise ValueError("cached candles changed")
        actual = {
            e["event_id"]: e["v6a"] if e["valid"] else e["reasons"][0] for e in evidence["decisions"] if e["v5"]
        }
        for key in sorted(set(actual) | set(expected)):
            if expected.get(key) != actual.get(key):
                diffs.append(
                    dict(
                        key=key,
                        stage="v5" if key not in expected or key not in actual else V6_PRESET,
                        original=expected.get(key),
                        replay=actual.get(key),
                    )
                )
        old = load(root / "evidence" / (symbol + ".json.gz"))
        for key, ledger in old["accounting"].items():
            replay = evidence["accounting"][key]
            for field in ("equity", "trade_ledger", "funding_ledger"):
                if field == "trade_ledger":
                    values = [
                        {k: v for k, v in t.items() if k not in ("event_id", "classification")}
                        for t in replay[field]
                    ]
                else:
                    values = replay[field]
                if values != ledger[field]:
                    diffs.append(dict(key=key, stage=field))
    elif expected:
        diffs.append(dict(key=symbol, stage="coverage"))
    if not saved:
        save(target, row)
    return row, diffs, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def full(root, output, workers, original_signals, observe, saved):
    from campaign import campaign_profile
    from factory.v6_report import report
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    from sweep_v6 import V6_PRESET

    started = time.monotonic()
    archive = load(root / "factory.json")
    wire = load(root / "catalog.json.gz")
    settings = dict(archive["profile"]["research_profile"], preset=V6_PRESET, observeV6B=observe)
    profile = campaign_profile(BybitUniverseSnapshot.from_dict(wire), settings)
    folder = output / "campaigns" / profile["campaign_id"]
    if not saved:
        save(folder / "catalog.json.gz", wire)
    tasks = [
        (root, output, profile, p.stem, original_signals.get(p.stem, {}), saved)
        for p in sorted((root / "results").glob("*.json"))
    ]
    rows, differences, peak = [], [], 0
    with ProcessPoolExecutor(workers) as pool:
        for row, diff, rss in pool.map(recompute, tasks):
            rows.append(row)
            differences.extend(diff)
            peak = max(peak, rss)
            if len(rows) % 25 == 0:
                print(len(rows), "contracts", round(time.monotonic() - started, 2), "s", flush=True)
    comparison = report(rows, profile["research_profile"])
    summary = dict(
        verification_only=saved,
        campaign_id=profile["campaign_id"],
        profile=profile,
        workers=workers,
        contracts=len(rows),
        seconds=round(time.monotonic() - started, 3),
        maxWorkerKiB=peak,
        differences=differences,
        bars=sum(row.get("bars", 0) for row in rows),
        sweep_comparison=comparison,
    )
    save(folder / ("verification.json" if saved else "replay.json"), summary)
    print(folder, comparison["retention"]["total"], "differences", len(differences))
    if differences:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", default=4, type=int, choices=range(1, 9))
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--observe", action="store_true")
    parser.add_argument("--verify-saved", action="store_true")
    args = parser.parse_args()
    root, output = args.archive, args.output
    if output.resolve().is_relative_to(root.resolve()):
        parser.error("use a separate output folder")
    profile = load(root / "factory.json")["profile"]
    if profile["rule_version"] != PRESET or profile["sweep_minutes"] != 15:
        parser.error("expected 15m v5")
    started = time.monotonic()
    with ProcessPoolExecutor(args.workers) as pool:
        results = list(pool.map(original, sorted((root / "evidence").glob("*.json.gz"))))
    counts = Counter((k.split(":")[-1], str(v)) for r in results for k, v in r["signals"].items())
    summary = dict(
        campaign=profile["campaign_id"],
        start=profile["oos_start"],
        end=profile["oos_end_exclusive"],
        contracts=len(results),
        bars=sum(r["bars"] for r in results),
        starts=Counter(r["first"] for r in results),
        counts={f"{s}_{v}": n for (s, v), n in counts.items()},
        seconds=round(time.monotonic() - started, 3),
        maxWorkerKiB=max(r["peakKiB"] for r in results),
        workers=args.workers,
        unavailable=[u for r in results for u in r["unavailable"]],
        mismatches=[m for r in results for m in r["mismatches"]],
    )
    save(output / "original.json", dict(summary=summary, contracts=results))
    print(json.dumps(summary), flush=True)
    if args.full or args.verify_saved:
        full(
            root,
            output,
            args.workers,
            {r["symbol"]: r["signals"] for r in results},
            args.observe,
            args.verify_saved,
        )


if __name__ == "__main__":
    main()
