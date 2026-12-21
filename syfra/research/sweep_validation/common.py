"""Clock, frozen universe, specifications and non-overlapping evaluation windows."""

from datetime import datetime
from decimal import Decimal as D
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from sweep_v6 import keep, rule_hash, ticks

from research.sweep_validation.audit import EXITS as EXITS
from research.sweep_validation.audit import VERSIONS as VERSIONS
from research.sweep_validation.audit import identity as identity
from research.sweep_validation.audit import table as table
from research.sweep_validation.audit import utc as utc
from research.sweep_validation.collect import (
    DAY,
    END,
    OUT,
    RESULTS as RESULTS,
    SOURCE,
    STEP,
    WORKER,
    archive,
    digest,
    load,
    specs,
)
from research.sweep_validation.collect import (
    save as save,
)

HERE = Path(__file__).resolve().parent
GRID = load(HERE / "ticks.json")
PROFILE = load(SOURCE / "replay.json")["profile"]["research_profile"]
PAPER = dict(PROFILE, oosDays=90, paperExecution={"entryMode": "market", "exitMode": "market"})
PAPER.pop("runId")
FLOORS = (0, 10, 20, 30)
ROUNDS = (1, 2, 3)


def window(n):
    if n not in ROUNDS:
        raise ValueError("bad round")
    test_end = END - (3 - n) * 30 * DAY
    return test_end - 120 * DAY, test_end - 30 * DAY, test_end


@lru_cache(None)
def instruments():
    return specs(archive())


@lru_cache(None)
def spec_for(sym):
    s = instruments()[sym]
    lot = s["lotSizeFilter"]
    return SimpleNamespace(
        symbol=sym,
        tick_size=D(s["priceFilter"]["tickSize"]),
        quantity_step=D(lot["qtyStep"]),
        minimum_quantity=D(lot["minOrderQty"]),
        minimum_notional=D(lot["minNotionalValue"]),
        interval=int(s["fundingInterval"]) * 60_000,
        launch=((int(s["launchTime"]) + STEP - 1) // STEP) * STEP,
    )


@lru_cache(None)
def timeline(sym):
    return [
        (int(datetime.fromisoformat(entry["at"]).timestamp() * 1000), D(previous), D(current))
        for entry in GRID
        for symbol, previous, current in entry["changes"]
        if symbol == sym
    ]


def grid(sym, stamp):
    tick = spec_for(sym).tick_size
    for effective, prev, new in reversed(timeline(sym)):
        if stamp < effective < stamp + STEP:
            return None
        if stamp >= effective:
            return tick if tick == new else None
        tick = prev
    return tick


def classify(e):
    # Preserve the exact signed-off coverage of the regression run.
    pinned = e["open_ms"] >= END - 30 * DAY
    tick = e["tick_size"] if pinned else grid(e["symbol"], e["open_ms"])
    try:
        values = ticks(e["raw_ohlc"], tick)
        valid = True
        veto = not keep(e["side"], values)
        reason = "vetoed" if veto else "preserved"
    except ValueError as exc:
        valid = False
        veto = False
        reason = str(exc)
    if pinned and (valid != e["valid"] or (valid and not veto) != e["v6a"]):
        raise ValueError("archived decision mismatch")
    m = e.get("memory", {})
    band = m.get("reason")
    if not band:
        band = ("below_075" if m["below_075"] else "at_least_075") if m else "insufficient_history"
    elif band != "no_competing_extreme":
        band = "insufficient_history"
    return dict(
        symbol=e["symbol"],
        t=e["open_ms"],
        side=e["side"],
        id=e["event_id"],
        valid=valid,
        a=valid and not veto,
        reason=reason,
        tick=str(tick) if tick else None,
        band=band,
    )


@lru_cache(None)
def archived():
    (r,) = (OUT / "original").glob("*/replay.json")
    return r.parent


def original(sym):
    path = archived() / "evidence" / (sym + ".json.gz")
    if not path.exists():
        return []
    return [classify(e) for e in load(path)["decisions"] if e["v5"]]


def market(sym):
    p = OUT / "market" / (sym + ".json.gz")
    r = load(p)
    signals = load(OUT / "signals" / p.name)
    if digest(p) != signals["market_sha256"] or rule_hash() != signals["rule_hash"]:
        raise ValueError("cache integrity failed: " + sym)
    events = [classify(e) for e in signals["events"]] + original(sym)
    events.sort(key=lambda x: x["t"])
    if len(set(e["t"] for e in events)) != len(events):
        raise ValueError("duplicate or conflict")
    last = {int(t): tuple(map(D, x)) for t, x in r["last"].items()}
    marks = {int(t): (D(x[0]), D(x[3])) for t, x in r["mark"].items()}
    rates = {int(t): D(x) for t, x in r["funding"].items()}
    return Data(sym, last, marks, rates, events)


def regression(sym):
    from campaign import table as prices

    raw = load(archive() / "public_data" / (sym + ".json.gz"))
    candles = {int(x[0]): tuple(map(D, x[1:5])) for p in raw["last"] for x in p["response"]["result"]["list"]}
    return Data(sym, candles, prices(raw["mark"]), prices(raw["funding"], funding=True), original(sym))


class Data:
    def __init__(self, sym, last, marks, rates, events):
        self.sym = sym
        self.spec = spec_for(sym)
        self.last = last
        self.extrema = {t: (x[1], x[2]) for t, x in last.items()}
        self.markets = ({t: (x[0], x[3]) for t, x in last.items()}, marks, rates, self.spec.interval)
        self.events = events

    def slice(self, start, end):
        lo = max(start, self.spec.launch)
        warm = max(start - 4 * DAY, self.spec.launch)
        ticks = range(lo, end, STEP)
        missing_last = sum(t not in self.last for t in range(warm, end, STEP))
        missing_mark = sum(t not in self.markets[1] for t in ticks)
        reasons = []
        if lo >= end:
            reasons.append("not_listed")
        if missing_last:
            reasons.append("last_gap")
        if missing_mark:
            reasons.append("mark_gap")
        return [e for e in self.events if lo <= e["t"] < end], dict(
            symbol=self.sym,
            start_ms=start,
            first_ms=lo if lo < end else None,
            end_ms=end,
            warmup=max(0, (lo - warm) // STEP),
            late=self.spec.launch > start,
            bars=len(ticks),
            missing_last_with_warmup=missing_last,
            missing_mark=missing_mark,
            status="|".join(reasons) or "ok",
        )


def signs(events, variant):
    if variant not in ("v6a", "eligible"):
        raise ValueError("unknown variant")
    return {
        e["t"]: 1 if e["side"] == "long" else -1
        for e in events
        if (e["valid"] if variant == "eligible" else e["a"])
    }


def fingerprint():
    import hashlib
    from importlib.metadata import version

    inputs = [
        HERE / "common.py",
        HERE / "ticks.json",
        HERE / "signals.py",
        SOURCE / "replay.json",
        WORKER / "sweep_v6.py",
        WORKER / "factory/ledger.py",
        WORKER / "factory/bracket_ledger.py",
        WORKER / "factory/paper_replay.py",
        WORKER / "sweep_memory.py",
        WORKER / "strategy_rules.py",
    ]
    return hashlib.sha256(
        ("".join(map(digest, inputs)) + version("mm-engine") + rule_hash()).encode()
    ).hexdigest()
