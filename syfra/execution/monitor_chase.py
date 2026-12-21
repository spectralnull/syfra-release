"""Durable, signal-scoped Monitor GTC entries. No manual ticket enters this path."""

import json
import time
from decimal import Decimal, ROUND_DOWN, ROUND_UP

from . import engine, monitor_methods
from .allocation import bucket_room, exposure, margin_account, require_allocation
from .bingx_diagnostics import STREAM_CHANGED
from .campaign_policy import bound_selection
from .order_identity import cancel_order, read_order
from .store import ExecutionError, SignalOutboxBusy, campaign, dispatch_lock, money, producer, transaction
from .venue_http import VenueError

MODE = "passive_gtc_chase"
CANCEL_LEAD_MS = 2500
REPRICE_MS = 2000
FIRST_REPRICE_MS = 1050
RETRY_CANCEL_MS = 750
EXPIRED = "Prazo de entrada encerrando. Cancelamento do saldo solicitado."
PARTIAL = "Fill parcial confirmado. Chase encerrado e cancelamento do saldo solicitado."
PARTIAL_CLOSED = "Fill parcial confirmado. Saldo cancelado e Chase encerrado."
CHANGED = "Autorização ou seleção da campanha mudou. Cancelamento do Chase solicitado."

PLAN = """SELECT p.*,o.client_id,o.account,o.symbol,o.signal_symbol,o.bar,o.side,o.status,o.qty,o.price,
    o.filled,o.venue_id,o.campaign,o.receipt,o.due,o.strategy,o.mapping,
    original.qty AS original_qty, original.reserved AS original_reserve, a.venue,
    m.methods, m.signal_deadline, b.entry AS bracket_entry, (SELECT count(*)-1 FROM monitor_chase_legs l WHERE l.root=p.root) AS attempts
    FROM monitor_chase_plans p JOIN orders o ON o.client_id=p.leaf
    JOIN orders original ON original.client_id=p.root JOIN accounts a ON a.id=o.account
    LEFT JOIN monitor_order_methods m ON m.entry=p.root LEFT JOIN sweep_brackets b ON b.entry=p.root"""


def pending_symbols(db, ident):
    return {r[0] for r in db.execute("""SELECT o.symbol FROM monitor_chase_plans p
        JOIN orders o ON o.client_id=p.root WHERE o.account=? AND p.state<>'done'""", (ident,))}


def pending(db, ident):
    return bool(pending_symbols(db, ident))


def require_time(expires, at, *, lead=CANCEL_LEAD_MS):
    if at >= expires - lead:
        raise ExecutionError("Prazo restante insuficiente para abrir uma GTC do Monitor.", 409)


def reserve(db, *, account, client, event, expires, instrument, book, buying, policy, reference=None):
    """Called in the original signal's reservation transaction."""
    methods = monitor_methods.for_entry(db, client)
    if not methods and (account["venue"] != "bingx" or policy.get("bingxEntryMode") not in (MODE, "limit_gtc")):
        raise ExecutionError("A campanha precisa autorizar o Chase passivo na BingX.")
    _, bound = engine.monitor_chase_prices(
        money(book["bids"][0][0], positive=True), money(book["asks"][0][0], positive=True), money(instrument["tick"], positive=True),
        buying, money(policy["maxSlippageBps"]) / 10000,
    )
    if account["venue"] == "bybit":
        levels = reference["asks"] if buying else reference["bids"]
        best = money(levels[0][0], positive=True)
        basis = money(policy["maxBasisBps"]) / 10000
        tick = money(instrument["tick"], positive=True)
        reference_bound = best * (1 + basis if buying else 1 - basis)
        reference_bound = (reference_bound / tick).to_integral_value(rounding=ROUND_DOWN if buying else ROUND_UP) * tick
        bound = min(bound, reference_bound) if buying else max(bound, reference_bound)
    created = db.execute("SELECT created FROM orders WHERE client_id=?", (client,)).fetchone()[0]
    require_time(expires, created, lead=0 if methods else CANCEL_LEAD_MS)
    if methods and methods["entry"]["mode"] in monitor_methods.CHASE:
        # Never extend the signal deadline. A shorter operator timeout starts at reservation.
        expires = min(expires, created + 1000 * methods["entry"]["expirySeconds"])
    db.execute("""INSERT INTO monitor_chase_plans(root,leaf,uid,boundary,policy,available,expires,bound,checked,state)
                  VALUES(?,?,?,?,?,?,?,?,?,'following')""",
               (client, client, account["uid"], account["boundary"], account["policy"], event["available_at_ms"],
                expires, str(bound), created))
    db.execute("INSERT INTO monitor_chase_legs(client_id,root) VALUES(?,?)", (client, client))


def _get(db, root):
    return db.execute(PLAN + " WHERE p.root=?", (root,)).fetchone()


def _rows(db, ident):
    return db.execute(PLAN + " WHERE o.account=? AND p.state<>'done' ORDER BY p.expires", (ident,)).fetchall()


def _mark(db, p, state, reason):
    db.execute("""UPDATE monitor_chase_plans SET state=?,reason=?,cancel_error=NULL
                  WHERE root=? AND leaf=? AND state<>'done'""", (state, reason, p["root"], p["leaf"]))


def _finish(db, p, reason):
    if p["status"] == "filled":
        reason = "Fill de entrada confirmado."
    elif p["status"] == "cancelled" and money(p["filled"]) > 0:
        reason = PARTIAL_CLOSED
    _mark(db, p, "done", reason)


def _fixed_limit(p):
    return not p["methods"] and json.loads(p["policy"]).get("bingxEntryMode") == "limit_gtc"


def _cutoff(p):
    return p["expires"] if p["methods"] else p["expires"] - CANCEL_LEAD_MS


def _interval(p):
    interval = FIRST_REPRICE_MS if p["leaf"] == p["root"] else REPRICE_MS
    if p["methods"]:
        timeout = json.loads(p["methods"])["entry"].get("expirySeconds")
        if timeout:
            interval = min(interval, timeout * 500)
    return interval


def _can_replace_partial(p):
    return bool(p["methods"] and not p["bracket_entry"]
                and json.loads(p["methods"])["entry"]["mode"] in monitor_methods.CHASE)


def _confirmed_chain(db, p, snap, managed):
    """Require every leg's reconciled fill count and the venue's exclusive net lot to agree."""
    own = managed.get(p["root"])
    fills = own["entry_fills"] if own else {}
    expected = {row["client_id"]: money(row["filled"]) for row in db.execute(
        """SELECT o.client_id,o.filled FROM monitor_chase_legs l JOIN orders o USING(client_id) WHERE l.root=?""",
        (p["root"],)) if money(row["filled"])}
    filled = sum(expected.values(), Decimal(0))
    net = filled if p["side"] == "buy" else -filled
    if (fills != expected or filled > money(p["original_qty"])
            or (own and (own["net"] != net or own["entry_qty"] != filled))
            or engine.confirmed_positions(snap).get(p["symbol"], Decimal(0)) != net):
        raise ExecutionError("Aguardando a conciliação dos fills e da posição para reajustar o saldo.", 409)
    return filled


def _owns(account, p):
    return account and account["uid"] == p["uid"] and account["venue"] == p["venue"] and account["id"] == p["account"]


def _bound(account, p):
    return (_owns(account, p) and account["mode"] == "live" and account["boundary"] == p["boundary"]
            and account["policy"] == p["policy"] and account["campaign"] == p["campaign"])


def _cancel(db, account, root, venue, clock, stop=None):
    """Serialize cancel with dispatch. Only reconciliation writes order status or cumulative fills."""
    with dispatch_lock(db, account["id"]):
        p = _get(db, root)
        actual = engine.account_for(db, account["id"])
        if not p or p["state"] == "done" or not _owns(actual, p):
            return
        at = clock()
        if not _bound(actual, p):
            stop = CHANGED
        elif at >= _cutoff(p):
            stop = stop or EXPIRED
        if stop and p["state"] != "stopping":
            _mark(db, p, "stopping", stop)
        state = "stopping" if stop else p["state"]
        if state not in ("stopping", "replacing"):
            return
        if p["status"] in engine.FINAL:
            if (state == "stopping" or p["status"] != "cancelled" or not p["cancel_ack"]
                    or money(p["filled"]) and not _can_replace_partial(p)):
                _finish(db, p, stop or p["reason"])
            return
        if at < p["checked"] + RETRY_CANCEL_MS and not (stop and p["state"] != "stopping"):
            return
        db.execute("UPDATE monitor_chase_plans SET checked=? WHERE root=?", (at, root))
        # A previously uncertain send is cancellable only by its verified native identity.
        native = read_order(db, venue, p)
        if not native or native["status"] not in ("open", "partial"):
            return
        if money(native["filledQty"]) > 0:
            if state == "replacing" and _can_replace_partial(p):
                snap = margin_account(db, p["account"], venue, [p["symbol"]])
                engine.verify_account(actual, snap, write=True)
                try:
                    if money(native["filledQty"]) != money(p["filled"]):
                        raise ExecutionError("Aguardando os fills parciais da corretora.", 409)
                    _confirmed_chain(db, p, snap, engine.attributed(db, p["account"]))
                except ExecutionError as exc:
                    _mark(db, p, "following", str(exc))
                    return  # Leave the working order in the book until evidence agrees.
            elif p["methods"] and state == "replacing":
                _mark(db, p, "following", "Fill parcial. Saldo da ordem mantido até a expiração.")
                return
            else:
                _mark(db, p, "stopping", PARTIAL)
        cancel_order(venue, p["symbol"], p["leaf"], str(native["orderId"]))
        db.execute("UPDATE monitor_chase_plans SET cancel_ack=1,cancel_error=NULL WHERE root=? AND leaf=?", (root, p["leaf"]))
        return True


def _try_cancel(db, account, p, venue, clock, reason=None):
    try:
        return bool(_cancel(db, account, p["root"], venue, clock, reason))
    except (VenueError, ExecutionError, OSError) as exc:
        # A failed DELETE is retried after confirming the native identity again.
        db.execute("""UPDATE monitor_chase_plans SET cancel_error=? WHERE root=? AND leaf=? AND state<>'done'""",
                   (engine.safe_error(exc), p["root"], p["leaf"]))
        return False


def cancel_expiring(db, account, venue, clock):
    for p in _rows(db, account["id"]):
        if clock() >= _cutoff(p) or p["state"] == "stopping":
            _try_cancel(db, account, p, venue, clock, p["reason"] if p["state"] == "stopping" else EXPIRED)


def cancel_ineligible(db, account, venue, clock, factory):
    cancelled = False
    for p in _rows(db, account["id"]):
        reason = None
        if clock() >= _cutoff(p):
            reason = EXPIRED
        elif not p["methods"] and not _fixed_limit(p) and money(p["filled"]) and p["status"] != "filled":
            reason = PARTIAL
        elif not _bound(account, p):
            reason = CHANGED
        else:
            try:
                if campaign(factory) != p["campaign"]:
                    raise ExecutionError(CHANGED)
                with bound_selection(db, account["id"], factory, bar_end=p["bar"], already_admitted=True):
                    pass
            except ExecutionError as exc:
                reason = str(exc)
        if reason or p["state"] in ("stopping", "replacing"):
            if _try_cancel(db, account, p, venue, clock, reason):
                cancelled = True
        elif p["status"] in engine.FINAL:
            _finish(db, p, "Ordem concluída na corretora.")
    return cancelled


def _quote(venue, p, policy, clock, book=None):
    if book is None:
        book = venue.book(p["symbol"])
    bids, asks = engine.quote(book, clock(), policy["maxQuoteAgeMs"], source=engine.QUOTE_SOURCE[p["venue"]])
    if book["time"] < p["available"]:
        raise ExecutionError("A cotação do Chase antecede a disponibilidade do sinal.")
    bid, ask = bids[0][0], asks[0][0]
    spread = (ask - bid) * 20000 / (ask + bid)
    cap = policy.get("bingxEntrySpreadCapBps") if p["venue"] == "bingx" else policy["maxSpreadBps"]
    if cap is not None and spread > Decimal(cap):
        raise ExecutionError(f"{engine.QUOTE_SOURCE[p['venue']]} bid/ask spread exceeds limit. Observed {spread:.4f} bps, maximum {Decimal(cap):.4f} bps.")
    bound = money(p["bound"], positive=True)
    return book, min(bid, bound) if p["side"] == "buy" else max(ask, bound)


def _require_current(db, p, factory, signals, clock, require_stream):
    if clock() >= _cutoff(p):
        raise ExecutionError(EXPIRED)
    if not _bound(engine.account_for(db, p["account"]), p) or campaign(factory) != p["campaign"]:
        raise ExecutionError(CHANGED)
    engine.strategy_health.live_guard(db, engine.account_for(db, p["account"]), p["strategy"],
                                      p["bar"], clock(), "chase", target=p["symbol"])
    producer(signals, clock)
    require_stream()


def _has_fill(db, root):
    return db.execute("""SELECT 1 FROM monitor_chase_legs l JOIN orders o USING(client_id)
        JOIN fills f ON f.account=o.account AND f.symbol=o.symbol AND f.order_id=o.venue_id
        WHERE l.root=? LIMIT 1""", (root,)).fetchone() is not None


def _confirmed_cancel(db, venue, p):
    if not p["cancel_ack"] or p["status"] != "cancelled":
        return False
    native = read_order(db, venue, p)
    if not native or not p["venue_id"] or native["status"] != "cancelled" or money(native["filledQty"]) != money(p["filled"]):
        return False
    return _can_replace_partial(p) or not (money(p["filled"]) or _has_fill(db, p["root"]))


def _replacement(db, account, p, venue, clock, factory, signals, require_stream, book=None, refresh_stream=None):
    if not _confirmed_cancel(db, venue, p):
        if not p["methods"] or (not _can_replace_partial(p) and (money(p["filled"]) or _has_fill(db, p["root"]))):
            _finish(db, p, "Reposição encerrada. Cancelamento sem fills não confirmado.")
        return
    policy = json.loads(p["policy"])
    inst = engine.instruments(venue, [p["signal_symbol"]])[p["signal_symbol"]]
    if inst["symbol"] != p["symbol"] or inst["version"] != p["mapping"]:
        raise ExecutionError("O contrato autorizado para o Chase mudou.")
    if clock() >= _cutoff(p):
        raise ExecutionError(EXPIRED)
    try:
        require_stream()
    except engine.StreamReconciliationRequired:
        if refresh_stream is None:
            raise
        # Cancelling our previous leg can legitimately advance the private feed.
        # Obtain a new full checkpoint outside any lock or order reservation.
        snap, require_stream = refresh_stream(p["symbol"])
    else:
        snap = margin_account(db, p["account"], venue, [p["symbol"]])
    engine.verify_account(account, snap, write=True)
    leverage = engine.check_leverage(snap, p["symbol"], "long" if p["side"] == "buy" else "short", policy)
    margin_slot = policy.get("positionSizing") == "margin_per_slot"
    if book is not None and clock() - min(book["time"], book["receivedAt"]) >= policy["maxQuoteAgeMs"]:
        book = None
    book, price = _quote(venue, p, policy, clock, book)
    tick = money(inst["tick"], positive=True)
    bracket = db.execute("SELECT stop FROM sweep_brackets WHERE entry=?", (p["root"],)).fetchone()
    if bracket:
        buying = p["side"] == "buy"
        best = book["bids" if buying else "asks"][0][0]
        protection = json.loads(p["methods"]).get("protection") if p["methods"] else None
        if protection:
            from . import bingx_protection

            atr, initial_leverage = bingx_protection.entry_context(db, p["root"])
            if bingx_protection.uses_roi(protection) and leverage != initial_leverage:
                raise ExecutionError("A alavancagem mudou desde a reserva da proteção por ROI na BingX.")
            stop = money(bracket["stop"], positive=True)
            for candidate in (price, money(best, positive=True)):
                bingx_protection.target_price(protection["target"], candidate, stop, atr, initial_leverage, tick, buying)
        else:
            engine.sweep_bracket.target_price(price, bracket["stop"], buying, tick)
            engine.sweep_bracket.target_price(best, bracket["stop"], buying, tick)
    if price % tick:
        raise ExecutionError("Preço do Chase incompatível com o tick da BingX.")
    with dispatch_lock(db, account["id"]), bound_selection(db, account["id"], factory, bar_end=p["bar"], already_admitted=True):
        fresh = _get(db, p["root"])
        if fresh["leaf"] != p["leaf"] or fresh["state"] != "replacing" or fresh["status"] != "cancelled":
            return
        # A fresh private reconciliation may just have imported a delayed fill on any leg.
        if not _can_replace_partial(fresh) and (money(fresh["filled"]) or _has_fill(db, fresh["root"])):
            _finish(db, fresh, "Fill confirmado na ordem anterior. Reposição encerrada.")
            return
        _require_current(db, p, factory, signals, clock, require_stream)
        if p["venue"] == "bingx":
            venue.require_current_pair(p["signal_symbol"], inst)
        engine.consistent(db, account["id"], snap, allow_external=True, entry_symbol=p["symbol"])
        managed = engine.attributed(db, account["id"])
        filled = _confirmed_chain(db, fresh, snap, managed) if _can_replace_partial(fresh) else Decimal(0)
        own = managed.get(p["root"])
        others = set(pending_symbols(db, account["id"])) - {p["symbol"]}
        for item in (*engine.active_orders(db, account["id"]), *managed.values()):
            if filled and item is own:
                continue
            if (item["symbol"] == p["symbol"] or
                    ("status" in item.keys() and item["status"] in ("dispatching", "unknown", "awaiting-fills"))):
                raise ExecutionError("Outra posição ou ordem ocupa o contrato do Chase.")
            if not item["receipt"].startswith("manual:"):
                others.add(item["symbol"])
        if len(others) >= policy["maxPositions"]:
            raise ExecutionError("Limite de posições da campanha atingido.")
        room = bucket_room(db, account, snap, "monitor", authorized=money(policy["budgetUsdt"]),
                           exclude_chase_root=p["root"])
        if (margin_slot or policy.get("splitPositionBudget")) and "marginPerSlotUsdt" not in policy:
            room = min(room, require_allocation(db, account, "monitor") / policy["maxPositions"])
        reference = book if p["venue"] == "bybit" and account["env"] == "mainnet" else (
            venue.signal_book(p["signal_symbol"]) if p["venue"] == "bybit" else None)
        cap_qty, _, cap_reserve = engine.entry_terms(policy, inst, book, reference, snap, p["side"] == "buy",
                                                     clock(), room, execution_venue=p["venue"], passive_chase=True)
        root_qty = money(p["original_qty"], positive=True)
        root_budget = money(p["original_reserve"], positive=True)
        occupied = Decimal(0)
        if filled:
            occupied = exposure(db, p["account"], snap, managed={p["root"]: own}, current=(),
                                include_chase_credit=False)["monitor"]
        fee = money(snap["takerFee"])
        reserve_rate = engine.entry_reserve_rate(leverage if margin_slot else Decimal(1), fee)
        latest_unit_cost = max(cap_reserve / cap_qty, price * reserve_rate)
        unit_cost = max(root_budget / root_qty, latest_unit_cost)
        step = money(inst["step"], positive=True)
        remaining = min(root_qty - filled, money(p["qty"]) - money(p["filled"]))
        permitted = min(remaining, cap_qty, (root_budget - occupied) / unit_cost, room / unit_cost)
        qty = (permitted / step).to_integral_value(rounding=ROUND_DOWN) * step
        if qty <= 0 or qty < money(inst["minQty"]) or qty * price < money(inst["minNotional"]):
            raise ExecutionError("Quantidade restante do Chase abaixo do mínimo ou da margem disponível.")
        with transaction(db):
            engine.strategy_health.live_guard(db, account, p["strategy"], p["bar"], clock(), "chase reserve",
                                              target=p["symbol"], extra=qty * price)
            number = db.execute("SELECT count(*) FROM monitor_chase_legs WHERE root=?", (p["root"],)).fetchone()[0]
            child = engine.client_id(p["root"], "monitor-chase", number)
            # Keep the current notional separate from any larger collateral floor
            # inherited from an earlier leg with lower leverage.
            margin_terms = (qty * latest_unit_cost / reserve_rate, leverage, fee) if margin_slot else None
            engine.reserve_order(db, client=child, account=account["id"], signal_symbol=p["signal_symbol"],
                                 symbol=p["symbol"], campaign_id=p["campaign"], receipt=p["receipt"],
                                 strategy=p["strategy"], bar=p["bar"], due=p["due"], purpose="entry",
                                 parent=p["root"], side=p["side"], qty=qty, price=price, reserved=qty * unit_cost,
                                 mapping=p["mapping"], at=clock(), monitor_margin=margin_terms)
            db.execute("INSERT INTO monitor_chase_legs VALUES(?,?)", (child, p["root"]))
            db.execute("""UPDATE monitor_chase_plans SET leaf=?,state='following',cancel_ack=0,
                          reason=NULL,checked=? WHERE root=?""", (child, clock(), p["root"]))
        try:
            _require_current(db, p, factory, signals, clock, require_stream)
            engine.quote(book, clock(), policy["maxQuoteAgeMs"], source=engine.QUOTE_SOURCE[p["venue"]])
            if clock() >= _cutoff(p):
                raise ExecutionError(EXPIRED)
        except Exception as exc:
            with transaction(db):
                db.execute("UPDATE orders SET status='rejected' WHERE client_id=?", (child,))
                if isinstance(exc, (engine.StreamReconciliationRequired, SignalOutboxBusy)):
                    db.execute("""UPDATE monitor_chase_plans SET leaf=?,state='replacing',cancel_ack=1,reason=?
                                  WHERE root=? AND leaf=?""", (p["leaf"], engine.safe_error(exc), p["root"], child))
            raise
        engine.dispatch(db, venue, child, time_in_force="GTC", entry_expires_at=p["expires"] if p["methods"] else None)
        if p["methods"]:
            after = clock()
            if after < p["expires"]:
                renewed = min(p["signal_deadline"], after + 1000 * json.loads(p["methods"])["entry"]["expirySeconds"])
                db.execute("UPDATE monitor_chase_plans SET expires=? WHERE root=? AND leaf=?", (renewed, p["root"], child))


def advance(db, account, venue, clock, factory, signals, require_stream, *, only_root=None, refresh_stream=None):
    for p in _rows(db, account["id"]):
        if only_root and p["root"] != only_root:
            continue
        if p["state"] == "stopping":
            _try_cancel(db, account, p, venue, clock, p["reason"])
            continue
        try:
            try:
                _require_current(db, p, factory, signals, clock, require_stream)
            except engine.StreamReconciliationRequired as exc:
                # A live stream may have changed since the first POST. Cancellation
                # only reduces exposure and _cancel verifies the exact native order.
                # Every replacement independently requires a reconciled checkpoint.
                if not (str(exc) == STREAM_CHANGED and refresh_stream is not None
                        and only_root == p["root"] == p["leaf"] and p["venue_id"]
                        and p["state"] == "following" and p["status"] == "open"):
                    raise
            if p["state"] == "replacing":
                if p["status"] in engine.FINAL:
                    _replacement(db, account, p, venue, clock, factory, signals, require_stream, refresh_stream=refresh_stream)
                else:
                    _try_cancel(db, account, p, venue, clock)
                continue
            if p["status"] in engine.FINAL:
                _finish(db, p, "Ordem concluída na corretora.")
                continue
            if _fixed_limit(p):
                continue
            if (p["status"] == "partial" or money(p["filled"])) and not _can_replace_partial(p):
                # Keep the fill-backed lot and its native stop on the same order. Never
                # cancel/reopen a partially filled entry to manufacture another bracket.
                if not p["methods"]:
                    _try_cancel(db, account, p, venue, clock, PARTIAL)
                continue
            if p["methods"] and p["attempts"] >= monitor_methods.attempts(json.loads(p["methods"])["entry"]):
                continue
            interval = _interval(p)
            if p["status"] not in ("open", "partial") or clock() - p["checked"] < interval:
                continue
            book, price = _quote(venue, p, json.loads(p["policy"]), clock)
            if price == money(p["price"]):
                db.execute("UPDATE monitor_chase_plans SET checked=? WHERE root=?", (clock(), p["root"]))
                continue
            with dispatch_lock(db, account["id"]):
                db.execute("""UPDATE monitor_chase_plans SET state='replacing',checked=0
                              WHERE root=? AND leaf=? AND state='following'""", (p["root"], p["leaf"]))
            _try_cancel(db, account, p, venue, clock)
            latest = _get(db, p["root"])
            if latest["state"] == "replacing" and latest["cancel_ack"] and clock() < _cutoff(p):
                # The cancel ACK alone is insufficient. Use a native terminal reread and
                # reconciled zero cumulative fills before creating the new client ID.
                engine.reconcile_orders(db, account["id"], venue, zero_fill_symbol=p["symbol"])
                latest = _get(db, p["root"])
                if latest["status"] == "cancelled":
                    _replacement(db, account, latest, venue, clock, factory, signals, require_stream, book, refresh_stream)
        except (engine.StreamReconciliationRequired, SignalOutboxBusy) as exc:
            # ORDER_TRADE_UPDATE, including our own cancel, invalidates the REST checkpoint.
            # Resume after reconciliation. The independent deadline watcher still cancels on time.
            db.execute("UPDATE monitor_chase_plans SET reason=? WHERE root=? AND state IN ('following','replacing')",
                       (engine.safe_error(exc), p["root"]))
        except (ExecutionError, VenueError, OSError) as exc:
            _try_cancel(db, account, _get(db, p["root"]), venue, clock, engine.safe_error(exc))


def first_follow_up(db, account, venue, clock, factory, signals, require_stream, *, client, refresh_stream=None):
    """Give late signals a first repricing opportunity without awaiting a full worker cycle."""
    p = _get(db, client)
    if not p or p["state"] != "following":
        return
    now = clock()
    next_book = max(now, p["checked"] + _interval(p))
    if next_book >= _cutoff(p):
        return  # The expiry watcher still owns cancellation of the resting order.
    remaining = next_book - clock()
    if remaining > 0:
        time.sleep(remaining / 1000)
    if clock() >= _cutoff(p):
        return
    advance(db, account, venue, clock, factory, signals, require_stream, only_root=client, refresh_stream=refresh_stream)
