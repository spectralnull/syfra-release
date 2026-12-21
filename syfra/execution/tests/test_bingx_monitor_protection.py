import unittest
from contextlib import ExitStack, nullcontext
from decimal import Decimal as D
from unittest.mock import patch

from execution import bingx_protection, engine, monitor_chase
from execution.store import ExecutionError, open_ledger
from execution.tests.test_bingx_sweep_flow import SweepExchange
from execution.tests import test_engine
from execution.venue_http import VenueAPIError


class BingXMonitorProtectionTests(unittest.TestCase):
    def setup_sim(self, methods):
        context = self.enterContext(ExitStack())
        sim = test_engine.EngineTest()
        sim.setUp()
        context.callback(sim.doCleanups)
        sim.v = SweepExchange(lambda: sim.t)
        sim.v.leverage = D(10)
        sim.connect_arm()
        sim.db.execute("UPDATE accounts SET policy=json_set(policy,'$.maxLeverage','10')")
        sim.db.execute("INSERT INTO research_subscriptions VALUES('desk','req','first',1)")
        for module in (engine, monitor_chase):
            context.enter_context(patch.object(module, "bound_selection", side_effect=lambda *_a, **_k: nullcontext(methods)))
        context.enter_context(patch("execution.monitor_chase.time.sleep",
                                    side_effect=lambda s: setattr(sim, "t", sim.t + round(s * 1000))))
        return sim

    def test_income_throttle_keeps_native_stop_and_processes_roi_target(self):
        sim = self.setup_sim({
            "entry": {"mode": "market"}, "exit": {"mode": "market"},
            "protection": {"stop": {"mode": "roi", "multiple": 25}, "target": {"mode": "roi", "multiple": 50}},
        })
        sim.add_signal()
        sim.cycle()
        first = sim.v.calls[0]
        sim.v.fill(first[4], first[2], "filled")
        with patch.object(sim.v, "funding", side_effect=VenueAPIError("bingx", "100410", "Income quota")):
            state = sim.cycle()
            self.assertEqual(state["fundingPendingSymbols"], ["BTC-USDT"])
            self.assertEqual(sim.v.stop["stopPrice"], D("97.55"))
            self.assertEqual(len(sim.v.calls), 1)
            sim.v.last = D("105")
            sim.cycle()
            self.assertEqual(len(sim.v.calls), 2)
            self.assertEqual((sim.v.calls[-1][1], sim.v.calls[-1][2], sim.v.calls[-1][-1]), ("sell", first[2], True))

    def test_roi_stop_is_attached_and_fill_priced_market_target_survives_restart(self):
        methods = {
            "entry": {"mode": "market"}, "exit": {"mode": "market"},
            "protection": {"stop": {"mode": "roi", "multiple": 25}, "target": {"mode": "roi", "multiple": 50}},
        }
        sim = self.setup_sim(methods)
        sim.add_signal()
        result = sim.cycle()
        self.assertEqual(len(sim.v.calls), 1, result["activity"])
        first = sim.v.calls[0]
        self.assertIsNone(first[3])
        self.assertEqual(sim.v.stop["stopPrice"], D("97.55"))
        self.assertEqual(sim.db.execute("SELECT due FROM orders").fetchone()[0], 0)
        sim.v.fill(first[4], first[2], "filled")
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(D(sim.db.execute("SELECT target FROM sweep_brackets").fetchone()[0]), D("105"))
        methods["protection"]["target"]["multiple"] = 100  # Only new entries see edits.
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.v.last = D("105")
        sim.cycle()
        close = sim.v.calls[-1]
        self.assertEqual(len(sim.v.calls), 2)
        self.assertEqual((close[1], close[2], close[3], close[-1]), ("sell", first[2], None, True))

    def test_atr_stop_and_risk_reward_target_after_chase_replacement(self):
        methods = {
            "entry": {"mode": "chase_once", "expirySeconds": 10}, "exit": {"mode": "limit_gtc"},
            "protection": {"stop": {"mode": "atr", "multiple": 2}, "target": {"mode": "rr", "multiple": 4}},
        }
        sim = self.setup_sim(methods)
        sim.add_signal()
        with patch("execution.bingx_protection_atr.signal_levels", return_value=(D(97), D(1))) as inputs:
            result = sim.cycle()
        self.assertEqual(inputs.call_count, 1)
        self.assertEqual(len(sim.v.calls), 2, (result["activity"], result["error"]))
        first, leaf = sim.v.calls
        initial_stop = first[3] - 2
        self.assertEqual(sim.v.stop["stopPrice"], initial_stop)
        self.assertEqual(sim.v.stop["clientId"], leaf[4])
        sim.v.fill(leaf[4], leaf[2], "filled")
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 3)
        self.assertEqual(sim.v.calls[-1][3], 100 + 4 * (100 - initial_stop))

    def test_missing_candles_never_send_an_unprotected_order(self):
        sim = self.setup_sim({
            "entry": {"mode": "ioc"}, "exit": {"mode": "market"},
            "protection": {"stop": {"mode": "sweep"}, "target": {"mode": "atr", "multiple": 3}},
        })
        sim.add_signal()
        with patch("execution.bingx_protection_atr.signal_levels", side_effect=ExecutionError("Missing bars.")):
            result = sim.cycle()
        self.assertFalse(sim.v.calls)
        self.assertIn("Missing bars.", result["activity"][0]["reason"])

    def test_short_target_uses_atr_and_directional_rounding(self):
        config = {"stop": {"mode": "roi", "multiple": 25}}
        stop = bingx_protection.stop_price(config, D(100), None, None, D(10), D(1), False)
        self.assertEqual(stop, D(102))
        self.assertEqual(bingx_protection.target_price({"mode": "atr", "multiple": 3}, D(100), stop,
                                                       D("1.25"), D(10), D(1), False), D(96))

    def test_short_ioc_target_waits_for_executable_ask(self):
        sim = self.setup_sim({
            "entry": {"mode": "market"}, "exit": {"mode": "ioc"},
            "protection": {"stop": {"mode": "roi", "multiple": 25}, "target": {"mode": "roi", "multiple": 50}},
        })
        sim.add_signal(side="short")
        sim.cycle()
        first = sim.v.calls[0]
        sim.v.fill(first[4], first[2], "filled")
        sim.v.last = D("94.90")
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertIsNone(sim.db.execute("SELECT 1 FROM monitor_exit_plans").fetchone())
        sim.v.book = lambda _symbol: {"time": sim.t, "receivedAt": sim.t,
                                      "bids": [(D("94.95"), D(10))], "asks": [(D("95"), D(10))]}
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 2)
        close = sim.v.calls[-1]
        self.assertEqual(close[1:4], ("buy", first[2], D(95)))
        self.assertTrue(close[-1])
        self.assertEqual(sim.v.orders[close[4]]["timeInForce"], "IOC")

    def test_target_must_remain_profitable_after_decimal_rounding(self):
        for buying, stop in ((True, D(99)), (False, D(101))):
            with self.subTest(buying=buying), self.assertRaisesRegex(ExecutionError, "além do preço de entrada"):
                bingx_protection.target_price({"mode": "rr", "multiple": 1e-30}, D(100), stop,
                                               None, None, D("0.01"), buying)

    def test_stop_can_derive_risk_from_roi_or_atr_target(self):
        for mode, multiple in (("roi", 50), ("atr", 5)):
            config = {"stop": {"mode": "rr", "multiple": 2}, "target": {"mode": mode, "multiple": multiple}}
            for buying, expected in ((True, D("97.5")), (False, D("102.5"))):
                with self.subTest(mode=mode, buying=buying):
                    self.assertEqual(bingx_protection.stop_price(
                        config, D(100), None, D(1), D(10), D("0.01"), buying), expected)
