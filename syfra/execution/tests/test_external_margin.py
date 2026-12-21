"""A venue-originating position consumes exchange collateral, outside Syfra's two desks."""
import json
import unittest
from decimal import Decimal as D

from execution.allocation import bucket_room, project_allocation
from execution.engine import account_for
from execution.store import ExecutionError
from execution.tests import test_engine


class ExternalMarginTest(unittest.TestCase):
    def setUp(self):
        self.sim = test_engine.EngineTest()
        self.sim.setUp()
        self.addCleanup(self.sim.doCleanups)
        self.sim.cmd("connect")
        self.sim.v.positions.append({
            "symbol": "SOL-USDT", "side": "short", "quantity": D(10), "markPrice": D(50),
            "leverage": D(5), "initialMargin": D(100), "unrealizedPnl": D(0),
        })
        self.sim.v.orders["app"] = {
            "symbol": "ETH-USDT", "side": "buy", "quantity": D(1), "filledQty": D(0),
            "orderId": "app-order", "clientId": "", "status": "open",
        }
        # The venue has already excluded the collateral for the app position and order.
        self.sim.v.free = D(120)

    def test_external_margin_counts_once_when_saving_a_split_and_arming(self):
        sim = self.sim
        with self.assertRaisesRegex(ExecutionError, "margem disponível"):
            sim.cmd("save-allocation", manualUsdt="20", monitorUsdt="101")
        sim.cmd("save-allocation", manualUsdt="20", monitorUsdt="100")
        sim.cmd("arm")
        account = account_for(sim.db, "desk")
        self.assertEqual(D(json.loads(account["policy"])["budgetUsdt"]), D(100))
        allocation = project_allocation(sim.db, account, sim.v.account([]))
        self.assertEqual([D(allocation[key]) for key in (
            "manualUsedUsdt", "monitorUsedUsdt", "manualAvailableUsdt", "monitorAvailableUsdt",
        )], [0, 0, 20, 100])
        self.assertEqual(sim.v.calls, [])

        # More collateral gets locked on the exchange. Protect the manual desk's share.
        sim.v.free = D(43)
        self.assertEqual(bucket_room(sim.db, account, sim.v.account([]), "monitor"), D(23))
        sim.v.free = D(20)
        self.assertEqual(bucket_room(sim.db, account, sim.v.account([]), "monitor"), 0)

    def test_external_release_cannot_raise_existing_live_authorization(self):
        sim = self.sim
        sim.cmd("save-allocation", manualUsdt="20", monitorUsdt="100")
        sim.v.free = D(20)
        with self.assertRaisesRegex(ExecutionError, "margem disponível"):
            sim.cmd("arm")
        self.assertEqual(account_for(sim.db, "desk")["mode"], "observe")
        sim.v.free = D(60)
        sim.cmd("arm")
        account = account_for(sim.db, "desk")
        authorized = D(json.loads(account["policy"])["budgetUsdt"])
        self.assertEqual(authorized, 40)
        sim.v.orders["app"]["status"] = "cancelled"
        sim.v.positions.clear()
        sim.v.free = D(1000)
        self.assertEqual(bucket_room(sim.db, account, sim.v.account([]), "monitor", authorized=authorized), 40)
        self.assertEqual(sim.v.calls, [])
