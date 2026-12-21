import unittest
from decimal import Decimal as D
from types import SimpleNamespace

from bracket_ledger import simulate_bracket
from campaign import campaign_profile
from candidates import build_candidate
from market import STEP
from prepare_research import prepare
from research_profile import DEFAULT_PROFILE, capabilities, normalize_profile
from sweep_bracket import EXIT_MODE, exit_touch, levels


SPEC = SimpleNamespace(tick_size=D(".01"), quantity_step=D(".001"),
                       minimum_quantity=D(".001"), minimum_notional=D("5"))
PROFILE = dict(DEFAULT_PROFILE, exitMode=EXIT_MODE, maxPositions=8, maxDrawdownPctInclusive=15,
               drawdownComparison="lt", factoryCpuCores=2, entryWindowSeconds=120)


def replay(direction, bars, rates=None, interval=100, marks=None):
    rows = [[D(str(x)) for x in row] for row in bars]
    prices = {i*STEP: (op, cl) for i, (op, hi, lo, cl) in enumerate(rows)}
    bounds = {i*STEP: (hi, lo) for i, (op, hi, lo, cl) in enumerate(rows)}
    signals = direction if isinstance(direction, dict) else {0: direction}
    return simulate_bracket((prices, prices if marks is None else marks, rates or {}, interval*STEP),
                            bounds, signals, SPEC, 0, len(rows)*STEP, profile=PROFILE)


class SweepBracketTest(unittest.TestCase):
    def test_schema_native_model_and_campaign_identity(self):
        selected = prepare(PROFILE)
        self.assertEqual(selected["profile"]["exitMode"], EXIT_MODE)
        self.assertNotEqual(selected["model"]["modelsHash"], prepare(DEFAULT_PROFILE)["model"]["modelsHash"])
        self.assertIn(EXIT_MODE, capabilities()["profileSchema"]["properties"]["exitMode"]["enum"])
        snap = SimpleNamespace(available_at_ms=3_000_000_000, snapshot_id="a"*64)
        result, legacy = campaign_profile(snap, PROFILE), campaign_profile(snap)
        self.assertEqual(result["holdings_bars"], [])
        self.assertEqual(result["execution_policy"]["limits"]["exitMode"], EXIT_MODE)
        self.assertNotIn("exitMode", legacy["execution_policy"]["limits"])
        self.assertNotEqual(result["campaign_id"], legacy["campaign_id"])
        variant = build_candidate("BTCUSDT", None, 250, None, None)
        self.assertEqual(variant.name, "BTCUSDT:wick_sweep_3r")
        self.assertIsNone(variant.risk.exit_after_bars)
        with self.assertRaises(ValueError):
            normalize_profile({**PROFILE, "exitMode": "incompatible"})
        with self.assertRaises(ValueError):
            normalize_profile({**PROFILE, "technicalSearch": {}})

    def test_tick_rounding_and_unrepresentable_exit(self):
        self.assertEqual(levels("long", "100.003", "99", ".01"), (D(99), D("103.02")))
        self.assertEqual(levels("short", "100.007", "101", ".01"), (D(101), D("97.02")))
        for args in [("short", 10, 20, 1), ("short", 100, 100, 1), ("long", 100, 99.5, 1)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                levels(*args)

    def test_fixed_fill_based_targets_long_short(self):
        bars = [(100, 102, 98, 100), (100, 110, 99, 100)]
        long = replay(1, bars)
        trade = long["trade_ledger"][0]
        self.assertEqual((trade["entry"], trade["stop"], trade["target"], trade["exit_reason"]),
                         ("100.02", "98", "106.08", "take_profit"))
        short = replay(-1, [bars[0], (100, 101, 90, 100)])
        trade = short["trade_ledger"][0]
        self.assertEqual((trade["entry"], trade["stop"], trade["target"], trade["exit_reason"]),
                         ("99.98", "102", "93.92", "take_profit"))
        self.assertEqual(D(short["final_equity"]), 1000 + D(trade["net_usdt"]))

    def test_gap_precedes_ambiguous_extremes_and_stop_wins_intrabar(self):
        self.assertEqual(exit_touch("long", 112, 115, 90, 98, 110), ("take_profit", 112))
        self.assertEqual(exit_touch("short", 105, 106, 89, 101, 95), ("stop_loss", 105))
        self.assertEqual(exit_touch("long", 100, 112, 97, 98, 110), ("stop_loss", 98))
        self.assertEqual(exit_touch("short", 100, 101, 95, 101, 95), ("stop_loss", 101))

    def test_gap_and_funding_after_sixteen_bars(self):
        bars = [(100, 101, 98, 100)] + [(100, 101, 99, 100)]*18 + [(95, 99, 94, 96)]
        result = replay(1, bars, rates={16*STEP:D(".0002")}, interval=16)
        self.assertTrue(result["ledger_complete"])
        trade = result["trade_ledger"][0]
        self.assertEqual((trade["exit_reason"], trade["trigger"], trade["exit_bar_open_ms"]),
                         ("stop_loss", "95", 19*STEP))
        qty, entry, exit_fill = (D(trade[k]) for k in ("signed_quantity", "entry", "exit"))
        self.assertEqual(D(trade["funding"]), -qty*100*D(".0002"))
        self.assertEqual(D(trade["net_usdt"]), qty*(exit_fill-entry)
                         - D(trade["entry_fee"]) - D(trade["exit_fee"]) + D(trade["funding"]))
        self.assertEqual(D(result["final_equity"]), 1000 + D(trade["net_usdt"]))
        self.assertIn("missing_expected_settlement", replay(1, bars, interval=16)["data_issues"])

    def test_only_open_position_leaves_finite_pf_unavailable_and_drawdown_known(self):
        bars = [(100, 101, 98, 100)] + [(100, 101, 99, 100)]*18
        result = replay(1, bars)
        self.assertTrue(result["ledger_complete"])
        self.assertEqual(result["data_issues"], [])
        self.assertEqual((result["outcome"], result["reasons"], result["trades"]),
                         ("UNAVAILABLE", ["no_closed_trades"], 0))
        self.assertTrue(result["open_position_at_oos_end"])
        self.assertGreater(D(result["max_drawdown_pct"]), 0)
        self.assertEqual(D(result["final_equity"]), 1000 + D(result["open_net_marked_usdt"]))
        self.assertEqual(result["trade_ledger"], [])

    def test_open_position_marks_equity_and_drawdown_while_pf_uses_only_closed_trades(self):
        bars = [(100, 101, 98, 100), (100, 110, 99, 100), (100, 101, 98, 100),
                (100, 101, 99, 100), (100, 101, 99, 100)]
        signals = {0: 1, STEP: 1, 2*STEP: 1}
        rates = {4*STEP: D(".0002")}
        approved = replay(signals, bars, rates)
        self.assertEqual((approved["outcome"], approved["trades"], approved["open_position_at_oos_end"]),
                         ("PASS", 2, True))
        gain, loss = (D(row["net_usdt"]) for row in approved["trade_ledger"])
        for stamp, expected in ((100, "PASS"), (10, "FAIL")):
            with self.subTest(mark=stamp):
                marks = {i*STEP: (D(100), D(stamp if i == len(bars)-1 else 100)) for i in range(len(bars))}
                result = replay(signals, bars, rates, marks=marks)
                self.assertEqual(result["outcome"], expected)
                self.assertEqual(result["profit_factor"], approved["profit_factor"])
                self.assertEqual((D(result["net_gains_usdt"]), D(result["net_losses_usdt"])), (gain, -loss))
                self.assertEqual(result["trades"], 2)
                open_mark = result["position_at_last_mark"]
                self.assertEqual((D(open_mark["mark"]), open_mark["mark_as_of_ms"]), (stamp, len(bars)*STEP))
                self.assertEqual((open_mark["entry_ms"], open_mark["side"], open_mark["stop"], open_mark["target"]),
                                 (3*STEP, "long", "98", "106.08"))
                contribution = (D(open_mark["signed_quantity"]) * (stamp - D(open_mark["entry"])) -
                                D(open_mark["entry_fee"]) + D(open_mark["posted_funding_usdt"]))
                self.assertEqual(D(open_mark["net_marked_usdt"]), contribution)
                self.assertEqual(D(result["final_equity"]), 1000 + gain + loss + contribution)
                if expected == "FAIL":
                    self.assertGreater(D(result["max_drawdown_pct"]), 15)
                    self.assertEqual(result["reasons"], ["max_drawdown_exceeds_15_pct"])

    def test_gaps_or_invalid_risk_do_not_mislabel_the_last_observed_mark_as_oos_equity(self):
        bars = [(100, 101, 98, 100), (100, 101, 99, 100), (100, 101, 99, 100)]
        marks = {0: (D(100), D(100)), STEP: (D(99), D("99.5"))}
        missing = replay(1, bars, marks=marks)
        self.assertEqual((missing["data_issues"], missing["outcome"]), (["missing_last_or_mark"], "UNAVAILABLE"))
        self.assertEqual(missing["equity_through_ms"], 2*STEP)
        self.assertIsNone(missing["final_equity"])
        self.assertIsNone(missing["open_position_at_oos_end"])
        self.assertEqual(missing["position_at_last_mark"]["mark"], "99.5")
        self.assertEqual(missing["position_at_last_mark"]["mark_as_of_ms"], 2*STEP)
        funding = replay(1, bars, interval=2)
        self.assertEqual(funding["data_issues"], ["missing_expected_settlement"])
        self.assertIsNone(funding["open_net_marked_usdt"])
        invalid = replay(1, [bars[0], (95, 97, 90, 94)])
        self.assertIn("invalid_bracket_at_fill", invalid["data_issues"])
        self.assertEqual(invalid["outcome"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
