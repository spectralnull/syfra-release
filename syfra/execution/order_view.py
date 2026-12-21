"""Build the Orders view from venue trade IDs as well as syfra order requests."""

import json
from decimal import Decimal
from itertools import groupby
from operator import itemgetter

from .store import ExecutionError, has_external_close_fills, money


def unresolved_order_origins(db, account):
    symbols = {row[0] for row in db.execute(
        "SELECT DISTINCT symbol FROM orders WHERE account=? AND status IN ('unknown','dispatching')",
        (account,),
    )}
    # A new dispatch cannot change the origin of a previously verified exchange close.
    verified = set()
    if symbols and has_external_close_fills(db):
        verified = {tuple(row) for row in db.execute(
            """SELECT DISTINCT f.symbol,f.order_id FROM external_close_fills x JOIN fills f
               ON f.account=x.account AND f.symbol=x.symbol AND f.id=x.fill_id
               WHERE x.account=? AND x.symbol IN (SELECT value FROM json_each(?))""",
            (account, json.dumps(sorted(symbols))),
        )}
    return symbols, verified


def order_executions(db, account, orders):
    """Attach exact local fill totals and return the latest unmatched venue orders."""
    local = {order["clientId"]: order for order in orders if order["orderId"]}
    uncertain, verified = unresolved_order_origins(db, account)
    # Limit orders, not trades. One partially filled order can span multiple pages.
    trades = db.execute("""
        WITH external AS (
            SELECT f.symbol,f.order_id FROM fills f WHERE f.account=?1
            AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.account=f.account
                            AND o.symbol=f.symbol AND o.venue_id=f.order_id)
            GROUP BY f.symbol,f.order_id ORDER BY max(f.time) DESC,f.symbol,f.order_id LIMIT 100
        ), selected(symbol,order_id,client_id) AS (
            SELECT symbol,order_id,NULL FROM external
            UNION ALL
            SELECT o.symbol,o.venue_id,o.client_id FROM orders o
            WHERE o.account=?1 AND o.client_id IN (SELECT value FROM json_each(?2))
              AND NOT EXISTS (SELECT 1 FROM orders d WHERE d.account=o.account AND d.symbol=o.symbol
                              AND d.venue_id=o.venue_id AND d.client_id<>o.client_id)
        )
        SELECT f.symbol,f.order_id,s.client_id,f.time,
               json_extract(f.payload,'$.side'),json_extract(f.payload,'$.qty'),json_extract(f.payload,'$.price')
        FROM selected s JOIN fills f ON f.account=?1 AND f.symbol=s.symbol AND f.order_id=s.order_id
        ORDER BY f.symbol,f.order_id,f.time,f.id
        """, (account, json.dumps(list(local))))
    external = []
    for (symbol, order_id, client), group in groupby(trades, key=itemgetter(0, 1, 2)):
        quantity, turnover = Decimal(0), Decimal(0)
        sides = set()
        for count, (_, _, _, last_time, side, qty, price) in enumerate(group, 1):
            try:
                size, price = money(qty, positive=True), money(price, positive=True)
            except ExecutionError:
                sides.add(None)
                continue
            sides.add(side)
            quantity += size
            turnover += size * price
        # Conflicting sides cannot identify a single venue order. Individual
        # trades remain available in Fills for inspection.
        if sides not in ({"buy"}, {"sell"}):
            continue
        side = sides.pop()
        if client is not None:
            if side == local[client]["side"]:
                local[client]["confirmedFillQty"] = str(quantity)
        else:
            external.append({
                "symbol": symbol, "orderId": order_id, "side": side,
                "filledQty": str(quantity), "avgFillPrice": str(turnover / quantity),
                "time": last_time, "fillCount": count,
                "origin": "unknown" if symbol in uncertain and (symbol, order_id) not in verified else "external",
            })
    return sorted(external, key=lambda order: (-order["time"], order["symbol"], order["orderId"]))
