from copy import deepcopy
import unittest

from validation.study import compare, effect, Unsupported
from validation.tests.test_core import example


class FrozenStudy(unittest.TestCase):
    def setUp(self):
        self.change = example("filter")
        self.name = "filter-study"
        self.ctx = {"subjects": [self.name]}

    def test_equal_budget_counts_duplicates_and_explored_holdout(self):
        self.assertEqual(effect(self.change, self.ctx)["observations"], 12)
        for grid in ([0.4, 0.5, 0.6], [0.5, 0.5]):
            bad = deepcopy(self.change)
            bad["candidate"][self.name]["compiled"]["thresholds"] = grid
            with self.assertRaisesRegex(Unsupported, "orçamentos"):
                compare(bad, self.name)
            self.assertEqual(effect(bad, self.ctx)["outcome"], "insufficient")
        self.change["protocol"]["explored"] = True
        self.assertEqual(effect(self.change, self.ctx)["outcome"], "insufficient")

    def test_future_fit_and_overlapping_labels_rejected(self):
        bad = deepcopy(self.change)
        bad["candidate"][self.name]["compiled"]["fittedThrough"] = 11
        with self.assertRaisesRegex(Unsupported, "formação"):
            compare(bad, self.name)
        for key, value in (("settled", 50), ("known", 41)):
            bad = deepcopy(self.change)
            for side in ("base", "candidate"):
                bad[side][self.name]["data"][3][key] = value
            with self.assertRaisesRegex(Unsupported, "antecipação"):
                compare(bad, self.name)

    def test_filter_keeps_rejections_and_does_not_retrain_on_outcomes(self):
        original = compare(self.change, self.name)
        for side in ("base", "candidate"):
            for row in self.change[side][self.name]["data"][4:]:
                row["gross"] *= -50
        modified = compare(self.change, self.name)
        self.assertEqual(original["frozen"], modified["frozen"])
        self.assertEqual(len(modified["trace"]), 12)
        self.assertTrue(any(not r["eligible"] for r in modified["trace"]))
        self.assertTrue(any(r["eligible"] and not r["candidate"]["accepted"] for r in modified["trace"]))
        for old, new in zip(original["trace"], modified["trace"]):
            self.assertEqual(old["candidate"]["accepted"], new["candidate"]["accepted"])
        self.change["candidate"][self.name]["data"].pop()
        with self.assertRaises(Unsupported):
            compare(self.change, self.name)
