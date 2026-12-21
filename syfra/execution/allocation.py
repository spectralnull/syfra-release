"""Account-bound, cash-backed USDT limits shared by the terminal and the live worker."""

import json
import re
from decimal import Decimal

from .account_worker import account_heartbeat, worker_feature
from .store import (BALANCE_AMOUNT_PATTERN, ExecutionError, account_binding, check_request, dispatch_lock, has_ticket_margin,
                    matches_registration, money, transaction)
from .venue_http import VenueError

D = Decimal
MISSING = "Defina a divisão de saldo Manual e Monitor em Configurações antes de operar esta conta."
MONITOR_EMPTY = "Reserve um saldo maior que zero para o Monitor em Configurações antes de iniciar a campanha."
MANUAL_EMPTY = "Reserve um saldo maior que zero para ordens manuais em Configurações."
UNKNOWN_ORIGIN = "Há exposição sem origem confirmada nesta conta. Aguarde a conciliação."


def _saved(db, account):
    if account is None or not account_binding(account) or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='balance_allocations'"
    ).fetchone():
        return None
    return db.execute(
        "SELECT manual, monitor FROM balance_allocations WHERE account=? AND binding=?",
        (account["id"], account_binding(account)),
    ).fetchone()


def require_allocation(db, account, bucket):
    return money(_limits(db, account, bucket)[bucket])


def _limits(db, account, bucket):
    limits = _saved(db, account)
    if limits is None:
        raise ExecutionError(MISSING, 409)
    if not money(limits[bucket]):
        raise ExecutionError(MONITOR_EMPTY if bucket == "monitor" else MANUAL_EMPTY, 409)
    return limits


def _has_monitor_margin(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_margin_entries'").fetchone() is not None


def margin_account(db, ident, venue, symbols=(), *, reconcile=False):
    """Include resting leveraged entries when refreshing each contract's margin settings."""
    tracked = set()
    if has_ticket_margin(db):
        tracked = {r[0] for r in db.execute(
            """SELECT DISTINCT o.symbol FROM orders o JOIN manual_tickets t
               ON t.client_id=o.client_id AND t.account=o.account
               WHERE o.account=? AND t.margin_usdt IS NOT NULL AND o.purpose='entry'
               AND o.status NOT IN ('filled','cancelled','rejected')""", (ident,),
        )}
    if _has_monitor_margin(db):
        tracked.update(r[0] for r in db.execute(
            """SELECT DISTINCT o.symbol FROM orders o JOIN monitor_margin_entries m USING(client_id)
               WHERE o.account=? AND o.status NOT IN ('filled','cancelled','rejected')""", (ident,),
        ))
    if not tracked:
        return venue.account(list(symbols))
    requested = set(symbols)
    try:
        return venue.account(sorted(requested | tracked))
    except (VenueError, OSError):
        if not reconcile:
            raise
        # A retired contract or an unavailable leverage read must not stop the
        # account-wide order/position lookup used to cancel or reduce exposure.
        snap = venue.account(sorted(requested - tracked))
        return {**snap, "unverifiedOrderLeverage": sorted(tracked)}


def _margin_entries(db, ident, entries):
    if not entries:
        return {}
    params = ident, json.dumps(list(entries))
    found = {}
    if has_ticket_margin(db):
        found.update((r["client_id"], r) for r in db.execute(
            """SELECT t.client_id,t.notional,t.leverage,t.fee_rate,o.qty,o.reserved,t.side,o.symbol
               FROM manual_tickets t JOIN orders o ON t.client_id=o.client_id AND t.account=o.account
               WHERE t.account=? AND t.margin_usdt IS NOT NULL AND t.action='open'
               AND t.client_id IN (SELECT value FROM json_each(?))""", params))
    if _has_monitor_margin(db):
        found.update((r["client_id"], r) for r in db.execute(
            """SELECT m.client_id,m.notional,m.leverage,m.fee_rate,o.qty,o.reserved,o.symbol,
                      CASE o.side WHEN 'buy' THEN 'long' ELSE 'short' END AS side
               FROM monitor_margin_entries m JOIN orders o USING(client_id)
               WHERE o.account=? AND m.client_id IN (SELECT value FROM json_each(?))""", params))
    return found


def _margin_occupied(entry, quantity, snap, native, position=None):
    from .engine import configured_leverage

    ordered = money(entry["qty"], positive=True)
    price = money(entry["notional"], positive=True) / ordered
    leverage = money(entry["leverage"], positive=True)
    current = configured_leverage(snap, entry["symbol"], entry["side"])
    if native is not None and native["side"] == entry["side"] and native.get("leverage") is not None:
        observed = money(native["leverage"], positive=True)
        current = observed if current is None else min(current, observed)
    if current is None and (entry["symbol"] in snap.get("unverifiedOrderLeverage", ())
                            or any(o["clientId"] == entry["client_id"] for o in snap.get("openOrders", ()))):
        # Falling back to fully collateralized avoids treating unknown margin as free.
        current = D(1)
    if current is not None:
        # A lower multiplier consumes more margin. Increasing leverage externally
        # must not release the funds committed under the operator's original terms.
        leverage = min(leverage, current)
    confirmed_margin = D(0)
    if native is not None:
        if position is not None or entry["side"] == "short":
            price = max(price, money(native["markPrice"], positive=True))
    if position is not None:
        price = max(price, position["entry_value"] / position["entry_qty"])
        if (native is not None and native["side"] == entry["side"]
                and money(native["quantity"]) == abs(position["net"])):
            confirmed_margin = money(native.get("initialMargin") or 0) * quantity / abs(position["net"])
    fee = max(money(entry["fee_rate"]), money(snap.get("takerFee") or 0))
    notional = quantity * price
    estimated = max(confirmed_margin, notional / leverage) + 2 * fee * notional
    return max(estimated, quantity * money(entry["reserved"]) / ordered)


def exposure(db, ident, snap, *, managed=None, current=None, exclude_chase_root=None, include_chase_credit=True):
    from .engine import active_orders, attributed
    from .position_view import order_origin

    managed = attributed(db, ident) if managed is None else managed
    current = active_orders(db, ident) if current is None else current
    used = {"manual": D(0), "monitor": D(0), "unknown": D(0)}
    positions = {p["symbol"]: p for p in snap["positions"]}
    entries = {client for pos in managed.values() for client in pos["entry_fills"]}
    entries.update(o["client_id"] for o in current if o["purpose"] == "entry")
    margin = _margin_entries(db, ident, entries)
    lot_used = {}
    for root, pos in managed.items():
        native = positions.get(pos["symbol"])
        fills = pos["entry_fills"]
        origin = order_origin(pos["receipt"])
        if fills and all(client in margin for client in fills):
            lot_used[root] = sum((_margin_occupied(margin[client], abs(pos["net"]) * filled / pos["entry_qty"],
                                                   snap, native, pos) for client, filled in fills.items()), D(0))
        else:
            # Match historical cash-backed sizing as well as a higher current mark.
            mark = money(native["markPrice"], positive=True) if native is not None else D(0)
            lot_used[root] = abs(pos["net"]) * max(pos["cost"], mark)
        used[origin] += lot_used[root]
    for order in current:
        if order["purpose"] != "entry":
            continue
        qty = money(order["qty"], positive=True)
        # Filled quantity already appears in the position above. An ambiguous
        # dispatch remains fully reserved until its fills have actually arrived.
        position = managed.get(order["parent"] or order["client_id"])
        accounted = position["entry_fills"].get(order["client_id"], D(0)) if position else D(0)
        pending = max(D(0), qty - accounted)
        if order["client_id"] in margin:
            used[order_origin(order["receipt"])] += _margin_occupied(margin[order["client_id"]], pending, snap,
                                                                    positions.get(order["symbol"]))
        else:
            used[order_origin(order["receipt"])] += money(order["reserved"]) * pending / qty
    # A terminal cancel frees the remaining exchange margin before its authorized
    # replacement is reserved. Keep this capital in the Monitor's share until
    # the next leg owns it, or the plan ends. Only that plan can use this credit.
    if include_chase_credit and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_chase_plans'").fetchone():
        for row in db.execute(
            """SELECT p.root, original.reserved FROM monitor_chase_plans p
               JOIN orders original ON original.client_id=p.root
               JOIN orders leaf ON leaf.client_id=p.leaf
               WHERE original.account=? AND p.state='replacing' AND p.cancel_ack=1
                 AND leaf.status='cancelled'""", (ident,),
        ):
            if row["root"] != exclude_chase_root:
                used["monitor"] += max(D(0), money(row["reserved"]) - lot_used.get(row["root"], D(0)))
    return used


def _room(limits, bucket, used, snap, authorized=None):
    if used["unknown"]:
        return D(0)
    other = "manual" if bucket == "monitor" else "monitor"
    # A withdrawal must not let the first desk to dispatch an order spend the
    # uncommitted share of the other desk.
    protected = max(D(0), money(limits[other]) - used[other])
    # The exchange's available balance already excludes collateral locked by app trades.
    # The equity bound also covers Syfra reservations that have not reached the exchange yet.
    free = min(money(snap["available"]), money(snap["equity"]) - sum(used.values()))
    cap = money(limits[bucket])
    if authorized is not None:
        cap = min(cap, authorized)
    return max(D(0), min(cap - used[bucket], free - protected))


def bucket_room(db, account, snap, bucket, *, authorized=None, managed=None, current=None, exclude_chase_root=None):
    limits = _limits(db, account, bucket)
    used = exposure(db, account["id"], snap, managed=managed, current=current, exclude_chase_root=exclude_chase_root)
    if used["unknown"]:
        raise ExecutionError(UNKNOWN_ORIGIN, 409)
    return _room(limits, bucket, used, snap, authorized)


def project_allocation(db, account, snap):
    row = _saved(db, account)
    if row is None:
        return None
    snap = {"positions": [], "equity": "0", "available": "0", **snap}
    used = exposure(db, account["id"], snap)
    result = {}
    for bucket in ("manual", "monitor"):
        result[bucket + "Usdt"] = row[bucket]
        result[bucket + "UsedUsdt"] = format(used[bucket], "f")
        result[bucket + "AvailableUsdt"] = format(_room(row, bucket, used, snap), "f")
    return result


def allocation_worker_ready(db, config=None):
    return worker_feature(db, "allocation_worker", account_heartbeat(db, config), account=config)


def save_allocation(db, configs, cmd, venue_factory, clock):
    from .engine import active_orders, consistent, save_snapshot, verify_account

    fields = {"requestId", "expectedRevision", "action", "accountId", "manualUsdt", "monitorUsdt"}
    if set(cmd) != fields or not isinstance(cmd["accountId"], str):
        raise ExecutionError("Campos inválidos para a divisão do saldo.")
    if not check_request(db, cmd):
        return
    amounts = {}
    for bucket in ("manual", "monitor"):
        value = cmd[bucket + "Usdt"]
        if not isinstance(value, str) or not re.fullmatch(BALANCE_AMOUNT_PATTERN, value):
            raise ExecutionError("Informe valores de saldo em USDT, maiores ou iguais a zero.")
        amounts[bucket] = money(value)
    ident = cmd["accountId"]
    with dispatch_lock(db, ident):
        if not check_request(db, cmd):
            return
        account = db.execute("SELECT * FROM accounts WHERE id=?", (ident,)).fetchone()
        if account is None or not matches_registration(account, configs.get(ident)) or not account["uid"]:
            raise ExecutionError("Conecte e verifique a conta selecionada antes de dividir o saldo.", 409)
        venue = venue_factory(configs[ident], allow_writes=False)
        snap = margin_account(db, ident, venue)
        verify_account(account, snap)
        with transaction(db):
            digest = check_request(db, cmd)
            if not digest:
                return
            config = configs[ident]
            heartbeat = account_heartbeat(db, config)
            if (account["mode"] == "live" and heartbeat and 0 <= clock() - heartbeat < 120000
                    and not allocation_worker_ready(db, config)):
                raise ExecutionError("Recarregue o executor ativo para aplicar a divisão do saldo.", 409)
            consistent(db, ident, snap, allow_external=True)
            current = active_orders(db, ident)
            if any(order["status"] in ("dispatching", "unknown", "awaiting-fills") for order in current):
                raise ExecutionError("Aguarde a conciliação da ordem pendente antes de dividir o saldo.", 409)
            used = exposure(db, ident, snap, current=current)
            if used["unknown"]:
                raise ExecutionError(UNKNOWN_ORIGIN, 409)
            total = sum(amounts.values())
            if total > money(snap["equity"]) or total - sum(used.values()) > money(snap["available"]):
                raise ExecutionError("A divisão supera o patrimônio ou a margem disponível confirmada da conta.", 409)
            if any(amounts[k] < used[k] for k in amounts):
                raise ExecutionError("Cada saldo deve cobrir as posições e ordens pendentes da sua origem.", 409)
            db.execute("""INSERT INTO balance_allocations(account,binding,manual,monitor) VALUES(?,?,?,?)
                          ON CONFLICT(account) DO UPDATE SET binding=excluded.binding,manual=excluded.manual,
                          monitor=excluded.monitor""",
                       (ident, account_binding(account), str(amounts["manual"]), str(amounts["monitor"])))
            save_snapshot(db, ident, snap, None)
            db.execute("INSERT INTO commands VALUES(?,?)", (cmd["requestId"], digest))
            db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")


def campaign_unsettled(db, ident):
    """Manual tickets have their own closing workflow; legacy signal tests keep scheduled exits."""
    from .engine import active_orders, attributed
    from .monitor_chase import pending

    if pending(db, ident) or any(not p["receipt"].startswith("manual:")
                                 for p in [*active_orders(db, ident), *attributed(db, ident).values()]):
        return True
    # A final fill can arrive before the exchange retires its sibling stop.
    # Keep running exit reconciliation if the operator disarms during that gap.
    return db.execute("""SELECT 1 FROM bingx_sweep_protection s JOIN orders o ON o.client_id=s.entry
                         WHERE o.account=? AND s.retired IS NULL LIMIT 1""", (ident,)).fetchone() is not None
