"""Paper adapter. A cursor and its intents, then each fill, have separate commit points."""
from contextlib import nullcontext
from decimal import Decimal
import hashlib
import json

import paper_orders
from market import CapturePending
from position_policy import REVERSAL, VERSION, Event, decide
from position_producers import selected
from position_policy import target
from native_contract import SIGNAL_EXIT


def position_id(p):
    return (p.get("entry_order_id") or p.get("receipt_id") or
            json.dumps([p["campaign_id"], p["strategy_id"], p["symbol"], p.get("opened_ms")])) if p else None


def stream_key(spec):
    # OCC's historical strategy_id already contains the instrument.
    strategy, symbol = spec["strategy_id"], spec["symbol"]
    if strategy.startswith(symbol + ":"):
        return spec["campaign_id"] + "/" + strategy
    return json.dumps([spec["campaign_id"], strategy, symbol], separators=(",", ":"))


def identity(wallet_id, spec, event):
    parts = [wallet_id, spec["campaign_id"], spec["strategy_id"], spec["symbol"], event]
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def confirmed(intent):
    s = intent["spec"]
    return Event(intent["event"], intent.get("version") or s["preset"], s["symbol"],
                 s["sweep_minutes"] * 60000, intent["side"], intent["bar_end"],
                 intent.get("available_ms", intent["bar_end"]), intent["received_ms"])


def trace(db, state, intent, reason, wallet, *, terminal=False):
    spec, ident = intent["spec"], intent["id"]
    sym = spec["symbol"]
    position = state["positions"].get(sym, {})
    row = {k: intent.get(k) for k in ("side", "bar_end", "received_ms", "decision_ms", "valid_until",
           "wallet_id", "legs", "event", "origin", "origin_side", "origin_qty", "attempts", "recovered",
           "reference_price", "available_ms", "version", "position_policy")}
    if spec.get("exit_mode")==SIGNAL_EXIT:
        row.update(exit_mode=SIGNAL_EXIT,exit_only=bool(intent.get("exit_only")))
    row.update(symbol=sym, strategy_id=spec["strategy_id"], campaign_id=spec["campaign_id"],
               period_ms=spec["sweep_minutes"] * 60000, time=wallet.iso(wallet.milliseconds()), actual_side=position.get("side", "flat"),
               residual_qty=position.get("quantity", "0"), cash_usdt=state["cash"], terminal=terminal,
               entry_key=ident, entry_receipt_id=intent["event"], reversal_reason=reason,
               paper_entry_reason=reason if terminal and reason != "opened" else None)
    encoded = json.dumps(row, allow_nan=False)
    db.execute("INSERT INTO observations(value) VALUES (?)", (encoded,))
    db.execute("""INSERT INTO reversal_events VALUES(?,?) ON CONFLICT(id)
                  DO UPDATE SET value=excluded.value""", (ident, encoded))


def publish_audit(db, intent):
    # The Signals reader uses decisions. Never enqueue live_signal_events or advance live cursors.
    if not any(name == "live_signals" for _, name, _ in db.execute("PRAGMA database_list")):
        return
    s, side = intent["spec"], intent["side"]
    receipt = dict(id=intent["id"] + (":close" if intent.get("exit_only") else ":open"), outcome="PASS", available_at=intent["decision_ms"],
                   valid_until=intent["valid_until"], features={"evaluated_ms": intent["decision_ms"]})
    signal = dict(side=side, receipts={side: receipt}, entry_receipt_id=intent["event"],
                  bybit_reference_price=intent.get("reference_price"), paperEntries=True,
                  position_policy=VERSION, wallet_id=intent["wallet_id"])
    variant = dict(strategy_id=s["strategy_id"], rule_version=s["preset"])
    db.execute("INSERT OR IGNORE INTO live_signals.decisions VALUES (?,?,?,?,?,?)",
               (s["campaign_id"], s["symbol"], intent["bar_end"], intent["id"],
                json.dumps(signal), json.dumps([variant])))


def pending_order(db, state, sym):
    if sym in state.get("pending_entries", {}):
        return True
    return db.execute("""SELECT 1 FROM paper_orders WHERE json_extract(value,'$.symbol')=?
        AND coalesce(json_extract(value,'$.status'),'unknown') NOT IN ('filled','cancelled','expired','rejected')
        LIMIT 1""", (sym,)).fetchone() is not None


def evidence(db, intent, leg):
    receipt = intent["id"] + ":" + leg
    spec = intent["spec"]
    side = intent["side"] if leg == "open" else intent.get("origin_side")
    purpose = "entry" if leg == "open" else "exit"
    order_id = paper_orders.ticket(spec, receipt, purpose, "market", side, 0, 0)["order_id"]
    order = db.execute("SELECT value FROM paper_orders WHERE order_id=?", (order_id,)).fetchone()
    fills = db.execute("""SELECT value FROM fills WHERE json_extract(value,'$.receipt_id')=? LIMIT 2""",
                       (receipt,)).fetchall()
    if not order or len(fills) != 1:
        return None
    order, fill = json.loads(order[0]), json.loads(fills[0][0])
    if (order.get("status") != "filled" or order.get("receipt_id") != receipt or fill.get("action") != leg
            or order.get("order_id") != order_id or order.get("side") != fill.get("side")
            or order.get("quantity") != fill.get("quantity")
            or order.get("filled_quantity") != fill["quantity"] or order.get("fill_price") != fill["price"]
            or any(fill.get(k) != spec[k] for k in ("symbol", "strategy_id", "campaign_id"))
            or (side and fill["side"] != side)
            or (leg == "close" and intent.get("origin_qty") and intent["origin_qty"] != fill["quantity"])):
        return None
    return dict(id=receipt, order_id=order_id, executed_ms=fill["at_ms"], side=fill["side"],
                quantity=fill["quantity"], price=fill["price"], fee_usdt=fill["fee_usdt"],
                nominal_usdt=str(Decimal(fill["price"]) * Decimal(fill["quantity"])))


def choose(db, state, intent, allowed, now):
    s, legs = intent["spec"], intent["legs"]
    sym = s["symbol"]
    p = state["positions"].get(sym)
    owned = not p or all(p.get(k) == s[k] for k in ("campaign_id", "strategy_id", "symbol"))
    # A historical pending close without a durable position reference cannot target a new lot.
    origin_matches = not p or (position_id(p) == intent.get("origin")
                               and intent.get("origin_side") == p.get("side")
                               and intent.get("origin_qty") == p.get("quantity"))
    pending = pending_order(db, state, sym) or bool(p and any(
        p.get(k) for k in ("working_exit", "exit_order_id", "closed_quantity", "stop_order_id", "target_order_id")))
    closed = legs.get("close")
    proof = evidence(db, intent, "close") if closed else None
    verified = (proof and proof["executed_ms"] == closed.get("executed_ms") == state["last_exit"].get(sym)
                and proof["id"] == closed.get("id"))
    blocked = None
    if not p:
        if intent.get("exit_only"):
            blocked = "signal_exit"
        elif now >= intent["valid_until"]:
            blocked = "entry_window_expired"
        elif not allowed(s, intent["bar_end"]):
            blocked = "admission_blocked"
        elif state["funding"]:
            blocked = "funding_pending"
        elif any(now - other["mark_at_ms"] >= 90000 for other in state["positions"].values()):
            blocked = "stale_position_mark"
    return decide(confirmed(intent), p["side"] if p else "flat", own=owned, origin_matches=origin_matches,
                  pending=pending, requires_close=intent["requires_close"], closed=bool(verified),
                  opened="open" in legs, blocked=blocked)


def advance(db, state, key, wallet_id, gate, allowed, wallet):
    """Quote outside locks. Bind it to the same intent, then re-read and re-authorize under lock."""
    initial = state["reversal_pending"][key]
    sym = initial["spec"]["symbol"]
    if wallet_id != initial["wallet_id"]:
        raise ValueError("wrong_reversal_wallet")
    for _ in range(2):
        decision = choose(db, state, initial, allowed, wallet.milliseconds())
        q = None
        if decision.action in ("close", "open"):
            q = wallet.quote(sym)
        with (gate.lock() if gate else nullcontext()), db:
            db.execute("BEGIN IMMEDIATE")
            state = wallet.ledger(db)
            pending = state.setdefault("reversal_pending", {})
            intent = pending.get(key)
            if not intent or intent["id"] != initial["id"]:
                return state
            now = wallet.milliseconds()
            if "position_policy" not in intent:
                # v1 pending receipts lack metrics. Keep the old leg identity and require ledger evidence.
                intent.update(position_policy=VERSION, version=intent["spec"]["preset"],
                              available_ms=intent["received_ms"], recovered=False)
                close = intent["legs"].get("close")
                if close:
                    proof = evidence(db, intent, "close")
                    if proof and close.get("id") == proof["id"] and close.get("executed_ms") == proof["executed_ms"]:
                        close.update(proof)
                publish_audit(db, intent)
            step = choose(db, state, intent, allowed, now)
            if step != decision and step.action in ("open", "close"):
                return state
            leg, reason = step.action, step.reason
            if leg == "wait":
                if intent.get("waiting") != reason:
                    intent["waiting"] = reason
                    trace(db, state, intent, reason, wallet)
                    wallet.save(db, state)
                return state
            intent.pop("waiting", None)
            if leg in ("open", "close"):
                floor = max(intent["decision_ms"], intent["legs"].get("close", {}).get("executed_ms", 0))
                if (not paper_orders.book(q) or not floor <= q["event"] <= q["at"] <= now
                        or now - q["event"] > 1000):
                    raise ValueError("waiting_for_fresh_post_decision_quote")
                receipt = intent["id"] + ":" + leg
                if leg == "close":
                    wallet.update_position(db, state, state["positions"][sym], q, reversal_id=receipt)
                    if sym in state["positions"]:
                        raise ValueError("unconfirmed_reversal_close")
                    reason = "closed"
                else:
                    sig = dict(side=intent["side"], bar_end=intent["bar_end"], receipts={intent["side"]:
                               dict(id=receipt, available_at=floor, valid_until=intent["valid_until"])})
                    details = {}
                    ok = wallet.enter(db, state, intent["spec"], sig, q, details,
                                      reversed_close=intent["legs"].get("close"))
                    reason = "opened" if ok else details["paper_entry_reason"]
                if reason in ("opened", "closed"):
                    proof = evidence(db, intent, leg)
                    if not proof:
                        raise ValueError("missing_fill_evidence")
                    if leg == "open":
                        position = state["positions"][sym]
                        proof.update(margin_usdt=position["margin_usdt"], leverage=position["leverage"])
                    proof.update(quote_ms=q["event"], cash_usdt=state["cash"])
                    intent["legs"][leg] = proof
                    if leg=="close" and intent.get("exit_only"):
                        reason="signal_exit"
                attempts = intent.setdefault("attempts", {})
                attempts[leg] = attempts.get(leg, 0) + 1
            trace(db, state, intent, reason, wallet, terminal=reason != "closed")
            if reason != "closed":
                del pending[key]
            wallet.save(db, state)
        if reason != "closed":
            return state
        initial = intent
    return state


def ingest(db, wallet, wallet_id, spec, key, cursor, end, pulses):
    with db:
        db.execute("BEGIN IMMEDIATE")
        state = wallet.ledger(db)
        if state["seen"].get(key) != cursor:
            return state
        pending = state.setdefault("reversal_pending", {})
        now = wallet.milliseconds()
        step = spec["sweep_minutes"] * 60000
        batch = {}
        for pulse in pulses:
            ident = identity(wallet_id, spec, pulse["event"])
            if db.execute("SELECT 1 FROM reversal_events WHERE id=?", (ident,)).fetchone():
                continue
            bar = pulse["bar_end"]
            if not cursor < bar <= end or bar % step or not bar <= pulse["received_ms"] <= now:
                raise ValueError("event_outside_observed_interval")
            if ident in batch and batch[ident]["side"] != pulse.get("side"):
                raise ValueError("conflicting_event_id")
            origin = state["positions"].get(spec["symbol"])
            if spec.get("exit_mode") == SIGNAL_EXIT:
                direction = target(pulse["predicates"],origin["side"] if origin else "flat")
                if not direction:
                    continue
                pulse = dict(pulse, side="long" if direction==1 else "short", exit_only=bool(origin))
            item = dict(pulse, id=ident, wallet_id=wallet_id, spec=spec, decision_ms=now,
                        available_ms=pulse.get("available_ms", pulse["received_ms"]),
                        version=pulse.get("version", spec["preset"]), position_policy=VERSION,
                        valid_until=bar + min(step, spec["entry_window_seconds"] * 1000),
                        requires_close=bool(origin), origin=position_id(origin), origin_qty=origin and origin["quantity"],
                        origin_side=origin and origin["side"], legs={}, recovered=end - cursor > step)
            confirmed(item)
            batch[ident] = item
        if batch:
            previous = pending.pop(key, None)
            if previous:
                trace(db, state, previous, "superseded", wallet, terminal=True)
            ordered = sorted(batch.values(), key=lambda x: (x["bar_end"], x["event"]))
            last = ordered[-1]["bar_end"]
            conflicting = len({x["side"] for x in ordered if x["bar_end"] == last}) > 1
            for item in ordered:
                publish_audit(db, item)
                if item["bar_end"] == last and conflicting:
                    trace(db, state, item, "conflicting_signals", wallet, terminal=True)
                elif item is not ordered[-1]:
                    trace(db, state, item, "superseded", wallet, terminal=True)
                else:
                    pending[key] = item
                    trace(db, state, item, "decision", wallet)
        state["seen"][key] = end
        wallet.save(db, state)
    return state


def process(db, state, wallet, root, wallet_id, gate, approved, history, catalog, allowed, errors):
    db.execute("CREATE TABLE IF NOT EXISTS reversal_events(id TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("""CREATE INDEX IF NOT EXISTS reversal_fill_receipt ON fills(json_extract(value,'$.receipt_id'))""")
    specs = [p["spec"] for p in state["positions"].values() if p["spec"].get("exit_mode") in (REVERSAL,SIGNAL_EXIT)]
    specs += list(approved)
    specs += [p["spec"] for p in state.get("reversal_pending", {}).values()]
    by_key = {stream_key(s): s for s in specs}
    ready = set()
    for key, spec in sorted(by_key.items()):
        try:
            policy = spec.get("paper_execution", {})
            if (not selected(dict(preset=spec.get("preset"),exitMode=spec.get("exit_mode")))
                    or spec.get("position_policy", VERSION) != VERSION
                    or policy.get("entryMode") != "market" or policy.get("exitMode") != "market"
                    or "stopMode" in policy):
                raise ValueError("unsupported_reversal_contract")
            step = spec["sweep_minutes"] * 60000
            end = wallet.milliseconds() // step * step
            cursor = state["seen"].get(key)
            if cursor is None:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    state = wallet.ledger(db)
                    if key not in state["seen"]:
                        state["enrolled"][key] = state["seen"][key] = end
                        wallet.save(db, state)
                cursor = state["seen"][key]
            if cursor > end:
                continue
            if cursor == end and key in state.get("reversal_pending", {}):
                ready.add(key)
                continue
            source = history(spec)
            pulses = source.observe(root, spec, wallet_id, cursor, end, wallet.milliseconds, catalog)
            if cursor < end:
                state = ingest(db, wallet, wallet_id, spec, key, cursor, end, pulses)
            ready.add(key)
        except CapturePending:
            continue
        except Exception as error:
            state = wallet.ledger(db)
            errors.append(f"{spec['symbol']}: {str(error)[:180]}")

    # Consume all recovered blocks before retrying a leg. Reductions get first access,
    # then earlier closes, with a stable tie-break independent of delivery order.
    def priority(key):
        intent = state["reversal_pending"][key]
        return (not intent["requires_close"], intent["bar_end"], key)

    for key in sorted(ready.intersection(state.get("reversal_pending", {})), key=priority):
        pending = state.get("reversal_pending", {})
        if key not in pending:
            continue
        original = pending[key]
        try:
            state = advance(db, state, key, wallet_id, gate, allowed, wallet)
            waiting = state.get("reversal_pending", {}).get(key, {}).get("waiting")
            if waiting:
                errors.append(f"{by_key[key]['symbol']}: {waiting}")
        except Exception as error:
            with db:
                db.execute("BEGIN IMMEDIATE")
                state = wallet.ledger(db)
                item = state.get("reversal_pending", {}).get(key)
                if item and item["id"] == original["id"]:
                    leg = "close" if item["requires_close"] and "close" not in item["legs"] else "open"
                    attempts = item.setdefault("attempts", {})
                    attempts[leg] = attempts.get(leg, 0) + 1
                    reason = ("waiting_for_fresh_post_decision_quote" if str(error) == "waiting_for_fresh_post_decision_quote"
                              else "reconcile_" + leg)
                    trace(db, state, item, reason, wallet)
                    item["waiting"] = reason
                    wallet.save(db, state)
            errors.append(f"{by_key[key]['symbol']}: {str(error)[:180]}")
    return state
