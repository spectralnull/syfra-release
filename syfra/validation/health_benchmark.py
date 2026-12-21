"""Offline cost of observation, no RPC, per-order action or market access."""

import json
from pathlib import Path
import sqlite3
import statistics
import tempfile
from time import perf_counter_ns
import tracemalloc
from execution import strategy_health as h
from execution.tests.test_strategy_health import AT, SPEC


def run(db):
    db.execute("CREATE TABLE trades(value TEXT)")
    specs = [dict(SPEC, strategy_id=str(i)) for i in range(100)]
    db.execute("BEGIN")
    db.executemany(
        "INSERT INTO trades VALUES(?)",
        (
            (
                json.dumps(
                    dict(
                        strategy_id=str(i % 100),
                        campaign_id="c",
                        symbol="XUSDT",
                        opened_ms=i,
                        closed_at="1970-01-01T00:01:00Z",
                        fees_usdt="0.1",
                        net_before_funding=2 if i % 3 else -1,
                        funding_usdt=0,
                    )
                ),
            )
            for i in range(10000)
        ),
    )

    db.commit()

    def evaluate():
        h.paper_checkpoint(db, "sim", AT, specs, {}, "c", dict(positions={}, funding=[]), 1000)

    def timing(fn, n):
        values = []
        for _ in range(n):
            start = perf_counter_ns()
            fn()
            values.append((perf_counter_ns() - start) / 1000)
        return dict(
            n=n, medianUs=round(statistics.median(values), 2), p95Us=round(sorted(values)[int(n * 0.95)], 2)
        )

    start = perf_counter_ns()
    evaluate()
    cold = (perf_counter_ns() - start) / 1e6
    key = h.paper_scope("sim"), "c"

    def check():
        h.admission(db, key, "1", AT, AT)

    warm = timing(evaluate, 200)
    veto = timing(check, 2000)
    tracemalloc.start()
    for _ in range(100):
        evaluate()
        check()
    memory = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return dict(
        trades=10000,
        strategies=100,
        firstMs=round(cold, 2),
        unchanged=warm,
        guard=veto,
        warmTracedBytes=memory,
        authorization="none",
        source="synthetic",
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        db = sqlite3.connect(Path(d) / "paper.sqlite3", isolation_level=None)
        try:
            print(json.dumps(run(db)))
        finally:
            db.close()
