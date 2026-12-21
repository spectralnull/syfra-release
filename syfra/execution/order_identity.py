"""Resolve a ledger order against the same order at its execution venue."""

from .store import ExecutionError, money


def matches_order(db, order, info, venue_id):
    # Account snapshots can omit the client tag. Only an already recorded
    # native ID plus the original contract, side and size can replace it.
    client = info.get("clientId")
    if not client and venue_id and db.execute(
        "SELECT 1 FROM orders WHERE account=? AND symbol=? AND venue_id=? AND client_id<>? LIMIT 1",
        (order["account"], order["symbol"], venue_id, order["client_id"]),
    ).fetchone():
        return False
    return (bool(info.get("orderId"))
            and (client == order["client_id"] or (not client and bool(venue_id)))
            and (not venue_id or str(info["orderId"]) == venue_id)
            and info["symbol"] == order["symbol"] and info["side"] == order["side"]
            and money(info["quantity"]) == money(order["qty"]))


def _checked(db, order, info, venue_id):
    if info is not None and not matches_order(db, order, info, venue_id):
        raise ExecutionError("Venue order identity or quantity mismatch.")
    return info


def read_order(db, venue, order, *, open_orders=None):
    symbol, client, venue_id = order["symbol"], order["client_id"], order["venue_id"]
    by_id = getattr(venue, "order_by_id", None)
    if by_id and venue_id:
        info = by_id(symbol, venue_id)
        if info is not None:
            return _checked(db, order, info, venue_id)
    info = venue.order(symbol, client)
    if info is not None:
        _checked(db, order, info, venue_id)
        if by_id and not venue_id:
            _remember_id(db, order, str(info["orderId"]))
        return info
    if venue_id or not by_id:
        return None

    # The POST acknowledgement may have been lost. BingX can list an order
    # under our client ID even when the individual query by client ID misses.
    if open_orders is None:
        open_orders = venue.open_orders(symbol)
    matches = [item for item in open_orders if item["clientId"] == client]
    if not matches:
        return None
    if len(matches) != 1 or matches[0]["status"] not in ("open", "partial"):
        raise ExecutionError("Ambiguous venue identity for the pending order.")
    candidate = _checked(db, order, matches[0], None)
    venue_id = str(candidate["orderId"])
    _remember_id(db, order, venue_id)
    return _checked(db, order, by_id(symbol, venue_id), venue_id)


def _remember_id(db, order, venue_id):
    # Keep the verified ID even if the order closes before the next GET.
    # The worker and deadline watcher can independently recover the same ACK.
    saved = db.execute("""UPDATE orders SET venue_id=?1 WHERE client_id=?2
        AND (venue_id IS NULL OR venue_id=?1) AND NOT EXISTS (
            SELECT 1 FROM orders WHERE account=?3 AND symbol=?4 AND venue_id=?1 AND client_id<>?2)""",
                       (venue_id, order["client_id"], order["account"], order["symbol"]))
    if not saved.rowcount:
        raise ExecutionError("Venue order identity conflicts with the ledger.")


def cancel_order(venue, symbol, client_id, venue_id):
    by_id = getattr(venue, "cancel_by_id", None)
    if by_id and venue_id:
        return by_id(symbol, venue_id)
    return venue.cancel(symbol, client_id)
