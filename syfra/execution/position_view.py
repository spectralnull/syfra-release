"""Read-only views of the executor's entry orders, their child reductions and reconciled fills."""

import json
from bisect import bisect_left
from collections import defaultdict
from decimal import Decimal as D
from itertools import groupby

from .order_view import unresolved_order_origins
from .store import has_external_close_fills


def order_origin(receipt):
    if not receipt:
        return "unknown"
    return "manual" if receipt.startswith(("manual:", "test:")) else "monitor"


def recent_fills(db, account):
    """Resolve the parent entry even when its order falls outside the latest Orders page."""
    result = []
    uncertain, verified = unresolved_order_origins(db, account)
    for row in db.execute("""
        WITH recent AS (
            SELECT * FROM fills WHERE account=? ORDER BY time DESC,id DESC LIMIT 100
        )
        SELECT f.symbol,f.order_id,f.payload,o.side,CASE WHEN o.receipt LIKE 'manual:%' THEN o.receipt ELSE e.receipt END AS receipt,
               count(o.client_id) AS matches
        FROM recent f LEFT JOIN orders o ON o.account=f.account AND o.symbol=f.symbol AND o.venue_id=f.order_id
        LEFT JOIN orders e ON e.account=o.account AND e.symbol=o.symbol AND e.purpose='entry'
                           AND e.client_id=coalesce(o.parent,o.client_id)
        GROUP BY f.symbol,f.id ORDER BY f.time DESC,f.id DESC
    """, (account,)):
        fill = json.loads(row["payload"])
        known = row["symbol"] not in uncertain or (row["symbol"], row["order_id"]) in verified
        origin = "external" if row["matches"] == 0 and known else "unknown"
        if row["matches"] == 1 and row["side"] == fill.get("side"):
            origin = order_origin(row["receipt"])
        result.append({**fill, "origin": origin})
    return result


def linked_positions(db, account, observed, *, history_since=None):
    # Local order IDs and verified external close fills share the same parent as attributed().
    # Never reconstruct a lifetime from a truncated / latest-N list of account fills.
    # The exchange's cumulative order quantities are used only to choose which
    # histories to read. Status, quantities and transitions below come from fills.
    history = history_since is not None
    outstanding = defaultdict(D)
    entry_symbols = {}
    unfinished = set()
    for entry, symbol, purpose, filled, status in db.execute(
        """SELECT coalesce(parent,client_id),symbol,purpose,filled,status FROM orders WHERE account=?
           AND (purpose='entry' OR parent IS NOT NULL)""",
        (account,),
    ):
        qty = D(filled)
        outstanding[entry] += qty if purpose == "entry" else -qty
        entry_symbols[entry] = symbol
        if status not in ("filled", "cancelled", "rejected"):
            unfinished.add(entry)
    external_links = ""
    if has_external_close_fills(db):
        external = """FROM external_close_fills x JOIN fills f
                        ON f.account=x.account AND f.symbol=x.symbol AND f.id=x.fill_id
                      WHERE x.account=?1"""
        for entry, qty in db.execute("SELECT x.entry_id,json_extract(f.payload,'$.qty') " + external, (account,)):
            outstanding[entry] -= D(str(qty))
        # Match these reductions by individual fill ID. Other fills at the venue
        # may share an order ID without having been verified against this entry.
        external_links = """
            UNION ALL SELECT f.symbol,f.order_id,NULL,x.entry_id,f.id,
                json_extract(f.payload,'$.side'),'exit',NULL,NULL """ + external
    mandatory = list(unfinished | {entry for entry, qty in outstanding.items() if qty})
    # Fetch complete fills of the latest 100 closed lifetimes plus ALL candidates
    # requiring reconciliation. An old open position can span many pages of fills.
    rows = db.execute(
        f"""
        WITH links AS MATERIALIZED (
            SELECT symbol,venue_id,client_id,coalesce(parent,client_id) AS entry,NULL AS fill_id,
                   side,purpose,filled,status
            FROM orders WHERE account=?1 AND venue_id IS NOT NULL
            GROUP BY symbol,venue_id HAVING count(*)=1
            {external_links}
        ), recent AS (
            SELECT l.entry FROM fills f JOIN links l ON l.symbol=f.symbol AND l.venue_id=f.order_id
              AND (l.fill_id IS NULL OR l.fill_id=f.id)
            WHERE f.account=?1 AND l.entry NOT IN (SELECT value FROM json_each(?2))
            GROUP BY l.entry HAVING (?4 IS NULL OR max(f.time)>=?4) ORDER BY max(f.time) DESC,l.entry DESC LIMIT ?3
        ), selected AS (
            SELECT entry FROM recent UNION ALL SELECT value FROM json_each(?2)
        )
        SELECT e.client_id AS entry,e.side AS entry_side,e.campaign,e.strategy,e.receipt,e.due,
               l.client_id,l.venue_id,l.side,l.purpose,l.symbol,l.filled,l.status,f.time,f.id,f.payload
        FROM fills f JOIN links l ON l.symbol=f.symbol AND l.venue_id=f.order_id
          AND (l.fill_id IS NULL OR l.fill_id=f.id)
        JOIN orders e ON e.client_id=l.entry AND e.symbol=l.symbol AND e.account=?1 AND e.purpose='entry' AND e.parent IS NULL
        WHERE f.account=?1 AND l.entry IN (SELECT entry FROM selected)
        ORDER BY e.client_id,f.time,CASE l.purpose WHEN 'entry' THEN 0 ELSE 1 END,f.id
    """,
        (account, json.dumps(mandatory), -1 if history else 100, history_since),
    )
    open_by_symbol = defaultdict(list)
    closed = []
    closing_clients = {}
    disputed = set()
    missing_fills = {entry for entry, qty in outstanding.items() if qty}
    for entry, group in groupby(rows, key=lambda r: r["entry"]):
        missing_fills.discard(entry)
        fills = list(group)
        record = position_lifetime(fills, history=history)
        if record is None:
            disputed.add(fills[0]["symbol"])
            continue
        is_closed = record["closedAt"] is not None
        remaining = D(0) if is_closed else record["quantity"]
        if outstanding[entry] != remaining or (is_closed and entry in unfinished):
            disputed.add(record["symbol"])
        elif is_closed:
            closed.append(record)
            if fills[-1]["client_id"]:
                closing_clients[fills[-1]["client_id"]] = record
        else:
            open_by_symbol[record["symbol"]].append(record)

    aggregates = defaultdict(list)
    disputed.update(entry_symbols[entry] for entry in missing_fills)
    for p in observed:
        aggregates[p["symbol"]].append(dict(p))
    records = []
    # The venue snapshot is authoritative for current net exposure. It may include
    # positions placed outside syfra. Only make a strategy attribution when the
    # signed venue balance agrees with all known logical positions on that side.
    for symbol, logical in open_by_symbol.items():
        snapshots = aggregates[symbol]
        if (
            len(snapshots) != 1
            or any(r["side"] != snapshots[0]["side"] for r in logical)
            or sum(r["quantity"] for r in logical) != D(str(snapshots[0]["quantity"]))
            or symbol in disputed
        ):
            disputed.add(symbol)
            continue
        p = snapshots[0]
        if {r["origin"] for r in logical} == {"manual", "monitor"}:
            p["origin"] = "shared"
        for r in logical:
            r["markPrice"] = p.get("markPrice")
            r["leverage"] = p.get("leverage")
            if p.get("markPrice") is not None:
                r["notional"] = r["quantity"] * D(str(p["markPrice"]))
            if len(logical) == 1:
                r["unrealizedPnl"] = p.get("unrealizedPnl")
                r["margin"] = p.get("initialMargin")
                # Preserve the legacy portfolio projection, only for a unique match.
                p.update(
                    strategyId=r["strategyId"], avgEntryPrice=str(r["entryPrice"]), exitDueMs=r["exitDueMs"],
                    origin=r["origin"],
                )
                if r["origin"] == "manual":
                    r["manualEntryId"] = p["manualEntryId"] = r["entryId"]
        records.extend(logical)

    # Bound the public view like the rest of the portfolio, after calculating
    # lifetimes. Long-lived and partially filled open positions remain visible.
    closed.sort(key=lambda r: (r["closedAt"], r["entryId"]), reverse=True)
    records.extend(closed if history else closed[:100])
    if closing_clients and db.execute("SELECT 1 FROM sqlite_master WHERE name='user_market_closes'").fetchone():
        # Only the final fill of this exact lot can attribute absorption to the gesture.
        for client, ticket, entry in db.execute("""SELECT t.client_id,u.ticket,u.entry
            FROM user_market_closes u JOIN manual_tickets t ON t.id=u.ticket AND t.account=u.account
            WHERE u.account=? AND t.client_id IN (SELECT value FROM json_each(?))""",
            (account, json.dumps(list(closing_clients)))):
            record = closing_clients[client]
            if record["entryId"] == entry:
                record.update(closeRequestId=ticket, intervention="NET_DRAG")
    pending_symbols = {entry_symbols[entry] for entry in unfinished}
    for symbol, snapshots in aggregates.items():
        for p in snapshots:
            if "origin" not in p:
                p["origin"] = "unknown" if symbol in disputed or symbol in open_by_symbol or symbol in pending_symbols else "external"
    if records:
        apply_booked_funding(db, account, records)
        apply_planned_levels(db, records)
    events = []
    for r in records:
        events.extend(r.pop("events"))
        for key, value in r.items():
            if isinstance(value, D):
                r[key] = str(value)
    events.sort(key=lambda e: (e["time"], e["entryId"], e["sequence"]))
    return (
        [p for group in aggregates.values() for p in group],
        {"records": records, "events": events if history else events[-240:], "divergent": bool(disputed)},
    )


def apply_planned_levels(db, records):
    # The projection can run before the live worker migrates an older ledger.
    lots = {r["entryId"]: r for r in records if r["origin"] == "monitor"}
    if not lots or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sweep_brackets'").fetchone():
        return
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='roi_targets'").fetchone():
        for entry, goal, state, status in db.execute("""
            SELECT t.entry,t.goal,t.state,o.status FROM roi_targets t LEFT JOIN orders o ON o.client_id=t.child
            WHERE t.entry IN (SELECT value FROM json_each(?)) AND t.goal IS NOT NULL
        """, (json.dumps(list(lots)),)):
            from .roi_protection import api
            r = lots[entry]
            data = json.loads(goal)
            if r.get("markPrice") and r["closedAt"] is None:
                data = api().telemetry(data, r["markPrice"])
            reason = None
            if r["closedAt"] is not None:
                final = db.execute("""SELECT client_id, purpose FROM orders WHERE parent=? AND filled!='0'
                                AND purpose='exit' ORDER BY created DESC LIMIT 1""", (entry,)).fetchone()
                if r.get("closeOrigin") == "external":
                    reason = "external"
                elif final and db.execute("SELECT 1 FROM manual_tickets WHERE client_id=?", (final[0],)).fetchone():
                    reason = "manual"
                elif final and db.execute("SELECT 1 FROM roi_targets WHERE child=?", (final[0],)).fetchone():
                    reason = "take_profit"
                elif final and r["exitDueMs"] and r["closedAt"] >= r["exitDueMs"]:
                    reason = "time_exit"
            r.update(plannedTarget=data["targetPrice"], roi=dict(data,state=state,orderState=status,reason=reason))
    # Entry IDs are ledger-wide primary keys. The records above have already been
    # scoped to this account and reconciled with their own fills and venue exposure.
    for entry, stop, target in db.execute(
        "SELECT entry,stop,target FROM sweep_brackets WHERE entry IN (SELECT value FROM json_each(?))",
        (json.dumps(list(lots)),),
    ):
        lots[entry].update(plannedStop=stop, plannedTarget=target)


def apply_booked_funding(db, account, records):
    """A contract settlement has no strategy/position ID. Never apportion it by guesswork."""
    cursors = dict(db.execute("SELECT symbol,until_ms FROM history_cursor WHERE account=?", (account,)))
    settlements = defaultdict(list)
    for symbol, stamp in db.execute(
        "SELECT symbol,time FROM funding WHERE account=? AND time>=? ORDER BY time",
        (account, min(r["openedAt"] for r in records)),
    ):
        settlements[symbol].append(stamp)
    for r in records:
        end = r["closedAt"]
        if end is None or cursors.get(r["symbol"], -1) < end:
            continue
        times = settlements[r["symbol"]]
        index = bisect_left(times, r["openedAt"])
        if index == len(times) or times[index] > end:
            r["funding"] = D(0)
            if r["fees"] is not None and r["realizedPnl"] is not None:
                r["netPnl"] = r["realizedPnl"] - r["fees"]


def position_lifetime(rows, *, history=False):
    entry = rows[0]
    bought = entry["entry_side"] == "buy"
    incoming = outgoing = in_value = out_value = pnl = fees = D(0)
    known_fees = known_pnl = True
    events = []
    filled_by_order = defaultdict(D)
    order_states = {}
    for r in rows:
        f = json.loads(r["payload"])
        opening = r["purpose"] == "entry"
        # The executor uses one entry and reduce-only exits referencing it.
        # A direction reversal is a different entry, never a negative remainder.
        if (
            (r["side"] == "buy") != (bought if opening else not bought)
            or f["side"] != r["side"]
            or (events and incoming == outgoing)
        ):
            return None
        qty, price = D(str(f["qty"])), D(str(f["price"]))
        if qty <= 0 or price <= 0:
            return None
        if opening:
            incoming += qty
            in_value += price * qty
        else:
            outgoing += qty
            out_value += price * qty
            if f.get("pnl") is None:
                known_pnl = False
            else:
                pnl += D(str(f["pnl"]))
        if f.get("feeAsset") != "USDT" or f.get("fee") is None:
            known_fees = False
        else:
            fees += D(str(f["fee"]))
        if outgoing > incoming:
            return None
        if r["client_id"] is not None:
            filled_by_order[r["client_id"]] += qty
            order_states[r["client_id"]] = (D(r["filled"]), r["status"])
        kind = "open" if not events else "close" if outgoing == incoming else "adjust"
        events.append(
            {
                "entryId": entry["entry"],
                "fillId": r["id"],
                "symbol": r["symbol"],
                "time": r["time"],
                "kind": kind,
                "sequence": len(events),
            }
        )
    if not incoming or any(applied != order_states[key][0] for key, applied in filled_by_order.items()):
        return None
    closed = outgoing == incoming
    if closed and any(status not in ("filled", "cancelled") for _, status in order_states.values()):
        return None
    return {
        "entryId": entry["entry"],
        "origin": order_origin(entry["receipt"]),
        "symbol": entry["symbol"],
        "side": "long" if bought else "short",
        "campaignId": entry["campaign"],
        "strategyId": entry["strategy"],
        "receiptId": entry["receipt"],
        "openedAt": events[0]["time"],
        "closedAt": events[-1]["time"] if closed else None,
        **({"closeOrigin": "external"} if closed and rows[-1]["client_id"] is None else {}),
        "entryPrice": in_value / incoming,
        "exitPrice": out_value / outgoing if outgoing else None,
        "quantity": incoming if closed else incoming - outgoing,
        **({"entryQuantity": incoming} if history and outgoing and not closed else {}),
        "fees": fees if known_fees else None,
        "realizedPnl": pnl if outgoing and known_pnl else None,
        "exitDueMs": entry["due"] or None,
        "orderIds": list(dict.fromkeys(r["venue_id"] for r in rows))[-32:],
        "fillIds": [r["id"] for r in rows[-32:]],
        "events": events,
    }
