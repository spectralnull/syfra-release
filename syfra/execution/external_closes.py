"""Attribute exchange closes to BingX lots and native Bybit sweep brackets."""

from collections import defaultdict
from decimal import Decimal

from .store import ExecutionError, fills_through, money, transaction


def require_sweep_ownership(db, account, symbol, entry, through):
    return require_lot_ownership(db, account, symbol, entry, through, label="Sweep")


def require_lot_ownership(db, account, symbol, entry, through, *, label="Position"):
    """Reject a replaced position even when its direction, size and average match the old lot."""
    if not isinstance(through, int) or fills_through(db, account, symbol) < through:
        raise ExecutionError(f"{label} protection awaits complete fill history for the position snapshot.", 409)
    first = db.execute(
        """SELECT min(f.time) FROM fills f JOIN orders o
           ON o.account=f.account AND o.symbol=f.symbol AND o.venue_id=f.order_id
           WHERE o.account=? AND o.symbol=? AND coalesce(o.parent,o.client_id)=? AND o.purpose='entry'""",
        (account, symbol, entry),
    ).fetchone()[0]
    if first is None:
        raise ExecutionError(f"Missing original {label.lower()} fill.", 409)
    other = db.execute(
        """SELECT 1 FROM fills f
           WHERE f.account=? AND f.symbol=? AND f.time>=? AND (
             f.time>? OR (NOT EXISTS (
               SELECT 1 FROM orders o WHERE o.account=f.account AND o.symbol=f.symbol AND o.venue_id=f.order_id
               AND (o.client_id=? OR o.parent=?))
             AND NOT EXISTS (
               SELECT 1 FROM external_close_fills x WHERE x.account=f.account AND x.symbol=f.symbol
               AND x.fill_id=f.id AND x.entry_id=?)))
           LIMIT 1""", (account, symbol, first, through, entry, entry, entry),
    ).fetchone()
    if other:
        raise ExecutionError(f"Cannot attribute the current position to this {label.lower()}. Conflicting fills.", 409)


def _closing_fills(db, account, symbol, entry, snapshot_start, history_through, residual):
    if fills_through(db, account, symbol) < history_through:
        return []
    local = db.execute(
        """SELECT client_id,side,filled,purpose FROM orders WHERE account=? AND symbol=?
           AND (client_id=? OR parent=?)""", (account, symbol, entry, entry),
    ).fetchall()
    expected = {r["client_id"]: money(r["filled"]) for r in local}
    root_side = next((r["side"] for r in local if r["client_id"] == entry and r["purpose"] == "entry"), None)
    if root_side not in ("buy", "sell"):
        return []
    close_side = "sell" if root_side == "buy" else "buy"
    first = db.execute(
        """SELECT min(f.time) FROM orders o JOIN fills f
           ON f.account=o.account AND f.symbol=o.symbol AND f.order_id=o.venue_id
           WHERE o.account=? AND o.symbol=? AND o.purpose='entry' AND coalesce(o.parent,o.client_id)=?""",
        (account, symbol, entry),
    ).fetchone()[0]
    if first is None:
        return []
    trades = db.execute(
        """SELECT f.id,f.time,json_extract(f.payload,'$.side') AS side,json_extract(f.payload,'$.qty') AS qty,
                  o.client_id,o.purpose,o.side AS local_side,x.entry_id AS linked_entry
           FROM fills f LEFT JOIN orders o ON o.account=f.account AND o.symbol=f.symbol AND o.venue_id=f.order_id
           LEFT JOIN external_close_fills x ON x.account=f.account AND x.symbol=f.symbol AND x.fill_id=f.id
           WHERE f.account=? AND f.symbol=? AND f.time>=? ORDER BY f.time,f.id""", (account, symbol, first),
    )
    # Reconstruct the whole interval from the first entry fill. Refuse competing
    # lifetimes, ambiguous native IDs, reversals or incomplete local fill receipts.
    seen = set()
    external = []
    remaining = Decimal(0)
    last_local = None
    for fill in trades:
        if fill["time"] > snapshot_start or fill["id"] in seen or fill["linked_entry"] not in (None, entry):
            return []
        seen.add(fill["id"])
        quantity = money(fill["qty"], positive=True)
        client = fill["client_id"]
        if client is not None:
            opening = fill["purpose"] == "entry"
            if (fill["linked_entry"] is not None or client not in expected or external or fill["side"] != fill["local_side"]
                    or fill["side"] != (root_side if opening else close_side)):
                return []
            expected[client] -= quantity
            remaining += quantity if opening else -quantity
            last_local = fill["time"]
            if remaining <= 0:
                return []
        else:
            if last_local is None or fill["time"] <= last_local or fill["side"] != close_side or quantity > remaining:
                return []
            remaining -= quantity
            if fill["linked_entry"] is None:
                external.append(fill["id"])
    return external if remaining == residual and not any(expected.values()) else []


def settle_external_closes(db, account, snap, snapshot_start, history_through):
    from .engine import active_orders, attributed

    if (snapshot_start > history_through or account["venue"] not in ("bingx", "bybit") or snap.get("oneWay") is not True
            or not account["uid"] or snap.get("accountId") != account["uid"]):
        return
    ident = account["id"]
    positions = attributed(db, ident)
    if not positions:
        return
    # An external close or a native stop can leave the sibling target resting until
    # our reconciliation. Its presence cannot disprove flat exposure on that lot.
    known_targets, known_stops = set(), set()
    sweep_lots = {}
    if account["venue"] == "bingx":
        from .bingx_sweep import native_stop
        bound = list(db.execute("""SELECT o.symbol,o.side,b.stop,s.stop_id,t.client_id,x.venue_id
                                   FROM bingx_sweep_protection s JOIN orders o ON o.client_id=s.entry
                                   JOIN sweep_brackets b ON b.entry=s.entry
                                   LEFT JOIN bingx_sweep_targets t ON t.entry=s.entry
                                   LEFT JOIN orders x ON x.client_id=t.client_id
                                   WHERE s.retired IS NULL AND o.account=?""", (ident,)))
        known_targets = {r["client_id"] for r in bound if r["client_id"]}
        known_stops = {(r["symbol"], r[k]) for r in bound for k in ("stop_id", "venue_id") if r[k]}
        sweep_lots = {r["symbol"]: r for r in bound}
    # A partial external reduction is attributable only if the entire signed
    # remainder reconciles. Leave protected lots to their own lifecycle.
    from .engine import confirmed_positions
    native = confirmed_positions(snap)
    # An outstanding reduce-only target does not by itself make the lot ambiguous.
    # Preserve all competing-order and fill-history checks for both venues.
    from .roi_protection import managed
    owned = managed(db, ident)
    roi_lots = {p["symbol"]: key for key, p in positions.items() if db.execute(
        "SELECT 1 FROM roi_targets WHERE entry=? AND uid=?", (key, account["uid"])
    ).fetchone()}
    for client, order in owned.items():
        if roi_lots.get(order["symbol"]) == order["parent"]:
            known_targets.add(client)
            known_stops.add((order["symbol"], order["venue_id"]))
    occupied = set(native) - roi_lots.keys() if account["venue"] != "bingx" else set(native) & sweep_lots.keys()
    for order in snap["openOrders"]:
        symbol = order["symbol"]
        if order.get("clientId") in known_targets or (symbol, str(order.get("orderId"))) in known_stops:
            continue
        if symbol in sweep_lots and native_stop(order, sweep_lots[symbol], money(sweep_lots[symbol]["stop"])):
            continue  # Remains on the exchange. A reducing leg cannot create position exposure.
        occupied.add(symbol)
    if not any(p["symbol"] not in occupied for p in positions.values()):
        return
    # Serialize evidence selection with ledger writes. A retry starts from the
    # persisted links and can never account for the same venue trade twice.
    with transaction(db):
        occupied.update(r["symbol"] for r in active_orders(db, ident) if r["client_id"] not in known_targets)
        by_symbol = defaultdict(list)
        positions = attributed(db, ident)
        for entry, pos in positions.items():
            if pos["symbol"] not in occupied:
                by_symbol[pos["symbol"]].append(entry)
        for symbol, entries in by_symbol.items():
            if len(entries) != 1:
                continue
            entry = entries[0]
            if account["venue"] == "bybit" and roi_lots.get(symbol) != entry and not db.execute(
                "SELECT 1 FROM sweep_brackets WHERE entry=?", (entry,)
            ).fetchone():
                continue
            residual = native.get(symbol, Decimal(0))
            if residual:
                net = positions[entry]["net"]
                if (net > 0) != (residual > 0) or abs(residual) >= abs(net):
                    continue
            fills = _closing_fills(db, ident, symbol, entry, snapshot_start, history_through, abs(residual))
            db.executemany(
                "INSERT INTO external_close_fills(account,symbol,fill_id,entry_id) VALUES(?,?,?,?)",
                ((ident, symbol, fill, entry) for fill in fills),
            )
