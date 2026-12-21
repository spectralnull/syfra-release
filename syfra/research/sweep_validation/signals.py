"""One chronological QuantInsight pass. The last 30 days use original frozen evidence."""

import argparse
import os
import resource
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from decimal import Decimal as D
from functools import lru_cache

from research.sweep_factory import directions
from factory.v6_signals import ClosedTape
from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
from quantinsight.structure_flow.common import Candle
from strategy_rules import evaluate_pair
from sweep_memory import Memory
from sweep_v6 import event_tick, project, rule_hash

from research.sweep_validation.collect import (
    DAY,
    END,
    OUT,
    STEP,
    archive,
    digest,
    load,
    save,
    specs,
)


@lru_cache(maxsize=1)
def catalog():
    return BybitUniverseSnapshot.from_dict(load(archive() / "catalog.json.gz"))


def compute(path):
    started = time.monotonic()
    data = load(path)
    snapshot = catalog()
    sym = data["symbol"]
    tick = snapshot.contract_at(sym, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY).tick_size
    events = []
    count = 0
    gaps = []
    missed = False
    stop = END - 30 * DAY
    with snapshot.activate(snapshot.available_at_ms, max_age_ms=DAY):
        tape = None
        for t in range(data["first"], stop, STEP):
            row = data["last"].get(str(t))
            if not row:
                if not missed:
                    gaps.append(t)
                missed = True
                tape = None
                continue
            if tape is None:
                tape = ClosedTape(sym, tick)
                memory = Memory(tape.book, tick)
            missed = False
            end = t + STEP
            candle = Candle(
                tape.book,
                15,
                "LAST",
                t,
                end,
                *map(D, row),
                end,
                end,
                "bybit:last:" + sym + ":" + str(t),
                clock_kind="simulated",
            )
            tape.push(candle)
            memory.push(candle)
            count += 1
            if not any(e.kind == "SWEEP_CONFIRMED" for e in tape.frame.events):
                continue
            pair = evaluate_pair(
                tape,
                end_ms=end,
                decision_ms=end,
                close=candle.close,
                perspective="reconciled",
                entry_window_seconds=120,
            )
            if not any(r.outcome == "PASS" for r in pair.values()):
                continue
            decisions = project(
                pair,
                symbol=sym,
                opened=t,
                ohlc=row,
                tick=event_tick(sym, t, tick),
                events=tape.frame.events,
                memory=memory,
            )
            for decision in decisions.values():
                e = decision.features["sweep_v6"]
                if e["v5"]:
                    events.append(dict(**e, raw_ohlc=row, available_at_ms=end))
    if events:
        times = [e["open_ms"] for e in events]
        prices = {t: (None, data["last"][str(t)][-1]) for t in times}
        directions(sym, times, prices, events, [], 20, 8)
    elapsed = round(time.monotonic() - started, 3)
    save(
        OUT / "signals" / path.name,
        dict(
            symbol=sym,
            events=events,
            bars=count,
            through=stop,
            gaps=gaps,
            rule_hash=rule_hash(),
            market_sha256=digest(path),
            catalog=snapshot.snapshot_id,
            seconds=elapsed,
            max_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        ),
    )
    return sym, count, len(events), elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8, choices=range(1, 13))
    parser.add_argument("--follow", action="store_true")
    args = parser.parse_args()
    os.nice(8)
    start = time.monotonic()
    wanted = set(specs(archive()))
    active = set()
    failed = 0
    with ProcessPoolExecutor(args.workers) as pool:
        while True:
            ready = sorted((OUT / "market").glob("*.json.gz"), key=lambda p: p.stat().st_mtime)
            for p in ready:
                if len(active) >= args.workers * 2:
                    break
                s = p.name.split(".")[0]
                if s not in wanted:
                    continue
                wanted.remove(s)
                if (OUT / "signals" / p.name).exists():
                    continue
                active.add(pool.submit(compute, p))
            if active:
                done, active = wait(active, timeout=4, return_when=FIRST_COMPLETED)
                for job in done:
                    try:
                        print(
                            len(wanted) + len(active),
                            job.result(),
                            round(time.monotonic() - start, 2),
                            flush=True,
                        )
                    except Exception:
                        import traceback

                        traceback.print_exc()
                        failed += 1
            elif not args.follow or not wanted or (OUT / "collection-ended").exists():
                break
            else:
                time.sleep(3)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
