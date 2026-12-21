"""Native price-only amendment of a single confirmed Bybit manual GTC."""

from . import engine
from .allocation import bucket_room, margin_account
from .manual_chase import INTERVAL_MS, _confirmed_native, _source, _target
from .position_close import chase_target
from .store import ExecutionError, dispatch_lock, money, transaction
from .tickets import TTL_MS
from .venue_http import VenueAPIError

UNCONFIRMED = ("A Bybit ainda não confirmou o preço do reajuste. O acompanhamento foi suspenso. "
               "Aguarde a conciliação ou cancele a quantidade pendente da ordem.")
# Only explicit request, authentication, risk or price validation failures can
# release a pending reservation without another order read (Bybit V5 UTA).
REJECTED_CODES = {
    "-1", "10001", "10002", "10003", "10004", "10005", "10006", "10007", "10008", "10009",
    "10010", "10017", "10024", "10027", "10028", "10029", "33004", "30208", "30209",
    "110003", "110004", "110006", "110007", "110011", "110012", "110017", "110019",
    "110032", "110040", "110044", "110045", "110046", "110051", "110052", "110053",
}


def assert_native_limit(order, native):
    if (native.get("timeInForce") != "GTC" or native.get("orderType") != "Limit"
            or native.get("reduceOnly") is not (order["purpose"] == "exit")
            or native.get("price") is None):
        raise ExecutionError("A Bybit não confirmou os termos da ordem limite GTC original.", 409)
    return money(native["price"], positive=True)


def amend_pending(db, root):
    return db.execute("SELECT 1 FROM bybit_chase_amends WHERE root=? AND state<>'idle'", (root,)).fetchone() is not None


def authorize(db, root, order, remaining, price, expires):
    if amend_pending(db, root):
        raise ExecutionError("Aguarde a confirmação do reajuste anterior na Bybit.", 409)
    state = "queued" if money(order["price"]) != price else "idle"
    db.execute("""INSERT OR REPLACE INTO bybit_chase_amends(root,state,maximum,expires)
                  VALUES(?,?,?,?)""", (root, state, str(remaining), expires))


def clear_queued(db, root):
    db.execute("UPDATE bybit_chase_amends SET state='idle', reason=NULL WHERE root=? AND state='queued'", (root,))


def _stop(db, root, reason, *, keep_pending=False):
    db.execute("UPDATE manual_chase_plans SET active=0 WHERE root=?", (root,))
    db.execute("""UPDATE bybit_chase_amends SET state=CASE WHEN ? AND state='sent' THEN state ELSE 'idle' END,
               reason=? WHERE root=?""", (keep_pending, reason, root))


def _entry_reserve(db, account, order, snap, target, book):
    leverage = engine.configured_leverage(snap, order["symbol"], order["position_side"])
    if leverage is None or leverage != money(order["leverage"], positive=True):
        raise ExecutionError("A alavancagem da entrada mudou. A ordem permanece no último preço confirmado.")
    # The same quantity remains on the book. Reserve enough for every unit even
    # if a partial fill occurs between the account read and the exchange write.
    fee = money(snap["takerFee"])
    if fee > money("0.1"):
        raise ExecutionError("Taxa de negociação da Bybit inválida.")
    basis = target if order["side"] == "buy" else max(target, money(book["bids"][0][0], positive=True))
    notional = money(order["qty"], positive=True) * basis
    reserve = notional / leverage + 2 * notional * fee
    extra = max(0, reserve - money(order["reserved"]))
    room = bucket_room(db, account, snap, "manual")
    if reserve > money(order["margin_usdt"]) or extra > room:
        raise ExecutionError("O novo preço excede a margem autorizada para a entrada. A ordem foi mantida.")
    return str(reserve), str(notional), str(fee)


def _checked_instrument(venue, order):
    inst = (venue.exit_instrument(order["symbol"], order["mapping"]) if order["purpose"] == "exit"
            else venue.manual_instrument(order["signal_symbol"]))
    if (inst["symbol"] != order["symbol"] or inst["version"] != order["mapping"] or not inst["canClose"]
            or (order["purpose"] == "entry" and not inst["canOpen"])):
        raise ExecutionError("A listagem ou a permissão do contrato mudou.")
    return inst


def _undo_unsent(db, order, root, reason):
    with transaction(db):
        db.execute("UPDATE orders SET reserved=? WHERE client_id=?", (order["reserved"], order["client_id"]))
        _stop(db, root, reason)


def _send(db, account, venue, plan, order, clock):
    inst = _checked_instrument(venue, order)
    snap = margin_account(db, account["id"], venue, [order["symbol"]])
    engine.verify_account(account, snap, write=True)
    native = _confirmed_native(db, venue, order)
    if native["status"] not in ("open", "partial") or assert_native_limit(order, native) != money(order["price"]):
        raise ExecutionError("A ordem da Bybit mudou desde a revisão.")
    left = money(order["qty"]) - money(native["filledQty"])
    if not 0 < left <= money(plan["maximum"]):
        raise ExecutionError("A quantidade pendente deixou de corresponder à revisão.")
    if order["purpose"] == "exit":
        if left > chase_target(db, account, order, snap, clock()):
            raise ExecutionError("O saldo da ordem supera a posição selecionada.")
    else:
        engine.consistent(db, account["id"], snap)
    book = venue.book(order["symbol"])
    at = clock()
    if plan["state"] == "queued" and at >= plan["expires"]:
        raise ExecutionError("A confirmação de Chase venceu antes do reajuste.")
    price = _target(book, order["side"], money(plan["bound"]), at, "bybit")
    if price % money(inst["tick"], positive=True):
        raise ExecutionError("O preço do Chase deixou de respeitar o tick do contrato.")
    with transaction(db):
        db.execute("UPDATE manual_chase_plans SET checked=? WHERE root=?", (at, plan["root"]))
        if price == money(order["price"]):
            clear_queued(db, plan["root"])
            return
        if plan["state"] == "queued" and clock() >= plan["expires"]:
            raise ExecutionError("A confirmação de Chase venceu antes do reajuste.")
        reserve, notional, fee = (None, None, None)
        if order["purpose"] == "entry":
            reserve, notional, fee = _entry_reserve(db, account, order, snap, price, book)
            db.execute("UPDATE orders SET reserved=? WHERE client_id=?",
                       (str(max(money(order["reserved"]), money(reserve))), order["client_id"]))
        # Write the intent before the POST. A transport failure or process exit
        # will resume from readback only, never replay this write.
        db.execute("""UPDATE bybit_chase_amends SET state='sent', target=?,
                   next_reserve=?, next_notional=?, fee=?, reason=NULL WHERE root=?""",
                   (str(price), reserve, notional, fee, plan["root"]))
    # Waiting for another SQLite writer must not push a reviewed price beyond
    # its freshness window. No POST has occurred at this point.
    try:
        now = clock()
        if plan["state"] == "queued" and now >= plan["expires"]:
            raise ExecutionError("A confirmação de Chase venceu antes do reajuste.")
        _target(book, order["side"], money(plan["bound"]), now, "bybit")
    except ExecutionError as exc:
        _undo_unsent(db, order, plan["root"], str(exc))
        return
    try:
        venue.amend_price(order["symbol"], order["client_id"], order["venue_id"], price)
    except VenueAPIError as exc:
        if str(exc.code) in REJECTED_CODES:
            _undo_unsent(db, order, plan["root"], engine.safe_error(exc))
        else:
            _stop(db, plan["root"], UNCONFIRMED, keep_pending=True)
    except (ValueError, OSError):
        _stop(db, plan["root"], UNCONFIRMED, keep_pending=True)


def _readback(db, venue, plan, order, at):
    # reconcile_orders has already matched the same order identity and every
    # final fill to this local ledger. A settled order cannot be amended again.
    settled = order["status"] in engine.FINAL
    try:
        native = _confirmed_native(db, venue, order)
        price = assert_native_limit(order, native)
    except (ValueError, ArithmeticError, OSError, KeyError, TypeError):
        if not settled:
            raise
        price = None
    applied = price == money(plan["target"])
    if not applied and not settled:
        if at - plan["checked"] >= TTL_MS:
            _stop(db, plan["root"], UNCONFIRMED, keep_pending=True)
        return
    with transaction(db):
        if applied:
            db.execute("UPDATE orders SET price=?, reserved=coalesce(?,reserved) WHERE client_id=?",
                       (str(price), plan["next_reserve"], order["client_id"]))
            db.execute("""UPDATE manual_tickets SET price=?, notional=coalesce(?,notional),
                       fee_rate=coalesce(?,fee_rate) WHERE id=?""",
                       (str(price), plan["next_notional"], plan["fee"], plan["root"]))
        db.execute("UPDATE bybit_chase_amends SET state='idle',reason=NULL WHERE root=?", (plan["root"],))
        if settled:
            _stop(db, plan["root"], None)


def run(db, account, venue, clock, *, action):
    due = """SELECT a.*,p.bound,p.checked FROM bybit_chase_amends a JOIN manual_chase_plans p USING(root)
             JOIN manual_tickets t ON t.id=p.root WHERE p.account=? AND p.uid=? AND t.action=?
             AND (a.state<>'idle' OR (p.active=1 AND p.checked<=?))"""
    args = (account["id"], account["uid"], action, clock() - INTERVAL_MS)
    for (root,) in db.execute("SELECT root FROM (" + due + ")", args).fetchall():
        # Serializes operator Stop/Cancel with the final amendment decision. No
        # SQLite writer lock is held during the private REST calls.
        with dispatch_lock(db, account["id"]):
            plan = db.execute(due + " AND p.root=?", (*args, root)).fetchone()
            if not plan:
                continue
            try:
                order = _source(db, account, root)
                if plan["state"] == "sent":
                    _readback(db, venue, plan, order, clock())
                elif order["status"] in engine.FINAL or order["ticket_status"] != "submitted":
                    _stop(db, root, None)
                elif order["status"] in ("open", "partial"):
                    _send(db, account, venue, plan, order, clock)
            except (ValueError, OSError, KeyError, TypeError, ArithmeticError) as exc:
                with transaction(db):
                    _stop(db, root, engine.safe_error(exc), keep_pending=True)
