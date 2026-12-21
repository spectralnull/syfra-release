import unittest
from decimal import Decimal

from execution import engine, legacy_signal_orders
from execution.store import ExecutionError
from execution.tests import test_engine


class RetiredSignalOrdersTest(unittest.TestCase):
    def setUp(self):
        self.sim = sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        sim.connect_arm()

    def legacy_schema(self):
        self.sim.db.execute("""CREATE TABLE signal_tests(
            id TEXT PRIMARY KEY, account TEXT, uid TEXT, expires INTEGER, status TEXT, reason TEXT, client_id TEXT
        )""")

    def test_old_clients_and_queued_intents_cannot_start_or_resend_a_test(self):
        sim = self.sim
        self.assertFalse(legacy_signal_orders.has_archive(sim.db))
        self.legacy_schema()
        sim.db.execute("INSERT INTO signal_tests VALUES('old','desk','abcd1234',?,'queued',NULL,NULL)", (sim.t + 60_000,))
        for action in ('test-signal', 'cancel-test'):
            with self.subTest(action=action), self.assertRaisesRegex(ExecutionError, "Unsupported"):
                sim.cmd(action)
        state = sim.cycle()
        self.assertIsNone(state["error"])
        self.assertNotIn("signalTests", state)
        self.assertNotIn("signalTestSupported", state)
        self.assertEqual(sim.v.calls, [])
        legacy_signal_orders.retire_pending(sim.db)
        legacy_signal_orders.retire_pending(sim.db)
        self.assertEqual(sim.db.execute("SELECT status FROM signal_tests").fetchone()[0], "cancelled")
        self.assertEqual(sim.db.execute("SELECT count(*) FROM orders").fetchone()[0], 0)

    def test_preexisting_partial_fill_keeps_its_cancellation_and_exit(self):
        sim = self.sim
        self.legacy_schema()
        sim.add_signal(side="short")
        order = sim.cycle()["orders"][0]
        client = order["clientId"]
        sim.db.execute("UPDATE orders SET receipt='test:prior' WHERE client_id=?", (client,))
        sim.db.execute("""INSERT INTO signal_tests
            SELECT 'prior',id,uid,?,'submitted',NULL,? FROM accounts WHERE id='desk'""", (sim.t + 1000, client))
        sim.v.fill(client, Decimal(".1"), "partial")
        current = sim.cycle()
        self.assertEqual(current["orders"][0]["origin"], "manual")
        self.assertEqual(sim.v.cancellations, [])
        sim.t += 1000
        sim.beat()
        current = sim.cycle()
        self.assertIsNone(current["error"])
        self.assertEqual(sim.v.cancellations, [("BTC-USDT", client)])
        self.assertEqual(current["orders"], [])
        self.assertEqual(len(current["fills"]), 1)
        self.assertEqual(engine.attributed(sim.db, "desk")[client]["net"], Decimal("-.1"))
        self.assertEqual(sim.db.execute("SELECT status FROM signal_tests").fetchone()[0], "cancelled")
        sim.t = order["exitDueMs"]
        sim.beat()
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 2)
        self.assertEqual(sim.v.calls[-1][1:4], ("buy", Decimal(".1"), None))
        self.assertTrue(sim.v.calls[-1][-1])
