"""Deterministic Bybit candles. No venue access, simulated fills only."""
import unittest
from decimal import Decimal as D
from types import SimpleNamespace

from bracket_ledger import simulate_bracket
from ledger import FEE, STEP, simulate
from paper_replay import simulate_paper
from prepare_research import prepare
from research_profile import DEFAULT_PROFILE, V6_PRESET, normalize_profile, available_equity

SPEC = SimpleNamespace(tick_size=D(".01"), quantity_step=D(".001"),
                       minimum_quantity=D(".001"), minimum_notional=D(5))
BASE = dict(DEFAULT_PROFILE, initialCapitalUsdt=100, backtestSizing="available_equity")
del BASE["fixedQuoteUsdt"]


class SweepSizing(unittest.TestCase):
    def test_replay_after_two_losses_and_reinvestment(self):
        for hold in (8, 16):
            start = STEP * 100
            signals = {start + i * (hold + 2) * STEP: 1 for i in range(5)}
            end = max(signals) + (hold + 2) * STEP
            prices = dict.fromkeys(range(start, end, STEP), (D(100), D(100)))
            for stamp, price in zip(signals, (90, 90, 125, 125, 105)):
                prices[stamp + (hold + 1) * STEP] = (D(price), D(price))
            rates = {start + 2 * STEP: D(".001")}
            markets = prices, prices, rates, 1000 * STEP
            bounds = {ts: (px + 1, px - 1) for ts, (px, _) in prices.items()}
            fixed = simulate(None, markets, signals, SPEC, hold, start, end,
                             profile=dict(DEFAULT_PROFILE, fixedQuoteUsdt=95, initialCapitalUsdt=100))
            self.assertEqual(fixed["trades"], 1)
            replay = simulate(None, markets, signals, SPEC, hold, start, end,
                              profile=BASE, use_available_equity=available_equity(BASE))
            self.check_cash(replay)
            def paper(slots, leverage):
                options = dict(entryMode="market", exitMode="market", positionSizing="margin_per_slot",
                               leverage=leverage)
                return simulate_paper(markets, bounds, signals, SPEC, start, end, hold=hold,
                                      profile=dict(BASE, maxPositions=slots, paperExecution=options))
            result = paper(5, 10)
            self.check_cash(result)
            self.assertEqual(result, paper(1, 1))

    def check_cash(self, replay):
        self.assertTrue(replay["ledger_complete"], replay["data_issues"])
        self.assertEqual(replay["trades"], 5)
        self.assertEqual(replay["equity"][0], "100")
        cash, sizes = D(100), []
        for trade in replay["trade_ledger"]:
            qty = abs(D(trade["signed_quantity"]))
            cost = D(trade["entry"]) * (1 + FEE)
            self.assertLessEqual(qty * cost, cash)
            self.assertGreater((qty + SPEC.quantity_step) * cost, cash)
            sizes.append(qty)
            cash += D(trade["net_usdt"])
        self.assertTrue(sizes[0] > sizes[1] > sizes[2] < sizes[3] < sizes[4], sizes)
        self.assertEqual(D(replay["final_equity"]), cash)

    def test_bracket_recalculates_each_fill_and_respects_exchange_minimum(self):
        signals = {STEP * i: 1 for i in range(0, 15, 3)}
        prices = dict.fromkeys(range(0, 15 * STEP, STEP), (D(100), D(100)))
        bounds = dict.fromkeys(prices, (D(101), D(95)))
        for ts in list(signals)[2:]:
            bounds[ts + STEP] = (D(120), D(99))
        def run(capital):
            return simulate_bracket((prices, prices, {}, STEP * 1000), bounds, signals, SPEC, 0,
                                    15 * STEP, profile=dict(BASE, initialCapitalUsdt=capital))
        self.check_cash(run(100))
        self.assertEqual(run(5)["trades"], 0)

    def test_registered_paper_strategy_inherits_sizing(self):
        from research_profile import SMA_DEFAULTS
        import sma_crossover
        profile = dict(BASE, **SMA_DEFAULTS)
        compiled = prepare(profile)
        self.assertNotIn("fixedQuoteUsdt", compiled["profile"])
        self.assertNotIn("compatibleModels", compiled)
        self.assertEqual(sma_crossover.native_strategy("XRPUSDT", None).risk.sizing, "all_in")
        baseline = prepare(dict(DEFAULT_PROFILE, **SMA_DEFAULTS))
        self.assertNotEqual(compiled["model"], baseline["model"])
        self.assertTrue(baseline["compatibleModels"])

    def test_no_ambiguous_nominal_or_fallback(self):
        for preset in (BASE["preset"], V6_PRESET):
            with self.assertRaises(ValueError):
                normalize_profile(dict(BASE, preset=preset, fixedQuoteUsdt=100))
            with self.assertRaises(ValueError):
                normalize_profile(dict(BASE, preset=preset, backtestSizing="invalid"))
        self.assertNotEqual(prepare(BASE)["model"], prepare(DEFAULT_PROFILE)["model"])
        self.assertEqual(normalize_profile(DEFAULT_PROFILE), DEFAULT_PROFILE)
