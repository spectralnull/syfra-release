import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from execution.engine import command, cycle_account, projection
from execution.tests import test_engine
from execution.venue_http import VenueError


class ExchangeExposureTests(unittest.TestCase):
    def setUp(self):
        self.sim = test_engine.EngineTest()
        self.sim.setUp()
        self.addCleanup(self.sim.doCleanups)

    def open_at_exchange(self, symbol="ADA-USDT"):
        sim = self.sim
        sim.v.positions.append({"symbol": symbol, "side": "short", "quantity": "10", "markPrice": "1"})
        sim.v.orders["exchange"] = {"symbol": symbol, "orderId": "native", "clientId": "",
                                    "side": "buy", "status": "open", "quantity": "10", "filledQty": "0"}

    def test_bingx_external_btc_position_and_order_allow_bybit_monitor_btc_entry(self):
        sim = self.sim
        self.open_at_exchange("BTC-USDT")
        bingx = sim.v
        original_order = bingx.orders["exchange"].copy()
        original_position = bingx.positions[0].copy()
        bingx_config = dict(test_engine.CFG, id="bingx-desk")
        bybit_config = dict(test_engine.CFG, venue="bybit", environment="mainnet")
        configs = {config["id"]: config for config in (bingx_config, bybit_config)}
        bybit = test_engine.SimulatedVenue(lambda: sim.t)
        bybit.listed = {"BTCUSDT": "BTCUSDT"}

        def adapter(config, allow_writes):
            venue = {"bingx": bingx, "bybit": bybit}[config["venue"]]
            venue.allowed.append(allow_writes)
            return venue

        def send(config, action, **fields):
            request = {"accountId": config["id"], "action": action, "requestId": str(uuid4()),
                       "expectedRevision": sim.db.execute("SELECT revision FROM meta").fetchone()[0], **fields}
            command(sim.db, configs, request, sim.path, sim.factory, adapter, lambda: sim.t)

        send(bingx_config, "connect")
        cycle_account(sim.db, bingx_config, sim.path, sim.factory, adapter, lambda: sim.t)
        send(bybit_config, "connect")
        sim.configure_split()
        send(bybit_config, "arm", policyRef=sim.policy_ref())
        sim.add_signal()
        for config in (bybit_config, bingx_config):
            cycle_account(sim.db, config, sim.path, sim.factory, adapter, lambda: sim.t)

        accounts = {a["venue"]: a for a in projection(sim.db, configs)["accounts"]}
        self.assertIsNone(accounts["bybit"]["error"])
        entry, = accounts["bybit"]["orders"]
        self.assertEqual((entry["symbol"], entry["origin"], entry["side"]), ("BTCUSDT", "monitor", "buy"))
        self.assertEqual(len(bybit.calls), 1)
        self.assertEqual(accounts["bybit"]["unattributedOpenOrders"], [])
        self.assertIsNone(accounts["bingx"]["error"])
        self.assertEqual(accounts["bingx"]["positions"][0]["origin"], "external")
        self.assertEqual(accounts["bingx"]["orders"], [])
        self.assertEqual(bingx.positions, [original_position])
        self.assertEqual(bingx.orders, {"exchange": original_order})
        self.assertEqual((bingx.calls, bingx.cancellations), ([], []))

    def test_external_position_and_order_allow_activation_entry_and_scheduled_exit_elsewhere(self):
        sim = self.sim
        self.open_at_exchange()
        sim.connect_arm()
        sim.add_signal()
        original = sim.cycle()
        self.assertIsNone(original["error"])
        external, = original["positions"]
        self.assertEqual((external["symbol"], external["origin"]), ("ADA-USDT", "external"))
        entry, = original["orders"]
        self.assertEqual((entry["origin"], entry["symbol"]), ("monitor", "BTC-USDT"))
        sim.v.fill(entry["clientId"], Decimal(entry["quantity"]), "filled")
        sim.t = sim.db.execute("SELECT due FROM orders WHERE client_id=?", (entry["clientId"],)).fetchone()[0]
        sim.beat()
        sim.cycle()
        self.assertEqual([(order[0], order[-1]) for order in sim.v.calls],
                         [("BTC-USDT", False), ("BTC-USDT", True)])
        self.assertEqual(sim.v.orders["exchange"]["status"], "open")
        self.assertEqual(sim.v.cancellations, [])

    def test_external_position_without_resting_order_still_blocks_a_conflicting_entry(self):
        sim = self.sim
        self.open_at_exchange()
        sim.v.listed["ADAUSDT"] = "ADA-USDT"
        sim.v.orders.clear()
        sim.connect_arm()
        sim.add_signal(symbol="ADAUSDT")
        status = sim.cycle()
        self.assertIsNone(status["error"])
        self.assertIn("exchange position already occupies this contract", status["activity"][0]["reason"])
        self.assertEqual(sim.v.calls, [])

    def test_external_history_error_does_not_delay_admission_on_other_symbol(self):
        sim = self.sim
        self.open_at_exchange()
        sim.connect_arm()
        sim.add_signal()
        with patch.object(sim.v, "funding", side_effect=VenueError("Archive temporarily unavailable.")):
            state = sim.cycle()
        self.assertEqual(len(sim.v.calls), 1, state["activity"])
        self.assertIsNone(state["error"])
        self.assertEqual(state["historyBackfillIssue"]["symbol"], "ADA-USDT")

    def test_identified_local_order_can_omit_client_tag_but_cannot_contradict_it(self):
        sim = self.sim
        sim.connect_arm()
        sim.add_signal()
        initial = sim.cycle()
        order, = initial["orders"]
        observed = sim.v.orders[order["clientId"]]
        observed["clientId"] = ""
        state = sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(state["unattributedOpenOrders"], [])
        observed["clientId"] = "different"
        self.assertIn("identity or quantity mismatch", sim.cycle()["error"])
        observed["clientId"] = ""
        sim.db.execute("""INSERT INTO orders
            SELECT 'ambiguous',account,signal_symbol,symbol,campaign,receipt,strategy,bar-1,due,purpose,parent,
                   side,qty,price,reserved,mapping,created,'cancelled',venue_id,filled FROM orders WHERE client_id=?""",
                       (order["clientId"],))
        self.assertIn("identity or quantity mismatch", sim.cycle()["error"])

    def test_orphaned_syfra_order_keeps_the_account_on_hold(self):
        sim = self.sim
        sim.connect_arm()
        sim.add_signal()
        self.open_at_exchange()
        sim.v.orders["exchange"]["clientId"] = "sf" + "e" * 32
        state = sim.cycle()
        self.assertEqual(state["entryHold"], "unattributed-open-order")
        self.assertEqual(sim.v.calls, [])
