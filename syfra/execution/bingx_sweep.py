"""Reconcile a BingX entry's attached SL and its fill-priced, reduce-only GTC target."""
from .external_closes import require_sweep_ownership
from .order_identity import cancel_order, read_order
from .store import ExecutionError, dispatch_lock, money, transaction
from .sweep_bracket import ProtectionPending, cancel_resting_target, entry_leaf, managed_targets, service_target, target_price


def reserve_target(db, account, entry, pos, price, qty, at):
    """Reserve the next target leg inside the caller's transaction, before any POST."""
    from .engine import client_id, reserve_order

    leg = db.execute("SELECT coalesce(max(leg),0)+1 FROM bingx_sweep_targets WHERE entry=?", (entry,)).fetchone()[0]
    client = client_id(entry, "bingx-sweep-tp", leg)
    reserve_order(db, client=client, account=account["id"], signal_symbol=pos["signal_symbol"], symbol=pos["symbol"],
                  campaign_id=pos["campaign"], receipt=pos["receipt"], strategy=pos["strategy"], bar=pos["bar"],
                  due=0, purpose="exit", parent=entry, side="sell" if pos["side"] == "buy" else "buy",
                  qty=qty, price=price, reserved=0, mapping=pos["mapping"], at=at)
    db.execute("INSERT INTO bingx_sweep_targets VALUES(?,?,?)", (entry, client, leg))
    return client


def state_for(db, entry):
    return db.execute("SELECT * FROM bingx_sweep_protection WHERE entry=?", (entry,)).fetchone()


def target_orders(db, entry):
    return db.execute("""SELECT o.* FROM bingx_sweep_targets t JOIN orders o USING(client_id)
                         WHERE t.entry=? ORDER BY t.leg DESC""", (entry,)).fetchall()


def require_contract(venue, pos):
    instrument = venue.exit_instrument(pos["symbol"], pos["mapping"])
    if (not instrument["canClose"] or instrument["symbol"] != pos["symbol"]
            or str(instrument["version"]) != pos["mapping"]):
        raise ExecutionError("BingX sweep contract mapping or closing permissions changed.", 409)


def native_stop(order, root, stop):
    if not order:
        return False
    return (order.get("symbol") == root["symbol"] and order.get("side") == ("sell" if root["side"] == "buy" else "buy")
            and order.get("orderType") == "STOP_MARKET" and order.get("positionSide") == "BOTH"
            and order.get("workingType") == "CONTRACT_PRICE"
            and (order.get("reduceOnly") is True or order.get("closePosition") is True)
            and order.get("stopPrice") is not None and money(order["stopPrice"], positive=True) == stop)


def position_id(raw):
    value = str(raw or "")
    return value if value and value != "0" else None


def stop_evidence(db, venue, root, state, order, stop, pos_id=None):
    """The venue can generate a child ID. Never adopt a lookalike from another position."""
    if not native_stop(order, root, stop):
        return None
    native_id = str(order["orderId"])
    if state["stop_id"]:
        return "identified" if native_id == state["stop_id"] else None
    info = read_order(db, venue, root)
    if not info:
        return None
    attachment = info.get("stopLoss") or {}
    if not isinstance(attachment, dict) or money(attachment.get("stopPrice") or "0") != stop:
        return None
    attached_id = attachment.get("orderId") or attachment.get("orderID")
    if attached_id:
        return "identified" if str(attached_id) == native_id else None
    # BingX can omit a child ID on the parent. Require the attached stop, same native position
    # identity, side and trigger, and an order created during this entry's lifetime.
    root_pos = position_id(info.get("positionId"))
    pos_id = position_id(pos_id) or state["position_id"] or root_pos
    child_pos = position_id(order.get("positionId"))
    if (order.get("clientId") not in (None, "", root["client_id"]) or root_pos not in (None, pos_id)
            or child_pos is not None and pos_id is not None and child_pos != pos_id
            or order.get("createdMs") is None or order["createdMs"] < (info.get("createdMs") or root["created"])):
        return None
    if order.get("clientId") == root["client_id"]:
        return "identified"
    # Even an exact position ID is shared with any manual protection on that position.
    # It can establish coverage but cannot establish a right to cancel this order.
    return "coverage"


def belongs(db, venue, root, state, order, stop, pos_id=None):
    return stop_evidence(db, venue, root, state, order, stop, pos_id) == "identified"


def bind_stop(db, entry, order, pos_id):
    changed = db.execute("""UPDATE bingx_sweep_protection SET stop_id=?,position_id=coalesce(position_id,?),
                            missing_since=NULL WHERE entry=? AND (stop_id IS NULL OR stop_id=?)
                            AND (position_id IS NULL OR ? IS NULL OR position_id=?)""",
                         (str(order["orderId"]), pos_id, entry, str(order["orderId"]), pos_id, pos_id))
    if not changed.rowcount:
        raise ExecutionError("Conflicting BingX sweep position or stop identity.", 409)


def _registered(db, account):
    from .engine import account_for

    current = account_for(db, account["id"])
    if (current["mode"] not in ("live", "draining") or current["uid"] != account["uid"]
            or current["env"] != account["env"] or current["venue"] != "bingx"):
        raise ExecutionError("BingX sweep account identity or mode changed.", 409)


def protect(db, account, snap, venue, bracket, pos, actual, pending, at):
    with dispatch_lock(db, account["id"]):
        _registered(db, account)
        _protect(db, account, snap, venue, bracket, pos, actual, pending, at)


def _protect(db, account, snap, venue, bracket, pos, actual, pending, at):
    from . import bingx_protection, engine, monitor_methods

    entry, sym, net = bracket["entry"], pos["symbol"], pos["net"]
    state = state_for(db, entry)
    if not state or state["retired"] is not None:
        raise ExecutionError("Missing active BingX sweep protection record.", 409)
    if (not account["uid"] or snap.get("accountId") != account["uid"] or snap.get("oneWay") is not True
            or actual.get(sym) != net or ((net > 0) != (pos["side"] == "buy"))):
        raise ExecutionError("BingX sweep awaiting exclusive position reconciliation.", 409)
    require_sweep_ownership(db, account["id"], sym, entry, snap.get("positionSnapshotMs"))
    root = db.execute("SELECT * FROM orders WHERE client_id=?", (entry,)).fetchone()
    leaf = entry_leaf(db, entry)
    methods = monitor_methods.for_entry(db, entry)
    custom_legs = managed_targets(db, entry) if methods else []
    position = next(p for p in snap["positions"] if p["symbol"] == sym)
    pid = position_id(position.get("positionId"))
    if state["position_id"] and pid != state["position_id"]:
        raise ExecutionError("BingX sweep position identity changed.", 409)
    legs = target_orders(db, entry)
    known = {o["client_id"] for o in (*legs, *custom_legs, leaf)}
    if any(r["symbol"] == sym and r["client_id"] != entry and r["client_id"] not in known for r in pending):
        raise ProtectionPending("Awaiting reconciliation of the pending BingX position order.", 409)
    owned = {r["venue_id"] for r in (*legs, *custom_legs, root, leaf) if r["venue_id"]}
    others = [o for o in snap["openOrders"] if o["symbol"] == sym and str(o["orderId"]) not in owned]
    stop = money(bracket["stop"], positive=True)
    stop_order = None
    if others:
        evidence = stop_evidence(db, venue, leaf, state, others[0], stop, pid) if len(others) == 1 else None
        if not evidence:
            raise ExecutionError("Conflicting BingX sweep stop or unrecognized order on the contract.", 409)
        stop_order = others[0]
        if stop_order.get("closePosition") is not True and (
                money(stop_order["quantity"]) - money(stop_order["filledQty"]) < abs(net)):
            raise ExecutionError("The BingX attached sweep stop does not cover the reconciled quantity.", 409)
        if evidence == "identified":
            bind_stop(db, entry, stop_order, pid)
        else:
            db.execute("UPDATE bingx_sweep_protection SET missing_since=NULL WHERE entry=?", (entry,))
    if methods and stop_order and leaf["status"] == "partial" and money(leaf["filled"]) == pos["entry_qty"]:
        return  # Stop coverage was verified above for the entire reconciled exposure.
    if leaf["status"] not in engine.FINAL or money(leaf["filled"]) != pos["entry_qty"]:
        raise ProtectionPending("BingX sweep awaiting final entry fills for the 3R target.", 409)
    tick = money(bracket["tick"], positive=True)
    average = pos["entry_value"] / pos["entry_qty"]
    if abs(net) > pos["entry_qty"] or abs(money(position.get("avgEntryPrice"), positive=True) - average) >= tick:
        raise ExecutionError("BingX sweep fills differ from the reconciled position.", 409)
    protection = methods.get("protection") if methods else None
    try:
        if protection:
            atr, leverage = bingx_protection.entry_context(db, entry)
            target = bingx_protection.target_price(protection["target"], average, stop, atr, leverage, tick, net > 0)
        else:
            target = target_price(average, stop, net > 0, tick)
    except ExecutionError:
        target = None
    if bracket["target"] is not None and money(bracket["target"], positive=True) != target:
        raise ExecutionError("BingX sweep target conflicts with the stored fill-derived target.", 409)
    if target is not None and bracket["target"] is None:
        db.execute("UPDATE sweep_brackets SET target=? WHERE entry=?", (str(target), entry))
    if stop_order is None or target is None:
        db.execute("UPDATE sweep_brackets SET confirmed=NULL WHERE entry=?", (entry,))
        # After an entry ACK, the conditional order may appear in a later account snapshot.
        if target is not None and state["missing_since"] is None:
            db.execute("UPDATE bingx_sweep_protection SET missing_since=? WHERE entry=?", (at, entry))
            raise ProtectionPending("Awaiting BingX confirmation of the attached sweep stop.", 409)
        if target is not None and at - state["missing_since"] < 5000:
            raise ProtectionPending("Awaiting BingX confirmation of the attached sweep stop.", 409)
        active = [o for o in (*legs, *custom_legs) if o["status"] not in engine.FINAL]
        if active:
            for order in active:
                if order in custom_legs:
                    cancel_resting_target(db, venue, order)
                else:
                    cancel_target(db, venue, order)
            raise ProtectionPending("BingX protective exit awaiting target cancellation.", 409)
        clean = {**snap, "openOrders": [o for o in snap["openOrders"] if o is not stop_order]}
        engine.reduce_position(db, account["id"], clean, venue, entry, pos, actual, pending, at)
        raise ProtectionPending("BingX sweep stop unavailable or invalid at the fill. Awaiting reduce-only exit.", 409)
    if methods:
        db.execute("UPDATE sweep_brackets SET confirmed=coalesce(confirmed,?) WHERE entry=?", (at, entry))
        return service_target(db, account, venue, root, pos, target, methods["exit"]["mode"], at)
    if legs:
        order = legs[0]
        receipt = None
        if order["status"] in ("dispatching", "unknown", "awaiting-fills"):
            raise ProtectionPending("Awaiting BingX sweep target and fill reconciliation.", 409)
        if order["status"] not in engine.FINAL:
            receipt = read_order(db, venue, order, open_orders=snap["openOrders"])
            if (not receipt or receipt.get("reduceOnly") is not True or receipt.get("orderType") != "LIMIT"
                    or receipt.get("timeInForce") != "GTC" or money(receipt.get("price"), positive=True) != money(order["price"])):
                raise ExecutionError("Unconfirmed size, price or reduce-only flags on the BingX 3R target.", 409)
            if money(order["qty"]) - money(order["filled"]) != abs(net):
                cancel_target(db, venue, order)
                raise ProtectionPending("Adjusting the BingX target to the confirmed remaining position.", 409)
            db.execute("UPDATE sweep_brackets SET confirmed=coalesce(confirmed,?) WHERE entry=?", (at, entry))
        if state["exit_mode"] == "gtc_chase":
            from .bingx_exit_chase import follow

            if follow(db, account, snap, venue, bracket, pos, order, target, at, native=receipt):
                return
        if order["status"] not in engine.FINAL:
            return
        if order["status"] == "rejected":
            raise ExecutionError("BingX rejected the 3R target. The native stop remains on the position.", 409)
        if order["status"] == "filled":
            raise ExecutionError("BingX filled the 3R target. Awaiting a consistent net position.", 409)
    require_contract(venue, pos)
    with transaction(db):
        client = reserve_target(db, account, entry, pos, target, abs(net), at)
    engine.dispatch(db, venue, client, time_in_force="GTC")
    raise ProtectionPending("Awaiting BingX confirmation of the fill-derived 3R target.", 409)


def cancel_target(db, venue, order):
    native = read_order(db, venue, order)
    if native and native["status"] in ("partial", "open"):
        if native.get("reduceOnly") is not True or native.get("orderType") != "LIMIT":
            raise ExecutionError("Conflicting identity on the BingX sweep target.", 409)
        cancel_order(venue, order["symbol"], order["client_id"], str(native["orderId"]))


def retire_flat(db, account, snap, venue, positions, pending, at):
    """Retire residual legs after all confirmed fills have reconciled their entry to flat."""
    from .engine import FINAL, safe_error

    if snap.get("oneWay") is not True or snap.get("accountId") != account["uid"]:
        return
    entries = list(db.execute("""SELECT s.*,o.symbol,o.status,o.filled,o.side,o.created,o.client_id,
                                 b.stop FROM bingx_sweep_protection s JOIN orders o ON o.client_id=s.entry
                                 JOIN sweep_brackets b USING(entry)
                                 WHERE o.account=? AND s.retired IS NULL""", (account["id"],)))
    problems = []
    for state in entries:
        entry, sym = state["entry"], state["symbol"]
        chasing = db.execute("SELECT 1 FROM monitor_chase_plans WHERE root=? AND state<>'done'", (entry,)).fetchone()
        if entry in positions or state["status"] not in FINAL or chasing:
            continue
        try:
            with dispatch_lock(db, account["id"]):
                _registered(db, account)
                legs = {o["client_id"] for o in target_orders(db, entry)}
                active = [o for o in pending if o["client_id"] in legs]
                for order in active:
                    cancel_target(db, venue, order)
                stop = money(state["stop"], positive=True)
                candidates = [o for o in snap["openOrders"] if o["symbol"] == sym and
                              (state["stop_id"] == str(o["orderId"]) or native_stop(o, state, stop))]
                root = entry_leaf(db, entry)
                if not state["stop_id"] and candidates:
                    matches = [o for o in candidates if belongs(db, venue, root, state, o, stop)]
                    if len(matches) != 1:
                        # The position is flat but the surviving conditional has no proven ID.
                        # Keep just this contract reserved as long as the possible sibling exists.
                        continue
                    bind_stop(db, entry, matches[0], position_id(matches[0].get("positionId")))
                    state = state_for(db, entry)
                for order in candidates:
                    if str(order["orderId"]) == state["stop_id"]:
                        if not native_stop(order, root, stop):
                            raise ExecutionError("BingX conditional order identity changed.", 409)
                        venue.cancel_by_id(sym, state["stop_id"])
                        raise ProtectionPending("Awaiting cancellation of the remaining BingX sweep stop.", 409)
                if active:
                    raise ProtectionPending("Awaiting cancellation of the remaining BingX 3R target.", 409)
                if state["stop_id"]:
                    final_stop = venue.sweep_exit_order(sym, state["stop_id"])
                    if not final_stop:
                        continue  # Release only this contract after terminal history becomes visible.
                    if not native_stop(final_stop, root, stop) or str(final_stop["orderId"]) != state["stop_id"]:
                        raise ExecutionError("BingX historical stop identity changed.", 409)
                    if final_stop["status"] in ("open", "partial"):
                        venue.cancel_by_id(sym, state["stop_id"])
                    if final_stop["status"] not in FINAL:
                        continue
                db.execute("UPDATE bingx_sweep_protection SET retired=? WHERE entry=?", (at, entry))
        except (ExecutionError, ValueError, OSError) as exc:
            problems.append(f"{sym}: {safe_error(exc)}")
    if problems:
        raise ProtectionPending(" ".join(problems), 409)
