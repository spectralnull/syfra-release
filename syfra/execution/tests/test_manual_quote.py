import unittest
from decimal import Decimal as D

from execution.manual_quote import manual_quote
from execution.store import ExecutionError
from execution.tests import test_engine


class ManualQuoteTest(unittest.TestCase):
    def setUp(self):
        sim = self.sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        sim.cmd("connect")
        sim.cmd("save-allocation", manualUsdt="20", monitorUsdt="100")
        self.request = {"accountId": "desk", "symbol": "BTC-USDT", "side": "short", "timeInForce": "GTC",
                        "marginUsdt": "10", "limitPrice": "58350"}
        sim.v.manual_instrument = lambda s: {**sim.v.instrument(s), "base": "BTC", "step": D(".0001"),
                                              "minQty": D(".0001")}
        sim.v.leverage = {"long": D(3), "short": D(10)}

    def quote(self, **changes):
        return manual_quote(self.sim.db, {"desk": test_engine.CFG}, self.request | changes,
                            self.sim.adapter, lambda: self.sim.t)

    def test_sizes_by_observed_side_and_rounds_to_contract_lot_without_committing(self):
        sim = self.sim
        writes = sim.db.total_changes
        q = self.quote()
        self.assertEqual((q["symbol"], q["side"], q["leverage"], q["base"]), ("BTCUSDT", "short", "10", "BTC"))
        self.assertEqual(D(q["quantity"]), D(".0016"))
        self.assertEqual(D(q["notionalUsdt"]), D("93.36"))
        self.assertLessEqual(D(q["reservedUsdt"]), D(10))
        self.assertEqual(sim.v.allowed[-1], False)
        self.assertEqual((sim.v.calls, sim.db.total_changes), ([], writes))

    def test_market_review_has_no_tif_or_limit_and_checks_conflicting_venue_positions(self):
        self.request.pop("timeInForce")
        self.request.pop("limitPrice")
        result = self.quote(orderType="market")
        self.assertEqual(result["orderType"], "market")
        self.assertNotIn("timeInForce", result)
        self.assertNotIn("limitPrice", result)
        self.sim.v.positions.append(dict(symbol="BTC-USDT", quantity=D(".1"), side="short"))
        with self.assertRaisesRegex(ExecutionError, "occupies"):
            self.quote(orderType="market")
        self.assertFalse(self.sim.v.calls)

    def test_unverified_side_unknown_account_and_over_budget_do_not_quote(self):
        self.sim.v.leverage = {"long": D(7)}
        with self.assertRaisesRegex(ExecutionError, "alavancagem"):
            self.quote()
        with self.assertRaisesRegex(ExecutionError, "Conecte"):
            self.quote(accountId="missing")
        with self.assertRaisesRegex(ExecutionError, "saldo"):
            self.quote(side="long", marginUsdt="21")
        self.assertEqual(self.sim.v.calls, [])
