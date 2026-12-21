import json
import unittest
from decimal import Decimal

from execution import engine
from execution.allocation import campaign_unsettled
from execution.external_closes import settle_external_closes
from execution.store import open_ledger
from execution.tests import test_engine


class ExternalCloseTests(unittest.TestCase):
    def setUp(self):
        sim = self.sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        sim.connect_arm()
        sim.add_signal(side="short")
        order = sim.cycle()["orders"][0]
        self.entry = order["clientId"]
        self.qty = Decimal(order["quantity"])
        sim.v.fill(self.entry, self.qty, "filled")
        sim.cycle()
        self.opened = sim.t
        sim.t += 1000

    def external(self, size, *, side="buy", at=None):
        sim = self.sim
        fill = {**sim.v.executions[0], "id": "external-" + str(len(sim.v.executions)), "orderId": "native-exit",
                "qty": size, "side": side, "time": sim.t if at is None else at}
        sim.v.executions.append(fill)
        return fill["id"]

    def links(self):
        return list(self.sim.db.execute("SELECT fill_id,entry_id FROM external_close_fills ORDER BY fill_id"))

    def test_two_external_fills_close_one_lot_release_margin_and_survive_restart(self):
        sim = self.sim
        first = self.external(self.qty / 4)
        sim.t += 1000
        last = self.external(3*self.qty / 4)
        sim.v.positions.clear()
        self.assertTrue(campaign_unsettled(sim.db, "desk"))
        status = sim.cycle()
        self.assertIsNone(status["error"])
        self.assertEqual(status["lastReconciledMs"], sim.t)
        self.assertEqual(Decimal(status["allocation"]["monitorUsedUsdt"]), 0)
        self.assertEqual([(r[0], r[1]) for r in self.links()], [(first, self.entry), (last, self.entry)])
        self.assertFalse(campaign_unsettled(sim.db, "desk"))
        self.assertEqual([o["orderId"] for o in status["orders"]], ["1"])
        self.assertEqual(status["exchangeExecutions"][0]["orderId"], "native-exit")
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(sim.v.cancellations, [])
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.cycle()
        self.assertEqual(len(self.links()), 2)
        self.assertEqual(engine.attributed(sim.db, "desk"), {})

    def test_bingx_partial_reduction_requires_matching_signed_residual_before_link(self):
        sim = self.sim
        self.external(self.qty / 4)
        sim.v.positions[0]["quantity"] = self.qty / 2
        self.assertIn("positions differ", sim.cycle()["error"])
        self.assertFalse(self.links())
        sim.v.positions[0]["quantity"] = self.qty * 3 / 4
        state = sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(len(self.links()), 1)
        self.assertEqual(engine.attributed(sim.db, "desk")[self.entry]["net"], -self.qty * 3 / 4)
        self.assertEqual(state["positions"][0]["origin"], "monitor")
        sim.t += 500
        self.external(self.qty * 3 / 4)
        sim.v.positions.clear()
        self.assertIsNone(sim.cycle()["error"])
        self.assertEqual(len(self.links()), 2)
        self.assertFalse(engine.attributed(sim.db, "desk"))
        self.assertEqual(len(sim.v.calls), 1)

    def test_flat_or_partial_evidence_alone_does_not_release_exposure(self):
        sim = self.sim
        sim.v.positions.clear()
        for amount in (None, self.qty/2):
            if amount:
                self.external(amount)
            status = sim.cycle()
            self.assertIn("positions differ", status["error"])
            self.assertGreater(Decimal(status["allocation"]["monitorUsedUsdt"]), 0)
            self.assertEqual(self.links(), [])

    def test_competing_entry_and_incomplete_local_receipt_keep_the_block(self):
        sim = self.sim
        competing = "another-entry"
        sim.db.execute(
            """INSERT INTO orders SELECT ?,account,signal_symbol,symbol,campaign,receipt,strategy,
               bar+1,due,purpose,parent,side,qty,price,reserved,mapping,created,status,'other',filled
               FROM orders WHERE client_id=?""", (competing, self.entry),
        )
        original = sim.v.executions[0]
        sim.v.executions.append({**original, "id": "other-fill", "orderId": "other"})
        self.external(2 * self.qty)
        sim.v.positions.clear()
        self.assertIn("positions differ", sim.cycle()["error"])
        self.assertEqual(self.links(), [])
        # A terminal local order without the complete fill quantity also
        # prevents associating a matching external amount with the position.
        sim.v.executions = [original]
        sim.db.execute("DELETE FROM fills WHERE order_id<>'1'")
        sim.db.execute("DELETE FROM orders WHERE client_id=?", (competing,))
        sim.db.execute("UPDATE orders SET filled='100' WHERE client_id=?", (self.entry,))
        self.external(self.qty)
        self.assertIn("positions differ", sim.cycle()["error"])
        self.assertEqual(self.links(), [])

    def test_ambiguous_time_or_intervening_fills_are_not_matched_by_total(self):
        sim = self.sim
        sim.v.positions.clear()
        self.external(self.qty, at=self.opened)
        self.assertIn("positions differ", sim.cycle()["error"])
        self.assertEqual(self.links(), [])
        # Replace that isolated fixture with multiple unrelated trades whose
        # net happens to match this position.
        sim.db.execute("DELETE FROM fills WHERE order_id='native-exit'")
        sim.v.executions = sim.v.executions[:1]
        self.external(2*self.qty)
        sim.t += 1000
        self.external(self.qty, side="sell")
        self.assertIn("positions differ", sim.cycle()["error"])
        self.assertEqual(self.links(), [])

    def test_requires_one_way_and_complete_cursor_with_no_resting_order(self):
        sim = self.sim
        sim.v.positions.clear()
        self.external(self.qty)
        sim.v.mode = False
        sim.cycle()
        self.assertEqual(self.links(), [])
        account = engine.account_for(sim.db, "desk")
        snap = json.loads(account["snapshot"])
        snap["oneWay"] = True
        settle_external_closes(sim.db, account, snap, sim.t, sim.t+1)
        self.assertEqual(self.links(), [])
        snap["openOrders"] = [{"symbol": "BTC-USDT"}]
        settle_external_closes(sim.db, account, snap, sim.t, sim.t)
        self.assertEqual(self.links(), [])
        snap["openOrders"] = []
        settle_external_closes(sim.db, account, snap, self.opened, sim.t)
        self.assertEqual(self.links(), [])
        snap["accountId"] = "different"
        settle_external_closes(sim.db, account, snap, sim.t, sim.t)
        self.assertEqual(self.links(), [])
