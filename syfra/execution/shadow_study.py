"""Prospective paired replay. A market observation supports at most its recorded depth."""

from collections import Counter, defaultdict, deque

from . import strategy_health as h
from .engine import bybit_market_slippage, entry_terms, quote, InsufficientDepth
from .health_flows import Index
from .replay import sweep
from .shadow_portfolio import Wallet, positive, rate
from .store import ExecutionError
from .strategy_health import number, ZERO

MODEL = "shadow.paired.v2"
EXIT_WAIT = 15000
MARK_AGE = 90000


def depth(row, policy, earliest):
    book = row["book"]
    if book["time"] < earliest or book["receivedAt"] > row["at"] or book["receivedAt"] < earliest:
        raise ValueError("Book outside decision interval")
    return quote(book, row["at"], policy["maxQuoteAgeMs"])


def enter(wallet, row, policy, held, venue="bingx"):
    symbol = row["symbol"]
    if held:
        return "health"
    if row.get("expired"):
        return "expired"
    if symbol in wallet.positions:
        return "contract"
    if len(wallet.positions) >= wallet.limit:
        return "slots"
    room = min(wallet.budget, number(policy["budgetUsdt"]), wallet.cash, wallet.equity()) - wallet.margin()
    if room <= 0 or wallet.fixed and room < wallet.fixed:
        return "margin"
    if not wallet.fixed:
        room = min(room, wallet.budget / wallet.limit)
    if row.get("missing"):
        raise ValueError(row["missing"])
    if row["at"] >= row["expires"] or not row.get("due") or row["due"] <= row["at"]:
        raise ValueError("Entry or timer outside supported window")
    if row["side"] not in ("long", "short"):
        raise ValueError("Unknown side")
    c = row["conditions"]
    if c["mode"] not in ("market", "fok", "ioc") or c["instrument"]["symbol"] != symbol:
        raise ValueError("Unsupported execution or destination")
    fee, lev = rate(c["fee"]), positive(c["leverage"])
    bids, asks = depth(row, policy, row["available"])
    buy = row["side"] == "long"
    levels = asks if buy else bids
    snap = dict(available=room, takerFee=fee, leverages={symbol: {row["side"]: lev}})
    info = {}
    reference = row.get("referenceBook")
    if venue not in ("bybit", "bingx"):
        raise ValueError("Unsupported destination")
    if venue == "bybit":
        if (not reference or not row["available"] <= reference["time"] <= row["at"]
                or not row["available"] <= reference["receivedAt"] <= row["at"]):
            raise ValueError("Missing contemporaneous Bybit reference")
        quote(reference, row["at"], policy["maxQuoteAgeMs"])
    try:
        slippage = (bybit_market_slippage(policy, c["instrument"], row["book"], reference, buy, row["at"])
                    if venue == "bybit" and c["mode"] == "market" else None)
        qty, _, reserve = entry_terms(
            policy,
            c["instrument"],
            row["book"],
            reference,
            snap,
            buy,
            row["at"],
            room,
            execution_venue=venue,
            market_slippage=slippage,
            market_order=c["mode"] == "market",
            evidence=info,
        )
    except InsufficientDepth:
        if levels[-1][0] >= info["limit"] if buy else levels[-1][0] <= info["limit"]:
            return "depth"
        raise ValueError("Truncated depth within limit") from None
    except ExecutionError as exc:
        if "spread exceeds" in str(exc):
            return "spread"
        if "below venue minimum" in str(exc):
            return "minimum"
        raise
    price = sweep(levels, qty)
    wallet.fill(row, qty, price, lev, fee)
    wallet.positions[symbol].update(
        due=row["due"], nextFunding=row.get("nextFunding"), horizon=row.get("horizon"), reserve=reserve
    )
    return None


def advance(w, row, policy):
    p = w.positions.get(row["symbol"])
    if not p or p["receipt"] != row["receipt"]:
        return None
    stamp = row["at"]
    if row["kind"] == "close":
        if not p["due"] <= stamp <= p["due"] + EXIT_WAIT:
            raise ValueError("Missing contemporaneous exit")
        bids, asks = depth(row, policy, p["due"])
        qty = abs(p["size"])
        row = dict(row, price=sweep(bids if p["size"] > 0 else asks, qty))
    if row["kind"] == "funding":
        if p["nextFunding"] and p["nextFunding"] != stamp:
            raise ValueError("Missing intervening settlement")
        p["nextFunding"] = row.get("nextFunding")
    elif p["nextFunding"] and stamp >= p["nextFunding"]:
        raise ValueError("Missing funding rate or settlement mark")
    if (
        not p["nextFunding"]
        and row["kind"] == "mark"
        and not p.get("horizon")
        and p["covered"] == p["marked"]
    ):
        raise ValueError("Initial settlement history not confirmed")
    if row.get("nextFunding"):
        p["nextFunding"] = row["nextFunding"]
    if not p["nextFunding"] and row.get("fundingComplete") is not True:
        raise ValueError("Missing settlement horizon")
    return w.update(dict(row, fundingComplete=True))


def check(w, at):
    for p in w.positions.values():
        if p["size"] * (p["entry"] - p["mark"]) >= p["margin"]:
            raise ValueError("Liquidation model unavailable")
        if at > p["due"] + EXIT_WAIT:
            raise ValueError("Missing timer exit")
        if at - p["marked"] > MARK_AGE:
            raise ValueError("Missing mark")
        if p["nextFunding"] and at >= p["nextFunding"]:
            raise ValueError("Missing settlement")
        if p["nextFunding"] and at < p["nextFunding"] or p.get("horizon") and at <= p["horizon"]:
            p["covered"] = at
    w.measure()


def paired(base, events, at):
    """Evaluate the common prefix only. Equal timestamps keep the supplied knowledge order."""
    if base["model"] != MODEL or base["health"] != h.digest(h.DEFAULT) or base["at"] > at:
        raise ValueError("Incompatible protocol")
    policy = base["policy"]
    a, b = Wallet(base), Wallet(base)
    for w in (a, b):
        w.index = Index(w.cash)
        w.budget = positive(base["dedicated"])
    held = set(base["held"])
    strikes = Counter(base["strikes"])
    samples = defaultdict(lambda: deque(maxlen=h.DEFAULT["window"]))
    for sid, rows in base["history"].items():
        samples[sid].extend(rows)
    curve = deque(maxlen=512)
    curve.append(dict(at=base["at"], receipt=h.digest(base), kind="base", a=a.cash, b=b.cash))
    last = base["at"]
    matched = extra = vetoes = exits = 0
    avoided = missed = additional = sizing = ZERO
    first = None
    seen = {}
    report = dict(
        mode="prospective",
        since=last,
        initial=a.initial,
        slots=a.limit,
        protocol=h.digest(base),
        authorization="none",
        simulated=True,
        applied=0,
        matched=0,
        model=MODEL,
    )

    def balance(w):
        return {**w.summary(last, MARK_AGE), **w.index.result()}

    def snapshot():
        left, right = balance(a), balance(b)
        delta = {
            k: right[k] - left[k] if right[k] is not None and left[k] is not None else None
            for k in left
            if k != "rejected"
        }

        def outstanding(w):
            return sum(
                (
                    p["size"] * (p["mark"] - p["entry"]) - p["cost"] + p["funding"]
                    for p in w.positions.values()
                ),
                ZERO,
            )

        floating = outstanding(b) - outstanding(a)
        report.update(
            original=left,
            shadow=right,
            delta=delta,
            at=last,
            matched=matched,
            first=first,
            extra=extra,
            avoided=avoided,
            sacrificed=missed,
            additional=additional,
            sizing=sizing,
            floating=floating,
            residual=delta["equity"] - (avoided - missed + additional + sizing + floating),
            suggested=vetoes,
            suspended=sorted(held),
            exits=exits,
        )

    receipt = None
    stamp = last
    try:
        for row in events:
            stamp, receipt, kind = row["at"], row["receipt"], row["kind"]
            if stamp > at:
                break
            if stamp < last or stamp <= base["at"] or not receipt:
                raise ValueError("Invalid knowledge order")
            key = (receipt, kind, stamp if kind in ("mark", "funding") else None)
            fingerprint = h.digest(row)
            if key in seen:
                if seen[key] != fingerprint:
                    raise ValueError("Conflicting observation")
                continue
            seen[key] = fingerprint
            if kind == "gap":
                raise ValueError(row["reason"])
            for wallet in (a, b):
                for pos in wallet.positions.values():
                    if stamp - pos["marked"] > MARK_AGE:
                        raise ValueError("Missing intervening marks")
                    if stamp > pos["due"] + EXIT_WAIT:
                        raise ValueError("Missing timer exit")
            reasons = [None, None]
            if kind == "entry":
                sid = row["strategy"]
                if row["revision"] != base["revision"] or (
                    sid not in base["members"] and not row.get("enrolledIdentity")
                ):
                    raise ValueError("Unknown member or policy change")
                venue = base.get("venue", "bingx")
                reasons = [enter(a, row, policy, False, venue), enter(b, row, policy, sid in held, venue)]
                for w, reason in zip((a, b), reasons):
                    if reason:
                        w.rejected[reason] += 1
                if reasons[0] != reasons[1] and first is None:
                    first = dict(
                        at=stamp, strategy=sid, receipt=receipt, original=reasons[0], shadow=reasons[1]
                    )
                vetoes += reasons[1] == "health"
                extra += int(reasons[0] is not None and not reasons[1])
                matched += 1
            elif kind == "mandate":
                amount = number(row["usdt"])
                for w in (a, b):
                    w.index.flow(w.equity(), amount)
                    w.budget += amount
                    w.cash += amount
                    if w.budget <= 0 or w.cash < w.margin():
                        raise ValueError("Unfunded mandate")
            elif kind in ("mark", "funding", "close"):
                left, right = (advance(w, row, policy) for w in (a, b))
                if kind == "close":
                    exits += int(bool(left or right))
                    if left and not right:
                        avoided += max(-left["net"], ZERO)
                        missed += max(left["net"], ZERO)
                    elif right and not left:
                        additional += right["net"]
                    elif right:
                        sizing += right["net"] - left["net"]
                    if right:
                        sid = right["strategy"]
                        samples[sid].append(right)
                        if len(samples[sid]) >= h.DEFAULT["minTrades"]:
                            bad = h.statistical_reasons(h.measures(samples[sid]), h.DEFAULT)
                            strikes[sid] = strikes[sid] + 1 if bad else 0
                            if strikes[sid] >= h.DEFAULT["persistence"]:
                                held.add(sid)
            else:
                raise ValueError("Unknown evidence")
            for w in (a, b):
                check(w, stamp)
                w.index.mark(w.equity())
            previous = last
            last = stamp
            try:
                snapshot()
            except Exception:
                last = previous
                raise
            curve.append(
                dict(
                    at=last,
                    receipt=receipt,
                    kind=kind,
                    a=a.equity(),
                    b=b.equity(),
                    source=row.get("sourceType"),
                    reasonA=reasons[0],
                    reasonB=reasons[1],
                    event=fingerprint,
                )
            )
        stamp = at
        for w in (a, b):
            check(w, at)
        last = at
        if matched:
            snapshot()
        else:
            report["issue"] = "Waiting for opportunities"
    except (ExecutionError, KeyError, ValueError, ArithmeticError, TypeError, IndexError) as exc:
        reason = (
            str(exc) if isinstance(exc, (ExecutionError, ValueError)) else "Incomplete execution evidence"
        )
        report.update(issue=reason, uncertain=dict(at=stamp, receipt=receipt, reason=reason))
    report.update(curve=list(curve), signals=sum(k[1] == "entry" for k in seen))
    return report
