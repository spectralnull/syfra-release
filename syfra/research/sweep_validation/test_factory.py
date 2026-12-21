"""Use the real Factory imports in the installed AlgoMaker interpreter."""

from decimal import Decimal as D
from itertools import product
from types import SimpleNamespace
from unittest import TestCase

from research.sweep_validation.analysis import concentration, conditional, paired
from research.sweep_validation.audit import account, identity
from research.sweep_validation.common import DAY, EXITS, STEP, grid, window
from research.sweep_validation.control import check, draw, isolated, native, replay
from research.sweep_validation.selection import rank, screen


class Accounting(TestCase):
    def test_single_version_only(self):
        self.assertEqual(identity("X", "v6a", "T8"), "X:wick_sweep_v6a_t8")
        with self.assertRaises(ValueError):
            identity("X", "other", "T8")

    def test_funding_and_fee_exactly_once(self):
        trade = dict(entry="20", exit="22", signed_quantity="1", net_usdt="1.68")
        b = dict(trade_ledger=[trade], funding_ledger=[dict(usdt="0.1")], equity=["100", "101.68"])
        self.assertEqual(account(b, D(".01"))["closed"], D("1.68"))
        with self.assertRaises(ValueError):
            account(b, D(".02"))


class Timing(TestCase):
    def test_schedule(self):
        for n in (1, 2, 3):
            first, cut, end = window(n)
            self.assertEqual((cut - first, end - cut), (90 * DAY, 30 * DAY))
            if n > 1:
                self.assertEqual(window(n - 1)[2], cut)

    def test_known_tick_changes(self):
        stamp = 1795159800000
        self.assertEqual(grid("CVXUSDT", stamp - STEP), D(".0001"))
        self.assertEqual(grid("CVXUSDT", stamp), D(".001"))
        self.assertIsNone(grid("BEATUSDT", window(1)[1]))

    def test_cut_and_ranking(self):
        r = dict(complete=True, pass_factory=True, trades=10)
        self.assertEqual(screen(r, 10), "pass")
        self.assertEqual(screen(r, 20), "insufficient_sample")
        self.assertEqual(screen(dict(r, complete=False), 20), "unavailable")
        first = dict(gains="4", losses="3", id="Z")
        second = dict(gains="8", losses="6", id="A")
        self.assertLess(rank(second), rank(first))


class RandomMasks(TestCase):
    def test_single_observation_precedes_random_draws(self):
        days = {1: {label: [[2, 4], [1, 1], [3, 3]] for label in EXITS}}
        for row in conditional(1, days):
            self.assertEqual(row["seeds"], 2)
            self.assertEqual(row["v6a"], 6)
            self.assertEqual(row["mean"], 4)
            self.assertEqual(row["percentile"], 75)

    def test_sampling_is_repeatable_and_direction_conditional(self):
        ev = [
            dict(side="short" if t % 2 else "long", valid=t != 9, a=t in (0, 2, 4, 5), t=t) for t in range(10)
        ]
        draws = [draw(ev, 1, "A", i) for i in range(100)]
        self.assertEqual(draws, [draw(ev, 1, "A", i) for i in range(100)])
        self.assertGreater(len({tuple(d) for d in draws}), 1)
        for x in draws:
            self.assertNotIn(9, x)
            self.assertEqual(sum(v > 0 for v in x.values()), 3)
            self.assertEqual(sum(v < 0 for v in x.values()), 1)

    def test_all_subsets_against_worker(self):
        spec = SimpleNamespace(
            tick_size=D(".01"), quantity_step=D(".001"), minimum_quantity=D(".001"), minimum_notional=D("1")
        )
        rows = {t: (D("10"), D("10.7"), D("9.3"), D("10")) for t in range(0, DAY, STEP)}
        marks = {t: (x[0], x[3]) for t, x in rows.items()}
        ext = {t: x[1:3] for t, x in rows.items()}
        rates = {4 * STEP: D("0.02")}
        data = SimpleNamespace(spec=spec, last=rows, markets=(marks, marks, rates, DAY), extrema=ext)
        entries = {0: 1, STEP: -1, 9 * STEP: -1, 90 * STEP: 1}
        for hold in EXITS.values():
            paths = {t: isolated(data, t, side, hold, DAY) for t, side in entries.items()}
            for combo in product([0, 1], repeat=len(entries)):
                mask = {t: s for (t, s), enabled in zip(entries.items(), combo) if enabled}
                ref = native(data, hold, 0, DAY, mask)
                check(paths, replay(paths, mask), ref, 0)

    def test_paired_calendar(self):
        seq = [float(i) for i in range(90)]
        for block in (3, 5, 10):
            out = paired("test", 0, seq, [x + 1 for x in seq], block)
            self.assertEqual((out["low"], out["high"]), (-1, -1))
        with self.assertRaises(ValueError):
            paired("x", 1, seq, seq[1:])
        self.assertAlmostEqual(concentration([1, 1])["hhi"], 0.5)


if __name__ == "__main__":
    import unittest

    unittest.main()
