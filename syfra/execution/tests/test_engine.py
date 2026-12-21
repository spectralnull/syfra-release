import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from decimal import Decimal as D
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from execution import signal_outbox
from execution.bingx import BingX
from execution.campaign_policy import read_proposal
from execution.engine import (
    command,
    cycle_account,
    entry_books,
    entry_terms,
    projection,
    require_signal_listing,
)
from execution.store import ExecutionError, SignalOutboxBusy, open_ledger, record_account_error, validate_policy
from execution.venue_http import VenueAPIError, VenueError

CFG = {
    "id": "desk",
    "alias": "Desk",
    "venue": "bingx",
    "environment": "vst",
    "api_key_ref": "FAKE_TEST_KEY",
    "secret_key_ref": "FAKE_TEST_SECRET",
}
POLICY = {
    "budgetUsdt": "250",
    "orderCapUsdt": "100",
    "maxPositions": 2,
    "maxSpreadBps": "10",
    "maxBasisBps": "10",
    "maxSlippageBps": "10",
    "maxQuoteAgeMs": 3000,
    "maxLeverage": "2",
    "symbols": ["BTCUSDT"],
}
BAR = 900000


class SimulatedVenue:
    def __init__(self, clock):
        self.clock = clock
        self.calls = []
        self.orders = {}
        self.positions = []
        self.executions = []
        self.fail_after_send = False
        self.hidden = False
        self.stale = False
        self.allowed = []
        self.mode = True
        self.can_trade = True
        self.cancellations = []
        self.funding_items = []
        self.free = D(1000)
        self.leverage = D(2)
        self.stream_ready = True
        self.listed = {"BTCUSDT": "BTC-USDT"}
        self.catalog_ready = True

    def catalog_status(self):
        return {"status": "ready" if self.catalog_ready else "stale", "symbols": sorted(self.listed)}

    def require_current_pair(self, sym, inst):
        if not self.catalog_ready or self.listed.get(sym) != inst["symbol"]:
            raise VenueError("Contract outside current verified coverage.")

    def private_stream(self, uid):
        return self

    def start(self):
        pass

    def checkpoint(self, timeout=0):
        return 1 if self.stream_ready else None

    def confirm(self, token):
        return token == 1 and self.stream_ready

    current = confirm

    def reconciliation_reason(self):
        return "BingX private stream is connecting. Live entries await reconciliation."

    def account(self, symbols):
        return {
            "accountId": "abcd1234",
            "equity": D("1030.25"),
            "available": self.free,
            "oneWay": self.mode,
            "canTrade": self.can_trade,
            "leverages": {s: self.leverage for s in symbols},
            "positions": list(self.positions),
            "openOrders": [v for v in self.orders.values() if v["status"] in ("partial", "open")],
            "takerFee": D(".001"),
        }

    def instrument(self, sym):
        if not self.catalog_ready or sym not in self.listed:
            raise VenueError("Contract outside current verified coverage.")
        return {
            "symbol": self.listed[sym],
            "step": D(".001"),
            "tick": D(".01"),
            "minQty": D(".001"),
            "minNotional": D(5),
            "sourceListing": [137, 100],
            "targetLaunchTimeMs": 200,
            "maxQty": None,
            "version": "btc-v1",
            "canOpen": True,
            "canClose": True,
        }

    def exit_instrument(self, native, version):
        self.assert_mapping = (native, version)
        return {
            "symbol": native,
            "version": version,
            "canClose": True,
            "step": D(".001"),
            "tick": D(".01"),
            "minQty": D(".001"),
            "maxQty": None,
        }

    def book(self, sym):
        return {
            "time": self.clock() - (5000 if self.stale else 0),
            "receivedAt": self.clock(),
            "bids": [(D(100), D(10))],
            "asks": [(D("100.05"), D(10))],
        }

    signal_book = book

    def place(self, sym, side, qty, price, client_id, reduce_only, *, time_in_force="IOC", entry_expires_at=None):
        if not self.allowed[-1]:
            raise AssertionError("write in observe mode")
        if entry_expires_at is not None and self.clock() >= entry_expires_at:
            raise AssertionError("Attempted entry after signal expiry")
        self.calls.append((sym, side, qty, price, client_id, reduce_only))
        order = {
            "symbol": sym,
            "orderType": "LIMIT" if price is not None else "MARKET",
            "price": price,
            "reduceOnly": reduce_only,
            "timeInForce": time_in_force if price is not None else None,
            "side": side,
            "quantity": qty,
            "clientId": client_id,
            "orderId": str(len(self.calls)),
            "status": "open",
            "filledQty": D(0),
        }
        self.orders[client_id] = order
        if self.fail_after_send:
            self.fail_after_send = False
            raise TimeoutError()
        return order["orderId"]

    def order(self, sym, client_id):
        return None if self.hidden else self.orders.get(client_id)

    def fills(self, sym, start, end):
        return [f for f in self.executions if f["symbol"] == sym and start <= f["time"] <= end]

    def funding(self, sym, start, end):
        return [f for f in self.funding_items if f["symbol"] == sym and start <= f["time"] <= end]

    def fill(self, client_id, qty, terminal):
        order = self.orders[client_id]
        order["filledQty"] += qty
        order["status"] = terminal
        position = next((p for p in self.positions if p["symbol"] == order["symbol"]), None)
        net = position["quantity"] * (1 if position["side"] == "long" else -1) if position else D(0)
        net += qty * (1 if order["side"] == "buy" else -1)
        self.positions = [p for p in self.positions if p["symbol"] != order["symbol"]]
        if net:
            self.positions.append(
                {
                    "symbol": order["symbol"],
                    "side": "long" if net > 0 else "short",
                    "quantity": abs(net),
                    "markPrice": D(100),
                    "unrealizedPnl": "0.102",
                    "leverage": 2,
                }
            )
        self.executions.append(
            {
                "symbol": order["symbol"],
                "side": order["side"],
                "orderId": order["orderId"],
                "id": str(len(self.executions) + 1),
                "time": self.clock(),
                "qty": qty,
                "fee": ".03",
                "feeAsset": "USDT",
                "price": "100",
                "pnl": "0",
            }
        )

    def cancel(self, symbol, client_id):
        self.cancellations.append((symbol, client_id))
        self.orders[client_id]["status"] = "cancelled"


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = open_ledger(self.root / "live")
        self.addCleanup(lambda: self.db.close())
        self.path = self.root / "signals.sqlite3"
        self.src = sqlite3.connect(self.path)
        self.addCleanup(self.src.close)
        self.src.executescript("""
          CREATE TABLE live_signal_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,payload TEXT);
          CREATE TABLE live_signal_producer(id INTEGER PRIMARY KEY,heartbeat_ms INTEGER,schema_version INTEGER);
        """)
        self.factory = self.root / "factory.json"
        self.publish_policy()
        (self.root / "control.lock").touch()
        with closing(sqlite3.connect(self.root / "control.sqlite3")) as control:
            control.execute("""CREATE TABLE commands(revision INTEGER PRIMARY KEY, request_id TEXT,
                             command TEXT, policy TEXT, accepted TEXT)""")
        self.t = 100 * BAR - 500
        self.v = SimulatedVenue(lambda: self.t)
        self.beat()

    def publish_policy(self, **changes):
        limits = {k: v for k, v in POLICY.items() if k != "symbols"} | changes
        native = {
            "version": 1,
            "source": "algomaker",
            "preset": "test-preset",
            "campaignId": "first",
            "sizing": "fixed_quote",
            "balanceCap": "availableAtAuthorization",
            "universe": "bybit_linear_usdt_perpetuals",
            "limits": limits,
        }
        self.factory.write_text(
            json.dumps(
                {
                    "campaign_id": "first",
                    "profile": {
                        "fixed_quote_usdt": limits["orderCapUsdt"],
                        "execution_policy": native,
                        "campaign_id": "first",
                    },
                }
            )
        )

    def policy_ref(self):
        account = self.db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()
        return read_proposal(self.factory, account)[0]["policyRef"]

    def beat(self):
        with self.src:
            self.src.execute("INSERT OR REPLACE INTO live_signal_producer VALUES (1,?,1)", (self.t,))
        self.db.execute("UPDATE meta SET heartbeat=?", (self.t,))
        self.db.execute("INSERT OR REPLACE INTO policy_worker VALUES(1,?)", (self.t,))
        self.db.execute("INSERT OR REPLACE INTO allocation_worker VALUES(1,?)", (self.t,))

    def adapter(self, config, allow_writes):
        self.v.allowed.append(allow_writes)
        return self.v

    def cmd(self, action, **fields):
        if action in ("arm", "watch") and not fields:
            fields["policyRef"] = self.policy_ref()
        r = {
            "requestId": str(uuid4()),
            "expectedRevision": self.db.execute("SELECT revision FROM meta").fetchone()[0],
            "action": action,
            "accountId": "desk",
            **fields,
        }
        self.apply(r)
        if action == "connect":
            self.configure_split()
        return r

    def configure_split(self):
        from execution.store import account_binding
        account = self.db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()
        half = str(self.v.free / 2)
        self.db.execute("INSERT OR IGNORE INTO balance_allocations VALUES(?,?,?,?)",
                        ("desk", account_binding(account), half, half))

    def apply(self, r):
        return command(self.db, {"desk": CFG}, r, self.path, self.factory, self.adapter, lambda: self.t)

    def cycle(self):
        cycle_account(self.db, CFG, self.path, self.factory, self.adapter, lambda: self.t)
        return projection(self.db, {"desk": CFG})["accounts"][0]

    def connect_arm(self):
        self.cmd("connect")
        return self.cmd("arm")

    def test_account_failure_survives_collection_gaps_and_is_clear_only_after_a_complete_cycle(self):
        self.connect_arm()
        with patch("execution.engine.bound_selection", side_effect=KeyError("private-value")):
            first = self.cycle()["error"]
            self.assertRegex(first, r"^Execution account cycle failed: KeyError at engine\.py:\d+\.$")
            self.assertEqual(self.cycle()["error"], first)
        self.assertIsNone(self.cycle()["error"])
        with patch("execution.engine.bound_selection", side_effect=KeyError("private-value")):
            self.t += 1
            self.assertEqual(self.cycle()["error"], first)
        recorded = self.db.execute("SELECT reason,time FROM account_errors ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in recorded], [(first, self.t-1), (first, self.t)])
        self.assertEqual(self.v.calls, [])

    def test_exchange_order_blocks_its_contract_and_snapshot_keeps_updating(self):
        self.connect_arm()
        self.add_signal()
        public_order = {"symbol": "BTC-USDT", "orderId": "1234", "side": "sell", "status": "open",
                        "quantity": "1", "filledQty": "0"}
        self.v.orders["external"] = {**public_order, "clientId": "", "privateExtra": "omitted", "orderType": "LIMIT",
                                     "price": "101", "timeInForce": "GTC", "reduceOnly": True}
        public_order.update(orderType="LIMIT", limitPrice="101", timeInForce="GTC", reduceOnly=True)
        for free in ("750", "740"):
            self.t += 1000
            self.v.free = D(free)
            held = self.cycle()
            self.assertIsNone(held["entryHold"])
            self.assertIn("exchange order already occupies this contract", held["activity"][0]["reason"])
            self.assertEqual(held["unattributedOpenOrders"], [public_order])
            self.assertEqual(held["available"], free)
            self.assertEqual(held["positionSnapshotMs"], self.t)
            self.assertEqual(held["lastReconciledMs"], self.t)
            self.assertEqual(held["orders"], [])
            self.assertEqual(held["exchangeExecutions"], [])
            self.assertEqual(self.v.calls, [])
            self.assertEqual(self.v.cancellations, [])
        self.v.orders["external"]["status"] = "cancelled"
        resumed = self.cycle()
        self.assertIsNone(resumed["entryHold"])
        self.assertEqual(resumed["lastReconciledMs"], self.t)
        self.assertEqual(self.v.calls, [])
        self.add_signal(101 * BAR)
        self.cycle()
        self.assertEqual(len(self.v.calls), 1)
        # The new syfra order also appears in the next account snapshot.
        self.assertEqual(self.cycle()["unattributedOpenOrders"], [])

    def test_unattributed_order_projection_requires_matching_account_identity(self):
        self.connect_arm()
        self.v.orders["external"] = {"symbol": "BTC-USDT", "orderId": "1234", "clientId": "",
                                     "side": "sell", "status": "open", "quantity": "1", "filledQty": "0"}
        self.assertEqual(len(self.cycle()["unattributedOpenOrders"]), 1)
        for config in ({}, {"desk": {**CFG, "environment": "mainnet"}}):
            changed = projection(self.db, config)["accounts"][0]
            self.assertIsNone(changed["entryHold"])
            self.assertEqual(changed["unattributedOpenOrders"], [])
        self.db.execute("UPDATE accounts SET uid='replacement' WHERE id='desk'")
        changed = projection(self.db, {"desk": CFG})["accounts"][0]
        self.assertIsNone(changed["entryHold"])
        self.assertEqual(changed["unattributedOpenOrders"], [])

    def test_pending_order_projects_fresh_account_data_without_resuming_entries(self):
        self.connect_arm()
        self.add_signal()
        placed = self.cycle()
        client = placed["orders"][0]["clientId"]
        native = self.v.orders.pop(client)
        self.v.free = D("740")
        self.t += 1000
        pending = self.cycle()
        self.assertEqual(pending["entryHold"], "order-pending-reconciliation")
        self.assertEqual(pending["orders"][0]["status"], "unknown")
        self.assertEqual(pending["available"], "740")
        self.assertEqual(pending["positionSnapshotMs"], self.t)
        self.assertEqual(pending["lastReconciledMs"], placed["lastReconciledMs"])
        self.assertEqual(len(self.v.calls), 1)
        self.assertIsNone(projection(self.db, {})["accounts"][0]["entryHold"])
        self.v.orders[client] = {**native, "status": "cancelled"}
        self.assertIsNone(self.cycle()["entryHold"])

    def test_error_handoff_is_bounded_and_preserves_monotonic_ids(self):
        self.cmd("connect")
        reasons = ["Bybit signal publisher is unavailable or stale.", "Stale market quote."]
        for n in range(505):
            record_account_error(self.db, "desk", reasons[n % 2], self.t+n)
        record_account_error(self.db, "desk", "Unrecognized value with private content", self.t+505)
        self.assertEqual(tuple(self.db.execute(
            "SELECT count(*),min(id),max(id) FROM account_errors"
        ).fetchone()), (500, 7, 506))
        self.assertEqual(self.db.execute("SELECT reason FROM account_errors WHERE id=506").fetchone()[0],
                         "The executor reported an account error.")

    def add_signal(self, bar=100 * BAR, symbol="BTCUSDT", side="long", campaign="first"):
        row = {
            "schema_version": 1,
            "campaign_id": campaign,
            "signal_symbol": symbol,
            "side": side,
            "bar_end_ms": bar,
            "available_at_ms": bar + 10,
            "valid_until_ms": bar + 60010,
            "signal_venue": "bybit",
            "signal_product": "linear_perpetual_usdt",
            "price_basis": "LAST",
            "perspective": "as_known",
            "entry_receipt_id": "r" + str(bar),
            "side_receipt_id": "side" + str(bar),
            "bybit_reference_at_ms": bar,
            "bybit_reference_price": "100",
            "listing_version": [137, 100],
            "eligible_strategies": [
                {
                    "strategy_id": symbol + ":t8",
                    "hold_bars": 8,
                    "net_gains_usdt": "12.00001",
                    "net_losses_usdt": "10",
                    "enrolled_at_ms": 0,
                },
                {
                    "strategy_id": symbol + ":t16",
                    "hold_bars": 16,
                    "net_gains_usdt": "12.00002",
                    "net_losses_usdt": "10",
                    "enrolled_at_ms": 0,
                },
            ],
        }
        with self.src:
            self.src.execute("INSERT INTO live_signal_events(payload) VALUES(?)", (json.dumps(row),))
        self.t = bar + 60
        self.beat()

    def test_connect_observe_no_orders_or_balance_assumptions(self):
        self.cmd("connect")
        self.add_signal()
        status = self.cycle()
        self.assertEqual(status["equity"], "1030.25")
        self.assertEqual(self.v.calls, [])
        self.assertFalse(any(self.v.allowed))
        self.assertEqual(status["mode"], "observe")
        self.assertNotIn("abcd1234", json.dumps({k: v for k, v in status.items() if k != "accountTag"}))

    def test_bingx_subscription_follows_new_listings_and_exits_after_removal(self):
        self.cmd("connect")
        self.v.catalog_ready = False
        with self.assertRaisesRegex(ExecutionError, "fresh BingX catalog"):
            self.cmd("arm")
        self.v.catalog_ready = True
        self.cmd("arm")
        self.add_signal(symbol="LINKUSDT")
        self.assertIn("outside current verified coverage", self.cycle()["activity"][0]["reason"])
        self.v.listed["LINKUSDT"] = "LINK-USDT"
        self.db.close()
        self.db = open_ledger(self.root / "live")
        self.add_signal(101 * BAR, symbol="LINKUSDT")
        order = self.cycle()["orders"][0]
        self.assertEqual(order["symbol"], "LINK-USDT")
        self.assertEqual(len(self.v.calls), 1)
        self.v.fill(order["clientId"], D(order["quantity"]), "filled")
        self.v.listed.pop("LINKUSDT")
        self.v.catalog_ready = False
        self.add_signal(117 * BAR, symbol="LINKUSDT")
        self.cycle()
        self.assertEqual(len(self.v.calls), 2)
        symbol, side, quantity, _, _, reduce_only = self.v.calls[-1]
        self.assertEqual(
            (symbol, side, quantity, reduce_only), ("LINK-USDT", "sell", D(order["quantity"]), True)
        )

    def test_bingx_validates_current_leverage_for_the_signal_side_before_reserving(self):
        self.publish_policy(maxLeverage="1")
        self.v.listed["ATOMUSDT"] = "ATOM-USDT"
        self.connect_arm()
        for bar, setting, side, expected in (
            (100, {"long": 20, "short": 20}, "short",
             "Leverage exceeds the authorized maximum for ATOM-USDT SHORT. Observed 20x, maximum 1x."),
            (101, {"long": 1}, "short", "Leverage unverified for ATOM-USDT SHORT. Authorized maximum 1x."),
            (102, {"long": 20, "short": 1}, "long",
             "Leverage exceeds the authorized maximum for ATOM-USDT LONG. Observed 20x, maximum 1x."),
        ):
            with self.subTest(setting=setting, side=side):
                self.v.leverage = setting
                self.add_signal(bar * BAR, symbol="ATOMUSDT", side=side)
                state = self.cycle()
                self.assertEqual(state["activity"][0]["reason"], expected)
                self.assertEqual(state["orders"], [])
                self.assertEqual(self.v.calls, [])
        self.add_signal(103 * BAR, symbol="ATOMUSDT", side="short")
        self.cycle()
        self.assertEqual([call[:2] for call in self.v.calls], [("ATOM-USDT", "sell")])

    def test_exact_leverage_requires_updated_worker_and_checks_signal_side(self):
        self.publish_policy(maxLeverage="10", requireLeverage10x=True)
        self.cmd("connect")
        with self.assertRaisesRegex(ExecutionError, "Política AlgoMaker inválida"):
            self.policy_ref()
        stored = json.loads(self.factory.read_text())
        stored["profile"]["research_profile"] = {"requireLeverage10x": True}
        self.factory.write_text(json.dumps(stored))
        with self.assertRaisesRegex(ExecutionError, "Reload the executor"):
            self.cmd("arm")
        self.db.execute("INSERT OR REPLACE INTO technical_worker VALUES(1,?)", (self.t,))
        self.cmd("arm")
        for n, setting in enumerate(({"long": 10, "short": 1}, {"long": 10, "short": 11})):
            self.v.leverage = setting
            self.add_signal((100+n) * BAR, side="short")
            self.assertIn("Confirmed leverage of 10x", self.cycle()["activity"][0]["reason"])
            self.assertEqual(self.v.calls, [])
        self.v.leverage = {"long": 1, "short": 10}
        self.add_signal(102 * BAR, side="short")
        self.cycle()
        self.assertEqual([call[:2] for call in self.v.calls], [("BTC-USDT", "sell")])

    def test_arming_an_explicit_contract_checks_both_sides(self):
        self.cmd("connect")
        self.v.leverage = {"long": 1, "short": 3}
        with patch("execution.engine.proposal_for_account", return_value=({"policy": POLICY}, None)):
            with self.assertRaisesRegex(ExecutionError, "BTC-USDT SHORT. Observed 3x, maximum 2x"):
                self.cmd("arm")
        self.assertEqual(self.cycle()["mode"], "observe")
        self.assertEqual(self.v.calls, [])

    def test_new_bingx_pairs_do_not_expand_an_existing_explicit_policy(self):
        self.connect_arm()
        # Ledger created by a previous operator-authorized manual subscription.
        self.db.execute("UPDATE accounts SET policy=?", (json.dumps(POLICY),))
        self.db.execute("DELETE FROM policy_subscriptions")
        self.v.listed["LINKUSDT"] = "LINK-USDT"
        self.add_signal(symbol="LINKUSDT")
        self.assertIn("outside the authorization", self.cycle()["activity"][0]["reason"])
        self.assertFalse(self.v.calls)
        with self.assertRaises(ExecutionError):
            validate_policy({**POLICY, "universe": "intersection"}, venue="bingx")
        with self.assertRaises(ExecutionError):
            validate_policy({**POLICY, "symbols": [], "universe": "intersection"}, venue="bybit")

    def test_income_quota_keeps_live_fills_and_external_target_then_recovers_once(self):
        from execution.wallet_view import wallet_ledger
        from execution.external_closes import require_lot_ownership
        self.connect_arm()
        self.add_signal(side="short")
        entry = self.cycle()["orders"][0]
        self.v.fill(entry["clientId"], D(entry["quantity"]), "filled")
        target = dict(orderId="external", clientId="", symbol="BTC-USDT", status="open", side="buy",
                      orderType="TAKE_PROFIT_MARKET", quantity=D(0), filledQty=D(0),
                      closePosition=True, reduceOnly=True, stopPrice=D("95"), workingType="MARK_PRICE")
        self.v.orders["external"] = target.copy()
        start = self.t
        self.t += 1
        throttle = VenueAPIError("bingx", "100410", "BingX GET /openApi/swap/v2/user/income: API code 100410")
        with patch.object(self.v, "funding", side_effect=throttle) as funding:
            state = self.cycle()
            self.assertIsNone(state["error"])
            self.assertIsNone(state["entryHold"])
            self.assertEqual(state["lastReconciledMs"], self.t)
            self.assertEqual(state["fundingPendingSymbols"], ["BTC-USDT"])
            self.assertEqual(state["unattributedOpenOrders"][0]["orderId"], "external")
            self.assertEqual(state["unattributedOpenOrders"][0]["stopPrice"], "95")
            self.assertEqual(state["unattributedOpenOrders"][0]["workingType"], "MARK_PRICE")
            self.assertTrue(state["unattributedOpenOrders"][0]["closePosition"])
            self.assertEqual(len(state["fills"]), 1)
            require_lot_ownership(self.db, "desk", "BTC-USDT", entry["clientId"], self.t)
            self.assertFalse((wallet_ledger(self.db, "desk", self.t) or {}).get("all"))
            first = funding.call_args.args[1]
            self.db.close()
            self.db = open_ledger(self.root / "live")
            self.t += 75_000
            self.beat()
            self.assertIsNone(self.cycle()["error"])
            self.assertEqual(funding.call_args.args[1], first)
        self.v.funding_items = [dict(id="late", symbol="BTC-USDT", amount="0.04", asset="USDT", time=start)]
        for _ in range(2):
            state = self.cycle()
            self.assertEqual(state["fundingPendingSymbols"], [])
            self.assertEqual(len(state["funding"]), 1)
        self.assertEqual(len(self.v.calls), 1)
        self.assertEqual(self.v.orders["external"], target)
        self.assertFalse(self.v.cancellations)
        self.t += 1
        self.v.fill("external", D(entry["quantity"]), "filled")
        self.t += 1
        with patch.object(self.v, "funding", side_effect=throttle):
            closed = self.cycle()
            self.assertIsNone(closed["error"])
            self.assertEqual(closed["positions"], [])
            self.assertEqual(len(closed["fills"]), 2)
            self.assertEqual(self.db.execute("SELECT count(*) FROM external_close_fills").fetchone()[0], 1)
            self.assertIsNone(wallet_ledger(self.db, "desk", self.t)["all"])
        self.assertEqual(self.cycle()["fundingPendingSymbols"], [])
        self.assertIsNotNone(wallet_ledger(self.db, "desk", self.t)["all"])
        self.assertEqual(len(self.v.calls), 1)
        self.assertFalse(self.v.cancellations)

    def test_income_quota_does_not_expire_another_contract_or_replay_late_signals(self):
        self.v.listed.update(ETHUSDT="ETH-USDT", SOLUSDT="SOL-USDT")
        self.connect_arm()
        self.add_signal(side="short")
        first = self.cycle()["orders"][0]
        self.v.fill(first["clientId"], D(first["quantity"]), "filled")
        self.cycle()
        bar = 101 * BAR
        self.add_signal(bar, symbol="ETHUSDT")
        self.add_signal(bar, symbol="SOLUSDT")
        with self.src:
            for seq, raw in self.src.execute("SELECT seq,payload FROM live_signal_events WHERE seq>1").fetchall():
                event = dict(json.loads(raw), available_at_ms=bar + 2754, entry_window_seconds=120,
                             valid_until_ms=bar + 120001, entry_receipt_id=f"distinct-{seq}")
                if seq == 3:
                    event["valid_until_ms"] = bar + 3000
                self.src.execute("UPDATE live_signal_events SET payload=? WHERE seq=?", (json.dumps(event), seq))
        self.t = bar + 3000
        self.beat()
        refusal = VenueAPIError("bingx", "100410", "BingX GET /openApi/swap/v2/user/income: API code 100410")
        with patch.object(self.v, "funding", side_effect=refusal):
            state = self.cycle()
            self.assertIsNone(state["error"])
            self.assertIn("BTC-USDT", state["fundingPendingSymbols"])
            self.assertEqual([c[0] for c in self.v.calls], ["BTC-USDT", "ETH-USDT"])
            self.assertIn("expired", self.db.execute("SELECT reason FROM decisions WHERE seq=3").fetchone()[0])
        self.t = bar + 300441
        self.beat()
        self.assertEqual(self.cycle()["fundingPendingSymbols"], [])
        self.assertEqual(len(self.v.calls), 2)

    def test_income_quota_allows_timed_reduction_but_missing_fills_still_block(self):
        self.connect_arm()
        self.add_signal()
        entry = self.cycle()["orders"][0]
        self.v.fill(entry["clientId"], D(entry["quantity"]), "filled")
        self.cycle()
        self.cmd("disarm")
        self.t = 116 * BAR
        error = VenueAPIError("bingx", "100410", "BingX GET /openApi/swap/v2/user/income: API code 100410")
        with patch.object(self.v, "fills", side_effect=VenueAPIError("bingx", "100410", "Fill quota")):
            self.assertTrue(self.cycle()["error"])
            self.assertEqual(len(self.v.calls), 1)
        with patch.object(self.v, "funding", side_effect=error):
            state = self.cycle()
            self.assertIsNone(state["error"])
            self.assertEqual(len(self.v.calls), 2)
            self.assertTrue(self.v.calls[-1][-1])
            self.v.fill(self.v.calls[-1][4], D(entry["quantity"]), "filled")
            closed = self.cycle()
            self.assertEqual(closed["positions"], [])
            self.assertIsNone(closed["positionField"]["records"][0].get("netPnl"))
        self.assertEqual(self.cycle()["fundingPendingSymbols"], [])
        self.assertEqual(len(self.v.calls), 2)

    def test_bingx_manages_due_position_and_pending_order_before_unavailable_archive(self):
        self.v.listed.update(LINKUSDT="LINK-USDT", ADAUSDT="ADA-USDT")
        self.cmd("connect")
        self.cmd("arm")
        self.add_signal(symbol="ADAUSDT")
        old = self.cycle()["orders"][0]
        self.v.cancel(old["symbol"], old["clientId"])
        self.cycle()
        self.add_signal(101 * BAR)
        btc = self.cycle()["orders"][0]
        self.v.fill(btc["clientId"], D(btc["quantity"]), "filled")
        self.add_signal(101 * BAR, symbol="LINKUSDT")
        link = self.cycle()["orders"][0]
        self.t = 117 * BAR
        self.beat()
        history = []
        real_funding = self.v.funding

        def funding(symbol, start, end):
            history.append(symbol)
            if symbol == old["symbol"]:
                self.assertIn(("LINK-USDT", link["clientId"]), self.v.cancellations)
                self.assertEqual((self.v.calls[-1][0], self.v.calls[-1][-1]), ("BTC-USDT", True))
                raise VenueError("Archived settlement temporarily unavailable.")
            return real_funding(symbol, start, end)

        with patch.object(self.v, "funding", side_effect=funding):
            state = self.cycle()
        self.assertEqual(history, ["BTC-USDT", "LINK-USDT", "ADA-USDT"])
        self.assertIsNone(state["error"])
        self.assertEqual(
            state["historyBackfillIssue"],
            {"symbol": "ADA-USDT", "reason": "Archived settlement temporarily unavailable."},
        )

    def test_bingx_archived_rotation_survives_restart_and_recovers_original_range(self):
        self.cmd("connect")
        archived = ["ADA-USDT", "DOT-USDT", "XLM-USDT"]
        last = 100_000
        self.db.executemany(
            "INSERT INTO history_cursor VALUES('desk',?,?)", [(symbol, last) for symbol in archived]
        )
        self.t = 3 * 86_400_000
        self.v.funding_items = [
            {"symbol": archived[0], "id": "late", "asset": "USDT", "amount": "0.07", "time": last - 500}
        ]
        reads = []
        real_funding = self.v.funding

        def funding(symbol, start, end):
            reads.append((symbol, start, end))
            if len(reads) == 1:
                raise VenueError("Archive timed out.")
            return real_funding(symbol, start, end)

        with patch.object(self.v, "funding", side_effect=funding):
            self.cycle()
            self.assertEqual(
                self.db.execute(
                    "SELECT until_ms FROM history_cursor WHERE symbol=?", (archived[0],)
                ).fetchone()[0],
                last,
            )
            self.db.close()
            self.db = open_ledger(self.root / "live")
            for _ in range(6):
                state = self.cycle()
        self.assertEqual([x[0] for x in reads], archived * 2 + archived[:1])
        self.assertEqual(reads[0], reads[3])
        self.assertEqual(reads[0][1], last - 60_000)
        self.assertTrue(all(0 <= end - start < 86_400_000 for _, start, end in reads))
        self.assertEqual(reads[-1][1], reads[3][2] - 60_000)
        self.assertIsNone(state["historyBackfillIssue"])
        self.assertEqual([item["id"] for item in state["funding"]], ["late"])

    def test_slow_bingx_signal_batch_resumes_from_last_decided_receipt(self):
        self.connect_arm()
        for _ in range(3):
            self.add_signal()
        with patch("execution.engine.time.monotonic", side_effect=[0, 6]):
            state = self.cycle()
        self.assertEqual(len(state["activity"]), 1)
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 1)
        state = self.cycle()
        self.assertEqual(len(state["activity"]), 3)
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 3)
        self.assertEqual(len(self.v.calls), 1)

    def test_flat_worker_picks_up_receipt_published_during_declined_preflight(self):
        self.connect_arm()
        self.add_signal(symbol="MISSINGUSDT")
        instrument = self.v.instrument
        def lookup(symbol):
            if symbol == "MISSINGUSDT":
                self.add_signal(symbol="BTCUSDT")
                self.t += 6_000  # longer than a normal batch slice, inside this bar's entry window
            return instrument(symbol)

        with (patch.object(self.v, "instrument", side_effect=lookup),
              patch("execution.engine.time.monotonic", side_effect=lambda: self.t / 1000),
              patch("execution.engine.backfill_archived") as archive):
            cycle_account(self.db, CFG, self.path, self.factory, self.adapter, lambda: self.t, wait_for_signals=True)
            self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 2)
            self.assertEqual([call[0] for call in self.v.calls], ["BTC-USDT"])
            archive.assert_not_called()
            self.t += 50_000
            self.beat()
            cycle_account(self.db, CFG, self.path, self.factory, self.adapter, lambda: self.t, wait_for_signals=True)
            archive.assert_called_once()

    def test_private_event_yields_the_remaining_queue_to_a_fresh_reconciliation(self):
        self.connect_arm()
        self.v.listed["ETHUSDT"] = "ETH-USDT"
        self.add_signal()
        self.add_signal(symbol="ETHUSDT")
        place = self.v.place
        def changed(*args, **kw):
            result = place(*args, **kw)
            self.v.stream_ready = False
            return result
        with patch.object(self.v, "place", side_effect=changed):
            cycle_account(self.db, CFG, self.path, self.factory, self.adapter, lambda: self.t, wait_for_signals=True)
        self.assertEqual(len(self.v.calls), 1)
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 1)
        self.v.stream_ready = True
        self.cycle()
        self.assertEqual([call[0] for call in self.v.calls], ["BTC-USDT", "ETH-USDT"])

    def test_active_order_allows_committed_next_signal_without_waiting_or_overallocating(self):
        self.connect_arm()
        self.v.listed.update(ETHUSDT="ETH-USDT", SOLUSDT="SOL-USDT")
        self.add_signal()
        place = self.v.place
        def publish_during_ack(*args, **kwargs):
            result = place(*args, **kwargs)
            if len(self.v.calls) == 1:
                self.add_signal(symbol="ETHUSDT")
                self.add_signal(symbol="SOLUSDT")
            return result
        with patch.object(self.v, "place", side_effect=publish_during_ack), patch("execution.engine.time.sleep") as sleep:
            cycle_account(self.db, CFG, self.path, self.factory, self.adapter, lambda: self.t, wait_for_signals=True)
        sleep.assert_not_called()
        self.assertEqual([call[0] for call in self.v.calls], ["BTC-USDT", "ETH-USDT"])
        reason, = self.db.execute("SELECT reason FROM decisions WHERE seq=3").fetchone()
        self.assertIn("already reserved", reason)

    def test_bingx_reopening_a_symbol_requires_its_own_recoverable_history(self):
        self.cmd("connect")
        self.cmd("arm")
        self.v.listed.update(ETHUSDT="ETH-USDT", XLMUSDT="XLM-USDT")
        self.db.executemany(
            "INSERT INTO history_cursor VALUES('desk',?,?)",
            [("ADA-USDT", 10_000), ("ETH-USDT", 10_000), ("XLM-USDT", 1100 * BAR)],
        )
        self.db.execute("INSERT INTO history_backfill VALUES('desk','XLM-USDT',1,'Archive offline.')")
        for sym in ("ETHUSDT", "XLMUSDT", "BTCUSDT"):
            self.add_signal(1101 * BAR, symbol=sym)
        state = self.cycle()
        self.assertIn("retention", state["activity"][2]["reason"])
        self.assertIn("Archive offline", state["activity"][1]["reason"])
        self.assertEqual([call[0] for call in self.v.calls], ["BTC-USDT"])

    def test_bingx_removal_between_reservation_and_dispatch_skips_post(self):
        self.connect_arm()
        self.add_signal()

        @contextmanager
        def refresh_before_dispatch(*_):
            self.v.listed.clear()
            yield

        with patch("execution.engine.dispatch_lock", refresh_before_dispatch):
            account = self.cycle()
        self.assertFalse(self.v.calls)
        self.assertEqual(account["orders"][0]["status"], "rejected")
        self.assertIn("coverage", account["activity"][0]["reason"])

    def test_worker_consumes_the_monitors_persisted_envelope(self):
        bar = 100 * BAR
        spec = {
            "campaign_id": "first",
            "symbol": "BTCUSDT",
            "strategy_id": "BTCUSDT:t8",
            "hold_bars": 8,
            "net_gains_usdt": "3.5",
            "net_losses_usdt": "1",
            "rule_version": "v5",
            "zone_source": "pivot_proxy",
        }
        self.path = self.root / "monitor" / "signals.sqlite3"
        with closing(sqlite3.connect(self.root / "wallet.sqlite3")) as wallet:
            signal_outbox.attach(wallet, self.root)
            signal_outbox.pending(wallet, "first", [spec], self.t, bar - BAR)
            self.connect_arm()
            self.t = bar + 100
            enrolled = signal_outbox.pending(wallet, "first", [spec], self.t, bar)
            signal = {
                "side": "short",
                "bar_end": bar,
                "entry_key": "shared",
                "entry_receipt_id": "original",
                "bybit_reference_price": "100",
                "listing_version": [137, 100],
                "receipts": {
                    "short": {
                        "outcome": "PASS",
                        "id": "side-receipt",
                        "available_at": self.t,
                        "valid_until": bar + 60_000,
                    }
                },
            }
            with wallet:
                signal_outbox.record(
                    wallet, spec, signal, [signal_outbox.variant(*item) for item in enrolled]
                )
        self.cycle()
        result = self.cycle()
        self.assertEqual(len(result["orders"]), 1)
        order = result["orders"][0]
        self.assertEqual(
            (order["receiptId"], order["strategyId"], order["side"]), ("original", "BTCUSDT:t8", "sell")
        )
        self.assertEqual(order["exitDueMs"], bar + 8 * BAR)
        self.assertEqual(len(self.v.calls), 1)

    def test_watch_uses_read_only_market_and_persists_hypotheses_across_restart(self):
        self.v.can_trade = False
        self.cmd("connect")
        self.cmd("watch")
        self.add_signal()
        self.add_signal()
        account = self.cycle()
        self.assertTrue(account["observing"])
        self.assertEqual(account["mode"], "observe")
        self.assertEqual(len(account["activity"]), 2)
        repeated, hypothesis = account["activity"]
        self.assertIn("already recorded", repeated["reason"])
        self.assertIsNone(repeated["limitPrice"])
        self.assertTrue(hypothesis["hypothetical"])
        self.assertEqual(hypothesis["strategyId"], "BTCUSDT:t16")
        self.assertEqual(hypothesis["delayMs"], 50)
        self.assertGreater(D(hypothesis["quantity"]), 0)
        self.assertLessEqual(D(hypothesis["quantity"]) * D(hypothesis["limitPrice"]), D(100))
        self.db.close()
        self.db = open_ledger(self.root / "live")
        restarted = self.cycle()
        self.assertEqual(restarted["activity"], account["activity"])
        self.assertEqual(restarted["equity"], "1030.25")
        self.assertFalse(any(self.v.allowed))
        self.assertFalse(
            self.v.calls or self.v.cancellations or restarted["orders"] or restarted["positions"]
        )
        self.cmd("disarm")
        self.add_signal(bar=101 * BAR)
        self.assertFalse(self.cycle()["observing"])
        self.assertEqual(self.cycle()["activity"], account["activity"])
        self.v.can_trade = True
        self.cmd("arm")
        self.assertFalse(self.cycle()["orders"])
        self.add_signal(bar=102 * BAR)
        self.assertEqual(len(self.cycle()["orders"]), 1)

    def test_bingx_watch_records_sub_warning_spread_and_listing_refusal_without_trading(self):
        self.cmd("connect")
        self.publish_policy(maxSpreadBps="4", maxSlippageBps=0, maxBasisBps=0)
        self.cmd("watch")
        self.add_signal()
        account = self.cycle()
        self.assertEqual(account["activity"][0]["reason"], "Hypothetical IOC entry")
        self.assertGreater(D(account["activity"][0]["quantity"]), 0)
        measurement = self.db.execute("SELECT spread_bps, warning FROM bingx_entry_spreads").fetchone()
        self.assertGreater(D(measurement["spread_bps"]), 4)
        self.assertLess(D(measurement["spread_bps"]), 5)
        self.assertEqual(measurement["warning"], 0)
        self.add_signal(101 * BAR)
        payload = json.loads(
            self.src.execute("SELECT payload FROM live_signal_events WHERE seq=2").fetchone()[0]
        )
        payload["listing_version"] = [138, 100]
        with self.src:
            self.src.execute("UPDATE live_signal_events SET payload=? WHERE seq=2", (json.dumps(payload),))
        self.assertIn("listing differs", self.cycle()["activity"][0]["reason"])
        self.assertEqual(self.v.calls, [])
        self.assertEqual(self.v.cancellations, [])
        self.factory.write_text('{"campaign_id":"changed"}')
        self.assertFalse(self.cycle()["observing"])

    def test_new_worker_migrates_old_ledger_and_read_only_status_needs_no_migration(self):
        self.connect_arm()
        self.add_signal()
        original = self.cycle()
        self.db.executescript("DROP TABLE observation_details; DROP TABLE watchers; DROP TABLE bybit_terminal_receipts;")
        self.db.close()
        self.db = open_ledger(self.root / "live", read_only=True)
        old = projection(self.db, {"desk": CFG})["accounts"][0]
        self.assertFalse(old["observing"])
        self.assertEqual(original["orders"], old["orders"])
        self.db.close()
        self.db = open_ledger(self.root / "live")
        self.assertFalse(self.cycle()["observing"])
        self.assertEqual(projection(self.db, {"desk": CFG})["accounts"][0]["orders"], original["orders"])

    def test_listing_validation_rejects_relisting_and_invalid_epochs(self):
        baseline = {"listing_version": [None, 100], "bar_end_ms": 200}
        require_signal_listing(baseline, {"sourceListing": [None, 100]})
        for value in ([None, 200], [None, -1], ["3", 100], [False, 100], [0, 100], [11, 100], []):
            with self.subTest(value=value), self.assertRaisesRegex(ExecutionError, "listing"):
                require_signal_listing(baseline, {"sourceListing": value})

    def test_status_on_missing_installation_uses_memory_without_creating_ledger(self):
        missing = self.root / "another" / "live"
        read = open_ledger(missing, read_only=True)
        try:
            account = projection(read, {"desk": CFG})["accounts"][0]
            self.assertEqual(account["mode"], "observe")
            self.assertFalse(account["connected"])
        finally:
            read.close()
        self.assertFalse(missing.parent.exists())

    def test_registry_changes_keep_orders_and_funding_on_the_original_account(self):
        self.connect_arm()
        self.add_signal()
        self.cycle()
        self.v.funding_items = [
            {"symbol": "BTC-USDT", "id": "fund1", "asset": "USDT", "amount": "0.04", "time": self.t}
        ]
        original = self.cycle()
        replacement = {**CFG, "id": "second", "alias": "New alias"}

        def send(configs, action, ident, **extra):
            cmd = {
                "requestId": str(uuid4()),
                "expectedRevision": self.db.execute("SELECT revision FROM meta").fetchone()[0],
                "action": action,
                "accountId": ident,
                **extra,
            }
            command(self.db, configs, cmd, self.path, self.factory, self.adapter, lambda: self.t)

        for venue, env in (("bingx", "mainnet"), ("bybit", "testnet")):
            with self.subTest(venue=venue, env=env):
                changed = {**CFG, "alias": "Replacement", "venue": venue, "environment": env}
                configs = {"desk": changed, "second": replacement}
                old, fresh = projection(self.db, configs)["accounts"]
                self.assertEqual((old["alias"], old["venue"], old["environment"]), ("Desk", "bingx", "vst"))
                self.assertFalse(old["connected"])
                self.assertIn("Restore the original", old["error"])
                self.assertEqual(old["orders"], original["orders"])
                self.assertEqual(old["funding"], original["funding"])
                self.assertTrue(old["orders"] and old["funding"])
                self.assertEqual((fresh["orders"], fresh["funding"]), ([], []))
                with self.assertRaisesRegex(ExecutionError, "another venue or environment"):
                    send(configs, "arm", "desk", policyRef=self.policy_ref())
                with self.assertRaisesRegex(ExecutionError, "another alias"):
                    send(configs, "connect", "second")
                send(configs, "disarm", "desk")
                self.assertEqual(projection(self.db, configs)["accounts"][0]["mode"], "draining")

    def test_explicit_arm_budget_and_revisions(self):
        self.cmd("connect")
        with self.assertRaisesRegex(ExecutionError, "command fields"):
            self.cmd("arm", policy={**POLICY, "budgetUsdt": "2500"})
        self.v.mode = False
        with self.assertRaisesRegex(ExecutionError, "One-way"):
            self.cmd("arm")
        self.v.mode = True
        self.t += 200000
        with self.assertRaisesRegex(ExecutionError, "stale"):
            self.cmd("arm")
        self.beat()
        original = self.cmd("arm")
        self.apply(original)  # receipt replay
        with self.assertRaisesRegex(ExecutionError, "already used"):
            self.apply({**original, "policyRef": "0" * 64})
        with self.assertRaises(ExecutionError):
            self.apply(
                {"expectedRevision": 0, "action": "disarm", "requestId": str(uuid4()), "accountId": "desk"}
            )

    def test_bingx_account_read_failure_keeps_signal_queued_until_fresh_reconciliation(self):
        self.connect_arm()
        self.add_signal()
        outage = VenueError("BingX GET /openApi/swap/v3/user/balance: transport connection failure")
        with patch.object(self.v, "account", side_effect=outage):
            self.assertEqual(self.cycle()["error"], str(outage))
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 0)
        self.assertEqual(self.v.calls, [])
        self.cycle()
        self.cycle()
        self.assertEqual(len(self.v.calls), 1)
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 1)

        self.add_signal(bar=101 * BAR)
        with patch.object(self.v, "account", side_effect=outage):
            self.cycle()
        self.t += 60_000
        self.beat()
        self.assertIn("expired", self.cycle()["activity"][0]["reason"])
        self.assertEqual(len(self.v.calls), 1)

    def test_publisher_contention_does_not_consume_a_signal_before_reservation(self):
        self.connect_arm()
        self.add_signal()
        with patch("execution.engine.producer", side_effect=[1, SignalOutboxBusy()]):
            state = self.cycle()
        self.assertEqual(state["orders"], [])
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 0)
        with patch("execution.engine.producer", side_effect=[1, 1, SignalOutboxBusy()]):
            state = self.cycle()
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 1)
        self.assertEqual(state["orders"][0]["status"], "rejected")
        self.cycle()
        self.assertEqual(self.v.calls, [])

    def test_pre_dispatch_deadline_is_checked_after_the_publisher_read(self):
        self.connect_arm()
        self.add_signal()
        count = 0

        def publisher(path, clock):
            nonlocal count
            count += 1
            if count == 3:
                self.t = 100 * BAR + 60011
            return 1

        with patch("execution.engine.producer", side_effect=publisher):
            state = self.cycle()
        self.assertEqual(self.v.calls, [])
        self.assertEqual(state["orders"][0]["status"], "rejected")
        self.assertIn("expired", state["activity"][0]["reason"])

    def test_duplicate_receipts_exact_variant_and_timeout_recovery(self):
        self.connect_arm()
        self.add_signal()
        self.add_signal()
        self.v.fail_after_send = True
        self.cycle()
        self.assertEqual(len(self.v.calls), 1)
        self.db.close()
        self.db = open_ledger(self.root / "live")
        self.v.hidden = True
        self.cycle()
        self.v.hidden = False
        self.cycle()
        self.assertEqual(len(self.v.calls), 1)
        status = self.cycle()
        self.assertEqual(status["orders"][0]["strategyId"], "BTCUSDT:t16")
        self.assertEqual(status["orders"][0]["exitDueMs"], 116 * BAR)
        self.assertEqual(status["orders"][0]["status"], "open")
        self.assertEqual(len(status["orders"]), 1)
        self.assertEqual(status["orders"][0]["orderId"], "1")

    def test_partial_then_disarm_and_timed_exit_without_signal_producer(self):
        self.connect_arm()
        self.add_signal(side="short")
        status = self.cycle()
        client = status["orders"][0]["clientId"]
        self.assertEqual(self.v.calls[0][1], "sell")
        self.v.fill(client, D(".4"), "cancelled")
        self.v.funding_items = [
            {"symbol": "BTC-USDT", "id": "fund1", "asset": "USDT", "amount": "0.04", "time": self.t}
        ]
        status = self.cycle()
        self.assertEqual(status["positions"][0]["quantity"], "0.4")
        self.cmd("disarm")
        self.assertEqual(self.cycle()["mode"], "draining")
        self.factory.unlink()
        self.src.execute("DELETE FROM live_signal_producer")
        self.src.commit()
        self.t = 116 * BAR
        status = self.cycle()
        self.assertEqual(len(self.v.calls), 2)
        _, side, qty, price, closing, reduce_only = self.v.calls[-1]
        self.assertEqual((side, qty, price, reduce_only), ("buy", D(".4"), None, True))
        self.v.fill(closing, D(".2"), "cancelled")
        self.cycle()
        self.t += 10100
        self.cycle()
        self.assertEqual(self.v.calls[-1][2], D(".2"))
        self.v.fill(self.v.calls[-1][4], D(".2"), "filled")
        status = self.cycle()
        self.assertEqual(status["mode"], "observe")
        self.assertEqual(status["positions"], [])
        self.assertEqual(len(status["fills"]), 3)
        self.assertEqual(len(status["funding"]), 1)

    def test_each_venue_reads_only_the_books_needed_for_its_policy(self):
        overlap = Barrier(2, timeout=2)

        def read(symbol):
            overlap.wait()
            return symbol

        with patch.object(self.v, "signal_book", side_effect=read), patch.object(self.v, "book", side_effect=read):
            self.assertEqual(entry_books(self.v, {"venue": "bybit", "env": "testnet"}, "BTCUSDT", "BTCUSDT"),
                             ("BTCUSDT", "BTCUSDT"))
        with patch.object(self.v, "signal_book") as reference, patch.object(self.v, "book") as destination:
            ref, dest = entry_books(self.v, {"venue": "bingx"}, "BTCUSDT", "BTC-USDT")
            self.assertIsNone(ref)
            self.assertIs(dest, destination.return_value)
            destination.assert_called_once_with("BTC-USDT")
            reference.assert_not_called()
        with patch.object(self.v, "signal_book") as reference, patch.object(self.v, "book") as destination:
            ref, dest = entry_books(self.v, {"venue": "bybit", "env": "mainnet"}, "BTCUSDT", "BTCUSDT")
            self.assertIs(ref, dest)
            destination.assert_called_once_with("BTCUSDT")
            reference.assert_not_called()

    def test_stale_bingx_depth_recaptures_and_sizes_short_from_latest_quote(self):
        self.connect_arm()
        self.add_signal(side="short")
        self.t += 5000
        initial = self.v.book("BTC-USDT")
        stale = {**initial, "time": self.t - POLICY["maxQuoteAgeMs"] - 1}
        latest = {"time": self.t + 2000, "receivedAt": self.t + 2000,
                  "bids": [(D(200), D(10))], "asks": [(D("200.05"), D(10))]}

        def wait(seconds):
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(self.db.execute("SELECT count(*) FROM orders").fetchone()[0], 0)
            self.assertEqual(seconds, 1)
            self.t += 1000

        with (patch.object(self.v, "book", side_effect=[stale, stale, latest]),
              patch("execution.engine.time.sleep", side_effect=wait) as delay):
            state = self.cycle()
        self.assertEqual(delay.call_count, 2)
        self.assertIsNone(state["error"])
        self.assertEqual(len(self.v.calls), 1)
        self.assertEqual(self.v.calls[0][1:4], ("sell", D(".499"), D("199.80")))
        self.cycle()
        self.assertEqual(len(self.v.calls), 1)

    def test_bingx_records_one_spread_warning_on_fresh_quote_and_sends_ioc(self):
        self.connect_arm()
        self.add_signal(side="short")
        self.t += 5000
        book = self.v.book("BTC-USDT")
        stale = {**book, "time": self.t - POLICY["maxQuoteAgeMs"] - 1}
        wide = {**book, "asks": [(D(103), D(10))]}
        with (patch.object(self.v, "book", side_effect=[stale, wide]) as depth,
              patch("execution.engine.time.sleep") as delay):
            state = self.cycle()
        self.assertEqual(state["activity"][0]["reason"], "entry dispatched")
        self.assertEqual(depth.call_count, 2)
        delay.assert_called_once_with(1)
        self.assertEqual(len(self.v.calls), 1)
        measurements = self.db.execute("SELECT * FROM bingx_entry_spreads").fetchall()
        self.assertEqual(len(measurements), 1)
        row = measurements[0]
        self.assertEqual((row["account"],row["campaign"],row["symbol"],row["attempt"],row["receipt"],row["at"]),
                         ("desk","first","BTCUSDT","signal:1",state["orders"][0]["receiptId"],wide["receivedAt"]))
        self.assertEqual(D(row["spread_bps"]), D(3) * 20000 / D(203))
        self.assertEqual(row["warning"], 1)

    def test_bybit_spread_cap_remains_binding_for_both_sides(self):
        book = self.v.book("BTCUSDT")
        policy = {**POLICY, "maxSpreadBps": "4"}
        for buying in (True, False):
            with self.subTest(buying=buying), self.assertRaisesRegex(ExecutionError, "Bybit execution bid/ask spread"):
                entry_terms(policy, self.v.instrument("BTCUSDT"), book, book, self.v.account([]),
                            buying, self.t, D(250), execution_venue="bybit")

    def test_bingx_optional_entry_cap_accepts_equality_and_rejects_only_above(self):
        inst = self.v.instrument("BTCUSDT")
        policy = {**POLICY, "maxSpreadBps": "4", "bingxEntrySpreadCapBps": "6"}
        for buying in (True, False):
            for half_spread in (D(".03"), D(".03001")):
                with self.subTest(buying=buying, half_spread=half_spread):
                    quotes = {**self.v.book("BTC-USDT"), "bids": [(100 - half_spread, D(10))],
                              "asks": [(100 + half_spread, D(10))]}
                    spreads = []
                    def terms():
                        return entry_terms(policy, inst, quotes, None, self.v.account([]), buying, self.t,
                                           D(250), execution_venue="bingx", note_spread=spreads.append)
                    if half_spread == D(".03"):
                        self.assertGreater(terms()[0], 0)
                    else:
                        with self.assertRaisesRegex(ExecutionError, r"Observed 6.0020 bps, maximum 6.0000"):
                            terms()
                    self.assertEqual(spreads, [half_spread * 200])

    def test_bingx_boundary_is_strict_and_depth_refusal_preserves_measurement(self):
        self.connect_arm()
        self.add_signal()
        book = {**self.v.book("BTC-USDT"), "bids": [(D(3999), D("1"))], "asks": [(D(4001), D(".00001"))]}
        with patch.object(self.v, "book", return_value=book):
            state = self.cycle()
        self.assertIn("Insufficient depth", state["activity"][0]["reason"])
        row = self.db.execute("SELECT spread_bps,warning FROM bingx_entry_spreads").fetchone()
        self.assertEqual((D(row[0]), row[1]), (D(5), 0))
        self.assertEqual(self.v.calls, [])
        self.assertEqual(state["orders"], [])

    def test_stale_quote_does_not_start_retry_that_cannot_fit_receipt_window(self):
        self.connect_arm()
        self.add_signal(side="short")
        self.t = 100 * BAR + 59_500
        self.v.stale = True
        with patch("execution.engine.time.sleep") as delay:
            state = self.cycle()
        delay.assert_not_called()
        self.assertIn("quote", state["activity"][0]["reason"].lower())
        self.assertEqual(state["orders"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM bingx_entry_spreads").fetchone()[0], 0)
        self.assertEqual(self.v.calls, [])

    def test_quote_expiring_after_reservation_is_not_sent_or_retried(self):
        self.connect_arm()
        self.add_signal(side="short")

        @contextmanager
        def slow_guard(*_):
            self.t += POLICY["maxQuoteAgeMs"] + 1
            yield

        with (patch("execution.engine.dispatch_lock", slow_guard),
              patch.object(self.v, "book", wraps=self.v.book) as read):
            state = self.cycle()
        read.assert_called_once()
        self.assertEqual(state["orders"][0]["status"], "rejected")
        self.assertIn("quote", state["activity"][0]["reason"].lower())
        self.assertEqual(self.v.calls, [])

    def test_bad_quote_expiry_and_campaign_change(self):
        self.connect_arm()
        self.add_signal()
        self.v.stale = True
        s = self.cycle()
        self.assertIn("quote", s["activity"][0]["reason"].lower())
        self.add_signal(bar=101 * BAR)
        self.t += 60000
        self.beat()
        s = self.cycle()
        self.assertIn("expired", s["activity"][0]["reason"])
        self.factory.write_text('{"campaign_id":"different"}')
        self.assertNotEqual(self.cycle()["mode"], "live")
        self.assertEqual(self.v.calls, [])

    def test_new_paper_research_keeps_live_exits_and_requires_a_new_subscription(self):
        self.connect_arm()
        self.add_signal()
        entry = self.cycle()["orders"][0]
        self.v.fill(entry["clientId"], D(".4"), "cancelled")
        self.assertEqual(len(self.cycle()["positions"]), 1)
        self.factory.write_text('{"campaign_id":"new-paper-profile"}')
        # Both an old receipt and a fresh receipt from the new research arrive on the same close.
        self.add_signal(bar=101 * BAR)
        self.add_signal(bar=101 * BAR, campaign="new-paper-profile")
        self.assertEqual(self.cycle()["mode"], "draining")
        self.assertEqual(len(self.v.calls), 1)
        self.t = entry["exitDueMs"]
        self.cycle()
        _, side, qty, _, closing, reduce_only = self.v.calls[-1]
        self.assertEqual((side, qty, reduce_only), ("sell", D(".4"), True))
        self.v.fill(closing, qty, "filled")
        self.assertEqual(self.cycle()["mode"], "observe")
        self.assertEqual(len(self.v.calls), 2)
        self.assertEqual(
            self.db.execute("SELECT campaign FROM accounts WHERE id='desk'").fetchone()[0], "first"
        )

    def test_expiry_after_reservation_releases_it_without_posting(self):
        self.connect_arm()
        self.add_signal()

        # Even a longer upstream TTL cannot authorize a dispatch after the campaign deadline.
        with self.src:
            self.src.execute(
                "UPDATE live_signal_events SET payload=json_set(payload, '$.entry_window_seconds', 15)"
            )

        @contextmanager
        def delayed_lock(*_):
            self.t = 100 * BAR + 15_001
            yield

        with patch("execution.engine.dispatch_lock", delayed_lock):
            state = self.cycle()
        self.assertEqual(self.v.calls, [])
        self.assertEqual(state["orders"][0]["status"], "rejected")
        self.assertIn("expired", state["activity"][0]["reason"])

    def test_bingx_reconnect_reconciles_before_entry(self):
        self.connect_arm()
        self.add_signal()
        self.v.stream_ready = False
        self.assertIn("stream", self.cycle()["error"])
        self.assertFalse(self.v.calls)
        self.v.stream_ready = True
        self.cycle()
        self.assertEqual(len(self.v.calls), 1)

    def test_heartbeat_gap_during_preflight_keeps_unreserved_signal_for_reconciliation(self):
        self.connect_arm()
        self.add_signal()
        with patch.object(self.v, "current", return_value=False):
            self.assertEqual(self.cycle()["error"], self.v.reconciliation_reason())
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 0)
        self.assertEqual(self.v.calls, [])
        self.cycle()
        self.cycle()
        self.assertEqual(len(self.v.calls), 1)
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 1)

    def test_signal_expiring_while_waiting_for_stream_is_not_dispatched(self):
        self.connect_arm()
        self.add_signal()
        with patch.object(self.v, "current", return_value=False):
            self.cycle()
        self.t += 60_000
        self.beat()
        self.assertIn("expired", self.cycle()["activity"][0]["reason"])
        self.assertEqual(self.v.calls, [])

    def test_heartbeat_gap_after_reservation_closes_intent_without_replaying_it(self):
        self.connect_arm()
        self.add_signal()
        with patch.object(self.v, "current", side_effect=[True, False]):
            state = self.cycle()
        self.assertEqual(state["orders"][0]["status"], "rejected")
        self.assertEqual(self.db.execute("SELECT cursor FROM accounts").fetchone()[0], 1)
        self.cycle()
        self.assertEqual(self.v.calls, [])

    def test_flat_account_waits_for_a_stream_checkpoint_before_the_first_rest_read(self):
        self.connect_arm()
        self.add_signal()
        sequence = []
        snap = self.v.account
        def checkpoint(timeout=0):
            sequence.append("wait" if timeout else "checkpoint")
            return 1 if timeout else None
        def read_account(symbols):
            sequence.append("REST")
            return snap(symbols)
        with patch.object(self.v, "checkpoint", checkpoint), patch.object(self.v, "account", read_account):
            state = self.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(sequence[:3], ["checkpoint", "wait", "REST"])
        self.assertEqual(len(self.v.calls), 1)
        # A reconnect must still reconcile an existing order/position immediately.
        self.v.stream_ready = False
        with patch.object(self.v, "checkpoint", wraps=self.v.checkpoint) as check:
            self.assertIn("stream", self.cycle()["error"])
            check.assert_called_once_with()

    def test_only_bybit_uses_reference_to_bound_executable_depth(self):
        policy = {**POLICY, "maxBasisBps": "1", "maxSlippageBps": "100"}
        ref = self.v.book("BTCUSDT")
        for buying, side, price in ((True, "asks", "100.08"), (False, "bids", "99.97")):
            with self.subTest(side=side):
                dest = {**ref, side: [(ref[side][0][0], D(".001")), (D(price), D(10))]}
                with self.assertRaisesRegex(ExecutionError, "depth"):
                    entry_terms(
                        policy,
                        self.v.instrument("BTCUSDT"),
                        dest,
                        ref,
                        self.v.account([]),
                        buying,
                        self.t,
                        D(250),
                        execution_venue="bybit",
                    )
                _, limit, _ = entry_terms(
                    policy, self.v.instrument("BTCUSDT"), dest, None, self.v.account([]), buying,
                    self.t, D(250), execution_venue="bingx",
                )
                self.assertEqual(limit, D("101.05") if buying else D("99"))
                distant = {**ref, "asks": [(D(10), D(10))], "bids": [(D("9.99"), D(10))]}
                with self.assertRaisesRegex(ExecutionError, "price difference"):
                    entry_terms(policy, self.v.instrument("BTCUSDT"), dest, distant, self.v.account([]),
                                buying, self.t, D(250), execution_venue="bybit")
                self.assertEqual(
                    entry_terms(policy, self.v.instrument("BTCUSDT"), dest, distant, self.v.account([]),
                                buying, self.t, D(250), execution_venue="bingx")[1], limit,
                )
                with self.assertRaisesRegex(ExecutionError, "depth"):
                    entry_terms({**policy, "maxSlippageBps": "0"}, self.v.instrument("BTCUSDT"),
                                dest, None, self.v.account([]), buying, self.t, D(250), execution_venue="bingx")

    def test_bingx_mapping_without_exchange_max_sizes_from_budget(self):
        def transport(method, host, path, headers, body):
            self.assertEqual(method, "GET")
            if host == "api.bybit.com":
                return {
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "BTCUSDT",
                                "baseCoin": "BTC",
                                "quoteCoin": "USDT",
                                "settleCoin": "USDT",
                                "contractType": "LinearPerpetual",
                                "status": "Trading",
                                "launchTime": "100",
                                "symbolType": "",
                                "isPreListing": False,
                                "deliveryTime": "0",
                                "priceFilter": {"tickSize": "0.01"},
                                "lotSizeFilter": {
                                    "qtyStep": "0.001",
                                    "minOrderQty": "0.001",
                                    "minNotionalValue": "5",
                                },
                            }
                        ]
                    },
                }
            if "/quote/contracts" in path:
                return {
                    "code": 0,
                    "data": [
                        {
                            "symbol": "BTC-USDT",
                            "asset": "BTC",
                            "currency": "USDT",
                            "size": "0.001",
                            "quantityPrecision": 3,
                            "pricePrecision": 2,
                            "launchTime": 100,
                            "offTime": 0,
                            "tradeMinQuantity": "0.001",
                            "tradeMinUSDT": "5",
                            "apiStateOpen": "true",
                            "apiStateClose": "true",
                            "status": 1,
                            "contractId": "abc",
                        }
                    ],
                }
            self.assertIn("tradingRules", path)
            return {"code": 0, "data": {"minSizeCoin": "0.001", "minSizeUsd": "5"}}

        v = BingX("bingx", "vst", "synthetic", "synthetic", False, transport, lambda: self.t)
        v.lookup_pair = lambda symbol: {
            "symbol": "BTC-USDT",
            "version": "pair-v1:BTCUSDT:100:abc:100",
            "sourceListing": [None, 100],
        }
        contract = v.instrument("BTCUSDT")
        self.assertIsNone(contract["maxQty"])
        policy = {**POLICY, "maxSlippageBps": "5"}
        book = self.v.book("BTC-USDT")
        qty, price, reserve = entry_terms(
            policy, contract, book, book, self.v.account([]), True, self.t, D(250)
        )
        self.assertGreater(qty, 0)
        self.assertLessEqual(qty * price, D(100))
        self.assertLessEqual(reserve, D(250))


if __name__ == "__main__":
    unittest.main()
