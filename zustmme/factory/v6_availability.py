"""Replay archived signals from one Monitor's read-only LAST observations at a time."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import sqlite3

from market import load, save, DAY, STEP
from sweep_v6 import project, event_tick
from strategy_rules import evaluate_pair
from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
from quantinsight.structure_flow import MSSConfig, SweepConfig, book_for
from quantinsight.structure_flow.common import Candle, canonical_hash
from quantinsight.structure_flow.journal import StructureJournal
from quantinsight.structure_flow.zones import PivotClusterSource


def observed(task):
    root, path, window, symbol, targets = task
    out = []
    snapshot = None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for key, expected in targets.items():
            stamp, side = key.split(":")[-2:]
            opened = int(stamp)
            end = opened + STEP
            item = dict(key=key, reconciled=expected)
            out.append(item)
            receipt = db.execute(
                "SELECT received FROM observed_bars WHERE symbol=? AND opened=?", (symbol, opened)
            ).fetchone()
            if not receipt:
                item["status"] = "no_receipt"
                continue
            item["received_ms"] = at = receipt[0]
            if at > end + window * 1000:
                item["status"] = "late"
                continue
            if snapshot is None:
                snapshot = BybitUniverseSnapshot.from_dict(load(root / "catalog.json.gz"))
            spec = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
            start = max(opened - 383 * STEP, (spec.launch_time_ms + STEP - 1) // STEP * STEP)
            history = db.execute(
                """SELECT opened,payload,received FROM observed_bars
                WHERE symbol=? AND opened BETWEEN ? AND ? AND received<=? ORDER BY opened""",
                (symbol, start, opened, at),
            ).fetchall()
            item["history"] = len(history)
            # Replay the same observable warm-up as a freshly started Feed.
            # Use the campaign's instrument definition, not a current market request.
            with snapshot.activate(snapshot.available_at_ms, max_age_ms=DAY):
                book = book_for("bybit", symbol)
                pivots = PivotClusterSource(book, 15, "LAST", swing_length=20)
                with StructureJournal(
                    ":memory:",
                    book,
                    sweep_config=SweepConfig(spec.tick_size),
                    mss_config=MSSConfig(spec.tick_size),
                    sweep_minutes=15,
                    known_at_ms=0,
                    segment=f"zustmme:{start}",
                ) as tape:
                    for t, payload, received in history:
                        raw = json.loads(payload)
                        candle = Candle(
                            book,
                            15,
                            "LAST",
                            t,
                            t + STEP,
                            *map(Decimal, raw[1:5]),
                            received,
                            received,
                            "bybit_v5_kline:" + canonical_hash(raw),
                        )
                        tape.publish(candle, published_at_ms=received)
                        tape.publish(pivots.push(candle), published_at_ms=received)
                    base = evaluate_pair(
                        tape,
                        end_ms=end,
                        decision_ms=at,
                        close=candle.close,
                        perspective="as_known",
                        entry_window_seconds=window,
                    )
                    decision = project(
                        base,
                        symbol=symbol,
                        opened=opened,
                        ohlc=raw[1:5],
                        tick=event_tick(symbol, opened, spec.tick_size),
                    )[side]
            value = decision.outcome == "PASS"
            status = (
                "unavailable"
                if decision.outcome == "UNAVAILABLE"
                else "base_changed"
                if base[side].outcome != "PASS"
                else "matched"
                if expected == value
                else "veto_changed"
            )
            item.update(status=status, reasons=decision.reasons, outcome=decision.outcome)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("monitor", type=Path, nargs="+")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    args = parser.parse_args()
    originals = load(args.output / "original.json")
    manifest = load(args.archive / "factory.json")
    if originals["summary"]["campaign"] != manifest["campaign_id"] or args.output.resolve().is_relative_to(
        args.archive.resolve()
    ):
        parser.error("expected an independent replay folder for this campaign")
    window = manifest["profile"]["entry_window_seconds"]
    with ProcessPoolExecutor(args.workers) as pool:
        for i, path in enumerate(args.monitor):
            tasks = [
                (args.archive, path, window, c["symbol"], c["signals"])
                for c in originals["contracts"]
                if c["signals"]
            ]
            rows = [item for group in pool.map(observed, tasks) for item in group]
            stats = Counter(item["status"] for item in rows)
            save(args.output / f"as-known-{i}.json", dict(stats=stats, events=rows, window=window))
            print(i, stats, flush=True)


if __name__ == "__main__":
    main()
