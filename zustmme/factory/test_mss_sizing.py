import unittest
from decimal import Decimal as D
from types import SimpleNamespace

from ledger import FEE, STEP, simulate
from research_profile import DEFAULT_PROFILE


class MssSizingTests(unittest.TestCase):
    def test_each_hold_reinvests_realized_equity_after_fees_and_funding(self):
        spec = SimpleNamespace(tick_size=D("0.01"), quantity_step=D("0.001"),
                               minimum_quantity=D("0.001"), minimum_notional=D("5"))
        # The fixed quote value belongs to default campaigns and has no effect on the MSS replay.
        profile = {**DEFAULT_PROFILE, "initialCapitalUsdt": 100, "fixedQuoteUsdt": 7}
        start = 100 * STEP
        for hold in (8, 16):
            with self.subTest(hold=hold):
                signals = {start: 1, start + (hold + 2) * STEP: -1, start + 2 * (hold + 2) * STEP: 1}
                end = start + (3 * (hold + 2) + 1) * STEP
                prices = dict.fromkeys(range(start, end, STEP), (D(100), D(100)))
                for stamp in list(signals)[:2]:
                    prices[stamp + (hold + 1) * STEP] = (D(125), D(125))
                rates = {start + 2 * STEP: D("0.001")}
                markets = (prices, prices, rates, 1_000 * STEP)

                result = simulate(None, markets, signals, spec, hold, start, end, profile=profile,
                                  use_available_equity=True)
                self.assertTrue(result["ledger_complete"])
                self.assertEqual(result["trades"], 3)
                self.assertEqual(result["equity"][0], "100")
                self.assertLess(D(result["funding_ledger"][0]["usdt"]), 0)
                cash = D(100)
                used = []
                for signal, trade in zip(signals, result["trade_ledger"]):
                    qty = abs(D(trade["signed_quantity"]))
                    entry = D(trade["entry"])
                    committed = qty * entry * (1 + FEE)
                    self.assertEqual(trade["entry_ms"], signal + STEP)
                    self.assertEqual(trade["exit_ms"], signal + (hold + 1) * STEP)
                    self.assertLessEqual(committed, cash)
                    self.assertGreater((qty + spec.quantity_step) * entry * (1 + FEE), cash)
                    used.append(committed)
                    cash += D(trade["net_usdt"])
                self.assertGreater(used[1], used[0])
                self.assertLess(used[2], used[1])
                self.assertEqual(D(result["final_equity"]), cash)

                fixed = simulate(None, markets, signals, spec, hold, start, end, profile=profile)
                self.assertEqual(fixed["trades"], 3)
                for trade in fixed["trade_ledger"]:
                    self.assertLessEqual(abs(D(trade["signed_quantity"])) * D(trade["entry"]), D(7))
