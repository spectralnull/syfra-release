"""Release only expired, never-acknowledged BingX Monitor market entries.

An individual "order not found" is not evidence of absence. Keep the original
receipt, cursor and subscription. Never send or cancel anything here.
"""
from decimal import Decimal
import time

from execution.engine import active_orders, attributed
from execution.store import ExecutionError, check_request, dispatch_lock, transaction

GRACE_MS = 90_000
RELEASED = "Expired entry reservation released locally after empty BingX order and fill history."
_next_check = {}


def require(ok):
    if not ok:
        raise ExecutionError("Reserva mantida. A ausência de execução não foi confirmada.", 409)


def pending_entry(db, account):
    """Only the original, unfilled market entry can be eligible. Never a closing order."""
    if not account or account["venue"] != "bingx" or account["mode"] not in ("live", "draining"):
        return None
    orders = active_orders(db, account["id"])
    if len(orders) != 1:
        return None
    order = orders[0]
    if (order["purpose"] != "entry" or order["parent"] is not None or order["price"] is not None
            or order["status"] != "unknown" or order["venue_id"] is not None or Decimal(order["filled"]) != 0
            or order["campaign"] != account["campaign"]):
        return None
    method = db.execute("""SELECT signal_deadline FROM monitor_order_methods
                        WHERE entry=? AND json_extract(methods,'$.entry.mode')='market'""",
                        (order["client_id"],)).fetchone()
    if not method or not order["created"] < method[0]:
        return None
    return dict(clientId=order["client_id"], symbol=order["symbol"], eligibleAtMs=method[0]+GRACE_MS)


def _reservation(db, config, client, now, *, disarmed):
    account = config["id"]
    row = db.execute("SELECT * FROM accounts WHERE id=?", (account,)).fetchone()
    require(row and row["venue"] == config["venue"] == "bingx" and row["env"] == config["environment"]
            and row["uid"] and row["uid"] == config.get("expected_uid_sha256", row["uid"]))
    require(not disarmed or row["mode"] == "draining")
    if row["mode"] == "draining":
        for table in ("research_subscriptions", "policy_subscriptions"):
            require(not db.execute(f"SELECT 1 FROM {table} WHERE account=?", (account,)).fetchone())
    candidate = pending_entry(db, row)
    require(candidate and client == candidate["clientId"] and candidate["eligibleAtMs"] <= now)
    order = db.execute("SELECT * FROM orders WHERE account=? AND client_id=?", (account, client)).fetchone()
    require(order and not attributed(db, account) and now - 7 * 86_400_000 < order["created"] - 60_000)
    require(not db.execute("SELECT 1 FROM orders WHERE parent=?", (client,)).fetchone())
    require(not db.execute("""SELECT 1 FROM bingx_sweep_protection WHERE entry=?
                            AND (stop_id IS NOT NULL OR position_id IS NOT NULL)""", (client,)).fetchone())
    require(not db.execute("SELECT 1 FROM fills WHERE account=? AND symbol=? AND time>=?",
                           (account, order["symbol"], order["created"] - 60_000)).fetchone())
    return dict(order), row["uid"], row["mode"], candidate["eligibleAtMs"]


def _verify_absence(venue, uid, order):
    snap = venue.account([])
    require(snap["accountId"] == uid and snap["oneWay"] is True and not snap.get("positionFillHistoryPending")
            and snap["positions"] == [] and snap["openOrders"] == [])
    symbol = order["symbol"]
    require(venue.order(symbol, order["client_id"]) is None)
    start, end = order["created"] - 60_000, venue.clock()
    history = venue.call("swap/v2/trade/allOrders", dict(symbol=symbol, startTime=start, endTime=end, limit=500))
    require(history == {"orders": []} or history == [])
    require(venue.fills(symbol, start, end) == [])


def _reconcile(db, config, client, build_venue, *, disarmed=False, cmd=None, read_registry=None):
    account = config["id"]
    venue = build_venue(config, allow_writes=False)
    require(venue.allow_writes is False)

    def current():
        return _reservation(db, config, client, venue.clock(), disarmed=disarmed)

    original = current()
    order, uid, _, _ = original
    _verify_absence(venue, uid, order)
    # Do not hold a write transaction or block disarm while waiting on the network.
    require(current() == original)
    _verify_absence(venue, uid, order)
    with dispatch_lock(db, account), transaction(db):
        if cmd is not None:
            digest = check_request(db, cmd)
            if not digest:
                return
        if read_registry:
            require(read_registry().get(account) == config)
        require(current() == original)
        changed = db.execute("""UPDATE orders SET status='rejected' WHERE account=? AND client_id=?
                              AND status='unknown' AND venue_id IS NULL""", (account, client))
        require(changed.rowcount == 1)
        result = db.execute("""UPDATE decisions SET reason=? WHERE account=? AND receipt=?
                             AND reason='entry reserved'""", (RELEASED, account, order["receipt"]))
        require(result.rowcount == 1)
        if cmd is not None:
            db.execute("INSERT INTO commands VALUES(?,?)", (cmd["requestId"], digest))
        db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")


def reconcile_disarmed_entry(db, config, client, *, build_venue):
    _reconcile(db, config, client, build_venue, disarmed=True)


def recover_command(db, configs, cmd, build_venue, read_registry):
    require(set(cmd) == {"action", "expectedRevision", "requestId", "accountId", "clientId"})
    if not check_request(db, cmd):
        return
    config = configs.get(cmd["accountId"])
    require(config and config["id"] == cmd["accountId"])
    _reconcile(db, config, cmd["clientId"], build_venue, cmd=cmd, read_registry=read_registry)


def recover_pending(db, account, config, build_venue, now):
    """Try only after normal reconciliation has serviced exits. Never replay a POST."""
    candidate = pending_entry(db, account)
    if not candidate or now < candidate["eligibleAtMs"]:
        return False
    clock = time.monotonic()
    key = account["id"]
    client = candidate["clientId"]
    previous, until = _next_check.get(key, (None, 0))
    if previous == client and clock < until:
        return False
    _next_check[key] = (client, clock + 60)
    try:
        _reconcile(db, config, client, build_venue)
    except ExecutionError:
        return False
    _next_check.pop(key, None)
    return True
