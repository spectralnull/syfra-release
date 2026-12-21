"""Bybit paper orders matched forward against public quotes. Every row belongs to its wallet ledger."""
from decimal import Decimal as D, ROUND_DOWN
from position_size import affordable_quantity
import exit_policy
import hashlib
import json



BRACKET = "sweep_wick_rr"


def scheduled_exit_ms(spec, bar_end):
    if spec.get("roi_exit"):
        timer = spec["roi_exit"]["timeExit"]
        return bar_end + timer["bars"] * spec.get("sweep_minutes", 15) * 60_000 if timer["enabled"] else None
    if spec["hold_bars"] is None:
        return None
    return bar_end + int(spec["hold_bars"]) * spec.get("sweep_minutes", 15) * 60_000


def ledger(db):
    db.execute("""CREATE TABLE IF NOT EXISTS paper_orders (
        order_id TEXT PRIMARY KEY, created_ms INTEGER NOT NULL, value TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS paper_order_history ON paper_orders(created_ms DESC)")
    db.execute("""CREATE INDEX IF NOT EXISTS paper_working_orders ON paper_orders(created_ms DESC)
               WHERE json_extract(value, '$.status') IN ('open','waiting_trigger')""")
    db.execute("""CREATE INDEX IF NOT EXISTS paper_suspended_orders ON paper_orders(created_ms DESC)
               WHERE json_extract(value, '$.status') = 'suspended'""")


def recent(db, limit=150):
    return [json.loads(row[0]) for row in db.execute("""
        WITH latest AS (SELECT rowid FROM paper_orders ORDER BY created_ms DESC,rowid DESC LIMIT ?),
             visible AS (SELECT rowid FROM latest UNION SELECT rowid FROM paper_orders
                         WHERE json_extract(value, '$.status') IN ('open','waiting_trigger')
                         UNION SELECT rowid FROM paper_orders WHERE json_extract(value, '$.status') = 'suspended')
        SELECT value FROM paper_orders WHERE rowid IN visible ORDER BY created_ms DESC,rowid DESC""", (limit,))]


def write(db, order):
    db.execute("""INSERT INTO paper_orders VALUES(?,?,?) ON CONFLICT(order_id)
               DO UPDATE SET value=excluded.value""",
               (order["order_id"], order["created_ms"], json.dumps(order, allow_nan=False)))


def load(db, ident):
    return json.loads(db.execute("SELECT value FROM paper_orders WHERE order_id=?", (ident,)).fetchone()[0])


def with_execution_methods(spec, methods):
    if not methods:
        return spec
    policy = dict(spec.get("paper_execution", {}), entryMode=methods["entry"]["mode"],
                  exitMode=methods["exit"]["mode"])
    return dict(spec, paper_execution=policy, monitor_execution=methods)


def ioc_fill(q, prices, buy, limit, requested, step):
    """Match only the executable volume observed at the best bid/ask."""
    price = prices[1] if buy else prices[0]
    if (buy and price > limit) or (not buy and price < limit):
        return price, D(0)
    try:
        depth = D(str(q["ask_size" if buy else "bid_size"]))
    except (ArithmeticError, KeyError, ValueError):
        return price, D(0)
    if not depth.is_finite() or depth <= 0:
        return price, D(0)
    qty = (min(requested, depth) / step).to_integral_value(rounding=ROUND_DOWN) * step
    return price, qty


def filled(db, order, qty, at, price):
    order["filled_quantity"] = str(qty)
    partial = qty < D(order["quantity"])
    finish(db, order, "partially_filled_cancelled" if partial else "filled", at, price=price,
           reason="ioc_remainder_cancelled" if partial else None)


def ticket(spec, receipt, purpose, mode, side, quantity, at, *, trigger=None, limit=None):
    identity = [spec["campaign_id"], spec["strategy_id"], spec["symbol"], receipt, purpose]
    ident = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    settings = spec.get("monitor_execution", {}).get("entry" if purpose == "entry" else "exit", {})
    chase = {}
    if purpose != "stop" and mode in ("chase_once", "chase_continuous") and settings:
        chase = {"ttl_ms": settings["expirySeconds"] * 1000,
                 "max_amendments": 1 if mode == "chase_once" else settings["maxAttempts"]}
    return dict(order_id=ident, receipt_id=receipt, symbol=spec["symbol"], strategy_id=spec["strategy_id"],
                campaign_id=spec["campaign_id"], side=side, mode=mode, purpose=purpose,
                quantity=str(quantity), limit_price=str(limit) if limit is not None else None,
                trigger_price=str(trigger) if trigger is not None else None, fill_price=None,
                created_ms=at, updated_ms=at, status="waiting_trigger" if trigger is not None else "open",
                amendments=0, **chase)


def finish(db, order, status, at, *, price=None, reason=None):
    order.update(status=status, updated_ms=at)
    if price is not None:
        order["fill_price"] = str(price)
    if reason:
        order["reason"] = reason
    write(db, order)


def book(q):
    if not q:
        return None
    try:
        bid, ask = D(str(q["bid"])), D(str(q["ask"]))
        if bid.is_finite() and ask.is_finite() and 0 < bid <= ask:
            return bid, ask
    except (ArithmeticError, KeyError, ValueError):
        pass
    return None


def spread_ok(prices, policy):
    limit = policy.get("maxSpreadBps")
    bid, ask = prices
    return limit is None or (ask - bid) * 20_000 <= D(str(limit)) * (bid + ask)


def committed(st):
    opened = sum(D(p["margin_usdt"]) if "margin_usdt" in p else D(p["quantity"]) * D(p["price"])
                 for p in st["positions"].values())
    return opened + sum(D(e["reserved"]) for e in st.get("pending_entries", {}).values())


def terms(spec, side, price, receipt):
    if spec.get("exit_mode") != BRACKET:
        return None
    from sweep_bracket import paper_levels

    features = receipt["features"]
    if features.get("exit_mode") != BRACKET:
        raise ValueError("The paper signal has no matching sweep stop.")
    return paper_levels(side, price, features["sweep_stop_price"], spec["tick_size"], spec["risk_multiple"])


def capacity(st, spec, equity):
    policy = spec["paper_execution"]
    capital = min(D(st["cash"]), equity)
    free = capital - committed(st)
    if policy.get("positionSizing") == "margin_per_slot":
        return min(free, capital / (spec.get("max_positions") or 1))
    return free


def reserve(spec, qty, price):
    leverage = D(str(spec["paper_execution"].get("leverage", 1)))
    return qty * price * (1 / leverage + D(str(spec["fee_bps"])) / 10000)


def admit(db, st, spec, sig, q, equity, open_fill, slip, observation):
    side = sig["side"]
    buy = side == "long"
    sym = spec["symbol"]
    receipt = sig["receipts"][side]
    policy = spec["paper_execution"]
    mode = policy["entryMode"]
    pending = st.setdefault("pending_entries", {})
    if sym in pending:
        return "order_pending"
    if sym in st["positions"]:
        return "position_already_open"
    if spec.get("max_positions") and len(st["positions"]) + len(pending) >= spec["max_positions"]:
        return "position_limit_reached"
    prices = book(q)
    if prices is None:
        return "quote_unavailable"
    if not spread_ok(prices, policy):
        return "spread_exceeds_limit"
    bid, ask = prices
    price = slip(ask if buy else bid, buy, spec) if mode in ("market", "ioc") else (bid if buy else ask)
    budget = capacity(st, spec, equity)
    sizing_price = max(price, bid) if mode == "ioc" else price
    limit = None
    if policy.get("positionSizing", "fixed_notional") == "fixed_notional" and spec.get("backtest_sizing") != "available_equity":
        limit = D(str(spec["fixed_quote_usdt"]))
    step = D(str(spec["quantity_step"]))
    qty = affordable_quantity(budget, sizing_price, step, policy.get("leverage", 1),
                              D(str(spec["fee_bps"])) / 10000, nominal_limit=limit)
    if qty <= 0 or qty < D(str(spec["minimum_quantity"])) or qty * price < D(str(spec["minimum_notional_usdt"])):
        return "insufficient_funds" if budget <= 0 else "quantity_below_minimum"
    try:
        terms(spec, side, price, receipt)
    except (ValueError, KeyError, ArithmeticError):
        return "invalid_bracket_at_fill"
    order = ticket(spec, receipt["id"], "entry", mode, side, qty, q["at"],
                   limit=None if mode == "market" else price)
    if db.execute("SELECT 1 FROM paper_orders WHERE order_id=?", (order["order_id"],)).fetchone():
        return "order_already_recorded"
    expiry = min(receipt["valid_until"], sig["bar_end"] + spec["entry_window_seconds"] * 1000 + 1)
    due = scheduled_exit_ms(spec, sig["bar_end"])
    if due is not None:
        expiry = min(expiry, due)
    expiry_reason = "entry_window_expired"
    if "ttl_ms" in order:
        order["signal_deadline"] = expiry
    if "ttl_ms" in order and q["at"] + order["ttl_ms"] < expiry:
        expiry = q["at"] + order["ttl_ms"]
        expiry_reason = "chase_window_expired"
    entry = dict(order_id=order["order_id"], reserved=str(reserve(spec, qty, price)), spec=spec,
                 signal=sig, expires_ms=expiry, expiry_reason=expiry_reason)
    if mode == "ioc":
        price, filled_qty = ioc_fill(q, prices, buy, price, qty, step)
        if filled_qty:
            try:
                terms(spec, side, price, receipt)
            except (ValueError, ArithmeticError, KeyError):
                return "invalid_bracket_at_fill"
            fill_entry(db, st, entry, order, q, price, open_fill, filled_qty)
        else:
            finish(db, order, "cancelled", q["at"], reason="ioc_unfilled")
    elif mode == "market":
        fill_entry(db, st, entry, order, q, price, open_fill)
    else:
        pending[sym] = entry
        order["quote_ms"] = q["event"]
        order["expires_ms"] = expiry
        write(db, order)
    if observation is not None:
        observation["paper_order_id"] = order["order_id"]
    return None


def fill_entry(db, st, entry, order, q, price, open_fill, filled_qty=None):
    spec, signal = entry["spec"], entry["signal"]
    qty = D(order["quantity"]) if filled_qty is None else filled_qty
    side = order["side"]
    levels_ = terms(spec, side, price, signal["receipts"][side])
    goal = None
    if spec.get("roi_exit"):
        goal = exit_policy.target(spec["roi_exit"], side, price, qty,
                                  spec["paper_execution"].get("leverage", 1), spec["tick_size"])
    position = open_fill(db, st, spec, signal, q, qty, price)
    if goal:
        position.update(roi=dict(goal, state="armed", protection="paper_local"), target_price=goal["targetPrice"])
    position.update(leverage=str(spec["paper_execution"].get("leverage", 1)),
                    margin_usdt=str(qty * price / D(str(spec["paper_execution"].get("leverage", 1)))),
                    entry_order_id=order["order_id"], receipt_id=order["receipt_id"])
    if levels_ is not None:
        stop, target = levels_
        position.update(stop_price=str(stop), target_price=str(target))
        policy = spec["paper_execution"]
        for purpose, trigger, mode in (("stop", stop, policy.get("stopMode", "market")), ("target", target, policy["exitMode"])):
            child = ticket(spec, order["receipt_id"], purpose, mode, side, qty, q["at"], trigger=trigger)
            write(db, child)
            position[purpose + "_order_id"] = child["order_id"]
    filled(db, order, qty, q["at"], price)
    st.get("pending_entries", {}).pop(spec["symbol"], None)


def cancel_entry(db, st, sym, at, reason):
    entry = st["pending_entries"].pop(sym)
    finish(db, load(db, entry["order_id"]), "cancelled", at, reason=reason)


def passive(db, order, q, prices, buy, *, bound=None, can_amend=None):
    """Check the old limit against a later book before repricing the remaining order."""
    if q["event"] <= order["quote_ms"]:
        return None
    bid, ask = prices
    limit = D(order["limit_price"])
    if (ask <= limit if buy else bid >= limit):
        return limit
    maximum = order.get("max_amendments", 1 if order["mode"] == "chase_once" else None)
    if order["mode"] in ("chase_once", "chase_continuous") and (maximum is None or order["amendments"] < maximum):
        next_price = bid if buy else ask
        if bound is not None:
            next_price = min(next_price, bound) if buy else max(next_price, bound)
        if limit != next_price and (can_amend is None or can_amend(next_price)):
            order.update(limit_price=str(next_price), amendments=order["amendments"] + 1, updated_ms=q["at"])
            if "ttl_ms" in order:
                expires = q["at"] + order["ttl_ms"]
                order["expires_ms"] = min(expires, order.get("signal_deadline", expires))
    order["quote_ms"] = q["event"]
    write(db, order)
    return None


def advance_entry(db, st, sym, q, open_fill, equity):
    entry = st["pending_entries"][sym]
    spec = entry["spec"]
    if max(q["at"], q["event"]) >= entry["expires_ms"]:
        cancel_entry(db, st, sym, q["at"], entry.get("expiry_reason", "entry_window_expired"))
        return
    prices = book(q)
    if prices is None or not spread_ok(prices, spec["paper_execution"]) or q["next_funding"] <= q["at"] or st["funding"]:
        return
    order = load(db, entry["order_id"])
    side = order["side"]
    qty = D(order["quantity"])
    # Repricing may use only the same slot and the wallet's free collateral.
    capital = min(D(st["cash"]), equity)
    budget = capital - committed(st) + D(entry["reserved"])
    if spec["paper_execution"].get("positionSizing") == "margin_per_slot":
        budget = min(budget, capital / (spec.get("max_positions") or 1))

    def can_amend(price):
        try:
            terms(spec, side, price, entry["signal"]["receipts"][side])
        except (ValueError, ArithmeticError):
            return False
        amount = reserve(spec, qty, price)
        if amount > budget:
            # Replacing a passive order cannot reserve more margin than its slot.
            step = D(str(spec["quantity_step"]))
            lots = (budget / reserve(spec, step, price)).to_integral_value(rounding=ROUND_DOWN)
            qty_new = lots * step
            if qty_new <= 0 or qty_new < D(str(spec["minimum_quantity"])) or qty_new * price < D(str(spec["minimum_notional_usdt"])):
                return False
            order["quantity"] = str(qty_new)
            amount = reserve(spec, qty_new, price)
        entry["reserved"] = str(amount)
        return True

    fill = passive(db, order, q, prices, side == "long", can_amend=can_amend)
    if "ttl_ms" in order:
        entry["expires_ms"] = order["expires_ms"]
        entry["expiry_reason"] = ("entry_window_expired" if order["expires_ms"] == order["signal_deadline"]
                                  else "chase_window_expired")
    if fill is not None:
        fill_entry(db, st, entry, order, q, fill, open_fill)


def bracket_exit(db, p, q):
    """A triggered stop owns the remaining position, even through restarts or a price reversal."""
    stop_order = load(db, p["stop_order_id"])
    long = p["side"] == "long"
    last, stop, target = D(q["last"]), D(p["stop_price"]), D(p["target_price"])
    stop_hit = last <= stop if long else last >= stop
    if stop_order["status"] == "open" or stop_hit:
        if stop_order["status"] == "waiting_trigger":
            stop_order.update(status="open", triggered_ms=q["event"], updated_ms=q["at"])
            write(db, stop_order)
            sibling = load(db, p["target_order_id"])
            if sibling["status"] in ("waiting_trigger", "open"):
                finish(db, sibling, "suspended", q["at"], reason="stop_triggered")
            p.pop("working_exit", None)
        return stop_order, "stop_loss", None, p["target_order_id"]
    target_order = load(db, p["target_order_id"])
    if target_order["status"] == "waiting_trigger":
        hit = last >= target if long else last <= target
        if not hit:
            return None
        target_order.update(status="open", triggered_ms=q["event"], updated_ms=q["at"])
        write(db, target_order)
    return target_order, "take_profit", target, p["stop_order_id"]


def expire_exit(db, p, at):
    pending = p.get("working_exit")
    if pending and at >= pending["expires_ms"]:
        order = load(db, pending["order_id"])
        if order["status"] == "open":
            finish(db, order, "cancelled", at, reason="chase_window_expired")
        del p["working_exit"]
        return True
    return False


def exit_fill(db, p, q, slip, *, reversal_id=None):
    """Return a confirmed exit price and reason. Keep collateral reserved until the fill."""
    spec = p["spec"]
    expire_exit(db, p, max(q["at"], q["event"]))
    if q["event"] < p["opened_ms"] or q["event"] <= p.get("last_exit_event_ms", -1):
        return None
    p["last_exit_event_ms"] = q["event"]
    bound = sibling_id = None
    if reversal_id:
        reason = spec.get("exit_mode") or "stop_and_reverse"
        order = ticket(spec, reversal_id, "exit", "market", p["side"], p["quantity"], q["at"])
        if db.execute("SELECT 1 FROM paper_orders WHERE order_id=?", (order["order_id"],)).fetchone():
            raise ValueError("reversal_exit_already_recorded")
    elif p.get("stop_order_id"):
        chosen = bracket_exit(db, p, q)
        if chosen is None:
            return None
        order, reason, bound, sibling_id = chosen
    else:
        due = p["exit_ms"] is not None and q["at"] >= p["exit_ms"]
        if "roi" in p:
            goal = p["roi"]
            if "reason" not in goal:
                observed = q.get(goal["triggerPrice"])
                if due:
                    reason = "time_exit"
                elif observed is not None and exit_policy.touched(goal, observed):
                    reason = "take_profit"
                else:
                    return None
                goal.update(reason=reason, triggeredMs=q["event"], state="triggered")
            reason = goal["reason"]
        elif due:
            reason = "time_exit"
        else:
            return None
        if p.get("exit_order_id"):
            order = load(db, p["exit_order_id"])
        else:
            order = ticket(spec, p["receipt_id"], "exit", spec["paper_execution"]["exitMode"], p["side"],
                           p["quantity"], q["at"])
            p["exit_order_id"] = order["order_id"]
            write(db, order)
    if order["status"] != "open":
        return None
    if "ttl_ms" in order and "expires_ms" not in order:
        order["expires_ms"] = q["at"] + order["ttl_ms"]
        p["working_exit"] = dict(order_id=order["order_id"], expires_ms=order["expires_ms"])
        write(db, order)
    prices = book(q)
    if prices is None and order["mode"] == "ioc":
        finish(db, order, "cancelled", q["at"], reason="ioc_unfilled")
        return None
    if prices is None:
        # The LAST trigger is already durable. Wait for executable BBO on a subsequent poll.
        return None
    bid, ask = prices
    buy = p["side"] == "short"
    qty = D(p["quantity"])
    if order["mode"] == "ioc":
        limit = slip(ask if buy else bid, buy, spec)
        if bound is not None:
            limit = min(limit, bound) if buy else max(limit, bound)
        order["limit_price"] = str(limit)
        price, qty = ioc_fill(q, prices, buy, limit, qty, D(str(spec["quantity_step"])))
        if not qty:
            finish(db, order, "cancelled", q["at"], reason="ioc_unfilled")
            return None
    elif order["mode"] == "market":
        price = slip(ask if buy else bid, buy, spec)
    elif order["limit_price"] is None:
        price = bid if buy else ask
        if bound is not None:
            price = min(price, bound) if buy else max(price, bound)
        order.update(limit_price=str(price), quote_ms=q["event"], updated_ms=q["at"])
        write(db, order)
        return None
    else:
        price = passive(db, order, q, prices, buy, bound=bound)
        if "working_exit" in p:
            p["working_exit"]["expires_ms"] = order["expires_ms"]
        if price is None:
            return None
    filled(db, order, qty, q["at"], price)
    p.pop("working_exit", None)
    if sibling_id:
        sibling = load(db, sibling_id)
        if sibling["status"] in ("open", "waiting_trigger", "suspended"):
            remaining = D(p["quantity"]) - qty
            if remaining:
                sibling.update(quantity=str(remaining), updated_ms=q["at"])
                write(db, sibling)
            else:
                finish(db, sibling, "cancelled", q["at"], reason="other_exit_filled")
    return price, reason, qty
