import json
import sqlite3
import unittest
from decimal import Decimal as D
from unittest.mock import patch

from execution import engine, monitor_chase
from execution.store import open_ledger
from execution.tests import test_engine
from execution.worker import publish_heartbeat


class MonitorChaseTests(unittest.TestCase):
    def setUp(self):
        self.sim = sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        sim.connect_arm()
        policy = json.loads(self.account()["policy"])
        policy.update(bingxEntryMode=monitor_chase.MODE, bingxEntrySpreadCapBps="6", maxSlippageBps="2")
        sim.db.execute("UPDATE accounts SET policy=? WHERE id='desk'", (json.dumps(policy),))
        self.sleep = self.enterContext(patch("execution.monitor_chase.time.sleep"))

    def account(self):
        return engine.account_for(self.sim.db, "desk")

    def start(self, side="long"):
        self.sim.add_signal(side=side)
        self.sim.cycle()
        return self.plan()

    def plan(self):
        row = self.sim.db.execute("SELECT * FROM monitor_chase_plans").fetchone()
        self.assertIsNotNone(row, self.account()["error"])
        return row

    def watchdog(self):
        sim = self.sim
        monitor_chase.cancel_expiring(sim.db, self.account(), sim.v, lambda: sim.t)

    def restart(self):
        self.sim.db.close()
        self.sim.db = open_ledger(self.sim.root / "live")

    def test_first_follow_reprices_short_against_passive_ask_without_taker_depth(self):
        sim = self.sim
        sim.add_signal(side="short")
        self.sleep.side_effect = lambda seconds: setattr(sim, "t", sim.t + round(seconds * 1000))
        def thin(sym):
            return {"time": sim.t, "receivedAt": sim.t, "bids": [(D(100), D(".001"))],
                    "asks": [(D("100.05"), D(".001"))]}
        with patch.object(sim.v, "book", side_effect=thin):
            sim.cycle()
        self.assertIsNone(self.account()["error"])
        self.assertEqual([c[3] for c in sim.v.calls], [D("100.26"), D("100.05")])
        first, second = sim.v.calls
        self.assertEqual(sim.v.cancellations, [("BTC-USDT", first[4])])
        self.assertEqual(sim.v.orders[second[4]]["timeInForce"], "GTC")
        self.assertLessEqual(second[2], first[2])
        self.assertEqual(self.plan()["leaf"], second[4])
        sim.v.fill(second[4], second[2], "filled")
        sim.cycle()
        sim.t += 16 * test_engine.BAR
        sim.beat()
        sim.cycle()
        self.assertEqual(sim.v.calls[-1][1:4], ("buy", second[2], None))
        self.assertTrue(sim.v.calls[-1][-1])

    def test_margin_slot_keeps_its_leveraged_size_on_chase_and_releases_margin_after_close(self):
        sim = self.sim
        sim.v.leverage = {"long": 5, "short": 10}
        policy = json.loads(self.account()["policy"])
        policy.update(positionSizing="margin_per_slot", maxPositions=10, budgetUsdt="500", orderCapUsdt="50",
                      maxLeverage="10")
        sim.db.execute("UPDATE accounts SET policy=? WHERE id='desk'", (json.dumps(policy),))
        self.sleep.side_effect = lambda seconds: setattr(sim, "t", sim.t + round(seconds * 1000))
        plan = self.start(side="short")
        self.assertNotEqual(plan["root"], plan["leaf"])
        rows = list(sim.db.execute(
            "SELECT qty,reserved,leverage,notional FROM orders JOIN monitor_margin_entries USING(client_id)"))
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(D(row["leverage"]), 10)
            self.assertTrue(D(488) < D(row["notional"]) < D(500))
            self.assertTrue(D(49) < D(row["reserved"]) <= D(50))
        self.assertLessEqual(D(rows[1]["qty"]), D(rows[0]["qty"]))
        self.restart()
        before = D(sim.cycle()["allocation"]["monitorUsedUsdt"])
        self.assertTrue(D(49) < before <= D(50))
        child = plan["leaf"]
        sim.v.fill(child, D(1), "partial")
        sim.v.positions[0].update(leverage=10, initialMargin="10")
        engine.reconcile(sim.db, self.account(), sim.v, lambda: sim.t)
        partial = engine.projection(sim.db, {"desk": test_engine.CFG})["accounts"][0]["allocation"]
        self.assertEqual(D(partial["monitorUsedUsdt"]), before)
        sim.v.cancel("BTC-USDT", child)
        opened = sim.cycle()
        self.assertEqual(opened["positions"][0]["origin"], "monitor")
        self.assertTrue(D(10) < D(opened["allocation"]["monitorUsedUsdt"]) < D(11))
        sim.t = opened["orders"][0]["exitDueMs"]
        sim.beat()
        sim.cycle()
        _, side, quantity, _, close, reduce_only = sim.v.calls[-1]
        self.assertEqual((side, quantity, reduce_only), ("buy", D(1), True))
        sim.v.fill(close, quantity, "filled")
        allocation = sim.cycle()["allocation"]
        self.assertEqual(D(allocation["monitorUsedUsdt"]), 0)
        self.assertEqual(D(allocation["manualUsedUsdt"]), 0)

    def test_partial_during_cancel_stops_chase_and_retains_ordinary_exit(self):
        p = self.start()
        sim = self.sim
        first = p["root"]
        orig_cancel = sim.v.cancel
        def filling_cancel(sym, client):
            sim.v.fill(client, D(".1"), "partial")
            orig_cancel(sym, client)
        sim.t += 2200
        with patch.object(sim.v, "cancel", side_effect=filling_cancel):
            sim.cycle()
        self.restart()
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(self.plan()["state"], "done")
        self.assertIn("parcial", self.plan()["reason"].lower())
        pos = engine.attributed(sim.db, "desk")[first]
        self.assertEqual(pos["net"], D(".1"))
        sim.t = pos["due"]
        sim.beat()
        sim.cycle()
        self.assertEqual(sim.v.calls[-1][1:4], ("sell", D(".1"), None))
        self.assertTrue(sim.v.calls[-1][-1])

    def test_restart_and_timeout_cancellation_reconciles_without_late_replacement(self):
        p = self.start()
        sim = self.sim
        self.restart()
        sim.t = p["expires"] - monitor_chase.CANCEL_LEAD_MS
        with patch.object(sim.v, "cancel", side_effect=TimeoutError()):
            self.watchdog()
            sim.t += 900
            self.watchdog()
        self.assertEqual(self.plan()["state"], "stopping")
        self.assertEqual(self.plan()["reason"], monitor_chase.EXPIRED)
        self.assertTrue(self.plan()["cancel_error"])
        sim.t = p["expires"] + 1200
        self.watchdog()
        self.assertEqual(sim.v.orders[p["root"]]["status"], "cancelled")
        self.watchdog()
        self.restart()
        sim.cycle()
        self.assertEqual(self.plan()["state"], "done")
        self.assertIsNone(self.plan()["cancel_error"])
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(len(sim.v.cancellations), 1)

    def test_unacknowledged_cancel_never_resurrects_the_original_order(self):
        p = self.start()
        sim = self.sim
        orig_cancel = sim.v.cancel
        def dropped(sym, client):
            orig_cancel(sym, client)
            raise TimeoutError()
        sim.t += 2200
        with patch.object(sim.v, "cancel", side_effect=dropped):
            sim.cycle()
        self.restart()
        sim.cycle()
        self.assertEqual(sim.v.orders[p["root"]]["status"], "cancelled")
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(self.plan()["state"], "done")

    def test_fill_after_deadline_recorded_and_attributed_after_restart(self):
        p = self.start()
        sim = self.sim
        self.restart()
        sim.t = p['expires'] + 500
        sim.v.fill(p["root"], sim.v.calls[0][2], "filled")
        sim.cycle()
        self.assertEqual(self.plan()["late_fill_ms"], sim.t)
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(engine.attributed(sim.db, "desk")[p["root"]]["net"], sim.v.calls[0][2])

    def test_disarm_cancels_resting_entry_without_replacement(self):
        p = self.start()
        sim = self.sim
        sim.cmd("disarm")
        sim.cycle()
        self.assertEqual(sim.v.orders[p["root"]]["status"], "cancelled")
        self.assertEqual(len(sim.v.calls), 1)
        sim.cycle()
        self.assertEqual(self.plan()["state"], "done")

    def test_stream_change_during_reprice_waits_for_fresh_reconciliation(self):
        sim = self.sim
        p = self.start()
        sim.t += 2200
        def waiting():
            raise engine.StreamReconciliationRequired("private stream changed")
        monitor_chase.advance(sim.db, self.account(), sim.v, lambda: sim.t, sim.factory, sim.path, waiting)
        self.assertEqual(self.plan()["state"], "following")
        self.assertEqual(sim.v.cancellations, [])
        def changed_after_cancel():
            if sim.v.cancellations:
                waiting()
        monitor_chase.advance(sim.db, self.account(), sim.v, lambda: sim.t, sim.factory, sim.path, changed_after_cancel)
        self.assertEqual(self.plan()["state"], "replacing")
        self.assertEqual(len(sim.v.calls), 1)
        self.restart()
        sim.cycle()
        self.assertNotEqual(self.plan()["leaf"], p["root"])
        self.assertEqual(len(sim.v.calls), 2)

    def test_price_bound_and_cash_budget_survive_a_move_in_the_book(self):
        sim = self.sim
        root = self.start(side="short")["root"]
        sim.t += 2200
        original = sim.db.execute("SELECT * FROM orders WHERE client_id=?", (root,)).fetchone()
        def rally(sym):
            return {"time": sim.t, "receivedAt": sim.t, "bids": [(D(105), D(10))], "asks": [(D("105.02"), D(10))]}
        with patch.object(sim.v, "book", side_effect=rally):
            sim.cycle()
        child = sim.db.execute("SELECT * FROM orders WHERE parent=?", (root,)).fetchone()
        self.assertLess(D(child["qty"]), D(original["qty"]))
        self.assertGreaterEqual(D(child["price"]), D(self.plan()["bound"]))
        self.assertLessEqual(D(child["reserved"]), D(original["reserved"]))

    def test_manual_open_respects_only_the_contract_reserved_between_legs(self):
        sim = self.sim
        p = self.start()
        sim.v.cancel("BTC-USDT", p["root"])
        engine.reconcile_orders(sim.db, "desk", sim.v)
        sim.db.execute("UPDATE monitor_chase_plans SET state='replacing',cancel_ack=1 WHERE root=?", (p["root"],))
        sim.v.manual_instrument = sim.v.instrument
        sim.v.listed["ETHUSDT"] = "ETH-USDT"
        publish_heartbeat(sim.db, sim.t)
        with patch.object(monitor_chase, "advance"):
            for symbol in ("BTCUSDT", "ETHUSDT"):
                sim.cmd("manual-open", symbol=symbol, side="long", marginUsdt="10", limitPrice="90",
                        expectedLeverage="2", timeInForce="GTC")
                state = sim.cycle()
            tickets = {r["symbol"]: r for r in state["manualTickets"]}
            self.assertEqual(tickets["BTCUSDT"]["reason"], "O contrato está reservado para uma entrada do Monitor.")
            self.assertEqual(tickets["ETHUSDT"]["orderStatus"], "open", tickets["ETHUSDT"]["reason"])
            self.assertEqual([c[0] for c in sim.v.calls], ["BTC-USDT", "ETH-USDT"])
            other = tickets["ETHUSDT"]
            sim.v.fill(other["clientId"], D(other["quantity"]), "filled")
            sim.cycle()
            sim.cmd("manual-close", entryId=other["clientId"], quantity=other["quantity"])
            sim.cycle()
            self.assertEqual((sim.v.calls[-1][0], sim.v.calls[-1][-1]), ("ETH-USDT", True))

    def test_signal_near_its_deadline_cannot_send_gtc(self):
        sim = self.sim
        bar = 100 * test_engine.BAR
        sim.add_signal()
        sim.t = bar + 60_000 - monitor_chase.CANCEL_LEAD_MS
        sim.beat()
        sim.cycle()
        self.assertEqual(sim.v.calls, [])
        self.assertFalse(monitor_chase.pending(sim.db, "desk"))

    def test_preflight_taking_the_last_seconds_cannot_dispatch_replacement(self):
        sim = self.sim
        p = self.start()
        sim.t += 2200
        get_account = sim.v.account
        def slow(symbols):
            if symbols:
                sim.t = p["expires"] - monitor_chase.CANCEL_LEAD_MS
            return get_account(symbols)
        with patch.object(sim.v, "account", side_effect=slow):
            sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(self.plan()["state"], "done")
        self.assertEqual(sim.v.orders[p["root"]]["status"], "cancelled")

    def test_migration_preserves_one_original_order_per_bar(self):
        sim = self.sim
        sim.db.execute("DROP INDEX one_entry")
        sim.db.execute("CREATE UNIQUE INDEX one_entry ON orders(account,symbol,bar) WHERE purpose='entry'")
        self.restart()
        p = self.start()
        old = sim.db.execute("SELECT * FROM orders WHERE client_id=?", (p["root"],)).fetchone()
        def copy(parent):
            values = dict(old, client_id="duplicate-root", parent=parent)
            sim.db.execute("INSERT INTO orders VALUES(" + ",".join(":" + k for k in values) + ")", values)
        with self.assertRaises(sqlite3.IntegrityError):
            copy(None)
        with self.assertRaises(sqlite3.IntegrityError):
            copy("unrelated")
