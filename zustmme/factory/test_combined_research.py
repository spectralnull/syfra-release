"""Check native entry parity, frozen training selection and exact OOS gates."""
import unittest
from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
from candidates import mine, native_directions, technical_strategy
from ledger import campaign_screen, simulate
from market import DAY, STEP
from research_profile import DEFAULT_PROFILE
from strategy_rules import column

D = Decimal


class CombinedResearchTest(unittest.TestCase):
    def frame(self):
        bars = 7 * DAY // STEP
        rising = [100 + (i if i < 5 * DAY // STEP else 2 * 5 * DAY // STEP - i)/10 + (i % 4)*.08 for i in range(bars)]
        data = pd.DataFrame(dict(timestamp=[i*STEP for i in range(bars)],
                                 open=rising, high=rising, low=rising, close=rising, volume=[1000.]*bars))
        for side in ("long", "short"):
            data[column(side)] = 0.
            data[column(side) + "_valid"] = True
        data.loc[400, column("long")] = 1.
        data.loc[440, column("short")] = 1.
        data.loc[510, column("long")] = 1.
        data.loc[545, column("short")] = 1.
        return data

    def test_only_sweep_and_concurrent_native_confirmation_admits(self):
        df = self.frame()
        for code in ("EMA", "RSI"):
            s = technical_strategy("BTCUSDT", 8, 250, code, 14)
            sig, missing = native_directions(s, df, 4*DAY, 7*DAY)
            self.assertEqual(missing, [])
            self.assertEqual(sig, {400*STEP:1, 440*STEP:0, 510*STEP:0, 545*STEP:-1})
            df_short = df.iloc[35:]
            _, missing = native_directions(s, df_short, 4*DAY, 7*DAY)
            self.assertEqual(missing, [400*STEP])

    def test_train_and_oos_do_not_overlap_and_reference_cannot_be_promoted(self):
        df = self.frame()
        start, end = 5*DAY, 7*DAY
        spec = SimpleNamespace(tick_size=D(".001"), quantity_step=D(".001"),
                               minimum_quantity=D(".001"), minimum_notional=D("5"))
        def run(prices):
            raw = {i*STEP: (D(str(px)), D(str(px))) for i, px in enumerate(prices)}
            def sim(directions, hold, first, stop, **kw):
                return simulate({}, (raw, raw, {}, 10*DAY), directions, spec, hold, first, stop, **kw)
            return mine("BTCUSDT", df, start, end, [8,16], 250,
                        dict(emaPeriods=[9,21], rsiPeriods=[14], trainingDays=1, compareSweep=True), sim)

        selected, search, controls = run(df.close.tolist())
        self.assertEqual(len(search["training_results"]), 6)
        self.assertEqual(len(selected), 4)
        self.assertFalse(any("ema21" in s for s in search["selected"]))  # training tie, shortest period
        self.assertEqual(set(controls), {8,16})
        for strategy, hold, verdict, details in selected:
            self.assertIn(strategy.name, search["training_results"])
            self.assertEqual(details["sweep_baseline"]["trades"], 2)
            self.assertEqual(verdict["trades"], 1)
            self.assertTrue(all(start <= t["entry_ms"] <= t["exit_ms"] < end for t in verdict["trade_ledger"]))
        altered = df.close.tolist()
        altered[510:] = [20 + i for i in range(len(altered[510:]))]
        _, replay, _ = run(altered)
        self.assertEqual(search["selected"], replay["selected"])
        self.assertEqual(search["training_results"], replay["training_results"])
        self.assertNotEqual(search["sweep_baseline"][8]["final_equity"], replay["sweep_baseline"][8]["final_equity"])

    def test_custom_mcp_expression_prepares_and_executes_without_indicator_grid(self):
        from candidates import build_candidate, technical_rules
        from native_entries import grammar
        from prepare_research import prepare
        # This uses a native RSI declaration and AST passed in the thesis's plan.
        template = grammar([])["example"]
        plan = dict(emaPeriods=[], rsiPeriods=[], trainingDays=15, compareSweep=True, nativeEntries=[template])
        rule, = technical_rules(plan)
        strategy = build_candidate("BTCUSDT", 8, 250, rule, plan)
        signals, missing = native_directions(strategy, self.frame(), 4*DAY, 7*DAY)
        self.assertEqual((signals[400*STEP], signals[545*STEP], missing), (1, -1, []))
        configured = dict(DEFAULT_PROFILE, technicalSearch=plan, drawdownComparison="lt",
                          entryWindowSeconds=40, requireLeverage10x=True)
        prepared = prepare(configured)
        self.assertEqual(prepared["profile"], configured)
        self.assertNotEqual(prepared["model"]["modelsHash"], prepare(DEFAULT_PROFILE)["model"]["modelsHash"])

    def test_drawdown_equality_uses_profile_operator_before_rounding(self):
        profile = dict(DEFAULT_PROFILE, maxDrawdownPctInclusive=15)
        for op, equity, result in (("lt", "850", "FAIL"), ("lte", "850", "PASS"),
                                    ("lt", "850.000000000000000000001", "PASS")):
            v = campaign_screen([2, -1], [1000, equity], complete=True,
                                profile=dict(profile, drawdownComparison=op))
            self.assertEqual(v["outcome"], result)
