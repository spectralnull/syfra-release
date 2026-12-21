"""Account-bound cash partitions for live manual and campaign entries."""
import json
import unittest
from decimal import Decimal as D
from unittest.mock import patch
from uuid import uuid4

from execution.allocation import bucket_room, margin_account, project_allocation, require_allocation
from execution.engine import account_for, available_entry_room, entry_terms
from execution.store import ExecutionError
from execution.tests import test_engine
from execution.venue_http import VenueError
from execution.worker import publish_heartbeat


class AllocationTest(unittest.TestCase):
    def setUp(self):
        self.s = test_engine.EngineTest()
        self.s.setUp()
        self.addCleanup(self.s.doCleanups)
        self.s.cmd("connect")
        self.s.db.execute("DELETE FROM balance_allocations")

    def save(self, manual, monitor):
        return self.s.cmd("save-allocation", manualUsdt=manual, monitorUsdt=monitor)

    def allocation(self):
        return project_allocation(self.s.db, account_for(self.s.db, "desk"), self.s.v.account([]))

    def resting_short(self):
        sim = self.s
        self.save("40", "100")
        sim.v.manual_instrument = sim.v.instrument
        sim.v.leverage = {"long": "2", "short": "10"}
        publish_heartbeat(sim.db, sim.t)
        sim.cmd("manual-open", symbol="BTCUSDT", side="short", marginUsdt="10.2",
                limitPrice="100", expectedLeverage="10", timeInForce="GTC")
        view = sim.cycle()
        self.assertEqual(D(view["allocation"]["manualUsedUsdt"]), D("10.2"))
        ticket = view["manualTickets"][0]
        self.assertEqual((D(ticket["quantity"]), ticket["orderStatus"]), (D(1), "open"))
        return ticket

    def test_manual_margin_after_leverage_change_partial_fill_and_residual_cancel(self):
        row = self.resting_short()
        sim = self.s
        sim.v.leverage = {"long": "20", "short": "5"}
        self.assertEqual(D(sim.cycle()["allocation"]["manualUsedUsdt"]), D("20.2"))
        sim.v.fill(row["clientId"], D(".4"), "partial")
        sim.v.positions[0].update(markPrice="150", leverage="5", initialMargin="14")
        partial = sim.cycle()["allocation"]
        # Filled: 14 exchange initial margin + .12 fees. Resting: 18 margin + .18 fees.
        self.assertEqual(D(partial["manualUsedUsdt"]), D("32.3"))
        self.assertEqual(D(partial["monitorAvailableUsdt"]), D(100))
        with self.assertRaisesRegex(ExecutionError, "posições"):
            self.save("30", "100")
        sim.cmd("manual-cancel", ticketId=row["id"])
        self.assertEqual(D(sim.cycle()["allocation"]["manualUsedUsdt"]), D("14.12"))
        sim.v.positions[0].update(markPrice="100", leverage="20", initialMargin="2")
        self.assertEqual(D(sim.cycle()["allocation"]["manualUsedUsdt"]), D("4.08"))

    def test_missing_leverage_on_resting_entry_preserves_funds_and_allows_cancel(self):
        row = self.resting_short()
        sim = self.s
        read = sim.v.account

        def without_contract(symbols):
            if "BTC-USDT" in symbols:
                raise VenueError("Missing leverage")
            return read(symbols)

        with patch.object(sim.v, "account", side_effect=without_contract):
            with self.assertRaisesRegex(VenueError, "Missing leverage"):
                margin_account(sim.db, "desk", sim.v, ["ETH-USDT"])
            unknown = sim.cycle()["allocation"]
            self.assertEqual(D(unknown["manualUsedUsdt"]), D("100.2"))
            self.assertEqual(D(unknown["manualAvailableUsdt"]), 0)
            sim.cmd("manual-cancel", ticketId=row["id"])
            cancelled = sim.cycle()
            self.assertEqual(cancelled["manualTickets"][0]["status"], "cancelled")
            self.assertEqual(D(cancelled["allocation"]["manualAvailableUsdt"]), D(40))

    def test_required_for_arm_with_explicit_zero_buckets_and_identity(self):
        with self.assertRaisesRegex(ExecutionError, "divisão de saldo"):
            self.s.cmd("arm")
        self.assertIsNone(self.allocation())
        self.save("60", "0")
        with self.assertRaisesRegex(ExecutionError, "maior que zero"):
            self.s.cmd("arm")
        self.save("0", "40")
        self.s.cmd("arm")
        self.assertEqual(json.loads(account_for(self.s.db, "desk")["policy"])["budgetUsdt"], "40")
        self.s.db.execute("UPDATE accounts SET uid='replacement'")
        self.assertIsNone(self.allocation())
        self.assertFalse(self.s.v.calls)

    def test_only_explicit_margin_policy_multiplies_notional_and_keeps_the_minimum(self):
        sim = self.s
        inst, book = sim.v.instrument("BTCUSDT"), sim.v.book("BTC-USDT")
        sim.v.leverage = {"long": 10, "short": 5}
        snap = sim.v.account(["BTC-USDT"])
        policy = {**test_engine.POLICY, "maxLeverage": "10", "budgetUsdt": "1000",
                  "orderCapUsdt": "100", "maxPositions": 10, "splitPositionBudget": True}
        def quote(policy, room):
            return entry_terms(policy, inst, book, None, snap, True, sim.t, D(room), execution_venue="bingx")

        legacy, _, cash = quote(policy, 1000)
        self.assertTrue(D(99) < cash <= 100)
        self.assertTrue(D(".98") < legacy < 1)
        leveraged = {**policy, "positionSizing": "margin_per_slot"}
        qty, _, margin = quote(leveraged, 50)
        self.assertTrue(D(49) < margin <= 50)
        self.assertTrue(D("4.8") < qty < 5)
        with self.assertRaisesRegex(ExecutionError, "below venue minimum"):
            quote(leveraged, ".2")
        snap["leverages"] = {"BTC-USDT": {"short": 5}}
        with self.assertRaisesRegex(ExecutionError, "Leverage unverified"):
            quote(leveraged, 1000)

    def test_save_is_confirmed_audited_and_replay_safe(self):
        receipt = self.save("85.13", "14.87")
        funds = self.allocation()
        self.s.apply(receipt)
        self.assertEqual(funds["manualAvailableUsdt"], "85.13")
        self.assertEqual(funds["monitorAvailableUsdt"], "14.87")
        for manual, monitor in (("-1","2"), (1,"2"), ("5e2","5"), ("NaN","0"), ("500","501")):
            with self.subTest(manual=manual), self.assertRaises(ExecutionError):
                self.save(manual, monitor)
        with self.assertRaisesRegex(ExecutionError, "changed"):
            self.s.apply({**receipt, "requestId": str(uuid4()), "manualUsdt": "1"})
        snap = self.s.v.account([])
        with patch.object(self.s.v, "account", return_value={**snap, "accountId": "changed"}), self.assertRaises(ExecutionError):
            self.save("1", "1")
        self.assertEqual(self.allocation(), funds)

    def test_worker_enforces_existing_manual_reservations_partial_fills_and_reductions(self):
        self.save("110", "190")
        self.s.cmd("arm")
        self.s.add_signal()
        entry = self.s.cycle()["orders"][0]
        # Model a real manual IOC accepted by this simulated venue.
        self.s.db.execute("UPDATE orders SET receipt='manual:test'")
        client = entry["clientId"]
        initial = D(self.allocation()["manualUsedUsdt"])
        self.assertGreater(initial, 90)
        self.s.v.fill(client, D("0.1"), "partial")
        self.s.cycle()
        partial = self.allocation()
        self.assertEqual(D(partial["manualUsedUsdt"]), initial)
        self.assertEqual(D(partial["monitorUsedUsdt"]), 0)
        with self.assertRaisesRegex(ExecutionError, "posições"):
            self.save("5", "90")
        self.s.v.cancel("BTC-USDT", client)
        self.s.cycle()
        self.assertLess(D(self.allocation()["manualUsedUsdt"]), initial)
        account = account_for(self.s.db, "desk")
        snap = self.s.v.account([])
        remaining = bucket_room(self.s.db, account, snap, "monitor")
        self.assertEqual(remaining, D(190))
        # The campaign has a free slot for another contract, but the same
        # one-way contract cannot be opened on top of the manual position.
        policy = dict(json.loads(account["policy"]), maxPositions=1)
        with self.assertRaisesRegex(ExecutionError, "posição ou ordem manual"):
            available_entry_room(self.s.db, "desk", policy, snap, "BTC-USDT", 1)
        self.assertEqual(available_entry_room(self.s.db, "desk", policy, snap, "ETH-USDT", 1), D(190))
        # A withdrawal cannot spend the remaining holdings of the other origin.
        self.assertEqual(bucket_room(self.s.db, account, {**snap, "available": D(190)}, "manual"), 0)

    def test_removed_allocation_blocks_legacy_entries_but_exit_is_still_managed(self):
        self.save("50", "200")
        self.s.cmd("arm")
        self.s.add_signal()
        opened = self.s.cycle()["orders"][0]
        self.s.v.fill(opened["clientId"], D(opened["quantity"]), "filled")
        self.s.db.execute("DELETE FROM balance_allocations")
        self.s.v.listed["LINKUSDT"] = "LINK-USDT"
        self.s.add_signal(101 * test_engine.BAR, symbol="LINKUSDT")
        state = self.s.cycle()
        self.assertIn("divisão de saldo", state["activity"][0]["reason"])
        self.assertEqual(len(self.s.v.calls), 1)
        self.s.t = opened["exitDueMs"]
        self.s.beat()
        self.s.cycle()
        self.assertTrue(self.s.v.calls[-1][-1])

    def test_legacy_order_without_origin_keeps_projection_and_blocks_both_buckets(self):
        self.save("100", "100")
        self.s.cmd("arm")
        self.s.add_signal()
        self.s.cycle()
        self.s.db.execute("UPDATE orders SET receipt=''")
        published = self.allocation()
        for bucket in ("manual", "monitor"):
            self.assertEqual(published[bucket + "AvailableUsdt"], "0")
            with self.assertRaisesRegex(ExecutionError, "sem origem"):
                bucket_room(self.s.db, account_for(self.s.db, "desk"), self.s.v.account([]), bucket)
        with self.assertRaisesRegex(ExecutionError, "sem origem"):
            self.save("100", "100")
