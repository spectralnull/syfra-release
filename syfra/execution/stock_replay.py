"""Replay a confirmed Monitor decision on recorded native books, with no external transport.

This adapter owns a separate simulation ledger. It uses the real order reservation,
execution-cost, dispatch and reconciliation paths, never a configured exchange account.
"""
import json
from decimal import Decimal as D

from research import stock_universe as stocks
from research.stock_catalog import digest, engine as qi, load
from . import engine, roi_protection
from .stock_orders import check_clock, check_route, mapping_version, stored_route
from .store import ExecutionError, encode, money, open_ledger, transaction


def _book(listing, data, at, age):
    if (any(listing[k] != data.get(k) for k in ("exchange", "environment", "symbol", "listingId"))
            or not data["time"] <= data["receivedAt"] <= at
            or qi().session_at(listing, data["time"])["state"] != "open"):
        raise ExecutionError("stock_book_identity_or_clock")
    bids, asks = engine.quote(data, at, age)
    for levels in (bids, asks):
        if (any(price % D(listing["tickSize"]) or qty % D(listing["qtyStep"]) for price, qty in levels)
                or len(set(p for p, _ in levels)) != len(levels)):
            raise ExecutionError("stock_invalid_depth")
    return bids, asks


def _check_bound(listing, bound):
    if bound is not None and (money(bound) < 0 or money(bound) % D(listing["qtyStep"])):
        raise ExecutionError("stock_invalid_fill_step")


class RecordedVenue:
    """IOC matching, with optional observed liquidity loss between decision and match."""

    def __init__(self, db, account, at, depth, fee, fill_bound):
        self.db, self.account, self.at = db, account, at
        self.depth, self.fee, self.bound = depth, fee, fill_bound

    def place(self, symbol, side, qty, price, client, reduce_only, **terms):
        request = self.db.execute("SELECT * FROM orders WHERE client_id=?", (client,)).fetchone()
        if (request["account"] != self.account or request["symbol"] != symbol
                or (request["purpose"] == "exit") != reduce_only or terms["time_in_force"] != "IOC"):
            raise ExecutionError("simulation_routing_error")
        if not reduce_only and self.at >= terms["entry_expires_at"]:
            raise ExecutionError("stock_entry_expired")
        remaining = qty if self.bound is None else min(money(self.bound), qty)
        listing = stored_route(request["mapping"])["mapping"]
        if remaining % D(listing["qtyStep"]):
            raise ValueError("invalid_fill_step")
        filled = D(0)
        order_id = "offline-" + client
        with transaction(self.db):
            for number, (px, available) in enumerate(self.depth):
                if not remaining or (price and (px > price if side == "buy" else px < price)):
                    break
                amount = min(available, remaining)
                fill = dict(side=side, qty=amount, price=px, fee=amount * px * self.fee, feeAsset="USDT",
                            simulated=True, listingId=listing["listingId"])
                self.db.execute("INSERT INTO fills VALUES(?,?,?,?,?,?)",
                                (self.account, symbol, f"{client}-{number}", order_id, self.at, encode(fill)))
                remaining -= amount
                filled += amount
            acknowledgement = dict(orderId=order_id, clientId=client, side=side, symbol=symbol, quantity=qty,
                                   status="filled" if filled == qty else "cancelled", filledQty=filled)
            self.db.execute("INSERT INTO simulated_ack VALUES(?,?)", (client, encode(acknowledgement)))
        return order_id

    def order(self, symbol, client):
        row = self.db.execute("SELECT body FROM simulated_ack WHERE client=?", (client,)).fetchone()
        return json.loads(row[0]) if row else None


class Replay:
    """One isolated ledger per Paper or Live-simulated scope. Never touches live/execution.sqlite3."""

    def __init__(self, root, scope, *, mode="paper"):
        if mode not in ("paper", "live_simulated"):
            raise ValueError("Stock replay accepts simulations only")
        self.root, self.scope, self.mode = root, dict(scope), mode
        self.account = scope["accountId"]
        self.db = open_ledger(root / "stock-replay" / mode)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS simulated_ack (client TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS stock_positions (entry TEXT PRIMARY KEY, terms TEXT NOT NULL,
              exit_reason TEXT, due INTEGER);
            CREATE TABLE IF NOT EXISTS stock_funding (entry TEXT, stamp INTEGER, body TEXT NOT NULL,
              PRIMARY KEY(entry,stamp));
        """)
        key = (self.account, scope["venue"], scope["environment"], scope["binding"])
        self.db.execute("INSERT OR IGNORE INTO accounts(id,venue,env,uid,alias) VALUES (?,?,?,?,'offline')", key)
        account = self.db.execute("SELECT id,venue,env,uid FROM accounts WHERE id=?", (self.account,)).fetchone()
        if not account or tuple(account) != key:
            self.db.close()
            raise ExecutionError("stock_account_changed")
        engine.reconcile_orders(self.db, self.account, RecordedVenue(self.db, self.account, 0, (), None, None))

    def close(self):
        self.db.close()

    def _send(self, client, at, levels, fee, bound, expiry=None):
        venue = RecordedVenue(self.db, self.account, at, levels, fee, bound)
        engine.dispatch(self.db, venue, client, entry_expires_at=expiry)
        engine.reconcile_orders(self.db, self.account, venue)
        row = self.db.execute("SELECT * FROM orders WHERE client_id=?", (client,)).fetchone()
        return dict(clientId=client, status=row["status"], filledQty=row["filled"], symbol=row["symbol"],
                    stockRoute=stored_route(row["mapping"]), atMs=at, simulation=self.mode, authorization="none")

    def enter(self, spec, signal, reference, book, policy, snapshot, at, *, fill_bound=None):
        record = spec["stockRoute"]
        scope = self.scope
        if (not all(snapshot.get(k) == scope[k] for k in ("accountId", "environment", "binding", "venue"))
                or record["destination"] != scope["venue"] or record["environment"] != scope["environment"]
                or record["mode"] != ("live" if self.mode == "live_simulated" else "paper")
                or snapshot.get("campaign") != spec["campaign_id"] or snapshot.get("allowed") is not True
                or snapshot.get("protected") is not True or snapshot.get("oneWay") is not True
                or snapshot.get("listingId") != (record.get("mapping") or {}).get("listingId")
                or not 0 <= at - snapshot["atMs"] <= policy["maxQuoteAgeMs"]):
            raise ExecutionError("stock_account_eligibility_or_protection")
        check_clock(signal, spec, book["time"], at)
        source, target = check_route(self.root, record, signal, spec, self.account, at)
        _check_bound(target, fill_bound)
        if not spec.get("hold_bars") and not spec.get("roi_exit"):
            raise ExecutionError("stock_exit_policy_unsupported")
        if any(row.get("symbol") == target["symbol"] for name in ("positions", "openOrders")
               for row in snapshot.get(name, ())):
            raise ExecutionError("stock_existing_destination_exposure")
        # A simulation on one pinned TradFi book uses exchange-native API units.
        # Cross-book quantities still require reviewed, bilateral equivalence.
        native = (record["assetClass"] == stocks.TRADFI and source["revision"] == target["revision"]
                  and stocks.same_listing(source, target))
        if not native and (not target["reviewed"] or not source["reviewed"]):
            raise ExecutionError("stock_unreviewed_exposure")
        age = policy["maxQuoteAgeMs"]
        _book(source, reference, at, age)
        bids, asks = _book(target, book, at, age)
        symbol = target["symbol"]
        buying = signal["side"] == "long"
        leverage = engine.check_leverage(snapshot, symbol, signal["side"], policy)
        maximum = money(snapshot["maxLeverage"], positive=True)
        if target["maxLeverage"] is not None:
            maximum = min(maximum, D(target["maxLeverage"]))
        lower = D(target.get("minLeverage") or 1)
        if (not lower <= leverage <= maximum or
                (target.get("leverageStep") and (leverage - lower) % D(target["leverageStep"]))):
            raise ExecutionError("stock_leverage_outside_limits")
        max_qty = money(snapshot["maxQty"], positive=True)
        if target["maxQty"] is not None:
            max_qty = min(max_qty, D(target["maxQty"]))
        instrument = dict(assetClass=record["assetClass"], source=source["exchange"], symbol=symbol, tick=target["tickSize"], step=target["qtyStep"],
                          minQty=max(D(target["minQty"]), money(snapshot["minQty"], positive=True)),
                          minNotional=max(D(target["minNotional"]), money(snapshot["minNotional"], positive=True)),
                          maxQty=max_qty)
        if target["exchange"] == "bingx" and policy.get("bingxEntrySpreadCapBps") is None:
            raise ExecutionError("stock_missing_spread_limit")
        receipt = signal["receipts"][signal["side"]]
        client = engine.client_id(self.mode, self.account, spec["campaign_id"], source["underlyingId"], receipt["id"])
        with transaction(self.db):
            positions = engine.attributed(self.db, self.account)
            if (engine.active_orders(self.db, self.account)
                    or self.db.execute("SELECT 1 FROM orders WHERE client_id=?", (client,)).fetchone()
                    or any(stored_route(p["mapping"])["instrument"]["underlyingId"] == source["underlyingId"]
                           for p in positions.values())):
                raise ExecutionError("stock_duplicate_or_unreconciled")
            if len(positions) >= policy["maxPositions"]:
                raise ExecutionError("stock_slots_exhausted")
            room = money(policy["budgetUsdt"], positive=True) - sum(p["cost"]*abs(p["net"]) for p in positions.values())
            if room <= 0:
                raise ExecutionError("stock_margin_unavailable")
            qty, limit, reserve = engine.entry_terms(policy, instrument, book, reference, snapshot, buying,
                                                     at, room, execution_venue=target["exchange"])
            if ((target.get("minPrice") and limit < D(target["minPrice"])) or
                    (target.get("maxPrice") and limit > D(target["maxPrice"]))):
                raise ExecutionError("stock_price_outside_limits")
            if self.db.execute("SELECT 1 FROM orders WHERE account=? AND symbol=? AND bar=? AND purpose='entry'",
                               (self.account, symbol, signal["bar_end"])).fetchone():
                raise ExecutionError("stock_duplicate_close")
            engine.reserve_order(self.db, client=client, account=self.account, signal_symbol=source["symbol"],
                                 symbol=symbol, campaign_id=spec["campaign_id"], receipt=receipt["id"],
                                 strategy=spec["strategy_id"], bar=signal["bar_end"], due=0, purpose="entry",
                                 parent=None, side="buy" if buying else "sell", qty=qty, price=limit,
                                 reserved=reserve, mapping=mapping_version(record), at=at)
            terms = dict(hold=spec.get("hold_bars"), roi=spec.get("roi_exit"), leverage=leverage,
                         admittedAt=at, snapshot=digest(snapshot), sourceBook=digest(reference), book=digest(book),
                         maxAge=age, fee=money(snapshot["takerFee"]), policy=digest(policy),
                         fundingIntervalMs=target["fundingIntervalMs"] or snapshot.get("fundingIntervalMs"))
            self.db.execute("INSERT INTO stock_positions(entry,terms) VALUES(?,?)", (client, encode(terms)))
        return self._send(client, at, asks if buying else bids, D(terms["fee"]), fill_bound, receipt["valid_until"])

    def advance(self, entry, bars, book, at, *, trigger=None, fill_bound=None):
        """Refresh only the original destination on reduction. Never transfer an open lot to another listing."""
        position = engine.attributed(self.db, self.account).get(entry)
        if not position:
            raise ExecutionError("stock_position_not_found")
        row = self.db.execute("SELECT * FROM stock_positions WHERE entry=?", (entry,)).fetchone()
        terms, record = json.loads(row["terms"]), stored_route(position["mapping"])
        source, target = record["instrument"], record["mapping"]
        _check_bound(target, fill_bound)
        if at < terms["admittedAt"]:
            raise ExecutionError("stock_replay_clock_reversed")
        reason, due = row["exit_reason"], row["due"]
        long = position["net"] > 0
        if not reason:
            roi = terms["roi"]
            timer = roi.get("timeExit", {}).get("bars") if roi else terms["hold"]
            timing = "holding"
            if timer:
                result = qi().timed_exit(source, target, bars, position["bar"], timer, [], as_of_ms=at)
                timing = result["state"]
                due = result["dueMs"]
                if due is not None:
                    reason = "time"
            if roi and trigger and roi["takeProfit"]["enabled"] and (not due or trigger["atMs"] < due):
                basis = roi["takeProfit"]["triggerPrice"]
                if (trigger["type"] != basis or trigger["listingId"] != target["listingId"]
                        or trigger["symbol"] != target["symbol"] or trigger["exchange"] != target["exchange"]
                        or trigger["environment"] != target["environment"]
                        or not terms["admittedAt"] <= trigger["atMs"] <= trigger["availableAtMs"] <= at
                        or qi().session_at(target, trigger["atMs"])["state"] != "open"):
                    raise ExecutionError("stock_invalid_roi_trigger")
                api = roi_protection.api()
                goal = api.target(roi, "long" if long else "short", position["entry_value"]/position["entry_qty"],
                                  position["entry_qty"], terms["leverage"], target["tickSize"])
                if api.touched(goal, money(trigger["price"], positive=True)):
                    reason, due = "take_profit", trigger["availableAtMs"]
            if not reason:
                return dict(status=timing, protected=True)
            self.db.execute("UPDATE stock_positions SET due=?,exit_reason=? WHERE entry=?", (due, reason, entry))
        pending = dict(status="pending_exit", dueMs=due, reason=reason, protected=True)
        try:
            current = load(self.root, target["exchange"], target["environment"], at=at, asset=record["assetClass"])[0]["listings"][target["symbol"]]
            if (not stocks.same_listing(target, current) or current["canClose"] is not True
                    or qi().session_at(current, at)["state"] != "open" or not book or book["time"] < due):
                return pending
            bids, asks = _book(current, book, at, terms["maxAge"])
        except (KeyError, ValueError):
            return pending
        if engine.active_orders(self.db, self.account) or current["qtyStep"] != target["qtyStep"]:
            return pending
        client = engine.client_id(entry, "reduce", at)
        if self.db.execute("SELECT 1 FROM orders WHERE client_id=?", (client,)).fetchone():
            return pending
        engine.reserve_order(self.db, client=client, account=self.account, signal_symbol=source["symbol"],
                             symbol=target["symbol"], campaign_id=position["campaign"], receipt=position["receipt"],
                             strategy=position["strategy"], bar=position["bar"], due=due, purpose="exit", parent=entry,
                             side="sell" if long else "buy", qty=abs(position["net"]), price=None,
                             reserved=0, mapping=position["mapping"], at=at)
        result = self._send(client, at, bids if long else asks, D(terms["fee"]), fill_bound)
        return dict(result, reason=reason, dueMs=due, protected=entry in engine.attributed(self.db, self.account))

    def settlement(self, entry, observations, through):
        """Cash flows on the actual fill timeline. Unknown funding invalidates only the net result."""
        row = self.db.execute("SELECT * FROM orders WHERE account=? AND client_id=? AND purpose='entry'",
                              (self.account, entry)).fetchone()
        if not row:
            raise ExecutionError("stock_position_not_found")
        target = stored_route(row["mapping"])["mapping"]
        terms = json.loads(self.db.execute("SELECT terms FROM stock_positions WHERE entry=?", (entry,)).fetchone()[0])
        fills = [(t, json.loads(raw)) for t, raw in self.db.execute(
            """SELECT f.time,f.payload FROM orders o JOIN fills f ON o.account=f.account
               AND o.symbol=f.symbol AND o.venue_id=f.order_id WHERE (o.client_id=? OR o.parent=?)
               AND f.time<=? ORDER BY f.time""", (entry, entry, through))]
        if not fills:
            return dict(status="no_fills", netUsdt=None)
        interval = terms["fundingIntervalMs"]
        if type(interval) is not int or interval <= 0:
            return dict(status="funding_schedule_unavailable", netUsdt=None)
        for obs in observations:
            if obs["time"] > through or obs["availableAtMs"] > through:
                continue
            if (not all(obs.get(k) == target[k] for k in ("exchange","symbol","listingId","environment"))
                    or obs["time"] % interval or obs["availableAtMs"] < obs["time"]
                    or not D(str(obs["rate"])).is_finite()):
                raise ExecutionError("stock_invalid_settlement")
            self.db.execute("INSERT OR IGNORE INTO stock_funding VALUES (?,?,?)", (entry, obs["time"], encode(obs)))
            if self.db.execute("SELECT body FROM stock_funding WHERE entry=? AND stamp=?",
                               (entry, obs["time"])).fetchone()[0] != encode(obs):
                raise ExecutionError("stock_conflicting_settlement")
        gross = fees = funding = net_qty = D(0)
        stamp = (fills[0][0] // interval + 1) * interval
        for moment, fill in [*fills, (through, None)]:
            while stamp <= moment and net_qty:
                event = self.db.execute("SELECT body FROM stock_funding WHERE entry=? AND stamp=?", (entry, stamp)).fetchone()
                if not event or json.loads(event[0])["availableAtMs"] > through:
                    return dict(status="missing_funding", atMs=stamp, netUsdt=None)
                obs = json.loads(event[0])
                funding -= net_qty * money(obs["mark"], positive=True) * D(str(obs["rate"]))
                stamp += interval
            if fill:
                qty = D(fill["qty"]) * (1 if fill["side"] == "buy" else -1)
                gross -= qty * D(fill["price"])
                net_qty += qty
                fees += D(fill["fee"])
        return dict(status="open" if net_qty else "settled", grossUsdt=None if net_qty else str(gross),
                    feesUsdt=str(fees), fundingUsdt=str(funding),
                    netUsdt=None if net_qty else str(gross - fees + funding), authorization="none")
