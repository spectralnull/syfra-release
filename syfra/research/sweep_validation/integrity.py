"""Final reconciliation checks. Fail closed before publishing a campaign."""

from decimal import Decimal as D

import numpy as np

from research.sweep_validation.analysis import DEST, csv_rows
from research.sweep_validation.common import (
    EXITS,
    OUT,
    RESULTS,
    PAPER,
    ROUNDS,
    SOURCE,
    STEP,
    VERSIONS,
    digest,
    instruments,
    load,
    save,
    window,
)


def must(result, what):
    if not result:
        raise ValueError(what)


def check_controls(n):
    path = RESULTS / "control" / f"r{n}"
    info = load(path / "run.json")
    k = info["seeds"]
    simulations = csv_rows(path / "simulations.csv")
    groups = csv_rows(path / "groups.csv")
    must(
        len(groups) == info["groups"] and sum(x["fixed"] == "True" for x in groups) == info["fixed"], "groups"
    )
    for label in EXITS:
        rows = [r for r in simulations if r["exit"] == label]
        daily = np.load(path / (label + "-daily.npy"), allow_pickle=False)
        must([x["case"] for x in rows] == ["v6a", *map(str, range(k))], "seed IDs")
        must(
            np.allclose(daily.sum(axis=1), [float(x["net"]) for x in rows], rtol=0, atol=1e-8), "daily masks"
        )
    pilot = path / "pilot" / "simulations.csv"
    if pilot.exists():
        lookup = {(r["exit"], r["case"]): r for r in simulations}
        for r in csv_rows(pilot):
            for key in ("net", "trades", "volume", "fees", "funding", "drawdown"):
                must(
                    abs(float(r[key]) - float(lookup[r["exit"], r["case"]][key])) < 1e-8,
                    "seed extension changed pilot",
                )
    return sum(int(x["checks"]) for x in info["net"])


def check_training(n):
    root = RESULTS / "selection" / f"r{n}"
    frozen = load(root / "frozen.json")
    must(frozen["training_sha256"] == digest(root / "train.csv"), "frozen data")
    must(frozen["terms"] == PAPER, "wrong formation terms")
    rows = csv_rows(root / "train.csv")
    must(len(rows) == len(instruments()) * len(EXITS) * len(VERSIONS), "training coverage")
    expected = {r["id"] for r in rows if r["pass_factory"] == "True"}
    actual = {s["id"] for v in VERSIONS for s in frozen["rankings"][v]}
    must(expected == actual, "approval set")
    test = csv_rows(DEST / f"r{n}" / "forward.csv")
    must({x["id"] for x in test} == actual and len(test) == len(actual), "survivorship in selection")
    start, cut, end = window(n)
    for file, left, right in [
        (root / "training_coverage.csv", start, cut),
        (DEST / f"r{n}" / "forward_coverage.csv", cut, end),
    ]:
        for r in csv_rows(file):
            must(int(r["start_ms"]) == left and int(r["end_ms"]) == right, "phase boundary")
            must(
                sum(int(r[k]) for k in ("v6a", "veto", "off_grid", "missing_tick")) == int(r["candidates"]),
                "signal reconciliation",
            )
    return len(actual)


def check_wallet(n):
    _, cut, end = window(n)
    accepted = 0
    for f in sorted((RESULTS / "wallet" / f"r{n}").glob("*.json.gz")):
        data = load(f)
        summary = data["summary"]
        must(len(data["daily"]) == 30 and len(data["equity"]) == 30 * 96, "missing wallet marks")
        must(sum(map(D, data["daily"])) == D(summary["net"]), "wallet daily")
        events = data["closed"] + data["opened"]
        must(
            len(events) == len({r["event_id"] for r in events}) == summary.get("admitted", 0),
            "double admission",
        )
        must(D(summary["closed"]) + D(summary["open_net"]) == D(summary["net"]), "wallet net")
        changes = []
        for e in events:
            must(
                cut
                <= e["signal_ms"]
                < e["signal_ms"] + STEP
                <= e["received_ms"]
                <= e["decision_ms"]
                <= e["entry_ms"]
                < end,
                "late or early order",
            )
            must(e["entry_ms"] <= e["signal_ms"] + STEP + PAPER["entryWindowSeconds"] * 1000, "expired order")
            close = e.get("close_ms", end)
            must(e["entry_ms"] < close <= end, "exit before entry")
            changes.extend([(e["entry_ms"], 1, e["symbol"]), (close, -1, e["symbol"])])
        busy = set()
        for t, d, s in sorted(changes):
            if d > 0:
                must(s not in busy, "symbol duplication")
                busy.add(s)
            else:
                busy.remove(s)
            must(len(busy) <= PAPER["maxPositions"], "sizing breached")
        accepted += len(events)
    return accepted


def main():
    counts = []
    for n in ROUNDS:
        counts.append(
            dict(round=n, checks=check_controls(n), frozen=check_training(n), admissions=check_wallet(n))
        )
    archive = load(RESULTS / "audit/manifest.json")
    for name, sha in archive["hashes"].items():
        if (SOURCE / name).exists():
            must(digest(SOURCE / name) == sha, "original files changed")
    sheets = csv_rows(RESULTS / "audit/accounts.csv")
    must(sum(int(r["trades"]) for r in sheets) == archive["verification"]["closed_trades"], "archive totals")
    must(all(row["version"] == "v6a" for row in sheets), "unexpected strategy in archive")
    signals = [load(p) for p in (OUT / "signals").glob("*.json.gz")]
    must(len(signals) == len(instruments()), "signal coverage")
    elapsed = dict(
        bars=sum(x["bars"] for x in signals),
        peak_kib=max(x["max_rss_kib"] for x in signals),
        accumulated_worker_seconds=sum(x["seconds"] for x in signals),
    )
    save(DEST / "integrity.json", dict(verified=counts, signals=elapsed, original_file_checksums="matched"))
    print(counts, elapsed)


if __name__ == "__main__":
    main()
