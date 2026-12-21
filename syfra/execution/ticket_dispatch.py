"""Reconcile and dispatch live ticket requests on the single account worker."""

from decimal import Decimal, ROUND_DOWN

from . import engine
from .allocation import bucket_room, margin_account
from .order_identity import cancel_order, matches_order
from .store import ExecutionError, dispatch_lock, money, transaction
from .tickets import PRICE_AGE_MS, TTL_MS, manual_position

D = Decimal


def pending(db, ident):
    pending_ticket = db.execute(
        """SELECT 1 FROM manual_tickets t LEFT JOIN orders o ON o.client_id=t.client_id
           WHERE t.account=?1 AND (t.status IN ('queued','chase_queued') OR o.status NOT IN ('filled','cancelled','rejected'))
           UNION ALL SELECT 1 FROM manual_chase_plans WHERE account=?1 AND active=1 LIMIT 1""",
        (ident,),
    ).fetchone() is not None
    if pending_ticket or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bybit_chase_amends'").fetchone():
        return pending_ticket
    return db.execute("""SELECT 1 FROM bybit_chase_amends a JOIN manual_chase_plans p USING(root)
                      WHERE p.account=? AND a.state<>'idle' LIMIT 1""", (ident,)).fetchone() is not None


def expire(db, account, at):
    with transaction(db):
        # A stopped worker must not cancel a resting order on a review that expired
        # before the first cancellation attempt. Explicit user cancellations persist.
        db.execute("""UPDATE manual_tickets SET status='submitted' WHERE account=?1 AND status='cancel_requested'
            AND id IN (SELECT s.previous FROM manual_chase_steps s JOIN manual_tickets t ON t.id=s.ticket
                WHERE t.account=?1 AND t.status='chase_queued' AND s.cancel_started=0 AND (t.expires<=?2 OR t.uid IS NOT ?3))""",
            (account["id"], at, account["uid"]))
        db.execute("""UPDATE manual_chase_plans AS p SET leaf=s.previous,active=0 FROM manual_chase_steps s
            JOIN manual_tickets t ON t.id=s.ticket WHERE p.account=? AND p.leaf=t.id AND t.status='chase_queued'
            AND s.cancel_started=0 AND (t.expires<=? OR t.uid IS NOT ?)""", (account["id"], at, account["uid"]))
        db.execute(
            """UPDATE manual_tickets SET status='failed',reason='Confirmação expirada ou conta alterada.'
               WHERE account=? AND status IN ('queued','chase_queued') AND (expires<=? OR uid IS NOT ?)""",
            (account["id"], at, account["uid"]),
        )


def settle(db, ident, *, legacy=False):
    table = "signal_tests" if legacy else "manual_tickets"
    db.execute(
        f"""UPDATE {table} AS t SET status=CASE o.status WHEN 'cancelled' THEN 'cancelled'
           WHEN 'rejected' THEN 'failed' ELSE 'submitted' END,
           reason=CASE WHEN o.status='rejected' THEN 'Ordem rejeitada.' END
           FROM orders o WHERE t.account=? AND t.client_id=o.client_id AND o.account=t.account AND
           t.status IN ('submitted','cancel_requested') AND (o.status IN ('cancelled','rejected') OR
           (o.status='filled' AND t.status='cancel_requested') OR
           (o.status IN ('open','partial','filled') AND t.reason IS NOT NULL AND t.status='submitted'))""", (ident,),
    )


def cancel_pending(db, account, venue, snap, at):
    from .position_close import orphaned_limits

    requested = db.execute(
        """SELECT t.id,o.*,(t.status='submitted' AND t.time_in_force='GTC') AS chase_only
           FROM manual_tickets t JOIN orders o ON t.account=o.account AND t.client_id=o.client_id
           WHERE t.account=? AND t.uid=? AND o.receipt='manual:' || t.id AND
           (t.status='cancel_requested' OR (t.status='submitted' AND t.expires<=? AND t.action='open'
             AND t.time_in_force IN ('IOC','FOK') AND t.price IS NOT NULL) OR (t.status='submitted' AND EXISTS (
                SELECT 1 FROM manual_chase_steps s JOIN manual_tickets child ON child.id=s.ticket
                WHERE s.previous=t.id AND child.uid=t.uid AND child.account=t.account AND child.status='chase_queued')))
           AND o.status IN ('open','partial','unknown','dispatching')""", (account["id"], account["uid"], at),
    ).fetchall()
    return cancel_confirmed(db, account, venue, snap, [*requested, *orphaned_limits(db, account, snap)])


def cancel_confirmed(db, account, venue, snap, requested, *, legacy=False):
    # A missing native order is reconciled by client ID; cancel only an exact match.
    engine.verify_account(account, snap)
    native_orders = list(snap["openOrders"])
    table = "signal_tests" if legacy else "manual_tickets"
    touched = False
    for row in requested:
        # An explicit Chase and an ended position can both request the same cancellation.
        matches = [n for n in native_orders if n.get("clientId") == row["client_id"] or
                   (row["venue_id"] and n["symbol"] == row["symbol"] and str(n.get("orderId")) == row["venue_id"])]
        if not matches:
            continue
        if len(matches) != 1 or not matches_order(db, row, matches[0], row["venue_id"]):
            raise ExecutionError("Venue order identity or quantity mismatch.")
        native = matches[0]
        if not legacy and account["venue"] == "bingx" and row["status"] in ("open", "partial") and db.execute(
            """SELECT 1 FROM manual_chase_steps s JOIN manual_tickets t ON t.id=s.ticket
               WHERE s.previous=? AND t.status='chase_queued'""", (row["id"],)
        ).fetchone():
            from .manual_chase import verify_bingx_limit
            try:
                verify_bingx_limit(row, native)
            except ExecutionError as exc:
                # An amendment outside Syfra invalidates only this Chase review.
                # Never turn a rejected replacement into a standing cancel request.
                with transaction(db):
                    db.execute("""UPDATE manual_chase_plans SET active=0,leaf=?1
                       WHERE account=?2 AND leaf IN (SELECT s.ticket FROM manual_chase_steps s
                       JOIN manual_tickets t ON s.ticket=t.id WHERE s.previous=?1 AND t.status='chase_queued')""",
                       (row["id"], account["id"]))
                    failed = db.execute("""UPDATE manual_tickets SET status='failed',reason=?
                       WHERE account=? AND status='chase_queued' AND id IN (
                           SELECT ticket FROM manual_chase_steps WHERE previous=?)""",
                       (str(exc), account["id"], row["id"]))
                    if failed.rowcount:
                        db.execute("""UPDATE manual_tickets SET status='submitted'
                            WHERE id=? AND status='cancel_requested'""", (row["id"],))
                continue
        with transaction(db):
            if not legacy:
                chase = db.execute("""UPDATE manual_chase_steps SET cancel_started=1 WHERE previous=? AND ticket IN (
                    SELECT id FROM manual_tickets WHERE status='chase_queued')""", (row["id"],))
                if "chase_only" in row.keys() and row["chase_only"] and not chase.rowcount:
                    if not db.execute("SELECT 1 FROM manual_tickets WHERE id=? AND status='cancel_requested'",
                                      (row["id"],)).fetchone():
                        continue   # Stop won the race before this cancellation started.
            db.execute(f"UPDATE {table} SET status='cancel_requested' WHERE id=?", (row["id"],))
        native_orders.remove(native)
        try:
            cancel_order(venue, row["symbol"], row["client_id"], str(native["orderId"]))
        except (ValueError, OSError) as exc:
            db.execute(f"UPDATE {table} SET reason=? WHERE id=?", (engine.safe_error(exc), row["id"]))
        touched = True
    return touched


def check_expiry(ticket, account, at):
    if (ticket["uid"] != account["uid"] or
            not ticket["created"] <= at < ticket["expires"] <= ticket["created"] + TTL_MS):
        raise ExecutionError("Confirmação expirada ou conta alterada.", 409)


def opening_terms(ticket, inst, snap, book, at, source, room, note_spread):
    margin = ticket["margin_usdt"]
    budget = money(ticket["notional"] if margin is None else margin, positive=True)
    market = ticket["price"] is None
    if market and (source != "bingx" or margin is None or ticket["time_in_force"] != "IOC"):
        raise ExecutionError("Ordem a mercado inválida.")
    price = None if market else money(ticket["price"], positive=True)
    if budget > min(room, money(snap["available"])):
        raise ExecutionError("O valor da ordem excede o saldo manual disponível.")
    bids, asks = engine.quote(book, at, PRICE_AGE_MS, source=engine.QUOTE_SOURCE[source])
    if source == "bingx":
        bid, ask = bids[0][0], asks[0][0]
        note_spread((ask - bid) * 20_000 / (ask + bid))
    if not market and price % money(inst["tick"], positive=True):
        raise ExecutionError(f"O preço limite deve respeitar o tick de {inst['tick']} USDT.")
    best = asks[0][0] if ticket["side"] == "long" else bids[0][0]
    leverage = D(1)
    if margin is not None:
        leverage = money(ticket["leverage"], positive=True)
        observed = engine.configured_leverage(snap, inst["symbol"], ticket["side"])
        if observed != leverage or leverage < 1 or engine.leverage_text(leverage) is None:
            raise ExecutionError("A alavancagem da corretora mudou ou não foi confirmada. Revise a ordem.", 409)
    # A buy limit caps its fill price. For sells include a better executable bid
    # in the estimate. Preserve the sizing of previously confirmed cash-only IOC.
    sizing_price = best if market else (price if margin is not None and ticket["side"] == "long" else max(price, best))
    fee = money(snap["takerFee"])
    if fee > D(".1"):
        raise ExecutionError("Invalid venue fee rate.")
    cost = sizing_price / leverage + sizing_price * 2 * fee
    step = money(inst["step"], positive=True)
    qty = (budget / cost / step).to_integral_value(rounding=ROUND_DOWN) * step
    ceiling = inst.get("maxQty")
    minimum_price = best if market else (price if ticket["time_in_force"] == "GTC" else min(best, price))
    if market:
        # Budget at the worst observed buy level or the highest executable bid.
        # Do not silently shrink an order to the size of an incomplete book.
        ceiling = inst.get("maxMarketQty", ceiling)
        depth = D(0)
        for level, size in (asks if ticket["side"] == "long" else bids):
            if depth >= qty:
                break
            depth += size
            sizing_price = max(best, level)
            cost = sizing_price / leverage + sizing_price * 2 * fee
            qty = (budget / cost / step).to_integral_value(rounding=ROUND_DOWN) * step
            minimum_price = min(best, level)
        if depth < qty:
            raise ExecutionError("Profundidade insuficiente para a entrada a mercado.", 409)
    if not qty or qty < money(inst["minQty"], positive=True) or qty * minimum_price < money(inst["minNotional"]):
        raise ExecutionError("Valor manual inferior ao mínimo do contrato.")
    if ceiling is not None and qty > money(ceiling, positive=True):
        raise ExecutionError("Quantidade superior ao máximo do contrato.")
    return qty, price, qty * cost, qty * sizing_price


def handle(db, account, ticket, venue, clock, require_stream):
    ident, opening = account["id"], ticket["action"] == "open"
    check_expiry(ticket, account, clock())
    if opening:
        require_stream()
        inst = venue.manual_instrument(ticket["symbol"])
        if (not inst["canOpen"] or not inst["canClose"] or not inst["version"]
                or inst["symbol"].replace("-", "") != ticket["symbol"]):
            raise ExecutionError("O contrato está indisponível para negociação.")
        symbol = inst["symbol"]
    else:
        pos = manual_position(db, ident, ticket["parent"])
        symbol = pos["symbol"]
        inst = venue.exit_instrument(symbol, pos["mapping"])
        if not inst["canClose"] or inst["symbol"] != symbol or str(inst["version"]) != pos["mapping"]:
            raise ExecutionError("A identidade do contrato ou a permissão de saída mudou.")
    snap = margin_account(db, ident, venue, [symbol]) if opening else venue.account([symbol])
    engine.verify_account(account, snap, write=True)
    engine.consistent(db, ident, snap, allow_external=account["venue"] == "bingx", entry_symbol=symbol)
    active = engine.active_orders(db, ident)
    if any(o["symbol"] == symbol for o in active):
        raise ExecutionError("O contrato tem uma ordem pendente de conciliação.")
    if opening:
        if symbol in engine.confirmed_positions(snap):
            raise ExecutionError("Já existe uma posição neste contrato.")
        if any(o["status"] in ("unknown", "dispatching", "awaiting-fills") for o in active):
            raise ExecutionError("Previous dispatch pending reconciliation.")
        if account["venue"] == "bingx":
            engine.require_recoverable_history(db, ident, symbol, clock())
        book = venue.book(symbol)
    else:
        if engine.confirmed_positions(snap).get(symbol) != pos["net"]:
            raise ExecutionError("A posição manual diverge da quantidade na corretora.")
        qty = money(ticket["quantity"], positive=True)
        max_qty = inst.get("maxMarketQty", inst.get("maxQty"))
        if (qty > abs(pos["net"]) or qty % money(inst["step"], positive=True)
                or qty < money(inst["minQty"], positive=True)
                or (max_qty is not None and qty > money(max_qty, positive=True))):
            raise ExecutionError("Quantidade de redução incompatível com a posição, passo ou limites do contrato.")
        price, reserved, book = None, D(0), None
    client = engine.client_id("manual-ticket", ident, account["uid"], ticket["id"])
    receipt = "manual:" + ticket["id"]
    event = {"signal_symbol": ticket["symbol"], "campaign_id": "manual", "entry_receipt_id": receipt}
    with dispatch_lock(db, ident):
        with engine.entry_transaction(db, account, event, "ticket:" + ticket["id"], book) as note_spread:
            if not db.execute("SELECT 1 FROM manual_tickets WHERE id=? AND status='queued'", (ticket["id"],)).fetchone():
                return
            at = clock()
            check_expiry(ticket, engine.account_for(db, ident), at)
            if opening:
                require_stream()
                room = bucket_room(db, account, snap, "manual")
                qty, price, reserved, notional = opening_terms(
                    ticket, inst, snap, book, at, account["venue"], room, note_spread
                )
                if ticket["margin_usdt"] is not None:
                    db.execute("UPDATE manual_tickets SET notional=?,fee_rate=? WHERE id=?",
                               (format(notional, "f"), str(snap["takerFee"]), ticket["id"]))
            buying = (ticket["side"] == "long") == opening
            engine.reserve_order(
                db, client=client, account=ident, signal_symbol=ticket["symbol"], symbol=symbol,
                campaign_id="manual", receipt=receipt, strategy="manual",
                # The unique signal-bar key cannot collide with an actual Monitor close.
                bar=-ticket["ticket_sequence"] if opening else pos["bar"], due=0, purpose="entry" if opening else "exit",
                parent=ticket["parent"], side="buy" if buying else "sell", qty=qty, price=price,
                reserved=reserved, mapping=inst["version"], at=at,
            )
            db.execute("UPDATE manual_tickets SET status='submitted',reason=NULL,client_id=?,quantity=? WHERE id=?",
                       (client, str(qty), ticket["id"]))
        try:
            at = clock()
            check_expiry(ticket, account, at)
            if opening:
                require_stream()
                engine.quote(book, at, PRICE_AGE_MS, source=engine.QUOTE_SOURCE[account["venue"]])
        except ExecutionError as exc:
            with transaction(db):
                db.execute("UPDATE orders SET status='rejected' WHERE client_id=?", (client,))
                db.execute("UPDATE manual_tickets SET status='failed',reason=? WHERE id=?", (str(exc), ticket["id"]))
            return
        deadline = {}
        if opening and account["venue"] == "bingx" and (price is None or ticket["time_in_force"] == "FOK"):
            deadline["entry_expires_at"] = min(ticket["expires"], book["time"] + PRICE_AGE_MS + 1,
                                                book["receivedAt"] + PRICE_AGE_MS + 1)
        engine.dispatch(db, venue, client, time_in_force=ticket["time_in_force"], **deadline)


def run_queued(db, account, venue, clock, require_stream=None, *, selected_closes=False):
    row = db.execute(
        """SELECT t.rowid AS ticket_sequence,t.*,c.symbol AS close_symbol,c.ref AS close_ref
           FROM manual_tickets t LEFT JOIN position_close_targets c ON c.ticket=t.id
           WHERE t.account=? AND t.uid=? AND t.status='queued' AND (c.ticket IS NOT NULL)=?
           ORDER BY t.action='close' DESC,t.created,t.rowid LIMIT 1""", (account["id"], account["uid"], selected_closes),
    ).fetchone()
    if row is None:
        return
    try:
        if selected_closes:
            from .position_close import dispatch_selected
            dispatch_selected(db, account, row, {"symbol": row["close_symbol"], "ref": row["close_ref"]}, venue, clock)
        else:
            handle(db, account, row, venue, clock, require_stream)
    except (engine.StreamReconciliationRequired, engine.QuoteTimingError) as exc:
        db.execute("UPDATE manual_tickets SET reason=? WHERE id=? AND status='queued'", (str(exc), row["id"]))
    except (ValueError, ArithmeticError, KeyError, OSError, TypeError) as exc:
        reason = engine.safe_error(exc)
        if not db.execute("UPDATE manual_tickets SET status='failed',reason=? WHERE id=? AND status='queued'",
                          (reason, row["id"])).rowcount:
            db.execute("UPDATE manual_tickets SET reason=? WHERE id=? AND status='submitted'", (reason, row["id"]))
            if any(o["status"] == "unknown" for o in engine.active_orders(db, account["id"])):
                raise
