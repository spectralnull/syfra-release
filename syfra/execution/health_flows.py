"""Read-only cash-flow adapters, versioned local imports and UTC performance indices."""

import argparse
import json
from collections import defaultdict
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path

from .health_capture import DIRECTORY, database, record, verified
from .strategy_health import DAY, ZERO, digest, number

EXTERNAL = {"deposit": 1, "withdrawal": -1, "transfer-in": 1, "transfer-out": -1}
OTHER = {"conversion", "fee", "rebate", "funding", "pnl"}
MANDATE = {"allocate": 1, "release": -1}


def normalize(item, binding):
    if item.get("binding") != binding or item.get("schema") != "shadow.flow.v1":
        raise ValueError("wrong destination")
    for k in ("id", "source", "asset", "kind"):
        if not isinstance(item.get(k), str) or not 0 < len(item[k]) <= 128 or not item[k].isprintable():
            raise ValueError("invalid source")
    for k in ("at", "revision", "known"):
        if type(item.get(k)) != int or item[k] <= 0:
            raise ValueError("invalid clock or revision")
    kind = item["kind"]
    if kind not in EXTERNAL.keys() | OTHER | MANDATE.keys() or item["known"] < item["at"]:
        raise ValueError("unknown posting")
    amount, fx = number(item["amount"]), number(item["fx"])
    if not amount or not fx or fx <= 0 or item["asset"] == "USDT" and fx != 1:
        raise ValueError("invalid amount or conversion")
    sign = {**EXTERNAL, **MANDATE}.get(kind)
    if sign and amount * sign <= 0:
        raise ValueError("wrong direction")
    transfer = item.get("transfer")
    if kind.startswith("transfer-") and (not isinstance(transfer, str) or not transfer):
        raise ValueError("missing transfer identity")
    return dict(
        id=digest([item["source"], item["id"]]),
        source=item["source"],
        asset=item["asset"],
        transfer=digest(transfer) if transfer else None,
        kind=kind,
        at=item["at"],
        known=item["known"],
        revision=item["revision"],
        amount=amount,
        fx=fx,
        usdt=amount * fx,
        before=number(item.get("before")),
        after=number(item.get("after")),
    )


def ingest(db, binding, fetch):
    """fetch(cursor) returns a reviewed page with explicit coverage, including empty pages."""
    cursor = None
    seen = set()
    with db:
        while True:
            page = fetch(cursor)
            if page.get("binding") != binding or not isinstance(page.get("records"), list):
                raise ValueError("wrong page")
            for item in page["records"]:
                row = normalize(item, binding)
                for prior in db.execute("SELECT * FROM facts WHERE receipt=? AND kind='flow'", (row["id"],)):
                    old = verified(prior)["data"]
                    if old["revision"] == row["revision"] and digest(old) != digest(row):
                        raise ValueError("conflicting revision")
                record(db, "flow", row["known"], row, row["id"])
            cursor = page.get("next")
            if not cursor:
                coverage = page.get("coverage")
                if coverage:
                    start, end, known = (coverage[k] for k in ("start", "end", "known"))
                    if (
                        not all(type(t) is int for t in (start, end, known))
                        or not 0 < start <= end <= known
                        or not coverage.get("evidence")
                        or coverage.get("reconciled") is not True
                    ):
                        raise ValueError("invalid coverage")
                    record(
                        db,
                        "statement",
                        known,
                        dict(start=start, end=end, evidence=digest(coverage["evidence"])),
                    )
                return
            if cursor in seen or len(seen) >= 10000:
                raise ValueError("non-progressing pagination")
            seen.add(cursor)


def postings(db, until):
    latest = {}
    ranges = []
    for raw in db.execute(
        "SELECT * FROM facts WHERE kind IN ('flow','statement') AND at<=? ORDER BY at,ordinal", (until,)
    ):
        row = verified(raw)["data"]
        if raw["kind"] == "statement":
            ranges.append((row["start"], row["end"]))
        elif row["id"] not in latest or row["revision"] > latest[row["id"]]["revision"]:
            latest[row["id"]] = row
    selected = {}
    for r in latest.values():
        key = (r["kind"], r["transfer"]) if r["kind"].startswith("transfer-") else r["id"]
        if key in selected and any(r[k] != selected[key][k] for k in ("usdt", "at", "before", "after")):
            raise ValueError("conflicting transfer legs")
        selected[key] = r
    return sorted(selected.values(), key=lambda r: (r["at"], r["id"])), sorted(ranges)


class Index:
    def __init__(self, equity):
        self.units = number(equity)
        self.nav = self.peak = D(1)
        self.maxDD = self.dd = ZERO
        self.valid = bool(self.units and self.units > 0)

    def mark(self, equity):
        if not self.valid:
            return
        self.nav = number(equity) / self.units
        self.peak = max(self.peak, self.nav)
        self.dd = 100 * (self.peak - self.nav) / self.peak
        self.maxDD = max(self.maxDD, self.dd)

    def flow(self, before, amount):
        if before is None or number(before) <= 0:
            self.valid = False
            return
        self.mark(before)
        if self.valid:
            self.units += number(amount) / self.nav
            self.valid = self.units > 0

    def result(self):
        return {
            k: v if self.valid else None
            for k, v in dict(
                returnPct=(self.nav - 1) * 100,
                adjustedPeak=self.peak,
                adjustedDD=self.dd,
                adjustedMaxDD=self.maxDD,
                unit=self.nav,
            ).items()
        }


def statement(points, rows, ranges):
    """Account series, independent of mandate flows. Only certified intervals can assert zero flows."""
    if not points:
        return dict(issue="No reconciled equity samples")
    start, end = points[0][0], points[-1][0]
    coverage = start - 1
    for a, b in ranges:
        if a <= coverage + 1:
            coverage = max(coverage, b)
    index = Index(points[0][1])
    index.valid &= coverage >= end
    peak = number(points[0][1])
    dd = worst = ZERO
    totals = defaultdict(lambda: ZERO)
    daily = defaultdict(lambda: ZERO)
    flows = defaultdict(list)
    for row in rows:
        if start < row["at"] <= end:
            totals[row["kind"]] += number(row["usdt"])
            if row["kind"] in EXTERNAL:
                flows[row["at"]].append(row)
                daily[row["at"] // DAY] += number(row["usdt"])
    closes = dict(points)
    for at in sorted(set(closes) | set(flows)):
        group = flows.get(at, [])
        if group:
            before, after = number(group[0]["before"]), number(group[0]["after"])
            total = sum(number(f["usdt"]) for f in group)
            if (
                before is None
                or after is None
                or before + total != after
                or any(number(f["before"]) != before or number(f["after"]) != after for f in group)
            ):
                index.valid = False
            else:
                index.flow(before, total)
        if at in closes:
            value = number(closes[at])
            peak = max(peak, value)
            dd = 100 * (peak - value) / peak if peak > 0 else None
            if dd is not None:
                worst = max(worst, dd)
            index.mark(value)
    return dict(
        since=start,
        through=end,
        nominal=number(points[-1][1]),
        peak=peak,
        dd=dd,
        maxDD=worst if peak > 0 else None,
        flow=sum(daily.values(), ZERO) if coverage >= end else None,
        today=daily[end // DAY] if coverage >= end and start <= end // DAY * DAY else None,
        totals=dict(totals),
        issue=None if index.valid else "Missing statement, denominator or flow valuation",
        **index.result(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", required=True)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    if len(args.binding) != 64 or any(c not in "abcdef0123456789" for c in args.binding):
        parser.error("Invalid binding")
    pages = json.loads(args.file.read_text(), parse_float=D)
    if not pages or pages[-1].get("next") or any(not p.get("next") for p in pages[:-1]):
        parser.error("Incomplete pages")
    iterator = iter(pages)
    with closing(database(DIRECTORY / (args.binding + ".flows.sqlite3"))) as db:
        ingest(db, args.binding, lambda _: next(iterator))


if __name__ == "__main__":
    main()
