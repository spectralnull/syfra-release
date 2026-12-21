"""Closed-bar and protection parity with the pinned QuantInsight SMA strategy."""
import json
import unittest

import numpy as np
import pandas as pd
from quantinsight.backtest.ohlc_bracket import BracketBacktestConfig, BracketSetup, run_ohlc_bracket_backtest

from sma_crossover import (CandleError, STEP_MS, advance_bracket, backtest, candle_frame, evaluate,
                           native_strategy, new_bracket, parameters, warmup_bars)

FIRST = pd.Timestamp("2025-01-01", tz="UTC").value // 1_000_000
CONFIRMED = pd.Timestamp("2025-04-08T21:59:59.999Z").value // 1_000_000


def fixture(prices):
    return [[FIRST + i * STEP_MS, c, c + 1, c - 1, c, 100] for i, c in enumerate(prices)]


class CrossoverTests(unittest.TestCase):
    def test_registry_fixture_gate_anchor_and_truncation(self):
        inputs = fixture(np.r_[np.linspace(200, 100, 1150), np.linspace(100.2, 200, 150)])
        frame = candle_frame(inputs)
        start = FIRST + 1000 * STEP_MS
        receipts = evaluate("BTCUSDT", frame, start)
        self.assertEqual(len(receipts), 300)
        signal, = [r for r in receipts.values() if r["outcome"] == "PASS"]
        self.assertEqual(signal["confirmed_at_ms"], CONFIRMED)
        self.assertEqual(signal["event_id"], "sma_crossover_long_rsima:1.0.0:656024522637367debe165c1146f1718")
        self.assertEqual(warmup_bars(), 1000)
        self.assertEqual(parameters()["rsi_ma_length"], 200)
        strategy = native_strategy("BTCUSDT", 250)
        self.assertTrue(strategy.long_only)
        self.assertIsNone(strategy.entry_short)
        fields = signal["features"]
        for name, expected in (("reference_price", 116.275168), ("planned_initial_stop", 112.275168),
                               ("planned_take_profit", 128.275168), ("planned_breakeven_trigger", 120.275168)):
            self.assertAlmostEqual(float(fields[name]), expected, places=5)
        key = CONFIRMED + 1 - STEP_MS
        sliced = frame.loc[:pd.to_datetime(key, unit="ms", utc=True)]
        latest = evaluate("BTCUSDT", sliced, key, available_at_ms=CONFIRMED + 3001)[key]
        self.assertEqual(latest["event_id"], signal["event_id"])
        self.assertEqual(latest["available_at"], CONFIRMED + 3001)
        np.testing.assert_equal(json.loads(json.dumps(fields)), latest["features"])
        reference = backtest("BTCUSDT", frame, start, {"force_close_last": False})
        self.assertEqual(reference.trades[0].setup_event_id, signal["event_id"])
        self.assertEqual(reference.metrics["closed_trades"], 1)
        self.assertEqual(reference.trades[0].exit_reason, "take_profit")
        self.assertFalse(backtest("BTCUSDT", frame, key + STEP_MS, {}).trades)
        self.assertIsNone(backtest("BTCUSDT", sliced, start, {}).trades[0].exit_time)

    def test_flat_rsi_equals_mean_descending_cross_and_already_above(self):
        regimes = [
            (np.ones(1200) * 100, "flat"),
            (np.r_[np.linspace(100, 200, 1000), np.linspace(199.8, 100, 200)], "cross_down"),
            (np.linspace(100, 200, 1200), "already_above"),
        ]
        for prices, case in regimes:
            with self.subTest(case=case):
                rows = fixture(prices)
                results = evaluate("BTCUSDT", candle_frame(rows), FIRST + 1000 * STEP_MS)
                self.assertEqual({r["outcome"] for r in results.values()}, {"FAIL"})
                last = results[rows[-1][0]]["features"]
                if case == "flat":
                    self.assertEqual(last["rsi"], last["rsi_ma"])
                elif case == "cross_down":
                    self.assertTrue(any(r["features"]["short_sma_previous"] >= r["features"]["long_sma_previous"]
                                        and r["features"]["short_sma"] < r["features"]["long_sma"]
                                        for r in results.values()))
                else:
                    self.assertGreater(last["short_sma_previous"], last["long_sma_previous"])

    def test_open_missing_and_insufficient_history_are_distinct(self):
        rows = fixture([100, 101, 102])
        for source, now, code in [
            (rows, FIRST + 3 * STEP_MS - 1, "candle_still_open"),
            ([rows[0], rows[-1]], FIRST + 3 * STEP_MS, "incomplete_contiguous_2h_history"),
            ([[FIRST, 1, 2, 1, float("nan"), 2]], FIRST + STEP_MS, "missing_or_invalid_ohlcv"),
        ]:
            with self.subTest(code=code), self.assertRaisesRegex(CandleError, code):
                candle_frame(source, now_ms=now)
        short = evaluate("BTCUSDT", candle_frame(rows), FIRST)
        self.assertEqual({r["outcome"] for r in short.values()}, {"UNAVAILABLE"})
        self.assertEqual(short[FIRST]["reasons"], ["insufficient_sma_warmup"])


class BracketTests(unittest.TestCase):
    def test_persisted_bracket_matches_protection_order_fills_fees_and_drawdown(self):
        # Setup at 100, ATR-risk 4, target 112, BE trigger 104. Exercise the first
        # unprotected candle separately from gap and conflicting active-order touches.
        examples = {
            "first_range_ignored": ([(100, 101, 89, 101)], None),
            "marketable_close": ([(100, 101, 90, 95)], "stop_close"),
            "first_close_breakeven": ([(100, 105, 90, 99)], "breakeven_close"),
            "adverse_gap": ([(100, 102, 97, 101), (90, 103, 88, 99)], "stop_gap"),
            "both_touched": ([(100, 102, 97, 101), (101, 115, 95, 100)], "stop_loss"),
            "take_profit": ([(100, 102, 96, 101), (101, 113, 99, 111)], "take_profit"),
            "favorable_gap": ([(100, 102, 96, 101), (115, 116, 113, 114)], "take_profit_gap"),
            "breakeven_after_close": ([(100, 103, 97, 101), (101, 105, 98, 103), (102, 103, 99, 101)], "breakeven"),
        }
        for name, (bars, reason) in examples.items():
            with self.subTest(name=name):
                rows = [[FIRST, 100, 101, 99, 100, 1]]
                rows.extend([FIRST + i * STEP_MS, *bar, 1] for i, bar in enumerate(bars, 1))
                frame = candle_frame(rows)
                setup = BracketSetup(bar_time=frame.index[0], event_id="test", reference_price=100,
                                     risk_distance=4, reward_multiple=3, breakeven_multiple=1)
                config = BracketBacktestConfig(initial_cash=1000, fee_rate=.001, slippage_bps=5)
                reference = run_ohlc_bracket_backtest(frame, [setup], config)
                state = new_bracket({"event_id": "test", "outcome": "PASS", "bar_end": FIRST + STEP_MS,
                                     "features": {"reference_price": "100", "planned_initial_stop": 96,
                                     "planned_take_profit": 112, "planned_breakeven_trigger": 104}})
                entry = 100 * 1.0005
                qty = 1000 / (entry * 1.001)
                entry_fee = qty * entry * .001
                values = [qty * 100]
                exit_fill = None
                for row in rows[1:]:
                    # Simulate restoring from the wallet between every candle.
                    state, outcome = advance_bracket(json.loads(json.dumps(state)), row[0], *row[1:5])
                    self.assertEqual(advance_bracket(state, row[0], *row[1:5]), (state, None))
                    if outcome:
                        exit_fill = float(outcome["price"]) * .9995
                        self.assertEqual(outcome["reason"], reason)
                        self.assertEqual(reference.trades[0].exit_reason, reason)
                        self.assertAlmostEqual(exit_fill, reference.fills[-1].price)
                        self.assertEqual(outcome["time_basis"], reference.fills[-1].time_basis)
                        self.assertEqual(outcome["at_ms"], reference.fills[-1].event_time.value // 1_000_000)
                        values.append(qty * exit_fill * .999)
                    else:
                        values.append(qty * row[4])
                if reason is None:
                    self.assertIsNone(exit_fill)
                    self.assertIsNone(reference.trades[0].exit_time)
                else:
                    self.assertIsNotNone(exit_fill)
                    pnl = qty * (exit_fill - entry) - entry_fee - qty * exit_fill * .001
                    self.assertAlmostEqual(pnl, reference.trades[0].net_pnl)
                np.testing.assert_allclose(values, reference.equity_curve.values, rtol=1e-12)
                dd = np.array(values) / np.maximum.accumulate(values) - 1
                np.testing.assert_allclose(dd, reference.drawdown.values, atol=1e-12)
