"""Operator-confirmed reductions of an identified venue or fill-backed position."""

import hashlib
import json
from decimal import Decimal

from .account_worker import current_feature
from .position_view import linked_positions
from .store import ExecutionError, dispatch_lock, encode, money, transaction


def venue_version(account, position):
    return position.get("positionId") if account["venue"] == "bingx" else position.get("positionVersion")


def supported(db, at, *, config=None):
    return current_feature(db, config, "position_close_worker", at, max_age_ms=45_000)


def net_supported(db, at, config):
    return current_feature(db, config, "net_drag_worker", at, max_age_ms=45_000)


def check_intervention(db, account, symbol, bar):
    if db.execute("""SELECT 1 FROM user_market_closes u
        JOIN manual_tickets t ON t.id=u.ticket AND t.account=u.account AND t.uid=u.uid
        JOIN orders o ON o.client_id=t.client_id AND o.account=u.account AND o.symbol=u.symbol
        JOIN fills f ON f.order_id=o.venue_id AND f.account=o.account AND f.symbol=o.symbol
        WHERE u.account=? AND u.uid=? AND u.symbol=? AND f.time>=? LIMIT 1""",
        (account["id"], account["uid"], symbol, bar)).fetchone():
        raise ExecutionError("Signal predates a confirmed user market close.", 409)


def bind_targets(db, account, snap, positions, field):
    """Only attach write references to lots the ledger uniquely reconciled, or identifiable venue exposure."""
    targets = {}
    if (not account["uid"] or account["uid"] != snap.get("accountId")
            or snap.get("oneWay") is not True or snap.get("canTrade") is not True):
        return targets
    from .roi_protection import managed
    targets_by_client = managed(db, account["id"])
    by_id = {(o["symbol"], o["venue_id"]):o["parent"] for o in targets_by_client.values()}
    blocked = {o["symbol"] for o in snap["openOrders"]
               if (o["symbol"],str(o.get("orderId"))) not in by_id}
    blocked.update(row[0] for row in db.execute(
        "SELECT symbol,client_id FROM orders WHERE account=? AND status NOT IN ('filled','cancelled','rejected')",
        (account["id"],),
    ) if row[1] not in targets_by_client)
    native = {}
    for position in positions:
        symbol = position["symbol"]
        if symbol in native:
            blocked.add(symbol)
        native[symbol] = position

    def bind(row, identity, parent):
        if any(sym == row["symbol"] and parent != key for (sym,_),key in by_id.items()):
            return
        if row["symbol"] in blocked or row["side"] not in ("long", "short"):
            return
        qty = money(row["quantity"], positive=True)
        ref = hashlib.sha256(encode([account["venue"], account["env"], account["id"], account["uid"],
            row["symbol"], row["side"], qty.as_integer_ratio(), identity]).encode()).hexdigest()
        row["closeRef"] = ref
        targets[ref] = (row, parent)

    for position in positions:
        if position.get("origin") != "external":
            continue
        identity = venue_version(account, position)
        if identity:
            bind(position, ["venue", identity], None)
    for position in field["records"]:
        if position["closedAt"] is None:
            version = venue_version(account, native[position["symbol"]])
            bind(position, ["ledger", position["entryId"], version], position["entryId"])
    return targets


def resolve(db, account, snap, ref):
    positions, field = linked_positions(db, account["id"], snap["positions"])
    target = bind_targets(db, account, snap, positions, field).get(ref)
    if target is None:
        raise ExecutionError("A posição mudou, tem ordem pendente ou não pôde ser identificada. Revise a seleção.", 409)
    return target


def enqueue_target(db, account, cmd, at, config):
    snap = json.loads(account["snapshot"] or "{}")
    stamp = snap.get("positionSnapshotMs", account["reconciled"])
    if snap.get("positionFillHistoryPending") is True:
        raise ExecutionError("Aguarde a conciliação do histórico de fills antes de fechar.", 409)
    if not supported(db, at, config=config) or stamp is None or not 0 <= at-stamp <= 120_000:
        raise ExecutionError("Aguarde o executor e a atualização da posição antes de fechar.", 409)
    row, parent = resolve(db, account, snap, cmd["positionRef"])
    if "intervention" in cmd:
        if not net_supported(db, at, config):
            raise ExecutionError("Atualize o executor para fechar pelo NET.", 409)
        if (money(cmd["quantity"], positive=True) != money(row["quantity"], positive=True)
                or row["side"] != cmd["side"] or row.get("origin") not in ("monitor", "manual", "external")):
            raise ExecutionError("O NET exige a posição inteira e o lado confirmado.", 409)
    if money(cmd["quantity"], positive=True) > money(row["quantity"], positive=True):
        raise ExecutionError("Quantidade superior à posição selecionada.", 409)
    return row, parent


def dispatch_selected(db, account, ticket, target, venue, clock):
    from . import engine

    ident, symbol = account["id"], target["symbol"]
    with dispatch_lock(db, ident):
        if not db.execute("SELECT 1 FROM manual_tickets WHERE id=? AND status='queued'", (ticket["id"],)).fetchone():
            return
        stored = json.loads(engine.account_for(db, ident)["snapshot"] or "{}")
        # Locate the confirmed listing before the final account read. The reference
        # binds venue, identity, direction and size and must still match at dispatch.
        _, parent = resolve(db, account, stored, target["ref"])
        entry = db.execute("SELECT * FROM orders WHERE client_id=? AND account=?", (parent, ident)).fetchone()
        version = entry["mapping"] if entry else None
        inst = venue.exit_instrument(symbol, version)
        if not inst["canClose"] or inst["symbol"] != symbol or not inst["version"] or (version and inst["version"] != version):
            raise ExecutionError("Contrato indisponível ou listagem alterada.", 409)
        qty = money(ticket["quantity"], positive=True)
        price = money(ticket["price"], positive=True) if ticket["price"] else None
        snap = venue.account([symbol])
        engine.verify_account(account, snap, write=True)
        position, confirmed_parent = resolve(db, account, snap, target["ref"])
        if (confirmed_parent != parent or position["symbol"] != symbol or position["side"] != ticket["side"]
                or qty > money(position["quantity"], positive=True)):
            raise ExecutionError("A posição selecionada mudou durante a confirmação.", 409)
        audit = db.execute("SELECT * FROM user_market_closes WHERE ticket=?", (ticket["id"],)).fetchone()
        if audit and (price is not None or audit["entry"] != parent or audit["account"] != ident
                      or audit["uid"] != account["uid"] or audit["symbol"] != symbol
                      or audit["origin"] != position["origin"] or qty != money(position["quantity"], positive=True)):
            raise ExecutionError("A exposição do fechamento pelo NET mudou.", 409)
        # Do not remove a protection for an invalid or expired close ticket.
        from .ticket_dispatch import check_expiry
        _validate_lot(inst, qty, price)
        now = clock()
        check_expiry(ticket, engine.account_for(db, ident), now)
        if entry and entry["due"] and entry["due"] <= now:
            raise ExecutionError("A janela de saída da estratégia venceu.", 409)
        from .roi_protection import manual
        if manual(db, account, entry, venue, clock()):
            snap = venue.account([symbol])
            engine.verify_account(account, snap, write=True)
            position, current = resolve(db, account, snap, target["ref"])
            if (current != parent or position["symbol"] != symbol or position["side"] != ticket["side"]
                    or qty > money(position["quantity"], positive=True)):
                raise ExecutionError("Posição alterada após cancelamento do alvo.", 409)
        _place(db, account, ticket, position["symbol"], entry, inst, qty, price, snap, venue, clock)


def _validate_lot(inst, qty, price):
    maximum = inst.get("maxQty") if price is not None else inst.get("maxMarketQty", inst.get("maxQty"))
    if qty % money(inst["step"], positive=True) or qty < money(inst["minQty"], positive=True) or (
        maximum is not None and qty > money(maximum, positive=True)
    ):
        raise ExecutionError("Quantidade de fechamento incompatível com o lote ou limites do contrato.")
    if price is not None and price % money(inst["tick"], positive=True):
        raise ExecutionError("Preço de fechamento incompatível com o tick do contrato.")


def _place(db, account, ticket, symbol, entry, inst, qty, price, snap, venue, clock):
    from . import engine
    from .ticket_dispatch import check_expiry

    ident, parent = account["id"], entry["client_id"] if entry else None
    client = engine.client_id("manual-ticket", ident, account["uid"], ticket["id"])
    with transaction(db):
        at = clock()
        check_expiry(ticket, engine.account_for(db, ident), at)
        if entry and entry["due"] and entry["due"] <= at:
            raise ExecutionError("A janela de saída da estratégia venceu.", 409)
        engine.reserve_order(db, client=client, account=ident, signal_symbol=ticket["symbol"],
            symbol=symbol, campaign_id=entry["campaign"] if entry else "manual",
            receipt="manual:" + ticket["id"], strategy=entry["strategy"] if entry else "manual",
            bar=entry["bar"] if entry else 0, due=entry["due"] if entry else 0, purpose="exit",
            parent=parent, side="buy" if ticket["side"] == "short" else "sell", qty=qty,
            price=price, reserved=Decimal(0), mapping=inst["version"], at=at)
        db.execute("UPDATE manual_tickets SET status='submitted',reason=NULL,client_id=?,parent=?,quantity=?,price=? WHERE id=?",
                   (client, parent, str(qty), str(price) if price is not None else None, ticket["id"]))
        if price is not None and ticket["time_in_force"] == "GTC":
            native, = (p for p in snap["positions"] if p["symbol"] == symbol)
            db.execute("INSERT INTO resting_position_closes VALUES(?,?)", (client, venue_version(account, native)))
    engine.dispatch(db, venue, client, time_in_force=ticket["time_in_force"])


def orphaned_limits(db, account, snap):
    """Retire a resting reduction when its original exchange position disappears or changes side/lifetime."""
    positions = {p["symbol"]: p for p in snap["positions"]}
    result = []
    for row in db.execute("""SELECT t.id,o.*,l.venue_version FROM resting_position_closes l
        JOIN orders o ON o.client_id=l.client_id JOIN manual_tickets t ON t.client_id=o.client_id
        WHERE t.account=? AND t.uid=? AND o.account=t.account AND o.receipt='manual:' || t.id
          AND t.status='submitted' AND o.status IN ('open','partial','unknown','dispatching')""",
        (account["id"], account["uid"])):
        pos = positions.get(row["symbol"])
        if (snap.get("oneWay") is not True or pos is None or (row["side"] == "buy") != (pos["side"] == "short")
                or (row["venue_version"] and row["venue_version"] != venue_version(account, pos))):
            result.append(row)
    return result


def chase_target(db, account, old, snap, at):
    """A partial fill can shrink the original position, never authorize a different one."""
    from .engine import active_orders

    ident, symbol = account["id"], old["symbol"]
    if old["due"] and old["due"] <= at:
        raise ExecutionError("A janela de saída da estratégia venceu.", 409)
    if (any(o["symbol"] == symbol and o["client_id"] != old["client_id"] for o in active_orders(db, ident))
            or any(o["symbol"] == symbol and o["clientId"] != old["client_id"] for o in snap["openOrders"])):
        raise ExecutionError("Há outra ordem pendente no contrato da posição.", 409)
    positions, field = linked_positions(db, ident, snap["positions"])
    native = [p for p in positions if p["symbol"] == symbol and p["side"] == old["position_side"]]
    if len(native) != 1 or (old["venue_version"] and venue_version(account, native[0]) != old["venue_version"]):
        raise ExecutionError("A posição original do Chase foi encerrada ou alterada.", 409)
    if old["parent"]:
        target = [p for p in field["records"] if p["entryId"] == old["parent"] and p["closedAt"] is None
                  and p["symbol"] == symbol and p["side"] == old["position_side"]]
        if len(target) == 1:
            return money(target[0]["quantity"], positive=True)
    elif old["venue_version"] and native[0].get("origin") == "external":
        return money(native[0]["quantity"], positive=True)
    raise ExecutionError("A exposição alvo do Chase não está confirmada nesta conta.", 409)


def replace_close(db, account, ticket, old, remaining, bound, venue, clock, require_stream):
    from .engine import verify_account
    from .manual_chase import _target

    ident, symbol = account["id"], old["symbol"]
    with dispatch_lock(db, ident):
        if not db.execute("SELECT 1 FROM manual_tickets WHERE id=? AND status='chase_queued'",
                          (ticket["id"],)).fetchone():
            return
        require_stream()
        inst = venue.exit_instrument(symbol, old["mapping"])
        if not inst["canClose"] or inst["version"] != old["mapping"] or inst["symbol"] != symbol:
            raise ExecutionError("A listagem do fechamento mudou.", 409)
        snap = venue.account([symbol])
        verify_account(account, snap, write=True)
        quantity = min(remaining, chase_target(db, account, old, snap, clock()))
        entry = db.execute("SELECT * FROM orders WHERE account=? AND client_id=?", (ident, old["parent"])).fetchone()
        book = venue.book(symbol)
        require_stream()
        price = _target(book, old["side"], bound, clock())
        _place(db, account, ticket, symbol, entry, inst, quantity, price, snap, venue, clock)
