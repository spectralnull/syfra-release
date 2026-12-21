"""Recover fill-derived 3R exits and attribute native protection fills to their sweep entry."""
from decimal import ROUND_CEILING, ROUND_FLOOR

from .store import ExecutionError, fills_through, money

MODE = "sweep_wick_3r"


class ProtectionPending(ExecutionError):
    """The original entry was already dispatched. Resume protection in reconciliation."""


def target_price(entry, stop, buying, tick=None):
    entry = money(entry, positive=True)
    stop = money(stop, positive=True)
    risk = entry - stop if buying else stop - entry
    target = entry + 3 * risk if buying else entry - 3 * risk
    if risk <= 0 or target <= 0:
        raise ExecutionError("Sweep stop or 3R target is invalid at the entry price.")
    if tick is None:
        return target
    tick = money(tick, positive=True)
    target = (target / tick).to_integral_value(rounding=ROUND_CEILING if buying else ROUND_FLOOR) * tick
    if target <= 0:
        raise ExecutionError("Sweep 3R target is below the minimum tick.")
    return target


def is_native_protection(order, symbol, buying, stop, target):
    expected = {"StopLoss": stop, "TakeProfit": target}.get(order.get("stopOrderType"))
    return (expected is not None and order["symbol"] == symbol and str(order.get("positionIdx")) == "0"
            and order.get("reduceOnly") is True and order.get("triggerBy") == "LastPrice"
            and order.get("side") == ("sell" if buying else "buy")
            and money(order.get("triggerPrice"), positive=True) == expected)


def entry_leaf(db, entry):
    """A replacement with fills owns the native stop. The strategy lot keeps its root ID."""
    return db.execute("""SELECT o.* FROM orders o WHERE o.client_id=coalesce(
        (SELECT leaf FROM monitor_chase_plans WHERE root=?),?)""", (entry, entry)).fetchone()


def managed_targets(db, entry):
    return db.execute("""SELECT o.* FROM monitor_exit_legs l JOIN orders o USING(client_id)
                         WHERE l.entry=?""", (entry,)).fetchall()


def service_target(db, account, venue, root, pos, target, mode, at):
    from . import monitor_methods

    # Keep a resting limit at the economic target. Market, IOC and the Chase clock
    # activate on a confirmed LAST crossing. A restarted worker resumes the same leg.
    started = db.execute("SELECT 1 FROM monitor_exit_plans WHERE entry=?", (root["client_id"],)).fetchone()
    if not started and mode != "limit_gtc":
        last = venue.sweep_last_price(pos["symbol"])
        if (pos["net"] > 0 and last < target) or (pos["net"] < 0 and last > target):
            return
    monitor_methods.exit_position(db, account["id"], root, venue, abs(pos["net"]), pos["net"] < 0,
                                  at, target_bound=target)


def cancel_resting_target(db, venue, order):
    from .order_identity import cancel_order, read_order

    info = read_order(db, venue, order)
    if info and info["status"] in ("open", "partial"):
        if (info.get("reduceOnly") is not True or str(info.get("orderType")).upper() != "LIMIT"
                or info.get("timeInForce") != "GTC"):
            raise ExecutionError("Awaiting confirmed identity of the reduce-only target.", 409)
        cancel_order(venue, order["symbol"], order["client_id"], str(info["orderId"]))


def retire_managed_targets(db, account, snap, venue, positions, pending):
    """Retire resting orders after a confirmed close, including an unfilled bracket entry balance."""
    from .order_identity import cancel_order, read_order
    from .store import dispatch_lock

    if not account["uid"] or snap.get("accountId") != account["uid"] or snap.get("oneWay") is not True:
        return
    open_symbols = {p["symbol"] for p in snap["positions"]}
    for order in pending:
        if order["purpose"] == "entry" and order["price"] is not None:
            entry = order["parent"] or order["client_id"]
            stopped = db.execute("""SELECT 1 FROM monitor_order_methods m JOIN sweep_brackets b USING(entry)
                                    JOIN external_close_fills f ON f.entry_id=b.entry
                                    WHERE m.entry=? AND f.account=? AND f.symbol=? LIMIT 1""",
                                 (entry, account["id"], order["symbol"])).fetchone()
            if stopped:
                with dispatch_lock(db, account["id"]):
                    native = read_order(db, venue, order)
                    if native and native["status"] in ("open", "partial"):
                        cancel_order(venue, order["symbol"], order["client_id"], str(native["orderId"]))
            continue
        entry = order["parent"]
        if (not entry or entry in positions or order["symbol"] in open_symbols
                or order["purpose"] != "exit" or order["price"] is None):
            continue
        target = db.execute("""SELECT 1 FROM monitor_exit_legs WHERE client_id=? AND tif='GTC'""", (order["client_id"],)).fetchone()
        if target:
            with dispatch_lock(db, account["id"]):
                cancel_resting_target(db, venue, order)


def protect(db, account, snap, venue, bracket, pos, actual, pending, at):
    if account["venue"] == "bingx":
        from . import bingx_sweep
        return bingx_sweep.protect(db, account, snap, venue, bracket, pos, actual, pending, at)
    from .store import dispatch_lock

    with dispatch_lock(db, account["id"]):
        return _protect_bybit(db, account, snap, venue, bracket, pos, actual, pending, at)


def _protect_bybit(db, account, snap, venue, bracket, pos, actual, pending, at):
    from .engine import FINAL, account_for, reduce_position
    from .external_closes import require_sweep_ownership
    from .monitor_methods import for_entry

    entry, symbol, net = bracket["entry"], pos["symbol"], pos["net"]
    buying = pos["side"] == "buy"
    stop, tick = money(bracket["stop"], positive=True), money(bracket["tick"], positive=True)
    policy = for_entry(db, entry)
    managed_target = policy and policy["exit"]["mode"] != "market"
    targets = managed_targets(db, entry) if managed_target else []
    clients = {o["client_id"] for o in targets}
    leaf = entry_leaf(db, entry)
    clients.add(leaf["client_id"])
    current = account_for(db, account["id"])
    if (current["mode"] not in ("live", "draining") or current["uid"] != snap.get("accountId")
            or current["uid"] != account["uid"] or current["env"] != account["env"]):
        raise ExecutionError("Bybit sweep account identity or admission changed.", 409)
    if (account["venue"] != "bybit" or snap.get("oneWay") is not True or actual.get(symbol) != net or
            ((net > 0) != buying) or any(o["symbol"] == symbol and o["client_id"] not in clients for o in pending)):
        raise ExecutionError("Bybit sweep protection awaiting exclusive position reconciliation.", 409)
    require_sweep_ownership(db, account["id"], symbol, entry, snap.get("positionSnapshotMs"))
    position = next(p for p in snap["positions"] if p["symbol"] == symbol)
    root = db.execute("SELECT * FROM orders WHERE client_id=?", (entry,)).fetchone()
    if (policy and leaf["status"] == "partial" and money(leaf["filled"]) == pos["entry_qty"]
            and money(position.get("stopLoss") or "0") == stop and not money(position.get("takeProfit") or "0")
            and all(o["symbol"] != symbol or str(o.get("orderId")) == leaf["venue_id"]
                    or is_native_protection(o, symbol, buying, stop, None) for o in snap["openOrders"])):
        return  # Remaining entry rests under the same attached full-position stop.
    if leaf["status"] not in FINAL or money(leaf["filled"]) != pos["entry_qty"]:
        # Full stop was attached to order/create, including for partial IOC fills.
        raise ExecutionError("Bybit sweep entry awaiting final fills for its 3R target.", 409)
    if abs(net) > pos["entry_qty"] or not pos["entry_qty"]:
        raise ExecutionError("Unexpected sweep position quantity.", 409)
    average = pos["entry_value"] / pos["entry_qty"]
    if abs(money(position.get("avgEntryPrice"), positive=True) - average) >= tick:
        raise ExecutionError("Bybit position average differs from attributed sweep fills.", 409)
    target = None
    try:
        target = target_price(average, stop, buying, tick)
    except ExecutionError:
        pass  # A price-improved fill can land beyond its own stop; flatten only the attributed lot.
    if bracket["target"] is not None and target != money(bracket["target"], positive=True):
        raise ExecutionError("Bybit sweep target conflicts with the stored fill-derived target.", 409)
    if target is not None and bracket["target"] is None:
        db.execute("UPDATE sweep_brackets SET target=? WHERE entry=?", (str(target), entry))
    native_stop = money(position.get("stopLoss") or "0")
    native_target = money(position.get("takeProfit") or "0")
    native_ids = {o["venue_id"] for o in targets if o["venue_id"]}
    open_orders = [o for o in snap["openOrders"] if o["symbol"] == symbol and str(o.get("orderId")) not in native_ids]
    if (native_stop not in (0, stop) or native_target not in ((0,) if managed_target else (0, target)) or any(
        not is_native_protection(o, symbol, buying, stop, target) for o in open_orders
    )):
        raise ExecutionError("Conflicting Bybit orders or TP/SL on the sweep position.", 409)
    if managed_target and target is not None:
        if native_stop == stop:
            db.execute("UPDATE sweep_brackets SET confirmed=coalesce(confirmed,?) WHERE entry=?", (at, entry))
            return service_target(db, account, venue, root, pos, target, policy["exit"]["mode"], at)
        for row in targets:
            if row["status"] not in FINAL:
                cancel_resting_target(db, venue, row)
                raise ProtectionPending("Awaiting target cancellation to restore Bybit sweep protection.", 409)
        last = venue.sweep_last_price(symbol)
        if (buying and last > stop) or (not buying and last < stop):
            venue.set_sweep_bracket(symbol, stop, None)
            raise ProtectionPending("Awaiting confirmation of the Bybit sweep stop.", 409)
    if target is not None and (native_stop, native_target) == (stop, target):
        if bracket["confirmed"] is None:
            db.execute("UPDATE sweep_brackets SET confirmed=? WHERE entry=?", (at, entry))
        return
    db.execute("UPDATE sweep_brackets SET confirmed=NULL WHERE entry=?", (entry,))
    if target is not None and not managed_target:
        last = venue.sweep_last_price(symbol)
        inside = stop < last < target if buying else target < last < stop
        if inside:
            # Replace both legs in one native call to keep their full-position binding.
            venue.set_sweep_bracket(symbol, stop, target)
            raise ProtectionPending("Awaiting Bybit confirmation of the fill-derived sweep TP/SL.", 409)
    # The exact market level has already been reached or the fill made 1R invalid.
    # Existing native legs are strictly reduce-only; Bybit retires them on flat.
    # The other native orders were all identity-checked above.
    own_snapshot = {**snap, "openOrders": [o for o in snap["openOrders"] if o["symbol"] != symbol]}
    reduce_position(db, account["id"], own_snapshot, venue, entry, pos, actual, pending, at)
    raise ProtectionPending("Bybit sweep level crossed before bracket confirmation. Awaiting reduce-only exit.", 409)


def link_exits(db, account, snap, venue, snapshot_start, through):
    """Identify native SL/TP executions, including partials and same-ms entry/exit."""
    from .engine import FINAL, attributed, confirmed_positions
    from .store import transaction

    if (account["venue"] not in ("bybit", "bingx") or not account["uid"] or account["uid"] != snap.get("accountId")
            or snap.get("oneWay") is not True or snapshot_start > through):
        return
    ident = account["id"]
    actual = confirmed_positions(snap)
    positions = attributed(db, ident)
    for entry, pos in positions.items():
        symbol, net = pos["symbol"], pos["net"]
        difference = net - actual.get(symbol, 0)
        if not difference or net * difference <= 0 or abs(difference) > abs(net):
            continue
        bracket = db.execute("""SELECT b.*,o.status,o.filled FROM sweep_brackets b JOIN orders o ON o.client_id=b.entry
                                WHERE b.entry=?""", (entry,)).fetchone()
        if not bracket:
            continue
        leaf = entry_leaf(db, entry)
        if leaf["status"] not in (*FINAL, "partial") or money(leaf["filled"]) != pos["entry_qty"]:
            continue
        if sum(p["symbol"] == symbol for p in positions.values()) != 1:
            continue
        if fills_through(db, ident, symbol) < through:
            continue
        first = db.execute("""SELECT min(f.time) FROM orders o JOIN fills f ON o.account=f.account AND o.symbol=f.symbol
                              AND o.venue_id=f.order_id WHERE coalesce(o.parent,o.client_id)=? AND o.purpose='entry'""", (entry,)).fetchone()[0]
        evidence = list(db.execute(
            """SELECT f.id,f.order_id,f.time,json_extract(f.payload,'$.side') AS side,
                      json_extract(f.payload,'$.qty') AS qty,o.client_id,o.parent,x.entry_id
               FROM fills f LEFT JOIN orders o ON o.account=f.account AND o.symbol=f.symbol AND o.venue_id=f.order_id
               LEFT JOIN external_close_fills x ON x.account=f.account AND x.symbol=f.symbol AND x.fill_id=f.id
               WHERE f.account=? AND f.symbol=? AND f.time>=?""", (ident, symbol, first)))
        buying = pos["side"] == "buy"
        closing = []
        for fill in evidence:
            if fill["time"] > snapshot_start:
                break
            if fill["entry_id"] == entry or fill["client_id"] == entry or fill["parent"] == entry:
                continue
            if fill["entry_id"] or fill["client_id"] or fill["side"] != ("sell" if buying else "buy"):
                break
            closing.append(fill)
        else:
            if not closing or sum(money(f["qty"], positive=True) for f in closing) != abs(difference):
                continue
            stop = money(bracket["stop"], positive=True)
            target = money(bracket["target"], positive=True) if bracket["target"] else None
            stop_order = None
            stop_evidence = None
            for native_id in {f["order_id"] for f in closing}:
                order = venue.sweep_exit_order(symbol, native_id)
                if account["venue"] == "bingx":
                    from . import bingx_sweep
                    root = leaf
                    state = bingx_sweep.state_for(db, entry)
                    if not state or not order or (stop_order and order["orderId"] != stop_order["orderId"]):
                        break
                    stop_evidence = bingx_sweep.stop_evidence(db, venue, root, state, order, stop)
                    if not stop_evidence:
                        break
                    stop_order = order
                elif not order or not is_native_protection(order, symbol, buying, stop, target):
                    break
            else:
                with transaction(db):
                    if stop_evidence == "identified":
                        bingx_sweep.bind_stop(db, entry, stop_order, bingx_sweep.position_id(stop_order.get("positionId")))
                    db.executemany("""INSERT INTO external_close_fills(account,symbol,fill_id,entry_id)
                                      VALUES(?,?,?,?)""", ((ident, symbol, f["id"], entry) for f in closing))
