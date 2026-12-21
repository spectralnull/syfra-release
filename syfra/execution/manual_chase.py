"""One-shot and continuous repricing of explicitly selected manual GTC orders."""

import json
from decimal import Decimal
from uuid import uuid4

from . import engine
from .account_worker import current_feature
from .allocation import bucket_room, exposure, margin_account
from .order_identity import read_order
from .store import (
    ExecutionError,
    check_request,
    dispatch_lock,
    matches_registration,
    money,
    now_ms,
    transaction,
)
from .tickets import PRICE_AGE_MS, TTL_MS, positive_amount

INTERVAL_MS = 5_000


def _installed(db):
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_chase_plans'").fetchone()
    )


def worker_ready(db, at, venue="bingx", *, config=None):
    table = "bybit_chase_worker" if venue == "bybit" else "chase_worker"
    return _installed(db) and current_feature(db, config, table, at, max_age_ms=45_000)


def _source(db, account, ticket_id):
    order = db.execute(
        """
        SELECT o.*,t.uid,t.id AS ticket_id,t.status AS ticket_status,t.leverage,t.margin_usdt,
               t.action AS ticket_action,t.side AS position_side,l.venue_version
        FROM manual_tickets t JOIN orders o ON o.account=t.account AND o.client_id=t.client_id
        LEFT JOIN resting_position_closes l ON l.client_id=o.client_id
        WHERE t.id=? AND t.account=? AND t.uid=? AND t.time_in_force='GTC'
        AND o.receipt='manual:' || t.id AND o.price IS NOT NULL AND (
            (t.action='open' AND t.margin_usdt IS NOT NULL AND o.purpose='entry')
            OR (t.action='close' AND o.purpose='exit' AND l.client_id IS NOT NULL))
        """,
        (ticket_id, account["id"], account["uid"]),
    ).fetchone()
    if not order or not order["venue_id"]:
        raise ExecutionError("Selecione uma ordem manual GTC com ID confirmado.", 409)
    return order


def _registered(db, configs, ident):
    account = engine.account_for(db, ident)
    if (
        not account
        or account["venue"] not in ("bingx", "bybit")
        or not account["uid"]
        or not matches_registration(account, configs.get(ident))
    ):
        raise ExecutionError("O Chase requer a conta selecionada e conectada.", 409)
    return account


def _best(book, side, at, venue="bingx"):
    bids, asks = engine.quote(book, at, PRICE_AGE_MS, source=engine.QUOTE_SOURCE[venue])
    return bids[0][0] if side == "buy" else asks[0][0]


def verify_bingx_limit(order, native):
    if (native.get("orderType") != "LIMIT" or native.get("timeInForce") != "GTC"
            or native.get("price") is None or money(native["price"]) != money(order["price"])
            or native.get("reduceOnly") is not (order["purpose"] == "exit")):
        raise ExecutionError("O preço, a validade GTC ou o tipo da ordem na BingX diverge da revisão.", 409)


def _confirmed_native(db, venue, order):
    native = read_order(db, venue, order)
    if native is None:
        raise ExecutionError("A identidade da ordem na corretora não foi confirmada.", 409)
    return native


def chase_quote(db, configs, query, venue_factory, clock=now_ms):
    if (
        not isinstance(query, dict)
        or set(query) != {"accountId", "ticketId"}
        or not all(isinstance(v, str) and len(v) <= 64 for v in query.values())
    ):
        raise ExecutionError("Parâmetros inválidos para a revisão de Chase.")
    account = _registered(db, configs, query["accountId"])
    if not worker_ready(db, clock(), account["venue"], config=configs[account["id"]]):
        raise ExecutionError("Aguardando o executor com suporte a Chase.", 409)
    if json.loads(account["snapshot"] or "{}").get("positionFillHistoryPending"):
        raise ExecutionError("Aguarde a conciliação antes de iniciar o Chase.", 409)
    order = _source(db, account, query["ticketId"])
    if order["ticket_status"] != "submitted" or order["status"] not in ("open", "partial"):
        raise ExecutionError("A ordem deixou de estar aberta.", 409)
    venue = venue_factory(configs[account["id"]], allow_writes=False)
    snap = margin_account(db, account["id"], venue, [order["symbol"]])
    engine.verify_account(account, snap, write=True)
    if order["purpose"] == "exit":
        from .position_close import chase_target

        chase_target(db, account, order, snap, clock())
    else:
        engine.consistent(db, account["id"], snap, allow_external=account["venue"] == "bingx", entry_symbol=order["symbol"])
    native = _confirmed_native(db, venue, order)
    if account["venue"] == "bingx":
        verify_bingx_limit(order, native)
    if account["venue"] == "bybit":
        from .bybit_chase import assert_native_limit, amend_pending

        if amend_pending(db, order["ticket_id"]):
            raise ExecutionError("O último reajuste ainda aguarda confirmação da Bybit.", 409)
        if assert_native_limit(order, native) != money(order["price"]):
            raise ExecutionError("O preço da ordem na Bybit diverge do registro local.", 409)
    left = money(order["qty"]) - money(native["filledQty"])
    if native["status"] not in ("open", "partial") or left <= 0:
        raise ExecutionError("A ordem não tem saldo pendente.", 409)
    book = venue.book(order["symbol"])
    at = clock()
    price = _best(book, order["side"], at, account["venue"])
    return {
        **query,
        "accountTag": account["uid"][:10],
        "venue": account["venue"],
        "environment": account["env"],
        "symbol": order["symbol"],
        "side": order["side"],
        "clientId": order["client_id"],
        "orderId": order["venue_id"],
        "previousPrice": order["price"],
        "limitPrice": format(price, "f"),
        "remainingQty": format(left, "f"),
        "asOfMs": at,
    }


def _queue_step(db, root, order, step_id, size, price, at):
    # A distinct queued state prevents older workers from dispatching a replacement
    # as an ordinary entry before cancellation and fill reconciliation.
    db.execute(
        """INSERT INTO manual_tickets(id,account,uid,action,symbol,side,price,quantity,created,expires,
        status,margin_usdt,leverage,time_in_force,parent) VALUES(?,?,?,?,?,?,?,?,?,?,'chase_queued',?,?,'GTC',?)""",
        (
            step_id,
            order["account"],
            order["uid"],
            order["ticket_action"],
            order["signal_symbol"],
            order["position_side"],
            str(price),
            str(size),
            at,
            at + TTL_MS,
            order["margin_usdt"],
            order["leverage"],
            order["parent"],
        ),
    )
    db.execute(
        "INSERT INTO manual_chase_steps(ticket,previous,root,max_qty) VALUES(?,?,?,?)",
        (step_id, order["ticket_id"], root, str(size)),
    )
    db.execute("UPDATE manual_chase_plans SET leaf=?,checked=? WHERE root=?", (step_id, at, root))


def chase_command(db, configs, cmd, venue_factory, clock):
    stopping = cmd["action"] == "manual-stop-chase"
    fields = {"action", "requestId", "expectedRevision", "accountId", "ticketId"}
    if not stopping:
        fields.update(("mode", "boundPrice", "limitPrice", "remainingQty", "expectedClientId", "quotedAtMs"))
    if set(cmd) != fields or not all(
        isinstance(cmd[k], str) and len(cmd[k]) <= 64 for k in ("accountId", "ticketId")
    ):
        raise ExecutionError("Campos inválidos para Chase.")
    if not check_request(db, cmd):
        return
    ident = cmd["accountId"]
    if not stopping:
        account = _registered(db, configs, ident)
        if not worker_ready(db, clock(), account["venue"], config=configs[ident]):
            raise ExecutionError("Aguardando o executor com suporte a Chase.", 409)
        if type(cmd["quotedAtMs"]) is not int or not 0 <= clock() - cmd["quotedAtMs"] < TTL_MS:
            raise ExecutionError("A revisão de Chase venceu.", 409)
        price, bound, maximum = (positive_amount(cmd[k]) for k in ("limitPrice", "boundPrice", "remainingQty"))
        source = _source(db, account, cmd["ticketId"])
        venue = venue_factory(configs[ident], allow_writes=False)
        instrument = (
            venue.exit_instrument(source["symbol"], source["mapping"])
            if source["purpose"] == "exit"
            else venue.manual_instrument(source["signal_symbol"])
        )
        tick = money(instrument["tick"], positive=True)
        if (
            instrument["symbol"] != source["symbol"]
            or instrument["version"] != source["mapping"]
            or not instrument["canClose"]
            or (source["purpose"] == "entry" and not instrument["canOpen"])
        ):
            raise ExecutionError("A listagem ou a permissão do contrato mudou.", 409)
        if price % tick or bound % tick:
            raise ExecutionError(f"O preço e o limite de Chase devem respeitar o tick de {tick} USDT.", 409)
    with dispatch_lock(db, ident), transaction(db):
        digest = check_request(db, cmd)
        if not digest:
            return
        at = clock()
        account = _registered(db, configs, ident)
        if not _installed(db):
            raise ExecutionError("Aguardando o executor com suporte a Chase.", 409)
        plan = db.execute(
            "SELECT * FROM manual_chase_plans WHERE account=? AND uid=? AND leaf=?",
            (ident, account["uid"], cmd["ticketId"]),
        ).fetchone()
        if stopping:
            if not plan or not plan["active"]:
                raise ExecutionError("O acompanhamento já terminou ou a ordem atual mudou.", 409)
            db.execute("UPDATE manual_chase_plans SET active=0 WHERE root=?", (plan["root"],))
            if account["venue"] == "bybit":
                from .bybit_chase import clear_queued
                clear_queued(db, plan["root"])
            waiting = db.execute(
                """SELECT s.previous FROM manual_chase_steps s JOIN manual_tickets t ON t.id=s.ticket
                WHERE s.ticket=? AND s.cancel_started=0 AND t.status='chase_queued'""",
                (plan["leaf"],),
            ).fetchone()
            if waiting:
                db.execute("UPDATE manual_tickets SET status='cancelled' WHERE id=?", (plan["leaf"],))
                db.execute(
                    "UPDATE manual_chase_plans SET leaf=? WHERE root=?", (waiting["previous"], plan["root"])
                )
        else:
            mode = cmd["mode"]
            order = _source(db, account, cmd["ticketId"])
            stamp = (
                json.loads(account["snapshot"] or "{}").get("positionSnapshotMs")
                if order["purpose"] == "exit"
                else account["reconciled"]
            )
            if (
                json.loads(account["snapshot"] or "{}").get("positionFillHistoryPending")
                or not worker_ready(db, at, account["venue"], config=configs[ident])
                or type(cmd["quotedAtMs"]) is not int
                or not 0 <= at - cmd["quotedAtMs"] < TTL_MS
                or stamp is None
                or not 0 <= at - stamp <= 120_000
            ):
                raise ExecutionError("A revisão venceu ou a conta aguarda conciliação.", 409)
            if (
                order["ticket_status"] != "submitted"
                or order["status"] not in ("open", "partial")
                or order["client_id"] != cmd["expectedClientId"]
                or (plan and plan["active"])
                or db.execute(
                    """SELECT 1 FROM manual_chase_steps s JOIN manual_tickets t ON t.id=s.ticket
                        WHERE s.previous=? AND t.status='chase_queued'""",
                    (order["ticket_id"],),
                ).fetchone()
            ):
                raise ExecutionError("Ordem ou acompanhamento mudou. Atualize a revisão.", 409)
            if (
                mode not in ("once", "continuous")
                or (mode == "once" and price != bound)
                or (bound < price if order["side"] == "buy" else bound > price)
            ):
                raise ExecutionError("Limite de preço incompatível com a revisão.", 409)
            remaining = min(maximum, money(order["qty"]) - money(order["filled"]))
            if remaining <= 0 or (mode == "once" and price == money(order["price"])):
                raise ExecutionError("Sem saldo pendente ou a ordem já está no preço revisado.", 409)
            root = plan["root"] if plan else order["ticket_id"]
            db.execute(
                """INSERT INTO manual_chase_plans(root,account,uid,leaf,mode,active,bound,checked)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(root) DO UPDATE SET leaf=excluded.leaf,mode=excluded.mode,active=excluded.active,
                bound=excluded.bound,checked=excluded.checked""",
                (
                    root,
                    ident,
                    account["uid"],
                    order["ticket_id"],
                    mode,
                    int(mode == "continuous"),
                    str(bound),
                    at,
                ),
            )
            if account["venue"] == "bybit":
                from .bybit_chase import authorize
                authorize(db, root, order, remaining, price, cmd["quotedAtMs"] + TTL_MS)
            elif price != money(order["price"]):
                _queue_step(db, root, order, cmd["requestId"], remaining, price, at)
        db.execute("INSERT INTO commands VALUES(?,?)", (cmd["requestId"], digest))
        db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")


def attach_plans(db, ident, tickets):
    if not tickets or not _installed(db):
        return
    lookup = {t["id"]: t for t in tickets}
    for plan in db.execute(
        """SELECT p.root,p.leaf,p.mode,p.bound,p.active,t.id,s.previous,t.status,
                o.status AS native FROM manual_tickets t LEFT JOIN manual_chase_steps s ON s.ticket=t.id
                JOIN manual_chase_plans p ON p.root=coalesce(s.root,t.id) AND p.account=t.account
                LEFT JOIN orders o ON o.client_id=t.client_id AND o.account=t.account
                WHERE t.account=? AND t.id IN (SELECT value FROM json_each(?))""",
        (ident, json.dumps(list(lookup))),
    ):
        current = plan["id"] == plan["leaf"]
        active = (
            current
            and bool(plan["active"])
            and plan["status"] not in ("cancelled", "failed")
            and plan["native"] not in engine.FINAL
        )
        lookup[plan["id"]]["chase"] = {
            "rootId": plan["root"],
            "previousTicketId": plan["previous"],
            "mode": plan["mode"],
            "active": active,
            "boundPrice": plan["bound"],
            "current": current,
        }
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bybit_chase_amends'").fetchone():
        for row in db.execute("""SELECT root,state,reason FROM bybit_chase_amends
                              WHERE root IN (SELECT value FROM json_each(?))""", (json.dumps(list(lookup)),)):
            ticket = lookup[row["root"]]
            if ticket.get("chase"):
                ticket["chase"]["amendPending"] = row["state"] != "idle"
                if row["reason"]:
                    ticket["reason"] = row["reason"]


def stop_on_cancel(db, ident, ticket_id):
    if not _installed(db):
        return
    plan = db.execute(
        """SELECT p.root,p.leaf,s.previous,t.status FROM manual_chase_plans p
        JOIN manual_tickets t ON t.id=p.leaf LEFT JOIN manual_chase_steps s ON s.ticket=t.id
        WHERE p.account=? AND (p.leaf=? OR (s.previous=? AND t.status='chase_queued'))""",
        (ident, ticket_id, ticket_id),
    ).fetchone()
    if plan:
        db.execute("UPDATE manual_chase_plans SET active=0 WHERE root=?", (plan["root"],))
        from .bybit_chase import clear_queued
        clear_queued(db, plan["root"])
        if plan["status"] == "chase_queued":
            db.execute(
                """UPDATE manual_tickets SET status='cancel_requested'
                WHERE id=? AND status='submitted'""",
                (plan["previous"],),
            )
        db.execute(
            "UPDATE manual_tickets SET status='cancelled' WHERE id=? AND status='chase_queued'", (plan["leaf"],)
        )


def _target(book, side, bound, at, venue="bingx"):
    best = _best(book, side, at, venue)
    return min(best, bound) if side == "buy" else max(best, bound)


def advance_plans(db, account, venue, clock, require_stream, *, action="open"):
    at = clock()
    plans = db.execute(
        """SELECT p.*,t.status,o.status AS native FROM manual_chase_plans p
        JOIN manual_tickets t ON t.id=p.leaf LEFT JOIN orders o ON o.client_id=t.client_id AND o.account=t.account
        WHERE p.account=? AND p.uid=? AND p.active=1 AND p.checked<=? AND t.action=?""",
        (account["id"], account["uid"], at - INTERVAL_MS, action),
    ).fetchall()
    for plan in plans:
        if plan["status"] in ("cancelled", "failed") or plan["native"] in engine.FINAL:
            db.execute(
                "UPDATE manual_chase_plans SET active=0 WHERE root=? AND leaf=?", (plan["root"], plan["leaf"])
            )
            continue
        if plan["status"] != "submitted" or plan["native"] not in ("open", "partial"):
            continue
        db.execute("UPDATE manual_chase_plans SET checked=? WHERE root=?", (at, plan["root"]))
        try:
            require_stream()
            order = _source(db, account, plan["leaf"])
            price = _target(venue.book(order["symbol"]), order["side"], money(plan["bound"]), clock())
            if price == money(order["price"]):
                continue
            with dispatch_lock(db, account["id"]), transaction(db):
                if not db.execute(
                    """SELECT 1 FROM manual_chase_plans p JOIN manual_tickets t ON t.id=p.leaf
                    WHERE p.root=? AND p.leaf=? AND p.active=1 AND t.status='submitted'""",
                    (plan["root"], plan["leaf"]),
                ).fetchone():
                    continue
                remaining = money(order["qty"]) - money(order["filled"])
                if remaining > 0:
                    _queue_step(db, plan["root"], order, str(uuid4()), remaining, price, clock())
        except (ValueError, OSError) as exc:
            db.execute("UPDATE manual_tickets SET reason=? WHERE id=?", (engine.safe_error(exc), plan["leaf"]))


def _replacement(db, account, ticket, venue, clock, require_stream):
    from .ticket_dispatch import check_expiry, opening_terms

    ident = account["id"]
    link = db.execute(
        """SELECT s.*,p.bound,r.margin_usdt AS budget FROM manual_chase_steps s
        JOIN manual_chase_plans p ON p.root=s.root AND p.account=? AND p.uid=? AND p.leaf=s.ticket
        JOIN manual_tickets r ON r.id=s.root WHERE s.ticket=?""",
        (ident, account["uid"], ticket["id"]),
    ).fetchone()
    if not link:
        raise ExecutionError("A cadeia de reposição da ordem mudou.", 409)
    old = _source(db, account, link["previous"])
    if old["status"] not in engine.FINAL:
        return  # Wait for native cumulative quantity AND reconciled fills of the cancelled leg.
    if not link["cancel_started"] or old["status"] != "cancelled":
        raise ExecutionError("A ordem original terminou. Reposição encerrada.", 409)
    native = _confirmed_native(db, venue, old)
    verify_bingx_limit(old, native)
    if native["status"] != "cancelled" or money(native["filledQty"]) != money(old["filled"]):
        raise ExecutionError("O cancelamento e os fills da ordem original ainda divergem.", 409)
    reconciled = Decimal(0)
    for trade_side, trade_qty in db.execute(
        """SELECT json_extract(payload,'$.side'),json_extract(payload,'$.qty')
            FROM fills WHERE account=? AND symbol=? AND order_id=?""",
        (ident, old["symbol"], old["venue_id"]),
    ):
        if trade_side != old["side"]:
            raise ExecutionError("O lado do fill diverge da ordem cancelada.", 409)
        reconciled += money(trade_qty, positive=True)
    if reconciled != money(old["filled"]):
        raise ExecutionError("Os fills conciliados divergem da quantidade cancelada na BingX.", 409)
    remaining = min(money(link["max_qty"]), money(old["qty"]) - money(old["filled"]))
    if remaining <= 0:
        raise ExecutionError("A ordem original já executou toda a quantidade.", 409)
    if old["purpose"] == "exit":
        from .position_close import replace_close

        replace_close(db, account, ticket, old, remaining, money(link["bound"]), venue, clock, require_stream)
        return
    inst = venue.manual_instrument(ticket["symbol"])
    if (
        not inst["canOpen"]
        or not inst["canClose"]
        or inst["symbol"] != old["symbol"]
        or inst["version"] != old["mapping"]
    ):
        raise ExecutionError("A identidade ou a disponibilidade do contrato mudou.")
    snap = margin_account(db, ident, venue, [old["symbol"]])
    engine.verify_account(account, snap, write=True)
    engine.consistent(db, ident, snap, allow_external=account["venue"] == "bingx", entry_symbol=old["symbol"])
    if any(
        o["symbol"] == old["symbol"] or o["status"] in ("unknown", "dispatching", "awaiting-fills")
        for o in engine.active_orders(db, ident)
    ):
        raise ExecutionError("Há outra ordem pendente de conciliação.")
    chain = {
        r[0]
        for r in db.execute(
            """SELECT client_id FROM manual_tickets WHERE account=?
        AND (id=? OR id IN (SELECT ticket FROM manual_chase_steps WHERE root=?))""",
            (ident, link["root"], link["root"]),
        )
    }
    lots = {k: p for k, p in engine.attributed(db, ident).items() if p["symbol"] == old["symbol"]}
    if lots.keys() - chain:
        raise ExecutionError("A exposição no contrato não pertence à cadeia de Chase.", 409)
    occupied = exposure(db, ident, snap, managed=lots, current=[])["manual"]
    available = min(
        money(link["budget"]) - occupied, bucket_room(db, account, snap, "manual"), money(snap["available"])
    )
    if available <= 0:
        raise ExecutionError("A margem da ordem original já está comprometida.", 409)
    book = venue.book(old["symbol"])
    client = engine.client_id("manual-ticket", ident, account["uid"], ticket["id"])
    receipt = "manual:" + ticket["id"]
    event = {"signal_symbol": ticket["symbol"], "campaign_id": "manual", "entry_receipt_id": receipt}
    with dispatch_lock(db, ident):
        with engine.entry_transaction(db, account, event, "ticket:" + ticket["id"], book) as note:
            if not db.execute(
                "SELECT 1 FROM manual_tickets WHERE id=? AND status='chase_queued'", (ticket["id"],)
            ).fetchone():
                return
            check_expiry(ticket, account, clock())
            require_stream()
            # Keep the reviewed budget even when several legs fill during cancellation.
            available = min(available, bucket_room(db, account, snap, "manual"))
            price = _target(book, old["side"], money(link["bound"]), clock())
            terms = dict(ticket, margin_usdt=str(available), price=str(price))
            qty, _, reserved, notional = opening_terms(
                terms, inst, snap, book, clock(), "bingx", available, note
            )
            actual = min(qty, remaining)
            if (
                actual % money(inst["step"], positive=True)
                or actual < money(inst["minQty"], positive=True)
                or actual * price < money(inst["minNotional"])
            ):
                raise ExecutionError("O saldo remanescente ficou abaixo do lote mínimo da BingX.")
            engine.reserve_order(
                db,
                client=client,
                account=ident,
                signal_symbol=ticket["symbol"],
                symbol=old["symbol"],
                campaign_id="manual",
                receipt=receipt,
                strategy="manual",
                bar=-ticket["ticket_sequence"],
                due=0,
                purpose="entry",
                parent=None,
                side=old["side"],
                qty=actual,
                price=price,
                reserved=reserved * actual / qty,
                mapping=old["mapping"],
                at=clock(),
            )
            db.execute(
                """UPDATE manual_tickets SET status='submitted',reason=NULL,client_id=?,price=?,quantity=?,
                notional=?,fee_rate=?,margin_usdt=? WHERE id=?""",
                (
                    client,
                    str(price),
                    str(actual),
                    str(notional * actual / qty),
                    str(snap["takerFee"]),
                    str(available),
                    ticket["id"],
                ),
            )
        try:
            require_stream()
            check_expiry(ticket, account, clock())
            engine.quote(book, clock(), PRICE_AGE_MS, source=engine.QUOTE_SOURCE["bingx"])
        except ExecutionError:
            db.execute("UPDATE orders SET status='rejected' WHERE client_id=?", (client,))
            raise
        engine.dispatch(db, venue, client, time_in_force="GTC")


def run_replacements(db, account, venue, clock, require_stream, *, action="open"):
    rows = db.execute(
        """SELECT rowid AS ticket_sequence,* FROM manual_tickets WHERE account=? AND uid=?
        AND status='chase_queued' AND action=? ORDER BY created,rowid""",
        (account["id"], account["uid"], action),
    ).fetchall()
    for ticket in rows:
        try:
            _replacement(db, account, ticket, venue, clock, require_stream)
        except (engine.StreamReconciliationRequired, engine.QuoteTimingError) as exc:
            db.execute(
                "UPDATE manual_tickets SET reason=? WHERE id=? AND status='chase_queued'",
                (str(exc), ticket["id"]),
            )
        except (ValueError, ArithmeticError, OSError, KeyError, TypeError) as exc:
            reason = engine.safe_error(exc)
            db.execute(
                """UPDATE manual_tickets SET status=CASE WHEN status='chase_queued' THEN 'failed' ELSE status END,
                reason=? WHERE id=?""",
                (reason, ticket["id"]),
            )
            db.execute("UPDATE manual_chase_plans SET active=0 WHERE leaf=?", (ticket["id"],))
            if any(o["status"] == "unknown" for o in engine.active_orders(db, account["id"])):
                raise
