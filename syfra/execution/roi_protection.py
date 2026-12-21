"""Native, reduction-only targets. Every child belongs to a single fill-backed entry."""
import json
from decimal import Decimal as D

from .order_identity import cancel_order, read_order
from .store import ExecutionError, encode, money, transaction, dispatch_lock

TERMINAL = ("cancelled", "filled", "rejected")


def api():
    from research.roi_terms import runtime
    return runtime()


def validated(policy):
    try:
        result = api().validate(policy)
        if result != policy:
            raise ValueError("Uncompiled ROI terms")
        return result
    except (ValueError, TypeError, ImportError) as exc:
        raise ExecutionError("Política de ROI incompatível com o executor.", 409) from exc


def bind(db, entry, account, terms, tick, multiplier):
    db.execute("""INSERT INTO roi_targets(entry, uid, terms, tick, multiplier, state)
                  VALUES(?,?,?,?,?,'awaiting_fill')""",
               (entry, account["uid"], encode(terms), str(money(tick, positive=True)),
                str(money(multiplier, positive=True))))


def update(db, entry, state, at, goal=None):
    db.execute("""UPDATE roi_targets SET state=?, updated=?, goal=coalesce(?,goal) WHERE entry=?""",
               (state, at, encode(goal) if goal else None, entry))
    db.execute("INSERT INTO roi_events(entry,observed,state,goal) VALUES(?,?,?,?)",
               (entry, at, state, encode(goal) if goal else None))


def withdraw(db, row, order, venue, reason, at):
    entry = row["entry"]
    if order["status"] not in ("open", "partial") or not order["venue_id"]:
        raise ExecutionError("Alvo em conciliação. Aguarde confirmação da corretora.", 409)
    # Only retry a cancellation after confirming the same order is still open.
    # Never overwrite or cancel a protection edited outside the executor.
    if row["state"] == reason and at - row["updated"] < 10_000:
        return
    info = read_order(db, venue, order)
    kind = db.execute("SELECT venue FROM accounts WHERE id=?", (order["account"],)).fetchone()[0]
    if not info or info["status"] not in ("open", "partial"):
        raise ExecutionError("Aguardando confirmação do alvo antes do cancelamento.", 409)
    if not matches(order, info, json.loads(row["goal"]), kind):
        if row["state"] != "external_change":
            update(db, entry, "external_change", at)
        raise ExecutionError("Proteção alterada externamente. Revise a posição.", 409)
    update(db, entry, reason, at)
    cancel_order(venue, order["symbol"], order["client_id"], order["venue_id"])


def managed(db, ident):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='roi_targets'").fetchone():
        return {}
    return {r["client_id"]:r for r in db.execute("""SELECT o.* FROM orders o JOIN roi_targets t
        ON t.child=o.client_id AND t.entry=o.parent WHERE o.account=? AND t.state='armed'
        AND o.status='open' AND o.venue_id IS NOT NULL AND o.filled='0'""", (ident,))}


def manual(db, account, entry, venue, at):
    if not entry:
        return False
    row = db.execute("SELECT * FROM roi_targets WHERE entry=?", (entry["client_id"],)).fetchone()
    if not row or not row["child"]:
        return False
    child = db.execute("SELECT * FROM orders WHERE client_id=? AND account=? AND parent=?",
                       (row["child"], account["id"], row["entry"])).fetchone()
    if child["status"] in TERMINAL:
        return False
    if row["uid"] != account["uid"] or row["state"] != "armed":
        raise ExecutionError("Alvo em conciliação.", 409)
    withdraw(db, row, child, venue, "manual", at)
    info = read_order(db, venue, child)
    if not info or info["status"] != "cancelled" or money(info["filledQty"]) != 0:
        raise ExecutionError("Confirme o cancelamento do TP e a exposição antes de fechar.", 409)
    db.execute("UPDATE orders SET status='cancelled' WHERE client_id=? AND status='open' AND filled='0'",
               (child["client_id"],))
    return True


def place(db, account, venue, row, pos, goal, at):
    from . import engine
    ident, entry = account["id"], row["entry"]
    side = "sell" if pos["net"] > 0 else "buy"
    qty = abs(pos["net"])
    symbol = pos["symbol"]
    contract = venue.exit_instrument(symbol, pos["mapping"])
    maximum = contract.get("maxMarketQty") or contract["maxQty"]
    if (not contract["canClose"] or contract["symbol"] != symbol or str(contract["version"]) != pos["mapping"]
            or qty % money(contract["step"], positive=True) or qty < money(contract["minQty"])
            or money(contract["tick"], positive=True) != D(row["tick"])
            or maximum is not None and qty > money(maximum, positive=True)):
        raise ExecutionError("TP incompatível com a listagem ou o lote de redução.", 409)
    client = engine.client_id(entry, "roi", row["generation"])
    with transaction(db):
        current = engine.account_for(db, ident)
        if current["mode"] not in ("live", "draining") or current["uid"] != row["uid"]:
            raise ExecutionError("Conta mudou antes da proteção.", 409)
        engine.reserve_order(db, client=client, account=ident, signal_symbol=pos["signal_symbol"],
            symbol=symbol, campaign_id=pos["campaign"], receipt=pos["receipt"], strategy=pos["strategy"],
            bar=pos["bar"], due=0, purpose="exit", parent=entry, side=side, qty=qty,
            price=None, reserved=0, mapping=pos["mapping"], at=at)
        db.execute("UPDATE roi_targets SET child=?,generation=generation+1 WHERE entry=?", (client,entry))
        update(db, entry, "submitting", at, goal)
    try:
        native = venue.place_roi(symbol, side, qty, client, goal["targetPrice"], goal["triggerPrice"])
    except Exception:
        with transaction(db):
            db.execute("UPDATE orders SET status='unknown' WHERE client_id=?", (client,))
            update(db, entry, "unknown", at)
        raise
    with transaction(db):
        db.execute("UPDATE orders SET venue_id=?,status='open' WHERE client_id=?", (native,client))
        update(db, entry, "accepted", at)


def matches(order, info, goal, venue):
    if (info.get("reduceOnly") is not True or str(info.get("orderId")) != order["venue_id"]
            or info.get("symbol") != order["symbol"] or info.get("side") != order["side"]
            or money(info["quantity"]) != D(order["qty"])):
        return False
    mark = goal["triggerPrice"] == "mark"
    if venue == "bingx":
        return (info.get("positionSide") == "BOTH" and info.get("orderType") == "TAKE_PROFIT_MARKET"
                and info.get("workingType") == ("MARK_PRICE" if mark else "CONTRACT_PRICE")
                and money(info["stopPrice"]) == D(goal["targetPrice"]))
    return (str(info.get("positionIdx")) == "0" and info.get("orderType") == "Market"
            and info.get("triggerBy") == ("MarkPrice" if mark else "LastPrice")
            and money(info["triggerPrice"]) == D(goal["targetPrice"]))


def service(db, account, venue, snap, row, pos, actual, pending, at):
    """Return True while the native leg owns the exposure or cancellation is unresolved."""
    entry, ident, state = row["entry"], account["id"], row["state"]
    if (not row["uid"] or row["uid"] != account["uid"] or snap.get("accountId") != row["uid"]
            or snap.get("oneWay") is not True or snap.get("canTrade") is not True):
        raise ExecutionError("ROI exige a conta autorizada e modo One-way.", 409)
    child = db.execute("SELECT * FROM orders WHERE client_id=? AND account=? AND parent=?",
                       (row["child"],ident,entry)).fetchone()
    active = child is not None and child["status"] not in TERMINAL
    if not pos:
        if active:
            withdraw(db, row, child, venue, "flat_cancel", at)
        elif state != "closed":
            opened = db.execute("SELECT status FROM orders WHERE client_id=?", (entry,)).fetchone()
            if opened["status"] in TERMINAL:
                update(db, entry, "closed", at)
        return True
    # Price and net quantity alone cannot identify a closed and reopened lot.
    from .external_closes import require_lot_ownership
    require_lot_ownership(db, ident, pos["symbol"], entry, snap.get("positionSnapshotMs"), label="ROI")
    due = 0 < pos["due"] <= at
    if active and due:
        withdraw(db, row, child, venue, "timer_cancel", at)
        return True
    if not active and due:
        if state != "timer":
            update(db, entry, "timer", at)
        return False
    if not active and child and state != "resizing":
        if state not in ("external_cancel", "manual", "rejected", "residual"):
            outcome = {"cancelled":"external_cancel", "rejected":"rejected", "filled":"residual"}
            update(db, entry, outcome[child["status"]], at)
        return True
    symbol, net = pos["symbol"], pos["net"]
    if actual.get(symbol) != net or (net > 0) != (pos["side"] == "buy"):
        raise ExecutionError("ROI aguardando conciliação da exposição.", 409)
    native, = [p for p in snap["positions"] if p["symbol"] == symbol]
    qty = pos["entry_qty"]
    if not qty:
        raise ExecutionError("Aguardando fills da entrada.", 409)
    goal = json.loads(row["goal"] or "null")
    price = pos["entry_value"]/qty
    if native.get("avgEntryPrice") and abs(money(native["avgEntryPrice"])-price) >= D(row["tick"]):
        if state != "external_change":
            update(db, entry, "external_change", at)
        return True
    lev = money(native["leverage"], positive=True)
    if goal and (lev != D(goal["leverage"]) or
                 (goal["marginSource"] == "reported_initial" and D(goal["quantity"]) == abs(net)
                  and native.get("initialMargin") and money(native["initialMargin"]) != D(goal["initialMargin"]))):
        if state != "external_change":
            update(db, entry, "external_change", at)
        return True
    if state == "external_change":
        return True
    if active:
        if child["status"] not in ("open","partial"):
            return True
        if state == "manual":
            return True
        if state in ("resizing", "timer_cancel", "flat_cancel"):
            withdraw(db, row, child, venue, state, at)
            return True
        observed = [o for o in snap["openOrders"] if str(o["orderId"]) == child["venue_id"]]
        if not observed:
            return True
        if len(observed) != 1 or not matches(child, observed[0], goal, account["venue"]):
            update(db, entry, "external_change", at)
            return True
        if qty != D(goal["quantity"]):
            withdraw(db, row, child, venue, "resizing", at)
        elif abs(net) != D(child["qty"])-D(child["filled"]):
            withdraw(db, row, child, venue, "manual", at)
        elif state != "armed":
            update(db, entry, "armed", at)
        return True
    # A partial fill can leave its own opening order resting. No other writer may share this lot.
    if abs(net) != qty:
        return True
    own = set()
    for order in pending:
        if order["symbol"] != symbol:
            continue
        if (order["purpose"] != "entry" or (order["parent"] or order["client_id"]) != entry
                or order["status"] not in ("open","partial") or not order["venue_id"]):
            return True
        own.add(order["venue_id"])
    if any(o["symbol"] == symbol and str(o["orderId"]) not in own for o in snap["openOrders"]):
        return True
    terms = json.loads(row["terms"])
    if terms["sourceHash"] != api().SOURCE:
        raise ExecutionError("Revisão de saída diferente da entrada.", 409)
    # Only use an initial margin proven compatible with gross linear ROI.
    margin = native.get("initialMargin")
    if not margin or money(margin) != pos["entry_value"]*D(row["multiplier"])/lev:
        margin = None
    goal = api().target(terms, native["side"], price, qty, lev, row["tick"],
                        margin=margin, multiplier=row["multiplier"])
    goal.update(frozenMs=at, protection="native")
    place(db, account, venue, row, pos, goal, at)
    return True


def reconcile(db, account, venue, snap, positions, actual, pending, at, problems):
    handled = set()
    for row in list(db.execute("""SELECT t.* FROM roi_targets t JOIN orders o ON o.client_id=t.entry
                                  WHERE o.account=? AND t.state!='closed'""", (account["id"],))):
        entry = row["entry"]
        handled.add(entry)
        try:
            with dispatch_lock(db, account["id"]):
                fresh = db.execute("SELECT * FROM roi_targets WHERE entry=?", (entry,)).fetchone()
                if not service(db, account, venue, snap, fresh, positions.get(entry), actual, pending, at):
                    handled.remove(entry)
        except Exception as exc:
            from .engine import safe_error
            problems.append(f"ROI {entry}: {safe_error(exc)}")
    return handled
