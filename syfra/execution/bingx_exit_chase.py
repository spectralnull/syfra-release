"""Follow only the remaining quantity of a Monitor sweep take-profit on BingX."""

from . import engine
from .order_identity import cancel_order, read_order
from .store import ExecutionError, money, transaction
from .tickets import PRICE_AGE_MS
from .venue_http import VenueReadTransientError

REPRICE_MS = 5000


def _follow_price(db, venue, symbol, entry, target, selling, filled, triggered, current):
    book = venue.book(symbol)
    bids, asks = engine.quote(book, venue.clock(), PRICE_AGE_MS, source="BingX execution")
    bid, ask = bids[0][0], asks[0][0]
    if not triggered:
        # A fill, a marketable book or a trade at the target latches the Chase.
        reached = filled > 0 or (bid >= target if selling else ask <= target)
        if not reached:
            last = money(venue.sweep_last_price(symbol), positive=True)
            reached = last >= target if selling else last <= target
        if not reached:
            return None
        db.execute("INSERT INTO bingx_target_chases(entry,last_action) VALUES(?,0)", (entry,))
    if current is not None and (bid >= current if selling else ask <= current):
        return None  # Keep queue priority while the current limit can execute.
    price = max(target, ask) if selling else min(target, bid)
    if price == current:
        return None
    engine.quote(book, venue.clock(), PRICE_AGE_MS, source="BingX execution")
    return price


def follow(db, account, snap, venue, bracket, pos, order, target, at, *, native=None):
    """Called under the account dispatch lock after verifying lot ownership and its native stop."""
    from .bingx_sweep import require_contract, reserve_target

    entry, client, symbol = bracket["entry"], order["client_id"], pos["symbol"]
    selling = pos["net"] > 0
    side = "sell" if selling else "buy"
    if (account["venue"] != "bingx" or account["mode"] not in ("live", "draining") or not account["uid"]
            or snap.get("accountId") != account["uid"] or snap.get("oneWay") is not True
            or order["account"] != account["id"] or order["parent"] != entry or order["purpose"] != "exit"
            or order["symbol"] != symbol or order["side"] != side or order["price"] is None):
        raise ExecutionError("BingX take-profit Chase ownership mismatch.", 409)
    plan = db.execute("SELECT * FROM bingx_target_chases WHERE entry=?", (entry,)).fetchone()
    replacing = plan and plan["replacing"] == client
    if order["status"] == "cancelled" and not replacing:
        return False
    if order["status"] not in ("cancelled", "open", "partial"):
        return False
    if plan and order["status"] != "cancelled" and at < plan["last_action"] + REPRICE_MS:
        return True

    filled = money(order["filled"])
    remaining = money(order["qty"]) - filled
    if remaining <= 0 or remaining != abs(pos["net"]) or not order["venue_id"]:
        return True  # Wait for all fills and the position snapshot to agree.
    if native is None:
        native = read_order(db, venue, order)
    if (not native or native["status"] != order["status"] or money(native["filledQty"]) != filled):
        return True
    current = money(order["price"], positive=True)
    if (native.get("orderType") != "LIMIT" or native.get("timeInForce") != "GTC"
            or native.get("positionSide") != "BOTH" or native.get("reduceOnly") is not True
            or money(native.get("price"), positive=True) != current):
        raise ExecutionError("BingX take-profit limit differs from the reconciled order.", 409)

    if order["status"] == "cancelled":
        require_contract(venue, pos)
    try:
        price = _follow_price(db, venue, symbol, entry, target, selling, filled, bool(plan),
                              None if replacing else current)
    except (engine.QuoteTimingError, VenueReadTransientError):
        # A quiet book need not suspend a healthy account. Keep a working GTC;
        # if its cancellation has settled, restore the fixed target already authorized.
        price = target if order["status"] == "cancelled" else None
    if price is None:
        return True
    if price % money(bracket["tick"], positive=True):
        raise ExecutionError("BingX take-profit quote is off tick.", 409)
    if order["status"] == "cancelled":
        # Native cancellation, local cumulative fills, net quantity and stop were
        # all independently confirmed. Reserve exactly one replacement before POST.
        with transaction(db):
            changed = db.execute("""UPDATE bingx_target_chases SET replacing=NULL,last_action=?
                                    WHERE entry=? AND replacing=?""", (at, entry, client))
            if not changed.rowcount:
                return True
            new_client = reserve_target(db, account, entry, pos, price, remaining, at)
        engine.dispatch(db, venue, new_client, time_in_force="GTC")
        return True

    # Persist intent first. A lost DELETE acknowledgement is recovered using
    # the very same order ID. No replacement can race a fill on this leg.
    db.execute("UPDATE bingx_target_chases SET replacing=?,last_action=? WHERE entry=?", (client, at, entry))
    cancel_order(venue, symbol, client, order["venue_id"])
    return True
