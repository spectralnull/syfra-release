"""Offline checks for timed exits, funding ordering and cost completeness."""
from decimal import Decimal as D
from types import SimpleNamespace
import unittest
from market import STEP
from ledger import campaign_screen, simulate


class FundingLedgerTests(unittest.TestCase):
    def test_strict_profit_factor_and_inclusive_drawdown(self):
        result = campaign_screen(["12","-10"], [1000,800], complete=True)
        self.assertEqual(result["reasons"], ["profit_factor_not_above_1.2"])
        result = campaign_screen(["12.00000000000000000000000001","-10"], [1000,800], complete=True)
        self.assertEqual(result["outcome"], "PASS")
        self.assertEqual(result["max_drawdown_fraction"], [1,5])
        self.assertEqual(result["net_gains_usdt"], "12.00000000000000000000000001")
        self.assertEqual(result["net_losses_usdt"], "10")
        result = campaign_screen(["12.01","-10"], [1000,"799.9999999999999999"], complete=True)
        self.assertEqual(result["reasons"], ["max_drawdown_exceeds_20_pct"])

    def test_undefined_or_partial_ledger_never_qualifies(self):
        for pnl, complete in (([],True),([12],True),([12,-1],False)):
            with self.subTest(pnl=pnl, complete=complete):
                self.assertEqual(campaign_screen(pnl,[1000,1001],complete=complete)["outcome"], "UNAVAILABLE")

    def run_case(self, rates, *, input_issues=()):
        at = 8*STEP
        ticks = range(0, 13*STEP, STEP)
        prices = {t:(D("100"), D("100")) for t in ticks}
        spec = SimpleNamespace(tick_size=D(".01"), quantity_step=D(".01"),
                               minimum_quantity=D(".01"), minimum_notional=D("5"))
        # Open at bar 1; after seven holding bars exit at settlement, so the model owes funding.
        return simulate(None, (prices, prices, rates, 8*STEP), {0:1}, spec, 7, 0, 13*STEP, input_issues=input_issues)

    def test_funding_and_both_fees_in_closed_pnl(self):
        report = self.run_case({8*STEP:D(".001")})
        self.assertEqual(report["trades"], 1)
        amount = D(report["net_funding_usdt"])
        trade = report["trade_ledger"][0]
        qty, entry, exit_px = map(D, (trade["signed_quantity"],trade["entry"],trade["exit"]))
        self.assertEqual(amount, -qty*D(".1"))
        self.assertEqual(D(trade["net_usdt"]),qty*(exit_px-entry)-qty*(entry+exit_px)*D(".00055")+amount)
        self.assertEqual(D(report["final_equity"]), D("1000")+D(trade["net_usdt"]))
        self.assertEqual(report["outcome"], "FAIL")

    def test_incomplete_price_input_blocks_research_approval(self):
        report = self.run_case({8*STEP:D(".001")}, input_issues=["missing_last_or_mark"])
        self.assertEqual(report["outcome"], "UNAVAILABLE")
        self.assertEqual(report["data_issues"], ["missing_last_or_mark"])

    def test_missing_expected_settlement_blocks_approval(self):
        report = self.run_case({})
        self.assertEqual(report["outcome"], "UNAVAILABLE")
        self.assertIn("missing_expected_settlement",report["data_issues"])


if __name__ == "__main__":
    unittest.main()
