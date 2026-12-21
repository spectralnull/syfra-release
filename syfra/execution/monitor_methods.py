"""Fill-backed execution methods captured when the Monitor reserves an entry."""
import json
from decimal import ROUND_DOWN
from math import inf

from .order_identity import cancel_order, read_order
from .store import ExecutionError, money, transaction

RESTING = {"limit_gtc", "chase_once", "chase_continuous"}
CHASE = {"chase_once", "chase_continuous"}
MODES = RESTING | {"market", "ioc", "fok"}
MAX_INTEGER = 2**53 - 1


def valid_protection(protection):
    if not isinstance(protection, dict) or set(protection) != {"stop", "target"}:
        return False
    for kind, allowed in (("stop", ("sweep", "rr", "atr", "roi")), ("target", ("rr", "atr", "roi"))):
        rule = protection[kind]
        if not isinstance(rule, dict) or rule.get("mode") not in allowed:
            return False
        if rule["mode"] == "sweep":
            if set(rule) != {"mode"}:
                return False
        elif (set(rule) != {"mode", "multiple"} or type(rule["multiple"]) not in (int, float)
              or not 0 < rule["multiple"] < inf):
            return False
    return not (protection["stop"]["mode"] == protection["target"]["mode"] == "rr")


def validate(methods, *, venue=None):
    if methods is None:
        return None
    if not isinstance(methods, dict) or not {"entry", "exit"} <= methods.keys() <= {"entry", "exit", "protection"}:
        raise ExecutionError("Métodos de execução do Monitor inválidos.")
    if "protection" in methods and (venue != "bingx" or not valid_protection(methods["protection"])):
        raise ExecutionError("Stop Loss ou Take Profit do Monitor inválido para este destino.")
    for key in ("entry", "exit"):
        leg = methods[key]
        if not isinstance(leg, dict) or not isinstance(leg.get("mode"), str) or leg["mode"] not in MODES:
            raise ExecutionError("Método de ordem do Monitor inválido.")
        if leg["mode"] == "fok" and venue != "bingx":
            raise ExecutionError("Limit FOK exige uma conta BingX.")
        required = {"mode"}
        if leg["mode"] in CHASE:
            required.add("expirySeconds")
        if leg["mode"] == "chase_continuous":
            required.add("maxAttempts")
        if set(leg) != required or any(type(leg[k]) is not int or not 1 <= leg[k] <= MAX_INTEGER
                                      for k in required - {"mode"}):
            raise ExecutionError("Janela ou quantidade de reajustes inválida.")
    return methods


def for_entry(db, client_id):
    row = db.execute("""SELECT m.methods,a.venue FROM monitor_order_methods m
                     JOIN orders o ON o.client_id=m.entry JOIN accounts a ON a.id=o.account
                     WHERE m.entry=?""", (client_id,)).fetchone()
    return validate(json.loads(row[0]), venue=row[1]) if row else None


def attempts(leg):
    return leg.get("maxAttempts", 1) if leg["mode"] in CHASE else 0


def working_orders(db, entry):
    return db.execute("""SELECT o.* FROM orders o JOIN monitor_exit_legs l USING(client_id)
        WHERE l.entry=? AND o.status NOT IN ('filled','cancelled','rejected')""", (entry,)).fetchall()


def urgent_exit_chase(db, account, at):
    """Use the faster poll for a short remaining window or a pending native replacement."""
    return db.execute("""SELECT 1 FROM monitor_exit_plans p JOIN orders o ON o.client_id=p.leaf
        JOIN monitor_order_methods m ON m.entry=p.entry
        WHERE o.account=? AND p.expires>? AND (p.state='replacing' OR (
            p.state='working' AND p.expires<=? AND o.status IN ('open','partial')
            AND p.attempts<coalesce(json_extract(m.methods,'$.exit.maxAttempts'),1))) LIMIT 1""",
        (account, at, at + 4000)).fetchone() is not None


def _cancel(db, venue, order, *, before_cancel=None):
    native = read_order(db, venue, order)
    if native and native["status"] in ("open", "partial"):
        if (native.get("reduceOnly") is not True or str(native.get("orderType")).upper() != "LIMIT"
                or native.get("timeInForce") != "GTC"):
            raise ExecutionError("Aguardando a identidade da ordem GTC reduce-only na corretora.", 409)
        if before_cancel:
            before_cancel()
        cancel_order(venue, order["symbol"], order["client_id"], str(native["orderId"]))
        return True
    return False


def cancel_expired(db, account, venue, at):
    """Cancel only a verified, already-working exit; no exchange fills are inferred here."""
    from .engine import FINAL
    rows = db.execute("""SELECT o.*,p.entry AS plan_entry FROM monitor_exit_plans p
                         JOIN orders o ON o.client_id=p.leaf WHERE o.account=? AND p.expires<=?
                         AND p.uid=? AND p.state<>'done'""", (account["id"], at, account["uid"])).fetchall()
    for row in rows:
        if row["status"] not in FINAL:
            _cancel(db, venue, row)
        else:
            db.execute("UPDATE monitor_exit_plans SET state='done' WHERE entry=?", (row["plan_entry"],))


def exit_position(db, ident, entry_row, venue, qty, buying, at, *, target_bound=None):
    """Call under the account dispatch lock, after verifying exclusive, reconciled lot ownership.

    A venue cancellation must be terminal in both the ledger and the native lookup before
    a replacement. A stopped/expired plan remains recorded even if the exit trigger persists.
    """
    from . import engine
    entry, symbol = entry_row["client_id"], entry_row["symbol"]
    method = for_entry(db, entry)["exit"]
    mode = method["mode"]
    account = engine.account_for(db, ident)
    if account["mode"] not in ("live", "draining") or entry_row["account"] != ident:
        return
    plan = db.execute("SELECT * FROM monitor_exit_plans WHERE entry=?", (entry,)).fetchone()
    leaf = None
    if plan:
        if plan["uid"] != account["uid"]:
            raise ExecutionError("A conta da ordem de saída do Monitor mudou.", 409)
        if plan["state"] == "done":
            return
        leaf = db.execute("SELECT * FROM orders WHERE client_id=?", (plan["leaf"],)).fetchone()
        if plan["expires"] is not None and at >= plan["expires"]:
            if leaf["status"] not in engine.FINAL:
                _cancel(db, venue, leaf)
            else:
                db.execute("UPDATE monitor_exit_plans SET state='done' WHERE entry=?", (entry,))
            return
        if leaf["status"] in engine.FINAL:
            if leaf["status"] != "filled":
                if plan["state"] != "replacing" or leaf["status"] != "cancelled":
                    db.execute("UPDATE monitor_exit_plans SET state='done' WHERE entry=?", (entry,))
                    return
                native = read_order(db, venue, leaf)
                if (not native or native["status"] != "cancelled"
                        or money(native["filledQty"]) != money(leaf["filled"])):
                    return  # Wait for native terminal evidence or the existing expiry.
        elif plan["state"] == "replacing":
            if leaf["status"] in ("open", "partial") and at - plan["updated"] >= 750:
                _cancel(db, venue, leaf, before_cancel=lambda: db.execute(
                    "UPDATE monitor_exit_plans SET updated=? WHERE entry=?", (at, entry)))
            return
        elif (leaf["status"] not in ("open", "partial") or plan["attempts"] >= attempts(method)
              or at - plan["updated"] < min(2000, method.get("expirySeconds", 4) * 500)):
            return

    inst = venue.exit_instrument(symbol, entry_row["mapping"])
    if not inst["canClose"] or inst["symbol"] != symbol or str(inst["version"]) != entry_row["mapping"]:
        raise ExecutionError("O contrato da saída do Monitor mudou.", 409)
    step = money(inst["step"], positive=True)
    cap = inst.get("maxMarketQty", inst["maxQty"]) if mode == "market" else inst["maxQty"]
    qty = min(qty, money(cap, positive=True)) if cap is not None else qty
    qty = (qty / step).to_integral_value(rounding=ROUND_DOWN) * step
    if qty <= 0 or qty < money(inst["minQty"]):
        raise ExecutionError("Saldo da posição abaixo do mínimo da corretora.", 409)
    price = target_bound if mode == "limit_gtc" else None
    if mode != "market" and price is None:
        book = venue.book(symbol)
        now = venue.clock()
        bids, asks = engine.quote(book, now, json.loads(account["policy"])["maxQuoteAgeMs"],
                                  source=engine.QUOTE_SOURCE[account["venue"]])
        if mode in ("ioc", "fok"):
            price = asks[0][0] if buying else bids[0][0]
            if target_bound is not None and (price > target_bound if buying else price < target_bound):
                # LAST can reach the target before the executable side of the book.
                # Keep the one-shot IOC available until its limit can actually cross.
                return
        else:
            price = bids[0][0] if buying else asks[0][0]
        if target_bound is not None:
            price = min(price, target_bound) if buying else max(price, target_bound)
    if price is not None and price % money(inst["tick"], positive=True):
        raise ExecutionError("Preço de saída fora do passo de cotação do contrato.", 409)
    at = venue.clock()
    if plan and plan["expires"] is not None and at >= plan["expires"]:
        return
    if leaf and leaf["status"] not in engine.FINAL:
        if price != money(leaf["price"]):
            # A crash or a missing cancel ACK must not forget this repricing intent.
            _cancel(db, venue, leaf, before_cancel=lambda: db.execute(
                "UPDATE monitor_exit_plans SET state='replacing',updated=? WHERE entry=?", (at, entry)))
        return

    tif = "GTC" if mode in RESTING else ("FOK" if mode == "fok" else "IOC")
    with transaction(db):
        number = db.execute("SELECT count(*) FROM monitor_exit_legs WHERE entry=?", (entry,)).fetchone()[0]
        client = engine.client_id(entry, "monitor-exit", number)
        engine.reserve_order(db, client=client, account=ident, signal_symbol=entry_row["signal_symbol"], symbol=symbol,
                             campaign_id=entry_row["campaign"], receipt=entry_row["receipt"], strategy=entry_row["strategy"],
                             bar=entry_row["bar"], due=0, purpose="exit", parent=entry,
                             side="buy" if buying else "sell", qty=qty, price=price, reserved=0,
                             mapping=entry_row["mapping"], at=at)
        expires = min(2**63 - 1, at + 1000 * method["expirySeconds"]) if mode in CHASE else None
        reprices = (plan["attempts"] + int(plan["state"] == "replacing")) if plan else 0
        db.execute("""INSERT INTO monitor_exit_plans(entry,leaf,uid,expires,attempts,state,updated)
                      VALUES(?,?,?,?,?,'working',?) ON CONFLICT(entry) DO UPDATE SET
                      leaf=excluded.leaf,attempts=excluded.attempts,state='working',updated=excluded.updated""",
                   (entry, client, account["uid"], expires, reprices, at))
        db.execute("INSERT INTO monitor_exit_legs VALUES(?,?,?)", (client, entry, tif))
    engine.dispatch(db, venue, client, time_in_force=tif)
    if plan and plan["state"] == "replacing" and mode in CHASE:
        after = venue.clock()
        if after < plan["expires"]:
            renewed = min(2**63 - 1, after + 1000 * method["expirySeconds"])
            db.execute("UPDATE monitor_exit_plans SET expires=?,updated=? WHERE entry=? AND leaf=?",
                       (renewed, after, entry, client))
