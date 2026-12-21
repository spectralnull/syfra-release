"""Freeze delayed receipt input and publicly recorded LAST bars for a forward fill proxy."""

import argparse
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from research.sweep_validation.audit import table, utc
from research.sweep_validation.collect import (
    END,
    OUT,
    RESULTS,
    SOURCE,
    STEP,
    WORKER,
    archive,
    digest,
    load,
    save,
)


def recorded():
    return {x["key"]: x for x in load(SOURCE / "as-known-1.json")["events"] if x["status"] == "matched"}


def publish():
    rows = []
    for i, root in enumerate(
        [archive().parents[1], WORKER / ".state/account-runtimes/paper", WORKER / ".state"]
    ):
        orig = load(SOURCE / f"as-known-{i}.json")
        path = root / "monitor/paper.sqlite3"
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            first, end, count, symbols = db.execute(
                "SELECT min(opened),max(opened),count(*),count(distinct symbol) FROM observed_bars"
            ).fetchone()
        timely = [
            e["received_ms"] - int(e["key"].split(":")[-2]) - STEP
            for e in orig["events"]
            if "received_ms" in e and e["status"] != "late"
        ]
        rows.append(
            dict(
                source=["campaign", "paper", "legacy"][i],
                first=utc(first),
                last=utc(end),
                bars=count,
                contracts=symbols,
                timely=len(timely),
                median_ms=sorted(timely)[len(timely) // 2] if timely else None,
                **orig["stats"],
            )
        )
    table(RESULTS / "audit" / "receipts.csv", rows)


def minute(key):
    from market import page

    x = key.split(":")
    s, t = x[2], int(x[4]) + STEP
    if t >= END:
        return
    dest = OUT / "minutes" / f"{s}-{t}.json.gz"
    if dest.exists():
        raw = load(dest)
    else:
        raw = page("kline", symbol=s, interval="1", start=t, end=t + STEP - 1, limit=15)
    r = raw["response"]["result"]
    if r["symbol"] != s or sorted(int(row[0]) for row in r["list"]) != list(range(t, t + STEP, 60000)):
        raise ValueError("incomplete minute path")
    if not dest.exists():
        save(dest, raw)
    return dict(event=key, source=raw["url"], sha256=digest(dest), received=raw["received_at_ms"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public", action="store_true")
    args = parser.parse_args()
    publish()
    if args.public:
        with ThreadPoolExecutor(3) as pool:
            table(OUT / "minutes" / "index.csv", [r for r in pool.map(minute, recorded()) if r])
