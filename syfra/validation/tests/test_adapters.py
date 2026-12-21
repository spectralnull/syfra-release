from copy import deepcopy
import unittest

from validation.checks import integrity, native
from validation.experiment import estimate, experiment, paired, select, Unsupported
from validation.health import assess
from validation.tests.test_core import example
from validation.timing import as_known


class Comparison(unittest.TestCase):
    def test_reproduction_independent_of_order_and_known_first_difference(self):
        change = example("selection")
        result = paired(change)
        self.assertEqual(result, paired(change))
        row = result["trace"][0]
        self.assertEqual(row["base"]["strategy"], "BTCUSDT:t16")
        self.assertEqual(row["candidate"]["strategy"], "BTCUSDT:t8")
        self.assertLess(row["candidate"]["exitAtMs"], row["base"]["exitAtMs"])
        self.assertEqual(result["firstDifference"], row["receipt"]["entry_receipt_id"])
        event = row["receipt"]
        event["eligible_strategies"][0]["net_gains_usdt"] = "5"
        self.assertEqual(select(event, "shortest")["hold_bars"], 16)
        event["eligible_strategies"][0]["enrolled_at_ms"] = event["bar_end_ms"]
        self.assertEqual(select(event, "shortest")["hold_bars"], 8)

    def test_missing_native_bar_has_different_status_from_software_failure(self):
        result = native(example("native"), {"subjects": ["databank"]})
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["trace"][0]["base"]["status"], "completed")
        self.assertEqual(result["trace"][0]["candidate"]["status"], "partial")

    def test_deliberately_detect_silent_profile_substitution(self):
        change = example("profile")
        profile = change["candidate"]["research"]
        profile["published"] = dict(profile["compiled"], oosDays=1)
        result = integrity(change, dict(files=[]))
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["stages"], [["candidate", "research", "published"]])

    def test_distribution_and_audit_failure_do_not_become_alpha_loss(self):
        row = dict(at=1, auditor=True, data=True, service=True, shift=False, opportunities=1,
                   planned=1, simulated=1, actual=1, expectedNet=5, observedNet=1, tolerance=2)
        for field, value, expected in (("auditor", False, "audit"), ("service", False, "service"),
                                       ("data", False, "data"), ("shift", True, "distribution"),
                                       ("opportunities", 0, "no-opportunity"), ("planned", 0, "decision"),
                                       ("actual", 0, "execution"), ("observedNet", 0, "performance")):
            with self.subTest(field=field):
                result = assess([{**row, field: value}])
                self.assertEqual(result["findings"][0]["layers"], [expected])
        self.assertEqual(assess([dict(row, opportunities=0)])["outcome"], "unobserved")
        with self.assertRaises(Unsupported):
            assess([])

    def test_no_retroactive_revisions_and_fault_injection(self):
        rows = example("clock")["candidate"]["clock"]["data"]
        cut = as_known(rows, 21, 10, 1)
        revision = dict(rows[0], revision=2, value=300, available=30)
        self.assertEqual(cut, as_known([*rows, revision], 21, 10, 1))
        self.assertNotEqual(cut["vintage"], as_known([*rows, revision], 30, 10, 1)["vintage"])
        dirty = as_known([rows[1], rows[0], rows[0], revision], 31, 10, 2)
        self.assertEqual(dirty["issues"], ["duplicate", "gap", "late", "out-of-order", "specification"])
        with self.assertRaises(ValueError):
            as_known([dict(rows[0], available=9)], 21, 10, 1)

    def test_paired_effect_cases_are_deterministic(self):
        change = example("selection")
        p = change["protocol"]
        self.assertEqual(experiment(change), experiment(change))
        for values, expected in (([2] * 12, "benefit"), ([-2] * 12, "deterioration"),
                                 ([2, -2] * 6, "insufficient"), ([0] * 11 + [100], "insufficient"),
                                 ([2] * 4, "insufficient")):
            rows = [dict(base={"netPnlUsdt": 0}, candidate={"netPnlUsdt": x}) for x in values]
            result = estimate(rows, dict(p, stop=len(rows)))
            self.assertEqual(result["outcome"], expected)
            self.assertIsNone(result["relative"])
        for field, value in (("fee", "0"), ("cut", 1), ("metric", "profit")):
            with self.assertRaises(Unsupported):
                experiment(dict(change, protocol={**p, field: value}))
        changed = deepcopy(change)
        changed["candidate"]["ranking"]["data"] = "different"
        with self.assertRaises(Unsupported):
            experiment(changed)
