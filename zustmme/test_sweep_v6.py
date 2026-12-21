import unittest
from decimal import Decimal as D
from itertools import product
from quantinsight.structure_flow.common import book_for, Candle
from strategy_rules import Decision
from sweep_v6 import STEP, keep, ticks, project, event_tick, CHANGE
from sweep_memory import Memory


def decision(passed):
    return Decision(
        "PASS" if passed else "FAIL",
        () if passed else ("opposing_wick_rejections",),
        "base",
        STEP,
        STEP + 30001,
        (),
        {"wick_clusters": []},
    )


class RuleTests(unittest.TestCase):
    def test_midpoint_people_doji_and_neighbors(self):
        self.assertTrue(keep("long", ticks((".001002", ".001002", ".001000", ".001001"), ".000001")))
        self.assertFalse(keep("short", (4108, 4152, 4108, 4135)))
        for side in ("long", "short"):
            self.assertTrue(keep(side, (1001, 1010, 1000, 1001)))
            self.assertTrue(keep(side, (1001, 1001, 1001, 1001)))
        self.assertFalse(keep("long", (1010, 1010, 1000, 1004)))
        self.assertFalse(keep("short", (1000, 1010, 1000, 1006)))

    def test_decimal_oracle(self):
        for step, high in product((".000001", ".01", ".25", "10"), (1009, 1010)):
            for o, c in product(range(1000, high + 1), repeat=2):
                raw = [D(x) * D(step) for x in (o, high, 1000, c)]
                opening, h, l, close = raw
                values = ticks(raw, step)
                self.assertEqual(keep("long", values), close >= opening or close - l >= (h - l) / 2)
                self.assertEqual(keep("short", values), close <= opening or close - l <= (h - l) / 2)
        self.assertEqual(ticks(("100000000000000000.001",) * 4, ".001")[0], 100000000000000000001)

    def test_unavailable_and_conflict(self):
        self.assertEqual(event_tick("CVXUSDT", CHANGE - STEP, ".001"), D(".0001"))
        self.assertEqual(event_tick("CVXUSDT", CHANGE, ".001"), ".001")
        for tick, price, reason in [
            (None, "1", "tick_unavailable"),
            ("0", "1", "tick_unavailable"),
            (".1", "1.01", "off_tick_grid"),
            (".1", 1.0, "invalid_ohlc"),
            (".01", "NaN", "invalid_ohlc"),
            (".1", "5", "invalid_ohlc"),
        ]:
            result = project({"long": decision(True)}, symbol="X", opened=0, ohlc=(price, "3", "1", "2"), tick=tick)
            self.assertEqual(result["long"].reasons, (reason,))
            self.assertTrue(result["long"].features["sweep_v6"]["v5"])
        pair = {s: decision(False) for s in ("long", "short")}
        result = project(pair, symbol="X", opened=0, ohlc=(1, 2, 1, 1), tick="1")
        self.assertTrue(
            all(d.outcome == "FAIL" and d.reasons == ("opposing_wick_rejections",) for d in result.values())
        )


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.book = book_for("bybit", "BTCUSDT")
        self.memory = Memory(self.book, D(".1"))

    def bar(self, i, high=101, low=99, delay=0):
        end = (i + 1) * STEP
        c = Candle(
            self.book, 15, "LAST", i * STEP, end, D(100), D(high), D(low), D(100), end + delay, end + delay, str(i)
        )
        self.memory.push(c)
        return c

    def test_confirmation_delay_wick_touch_and_expiry(self):
        for i in range(11):
            self.bar(i, 110 if i == 5 else 101, 90 if i == 5 else 99, 1 if i == 10 else 0)
        self.assertEqual(self.memory.observe("short", 1)["reason"], "insufficient_history")
        self.bar(11)
        self.assertNotIn("short", self.memory.choice)
        self.bar(12)
        self.assertEqual(self.memory.observe("short", 1)["distance_ticks"], 90)
        self.assertEqual(self.memory.observe("long", 0)["reason"], "invalid_atr")
        self.bar(13, 110, 90)
        self.assertFalse(self.memory.choice)
        self.bar(14)
        self.assertEqual(self.memory.observe("long", 12)["below_075"], False)
        self.bar(15, 111, 89)
        self.bar(16)
        self.assertFalse(self.memory.choice)
        for i in range(17, 208):
            self.bar(i)
        self.assertEqual(self.memory.observe("long", 15)["age_bars"], 187)
        for i in range(208, 214):
            self.bar(i)
        self.assertEqual(self.memory.observe("long", 1)["reason"], "no_competing_extreme")

    def test_concurrent_extrema_gap_replay_and_no_lookahead(self):
        for i in range(55):
            self.bar(i, 160 - i if i % 7 == 5 and i < 50 else 101, 40 + i if i % 7 == 5 and i < 50 else 99)
        self.assertGreater(len(self.memory.active), 10)
        before = self.memory.observe("short", 1)
        self.memory.push(self.memory.last)
        self.assertEqual(before, self.memory.observe("short", 1))
        self.bar(55, 150, 50)
        self.assertEqual(before["price_ticks"], 1130)
        self.assertFalse(any(50 < p["price"] < 150 for p in self.memory.active.values()))
        self.bar(57)
        self.assertEqual(self.memory.observe("short", 1)["reason"], "insufficient_history")
