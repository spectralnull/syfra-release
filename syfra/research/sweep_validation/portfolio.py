"""One isolated Monitor wallet per scenario. No runtime state or live signal database is attached."""

import json
import resource
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal as D
from functools import lru_cache

import paper
import paper_orders
from sweep_bracket import exit_touch

from research.sweep_validation.common import (
    DAY,
    END,
    EXITS,
    OUT,
    RESULTS,
    PAPER,
    ROUNDS,
    STEP,
    VERSIONS,
    digest,
    instruments,
    load,
    save,
    spec_for,
    table,
    window,
)
from research.sweep_validation.receipts import recorded

ROOT = RESULTS / "wallet"
SEL = RESULTS / "selection"
MINUTE = 60000


def contract(row, sizing):
    instrument = spec_for(row["symbol"])
    label = row["exit"]
    policy = dict(PAPER["paperExecution"])
    if sizing == "slots":
        policy.update(positionSizing="margin_per_slot", leverage=1)
    return dict(
        symbol=row["symbol"],
        strategy_id=row["id"],
        hold_bars=EXITS[label],
        campaign_id="offline-only",
        max_positions=PAPER["maxPositions"],
        fixed_quote_usdt=PAPER["fixedQuoteUsdt"],
        fee_bps=5.5,
        slippage_bps=2,
        tick_size=str(instrument.tick_size),
        quantity_step=str(instrument.quantity_step),
        minimum_quantity=str(instrument.minimum_quantity),
        minimum_notional_usdt=str(instrument.minimum_notional),
        entry_window_seconds=PAPER["entryWindowSeconds"],
        paper_execution=policy,
        exit_mode=paper_orders.BRACKET if not EXITS[label] else "timer",
        risk_multiple=3,
    )


def receipt(event, wick, received):
    close = event["t"] + STEP
    return dict(
        bar_end=close,
        side=event["side"],
        receipts={
            event["side"]: dict(
                id=event["id"],
                available_at=received,
                valid_until=close + PAPER["entryWindowSeconds"] * 1000 + 1,
                features=dict(
                    zone_source="pivot_proxy", exit_mode=paper_orders.BRACKET, sweep_stop_price=str(wick)
                ),
            )
        },
    )


def quote(sym, stamp, last, mark):
    tick = spec_for(sym).tick_size
    return dict(
        at=stamp,
        event=stamp,
        last=str(last),
        bid=str(last - tick),
        ask=str(last + tick),
        mark=str(mark),
        next_funding=END + DAY,
    )  # Historical settlements are posted before the fills below.


def order(rows, prefer):
    # Swap only within the same symbol. Leave all other ranks untouched.
    result = list(rows)
    if prefer:
        seen = {}
        for i, row in enumerate(rows):
            j = seen.setdefault(row["symbol"], i)
            if row["exit"] == "sweep_wick_3r":
                result[j], result[i] = result[i], result[j]
    return result


def snapshots(sym):
    p = OUT / "market" / (sym + ".json.gz")
    stored = load(p)
    for n in ROUNDS:
        _, start, end = window(n)
        save(
            ROOT / "prices" / str(n) / p.name,
            {
                k: {t: v for t, v in stored[k].items() if start <= int(t) < end}
                for k in ("last", "mark", "funding")
            },
        )


class Prices:
    def __init__(self, n):
        self.n = n
        self.data = {}

    def __call__(self, s):
        if s not in self.data:
            name = s + ".json.gz"
            path = ROOT / "prices" / str(self.n) / name
            if not path.exists():
                snapshots(s)
            raw = load(path)
            self.data[s] = (
                {int(t): tuple(map(D, x)) for t, x in raw["last"].items()},
                {int(t): (D(x[0]), D(x[3])) for t, x in raw["mark"].items()},
                {int(t): D(x) for t, x in raw["funding"].items()},
            )
        return self.data[s]


@lru_cache(maxsize=512)
def minutes(sym, t):
    p = OUT / "minutes" / f"{sym}-{t}.json.gz"
    if not p.exists():
        return {}
    return {int(r[0]): tuple(map(D, r[1:5])) for r in load(p)["response"]["result"]["list"]}


def plan(rows, events, version, delay, end, receipts):
    # At most one signal on a bar and symbol. A frozen rank is global.
    by_sym = defaultdict(list)
    for idx, row in enumerate(rows):
        by_sym[row["symbol"]].append((idx, row))
    queue = defaultdict(list)
    missing = []
    for e in events:
        if e["symbol"] not in by_sym or not e["a"]:
            continue
        t = e["t"] + STEP
        stamp = received = t
        issue = None
        if t >= end:
            issue = "last_bar"
        elif delay:
            record = receipts.get(e["id"])
            if not record:
                issue = "missing_timely_match"
            else:
                received = record["received_ms"]
                stamp = ((received + MINUTE - 1) // MINUTE) * MINUTE
                if stamp > t + PAPER["entryWindowSeconds"] * 1000:
                    issue = "expired"
                elif stamp not in minutes(e["symbol"], t):
                    issue = "no_minute_after_receipt"
        if issue:
            missing.append(dict(id=e["id"], reason=issue))
            continue
        for idx, row in by_sym[e["symbol"]]:
            queue[t].append((stamp, idx, row, e, received))
    for entries in queue.values():
        entries.sort(key=lambda x: (x[0], x[1]))
    return queue, missing


def wallet(db, n, rows, events, prices, version, prefer=False, delay=False, sizing="fixed"):
    _, start, end = window(n)
    initial = D(400 if sizing == "slots" else PAPER["initialCapitalUsdt"])
    st = paper.ledger(db)
    st["cash"] = str(initial)
    positions = st["positions"]
    ranks = {r["symbol"]: r["exit"] for r in reversed(rows)}
    rows = order(rows, prefer)
    queue, ignored = plan(rows, events, version, delay, end, recorded() if delay else {})
    specifications = {r["id"]: contract(r, sizing) for r in rows}
    attempts, series, failures = [], [], []
    flags = Counter()
    volume = fees = funding = notional = exposure = peak_margin = D(0)
    active = {}
    closed = []
    daily = []
    peak = last = initial
    drawdown = pct = D(0)
    contribution = Counter()

    def check_exit(s, ts, price, mark):
        p = positions[s]
        paper.update_position(db, st, p, quote(s, ts, price, mark))
        if s not in positions:
            deal = json.loads(
                db.execute(
                    "SELECT value FROM trades WHERE symbol=? AND opened=?", (s, p["opened_ms"])
                ).fetchone()[0]
            )
            net = D(deal["net_before_funding"]) + D(deal["funding_usdt"])
            closed.append(
                dict(
                    **active.pop(s),
                    close_ms=ts,
                    net=net,
                    reason=deal["exit_reason"],
                    fees=deal["fees_usdt"],
                    funding=deal["funding_usdt"],
                    exit_price=deal["exit_price"],
                )
            )
            contribution[s] += net

    for t in range(start, end, STEP):
        # Funding is owed by existing exposure before executions at the scheduled opening.
        for s, p in list(positions.items()):
            bars, marks, rates = prices(s)
            if t not in bars or t not in marks:
                failures.append(dict(symbol=s, t=t, issue="position_without_mark_or_last"))
                continue
            if t in rates:
                qty = D(p["quantity"]) * (1 if p["side"] == "long" else -1)
                charge = -qty * marks[t][0] * rates[t]
                paper.adjust(st, charge)
                p["funding_posted"] = str(D(p["funding_posted"]) + charge)
                funding += charge
            elif t % spec_for(s).interval == 0:
                failures.append(dict(symbol=s, t=t, issue="missing_expected_settlement"))
            check_exit(s, t, bars[t][0], marks[t][0])

        pending = queue.get(t, [])
        conflicts = Counter(e[3]["symbol"] for e in pending)
        flags["conflicts"] += sum(count > 1 for count in conflicts.values())
        for stamp, _, row, e, received in pending:
            s = e["symbol"]
            bars, marks, _ = prices(s)
            spec = specifications[row["id"]]
            chosen = row["exit"]
            issue = None
            if s in positions:
                issue = "position_already_open"
            elif len(positions) >= PAPER["maxPositions"]:
                issue = "position_limit_reached"
            elif t not in bars or t not in marks or e["t"] not in bars:
                issue = "entry_unpriced"
                failures.append(dict(symbol=s, t=t, issue=issue))
            elif failures and failures[-1]["issue"] == "missing_expected_settlement":
                issue = "funding_pending"
            elif any(stamp - p["mark_at_ms"] >= 90000 for p in positions.values()):
                issue = "stale_position_mark"
            else:
                # Refresh existing marks at simulated quote time. The opening MARK is
                # the only value known from a 15m bar before its close.
                source = minutes(s, t)[stamp] if delay else bars[t]
                price = source[0]
                wick = bars[e["t"]][2 if e["side"] == "long" else 1]
                q = quote(s, stamp, price, marks[t][0])
                obs = {}
                success = paper.enter(db, st, spec, receipt(e, wick, received), q, obs)
                if not success:
                    issue = obs.get("paper_entry_reason", "rejected")
                else:
                    p = positions[s]
                    active[s] = dict(
                        symbol=s,
                        event_id=e["id"],
                        side=e["side"],
                        band=e["band"],
                        exit=chosen,
                        signal_ms=e["t"],
                        received_ms=received,
                        decision_ms=received,
                        entry_ms=stamp,
                        qty=p["quantity"],
                        entry_price=p["price"],
                    )
                    peak_margin = max(peak_margin, paper_orders.committed(st))
                    if paper_orders.committed(st) > min(D(st["cash"]), paper.marked_equity(st)) + D("0.10"):
                        flags["marked_below_margin"] += 1
            flags[issue or "admitted"] += 1
            attempts.append(
                dict(
                    symbol=s,
                    event_id=e["id"],
                    bar_end_ms=t,
                    received_ms=received,
                    decision_ms=received,
                    quote_ms=stamp,
                    exit=chosen,
                    top=ranks[s],
                    result=issue or "admitted",
                )
            )

        if len(positions) > PAPER["maxPositions"]:
            raise ValueError("position limit")
        for s, p in list(positions.items()):
            bars, marks, _ = prices(s)
            if t not in bars or t not in marks:
                continue
            notional += D(p["quantity"]) * D(p["price"])
            exposure += 1
            if "stop_price" in p:
                opened = p["opened_ms"]
                path = (
                    [(m, bar, MINUTE) for m, bar in sorted(minutes(s, t).items()) if m >= opened]
                    if delay and opened >= t
                    else [(t, bars[t], STEP)]
                )
                for ms, bar, step in path:
                    hit = exit_touch(p["side"], *bar[:3], D(p["stop_price"]), D(p["target_price"]))
                    if hit:
                        at = ms if ms > opened and hit[1] == bar[0] else ms + step - 1
                        check_exit(s, at, hit[1], marks[t][1])
                        if s in positions:
                            raise ValueError("unfilled trigger")
                        break
            if s in positions:
                p.update(mark_price=str(marks[t][1]), mark_at_ms=t + STEP - 1)
        equity = paper.marked_equity(st)
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
        pct = max(pct, 100 * (peak - equity) / peak)
        series.append(equity)
        if (t + STEP) % DAY == 0:
            daily.append(equity - last)
            last = equity
    for (doc,) in db.execute("SELECT value FROM fills ORDER BY id"):
        f = json.loads(doc)
        volume += D(f["quantity"]) * D(f["price"])
        fees += D(f["fee_usdt"])
    closed_net = sum((r["net"] for r in closed), D(0))
    opened = []
    for s, p in positions.items():
        marked = (D(p["mark_price"]) - D(p["price"])) * D(p["quantity"]) * (1 if p["side"] == "long" else -1)
        net = marked - D(p["entry_fee"]) + D(p["funding_posted"])
        contribution[s] += net
        opened.append(dict(**active[s], mark=p["mark_price"], net=net))
    net = last - initial
    if len(daily) != 30 or abs(sum(contribution.values()) - net) > D("1e-15") or sum(daily) != net:
        raise ValueError("unbalanced shared wallet")
    result = dict(
        round=n,
        version=version,
        policy="3R" if prefer else "PF",
        clock="observed" if delay else "ideal",
        sizing=sizing,
        initial=initial,
        net=net,
        closed=closed_net,
        open_net=net - closed_net,
        daily=net / 30,
        trades=len(closed),
        open=len(positions),
        expectation=closed_net / len(closed) if closed else None,
        drawdown=drawdown,
        dd_pct=pct,
        fees=fees,
        volume=volume,
        funding=funding,
        average_notional=notional / len(series),
        slot_occupancy_pct=100 * exposure / (len(series) * PAPER["maxPositions"]),
        peak_margin=peak_margin,
        ignored=len(ignored),
        issues=len(failures),
        **flags,
    )
    return dict(
        summary=result,
        contribution=contribution,
        attempts=attempts,
        ignored=ignored,
        failures=failures,
        closed=closed,
        opened=opened,
        daily=daily,
        equity=series,
    )


def run(n):
    manifest = SEL / f"r{n}" / "frozen.json"
    ranking = load(manifest)["rankings"]
    events = [
        e
        for sym in instruments()
        for e in load(SEL / "forward" / (sym + ".json.gz"))["rounds"][str(n)]["events"]
    ]
    prices = Prices(n)
    dest = ROOT / f"r{n}"
    output = []
    cases = [("fixed", "ideal"), ("slots", "ideal")]
    if n == 3:
        matched = recorded()
        same_events = [e for e in events if e["id"] in matched]
        cases.extend([("fixed", "matched"), ("fixed", "observed")])
    for version in VERSIONS:
        for sizing, clock in cases:
            subset = same_events if clock == "matched" else events
            reference = None
            for prefer in (False, True):
                with closing(sqlite3.connect(":memory:")) as db:
                    result = wallet(
                        db, n, ranking[version], subset, prices, version, prefer, clock == "observed", sizing
                    )
                used = {a["event_id"]: a["exit"] for a in result["attempts"] if a["result"] == "admitted"}
                if reference is None:
                    reference = used
                diff = [
                    dict(event=k, pf=reference.get(k), alternative=used.get(k))
                    for k in sorted(reference.keys() | used.keys())
                    if reference.get(k) != used.get(k)
                ]
                summary = result["summary"]
                summary.update(
                    clock=clock,
                    changed=len(diff),
                    changed_exit=sum(bool(r["pf"] and r["alternative"]) for r in diff),
                    frozen_sha256=digest(manifest),
                )
                result["policy_differences"] = diff
                tag = "-".join(summary[k] for k in ("version", "policy", "clock", "sizing"))
                save(dest / (tag + ".json.gz"), result)
                output.append(summary)
                print(n, tag, summary["net"], summary["trades"], summary["issues"], flush=True)
    table(dest / "summary.csv", output)


if __name__ == "__main__":
    started = time.monotonic()
    for n in ROUNDS:
        run(n)
    save(
        ROOT / "run.json",
        dict(seconds=time.monotonic() - started, max_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
    )
