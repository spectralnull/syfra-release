"""Verify that observing V6-B changed neither decisions nor accounting on a pinned replay."""

from collections import Counter
import argparse
import gzip
import json
from pathlib import Path


def load(path):
    with gzip.open(path, "rt") if path.suffix == ".gz" else path.open() as stream:
        return json.load(stream)


def books(data):
    return {k: v for k, v in data["accounting"].items() if ":wick_sweep_v6a_" in k}


def unavailable(data):
    # Legacy archives have different trailing diagnostics for the base detector.
    return [row[:3] for row in data["unavailable"]]


def verify(left, right):
    a, b = load(left), load(right)
    plain, observed = a["profile"], b["profile"]
    if (
        plain["catalog_id"] != observed["catalog_id"]
        or plain["research_profile"]["observeV6B"]
        or {**plain["research_profile"], "observeV6B": True} != observed["research_profile"]
    ):
        raise ValueError("Expected the same profile with only observeV6B changed")
    for label, report in (("off", a), ("on", b)):
        if report["differences"]:
            raise ValueError(f"{label} diverged from the pinned archive")
    def evidence(report):
        return {item.name: item for item in (report.parent / "evidence").glob("*.json.gz")}

    contracts, other = evidence(left), evidence(right)
    if not contracts or contracts.keys() != other.keys():
        raise ValueError("Coverage changed")
    bands = Counter()
    operations = signals = portfolios = 0
    for symbol, path in contracts.items():
        x, y = load(path), load(other[symbol])
        for field in ("raw_sha256", "oos_first_bar_ms"):
            if x[field] != y[field]:
                raise ValueError(f"{symbol} {field} changed")
        if unavailable(x) != unavailable(y):
            raise ValueError(f"{symbol} V6-A availability changed")
        ledgers = books(x)
        if not ledgers or ledgers != books(y):
            raise ValueError(f"{symbol} accounting changed")
        portfolios += len(ledgers)
        operations += sum(len(v["trade_ledger"]) for v in ledgers.values())
        for original, enriched in zip(x["decisions"], y["decisions"], strict=True):
            observation = enriched.pop("memory", None)
            if original != enriched or (original["v6a"] and not observation):
                raise ValueError(f"{original['event_id']} changed or missing observation")
            if original["v6a"]:
                signals += 1
                bands[observation.get("reason") or ("below_075" if observation["below_075"] else "at_least_075")] += 1
    return dict(
        contracts=len(contracts),
        signals=signals,
        portfolios=portfolios,
        closed_trades=operations,
        bands=bands,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("off", type=Path)
    parser.add_argument("on", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.off, args.on)))
