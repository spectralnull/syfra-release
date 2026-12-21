"""Paired, offline collateral replay. No order transport or writes to a worker database."""

import json
from collections import Counter, defaultdict, deque
from decimal import Decimal as D
from itertools import groupby

from . import strategy_health as health
from .engine import entry_reserve_rate
from .quote_retries import DEPTH_EXPIRED
from .strategy_health import ZERO, number


def positive(value):
    n = number(value)
    if n is None or n <= 0:
        raise ValueError("missing positive execution term")
    return n


def rate(value):
    n = number(value)
    if n is None or not 0 <= n < 1:
        raise ValueError("invalid cost")
    return n


class Wallet:
    """One independent cash, collateral, mark and realized P&L history."""

    def __init__(self, terms):
        self.cash = self.initial = self.peak = positive(terms["initial"])
        self.limit = terms["slots"]
        if type(self.limit) is not int or self.limit < 1:
            raise ValueError("invalid position count")
        self.cap = positive(terms["cap"]) if terms.get("cap") is not None else None
        self.fixed = positive(terms["fixed"]) if terms.get("fixed") is not None else None
        self.positions = {}
        self.gains = self.losses = self.fees = self.funding = ZERO
        self.max_dd = self.dd_pct = self.peak_margin = ZERO
        self.trades = self.admitted = 0
        self.rejected = Counter()

    def equity(self):
        return self.cash + sum((p["size"] * (p["mark"] - p["entry"]) for p in self.positions.values()), ZERO)

    def margin(self):
        return sum((p["margin"] for p in self.positions.values()), ZERO)

    def measure(self):
        equity = self.equity()
        self.peak = max(self.peak, equity)
        self.max_dd = max(self.max_dd, self.peak - equity)
        self.dd_pct = max(self.dd_pct, 100 * (self.peak - equity) / self.peak)
        self.peak_margin = max(self.peak_margin, self.margin())
        if equity <= 0:
            raise ValueError("insolvency requires liquidation evidence")

    def open(self, row, hold):
        symbol = row["symbol"]
        if hold:
            return "health"
        if row.get("spreadRejected"):
            return "spread"
        if symbol in self.positions:
            return "contract"
        route = row.get("stockRoute")
        if route:
            if (route.get("mapping") or {}).get("symbol") != symbol:
                raise ValueError("missing destination listing")
            underlying = route["instrument"]["underlyingId"]
            if any(p.get("stockRoute", {}).get("instrument", {}).get("underlyingId") == underlying
                   for p in self.positions.values()):
                return "contract"
        if len(self.positions) >= self.limit:
            return "slots"
        cash = min(self.cash, self.equity())
        free = cash - self.margin()
        if free <= 0 or self.fixed and free < self.fixed:
            return "margin"
        if row.get("unavailable"):
            raise ValueError("missing destination opportunity")
        budget = min(free, self.fixed or cash / self.limit)
        if self.cap:
            budget = min(budget, self.cap)
        if row["side"] not in ("long", "short"):
            raise ValueError("unknown side")
        price, step = positive(row["price"]), positive(row["step"])
        leverage, fee = positive(row["leverage"]), rate(row["fee"])
        if leverage < 1:
            raise ValueError("invalid leverage")
        # Reserve both sides as in engine.entry_terms. Prices already include friction.
        basis = positive(row.get("sizingPrice", price))
        qty = (budget / entry_reserve_rate(leverage, fee) / basis // step) * step
        if row.get("nominal") is not None:
            qty = min(qty, positive(row["nominal"]) / price // step * step)
        minimum, value = number(row["minQty"]), number(row["minValue"])
        if min(minimum, value) < 0:
            raise ValueError("invalid venue minimum")
        if qty <= 0 or qty < minimum or qty * price < value:
            return "minimum"
        if row.get("capacity") is not None and qty > positive(row["capacity"]):
            raise ValueError("insufficient execution depth")
        self.fill(row, qty, price, leverage, fee)
        return None

    def fill(self, row, qty, price, leverage, fee):
        symbol = row["symbol"]
        cost = qty * price * fee
        self.cash -= cost
        self.fees += cost
        self.positions[symbol] = dict(
            **({"stockRoute": row["stockRoute"]} if "stockRoute" in row else {}),
            receipt=row["receipt"],
            strategy=row["strategy"],
            size=qty if row["side"] == "long" else -qty,
            entry=price,
            margin=qty * price / leverage,
            cost=cost,
            funding=ZERO,
            mark=positive(row.get("mark", price)),
            marked=row["at"],
            covered=row["at"],
        )
        self.admitted += 1
        return None

    def update(self, event):
        position = self.positions.get(event["symbol"])
        if not position or position["receipt"] != event["receipt"]:
            return None
        if position.get("stockRoute") != event.get("stockRoute"):
            raise ValueError("shadow listing changed")
        if event.get("fundingComplete") is True:
            position["covered"] = event["at"]
        kind = event["kind"]
        if kind == "funding":
            delta = -position["size"] * positive(event["mark"]) * number(event["rate"])
            self.cash += delta
            self.funding += delta
            position["funding"] += delta
        if kind in ("mark", "funding"):
            position.update(mark=positive(event["mark"]), marked=event["at"])
            return None
        if kind != "close" or position["covered"] < event["at"]:
            raise ValueError("missing settlement coverage")
        price = positive(event["price"])
        cost = price * abs(position["size"]) * rate(event["fee"])
        pnl = position["size"] * (price - position["entry"]) - cost
        self.cash += pnl
        self.fees += cost
        net = pnl - position["cost"] + position["funding"]
        self.gains += max(net, ZERO)
        self.losses -= min(net, ZERO)
        self.trades += 1
        del self.positions[event["symbol"]]
        return dict(net=net, fee=position["cost"] + cost, strategy=position["strategy"])

    def summary(self, at, age):
        if any(p["covered"] < at or at - p["marked"] > age for p in self.positions.values()):
            raise ValueError("open mark or funding incomplete")
        return dict(
            equity=self.equity(),
            cash=self.cash,
            margin=self.margin(),
            peakMargin=self.peak_margin,
            free=max(ZERO, min(self.cash, self.equity()) - self.margin()),
            dd=self.max_dd,
            ddPct=self.dd_pct,
            fees=self.fees,
            funding=self.funding,
            trades=self.trades,
            entries=self.admitted,
            open=len(self.positions),
            pf=self.gains / self.losses if self.losses else None,
            expectancy=(self.gains - self.losses) / self.trades if self.trades else None,
            rejected=dict(self.rejected),
        )


def compare(terms, events, at, *, policy=None, exit_policy=None):
    """Apply a frozen stream in knowledge order. Optional P0 replay uses only B's prior closes."""
    if policy is not None and policy != health.DEFAULT:
        raise ValueError("historical policy not supported")
    original, shadow = Wallet(terms), Wallet(terms)
    exited = {}
    if exit_policy is not None:
        if policy is not None:
            raise ValueError("Isolate exit policy from Health selection")
        from .roi_protection import api
        roi = api()
        exit_policy = roi.validate(exit_policy)
        if exit_policy["history"]["mode"] != "simulated_margin":
            raise ValueError("Shadow uses its own simulated fills")
    votes, suspended = Counter(), set()
    samples = defaultdict(lambda: deque(maxlen=policy["window"])) if policy else None
    seen, admitted, affected = {}, set(), set()
    avoided = sacrificed = ZERO
    count = extra = 0
    first = None
    prior = 0
    for stamp, group in groupby(events, key=lambda e: e["at"]):
        if type(stamp) is not int or stamp < prior or stamp <= 0:
            raise ValueError("invalid timeline")
        if stamp > at:
            break
        prior = stamp
        for event in group:
            receipt, kind = event["receipt"], event["kind"]
            if not receipt or not event["symbol"] or kind not in ("entry", "close", "mark", "funding"):
                raise ValueError("invalid event")
            identity = (receipt, kind, stamp if kind in ("mark", "funding") else None)
            fingerprint = health.digest(event)
            if identity in seen:
                if seen[identity] != fingerprint:
                    raise ValueError("conflicting duplicate")
                continue
            seen[identity] = fingerprint
            if kind == "entry":
                count += 1
                sid = event["strategy"]
                hold = False if exit_policy else sid in suspended if policy else event["proposed"]
                if type(hold) is not bool or not sid:
                    raise ValueError("missing eligibility")
                reasons = (original.open(event, False), shadow.open(event, hold))
                if exit_policy and reasons[1] is None:
                    spec = roi.select(exit_policy, event.get("holdBars"), sid)
                    if spec:
                        position = shadow.positions[event["symbol"]]
                        position["goal"] = roi.target(spec, event["side"], position["entry"], abs(position["size"]),
                                                      event["leverage"], event["tick"], margin=position["margin"])
                        position["timed"] = spec["timeExit"]["enabled"]
                for wallet, reason in zip((original, shadow), reasons):
                    if reason:
                        wallet.rejected[reason] += 1
                if reasons[0] is None and reasons[1] == "health":
                    affected.add(receipt)
                if reasons[0] is not None and reasons[1] is None:
                    extra += 1
                if first is None and reasons[0] != reasons[1]:
                    first = dict(at=stamp, strategy=sid, original=reasons[0], shadow=reasons[1])
                if None in reasons:
                    admitted.add(receipt)
            elif receipt in admitted:
                a = original.update(event)
                p = shadow.positions.get(event["symbol"])
                goal = p.get("goal") if p and p["receipt"] == receipt else None
                if goal and kind == "close" and not p["timed"] and event.get("reason") == "time":
                    raise ValueError("Untimed Shadow requires an independent tape beyond the timer")
                b = shadow.update(event)
                if goal and kind == "mark" and roi.touched(goal, event[goal["triggerPrice"]]):
                    # Only an executable observation can settle a hypothetical reduction.
                    if (event.get("exitPrice") is None or event.get("exitFee") is None or
                            positive(event["exitCapacity"]) < abs(p["size"])):
                        raise ValueError("Missing executable Shadow exit")
                    b = shadow.update(dict(event, kind="close", price=event["exitPrice"], fee=event["exitFee"]))
                    exited[receipt] = stamp
                    if first is None:
                        first = dict(at=stamp, strategy=p["strategy"], original="hold", shadow="take_profit")
                if kind == "close":
                    if not a and not b and receipt not in exited:
                        raise ValueError("mismatched exit")
                    admitted.remove(receipt)
                if a and receipt in affected:
                    avoided += max(-a["net"], ZERO)
                    sacrificed += max(a["net"], ZERO)
                if b and policy:
                    sid = b["strategy"]
                    samples[sid].append(b)
                    if len(samples[sid]) >= policy["minTrades"]:
                        bad = health.statistical_reasons(health.measures(samples[sid]), policy)
                        votes[sid] = votes[sid] + 1 if bad else 0
                        if votes[sid] >= policy["persistence"]:
                            suspended.add(sid)
        for wallet in (original, shadow):
            wallet.measure()
    if not count:
        raise ValueError("waiting for opportunities")
    a, b = (w.summary(at, terms["maxAgeMs"]) for w in (original, shadow))
    delta = {k: b[k] - a[k] if a[k] is not None and b[k] is not None else None for k in a if k != "rejected"}
    return dict(
        original=a,
        shadow=b,
        delta=delta,
        extra=extra,
        avoided=avoided,
        sacrificed=sacrificed,
        initial=original.initial,
        slots=original.limit,
        signals=count,
        first=first,
        protocol=health.digest([1, terms, policy] + ([exit_policy, roi.SOURCE] if exit_policy else [])),
        **({"exitPolicy":exit_policy, "takeProfits":len(exited)} if exit_policy else {}),
        mode="replay" if policy else "observed",
        at=at,
        authorization="none",
        simulated=True,
    )


def monitor_receipts(root, account, at):
    """Historical candidates precede capacity checks. Use the executor's original variant ranking."""
    from contextlib import closing

    from .campaign_runtime import sequence_offset
    from .engine import eligible, entry_expiry, BAR
    from .store import ExecutionError, external_db

    offset = sequence_offset(root)
    with closing(external_db(root / "monitor/signals.sqlite3")) as db:
        rows = db.execute(
            "SELECT seq,payload FROM live_signal_events WHERE seq<=? ORDER BY seq",
            (account["cursor"] - offset,),
        )
        for seq, value in rows:
            event = json.loads(value)
            if event["campaign_id"] != account["campaign"] or event["bar_end_ms"] <= account["boundary"]:
                continue
            when = event["available_at_ms"]
            if when > at:
                continue
            try:
                spec = eligible(event, account, when)
            except ExecutionError as exc:
                raise ValueError("unverified receipt eligibility") from exc
            yield dict(
                receipt=health.digest(event["entry_receipt_id"]),
                time=when,
                bar=event["bar_end_ms"],
                seq=seq + offset,
                strategy=spec["strategy_id"],
                source=event["signal_symbol"],
                side=event["side"],
                expires=entry_expiry(event),
                due=event["bar_end_ms"] + spec["hold_bars"] * BAR if spec.get("hold_bars") else None,
                variants=[v["strategy_id"] for v in event["eligible_strategies"]],
            )


def modeled_events(signal, facts, at):
    """Destination execution evidence only. A missed slot requires its own executable price."""
    base = dict(receipt=signal["receipt"], symbol=signal["symbol"])
    route = signal.get("stockRoute")
    if route:
        base["stockRoute"] = route
        if facts and (facts.get("stockRoute") != route or
                      (route.get("mapping") or {}).get("symbol") != signal["symbol"]):
            raise ValueError("shadow destination listing mismatch")
    entry = dict(
        base,
        kind="entry",
        at=signal["time"],
        strategy=signal["strategy"],
        proposed=signal.get("proposed"),
        side=signal["side"],
    )
    if signal.get("spreadRejected"):
        return [dict(entry, spreadRejected=True)]
    if not facts or facts["entryAt"] > at:
        return [dict(entry, unavailable=True)]
    if (
        facts["strategy"] != entry["strategy"]
        or facts["side"] != entry["side"]
        or facts["symbol"] != entry["symbol"]
        or facts["entryAt"] < signal["time"]
        or facts["entryAt"] >= signal.get("expires", facts["entryAt"] + 1)
    ):
        raise ValueError("destination mismatch")
    entry.update(
        at=facts["entryAt"],
        price=facts["entry"],
        fee=facts["entryFeeRate"],
        leverage=facts["leverage"],
        step=facts["step"],
        minQty=facts["minQty"],
        minValue=facts["minValue"],
        sizingPrice=facts.get("sizingPrice", facts["entry"]),
        **{k:facts[k] for k in ("tick","holdBars") if k in facts},
        capacity=facts.get("capacity"),
        nominal=facts.get("nominal"),
    )
    events = [entry]
    end = facts.get("exitAt")
    for point in facts.get("observations", []):
        if point["at"] > at:
            continue
        if point["at"] <= entry["at"] or end and point["at"] > end:
            raise ValueError("observation outside position")
        kind = point["kind"]
        if kind not in ("mark", "funding"):
            raise ValueError("invalid market observation")
        events.append(
            dict(
                base,
                kind=kind,
                at=point["at"],
                mark=point["mark"],
                rate=point.get("rate"),
                **{k:point[k] for k in ("last","exitPrice","exitFee","exitCapacity") if k in point},
                fundingComplete=point.get("fundingComplete"),
            )
        )
    if end is not None and end <= at:
        if end <= entry["at"]:
            raise ValueError("invalid exit")
        events.append(
            dict(
                base,
                kind="close",
                at=end,
                price=facts["exit"],
                fee=facts["exitFeeRate"],
                fundingComplete=facts.get("fundingComplete"),
            )
        )
    return events


def destination_file(path, scope, campaign, at):
    """Optional normalized, bounded, read-only tape for receipts without actual executions."""
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_size > 16_777_216:
        raise ValueError("invalid destination file")
    result = {}
    with path.open() as stream:
        for raw in stream:
            row = json.loads(raw, parse_float=D)
            if (
                row.get("schema") != "shadow.destination.v1"
                or row.get("scope") != scope
                or row.get("campaign") != campaign
                or not row.get("evidence")
            ):
                raise ValueError("wrong evidence scope")
            if row["received"] > at:
                continue
            if row["received"] < max(
                [row["entryAt"], row.get("exitAt") or 0] + [p["at"] for p in row.get("observations", [])]
            ):
                raise ValueError("future destination data")
            if not row.get("capacity") or row["receipt"] in result:
                raise ValueError("ambiguous destination depth")
            result[row["receipt"]] = row
    return result


def actual_fills(db, book, campaign, account, signals):
    """Replay only complete single-entry/single-exit trades with reconciled fees and zero funding.
    The actual fill is a conservative indivisible lot. Never extrapolate depth or round upward.
    """
    fills = defaultdict(list)
    for event in book.events:
        fills[event["trade"]].append(event)
    result = {}
    leverage_by_receipt = {s["receipt"]: s.get("paperLeverage") for s in signals}
    routes = {s["receipt"]: s["stockRoute"] for s in signals if s.get("stockRoute")}
    for trade in book.trades:
        if trade["origin"] != "monitor" or trade["campaign"] != campaign:
            continue
        key = trade["id"]
        receipt = book.receipts.get(key)
        if not receipt:
            continue
        hashed = health.digest(receipt)
        if hashed in result:
            result[hashed] = None
            continue
        result[hashed] = None
        if not trade["closed"] or trade["funding"] != 0 or trade["net"] is None:
            continue
        legs = sorted(fills[key], key=lambda e: e["time"])
        if len(legs) != 2 or [leg["kind"] for leg in legs] != ["open", "close"]:
            continue
        first, last = legs
        if first["qty"] != last["qty"] or any(f["fee"] is None for f in legs):
            continue
        qty = positive(first["qty"])
        if account is None:
            if not leverage_by_receipt.get(hashed):
                continue
            if hashed in routes:
                route = routes[hashed]
                if (route["source"] != route["destination"] or not route.get("mapping") or
                        route["mapping"]["symbol"] != trade["symbol"]):
                    continue
            leverage = positive(leverage_by_receipt[hashed])
            sizing = positive(first["price"])
        else:
            terms = db.execute(
                """SELECT m.leverage,m.notional,o.qty FROM monitor_margin_entries m
               JOIN orders o USING(client_id) WHERE o.account=? AND o.campaign=? AND o.client_id=?""",
                (account["id"], campaign, key),
            ).fetchone()
            if not terms or positive(terms[2]) != qty:
                continue
            leverage, sizing = positive(terms[0]), positive(terms[1]) / qty
        entry, exit_price = positive(first["price"]), positive(last["price"])
        fees = number(first["fee"]) + number(last["fee"])
        pnl = qty * (exit_price - entry) * (1 if trade["side"] == "long" else -1)
        if abs(pnl - fees - number(trade["net"])) > D("0.0000001"):
            continue
        result[hashed] = dict(
            **({"stockRoute": routes[hashed]} if hashed in routes else {}),
            entryAt=first["time"],
            exitAt=last["time"],
            entry=entry,
            exit=exit_price,
            entryFeeRate=number(first["fee"]) / (entry * qty),
            exitFeeRate=number(last["fee"]) / (exit_price * qty),
            fundingComplete=True,
            step=qty,
            minQty=qty,
            minValue=0,
            capacity=qty,
            nominal=entry * qty,
            sizingPrice=sizing,
            leverage=leverage,
            symbol=trade["symbol"],
            strategy=trade["strategy"],
            side=trade["side"],
        )
    return result


def rejections(db, account, signals, at):
    """A spread refusal precedes sizing. Depth is size-dependent and cannot be transferred."""
    from .engine import QUOTE_SOURCE

    counts = Counter()
    prefix = QUOTE_SOURCE[account["venue"]] + " bid/ask spread exceeds limit."
    for signal in signals:
        row = db.execute(
            "SELECT receipt,reason FROM decisions WHERE account=? AND seq=? AND time<=?",
            (account["id"], signal["seq"], at),
        ).fetchone()
        if not row or health.digest(row[0]) != signal["receipt"]:
            raise ValueError("unmatched decision")
        if row[1].startswith(prefix):
            signal["spreadRejected"] = True
            counts["spread"] += 1
        elif row[1] in ("Insufficient depth within the price bound.", DEPTH_EXPIRED):
            counts["depth"] += 1
    return dict(counts)


def display(value):
    if isinstance(value, D):
        import math

        n = float(value)
        if not math.isfinite(n):
            raise ValueError("out of display range")
        return n
    if isinstance(value, (tuple, list)):
        return [display(v) for v in value]
    if isinstance(value, dict):
        return {k: display(v) for k, v in value.items()}
    return value


def projection(db, root, scope, status, book, account=None):
    """Keep incomplete evidence local to this comparison. No browser-supplied files or policy."""
    import sqlite3

    from .observe import DIRECTORY

    risk = status["risk"]
    campaign = risk["campaign"]
    info = dict(
        signals=0,
        matched=0,
        simulated=True,
        authorization="none",
        mode="replay" if account is not None else "observed",
    )
    try:
        if risk["mode"] != "observe":
            return dict(info, issue="Observe required")
        if book.divergent:
            return dict(info, issue="Position reconciliation pending")
        if account is not None:
            if risk["policy"] != health.DEFAULT:
                return dict(info, issue="Historical policy differs from the frozen default")
            signals = list(monitor_receipts(root, account, book.at))
            info["signals"] = len(signals)
            info["refused"] = rejections(db, account, signals, book.at)
            info["since"] = account["boundary"]
            info["matched"] = sum(bool(s.get("spreadRejected")) for s in signals)
            frozen = status.get("historicalTerms")
            if not signals:
                return dict(info, issue="Waiting for Monitor receipts")
            if (
                not frozen
                or frozen.get("changed")
                or frozen["since"] > min(s["time"] for s in signals)
                or frozen["revision"] != health.digest(json.loads(account["policy"]))
            ):
                return dict(info, issue="Missing contemporaneous subscription terms or policy revision")
            info["matched"] = 0
            policy = frozen["policy"]
            if policy.get("positionSizing") != "margin_per_slot":
                return dict(info, issue="Historical sizing evidence unavailable")
            terms = dict(
                initial=policy["budgetUsdt"],
                slots=policy["maxPositions"],
                fixed=policy.get("marginPerSlotUsdt"),
                cap=policy["orderCapUsdt"],
                maxAgeMs=risk["policy"]["maxAgeMs"],
            )

            members = {m["strategy"]: m for m in status["items"] if not m.get("ambiguous")}
            for s in signals:
                m = members.get(s["strategy"])
                if not m or m["ref"]["source"] != s["source"]:
                    return dict(info, issue="Historical identity unavailable")
                s["symbol"] = m["symbol"]
            info["since"] = account["boundary"]
        else:
            signals = [
                json.loads(v)
                for (v,) in db.execute(
                    """SELECT body FROM health_signal WHERE scope=? AND campaign=? AND bar<=?
                   AND json_extract(body,'$.time')<=? ORDER BY bar,rowid""",
                    (scope, campaign, book.at, book.at),
                )
            ]
            if not signals:
                return dict(info, issue="Waiting for Monitor receipts")
            if any(s.get("version") != risk["version"] or s["applied"] for s in signals):
                return dict(info, issue="Paper policy changed")
            slots = {s.get("slots") for s in signals}
            wallet = json.loads(db.execute("SELECT value FROM wallet WHERE id=1").fetchone()[0])
            if len(slots) != 1 or None in slots or not wallet.get("initial_balance_usdt"):
                return dict(info, issue="Paper capital or slots unavailable")
            terms = dict(
                initial=wallet["initial_balance_usdt"], slots=slots.pop(), maxAgeMs=risk["policy"]["maxAgeMs"]
            )
            info["since"] = signals[0]["time"]
        info["signals"] = len(signals)
        if not signals:
            return dict(info, issue="Waiting for Monitor receipts")
        if len({s["receipt"] for s in signals}) != len(signals):
            return dict(info, issue="Ambiguous Monitor receipt")
        evidence = destination_file(
            DIRECTORY / (health.digest([scope, campaign]) + ".jsonl"), scope, campaign, book.at
        )
        if book.since > min(s["time"] for s in signals):
            # Analytics date selectors must not truncate the campaign's initial collateral or fills.
            from .system_view import Book, live, paper

            book = Book(book.at, min(s["time"] for s in signals), book.today)
            if account is None:
                paper(db, book)
            else:
                live(db, account["id"], account["venue"], account["env"], book)
        fills = actual_fills(db, book, campaign, account, signals)
        events = []
        for signal in signals:
            receipt = signal["receipt"]
            facts = evidence.get(receipt) or fills.get(receipt)
            if signal.get("spreadRejected") or facts and facts["entryAt"] <= book.at:
                info["matched"] += 1
            events.extend(modeled_events(signal, facts, book.at))
        order = {"funding": 0, "mark": 1, "close": 2, "entry": 3}
        events.sort(key=lambda e: (e["at"], order[e["kind"]]))
        result = compare(terms, events, book.at, policy=health.DEFAULT if account is not None else None)
        return {**info, **display(result)}
    except (OSError, sqlite3.Error, TypeError, KeyError, ArithmeticError, ValueError, IndexError):
        reason = (
            "Destination execution evidence incomplete"
            if info["matched"] < info["signals"]
            else "Pending prices, terms, funding or reconciliation"
        )
        return dict(info, issue=reason)


def fixed_forward(db, scope, status, book, account=None):
    """Fixed-lot A/B from the first flat checkpoint, with contemporaneous vetoes only."""
    import sqlite3

    risk = status["risk"]
    campaign = risk["campaign"]
    info = dict(mode="prospective", model="health.fixed.v1", simulated=True, authorization="none",
                signals=0, matched=0, applied=0)
    try:
        if risk["mode"] != "observe":
            return dict(info, issue="Observe required")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='health_forward_base'").fetchone():
            return dict(info, issue="Waiting for a funded flat Monitor checkpoint")
        base = health.read(db, "SELECT body FROM health_forward_base WHERE scope=? AND campaign=?", (scope, campaign))
        if not base or base["at"] > book.at:
            return dict(info, issue="Waiting for a funded flat Monitor checkpoint")
        start = base["at"]
        initial = positive(base["initial"])
        info.update(since=start, initial=display(initial), slots=base["slots"], protocol=health.digest(base))
        if risk["version"] != base["version"] or health.digest(health.policy(db, (scope, campaign))) != base["policy"]:
            return dict(info, issue="Observe policy changed since baseline")
        revision = "paper"
        if account is not None:
            from .allocation import _saved

            revision = health.destination_revision(account, _saved(db, account) or ())
        if revision != base["revision"] or book.divergent or risk.get("divergent"):
            return dict(info, issue="Subscription changed or ledger divergence")
        if book.since > start:
            from .system_view import Book, paper, live

            book = Book(book.at, start, book.today)
            if account is None:
                paper(db, book)
            else:
                live(db, account["id"], account["venue"], account["env"], book)
        by_receipt = {}
        for (raw,) in db.execute("""SELECT body FROM health_signal WHERE scope=? AND campaign=? AND rowid>?
                                  AND json_extract(body,'$.time')<=? ORDER BY rowid""",
                                 (scope, campaign, base["cursor"], book.at)):
            signal = json.loads(raw)
            key = signal["strategy"], signal["symbol"], signal["receipt"]
            if (key in by_receipt or signal["receipt"] == health.digest(None) or signal["time"] < start
                    or signal["version"] != base["version"] or signal["applied"]
                    or type(signal["proposed"]) is not bool):
                return dict(info, issue="Ambiguous Monitor decision or policy revision")
            by_receipt[key] = signal
        info.update(signals=len(by_receipt), suggested=sum(s["proposed"] for s in by_receipt.values()))
        matched = []
        for trade in book.trades:
            if trade["opened"] < start or trade["campaign"] != campaign or trade["origin"] != "monitor":
                continue
            key = trade["strategy"], trade["symbol"], health.digest(book.receipts.get(trade["id"]))
            signal = by_receipt.pop(key, None)
            if (not signal or signal["side"] != trade["side"] or signal["time"] > trade["opened"]):
                return dict(info, issue="Unmatched Monitor entry")
            if (not trade["closed"] or trade["closed"] < trade["opened"]
                    or any(trade[k] is None for k in ("fee", "funding", "net"))):
                return dict(info, issue="Waiting for final closes, fees and funding")
            matched.append((trade, signal))
            info["matched"] += 1
        # This comparator measures the observed lots only. Count refused or unfilled
        # receipts explicitly and never treat them as additional simulated entries.
        info["unfilled"] = len(by_receipt)
        if not matched:
            return dict(info, issue="Waiting for matching closed lots" if by_receipt else "Waiting for Monitor receipts")
        # Group simultaneous closes before sampling drawdown. Costs already belong to net.
        matched.sort(key=lambda t: (t[0]["closed"], t[0]["id"]))
        curve = deque(maxlen=500)
        tracks = [[], []]
        equity, peaks, dd, pct = [initial] * 2, [initial] * 2, [ZERO] * 2, [ZERO] * 2
        avoided = sacrificed = ZERO
        first = None
        for stamp, group in groupby(matched, key=lambda t: t[0]["closed"]):
            for trade, signal in group:
                net = number(trade["net"])
                tracks[0].append(trade)
                equity[0] += net
                if signal["proposed"]:
                    avoided += max(-net, ZERO)
                    sacrificed += max(net, ZERO)
                    if not first or first["at"] > signal["time"]:
                        first = dict(at=signal["time"], strategy=signal["strategy"], original=None, shadow="health")
                else:
                    tracks[1].append(trade)
                    equity[1] += net
            for i, value in enumerate(equity):
                if value <= 0:
                    return dict(info, issue="Insufficient reference capital")
                peaks[i] = max(peaks[i], value)
                dd[i] = max(dd[i], peaks[i] - value)
                pct[i] = max(pct[i], 100 * (peaks[i] - value) / peaks[i])
            curve.append(dict(at=stamp, kind="closed", receipt=signal["receipt"], a=equity[0], b=equity[1]))
        balances = []
        for i, rows in enumerate(tracks):
            stats = health.measures(rows)
            balances.append(dict(equity=equity[i], dd=dd[i], ddPct=pct[i], fees=stats["fees"],
                                 funding=stats["funding"], trades=len(rows), pf=stats["pf"],
                                 expectancy=stats["expectancy"], returnPct=100 * (equity[i] / initial - 1)))
        a, b = balances
        delta = {k: b[k] - a[k] if None not in (a[k], b[k]) else None for k in a}
        return display(dict(info, at=book.at, original=a, shadow=b, delta=delta, curve=list(curve),
                            avoided=avoided, sacrificed=sacrificed, first=first))
    except (sqlite3.Error, KeyError, ArithmeticError, TypeError, ValueError, IndexError):
        return dict(info, issue="Invalid observation baseline or ledger")
